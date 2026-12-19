"""Command and read orchestration for the Site-AI operator console."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from aichiver.authoring.state import (
    OP_SELECT,
    WorkflowConflict,
    job_snapshot,
)
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.apex_identity import apex_hostnames
from aichiver.db.models import AuthoringWorkflow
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

    @property
    def audit_root(self) -> Path:
        return self.workflow.generator.audit_root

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
        names = apex_hostnames(db, (
            identity for row in result.rows for identity in
            ([row.apex_domain_id] if row.apex_domain_id is not None else []) + [entry["apex_domain_id"] for entry in row.apex_bindings or ()]
        ))
        return queries.RowPage(
            rows=[self._job_payload(row, apex_names=names) for row in result.rows],
            has_more=result.has_more,
            next_id=result.next_id,
        )

    def job(self, db: Session, job_id: int) -> dict[str, object]:
        row = queries.require_job(db, job_id)
        names = apex_hostnames(db, ([row.apex_domain_id] if row.apex_domain_id is not None else []) + [entry["apex_domain_id"] for entry in row.apex_bindings or ()])
        return self._job_payload(row, apex_names=names, detail=True)

    def _job_payload(
        self, row: AuthoringWorkflow, *, apex_names: Mapping[int, str],
        detail: bool = False,
    ) -> dict[str, object]:
        job = job_snapshot(row)
        project = payloads.job_detail_payload if detail else payloads.job_payload
        return project(
            row,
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
            raise WorkflowConflict("candidate commit changed; reload the job")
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
