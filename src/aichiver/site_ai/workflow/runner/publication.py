"""DB-authoritative activation with immutable pre-dispatch preparation."""

from __future__ import annotations

from aichiver.site_ai.package.contract import validate_package_contract
from aichiver.site_ai.runtime.governance_frontend import prepare_activation_frontend
from aichiver.site_ai.runtime.ports import RemoteOperationFailure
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
from aichiver.site_ai.workflow.runner.claims import _ClaimHeartbeat
from aichiver.site_ai.workflow.runner.models import (
    PublicationOutcomeUnknown,
    PublicationRetry,
    WorkflowRunnerError,
    _failure_type_names,
)
from aichiver.site_ai.workflow.runner.recovery import (
    ActivationFacts,
    ActivationReadback,
    ActivationRecoveryAction,
    classify_activation_recovery,
)
from aichiver.site_ai.workflow.state import (
    PACKAGE_ACTIVE,
    PACKAGE_UPDATING,
    STATE_ACTIVATED,
    STATE_PUBLISHING,
    ClaimToken,
    JobSnapshot,
)


_UNKNOWN_ACTIVATION_FAILURES = {
    "ActivationCommitOutcomeUnknown",
    "RollbackOutcomeUnknown",
}


class _PublicationOperations:
    def _run_publication(self, job_id: int) -> None:
        observed = self._read(lambda store: store.get_job(job_id))
        if observed.target_package_id is None:
            raise WorkflowRunnerError("publishing job lacks its target")
        with self._target_claim(
            job_id,
            states=(STATE_PUBLISHING,),
        ) as (lease, heartbeat, _asset_lease):
            job = lease.job
            commit = job.candidate_commit_oid
            if (
                job.apex_domain_id is None
                or job.target_package_id is None
                or commit is None
            ):
                raise WorkflowRunnerError(
                    "publishing job lacks apex, target, or candidate commit"
                )
            token = lease.token
            self._write(
                lambda store: store.assert_publication_fence(
                    token,
                    expected_commit_oid=commit,
                )
            )
            try:
                operation = self._prepare_activation_operation(job, token)
            except BaseException as exc:
                heartbeat.stop()
                self._release_claim_if_current(token)
                raise PublicationRetry(
                    "activation source preparation is unavailable",
                    failure_type=type(exc).__name__,
                    failure_types=_failure_type_names(exc),
                ) from exc

            heartbeat.renew_now()
            heartbeat.stop()
            heartbeat.raise_if_failed()
            if not self._dispatch_activation_prepare_with_recovery(
                job,
                token,
                operation,
            ):
                return
            self._finish_activation(token)

    def _prepare_activation_operation(
        self,
        job: JobSnapshot,
        token: ClaimToken,
    ) -> ActivationPrepareOperation:
        package_id = job.target_package_id
        commit_oid = job.candidate_commit_oid
        expected_package_id = job.activation_expected_current_package_id
        if (
            package_id is None
            or commit_oid is None
            or expected_package_id is None
        ):
            raise WorkflowRunnerError("activation baseline is incomplete")
        commit = self.repository.require_commit(commit_oid)
        self.repository.retain_revision(package_id, commit)
        exported = self.exports.materialize(
            package_id=package_id,
            commit_oid=commit,
        )
        contract = validate_package_contract(exported.source)
        registration = contract.frontend_registration
        operation = ActivationPrepareOperation(
            job_id=str(job.job_id),
            package_id=package_id,
            expected_claim_owner=token.owner,
            expected_claim_epoch=token.epoch,
            expected_current_package_id=expected_package_id,
            candidate_commit_oid=commit,
            expected_current_commit_oid=(
                job.activation_expected_current_commit_oid
            ),
            frontend_registered_name=(
                None if registration is None else registration.name
            ),
            frontend_static_root=(
                None if registration is None else registration.static_root
            ),
        )
        prepare_activation_frontend(
            exports=self.exports,
            storage=self.frontend_storage,
            operation=operation,
        )
        self._write(
            lambda store: store.assert_publication_fence(
                token,
                expected_commit_oid=commit,
            )
        )
        return operation

    def _dispatch_activation_prepare_with_recovery(
        self,
        job: JobSnapshot,
        token: ClaimToken,
        operation: ActivationPrepareOperation,
    ) -> bool:
        retried = False
        while True:
            try:
                self._execute_activation_prepare(operation)
                return True
            except BaseException as exc:
                if (
                    isinstance(exc, RemoteOperationFailure)
                    and exc.error_kind not in _UNKNOWN_ACTIVATION_FAILURES
                ):
                    return self._handle_prepare_failure(job, token, exc)
                action = self._recover_activation_unknown(
                    operation,
                    failure=exc,
                )
            if action is ActivationRecoveryAction.COMMITTED_CLEANUP:
                return True
            if action is ActivationRecoveryAction.RETRY_FROZEN_PREPARE:
                if retried:
                    raise PublicationOutcomeUnknown(
                        "activation outcome remained unknown after exact retry"
                    )
                retried = True
                continue
            if action is ActivationRecoveryAction.WAIT_FOR_BACKEND:
                raise PublicationOutcomeUnknown(
                    "activation backend has not terminated"
                )
            if action is ActivationRecoveryAction.BLOCKED:
                raise PublicationOutcomeUnknown(
                    "activation recovery readback is unavailable"
                )
            raise PublicationOutcomeUnknown(
                "activation DB facts are indeterminate"
            )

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

    def _handle_prepare_failure(
        self,
        job: JobSnapshot,
        token: ClaimToken,
        error: BaseException,
    ) -> bool:
        policy = self.activation.failure_policy(error)
        if policy == "revise":
            self._write(lambda store: store.request_publication_revision(token))
            self.knowledge_proposals.discard_job(job.job_id)
            return False
        if policy == "retry":
            self._release_claim_if_current(token)
            raise PublicationRetry(
                "activation prepare infrastructure is unavailable",
                failure_type=type(error).__name__,
                failure_types=_failure_type_names(error),
            ) from error
        raise WorkflowRunnerError(
            f"invalid prepare failure policy: {policy!r}"
        ) from error

    def _recover_activation_unknown(
        self,
        operation: ActivationPrepareOperation,
        *,
        failure: BaseException,
    ) -> ActivationRecoveryAction:
        try:
            readback = self._activation_readback(operation)
        except BaseException as observation_error:
            raise PublicationOutcomeUnknown(
                "activation outcome cannot be read reliably"
            ) from observation_error
        action = classify_activation_recovery(operation, readback)
        if action is ActivationRecoveryAction.INDETERMINATE:
            raise PublicationOutcomeUnknown(
                "activation identity changed during recovery"
            ) from failure
        return action

    def _activation_readback(
        self,
        operation: ActivationPrepareOperation,
    ) -> ActivationReadback:
        job_id = int(operation.job_id)
        observed = self._read(lambda store: store.observe_activation(job_id))
        job = observed.job
        common = (
            job.job_id == job_id
            and job.target_package_id == operation.package_id
            and job.candidate_commit_oid == operation.candidate_commit_oid
            and job.activation_expected_current_package_id
            == operation.expected_current_package_id
            and job.activation_expected_current_commit_oid
            == operation.expected_current_commit_oid
            and job.claim_owner == operation.expected_claim_owner
            and job.claim_epoch == operation.expected_claim_epoch
        )
        activated = (
            common
            and job.state == STATE_ACTIVATED
            and observed.package_status == PACKAGE_ACTIVE
            and observed.package_current_commit_oid
            == operation.candidate_commit_oid
            and observed.apex_current_package_id == operation.package_id
            and observed.apex_pending_package_id is None
            and not observed.apex_waiting
        )
        pending = (
            common
            and job.state == STATE_PUBLISHING
            and observed.package_status == PACKAGE_UPDATING
            and observed.package_current_commit_oid
            == operation.expected_current_commit_oid
            and observed.apex_current_package_id
            == operation.expected_current_package_id
            and observed.apex_pending_package_id == operation.package_id
            and observed.apex_waiting
        )
        facts = (
            ActivationFacts.ACTIVATED
            if activated
            else ActivationFacts.PRE_ACTIVATION
            if pending
            else ActivationFacts.OTHER
        )
        with self.session_scope() as session:
            terminated = self.activation.backend_probe(session, operation)
        return ActivationReadback(
            facts=facts,
            backend_terminated=terminated,
            identity_consistent=common,
        )

    def _finish_activation(
        self,
        token: ClaimToken,
        *,
        heartbeat: _ClaimHeartbeat | None = None,
    ) -> None:
        if heartbeat is not None:
            heartbeat.stop()
            heartbeat.raise_if_failed()
        activated = self._write(
            lambda store: store.assert_asset_fence(
                token,
                expected_state=STATE_ACTIVATED,
            )
        )
        self.repository.delete_job_claim_refs(activated.job_id)
        self.workspaces.discard_job(activated.job_id)
        self.knowledge_proposals.discard_job(activated.job_id)
        self._write(lambda store: store.finish_activation(token))


__all__ = []
