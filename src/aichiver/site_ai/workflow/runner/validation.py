"""Exact-commit validation and rollback-outcome recovery."""

from __future__ import annotations

import hashlib
import json
import re

from aichiver.site_ai.workflow.proposals import (
    KnowledgeProposalIdentity,
    KnowledgeProposalRound,
)
from aichiver.site_ai.package.contract import (
    LifecycleContractError,
    LifecycleLoadError,
    MissingCandidateModule,
    validate_package_contract,
)
from aichiver.site_ai.runtime.ports import RemoteOperationFailure
from aichiver.site_ai.runtime.protocol.codec import (
    decode_operation_result,
    encode_operation_envelope,
)
from aichiver.site_ai.runtime.protocol.contracts import OperationKind
from aichiver.site_ai.runtime.protocol.operations import (
    OperationEnvelope,
    ValidationOperation,
)
from aichiver.site_ai.runtime.protocol.results import ValidationRolledBack
from aichiver.site_ai.workflow.runner.claims import _ClaimHeartbeat
from aichiver.site_ai.workflow.runner.models import (
    CredentialAssignmentRedactor,
    PublicationRetry,
    ValidationOutcomeUnknown,
    WorkflowRunnerError,
    _failure_type_names,
    _visible_exception_link,
)
from aichiver.site_ai.workflow.runner.recovery import (
    ValidationReadback,
    ValidationRecoveryAction,
    classify_validation_recovery,
)
from aichiver.site_ai.workflow.state import (
    STATE_AWAITING_REVIEW,
    STATE_VALIDATING,
    ClaimLease,
    ClaimToken,
    JobSnapshot,
)


