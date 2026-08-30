"""Terminal asset cleanup and conservative cache reconciliation."""

from __future__ import annotations

from aichiver.site_ai.workflow.runner.models import (
    StorageReconcileFailure,
    StorageReconcileReport,
    WorkflowRunnerError,
)
from aichiver.site_ai.workflow.state import (
    OP_CREATE,
    STATE_ABORTING,
    STATE_CANCELING,
    STATE_REJECTING,
    ClaimToken,
    JobSnapshot,
    WorkflowConflict,
)


_TERMINAL_SETTLERS = {
    STATE_CANCELING: "settle_cancel",
    STATE_ABORTING: "settle_abort",
    STATE_REJECTING: "settle_rejection",
}


class _CleanupOperations:
    def _run_cleanup(self, job_id: int, state: str) -> None:
        settler_name = _TERMINAL_SETTLERS.get(state)
        if settler_name is None:
            raise WorkflowRunnerError(f"unsupported cleanup state: {state!r}")
        observed = self._read(lambda store: store.get_job(job_id))
        if observed.target_package_id is None:
            lease = self._take_claim(job_id, states=(state,))
            with self._claim_heartbeat(lease.token) as heartbeat:
                self._cleanup_terminal_assets(lease.job)
                heartbeat.stop()
                self._settle_terminal(lease.token, settler_name)
            return

        with self._target_claim(
            job_id,
            states=(state,),
        ) as (lease, heartbeat, _asset_lease):
            self._write(
                lambda store: store.assert_asset_fence(
                    lease.token,
                    expected_state=state,
                )
            )
            self._cleanup_terminal_assets(lease.job)
            heartbeat.stop()
            self._settle_terminal(lease.token, settler_name)

    def _cleanup_terminal_assets(self, job: JobSnapshot) -> None:
        claim_commits = {
            commit
            for _ref, commit in self.repository.job_claim_refs(job.job_id)
        }
        if job.candidate_commit_oid is not None:
            claim_commits.add(job.candidate_commit_oid)
        package_id = job.target_package_id
        if package_id is not None:
            if job.operation == OP_CREATE:
                self.exports.discard_package(package_id)
                self.repository.layout.discard_package_resources(package_id)
                for _ref, commit in self.repository.revision_refs(package_id):
                    self.repository.delete_revision(package_id, commit)
            else:
                coordination = self._read(
                    lambda store: store.lock_package_coordination(package_id)
                )
                current = (
                    None
                    if coordination is None
                    else coordination.current_commit_oid
                )
                for commit in sorted(claim_commits - {current}):
                    self.exports.discard(
                        package_id=package_id,
                        commit_oid=commit,
                    )
                    self.repository.delete_revision(package_id, commit)
        self.repository.delete_job_claim_refs(job.job_id)
        self.workspaces.discard_job(job.job_id)
        self.knowledge_proposals.discard_job(job.job_id)

    def _settle_terminal(self, token: ClaimToken, settler_name: str) -> None:
        def settle(store):
            settler = getattr(store, settler_name)
            return settler(token)

        self._write(settle)

    def reconcile_storage(self) -> StorageReconcileReport:
        jobs = self._read(lambda store: store.list_jobs())
        packages = self._read(lambda store: store.list_package_coordination())
        live_jobs = {job.job_id for job in jobs}
        live_packages = {package.package_id for package in packages}
        removed_refs: list[tuple[int, str]] = []
        removed_exports: list[tuple[int, str]] = []
        removed_workspaces: list[int] = []
        restored: list[tuple[int, str]] = []
        failures: list[StorageReconcileFailure] = []

        orphan_updating = tuple(
            package.package_id
            for package in packages
            if package.status == "updating" and not package.writer_job_ids
        )

        for package in packages:
            commit = package.current_commit_oid
            if commit is None:
                continue
            try:
                self.repository.retain_revision(package.package_id, commit)
                try:
                    self.exports.locate(
                        package_id=package.package_id,
                        commit_oid=commit,
                    )
                except BaseException:
                    self.exports.materialize(
                        package_id=package.package_id,
                        commit_oid=commit,
                    )
                    restored.append((package.package_id, commit))
            except BaseException as exc:
                failures.append(
                    StorageReconcileFailure(
                        f"package:{package.package_id}:current:{commit}",
                        exc,
                    )
                )

        refs_by_job: dict[int, list[str]] = {}
        for ref, _commit in self.repository.job_claim_refs():
            try:
                job_id = int(ref.split("/")[2])
            except (IndexError, ValueError):
                continue
            refs_by_job.setdefault(job_id, []).append(ref)
        for job_id, refs in sorted(refs_by_job.items()):
            if job_id in live_jobs:
                continue
            try:
                removed = self.repository.delete_job_claim_refs(job_id)
                removed_refs.extend((job_id, ref) for ref in removed)
            except BaseException as exc:
                failures.append(StorageReconcileFailure(f"job-ref:{job_id}", exc))

        for raw_job_id in self.workspaces.job_ids():
            try:
                job_id = int(raw_job_id)
            except ValueError:
                failures.append(
                    StorageReconcileFailure(
                        f"workspace:{raw_job_id}",
                        WorkflowConflict("workspace job identity is not canonical"),
                    )
                )
                continue
            if job_id in live_jobs:
                continue
            try:
                if self.workspaces.discard_job(raw_job_id):
                    removed_workspaces.append(job_id)
                self.knowledge_proposals.discard_job(job_id)
            except BaseException as exc:
                failures.append(StorageReconcileFailure(f"workspace:{job_id}", exc))

        for package_id in self.exports.package_ids():
            if package_id in live_packages:
                continue
            try:
                revisions = self.exports.revisions(package_id)
                if self.exports.discard_package(package_id):
                    removed_exports.extend((package_id, commit) for commit in revisions)
                for _ref, commit in self.repository.revision_refs(package_id):
                    self.repository.delete_revision(package_id, commit)
            except BaseException as exc:
                failures.append(
                    StorageReconcileFailure(f"package-cache:{package_id}", exc)
                )

        return StorageReconcileReport(
            scanned_packages=tuple(sorted(live_packages)),
            orphan_updating_packages=tuple(sorted(orphan_updating)),
            removed_orphan_refs=tuple(removed_refs),
            removed_orphan_exports=tuple(removed_exports),
            removed_orphan_workspaces=tuple(sorted(removed_workspaces)),
            restored_current_exports=tuple(restored),
            failures=tuple(failures),
        )


__all__ = []
