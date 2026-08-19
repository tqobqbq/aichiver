"""Frozen publication, activation, and durable recovery ownership."""

from __future__ import annotations

from aichiver.site_ai.package.asset_lock import package_asset_lock
from aichiver.site_ai.package.contract import LifecycleContractError, PackageContract
from aichiver.site_ai.package.tree import PackageTree, PackageTreeError
from aichiver.site_ai.runtime.protocol.codec import (
    decode_operation_result,
    encode_operation_envelope,
)
from aichiver.site_ai.runtime.protocol.contracts import OperationKind
from aichiver.site_ai.runtime.protocol.operations import (
    ActivationPrepareOperation,
    OperationEnvelope,
)
from aichiver.site_ai.runtime.protocol.results import ActivationPrepareCommitted
from aichiver.site_ai.runtime.ports import RemoteOperationFailure
from aichiver.site_ai.workflow.runner.recovery import (
    ActivationFacts,
    ActivationReadback,
    ActivationRecoveryAction,
    classify_activation_recovery,
)
from aichiver.site_ai.source.candidates import CandidateScope, CandidateStoreError
from aichiver.site_ai.source.contracts import PackageReleaseError
from aichiver.site_ai.source.releases import PackageRelease
from aichiver.site_ai.source.repository import (
    AcceptedRefState,
    PackageRepositoryError,
    PreparedPackageCommit,
)
from aichiver.site_ai.workflow.runner.claims import _ClaimHeartbeat
from aichiver.site_ai.workflow.runner.models import (
    CoordinationCommitOutcomeUnknown,
    PublicationOutcomeUnknown,
    PublicationRetry,
    WorkflowRunnerError,
    _failure_type_names,
)
from aichiver.site_ai.workflow.state import (
    OP_CREATE,
    OP_REPAIR,
    OP_SELECT,
    PACKAGE_ACTIVE,
    PACKAGE_UPDATING,
    STATE_ACTIVATED,
    STATE_AWAITING_REVIEW,
    STATE_PUBLISHING,
    ClaimToken,
    JobSnapshot,
    WorkflowConflict,
    WorkflowNotFound,
)


