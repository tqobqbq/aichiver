"""Command and read orchestration for the Site-AI operator console."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

import aichiver.packages.console.payloads as payloads
import aichiver.packages.console.queries as queries
from aichiver.authoring.state import (
    ACTION_ACCEPT,
    ACTION_MODIFY,
    ACTION_REJECT,
    OP_CREATE,
    OP_SELECT,
    WorkflowConflict,
    WorkflowInvariantError,
)
from aichiver.authoring.store import AuthoringJobRepository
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

    def list_packages(
        self, db: Session, *, status: str | None, before_id: int | None, limit: int,
    ) -> payloads.Page:
        result = queries.list_package_records(
            db, status=status,
            before_id=before_id, limit=limit,
        )
        return payloads.Page(
            items=[
                payloads.package_payload(
                    record.row, current_count=record.current_count, pending_count=record.pending_count, state=record.state, has_writer=record.has_writer,
                )
                for record in result.rows
            ],
            has_more=result.has_more,
            next_id=result.rows[-1].row.id if result.has_more else None,
        )

    def package(self, db: Session, package_id: int) -> dict[str, object]:
        record = queries.package_record(db, package_id)
        return payloads.package_payload(
            record.row, current_count=record.current_count, pending_count=record.pending_count, state=record.state, has_writer=record.has_writer,
        )

    def list_jobs(self, db: Session, *, before_id: int | None, limit: int) -> payloads.Page:
        result = queries.list_job_rows(db, before_id=before_id, limit=limit)
        return payloads.Page(
            items=[payloads.job_payload(row) for row in result.rows],
            has_more=result.has_more,
            next_id=result.rows[-1].id if result.has_more else None,
        )

    def job(self, db: Session, job_id: int) -> dict[str, object]:
        return payloads.job_payload(queries.require_job(db, job_id))

    def start_job(
        self, db: Session, *, apex_domain_id: int, operation: str,
        target_package_id: int | None, instruction: str | None,
    ) -> dict[str, object]:
        store = AuthoringJobRepository(db)
        if operation == OP_SELECT:
            if target_package_id is not None:
                raise WorkflowInvariantError("select chooses its package inside the LLM workflow")
            job = store.begin_apex_workflow(apex_domain_id, instruction=instruction)
        else:
            if target_package_id is None:
                raise WorkflowInvariantError("repair requires a target package")
            job = store.begin_repair(apex_domain_id, target_package_id, instruction=instruction)
        db.commit()
        return payloads.receipt(job.job_id, job.state)

    def review_job(
        self, *, job_id: int, action: str, expected_commit_oid: str,
        expected_review_epoch: int, instruction: str | None,
    ) -> dict[str, object]:
        if (action == ACTION_MODIFY) != (instruction is not None):
            raise WorkflowInvariantError("an instruction is required for, and only for, modify")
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
        row = queries.require_job(db, job_id)
        if row.candidate_commit_oid != expected_commit_oid or row.target_package_id is None:
            raise WorkflowConflict("candidate commit changed; reload the review")
        base_commit = None if row.operation == OP_CREATE else self._package_commit(db, row.target_package_id)
        return payloads.candidate_diff_payload(
            self.exports.repository, candidate_commit_oid=expected_commit_oid,
            base_commit_oid=base_commit, offset=offset, limit=limit,
        )

    def _candidate_source(self, db: Session, job_id: int, expected_commit_oid: str) -> Path:
        row = queries.require_job(db, job_id)
        if row.candidate_commit_oid != expected_commit_oid or row.target_package_id is None:
            raise WorkflowConflict("candidate commit changed; reload the review")
        return self.exports.materialize(
            package_id=row.target_package_id, commit_oid=expected_commit_oid,
        ).source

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
