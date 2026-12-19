"""Stopped-server reclamation of package-store garbage against committed database facts.

The coordinator leadership excludes a running server, so no export, frontend or
candidate workspace is being written while this pass runs.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.authoring.state import STATE_FAILED, TERMINAL_JOB_STATES
from aichiver.db.models import AuthoringWorkflow, SiteAiPackage
from aichiver.packages.frontend.storage import FrontendReleaseStorage
from aichiver.packages.layout import default_package_layout
from aichiver.packages.source.exports import CommitExportStore
from aichiver.packages.source.current import PACKAGE_ZERO_REVISION
from aichiver.packages.source.repository import PackageRepository
from aichiver.packages.source.workspaces import CandidateWorkspaceStore

UNREACHABLE_GRACE = timedelta(days=14)


class PackageStoreMaintenance:
    def __init__(
        self, *, session_factory: Callable[[], Session], repository: PackageRepository,
        exports: CommitExportStore, workspaces: CandidateWorkspaceStore,
        frontend_storage: FrontendReleaseStorage,
    ) -> None:
        self._session_factory = session_factory
        self._repository = repository
        self._exports = exports
        self._workspaces = workspaces
        self._frontend = frontend_storage
        self._cleaned: list[str] = []
        self._failed: list[str] = []

    def run(self) -> dict[str, object]:
        with self._session_factory() as db:
            current = dict(db.execute(
                select(SiteAiPackage.id, SiteAiPackage.current_commit_oid).where(
                    SiteAiPackage.current_commit_oid.is_not(None)
                )
            ).all())
            frontends = dict(db.execute(
                select(SiteAiPackage.id, SiteAiPackage.current_commit_oid).where(
                    SiteAiPackage.frontend_registered_name.is_not(None)
                )
            ).all())
            package_zero = db.get(SiteAiPackage, 0)
            if package_zero is not None and package_zero.current_commit_oid is None:
                frontends[0] = PACKAGE_ZERO_REVISION
            jobs = db.execute(
                select(AuthoringWorkflow.id, AuthoringWorkflow.claim_epoch,
                       AuthoringWorkflow.candidate_commit_oid, AuthoringWorkflow.state).where(
                    AuthoringWorkflow.state.not_in(TERMINAL_JOB_STATES)
                )
            ).all()
            unfinished = {job_id: epoch for job_id, epoch, _, state in jobs if state != STATE_FAILED}
            failed = {job_id for job_id, _, _, state in jobs if state == STATE_FAILED}
            candidates = {commit for _, _, commit, _ in jobs if commit is not None}
        required = set(current.values()) | candidates
        self._reclaim_workspaces(unfinished, failed)
        self._reclaim_job_refs(unfinished, required)
        self._reclaim_exports(required)
        self._reclaim_frontends(frontends)
        with self._step("git garbage collection"):
            self._repository.collect_garbage(prune_before=datetime.now(UTC) - UNREACHABLE_GRACE)
        return {
            "status": "incomplete" if self._failed else "completed",
            "cleaned": self._cleaned,
            "failed": self._failed,
        }

    def _reclaim_workspaces(self, unfinished: dict[int, int], failed: set[int]) -> None:
        for job_id in self._workspaces.job_ids():
            with self._step(f"claim workspace of job {job_id}"):
                if job_id in unfinished:
                    for epoch in self._workspaces.discard_other_claims(
                        job_id, keep_claim_epoch=unfinished[job_id]
                    ):
                        self._cleaned.append(f"claim index of workflow {job_id} epoch {epoch}")
                elif job_id not in failed or not self._workspaces.recovery_available(job_id):
                    self._workspaces.discard_job(job_id)
                    self._cleaned.append(f"claim workspace of job {job_id}")

    def _reclaim_job_refs(self, unfinished: dict[int, int], required: set[str]) -> None:
        with self._step("job claim refs"):
            revision_tips = {commit for _ref, commit in self._repository.revision_refs()}
            stale = [
                ref for ref, commit in self._repository.job_claim_refs()
                if unfinished.get(int(ref.split("/")[2])) != int(ref.split("/")[3])
                and (commit not in required or commit in revision_tips)
            ]
            self._repository.delete_refs(stale)
            self._cleaned.extend(stale)

    def _reclaim_exports(self, required: set[str]) -> None:
        # Exports are rebuildable from Git; dot-prefixed names are interrupted staging.
        for package_id, path in self._exports.entries():
            if path.name not in required:
                with self._step(f"source export {path}"):
                    self._exports.discard_path(package_id, path)
                    self._cleaned.append(f"source export {path}")

    def _reclaim_frontends(self, current: dict[int, str]) -> None:
        for package_id in self._frontend.package_ids():
            for revision in self._frontend.revisions(package_id):
                if current.get(package_id) != revision:
                    with self._step(f"frontend {package_id}/{revision}"):
                        self._frontend.discard(package_id, revision)
                        self._cleaned.append(f"frontend {package_id}/{revision}")

    @contextmanager
    def _step(self, label: str) -> Iterator[None]:
        """Record one failure and continue: a rerun finishes the rest."""
        try:
            yield
        except Exception as exc:
            self._failed.append(f"{label}: {type(exc).__name__}: {exc}")


def build_package_store_maintenance(session_factory: Callable[[], Session]) -> PackageStoreMaintenance:
    layout = default_package_layout()
    layout.ensure_directories()
    repository = PackageRepository(layout)
    repository.ensure()
    return PackageStoreMaintenance(
        session_factory=session_factory, repository=repository,
        exports=CommitExportStore(layout, repository),
        workspaces=CandidateWorkspaceStore(layout),
        frontend_storage=FrontendReleaseStorage(layout.frontend_releases),
    )


__all__ = ["PackageStoreMaintenance", "build_package_store_maintenance"]
