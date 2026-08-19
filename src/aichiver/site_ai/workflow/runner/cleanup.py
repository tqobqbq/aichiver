"""Terminal settlement and unreachable workflow asset reconciliation."""

from __future__ import annotations

from aichiver.integer_limits import validate_signed_int32
from aichiver.site_ai.package.asset_lock import package_asset_lock
from aichiver.site_ai.source.candidates import CandidateScope
from aichiver.site_ai.source.contracts import PackageReleaseError
from aichiver.site_ai.source.repository import (
    AcceptedRefState,
    PackageRepositoryError,
)
from aichiver.site_ai.workflow.runner.claims import _ClaimHeartbeat
from aichiver.site_ai.workflow.runner.models import (
    PublicationOutcomeUnknown,
    StorageReconcileFailure,
    StorageReconcileReport,
    WorkflowRunnerError,
)
from aichiver.site_ai.workflow.state import (
    EXISTING_CHANGE_OPERATIONS,
    OP_CREATE,
    PACKAGE_ACTIVE,
    PACKAGE_STATES,
    PACKAGE_UPDATING,
    STATE_ABORTING,
    STATE_CANCELING,
    STATE_REJECTING,
    ClaimLease,
    JobSnapshot,
    WorkflowInvariantError,
    WorkflowNotFound,
)
from aichiver.site_ai.workflow.store.store import WorkflowStore