class _ValidationOperations:
    def _validate_candidate_commit(
        self,
        token: ClaimToken,
        *,
        commit_oid: str,
        heartbeat: _ClaimHeartbeat,
    ) -> bool:
        """Validate the DB-fenced commit; return true if readback already finished."""

        expected = self._read(lambda store: store.get_job(token.job_id))
        if expected.target_package_id is None:
            raise WorkflowRunnerError("validation target is missing")
        commit = self.repository.require_commit(commit_oid)
        exported = self.exports.materialize(
            package_id=expected.target_package_id,
            commit_oid=commit,
        )
        validate_package_contract(exported.source)

        heartbeat.renew_now()
        heartbeat.pause()
        heartbeat.raise_if_failed()
        try:
            expected = self._write(
                lambda store: store.assert_validation_fence(
                    token,
                    expected_commit_oid=commit,
                )
            )
            operation = ValidationOperation(
                job_id=str(token.job_id),
                candidate_id=token.job_id,
                candidate_commit_oid=commit,
            )
            return self._dispatch_validation_with_recovery(expected, operation)
        finally:
            heartbeat.resume()

    def _dispatch_validation_with_recovery(
        self,
        expected: JobSnapshot,
        operation: ValidationOperation,
    ) -> bool:
        retried = False
        while True:
            try:
                self._execute_validation(
                    operation,
                    trace_epoch=expected.claim_epoch,
                )
                return False
            except BaseException as exc:
                if (
                    isinstance(exc, RemoteOperationFailure)
                    and exc.error_kind != "RollbackOutcomeUnknown"
                ):
                    raise
                action = self._recover_validation_unknown(
                    expected,
                    operation,
                    failure=exc,
                )
            if action is ValidationRecoveryAction.VALIDATED:
                return True
            if action is not ValidationRecoveryAction.RETRY_FROM_PREPARE:
                raise AssertionError("validation recovery returned no terminal action")
            if retried:
                raise ValidationOutcomeUnknown(
                    "validation rollback remained unknown after exact retry"
                )
            retried = True

    def _execute_validation(
        self,
        operation: ValidationOperation,
        *,
        trace_epoch: int,
    ) -> None:
        raw = self.validation.operation_executor.execute(
            encode_operation_envelope(
                OperationEnvelope(
                    operation,
                    trace_id=f"validation-{operation.job_id}-{trace_epoch}",
                )
            )
        )
        result = decode_operation_result(
            raw,
            expected_operation=OperationKind.VALIDATION,
        )
        if type(result) is not ValidationRolledBack:
            raise TypeError("validation worker returned the wrong result type")

    def _recover_validation_unknown(
        self,
        expected: JobSnapshot,
        operation: ValidationOperation,
        *,
        failure: BaseException,
    ) -> ValidationRecoveryAction:
        try:
            readback = self._validation_readback(expected, operation)
        except BaseException as observation_error:
            raise ValidationOutcomeUnknown(
                "validation rollback outcome cannot be read reliably"
            ) from observation_error
        action = classify_validation_recovery(operation, readback)
        if action in {
            ValidationRecoveryAction.VALIDATED,
            ValidationRecoveryAction.RETRY_FROM_PREPARE,
        }:
            return action
        if action is ValidationRecoveryAction.WAIT_FOR_BACKEND:
            raise ValidationOutcomeUnknown(
                "validation root backend has not terminated"
            ) from failure
        if action is ValidationRecoveryAction.BLOCKED:
            raise ValidationOutcomeUnknown(
                "validation recovery readback is unavailable"
            ) from failure
        raise ValidationOutcomeUnknown(
            "validation candidate identity changed during recovery"
        ) from failure

    def _validation_readback(
        self,
        expected: JobSnapshot,
        operation: ValidationOperation,
    ) -> ValidationReadback:
        backend_terminated = self._validation_backend_terminated(operation)
        observed = self._read(lambda store: store.get_job(expected.job_id))
        commit = self.repository.require_commit(operation.candidate_commit_oid)
        ref_retained = any(
            oid == commit
            for _ref, oid in self.repository.job_claim_refs(expected.job_id)
        )
        common = (
            observed.job_id == expected.job_id
            and observed.apex_domain_id == expected.apex_domain_id
            and observed.target_package_id == expected.target_package_id
            and observed.operation == expected.operation
            and observed.candidate_commit_oid == commit
        )
        pending = (
            common
            and observed.state == STATE_VALIDATING
            and observed.claim_owner == expected.claim_owner
            and observed.claim_epoch == expected.claim_epoch
        )
        committed = (
            common
            and observed.state == STATE_AWAITING_REVIEW
            and observed.claim_owner is None
            and self._has_review_proof(observed)
        )
        return ValidationReadback(
            job_id=str(observed.job_id),
            candidate_id=operation.candidate_id,
            candidate_commit_oid=commit,
            backend_terminated=backend_terminated,
            validation_committed=committed,
            identity_consistent=ref_retained and (pending or committed),
        )

    def _validation_backend_terminated(
        self,
        operation: ValidationOperation,
    ) -> bool:
        with self.session_scope() as session:
            return self.validation.backend_probe(session, operation)

    def _run_review_revalidation(self, job_id: int) -> None:
        with self._target_claim(
            job_id,
            states=(STATE_AWAITING_REVIEW,),
        ) as (lease, heartbeat, _asset_lease):
            self._revalidate_claimed_review(lease, heartbeat=heartbeat)

    def _revalidate_claimed_review(
        self,
        lease: ClaimLease,
        *,
        heartbeat: _ClaimHeartbeat,
    ) -> None:
        job = lease.job
        commit = job.candidate_commit_oid
        if commit is None or job.apex_domain_id is None:
            raise WorkflowRunnerError("review job lacks its candidate identity")
        token = lease.token
        bound = self.knowledge_proposals.bound_identity(job.job_id)
        if (
            bound is None
            or bound.apex_domain_id != job.apex_domain_id
            or bound.candidate_commit_oid != commit
            or bound.review_epoch >= token.epoch
        ):
            raise WorkflowRunnerError(
                "review revalidation lacks its exact knowledge proposal"
            )
        proposal_state = self.knowledge_proposals.has_bound(bound)
        if proposal_state is None:
            raise WorkflowRunnerError(
                "review knowledge proposal binding is unavailable"
            )
        if proposal_state == "sealed":
            self.knowledge_proposals.reopen(bound)

        job = self._write(
            lambda store: store.resume_review_validation(
                token,
                expected_commit_oid=commit,
            )
        )
        self.repository.retain_candidate(
            job_id=job.job_id,
            claim_epoch=token.epoch,
            commit_oid=commit,
            expected=None,
        )
        proposal_round = KnowledgeProposalRound(
            job_id=job.job_id,
            apex_domain_id=job.apex_domain_id,
            review_epoch=token.epoch,
        )
        target = KnowledgeProposalIdentity(
            job_id=job.job_id,
            apex_domain_id=job.apex_domain_id,
            candidate_commit_oid=commit,
            review_epoch=token.epoch,
        )
        adopted = self.knowledge_proposals.adopt_bound(
            target,
            before_epoch=token.epoch,
        )
        if adopted is None or adopted.state != "draft":
            raise WorkflowRunnerError(
                "review knowledge proposal could not enter revalidation"
            )
        try:
            already_validated = self._validate_candidate_commit(
                token,
                commit_oid=commit,
                heartbeat=heartbeat,
            )
        except ValidationOutcomeUnknown:
            heartbeat.stop()
            raise
        except BaseException as exc:
            policy = self.validation.failure_policy(exc)
            heartbeat.stop()
            self._release_claim_if_current(token)
            if policy == "retry":
                raise PublicationRetry(
                    "review revalidation infrastructure is unavailable",
                    failure_type=type(exc).__name__,
                    failure_types=_failure_type_names(exc),
                ) from exc
            if policy == "revise":
                return
            raise WorkflowRunnerError(
                f"invalid validation failure policy: {policy!r}"
            ) from exc
        if already_validated:
            return
        self._complete_validation(
            token=token,
            commit_oid=commit,
            proposal_round=proposal_round,
            heartbeat=heartbeat,
        )


