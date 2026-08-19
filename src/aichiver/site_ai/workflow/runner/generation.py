"""Target selection, authoring conversation, and candidate admission."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from aichiver.site_ai.package.asset_lock import PackageAssetLease, package_asset_lock
from aichiver.site_ai.package.contract import validate_package_contract
from aichiver.site_ai.package.tree import PackageTree
from aichiver.site_ai.source.candidates import (
    CandidateReview,
    CandidateScope,
    CandidateStoreError,
)
from aichiver.site_ai.source.repository import AcceptedRefState, PackageRepositoryError
from aichiver.site_ai.workflow.runner.claims import _ClaimHeartbeat
from aichiver.site_ai.workflow.runner.models import (
    CoordinationCommitOutcomeUnknown,
    GenerationDisposition,
    GenerationRequest,
    GeneratorDecisionError,
    NoOpValidationRevision,
    PublicationOutcomeUnknown,
    PublicationRetry,
    TargetDecision,
    TargetKind,
    ValidationOutcomeUnknown,
    ValidationStateNoProgress,
    WorkflowRunnerError,
    _failure_type_names,
)
from aichiver.site_ai.workflow.runner.validation import (
    _bounded_feedback,
    _no_op_validation_revision_feedback,
    _validation_feedback_fingerprint,
)
from aichiver.site_ai.workflow.state import (
    OP_CREATE,
    OP_SELECT,
    STATE_ABORTING,
    STATE_CANCELING,
    STATE_GENERATING,
    STATE_VALIDATING,
    ClaimToken,
    JobSnapshot,
    WorkflowConflict,
    WorkflowInvariantError,
)
from aichiver.site_ai.workflow.store.store import WorkflowStore


class _GenerationOperations:
    def _run_generation(self, job_id: int) -> None:
        observed = self._read(lambda store: store.get_job(job_id))
        if observed.target_package_id is not None:
            with self._target_claim(
                job_id,
                states=(STATE_GENERATING, STATE_VALIDATING),
            ) as (lease, heartbeat, asset_lease):
                with self._target_generation_conversation(lease.job):
                    self._run_target_generation(
                        lease.job,
                        token=lease.token,
                        scope=CandidateScope(job_id, lease.token.epoch),
                        heartbeat=heartbeat,
                        asset_lease=asset_lease,
                    )
            return

        selection = self._take_claim(job_id, states=(STATE_GENERATING,))
        decision: TargetDecision
        with self._claim_heartbeat(selection.token) as heartbeat:
            job = selection.job
            if job.operation != OP_SELECT or job.target_package_id is not None:
                raise WorkflowInvariantError("unselected workflow shape is invalid")
            heartbeat.renew_now()
            decision = self.generator.select_target(job)
            heartbeat.raise_if_failed()
            if not isinstance(decision, TargetDecision):
                raise GeneratorDecisionError(
                    "generator select_target must return TargetDecision"
                )
            if decision.kind is TargetKind.NONE:
                self._write(
                    lambda store: store.request_no_target_cancel(selection.token)
                )
                heartbeat.stop()
                self._run_cleanup(job_id, STATE_CANCELING)
                return
            if decision.kind is TargetKind.CREATE:
                job = self._write(lambda store: store.create_target(selection.token))
                assert job.target_package_id is not None
                package_id = job.target_package_id
            else:
                assert decision.package_id is not None
                package_id = decision.package_id
            heartbeat.stop()
            self._write(lambda store: store.release_claim(selection.token))

        with (
            package_asset_lock(
                self.repository.layout,
                package_id,
            ) as asset_lease,
            self._claim_under_asset(
                job_id,
                package_id=package_id,
                states=(STATE_GENERATING,),
                allow_unselected=decision.kind is TargetKind.EXISTING,
            ) as (lease, heartbeat),
        ):
            job = lease.job
            if decision.kind is TargetKind.EXISTING:

                def select_and_freeze_base(store: WorkflowStore) -> JobSnapshot:
                    selected = store.select_existing_target(
                        lease.token,
                        package_id,
                    )
                    self.repository.delete_job_refs(package_id, str(job_id))
                    self.repository.retain_publication_base(package_id, str(job_id))
                    return selected

                try:
                    job = self._write(select_and_freeze_base)
                except CoordinationCommitOutcomeUnknown:
                    # The target CAS may have committed, so its base remains
                    # recovery evidence for the reconciler.
                    raise
                except BaseException:
                    try:
                        self.repository.delete_job_refs(package_id, str(job_id))
                    except PackageRepositoryError:
                        pass
                    raise
            elif job.operation != OP_CREATE or job.target_package_id != package_id:
                raise WorkflowConflict("created target changed before authoring")

            with self._target_generation_conversation(job):
                self._run_target_generation(
                    job,
                    token=lease.token,
                    scope=CandidateScope(job_id, lease.token.epoch),
                    heartbeat=heartbeat,
                    asset_lease=asset_lease,
                )

    @contextmanager
    def _target_generation_conversation(
        self,
        job: JobSnapshot,
    ) -> Iterator[None]:
        """Optionally retain one process-local model thread across revisions."""

        hook = getattr(self.generator, "generation_conversation", None)
        if hook is None:
            yield
            return
        if not callable(hook):
            raise GeneratorDecisionError(
                "generator generation conversation hook is invalid"
            )
        manager = hook(job)
        if not (
            callable(getattr(manager, "__enter__", None))
            and callable(getattr(manager, "__exit__", None))
        ):
            raise GeneratorDecisionError(
                "generator generation conversation must be a context manager"
            )
        with manager:
            yield

    def _run_target_generation(
        self,
        job: JobSnapshot,
        *,
        token: ClaimToken,
        scope: CandidateScope,
        heartbeat: _ClaimHeartbeat,
        asset_lease: PackageAssetLease,
    ) -> None:
        asset_lease.validate()
        self._write(lambda store: store.assert_generation_fence(token))
        self.candidates.fence_claim(
            scope,
            package_id=job.target_package_id,
            retain_reviewed=job.state == STATE_GENERATING,
        )
        recovery_source: PackageTree | None = None
        feedback: str | None = None
        if job.state == STATE_VALIDATING:
            recovery = self._resume_interrupted_validation(
                job,
                token=token,
                scope=scope,
                heartbeat=heartbeat,
            )
            if recovery is None:
                return
            job, recovery_source, feedback = recovery

        self._ensure_publication_base(job)
        workspace = self.candidates.create_workspace(
            scope,
            package_id=job.target_package_id,
            source=(
                recovery_source
                if recovery_source is not None
                else self._generation_source(job)
            ),
        )
        pending_revision_state: tuple[str, str] | None = None
        if feedback is not None:
            if job.candidate_digest is None:
                raise WorkflowRunnerError(
                    "validation revision lacks its failed candidate digest"
                )
            pending_revision_state = (
                job.candidate_digest,
                _validation_feedback_fingerprint(feedback),
            )
        pending_revision_feedback = feedback
        no_op_repair_pending = False
        no_op_origin_state: tuple[str, str] | None = None
        while True:
            heartbeat.renew_now()
            revision_base_digest = (
                job.candidate_digest
                if feedback is not None and job.state == STATE_VALIDATING
                else None
            )
            disposition = self.generator.generate(
                GenerationRequest(
                    job=job,
                    workspace=workspace,
                    validation_feedback=feedback,
                    authoring_handoff=asset_lease.authoring_handoff(),
                )
            )
            heartbeat.raise_if_failed()
            if disposition is GenerationDisposition.STOP:
                self._consumed_validation_states.pop(job.job_id, None)
                self._consumed_validation_fingerprints.pop(job.job_id, None)
                self._write(lambda store: store.request_abort(token))
                heartbeat.stop()
                self._run_cleanup(job.job_id, STATE_ABORTING)
                return
            if disposition is not GenerationDisposition.READY:
                raise GeneratorDecisionError(
                    "generator generate must return READY or STOP"
                )

            seal = self.candidates.freeze(scope)
            tree = self.candidates.tree(seal)
            if revision_base_digest is not None and seal.digest == revision_base_digest:
                if pending_revision_state is None:
                    raise WorkflowRunnerError(
                        "validation revision lost its failed state identity"
                    )
                if pending_revision_feedback is None:
                    raise WorkflowRunnerError(
                        "validation revision lost its failure feedback"
                    )
                no_op = NoOpValidationRevision()
                if no_op_repair_pending:
                    if no_op_origin_state is None:
                        raise WorkflowRunnerError(
                            "explicit no-op repair lost its origin state"
                        )
                    consumed = self._consumed_validation_states.setdefault(
                        job.job_id,
                        set(),
                    )
                    consumed.update((no_op_origin_state, pending_revision_state))
                    heartbeat.stop()
                    self._write(lambda store: store.release_claim(token))
                    raise ValidationStateNoProgress(
                        candidate_digest=revision_base_digest,
                        validation_fingerprint=pending_revision_state[1],
                        validation_feedback=pending_revision_feedback,
                        failure_types=_failure_type_names(no_op),
                        reason="ready_without_candidate_delta",
                    ) from no_op

                no_op_feedback = _no_op_validation_revision_feedback(
                    pending_revision_feedback
                )
                no_op_fingerprint = _validation_feedback_fingerprint(no_op_feedback)
                no_op_state = (revision_base_digest, no_op_fingerprint)
                consumed = self._consumed_validation_states.get(job.job_id)
                if consumed is not None and no_op_state in consumed:
                    heartbeat.stop()
                    self._write(lambda store: store.release_claim(token))
                    raise ValidationStateNoProgress(
                        candidate_digest=revision_base_digest,
                        validation_fingerprint=no_op_fingerprint,
                        validation_feedback=no_op_feedback,
                        failure_types=_failure_type_names(no_op),
                        reason="exact_candidate_validation_state_cycle",
                    ) from no_op

                # Admit exactly one explicit no-op repair without replacing or
                # revalidating the sealed digest.  Do not consume that chance
                # until its model turn returns READY; provider/infrastructure
                # failure before then remains safely retryable.
                self._admit_validation_revision(
                    token=token,
                    heartbeat=heartbeat,
                    candidate_digest=revision_base_digest,
                    validation_fingerprint=no_op_fingerprint,
                    validation_feedback=no_op_feedback,
                    failure_types=_failure_type_names(no_op),
                )
                feedback = no_op_feedback
                no_op_origin_state = pending_revision_state
                pending_revision_state = no_op_state
                pending_revision_feedback = no_op_feedback
                no_op_repair_pending = True
                continue
            self._fence_runtime_change_if_needed(job, token, tree)
            if revision_base_digest is None:
                job = self._write(
                    lambda store: store.mark_validating(token, seal.digest)
                )
            else:
                job = self._write(
                    lambda store: store.replace_validating_candidate(
                        token,
                        expected_digest=revision_base_digest,
                        replacement_digest=seal.digest,
                    )
                )
                if pending_revision_state is None:
                    raise WorkflowRunnerError(
                        "validation revision lost its failed state identity"
                    )
                consumed = self._consumed_validation_states.setdefault(
                    job.job_id,
                    set(),
                )
                consumed.add(pending_revision_state)
                consumed_fingerprints = (
                    self._consumed_validation_fingerprints.setdefault(
                        job.job_id,
                        set(),
                    )
                )
                consumed_fingerprints.add(pending_revision_state[1])
                if no_op_origin_state is not None:
                    consumed.add(no_op_origin_state)
                    consumed_fingerprints.add(no_op_origin_state[1])
                pending_revision_state = None
                pending_revision_feedback = None
                no_op_repair_pending = False
                no_op_origin_state = None
            feedback = None
            try:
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
                policy = self.validation.failure_policy(exc)
                if policy == "retry":
                    heartbeat.stop()
                    self._write(lambda store: store.release_claim(token))
                    raise PublicationRetry(
                        "candidate validation infrastructure is unavailable",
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
                failed_state = (seal.digest, fingerprint)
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
                        candidate_digest=seal.digest,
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
                        candidate_digest=seal.digest,
                        validation_fingerprint=fingerprint,
                        validation_feedback=feedback,
                        failure_types=_failure_type_names(exc),
                        reason="exact_candidate_validation_state_cycle",
                    ) from exc
                self._admit_validation_revision(
                    token=token,
                    heartbeat=heartbeat,
                    candidate_digest=seal.digest,
                    validation_fingerprint=fingerprint,
                    validation_feedback=feedback,
                    failure_types=_failure_type_names(exc),
                )
                pending_revision_state = failed_state
                pending_revision_feedback = feedback
                continue

            if already_validated:
                self._consumed_validation_states.pop(job.job_id, None)
                self._consumed_validation_fingerprints.pop(job.job_id, None)
                return
            heartbeat.renew_now()
            heartbeat.stop()
            heartbeat.raise_if_failed()
            self.candidates.mark_reviewed(
                seal,
                claim_scope=scope,
            )
            self._consumed_validation_states.pop(job.job_id, None)
            self._consumed_validation_fingerprints.pop(job.job_id, None)
            self._write(lambda store: store.mark_awaiting_review(token, seal.digest))
            return

    def _generation_source(
        self,
        job: JobSnapshot,
    ) -> CandidateReview | PackageTree | None:
        if job.target_package_id is None:
            raise WorkflowRunnerError("generation target is missing")
        status = self._accepted_ref_status(job)
        if status is AcceptedRefState.UNKNOWN:
            raise PublicationOutcomeUnknown(
                "generation cannot classify the accepted package ref"
            )
        try:
            reviewed = self.candidates.reviewed(job.job_id)
        except CandidateStoreError:
            self.candidates.clear_reviewed(CandidateScope(job.job_id, job.claim_epoch))
        else:
            if reviewed is not None:
                return reviewed
        if status is AcceptedRefState.ADVANCED:
            return self._accepted_tree(job.target_package_id)
        if job.operation == OP_CREATE:
            commit = self.repository.accepted_commit(job.target_package_id)
            return None if commit is None else self.repository.tree_for_commit(commit)
        return self._accepted_tree(job.target_package_id)
