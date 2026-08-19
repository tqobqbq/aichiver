"""Validation dispatch, recovery readback, and revision admission."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from aichiver.site_ai.package.contract import (
    LifecycleContractError,
    LifecycleLoadError,
    MissingCandidateModule,
    PackageContract,
    parse_package_contract,
    validate_package_contract,
    validate_package_imports,
)
from aichiver.site_ai.package.tree import PackageTree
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
from aichiver.site_ai.runtime.ports import RemoteOperationFailure
from aichiver.site_ai.workflow.runner.recovery import (
    ValidationReadback,
    ValidationRecoveryAction,
    classify_validation_recovery,
)
from aichiver.site_ai.source.candidates import (
    CandidateReview,
    CandidateScope,
    CandidateStoreError,
)
from aichiver.site_ai.workflow.runner.claims import _ClaimHeartbeat
from aichiver.site_ai.workflow.runner.models import (
    CredentialAssignmentRedactor,
    GeneratorDecisionError,
    PublicationRetry,
    ValidationOutcomeUnknown,
    ValidationRevisionAdmission,
    ValidationRevisionAdmissionRequest,
    ValidationRevisionBudgetStop,
    ValidationStateNoProgress,
    WorkflowRunnerError,
    _failure_type_names,
    _visible_exception_link,
)
from aichiver.site_ai.workflow.state import (
    STATE_AWAITING_REVIEW,
    STATE_VALIDATING,
    ClaimLease,
    ClaimToken,
    JobSnapshot,
)


class _ValidationOperations:
    def _resume_interrupted_validation(
        self,
        job: JobSnapshot,
        *,
        token: ClaimToken,
        scope: CandidateScope,
        heartbeat: _ClaimHeartbeat,
    ) -> tuple[JobSnapshot, PackageTree | None, str] | None:
        """Revalidate the sealed digest before asking the model to regenerate."""

        digest = job.candidate_digest
        if digest is None:
            raise WorkflowRunnerError(
                "validating job lacks its fenced candidate digest"
            )
        tree: PackageTree | None = None
        try:
            seal = self.candidates.find(job.job_id, digest)
            tree = self.candidates.tree(seal)
            contract = validate_package_contract(tree)
            already_validated = self._validate_candidate(
                token,
                contract,
                apex_domain_id=int(job.apex_domain_id),
                source=self.candidates.snapshot_path(seal),
                heartbeat=heartbeat,
            )
        except ValidationOutcomeUnknown:
            heartbeat.stop()
            raise
        except BaseException as exc:
            policy = (
                "retry"
                if isinstance(exc, CandidateStoreError)
                else self.validation.failure_policy(exc)
            )
            if policy == "retry":
                heartbeat.stop()
                self._write(lambda store: store.release_claim(token))
                raise PublicationRetry(
                    "interrupted candidate validation is unavailable",
                    failure_type=type(exc).__name__,
                    failure_types=_failure_type_names(exc),
                ) from exc
            if policy != "revise":
                raise WorkflowRunnerError(
                    f"invalid validation failure policy: {policy!r}"
                ) from exc
            feedback = _bounded_feedback(
                exc,
                credential_redactor=self._feedback_credential_redactor,
            )
            fingerprint = _validation_feedback_fingerprint(feedback)
            failed_state = (digest, fingerprint)
            consumed_fingerprints = self._consumed_validation_fingerprints.get(
                job.job_id
            )
            if (
                consumed_fingerprints is not None
                and fingerprint in consumed_fingerprints
            ):
                heartbeat.stop()
                self._write(lambda store: store.release_claim(token))
                raise ValidationStateNoProgress(
                    candidate_digest=digest,
                    validation_fingerprint=fingerprint,
                    validation_feedback=feedback,
                    failure_types=_failure_type_names(exc),
                    reason="same_validation_failure_after_candidate_delta",
                ) from exc
            consumed = self._consumed_validation_states.get(job.job_id)
            if consumed is not None and failed_state in consumed:
                heartbeat.stop()
                self._write(lambda store: store.release_claim(token))
                raise ValidationStateNoProgress(
                    candidate_digest=digest,
                    validation_fingerprint=fingerprint,
                    validation_feedback=feedback,
                    failure_types=_failure_type_names(exc),
                    reason="exact_candidate_validation_state_cycle",
                ) from exc
            self._admit_validation_revision(
                token=token,
                heartbeat=heartbeat,
                candidate_digest=digest,
                validation_fingerprint=fingerprint,
                validation_feedback=feedback,
                failure_types=_failure_type_names(exc),
            )
            self.candidates.clear_reviewed(scope)
            assert tree is not None
            return job, tree, feedback

        if already_validated:
            self._consumed_validation_states.pop(job.job_id, None)
            self._consumed_validation_fingerprints.pop(job.job_id, None)
            return None
        heartbeat.renew_now()
        heartbeat.stop()
        heartbeat.raise_if_failed()
        self.candidates.mark_reviewed(
            seal,
            claim_scope=scope,
        )
        self._consumed_validation_states.pop(job.job_id, None)
        self._consumed_validation_fingerprints.pop(job.job_id, None)
        self._write(lambda store: store.mark_awaiting_review(token, digest))
        return None

    def _admit_validation_revision(
        self,
        *,
        token: ClaimToken,
        heartbeat: _ClaimHeartbeat,
        candidate_digest: str,
        validation_fingerprint: str,
        validation_feedback: str,
        failure_types: tuple[str, ...],
    ) -> None:
        """Ask an optional host policy before discarding the validating fence."""

        try:
            hook = getattr(self.generator, "admit_validation_revision", None)
            if hook is None:
                return
            if not callable(hook):
                raise GeneratorDecisionError(
                    "generator validation revision admission hook is invalid"
                )
            decision = hook(
                ValidationRevisionAdmissionRequest(
                    candidate_digest=candidate_digest,
                    validation_fingerprint=validation_fingerprint,
                )
            )
            if decision is ValidationRevisionAdmission.PROCEED:
                return
            if decision is ValidationRevisionAdmission.STOP_WITH_CURRENT_CANDIDATE:
                raise ValidationRevisionBudgetStop(
                    candidate_digest=candidate_digest,
                    validation_fingerprint=validation_fingerprint,
                    validation_feedback=validation_feedback,
                    failure_types=failure_types,
                )
            raise GeneratorDecisionError(
                "generator validation revision admission decision is invalid"
            )
        except BaseException:
            heartbeat.stop()
            try:
                self._write(lambda store: store.release_claim(token))
            except BaseException:
                # Preserve the admission/validation failure. A stale claim is
                # lease-bounded and recovery can safely retake validating.
                pass
            raise

    def _validate_candidate(
        self,
        token: ClaimToken,
        contract: PackageContract,
        *,
        apex_domain_id: int,
        source: Path,
        heartbeat: _ClaimHeartbeat,
    ) -> bool:
        """Validate exact sealed bytes; return true if another CAS finished it."""

        heartbeat.renew_now()
        heartbeat.pause()
        heartbeat.raise_if_failed()
        try:
            expected = self._write(
                lambda store: store.assert_validation_fence(
                    token,
                    expected_digest=contract.digest,
                )
            )
            operation = ValidationOperation(
                job_id=str(token.job_id),
                candidate_id=token.job_id,
                tree_digest=contract.digest,
            )
            return self._dispatch_validation_with_recovery(
                expected,
                operation,
            )
        finally:
            heartbeat.resume()

    def _dispatch_validation_with_recovery(
        self,
        expected: JobSnapshot,
        operation: ValidationOperation,
    ) -> bool:
        """Run exact validation, allowing one proven-safe full redispatch."""

        retried_from_prepare = False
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
                # Once dispatch began, a malformed or missing result cannot
                # prove that the validation root transaction rolled back.
                action = self._recover_validation_unknown(
                    expected,
                    operation,
                    failure=exc,
                )

            if action is ValidationRecoveryAction.VALIDATED:
                return True
            if action is not ValidationRecoveryAction.RETRY_FROM_PREPARE:
                raise AssertionError("validation recovery returned no terminal action")
            if retried_from_prepare:
                raise ValidationOutcomeUnknown(
                    "validation rollback remained unknown after exact retry"
                )
            retried_from_prepare = True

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
        seal = self.candidates.find(
            operation.candidate_id,
            operation.tree_digest,
        )
        tree = self.candidates.tree(seal)
        package_id = self.candidates.package_hint(operation.candidate_id)

        frozen_identity = (
            expected.state == STATE_VALIDATING
            and str(expected.job_id) == operation.job_id
            and expected.job_id == operation.candidate_id
            and expected.candidate_digest == operation.tree_digest
            and tree.digest == operation.tree_digest
            and package_id == expected.target_package_id
        )
        common_identity = (
            observed.job_id == expected.job_id
            and observed.apex_domain_id == expected.apex_domain_id
            and observed.target_package_id == expected.target_package_id
            and observed.operation == expected.operation
            and observed.candidate_digest == operation.tree_digest
        )
        pending = (
            common_identity
            and observed.state == STATE_VALIDATING
            and observed.claim_owner == expected.claim_owner
            and observed.claim_epoch == expected.claim_epoch
        )
        committed = (
            common_identity
            and observed.state == STATE_AWAITING_REVIEW
            and observed.claim_owner is None
            and observed.claim_epoch >= expected.claim_epoch
            and self._has_review_proof(observed)
        )
        return ValidationReadback(
            job_id=str(observed.job_id),
            candidate_id=seal.job_id,
            tree_digest=seal.digest,
            backend_terminated=backend_terminated,
            validation_committed=committed,
            identity_consistent=frozen_identity and (pending or committed),
        )

    def _validation_backend_terminated(
        self,
        operation: ValidationOperation,
    ) -> bool:
        with self.session_scope() as session:
            return self.validation.backend_probe(session, operation)

    def _run_review_revalidation(self, job_id: int) -> None:
        """Recreate the durable proof from the exact sealed review."""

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
        if job.candidate_digest is None:
            raise WorkflowRunnerError("review job lacks its candidate digest")
        token = lease.token
        scope = CandidateScope(job_id=job.job_id, claim_epoch=token.epoch)
        self._write(
            lambda store: store.resume_review_validation(
                token,
                expected_digest=job.candidate_digest,
            )
        )
        assert job.target_package_id is not None
        self.candidates.fence_claim(
            scope,
            package_id=job.target_package_id,
            retain_reviewed=True,
        )
        try:
            seal = self.candidates.find(job.job_id, job.candidate_digest)
            tree = self.candidates.tree(seal)
            try:
                self.candidates.reviewed(job.job_id)
            except CandidateStoreError:
                self.candidates.clear_reviewed(scope)
            contract = validate_package_contract(tree)
            already_validated = self._validate_candidate(
                token,
                contract,
                apex_domain_id=int(job.apex_domain_id),
                source=self.candidates.snapshot_path(seal),
                heartbeat=heartbeat,
            )
        except ValidationOutcomeUnknown:
            heartbeat.stop()
            raise
        except CandidateStoreError as exc:
            heartbeat.stop()
            self._release_claim_if_current(token)
            raise PublicationRetry(
                "review candidate validation is unavailable",
                failure_type=type(exc).__name__,
                failure_types=_failure_type_names(exc),
            ) from exc
        except BaseException as exc:
            policy = self.validation.failure_policy(exc)
            if policy == "retry":
                heartbeat.stop()
                self._release_claim_if_current(token)
                raise PublicationRetry(
                    "review revalidation infrastructure is unavailable",
                    failure_type=type(exc).__name__,
                    failure_types=_failure_type_names(exc),
                ) from exc
            if policy == "revise":
                # Keep the exact sealed digest fenced.  The next worker enters
                # `_resume_interrupted_validation`, where the common revision
                # admission policy runs before any model call.
                self.candidates.clear_reviewed(scope)
                heartbeat.stop()
                self._release_claim_if_current(token)
                return
            raise WorkflowRunnerError(
                f"invalid validation failure policy: {policy!r}"
            ) from exc

        if already_validated:
            return
        heartbeat.renew_now()
        heartbeat.stop()
        heartbeat.raise_if_failed()
        self.candidates.mark_reviewed(
            seal,
            claim_scope=scope,
        )
        self._write(
            lambda store: store.mark_awaiting_review(
                token,
                job.candidate_digest,
            )
        )

    def _resolved_review_contract(
        self,
        tree: PackageTree,
        review: CandidateReview | None,
    ) -> PackageContract:
        if review is None:
            raise CandidateStoreError("reviewed candidate proof is missing")
        if review.digest != tree.digest:
            raise CandidateStoreError("review proof belongs to another candidate")
        package = parse_package_contract(tree)
        validate_package_imports(package)
        return package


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
        if type(current) in {
            LifecycleContractError,
            LifecycleLoadError,
            MissingCandidateModule,
        }:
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
    """Remove infrastructure coordinates from this run's own symptom text.

    The sandboxed invocation cannot observe prior rounds or host secrets, so
    only defense-in-depth patterns are replaced: loopback endpoints (the proxy
    pool lives behind one) and host-absolute path prefixes.  Credential-shaped
    assignment values are redacted with the central model-visibility rule; an
    ambiguous assignment drops the whole message rather than risk a partial
    value crossing.
    """

    scrubbed = _LOCAL_ENDPOINT_RE.sub("[local-endpoint]", text)
    scrubbed = _HOST_PATH_RE.sub("[host-path]", scrubbed)
    redacted, _count, ambiguous = credential_redactor(scrubbed)
    if ambiguous:
        return None
    redacted = redacted[:600].strip()
    return redacted or None


def _no_op_validation_revision_feedback(
    previous_feedback: str,
    *,
    limit: int = 4000,
) -> str:
    """Wrap already-safe validation feedback without reopening its exception."""

    from aichiver.site_ai.workflow.feedback import (
        ValidationFeedbackError,
        dumps_summary,
        fallback_summary,
        loads_summary,
        no_op_summary,
    )

    try:
        previous = loads_summary(previous_feedback)
        if "previous_failure" in previous:
            raise ValidationFeedbackError("nested no-op feedback is invalid")
    except (TypeError, ValueError, ValidationFeedbackError):
        previous = fallback_summary()
    return dumps_summary(no_op_summary(previous), limit=limit)


def _validation_feedback_fingerprint(feedback: str) -> str:
    """Hash only the already-scrubbed, bounded validation diagnostics."""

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