class _PublicationOperations:
    def _run_publication(self, job_id: int) -> None:
        observed = self._read(lambda store: store.get_job(job_id))
        package_id = observed.target_package_id
        if package_id is None:
            raise WorkflowRunnerError("publishing job lacks its target")
        with (
            package_asset_lock(
                self.repository.layout,
                package_id,
            ),
            self._claim_under_asset(
                job_id,
                package_id=package_id,
                states=(STATE_PUBLISHING,),
            ) as (lease, heartbeat),
        ):
            job = lease.job
            if (
                job.apex_domain_id is None
                or job.target_package_id is None
                or job.candidate_digest is None
            ):
                raise WorkflowRunnerError(
                    "publishing job lacks apex, target, or digest"
                )
            token = lease.token
            scope = CandidateScope(job_id=job.job_id, claim_epoch=token.epoch)
            self._write(
                lambda store: store.assert_publication_fence(
                    token,
                    expected_digest=job.candidate_digest,
                )
            )
            if lease.resumed:
                operation = self._activation_operation_from_journal(job, token)
                if operation is not None:
                    heartbeat.renew_now()
                    heartbeat.stop()
                    heartbeat.raise_if_failed()
                    if not self._recover_activation_unknown(
                        job,
                        token,
                        operation,
                        heartbeat=heartbeat,
                        failure=PublicationOutcomeUnknown(
                            "resuming an activation with an unknown prior outcome"
                        ),
                    ):
                        return
                    if not self._dispatch_activation_prepare_with_recovery(
                        job,
                        token,
                        operation,
                        heartbeat=heartbeat,
                    ):
                        return
                    self._finish_activation(token, heartbeat=heartbeat)
                    return

            self.candidates.fence_claim(
                scope,
                package_id=job.target_package_id,
                retain_reviewed=True,
            )
            try:
                tree = self._publishing_tree(job)
                tree.require_digest(job.candidate_digest)
                self._publication_contract(
                    job,
                    tree,
                )
            except CandidateStoreError:
                heartbeat.stop()
                self._return_publication_to_review(
                    job,
                    token,
                    clear_reviewed=True,
                )
                return
            except BaseException as exc:
                heartbeat.stop()
                policy = self.validation.failure_policy(exc)
                if policy == "revise":
                    self._return_publication_to_review(
                        job,
                        token,
                        clear_reviewed=False,
                    )
                    return
                if policy == "retry":
                    self._release_claim_if_current(token)
                    raise PublicationRetry(
                        "accepted candidate revalidation is unavailable",
                        failure_type=type(exc).__name__,
                        failure_types=_failure_type_names(exc),
                    ) from exc
                raise WorkflowRunnerError(
                    f"invalid validation failure policy: {policy!r}"
                ) from exc

            try:
                prepared = self.repository.prepare_accepted(
                    package_id=job.target_package_id,
                    job_id=str(job.job_id),
                    candidate=tree,
                    expected_digest=job.candidate_digest,
                    is_new_package=job.operation == OP_CREATE,
                )
                release = self.releases.materialize_prepared(prepared)
            except (PackageRepositoryError, PackageReleaseError) as exc:
                heartbeat.stop()
                self._release_claim_if_current(token)
                raise PublicationRetry(
                    "package publication storage is unavailable"
                ) from exc

            heartbeat.renew_now()
            heartbeat.stop()
            heartbeat.raise_if_failed()
            expected_current_package_id = job.activation_expected_current_package_id
            if expected_current_package_id is None:
                raise WorkflowRunnerError(
                    "publishing job lacks its frozen activation baseline"
                )
            operation = ActivationPrepareOperation(
                job_id=str(job.job_id),
                package_id=job.target_package_id,
                expected_claim_owner=token.owner,
                expected_claim_epoch=token.epoch,
                expected_current_package_id=expected_current_package_id,
                expected_commit=release.commit_oid,
                reviewed_digest=release.digest,
                expected_pointer_predecessor=prepared.runtime_predecessor_oid,
            )
            # Git/ref and immutable release bytes are durable before the
            # worker opens its root transaction. Recovery below always reuses
            # this exact frozen operation.
            self._publish_release(prepared, release, token=token)

            if not self._dispatch_activation_prepare_with_recovery(
                job,
                token,
                operation,
                heartbeat=heartbeat,
            ):
                return

            self._finish_activation(token, heartbeat=heartbeat)

    def _dispatch_activation_prepare_with_recovery(
        self,
        job: JobSnapshot,
        token: ClaimToken,
        operation: ActivationPrepareOperation,
        *,
        heartbeat: _ClaimHeartbeat,
    ) -> bool:
        """Run one frozen activation, allowing one proven-safe redispatch."""

        retried_frozen_operation = False
        while True:
            try:
                self._execute_activation_prepare(operation)
                return True
            except BaseException as exc:
                if isinstance(exc, RemoteOperationFailure) and exc.error_kind not in {
                    "ActivationCommitOutcomeUnknown",
                    "RollbackOutcomeUnknown",
                }:
                    policy = self.activation.failure_policy(exc)
                    if policy == "revise":
                        self._return_publication_to_review(
                            job,
                            token,
                            clear_reviewed=False,
                        )
                        return False
                    if policy != "retry":
                        raise WorkflowRunnerError(
                            f"invalid prepare failure policy: {policy!r}"
                        ) from exc
                    self._release_claim_if_current(token)
                    raise PublicationRetry(
                        "activation worker failed before COMMIT"
                    ) from exc
                # Once dispatch began, a malformed or missing result cannot
                # prove whether the activation transaction committed.
                should_retry = self._recover_activation_unknown(
                    job,
                    token,
                    operation,
                    heartbeat=heartbeat,
                    failure=exc,
                )

            if not should_retry:
                return False
            if retried_frozen_operation:
                raise PublicationRetry(
                    "activation remained uncommitted after frozen retry"
                )
            retried_frozen_operation = True

    def _execute_activation_prepare(
        self,
        operation: ActivationPrepareOperation,
    ) -> None:
        raw = self.activation.operation_executor.execute(
            encode_operation_envelope(
                OperationEnvelope(
                    operation,
                    trace_id=(
                        f"activation-{operation.job_id}-"
                        f"{operation.expected_claim_epoch}"
                    ),
                )
            )
        )
        result = decode_operation_result(
            raw,
            expected_operation=OperationKind.ACTIVATION_PREPARE,
        )
        if type(result) is not ActivationPrepareCommitted:
            raise TypeError("activation worker returned the wrong result type")

    def _recover_activation_unknown(
        self,
        job: JobSnapshot,
        token: ClaimToken,
        operation: ActivationPrepareOperation,
        *,
        heartbeat: _ClaimHeartbeat,
        failure: BaseException,
    ) -> bool:
        """Apply the frozen activation matrix; return whether to redispatch."""

        try:
            readback = self._activation_readback(job, operation)
        except BaseException as observation_error:
            raise PublicationOutcomeUnknown(
                "activation COMMIT outcome cannot be read reliably"
            ) from observation_error
        action = classify_activation_recovery(operation, readback)
        if action is ActivationRecoveryAction.COMMITTED_CLEANUP:
            self._finish_activation(token, heartbeat=heartbeat)
            return False
        predecessor = operation.expected_pointer_predecessor
        if (
            action is ActivationRecoveryAction.RETRY_FROZEN_PREPARE
            and operation.expected_commit != predecessor
            and readback.accepted_commit == predecessor
            and readback.pointer_commit == predecessor
        ):
            try:
                self._restore_frozen_publication(job, operation)
                readback = self._activation_readback(job, operation)
            except BaseException as repair_error:
                raise PublicationOutcomeUnknown(
                    "activation publication could not be restored safely"
                ) from repair_error
            action = classify_activation_recovery(operation, readback)
            if action is ActivationRecoveryAction.COMMITTED_CLEANUP:
                self._finish_activation(token, heartbeat=heartbeat)
                return False
        if action is ActivationRecoveryAction.ROLL_FORWARD_POINTER:
            try:
                self._roll_forward_activation_pointer(operation, readback)
                readback = self._activation_readback(job, operation)
            except BaseException as repair_error:
                raise PublicationOutcomeUnknown(
                    "activation publication could not be repaired safely"
                ) from repair_error
            action = classify_activation_recovery(operation, readback)
            if action is ActivationRecoveryAction.COMMITTED_CLEANUP:
                self._finish_activation(token, heartbeat=heartbeat)
                return False
        if action is ActivationRecoveryAction.RETRY_FROZEN_PREPARE:
            return True
        if action is ActivationRecoveryAction.WAIT_FOR_BACKEND:
            raise PublicationOutcomeUnknown(
                "activation root backend has not terminated"
            ) from failure
        if action is ActivationRecoveryAction.BLOCKED:
            raise PublicationOutcomeUnknown(
                "activation recovery readback is unavailable"
            ) from failure
        raise PublicationOutcomeUnknown(
            "activation COMMIT outcome remains indeterminate"
        ) from failure

    def _activation_operation_from_journal(
        self,
        job: JobSnapshot,
        token: ClaimToken,
    ) -> ActivationPrepareOperation | None:
        """Recover the previously dispatched envelope without live inference."""

        if (
            job.target_package_id is None
            or job.candidate_digest is None
            or job.activation_expected_current_package_id is None
        ):
            raise PublicationOutcomeUnknown(
                "publishing job has no complete activation journal"
            )
        package_id = job.target_package_id
        job_id = str(job.job_id)
        commit = self.repository.publishing_candidate(package_id, job_id)
        if commit is None:
            return None
        is_new_package = job.operation == OP_CREATE
        try:
            tree = self.repository.tree_for_commit(commit)
            tree.require_digest(job.candidate_digest)
            prepared = self.repository.prepare_accepted(
                package_id=package_id,
                job_id=job_id,
                candidate=tree,
                expected_digest=job.candidate_digest,
                is_new_package=is_new_package,
            )
        except (PackageRepositoryError, PackageTreeError) as exc:
            raise PublicationOutcomeUnknown(
                "publishing journal cannot be reconstructed safely"
            ) from exc
        if (
            prepared.package_id != package_id
            or prepared.job_id != job_id
            or prepared.commit_oid != commit
            or prepared.digest != job.candidate_digest
            or prepared.is_new_package is not is_new_package
        ):
            raise PublicationOutcomeUnknown(
                "prepared publication differs from the publishing journal"
            )
        try:
            release = self.releases.materialize_prepared(prepared)
        except (PackageRepositoryError, PackageReleaseError, PackageTreeError) as exc:
            raise PublicationOutcomeUnknown(
                "publishing release cannot be materialized safely"
            ) from exc
        if (
            release.package_id != package_id
            or release.commit_oid != commit
            or release.tree_oid != prepared.tree_oid
            or release.digest != job.candidate_digest
        ):
            raise PublicationOutcomeUnknown(
                "immutable release differs from the publishing journal"
            )
        return ActivationPrepareOperation(
            job_id=job_id,
            package_id=package_id,
            expected_claim_owner=token.owner,
            expected_claim_epoch=token.epoch,
            expected_current_package_id=(job.activation_expected_current_package_id),
            expected_commit=commit,
            reviewed_digest=job.candidate_digest,
            expected_pointer_predecessor=prepared.runtime_predecessor_oid,
        )

    def _restore_frozen_publication(
        self,
        job: JobSnapshot,
        operation: ActivationPrepareOperation,
    ) -> None:
        """Rebuild the exact prepared journal before retrying activation."""

        tree = self.repository.tree_for_commit(operation.expected_commit)
        tree.require_digest(operation.reviewed_digest)
        prepared = self.repository.prepare_accepted(
            package_id=operation.package_id,
            job_id=operation.job_id,
            candidate=tree,
            expected_digest=operation.reviewed_digest,
            is_new_package=job.operation == OP_CREATE,
        )
        if (
            prepared.package_id != operation.package_id
            or prepared.job_id != operation.job_id
            or prepared.commit_oid != operation.expected_commit
            or prepared.digest != operation.reviewed_digest
            or prepared.expected_accepted != operation.expected_pointer_predecessor
            or prepared.runtime_predecessor_oid
            != operation.expected_pointer_predecessor
        ):
            raise PublicationOutcomeUnknown(
                "publishing journal differs from the frozen activation"
            )
        release = self.releases.verify_release(
            package_id=operation.package_id,
            commit_oid=operation.expected_commit,
            expected_digest=operation.reviewed_digest,
        )
        self.repository.advance_accepted(prepared)
        self.releases.activate(
            release,
            expected_current=operation.expected_pointer_predecessor,
        )

    def _publication_contract(
        self,
        job: JobSnapshot,
        tree: PackageTree,
    ) -> PackageContract:
        review = self.candidates.reviewed(job.job_id)
        if review is None or review.digest != tree.digest:
            raise CandidateStoreError("publishing candidate lost its review proof")
        return self._resolved_review_contract(tree, review)

    def _return_publication_to_review(
        self,
        job: JobSnapshot,
        token: ClaimToken,
        *,
        clear_reviewed: bool,
    ) -> None:
        self._discard_unadvanced_publication(job, token)
        if clear_reviewed:
            self.candidates.clear_reviewed(CandidateScope(token.job_id, token.epoch))
        self._write(lambda store: store.request_publication_revision(token))

    def _discard_unadvanced_publication(
        self,
        job: JobSnapshot,
        token: ClaimToken,
    ) -> None:
        if job.target_package_id is None:
            raise WorkflowRunnerError("publishing job has no target package")
        status = self.repository.rewind_unadvanced_candidate(
            job.target_package_id,
            str(job.job_id),
            is_new_package=job.operation == OP_CREATE,
        )
        if status is AcceptedRefState.UNKNOWN:
            self._release_claim_if_current(token)
            raise PublicationOutcomeUnknown(
                "package publication ownership is indeterminate"
            )
        if status is AcceptedRefState.ADVANCED:
            self._restore_advanced_runtime(job)

    def _restore_advanced_runtime(self, job: JobSnapshot) -> None:
        assert job.target_package_id is not None
        package_id = job.target_package_id
        accepted = self.repository.accepted_commit(package_id)
        if accepted is None:
            raise PublicationOutcomeUnknown("advanced accepted ref is missing")
        tree = self.repository.tree_for_commit(accepted)
        pointer = self.releases.pointer_commit(package_id)
        if pointer == accepted:
            current = self.releases.current(package_id)
            if current.digest != tree.digest:
                raise PublicationOutcomeUnknown(
                    "advanced runtime differs from accepted Git"
                )
            return
        parents = self.repository.commit_parents(accepted)
        if len(parents) > 1 or (not parents and job.operation != OP_CREATE):
            raise PublicationOutcomeUnknown(
                "advanced accepted commit has invalid linear ancestry"
            )
        predecessor = parents[0] if parents else None
        if pointer != predecessor:
            raise PublicationOutcomeUnknown(
                "advanced runtime predecessor cannot be proven"
            )
        release = self.releases.materialize(
            package_id=package_id,
            commit_oid=accepted,
            expected_digest=tree.digest,
        )
        self.releases.activate(release, expected_current=predecessor)

    def _publish_release(
        self,
        prepared: PreparedPackageCommit,
        release: PackageRelease,
        *,
        token: ClaimToken,
    ) -> None:
        try:
            self.repository.advance_accepted(prepared)
            self.releases.activate(
                release,
                expected_current=prepared.runtime_predecessor_oid,
            )
        except (PackageRepositoryError, PackageReleaseError) as exc:
            self._release_claim_if_current(token)
            raise PublicationRetry(
                "package publication storage is unavailable"
            ) from exc
        except BaseException:
            self._release_claim_if_current(token)
            raise

    def _activation_readback(
        self,
        expected: JobSnapshot,
        operation: ActivationPrepareOperation,
    ) -> ActivationReadback:
        backend_terminated = self._activation_backend_terminated(operation)
        first_storage = (
            self.repository.publishing_candidate(
                operation.package_id,
                operation.job_id,
            ),
            self.repository.accepted_commit(operation.package_id),
            self.releases.pointer_commit(operation.package_id),
        )
        target_tree = self.repository.tree_for_commit(operation.expected_commit)
        release = self.releases.verify_release(
            package_id=operation.package_id,
            commit_oid=operation.expected_commit,
            expected_digest=operation.reviewed_digest,
        )
        predecessor = operation.expected_pointer_predecessor
        parents = self.repository.commit_parents(operation.expected_commit)
        expected_parents = () if predecessor is None else (predecessor,)
        single_parent_proven = (
            operation.expected_commit == predecessor or parents == expected_parents
        )
        second_storage = (
            self.repository.publishing_candidate(
                operation.package_id,
                operation.job_id,
            ),
            self.repository.accepted_commit(operation.package_id),
            self.releases.pointer_commit(operation.package_id),
        )
        identity_consistent = (
            first_storage == second_storage
            and first_storage[0] == operation.expected_commit
            and target_tree.digest == operation.reviewed_digest
            and release.commit_oid == operation.expected_commit
            and release.digest == operation.reviewed_digest
            and single_parent_proven
            and str(expected.job_id) == operation.job_id
            and expected.target_package_id == operation.package_id
            and expected.candidate_digest == operation.reviewed_digest
            and expected.claim_owner == operation.expected_claim_owner
            and expected.claim_epoch == operation.expected_claim_epoch
            and expected.activation_expected_current_package_id
            == operation.expected_current_package_id
        )
        facts = self._activation_facts(expected, operation)
        return ActivationReadback(
            accepted_commit=second_storage[1],
            pointer_commit=second_storage[2],
            facts=facts,
            backend_terminated=backend_terminated,
            identity_consistent=identity_consistent,
            single_parent_proven=single_parent_proven,
        )

    def _activation_backend_terminated(
        self,
        operation: ActivationPrepareOperation,
    ) -> bool:
        with self.session_scope() as session:
            return self.activation.backend_probe(session, operation)

    def _activation_facts(
        self,
        expected: JobSnapshot,
        operation: ActivationPrepareOperation,
    ) -> ActivationFacts:
        try:
            observed = self._read(
                lambda store: store.observe_activation(expected.job_id)
            )
        except WorkflowNotFound:
            return ActivationFacts.OTHER
        job = observed.job
        common_identity = (
            job.job_id == expected.job_id
            and job.apex_domain_id == expected.apex_domain_id
            and job.target_package_id == operation.package_id
            and job.operation == expected.operation
            and job.candidate_digest == operation.reviewed_digest
            and job.claim_owner == operation.expected_claim_owner
            and job.claim_epoch == operation.expected_claim_epoch
            and job.activation_expected_current_package_id
            == operation.expected_current_package_id
        )
        if (
            common_identity
            and job.state == STATE_ACTIVATED
            and observed.package_status == PACKAGE_ACTIVE
            and observed.apex_current_package_id == operation.package_id
            and observed.apex_pending_package_id is None
            and not observed.apex_waiting
        ):
            return ActivationFacts.ACTIVATED
        if (
            common_identity
            and job.state == STATE_PUBLISHING
            and observed.package_status == PACKAGE_UPDATING
            and observed.apex_current_package_id
            == operation.expected_current_package_id
            and observed.apex_pending_package_id == operation.package_id
            and observed.apex_waiting
        ):
            return ActivationFacts.PRE_ACTIVATION
        return ActivationFacts.OTHER

    def _roll_forward_activation_pointer(
        self,
        operation: ActivationPrepareOperation,
        readback: ActivationReadback,
    ) -> None:
        release = self.releases.verify_release(
            package_id=operation.package_id,
            commit_oid=operation.expected_commit,
            expected_digest=operation.reviewed_digest,
        )
        self.releases.activate(
            release,
            expected_current=readback.pointer_commit,
        )

    def _finish_activation(
        self,
        token: ClaimToken,
        *,
        heartbeat: _ClaimHeartbeat,
    ) -> None:
        heartbeat.stop()
        try:
            job = self._read(lambda store: store.get_job(token.job_id))
        except WorkflowNotFound:
            return
        if job.state != STATE_ACTIVATED:
            raise WorkflowConflict("activation cleanup state changed")
        if job.target_package_id is None or job.candidate_digest is None:
            raise PublicationOutcomeUnknown(
                "activated job lacks its publication journal"
            )
        try:
            accepted = self.repository.accepted_commit(job.target_package_id)
            if accepted is None:
                raise PublicationOutcomeUnknown("activated accepted ref is missing")
            accepted_tree = self.repository.tree_for_commit(accepted)
            if accepted_tree.digest != job.candidate_digest:
                raise PublicationOutcomeUnknown(
                    "activated accepted tree differs from the reviewed digest"
                )
            snapshot = self.releases.current(job.target_package_id)
            if (
                snapshot.commit_oid != accepted
                or snapshot.digest != job.candidate_digest
            ):
                raise PublicationOutcomeUnknown(
                    "activated runtime pointer differs from the accepted review"
                )
        except PublicationOutcomeUnknown:
            self._release_claim_if_current(token)
            raise
        except (PackageRepositoryError, PackageReleaseError) as exc:
            self._release_claim_if_current(token)
            raise PublicationOutcomeUnknown(
                "activated Git/runtime state cannot be proven"
            ) from exc

        try:
            # STATE_ACTIVATED is already a durable terminal journal. Remove
            # unapproved notes before hard-deleting that journal so a crash or
            # cleanup failure remains retryable from the job row.
            self._remove_terminal_candidate_knowledge(job)
            self._write(lambda store: store.finish_activation(token))
        except CoordinationCommitOutcomeUnknown:
            try:
                self._read(lambda store: store.get_job(token.job_id))
            except WorkflowNotFound:
                pass
            else:
                self._release_claim_if_current(token)
                raise
        except BaseException:
            self._release_claim_if_current(token)
            raise
        self.candidates.discard_job(
            job.job_id,
            expected_package_id=job.target_package_id,
        )
        self.repository.delete_job_refs(
            job.target_package_id,
            str(job.job_id),
        )

    def _ensure_publication_base(self, job: JobSnapshot) -> None:
        if job.operation == OP_CREATE:
            return
        if job.target_package_id is None:
            raise WorkflowRunnerError("existing workflow target is missing")
        try:
            base = self.repository.publishing_base(
                job.target_package_id,
                str(job.job_id),
            )
        except PackageRepositoryError as exc:
            raise PublicationOutcomeUnknown(
                "existing workflow activation base cannot be proven"
            ) from exc
        if base is None:
            raise PublicationOutcomeUnknown(
                "existing workflow activation base is missing"
            )

    def _accepted_tree(self, package_id: int) -> PackageTree:
        commit = self.repository.accepted_commit(package_id)
        if commit is None:
            raise WorkflowRunnerError(
                f"active package {package_id} has no accepted Git commit"
            )
        return self.repository.tree_for_commit(commit)

    def _ensure_active_release(self, package_id: int) -> None:
        """Prove or rebuild the old runtime before restoring an active package."""

        accepted = self.repository.accepted_commit(package_id)
        if accepted is None:
            raise PublicationOutcomeUnknown(
                "existing package has no accepted Git ref to restore"
            )
        tree = self.repository.tree_for_commit(accepted)
        try:
            current = self.releases.current(package_id)
        except FileNotFoundError:
            release = self.releases.materialize(
                package_id=package_id,
                commit_oid=accepted,
                expected_digest=tree.digest,
            )
            self.releases.activate(release, expected_current=None)
            return
        if current.commit_oid != accepted or current.digest != tree.digest:
            raise PublicationOutcomeUnknown(
                "existing package runtime differs from its accepted Git ref"
            )

    def _publishing_tree(self, job: JobSnapshot) -> PackageTree:
        assert job.candidate_digest is not None
        try:
            return self.candidates.tree(
                self.candidates.find(job.job_id, job.candidate_digest)
            )
        except CandidateStoreError:
            if job.target_package_id is None:
                raise
            retained = self.repository.publishing_candidate(
                job.target_package_id,
                str(job.job_id),
            )
            if retained is None:
                raise
            tree = self.repository.tree_for_commit(retained)
            tree.require_digest(job.candidate_digest)
            return tree

    def _fence_runtime_change_if_needed(
        self,
        job: JobSnapshot,
        token: ClaimToken,
        candidate: PackageTree,
    ) -> None:
        if job.operation in {OP_CREATE, OP_REPAIR}:
            return
        assert job.target_package_id is not None
        base = self._accepted_tree(job.target_package_id)
        if _without_lifecycle(candidate) != _without_lifecycle(base):
            self._write(lambda store: store.fence_runtime_change(token))

    def _accepted_ref_status(self, job: JobSnapshot) -> AcceptedRefState:
        if job.target_package_id is None or job.operation in {OP_SELECT, OP_CREATE}:
            return AcceptedRefState.UNCHANGED
        return self.repository.accepted_advanced(
            job.target_package_id,
            str(job.job_id),
        )

    def _has_review_proof(self, job: JobSnapshot) -> bool:
        try:
            review = self.candidates.reviewed(
                job.job_id,
                expected_creator_epoch=job.claim_epoch,
            )
            if review is None or review.digest != job.candidate_digest:
                return False
            tree = self.candidates.tree(self.candidates.find(job.job_id, review.digest))
            self._resolved_review_contract(tree, review)
        except (CandidateStoreError, LifecycleContractError):
            return False
        return True

    def _ensure_review_proof(
        self,
        job_id: int,
        expected_digest: str,
        expected_review_epoch: int,
    ) -> JobSnapshot:
        job = self._read(lambda store: store.get_job(job_id))
        if (
            job.state != STATE_AWAITING_REVIEW
            or job.candidate_digest != expected_digest
            or job.claim_epoch != expected_review_epoch
        ):
            raise WorkflowConflict("review candidate changed or was already decided")
        if self._has_review_proof(job):
            return job
        self._run_review_revalidation(job_id)
        refreshed = self._read(lambda store: store.get_job(job_id))
        if (
            refreshed.state != STATE_AWAITING_REVIEW
            or refreshed.candidate_digest != expected_digest
            or refreshed.claim_epoch != expected_review_epoch
            or not self._has_review_proof(refreshed)
        ):
            raise WorkflowConflict(
                "candidate must complete validation again before review"
            )
        return refreshed


def _without_lifecycle(tree: PackageTree) -> tuple[object, ...]:
    return tuple(entry for entry in tree.entries if entry.path != "lifecycle.py")