class _CleanupOperations:
    def reconcile_storage(self) -> StorageReconcileReport:
        """Reconcile journals that are not reachable from an individual job.

        The scanner is intentionally a separate public operation so production
        composition can schedule it on its control lane.  Updating packages
        without a writer are reported and remain fail-closed; only artifacts
        whose database truth is already active/absent are repaired or removed.
        """

        packages = self._read(lambda store: store.list_package_coordination())
        removed_refs: list[tuple[int, str]] = []
        removed_releases: list[tuple[int, str]] = []
        removed_runtime_packages: list[int] = []
        removed_candidate_jobs: list[int] = []
        repaired_pointers: list[int] = []
        failures: list[StorageReconcileFailure] = []
        invalid_packages = {
            package.package_id
            for package in packages
            if package.status not in PACKAGE_STATES
        }
        for package_id in sorted(invalid_packages):
            failures.append(
                StorageReconcileFailure(
                    f"package-status:{package_id}",
                    WorkflowInvariantError("package has an unknown status"),
                )
            )

        try:
            transient_packages = self.releases.transient_package_ids()
        except BaseException as exc:
            transient_packages = ()
            failures.append(StorageReconcileFailure("runtime-transients", exc))
        for package_id in transient_packages:
            if package_id in invalid_packages:
                continue
            try:
                with package_asset_lock(
                    self.repository.layout,
                    package_id,
                ) as asset_lease:
                    asset_lease.validate()

                    def cleanup_transients(store: WorkflowStore) -> None:
                        coordination = store.lock_package_coordination(package_id)
                        if (
                            coordination is not None
                            and coordination.status not in PACKAGE_STATES
                        ):
                            raise WorkflowInvariantError(
                                "package has an unknown status"
                            )
                        self.releases.cleanup_transients(package_id)

                    self._write(cleanup_transients)
                    asset_lease.validate()
            except BaseException as exc:
                failures.append(
                    StorageReconcileFailure(
                        f"runtime-transients:{package_id}",
                        exc,
                    )
                )

        try:
            journals = self.repository.publishing_refs()
        except BaseException as exc:
            journals = ()
            failures.append(StorageReconcileFailure("publishing-refs", exc))
        for journal in journals:
            key = (journal.package_id, journal.job_id)
            if journal.package_id in invalid_packages:
                continue
            try:
                with package_asset_lock(
                    self.repository.layout,
                    journal.package_id,
                ) as asset_lease:
                    asset_lease.validate()
                    removed = self._write(
                        lambda store: self._delete_publishing_ref_if_orphan(
                            store,
                            *key,
                        )
                    )
                    asset_lease.validate()
                if removed:
                    removed_refs.append(key)
            except BaseException as exc:
                failures.append(
                    StorageReconcileFailure(
                        f"publishing-ref:{journal.package_id}:{journal.job_id}",
                        exc,
                    )
                )

        try:
            candidate_job_ids = self.candidates.job_ids()
        except BaseException as exc:
            candidate_job_ids = ()
            failures.append(StorageReconcileFailure("candidate-jobs", exc))
        for job_id in candidate_job_ids:
            try:
                try:
                    self._read(lambda store: store.get_job(job_id))
                except WorkflowNotFound:
                    package_id = self.candidates.package_hint(job_id)
                    with package_asset_lock(
                        self.repository.layout,
                        package_id,
                    ) as asset_lease:
                        asset_lease.validate()

                        def prove_absent(
                            observed_job_id: int,
                            observed_package_id: int,
                            expected_job_id: int = job_id,
                            expected_package_id: int = package_id,
                        ) -> bool:
                            if (
                                observed_job_id != expected_job_id
                                or observed_package_id != expected_package_id
                            ):
                                return False
                            try:
                                self._read(lambda store: store.get_job(observed_job_id))
                            except WorkflowNotFound:
                                return True
                            return False

                        if self.candidates.discard_orphan_job(
                            job_id,
                            expected_package_id=package_id,
                            prove_absent=prove_absent,
                        ):
                            removed_candidate_jobs.append(job_id)
                        asset_lease.validate()
            except BaseException as exc:
                failures.append(StorageReconcileFailure(f"candidate-job:{job_id}", exc))

        known_packages = {package.package_id for package in packages}
        try:
            accepted_refs = self.repository.accepted_refs()
        except BaseException as exc:
            accepted_refs = ()
            failures.append(StorageReconcileFailure("accepted-refs", exc))
        try:
            runtime_package_ids = self.releases.runtime_package_ids()
        except BaseException as exc:
            runtime_package_ids = ()
            failures.append(StorageReconcileFailure("runtime-packages", exc))
        orphan_asset_packages = sorted(
            (
                {package_id for package_id, _commit in accepted_refs}
                | set(runtime_package_ids)
            )
            - known_packages
        )
        for package_id in orphan_asset_packages:
            try:
                with package_asset_lock(
                    self.repository.layout,
                    package_id,
                ) as asset_lease:
                    asset_lease.validate()
                    removed_accepted, removed_runtime = self._write(
                        lambda store: self._cleanup_absent_package_assets(
                            store,
                            package_id,
                        )
                    )
                    asset_lease.validate()
                if removed_accepted:
                    removed_refs.append((package_id, "accepted"))
                if removed_runtime:
                    removed_runtime_packages.append(package_id)
            except BaseException as exc:
                failures.append(
                    StorageReconcileFailure(
                        f"orphan-package:{package_id}",
                        exc,
                    )
                )

        orphan_updating = tuple(
            package.package_id
            for package in packages
            if package.status == PACKAGE_UPDATING and not package.writer_job_ids
        )
        for package in packages:
            if package.package_id in invalid_packages:
                continue
            try:
                with package_asset_lock(
                    self.repository.layout,
                    package.package_id,
                ) as asset_lease:
                    asset_lease.validate()
                    discarded, repaired = self._write(
                        lambda store: self._reconcile_package_assets(
                            store,
                            package.package_id,
                        )
                    )
                    asset_lease.validate()
                removed_releases.extend(
                    (package.package_id, commit_oid) for commit_oid in discarded
                )
                if repaired:
                    repaired_pointers.append(package.package_id)
            except BaseException as exc:
                failures.append(
                    StorageReconcileFailure(
                        f"active-package:{package.package_id}",
                        exc,
                    )
                )

        return StorageReconcileReport(
            scanned_packages=tuple(package.package_id for package in packages),
            orphan_updating_packages=orphan_updating,
            removed_orphan_refs=tuple(removed_refs),
            removed_orphan_releases=tuple(removed_releases),
            removed_orphan_runtime_packages=tuple(removed_runtime_packages),
            removed_orphan_candidate_jobs=tuple(removed_candidate_jobs),
            repaired_runtime_pointers=tuple(repaired_pointers),
            failures=tuple(failures),
        )

    def _cleanup_absent_package_assets(
        self,
        store: WorkflowStore,
        package_id: int,
    ) -> tuple[bool, bool]:
        if store.lock_package_coordination(package_id) is not None:
            return False, False
        pointer = self.releases.pointer_commit(package_id)
        if pointer is not None:
            self.releases.clear_pointer(
                package_id,
                expected_commit=pointer,
            )
        accepted = self.repository.accepted_commit(package_id)
        removed_accepted = (
            False
            if accepted is None
            else self.repository.delete_accepted(
                package_id,
                expected=accepted,
            )
        )
        return removed_accepted, False

    def _reconcile_package_assets(
        self,
        store: WorkflowStore,
        package_id: int,
    ) -> tuple[tuple[str, ...], bool]:
        package = store.lock_package_coordination(package_id)
        if package is None:
            return (), False
        if package.status not in PACKAGE_STATES:
            raise WorkflowInvariantError("package has an unknown status")

        accepted = self.repository.accepted_commit(package_id)
        repaired = False
        if package.status == PACKAGE_ACTIVE:
            if accepted is None:
                raise PackageRepositoryError("active package has no accepted Git ref")
            tree = self.repository.tree_for_commit(accepted)
            try:
                current = self.releases.current(package_id)
            except (PackageReleaseError, FileNotFoundError):
                observed = self.releases.pointer_commit(package_id)
                release = self.releases.materialize(
                    package_id=package_id,
                    commit_oid=accepted,
                    expected_digest=tree.digest,
                )
                self.releases.activate(
                    release,
                    expected_current=observed,
                )
                repaired = True
            else:
                if current.commit_oid != accepted or current.digest != tree.digest:
                    raise PackageReleaseError(
                        "active package runtime differs from accepted Git"
                    )

        return (), repaired

    def _delete_publishing_ref_if_orphan(
        self,
        store: WorkflowStore,
        package_id: int,
        job_id: str,
    ) -> bool:
        try:
            numeric_job_id = int(job_id)
        except ValueError:
            numeric_job_id = None
        else:
            try:
                numeric_job_id = validate_signed_int32(
                    numeric_job_id,
                    label="publishing journal job id",
                )
            except ValueError:
                numeric_job_id = None
            if numeric_job_id is not None and str(numeric_job_id) != job_id:
                numeric_job_id = None
        if store.lock_publishing_journal_owner(package_id, numeric_job_id):
            return False
        self.repository.delete_job_refs(package_id, job_id)
        return True

    def _run_cleanup(self, job_id: int, state: str) -> None:
        observed = self._read(lambda store: store.get_job(job_id))
        if observed.target_package_id is None:
            lease = self._take_claim(job_id, states=(state,))
            with self._claim_heartbeat(lease.token) as heartbeat:
                self._run_claimed_cleanup(lease, state=state, heartbeat=heartbeat)
            return
        with self._target_claim(job_id, states=(state,)) as (
            lease,
            heartbeat,
            _asset_lease,
        ):
            self._run_claimed_cleanup(lease, state=state, heartbeat=heartbeat)

    def _run_claimed_cleanup(
        self,
        lease: ClaimLease,
        *,
        state: str,
        heartbeat: _ClaimHeartbeat,
    ) -> None:
        job = lease.job
        scope = CandidateScope(job_id=job.job_id, claim_epoch=lease.token.epoch)
        heartbeat.renew_now()
        if job.target_package_id is not None:
            self._write(
                lambda store: store.assert_asset_fence(
                    lease.token,
                    expected_state=state,
                )
            )
            self.candidates.fence_claim(
                scope,
                package_id=job.target_package_id,
                retain_reviewed=True,
            )
        status = self._accepted_ref_status(job)
        if status is AcceptedRefState.UNKNOWN:
            heartbeat.stop()
            heartbeat.raise_if_failed()
            self._write(
                lambda store: store.fence_indeterminate_cleanup(
                    lease.token,
                    expected_state=state,
                )
            )
            self._release_claim_if_current(lease.token)
            raise PublicationOutcomeUnknown(
                "cleanup cannot classify the accepted package ref"
            )

        accepted_advanced = status is AcceptedRefState.ADVANCED
        if job.target_package_id is not None:
            if job.operation == OP_CREATE:
                self._discard_created_package(job)
            elif accepted_advanced:
                # Review metadata is no longer authoritative once the durable
                # state moves forward to activation_failed.  Git job refs stay
                # as the recovery ownership proof until a later activation.
                self.candidates.clear_reviewed(scope)
            elif job.operation in EXISTING_CHANGE_OPERATIONS:
                self._ensure_active_release(job.target_package_id)

        heartbeat.stop()
        heartbeat.raise_if_failed()
        if state == STATE_CANCELING:
            operation = (
                (lambda store: store.settle_cancel_after_accepted_advance(lease.token))
                if accepted_advanced
                else (lambda store: store.settle_cancel(lease.token))
            )
        elif state == STATE_ABORTING:
            operation = (
                (lambda store: store.settle_abort_after_accepted_advance(lease.token))
                if accepted_advanced
                else (lambda store: store.settle_abort(lease.token))
            )
        elif state == STATE_REJECTING:
            operation = (
                (
                    lambda store: store.settle_rejection_after_accepted_advance(
                        lease.token
                    )
                )
                if accepted_advanced
                else (lambda store: store.settle_rejection(lease.token))
            )
        else:
            raise WorkflowRunnerError(f"unsupported cleanup state: {state!r}")
        if not accepted_advanced:
            try:
                # The durable cancel/abort/reject intent is no longer an
                # authoring state. Clean its unapproved scope before settlement
                # hard-deletes the only recovery journal for apex + job scope.
                self._remove_terminal_candidate_knowledge(job)
            except BaseException:
                self._release_claim_if_current(lease.token)
                raise
        self._write(operation)

        # Once settlement is known committed, the old claim epoch can no
        # longer own authoring data.  activation_failed retains Git ownership
        # refs, but starts any later revision from a fresh candidate workspace.
        if job.target_package_id is not None:
            self.candidates.discard_job(
                job.job_id,
                expected_package_id=job.target_package_id,
            )
        if accepted_advanced:
            return

        # Keep Git ownership proof until DB settlement is known committed.
        if job.target_package_id is not None and job.operation != OP_CREATE:
            try:
                self.repository.delete_job_refs(
                    job.target_package_id,
                    str(job.job_id),
                )
            except PackageRepositoryError:
                pass

    def _discard_created_package(self, job: JobSnapshot) -> None:
        assert job.target_package_id is not None
        package_id = job.target_package_id
        pointer = self.releases.pointer_commit(package_id)
        candidate = self.repository.publishing_candidate(
            package_id,
            str(job.job_id),
        )
        accepted = self.repository.accepted_commit(package_id)
        if accepted is not None:
            if candidate is None or (
                candidate != accepted
                and self.repository.commit_parents(candidate) != (accepted,)
            ):
                raise PublicationOutcomeUnknown(
                    "created package accepted ref has no matching job ownership proof"
                )
        if pointer is not None and pointer != accepted:
            raise PublicationOutcomeUnknown(
                "created package runtime pointer differs from its accepted ref"
            )

        if pointer is not None:
            self.releases.clear_pointer(package_id, expected_commit=pointer)
        if accepted is not None:
            self.repository.delete_accepted(package_id, expected=accepted)
        self.repository.delete_job_refs(package_id, str(job.job_id))

    def _protect_activation_failed(self, job: JobSnapshot) -> None:
        if job.target_package_id is None or job.operation == OP_CREATE:
            raise WorkflowRunnerError("invalid activation_failed workflow")
        status = self._accepted_ref_status(job)
        if status is AcceptedRefState.UNKNOWN:
            raise PublicationOutcomeUnknown(
                "activation_failed accepted ref cannot be classified"
            )
        if status is not AcceptedRefState.ADVANCED:
            raise WorkflowRunnerError(
                "activation_failed package has no advanced accepted ref"
            )
        # Cleanup discarded the old candidate workspace only after the
        # activation_failed settlement committed.  Git job refs remain the
        # durable publication proof.  Do not touch either here: a subsequent
        # human modification may already own a newer workspace.

    def _remove_terminal_candidate_knowledge(self, job: JobSnapshot) -> None:
        """Remove unapproved notes only after this job is durably terminal."""

        if job.apex_domain_id is None:
            raise WorkflowInvariantError(
                "terminal candidate knowledge cleanup has no apex"
            )
        removed = self._candidate_knowledge_cleanup(
            apex_domain_id=job.apex_domain_id,
            candidate_scope_id=f"job-{job.job_id}",
        )
        if type(removed) is not bool:
            raise WorkflowRunnerError(
                "candidate knowledge cleanup returned an invalid result"
            )
