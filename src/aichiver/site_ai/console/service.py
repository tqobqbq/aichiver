"""Command and read orchestration for the Site-AI operator console."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import wraps
from typing import ParamSpec, Protocol, TypeVar

from sqlalchemy.orm import Session

import aichiver.site_ai.console.payloads as payloads
import aichiver.site_ai.console.queries as queries
from aichiver.site_ai.console.errors import (
    ConsoleConflict,
    ConsoleError,
    ConsoleInvalidRequest,
    ConsoleNotFound,
    ConsoleSnapshotUnavailable,
)
from aichiver.site_ai.package.layout import PackageLayout, default_package_layout
from aichiver.site_ai.package.tree import PackageTree, PackageTreeError
from aichiver.site_ai.source.candidates.models import CandidateStoreError
from aichiver.site_ai.source.candidates.store import CandidateStore
from aichiver.site_ai.source.contracts import PackageReleaseError
from aichiver.site_ai.source.releases.store import PackageReleaseStore
from aichiver.site_ai.source.repository.errors import PackageRepositoryError
from aichiver.site_ai.source.repository.store import PackageRepository
from aichiver.site_ai.workflow.delete.store import PackageDeleteStore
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
    CandidateStoreError,
    PackageReleaseError,
    PackageRepositoryError,
    PackageTreeError,
)

_CANDIDATE_SNAPSHOT: _SnapshotRule = ((CandidateStoreError,), "candidate")
_CANDIDATE_BROWSER_SNAPSHOT: _SnapshotRule = (
    (CandidateStoreError, PackageTreeError),
    "candidate",
)
_CANDIDATE_DIFF_SNAPSHOT: _SnapshotRule = (
    _SNAPSHOT_ERRORS,
    "candidate diff",
)
_PACKAGE_SNAPSHOT: _SnapshotRule = (
    (PackageReleaseError, PackageRepositoryError, PackageTreeError),
    "package",
)
_PACKAGE_PUBLICATION_SNAPSHOT: _SnapshotRule = (
    (PackageRepositoryError,),
    "package publication base",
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
            except (WorkflowConflict, WorkflowInvariantError) as exc:
                raise ConsoleConflict(str(exc)) from exc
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
        expected_digest: str,
        expected_review_epoch: int,
    ) -> ReviewResult: ...

    def modify(
        self,
        job_id: int,
        *,
        instruction: str,
        expected_digest: str | None,
        expected_review_epoch: int,
    ) -> ReviewResult: ...

    def reject(
        self,
        job_id: int,
        *,
        expected_digest: str,
        expected_review_epoch: int,
    ) -> ReviewResult: ...

    def cancel(self, job_id: int) -> JobSnapshot: ...


class SiteAiConsoleService:
    """Expose current coordination state without creating a second workflow."""

    def __init__(
        self,
        *,
        layout: PackageLayout | None = None,
        repository: PackageRepository | None = None,
        releases: PackageReleaseStore | None = None,
        candidates: CandidateStore | None = None,
        command_provider: Callable[[], WorkflowCommands] | None = None,
    ) -> None:
        self.layout = layout or default_package_layout()
        self.repository = repository or PackageRepository(self.layout)
        if self.repository.layout != self.layout:
            raise ValueError("console repository and layout must agree")
        self.releases = releases or PackageReleaseStore(
            self.layout,
            self.repository,
        )
        if self.releases.repository is not self.repository:
            raise ValueError("console releases and repository must agree")
        self.candidates = candidates or CandidateStore(self.layout.candidates)
        if self.candidates.root != self.layout.candidates:
            raise ValueError("console candidates and layout must agree")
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
                int(result.rows[-1].row.id)
                if result.has_more and result.rows
                else None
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

    @_console_boundary(_CANDIDATE_SNAPSHOT)
    def list_jobs(
        self,
        db: Session,
        *,
        before_id: int | None,
        limit: int,
    ) -> payloads.Page:
        result = queries.list_job_rows(db, before_id=before_id, limit=limit)
        return payloads.Page(
            items=[
                payloads.job_payload(
                    row,
                    review=self.candidates.reviewed(int(row.id)),
                )
                for row in result.rows
            ],
            has_more=result.has_more,
            next_id=(
                int(result.rows[-1].id)
                if result.has_more and result.rows
                else None
            ),
        )

    @_console_boundary(_CANDIDATE_SNAPSHOT)
    def job(self, db: Session, job_id: int) -> dict[str, object]:
        row = queries.require_job(db, job_id)
        return payloads.job_payload(
            row,
            review=self.candidates.reviewed(int(row.id)),
        )

    @_console_boundary(_PACKAGE_PUBLICATION_SNAPSHOT)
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
                # The rollback proof must exist before the coordination commit.
                self.repository.retain_publication_base(
                    target_package_id,
                    str(job.job_id),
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
        expected_digest: str | None,
        expected_review_epoch: int,
        instruction: str | None,
    ) -> dict[str, object]:
        if action != ACTION_MODIFY and instruction is not None:
            raise WorkflowInvariantError(
                "instruction is only valid for the modify action"
            )
        commands = self._commands()
        if action == ACTION_MODIFY:
            if instruction is None:
                raise WorkflowInvariantError("modify requires an instruction")
            result = commands.modify(
                job_id,
                instruction=instruction,
                expected_digest=expected_digest,
                expected_review_epoch=expected_review_epoch,
            )
        elif action == ACTION_REJECT:
            if expected_digest is None:
                raise WorkflowInvariantError("reject requires the candidate digest")
            result = commands.reject(
                job_id,
                expected_digest=expected_digest,
                expected_review_epoch=expected_review_epoch,
            )
        elif action == ACTION_ACCEPT:
            if expected_digest is None:
                raise WorkflowInvariantError("accept requires the candidate digest")
            result = commands.accept(
                job_id,
                expected_digest=expected_digest,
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
        queries.require_package(db, package_id)
        return payloads.file_list_payload(
            self._package_tree(package_id),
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
        queries.require_package(db, package_id)
        return payloads.file_payload(
            self._package_tree(package_id),
            normalized_path,
            offset=offset,
            limit=limit,
        )

    @_console_boundary(_CANDIDATE_BROWSER_SNAPSHOT)
    def candidate_files(
        self,
        db: Session,
        *,
        job_id: int,
        expected_digest: str,
        offset: int,
        limit: int,
    ) -> dict[str, object]:
        tree = self._candidate_tree(
            db,
            job_id,
            expected_digest=expected_digest,
        )
        return payloads.file_list_payload(tree, offset=offset, limit=limit)

    @_console_boundary(_CANDIDATE_BROWSER_SNAPSHOT)
    def candidate_file(
        self,
        db: Session,
        *,
        job_id: int,
        relative_path: str,
        expected_digest: str,
        offset: int,
        limit: int,
    ) -> dict[str, object]:
        normalized_path = payloads.normalize_relative_path(relative_path)
        return payloads.file_payload(
            self._candidate_tree(
                db,
                job_id,
                expected_digest=expected_digest,
            ),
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
        expected_digest: str,
        offset: int,
        limit: int,
    ) -> dict[str, object]:
        row = queries.require_job(db, job_id)
        candidate = self._candidate_tree(
            db,
            job_id,
            expected_digest=expected_digest,
        )
        base = (
            PackageTree.from_entries(())
            if row.operation == OP_CREATE or row.target_package_id is None
            else self._package_tree(int(row.target_package_id))
        )
        return payloads.candidate_diff_payload(
            base,
            candidate,
            offset=offset,
            limit=limit,
        )

    def _candidate_tree(
        self,
        db: Session,
        job_id: int,
        *,
        expected_digest: str,
    ) -> PackageTree:
        row = queries.require_job(db, job_id)
        if row.candidate_digest is None:
            raise WorkflowConflict("candidate is no longer current; reload the review")
        digest = str(row.candidate_digest)
        if expected_digest != digest:
            raise WorkflowConflict("candidate digest changed; reload the review")
        return self.candidates.tree(self.candidates.find(int(row.id), digest))

    def _package_tree(self, package_id: int) -> PackageTree:
        snapshot = self.releases.current(package_id)
        tree = PackageTree.capture(snapshot.source)
        tree.require_digest(snapshot.digest)
        return tree


__all__ = ["SiteAiConsoleService", "WorkflowCommands"]
