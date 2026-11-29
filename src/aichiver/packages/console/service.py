"""Command and read orchestration for the Site-AI operator console."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from migagent import FileRunStore
from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.authoring.conversations import ConversationAudit
from aichiver.authoring.execution_policy import ExecutionPolicy
from aichiver.authoring.state import (
    ACTION_ACCEPT,
    ACTION_MODIFY,
    ACTION_REJECT,
    OP_SELECT,
    STATE_AWAITING_REVIEW,
    WorkflowConflict,
    job_snapshot,
)
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.apex_identity import apex_hostnames
from aichiver.db.models import AuthoringWorkflow, LlmConversation
from aichiver.packages.console import payloads, queries
from aichiver.packages.layout import PackageLayout
from aichiver.packages.source.exports import CommitExportStore

if TYPE_CHECKING:
    from aichiver.authoring.jobs import WorkflowService


class SiteAiConsoleService:
    """Expose current coordination state without creating a second workflow."""

    def __init__(
        self, *, layout: PackageLayout, exports: CommitExportStore, workflow: WorkflowService,
    ) -> None:
        self.layout = layout
        self.exports = exports
        self.workflow = workflow
        self._audit: ConversationAudit | None = None

    @property
    def audit_root(self) -> Path:
        return self.workflow.generator.audit_root

    @property
    def conversation_audit(self) -> ConversationAudit:
        target = Path(self.audit_root).resolve()
        runner = getattr(getattr(self.workflow.generator, "executor", None), "runner", None)
        store = getattr(runner, "run_store", None)
        if isinstance(store, FileRunStore) and store.run_root == target:
            if self._audit is None or self._audit.store is not store:
                self._audit = ConversationAudit(store)
            return self._audit
        if self._audit is None or self._audit.root != target:
            self._audit = ConversationAudit(target)
        return self._audit

    def start_conversation(self, db: Session, *, package_id: int, instruction: str) -> dict[str, object]:
        job = AuthoringJobRepository(db).begin_repair(
            None, package_id, instruction=instruction, conversation_mode="new",
        )
        db.commit()
        return {**payloads.receipt(job.job_id, job.state), "conversation_id": job.conversation_id}

    def send_message(
        self, db: Session, *, conversation_id: int, instruction: str, expected_job_id: int,
        expected_commit_oid: str | None = None, expected_review_epoch: int | None = None,
    ) -> dict[str, object]:
        if db.get(LlmConversation, conversation_id) is None:
            raise LookupError("conversation does not exist")
        latest = db.scalar(select(AuthoringWorkflow).where(
            AuthoringWorkflow.conversation_id == conversation_id,
        ).order_by(AuthoringWorkflow.id.desc()).limit(1))
        if latest is None or latest.id != expected_job_id:
            raise WorkflowConflict("conversation changed; reload before sending")
        if latest.state == STATE_AWAITING_REVIEW:
            if expected_commit_oid is None or expected_review_epoch is None:
                raise WorkflowConflict("reload the candidate before continuing its review")
            # The existing review controller owns its transaction and serializes
            # against the worker that is finishing the current turn.
            db.rollback()
            job = self.workflow.modify(
                expected_job_id, instruction=instruction,
                expected_commit_oid=expected_commit_oid, expected_review_epoch=expected_review_epoch,
                conversational=True,
            )
        else:
            job = AuthoringJobRepository(db).continue_conversation(
                conversation_id, instruction=instruction, expected_job_id=expected_job_id,
            )
            db.commit()
        return {**payloads.receipt(job.job_id, job.state), "conversation_id": job.conversation_id}

    def list_packages(
        self, db: Session, *, before_id: int | None, limit: int, offset: int = 0,
        q: str = "", match: str = "exact",
    ) -> queries.RowPage[dict[str, object]]:
        result = queries.list_package_records(db, before_id=before_id, limit=limit, offset=offset, q=q, match=match)
        return queries.RowPage(
            rows=[payloads.package_payload(record) for record in result.rows],
            has_more=result.has_more,
            next_id=result.next_id,
        )

    def package(self, db: Session, package_id: int) -> dict[str, object]:
        return payloads.package_payload(queries.package_record(db, package_id))

    def list_jobs(self, db: Session, *, before_id: int | None, limit: int, state: str | None = None,
                  offset: int = 0, q: str = "", match: str = "exact", search_by: str = "job") -> queries.RowPage[dict[str, object]]:
        result = queries.list_job_rows(db, before_id=before_id, limit=limit, state=state, offset=offset, q=q, match=match, search_by=search_by)
        policy = self.workflow.execution_policy() if any(row.state == STATE_AWAITING_REVIEW for row in result.rows) else None
        names = apex_hostnames(db, (
            identity for row in result.rows for identity in
            ([row.apex_domain_id] if row.apex_domain_id is not None else []) + [entry["apex_domain_id"] for entry in row.apex_bindings or ()]
        ))
        return queries.RowPage(
            rows=[self._job_payload(row, policy=policy, apex_names=names) for row in result.rows],
            has_more=result.has_more,
            next_id=result.next_id,
        )

    def job(self, db: Session, job_id: int) -> dict[str, object]:
        row = queries.require_job(db, job_id)
        names = apex_hostnames(db, ([row.apex_domain_id] if row.apex_domain_id is not None else []) + [entry["apex_domain_id"] for entry in row.apex_bindings or ()])
        return self._job_payload(row, apex_names=names, detail=True)

    def _job_payload(
        self, row: AuthoringWorkflow, *, apex_names: Mapping[int, str],
        policy: ExecutionPolicy | None = None, detail: bool = False,
    ) -> dict[str, object]:
        job = job_snapshot(row)
        project = payloads.job_detail_payload if detail else payloads.job_payload
        return project(
            row,
            automatic_review=job.state == STATE_AWAITING_REVIEW and self.workflow.automatic_review(job, policy),
            resumable=self.workflow.resumable(job),
            apex_names=apex_names,
        )

    def start_job(
        self, db: Session, *, apex_domain_id: int, operation: str,
        target_package_id: int | None, instruction: str | None,
    ) -> dict[str, object]:
        store = AuthoringJobRepository(db)
        if operation == OP_SELECT:
            job = store.begin_apex_workflow(apex_domain_id, instruction=instruction)
        else:
            job = store.begin_repair(apex_domain_id, target_package_id, instruction=instruction)
        db.commit()
        return payloads.receipt(job.job_id, job.state)

    def review_job(
        self, *, job_id: int, action: str, expected_commit_oid: str,
        expected_review_epoch: int, instruction: str | None,
    ) -> dict[str, object]:
        review = {
            ACTION_ACCEPT: self.workflow.accept,
            ACTION_REJECT: self.workflow.reject,
            ACTION_MODIFY: self.workflow.modify,
        }[action]
        options = {"instruction": instruction} if action == ACTION_MODIFY else {}
        job = review(
            job_id, expected_commit_oid=expected_commit_oid,
            expected_review_epoch=expected_review_epoch, **options,
        )
        return payloads.receipt(job.job_id, job.state)

    def submit_human(
        self,
        *,
        job_id: int,
        revision: int,
        structured_output: dict[str, object],
        actor: str = "human",
        expected_commit_oid: str | None = None,
    ) -> dict[str, object]:
        job = self.workflow.submit_human(
            job_id,
            revision=revision,
            structured_output=structured_output,
            actor=actor,
            expected_commit_oid=expected_commit_oid,
        )
        return payloads.receipt(job.job_id, job.state)

    def cancel_job(self, *, job_id: int) -> dict[str, object]:
        job = self.workflow.cancel(job_id)
        return payloads.receipt(job.job_id, job.state)

    def resume_job(self, *, job_id: int) -> dict[str, object]:
        job = self.workflow.resume_failed(job_id)
        return payloads.receipt(job.job_id, job.state)

    def delete_package(self, *, package_id: int) -> dict[str, object]:
        return self.workflow.delete_package(package_id)

    def package_files(self, db: Session, *, package_id: int, offset: int, limit: int) -> dict[str, object]:
        source, commit = self._package_source(db, package_id)
        return payloads.file_list_payload(
            source, identity_key="current_commit_oid", commit_oid=commit, offset=offset, limit=limit,
        )

    def package_file(
        self, db: Session, *, package_id: int, relative_path: str, offset: int, limit: int,
    ) -> dict[str, object]:
        source, commit = self._package_source(db, package_id)
        return payloads.file_payload(
            source, relative_path, identity_key="current_commit_oid", commit_oid=commit,
            offset=offset, limit=limit,
        )

    def candidate_files(
        self, db: Session, *, job_id: int, expected_commit_oid: str, offset: int, limit: int,
    ) -> dict[str, object]:
        source = self._candidate_source(db, job_id, expected_commit_oid)
        return payloads.file_list_payload(
            source, identity_key="candidate_commit_oid", commit_oid=expected_commit_oid,
            offset=offset, limit=limit,
        )

    def candidate_file(
        self, db: Session, *, job_id: int, relative_path: str, expected_commit_oid: str,
        offset: int, limit: int,
    ) -> dict[str, object]:
        source = self._candidate_source(db, job_id, expected_commit_oid)
        return payloads.file_payload(
            source, relative_path, identity_key="candidate_commit_oid",
            commit_oid=expected_commit_oid, offset=offset, limit=limit,
        )

    def candidate_diff(
        self, db: Session, *, job_id: int, expected_commit_oid: str, offset: int, limit: int,
    ) -> dict[str, object]:
        row = self._require_candidate(db, job_id, expected_commit_oid)
        base_commit = row.base_commit_oid
        return payloads.candidate_diff_payload(
            self.exports.repository, candidate_commit_oid=expected_commit_oid,
            base_commit_oid=base_commit, offset=offset, limit=limit,
        )

    def _candidate_source(self, db: Session, job_id: int, expected_commit_oid: str) -> Path:
        row = self._require_candidate(db, job_id, expected_commit_oid)
        return self.exports.materialize(
            package_id=row.target_package_id, commit_oid=expected_commit_oid,
        ).source

    def _require_candidate(self, db: Session, job_id: int, expected_commit_oid: str) -> AuthoringWorkflow:
        row = queries.require_job(db, job_id)
        if row.candidate_commit_oid != expected_commit_oid or row.target_package_id is None:
            raise WorkflowConflict("candidate commit changed; reload the review")
        return row

    def _package_source(self, db: Session, package_id: int) -> tuple[Path, str | None]:
        commit = self._package_commit(db, package_id)
        if commit is None:
            return self.layout.default_package_root, None
        return self.exports.materialize(package_id=package_id, commit_oid=commit).source, commit

    def _package_commit(self, db: Session, package_id: int) -> str | None:
        commit = queries.require_package(db, package_id).current_commit_oid
        if commit is None and package_id != 0:
            raise WorkflowConflict("package has no current commit")
        return commit


__all__ = ["SiteAiConsoleService"]