def _bounded_feedback(
    error: BaseException,
    *,
    credential_redactor: CredentialAssignmentRedactor,
    limit: int = 4000,
) -> str:
    from aichiver.site_ai.package.contract import lifecycle_feedback_issue
    from aichiver.site_ai.workflow.feedback import (
        ValidationFeedbackError,
        base_summary,
        dumps_summary,
        fallback_summary,
        invocation_diagnostic,
        validation_diagnostic_code,
        validation_diagnostic_contract,
    )

    diagnostics: list[dict[str, object]] = []
    pending = [error]
    seen: set[int] = set()
    while pending and len(diagnostics) < 8:
        current = pending.pop()
        identity = id(current)
        if identity in seen:
            continue
        seen.add(identity)
        if isinstance(current, RemoteOperationFailure):
            try:
                diagnostics.append(
                    invocation_diagnostic(
                        stage="trusted_worker",
                        candidate_error=[
                            {
                                "type": current.error_kind,
                                "message": _scrub_single_round_message(
                                    current.worker_message,
                                    credential_redactor=credential_redactor,
                                ),
                            }
                        ],
                    )
                )
            except ValidationFeedbackError:
                diagnostics.append(invocation_diagnostic(stage="trusted_worker"))
            continue
        fixed_codes = {
            LifecycleContractError: "LifecycleContractError",
            LifecycleLoadError: "LifecycleLoadError",
            MissingCandidateModule: "MissingCandidateModule",
        }
        code = fixed_codes.get(type(current), "ValidationFailure")
        if type(current) in fixed_codes:
            issue = lifecycle_feedback_issue(current) or "invalid_contract"
            diagnostics.append(validation_diagnostic_contract(code, issue))
        else:
            diagnostics.append(validation_diagnostic_code(code))
        link = _visible_exception_link(current)
        if link is not None:
            pending.append(link)
        if isinstance(current, BaseExceptionGroup):
            pending.extend(reversed(current.exceptions))
    summary = base_summary(diagnostics) if diagnostics else fallback_summary()
    return dumps_summary(summary, limit=limit)


_LOCAL_ENDPOINT_RE = re.compile(
    r"\b(?:https?://)?(?:127(?:\.\d{1,3}){3}|localhost|0\.0\.0\.0)(?::\d{1,5})?\b"
)
_HOST_PATH_RE = re.compile(
    r"(?<![\w/])/(?:root|home|var|etc|usr|opt|tmp|proc|run|srv)(?:/[^\s'\"<>|]*)?"
)


def _scrub_single_round_message(
    text: str,
    *,
    credential_redactor: CredentialAssignmentRedactor,
) -> str | None:
    scrubbed = _LOCAL_ENDPOINT_RE.sub("[local-endpoint]", text)
    scrubbed = _HOST_PATH_RE.sub("[host-path]", scrubbed)
    redacted, _count, ambiguous = credential_redactor(scrubbed)
    if ambiguous:
        return None
    redacted = redacted[:600].strip()
    return redacted or None


def _validation_feedback_fingerprint(feedback: str) -> str:
    from aichiver.site_ai.workflow.feedback import loads_summary

    decoded = loads_summary(feedback)
    canonical = json.dumps(
        {
            "profile": "aichiver-validation-fingerprint-v1",
            "feedback": decoded,
        },
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


__all__ = []
