"""Command and read orchestration for the Site-AI operator console."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from functools import wraps
import os
from pathlib import Path
import shutil
import tempfile
from typing import ParamSpec, Protocol, TypeVar

from sqlalchemy.orm import Session

import aichiver.site_ai.console.payloads as payloads
import aichiver.site_ai.console.queries as queries
from aichiver.db.models.console import LlmJob
from aichiver.site_ai.authoring.review.proposals import (
    KnowledgePromotionRequest,
    KnowledgeProposalConflict,
    KnowledgeProposalStore,
)
from aichiver.site_ai.console.errors import (
    ConsoleConflict,
    ConsoleError,
    ConsoleInvalidRequest,
    ConsoleNotFound,
    ConsoleSnapshotUnavailable,
)
from aichiver.site_ai.package.layout import PackageLayout, default_package_layout
from aichiver.site_ai.source.contracts import PackageReleaseError
from aichiver.site_ai.source.exports import CommitExportStore
from aichiver.site_ai.source.repository.errors import PackageRepositoryError
from aichiver.site_ai.source.repository.store import PackageRepository
from aichiver.site_ai.workflow.delete.store import PackageDeleteStore
from aichiver.site_ai.workflow.proposals import (
    KnowledgeProposalError,
    KnowledgeProposalIdentity,
)
from aichiver.site_ai.workflow.review import ReviewResult
from aichiver.site_ai.workflow.state import (
    ACTION_ACCEPT,
    ACTION_MODIFY,
    ACTION_REJECT,
    OP_CREATE,
    OP_REPAIR,
    OP_SELECT,
    PACKAGE_ACTIVE,
    PACKAGE_STATES,
    JobSnapshot,
    WorkflowConflict,
    WorkflowInvariantError,
    WorkflowNotFound,
)
from aichiver.site_ai.workflow.store.store import WorkflowStore

_P = ParamSpec("_P")
_R = TypeVar("_R")
_SnapshotRule = tuple[tuple[type[Exception], ...], str]
_SNAPSHOT_ERRORS = (
    PackageReleaseError,
    PackageRepositoryError,
)

_CANDIDATE_SNAPSHOT: _SnapshotRule = ((PackageRepositoryError,), "candidate")
_CANDIDATE_DIFF_SNAPSHOT: _SnapshotRule = (
    _SNAPSHOT_ERRORS,
    "candidate diff",
)
_PACKAGE_SNAPSHOT: _SnapshotRule = (
    (PackageReleaseError, PackageRepositoryError),
    "package",
)
def _console_boundary(
    *snapshot_rules: _SnapshotRule,
) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]:
    def decorate(method: Callable[_P, _R]) -> Callable[_P, _R]:
        @wraps(method)
        def guarded(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            try:
                return method(*args, **kwargs)
            except ConsoleError:
                raise
            except (WorkflowNotFound, LookupError) as exc:
                raise ConsoleNotFound(str(exc)) from exc
            except (
                KnowledgeProposalConflict,
                WorkflowConflict,
                WorkflowInvariantError,
            ) as exc:
                raise ConsoleConflict(str(exc)) from exc
            except KnowledgeProposalError as exc:
                raise ConsoleInvalidRequest(str(exc)) from exc
            except _SNAPSHOT_ERRORS as exc:
                for error_types, kind in snapshot_rules:
                    if isinstance(exc, error_types):
                        raise ConsoleSnapshotUnavailable(kind) from exc
                raise
            except ValueError as exc:
                raise ConsoleInvalidRequest(str(exc)) from exc

        return guarded

    return decorate


class WorkflowCommands(Protocol):
    def accept(
        self,
        job_id: int,
        *,
        expected_commit_oid: str,
        expected_review_epoch: int,
    ) -> ReviewResult: ...

    def modify(
        self,
        job_id: int,
        *,
        instruction: str,
        expected_commit_oid: str | None,
        expected_review_epoch: int,
    ) -> ReviewResult: ...

    def reject(
        self,
        job_id: int,
        *,
        expected_commit_oid: str,
        expected_review_epoch: int,
    ) -> ReviewResult: ...

    def cancel(self, job_id: int) -> JobSnapshot: ...


class SiteAiConsoleService:
    """Expose current coordination state without creating a second workflow."""

    def __init__(
        self,
        *,
        knowledge_proposals: KnowledgeProposalStore,
        layout: PackageLayout | None = None,
        repository: PackageRepository | None = None,
        exports: CommitExportStore | None = None,
        command_provider: Callable[[], WorkflowCommands] | None = None,
    ) -> None:
        self.layout = layout or default_package_layout()
        self.repository = repository or PackageRepository(self.layout)
        if self.repository.layout != self.layout:
            raise ValueError("console repository and layout must agree")
        self.exports = exports or CommitExportStore(self.layout, self.repository)
        if self.exports.repository is not self.repository:
            raise ValueError("console exports and repository must agree")
        if not isinstance(knowledge_proposals, KnowledgeProposalStore):
            raise TypeError("knowledge_proposals must be KnowledgeProposalStore")
        if knowledge_proposals.root != self.layout.knowledge_proposals:
            raise ValueError("console knowledge proposals and layout must agree")
        self.knowledge_proposals = knowledge_proposals
        self._command_provider = command_provider

    @_console_boundary()
    def list_packages(
        self,
        db: Session,
        *,
        status: str | None,
        before_id: int | None,
        limit: int,
    ) -> payloads.Page:
        if status is not None and status not in PACKAGE_STATES:
            raise WorkflowInvariantError(f"unknown package state: {status!r}")
        result = queries.list_package_records(
            db,
            active=None if status is None else status == PACKAGE_ACTIVE,
            before_id=before_id,
            limit=limit,
        )
        return payloads.Page(
            items=[
                payloads.package_payload(
                    record.row,
                    current_count=record.current_count,
                    pending_count=record.pending_count,
                )
                for record in result.rows
            ],
            has_more=result.has_more,
            next_id=(
                int(result.rows[-1].row.id) if result.has_more and result.rows else None
            ),
        )

    @_console_boundary()
    def package(self, db: Session, package_id: int) -> dict[str, object]:
        record = queries.package_record(db, package_id)
        return payloads.package_payload(
            record.row,
            current_count=record.current_count,
            pending_count=record.pending_count,
        )

    @_console_boundary()
    def list_jobs(
        self,
        db: Session,
        *,
        before_id: int | None,
        limit: int,
    ) -> payloads.Page:
        result = queries.list_job_rows(db, before_id=before_id, limit=limit)
        return payloads.Page(
            items=[payloads.job_payload(row) for row in result.rows],
            has_more=result.has_more,
            next_id=(
                int(result.rows[-1].id) if result.has_more and result.rows else None
            ),
        )

    @_console_boundary()
    def job(self, db: Session, job_id: int) -> dict[str, object]:
        row = queries.require_job(db, job_id)
        return payloads.job_payload(row)

    @_console_boundary()
    def inspect_knowledge_proposal(
        self,
        db: Session,
        *,
        job_id: int,
        apex_domain_id: int,
        candidate_commit_oid: str,
        review_epoch: int,
        expected_manifest_sha256: str | None,
    ) -> dict[str, object]:
        identity = KnowledgeProposalIdentity(
            job_id=job_id,
            apex_domain_id=apex_domain_id,
            candidate_commit_oid=candidate_commit_oid,
            review_epoch=review_epoch,
        )
        return self._knowledge_review_operation(
            db,
            lambda workflow: self.knowledge_proposals.inspect(
                workflow,
                identity,
                expected_manifest_sha256=expected_manifest_sha256,
            ),
        )

    @_console_boundary()
    def promote_knowledge_proposal(
        self,
        db: Session,
        *,
        job_id: int,
        apex_domain_id: int,
        candidate_commit_oid: str,
        review_epoch: int,
        manifest_sha256: str,
        candidate_path: str,
        candidate_sha256: str,
        approved_path: str,
        reviewed_content: str,
        expected_approved_sha256: str | None,
        reviewed_generic_attestation: bool,
    ) -> dict[str, object]:
        identity = KnowledgeProposalIdentity(
            job_id=job_id,
            apex_domain_id=apex_domain_id,
            candidate_commit_oid=candidate_commit_oid,
            review_epoch=review_epoch,
        )
        if reviewed_generic_attestation is not True:
            raise KnowledgeProposalError(
                "generic knowledge review attestation is required"
            )
        promotion = KnowledgePromotionRequest(
            identity=identity,
            manifest_sha256=manifest_sha256,
            candidate_path=candidate_path,
            candidate_sha256=candidate_sha256,
            approved_path=approved_path,
            reviewed_content=reviewed_content,
            expected_approved_sha256=expected_approved_sha256,
            reviewed_generic_attestation=True,
        )
        return self._knowledge_review_operation(
            db,
            lambda workflow: self.knowledge_proposals.promote(
                workflow,
                promotion,
            ),
        )

    def _knowledge_review_operation(
        self,
        db: Session,
        operation: Callable[[WorkflowStore], dict[str, object]],
    ) -> dict[str, object]:
        workflow_store = WorkflowStore(db)
        try:
            try:
                result = operation(workflow_store)
            except KnowledgeProposalConflict:
                raise
            except (KnowledgeProposalError, OSError) as exc:
                raise ConsoleSnapshotUnavailable("knowledge proposal") from exc
            db.commit()
        except BaseException:
            db.rollback()
            raise
        return result

    @_console_boundary()
    def start_job(
        self,
        db: Session,
        *,
        apex_domain_id: int,
        operation: str,
        target_package_id: int | None,
        instruction: str | None,
    ) -> dict[str, object]:
        store = WorkflowStore(db)
        try:
            if operation == OP_SELECT:
                if target_package_id is not None:
                    raise WorkflowInvariantError(
                        "select chooses its package inside the LLM workflow"
                    )
                job = store.begin_apex_workflow(
                    apex_domain_id,
                    instruction=instruction,
                )
            elif operation == OP_REPAIR:
                if target_package_id is None:
                    raise WorkflowInvariantError("repair requires a target package")
                job = store.begin_repair(
                    apex_domain_id,
                    target_package_id,
                    instruction=instruction,
                )
            else:
                raise WorkflowInvariantError(
                    f"unknown workflow operation: {operation!r}"
                )
            db.commit()
        except BaseException:
            db.rollback()
            raise
        return payloads.receipt(job.job_id, job.state)

    @_console_boundary(_CANDIDATE_SNAPSHOT, _PACKAGE_SNAPSHOT)
    def review_job(
        self,
        *,
        job_id: int,
        action: str,
        expected_commit_oid: str | None,
        expected_review_epoch: int,
        instruction: str | None,
    ) -> dict[str, object]:
        if action != ACTION_MODIFY and instruction is not None:
            raise WorkflowInvariantError(
                "instruction is only valid for the modify action"
            )
        commands = self._commands()
        expected = (
            None
            if expected_commit_oid is None
            else self.repository.require_commit(expected_commit_oid)
        )
        if action == ACTION_MODIFY:
            if instruction is None:
                raise WorkflowInvariantError("modify requires an instruction")
            result = commands.modify(
                job_id,
                instruction=instruction,
                expected_commit_oid=expected,
                expected_review_epoch=expected_review_epoch,
            )
        elif action == ACTION_REJECT:
            if expected is None:
                raise WorkflowInvariantError("reject requires the candidate commit")
            result = commands.reject(
                job_id,
                expected_commit_oid=expected,
                expected_review_epoch=expected_review_epoch,
            )
        elif action == ACTION_ACCEPT:
            if expected is None:
                raise WorkflowInvariantError("accept requires the candidate commit")
            result = commands.accept(
                job_id,
                expected_commit_oid=expected,
                expected_review_epoch=expected_review_epoch,
            )
        else:
            raise WorkflowInvariantError(f"unknown review action: {action!r}")
        return payloads.receipt(result.after.job_id, result.after.state)

    @_console_boundary(_CANDIDATE_SNAPSHOT)
    def cancel_job(self, *, job_id: int) -> dict[str, object]:
        job = self._commands().cancel(job_id)
        return payloads.receipt(job.job_id, job.state)

    def _commands(self) -> WorkflowCommands:
        if self._command_provider is None:
            raise RuntimeError("Site-AI workflow commands are unavailable")
        commands = self._command_provider()
        if commands is None:
            raise RuntimeError("Site-AI workflow commands are unavailable")
        return commands

    @_console_boundary()
    def start_delete(
        self,
        db: Session,
        *,
        package_id: int,
        replacements: Mapping[int, int],
    ) -> dict[str, object]:
        """Durably fence a package; the delete reconciler performs slow phases."""

        try:
            queries.require_package(db, package_id)
            fence = PackageDeleteStore(db).fence(package_id, replacements)
            db.commit()
        except BaseException:
            db.rollback()
            raise
        return payloads.receipt(fence.job.job_id, fence.job.state)

    @_console_boundary(_PACKAGE_SNAPSHOT)
    def package_files(
        self,
        db: Session,
        *,
        package_id: int,
        offset: int,
        limit: int,
    ) -> dict[str, object]:
        source, current_commit_oid = self._package_source(db, package_id)
        return payloads.package_file_list_payload(
            source,
            current_commit_oid,
            offset=offset,
            limit=limit,
        )

    @_console_boundary(_PACKAGE_SNAPSHOT)
    def package_file(
        self,
        db: Session,
        *,
        package_id: int,
        relative_path: str,
        offset: int,
        limit: int,
    ) -> dict[str, object]:
        normalized_path = payloads.normalize_relative_path(relative_path)
        source, current_commit_oid = self._package_source(db, package_id)
        return payloads.package_file_payload(
            source,
            current_commit_oid,
            normalized_path,
            offset=offset,
            limit=limit,
        )

    @_console_boundary(_CANDIDATE_SNAPSHOT)
    def candidate_files(
        self,
        db: Session,
        *,
        job_id: int,
        expected_commit_oid: str,
        offset: int,
        limit: int,
    ) -> dict[str, object]:
        with self._candidate_source(
            db,
            job_id,
            expected_commit_oid=expected_commit_oid,
        ) as (commit_oid, source, _row):
            return payloads.candidate_file_list_payload(
                source,
                commit_oid,
                offset=offset,
                limit=limit,
            )

    @_console_boundary(_CANDIDATE_SNAPSHOT)
    def candidate_file(
        self,
        db: Session,
        *,
        job_id: int,
        relative_path: str,
        expected_commit_oid: str,
        offset: int,
        limit: int,
    ) -> dict[str, object]:
        normalized_path = payloads.normalize_relative_path(relative_path)
        with self._candidate_source(
            db,
            job_id,
            expected_commit_oid=expected_commit_oid,
        ) as (commit_oid, source, _row):
            return payloads.candidate_file_payload(
                source,
                commit_oid,
                normalized_path,
                offset=offset,
                limit=limit,
            )

    @_console_boundary(_CANDIDATE_DIFF_SNAPSHOT)
    def candidate_diff(
        self,
        db: Session,
        *,
        job_id: int,
        expected_commit_oid: str,
        offset: int,
        limit: int,
    ) -> dict[str, object]:
        with self._candidate_source(
            db,
            job_id,
            expected_commit_oid=expected_commit_oid,
        ) as (commit_oid, candidate, row):
            if row.operation == OP_CREATE or row.target_package_id is None:
                base = None
                base_commit_oid = None
            else:
                base, base_commit_oid = self._package_source(
                    db,
                    int(row.target_package_id),
                )
            return payloads.candidate_diff_payload(
                base,
                candidate,
                candidate_commit_oid=commit_oid,
                base_commit_oid=base_commit_oid,
                offset=offset,
                limit=limit,
            )

    @contextmanager
    def _candidate_source(
        self,
        db: Session,
        job_id: int,
        *,
        expected_commit_oid: str,
    ) -> Iterator[tuple[str, Path, LlmJob]]:
        row = queries.require_job(db, job_id)
        if row.candidate_commit_oid is None:
            raise WorkflowConflict("candidate is no longer current; reload the review")
        commit = self.repository.require_commit(row.candidate_commit_oid)
        claim_epoch = int(row.claim_epoch)
        if expected_commit_oid != commit:
            raise WorkflowConflict("candidate commit changed; reload the review")
        if self.repository.candidate_commit(str(row.id), claim_epoch) != commit:
            raise WorkflowConflict(
                "candidate commit ref is not coordinated with the job"
            )
        temporary = Path(tempfile.mkdtemp(prefix="aichiver-console-candidate-"))
        try:
            exported = self.repository.export_commit(commit, temporary / "source")
            yield commit, exported.source, row
            db.refresh(row)
            if (
                row.candidate_commit_oid != commit
                or int(row.claim_epoch) != claim_epoch
            ):
                raise WorkflowConflict("candidate commit changed; reload the review")
        finally:
            _remove_export(temporary)

    def _package_source(
        self,
        db: Session,
        package_id: int,
    ) -> tuple[Path, str | None]:
        row = queries.require_package(db, package_id)
        current = row.current_commit_oid
        if package_id == 0:
            if current is not None:
                raise WorkflowInvariantError("Package 0 must not have a current commit")
            source = self.layout.default_package_root
            if not source.is_dir() or source.is_symlink():
                raise PackageReleaseError("Package 0 deployment source is unavailable")
            return source, None
        if current is None:
            raise WorkflowConflict("package has no current commit")
        exported = self.exports.materialize(
            package_id=package_id,
            commit_oid=current,
        )
        return exported.source, exported.revision


def _remove_export(root: Path) -> None:
    if not root.is_dir() or root.is_symlink():
        return
    try:
        for directory, _names, _files in os.walk(root):
            os.chmod(directory, 0o700)
        shutil.rmtree(root)
    except OSError as exc:
        raise PackageRepositoryError("candidate review export cleanup failed") from exc


__all__ = ["SiteAiConsoleService", "WorkflowCommands"]
