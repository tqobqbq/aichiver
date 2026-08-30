"""Target selection and commit-native authoring."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from aichiver.site_ai.workflow.proposals import (
    KnowledgeProposalIdentity,
    KnowledgeProposalRound,
)
from aichiver.site_ai.package.asset_lock import PackageAssetLease, package_asset_lock
from aichiver.site_ai.workflow.runner.claims import _ClaimHeartbeat
from aichiver.site_ai.workflow.runner.models import (
    GenerationDisposition,
    GenerationRequest,
    GeneratorDecisionError,
    PublicationRetry,
    TargetDecision,
    TargetKind,
    ValidationStateNoProgress,
    WorkflowRunnerError,
    _failure_type_names,
)
from aichiver.site_ai.workflow.runner.validation import (
    _bounded_feedback,
    _validation_feedback_fingerprint,
)
from aichiver.site_ai.workflow.state import (
    OP_CREATE,
    OP_SELECT,
    STATE_ABORTING,
    STATE_CANCELING,
    STATE_GENERATING,
    STATE_VALIDATING,
    ClaimLease,
    ClaimToken,
    JobSnapshot,
    WorkflowConflict,
    WorkflowInvariantError,
)


class _GenerationOperations:
    def _run_generation(self, job_id: int) -> None:
        observed = self._read(lambda store: store.get_job(job_id))
        if observed.target_package_id is not None:
            with self._target_claim(
                job_id,
                states=(STATE_GENERATING, STATE_VALIDATING),
            ) as (lease, heartbeat, asset_lease):
                self._run_target_generation(
                    lease,
                    heartbeat=heartbeat,
                    asset_lease=asset_lease,
                )
            return

        selection = self._take_claim(job_id, states=(STATE_GENERATING,))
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
                selected = self._write(
                    lambda store: store.create_target(selection.token)
                )
                assert selected.target_package_id is not None
                package_id = selected.target_package_id
            else:
                assert decision.package_id is not None
                package_id = decision.package_id
            heartbeat.stop()
            self._write(lambda store: store.release_claim(selection.token))

        with (
            package_asset_lock(self.repository.layout, package_id) as asset_lease,
            self._claim_under_asset(
                job_id,
                package_id=package_id,
                states=(STATE_GENERATING,),
                allow_unselected=decision.kind is TargetKind.EXISTING,
            ) as (lease, heartbeat),
        ):
            job = lease.job
            if decision.kind is TargetKind.EXISTING:
                job = self._write(
                    lambda store: store.select_existing_target(
                        lease.token,
                        package_id,
                    )
                )
                lease = ClaimLease(
                    token=lease.token,
                    previous_epoch=lease.previous_epoch,
                    job=job,
                    resumed=lease.resumed,
                )
            elif job.operation != OP_CREATE or job.target_package_id != package_id:
                raise WorkflowConflict("created target changed before authoring")
            self._run_target_generation(
                lease,
                heartbeat=heartbeat,
                asset_lease=asset_lease,
            )

    @contextmanager
    def _target_generation_conversation(
        self,
        job: JobSnapshot,
        *,
        knowledge_proposal_workspace: Path,
    ) -> Iterator[None]:
        hook = getattr(self.generator, "generation_conversation", None)
        if hook is None:
            yield
            return
        if not callable(hook):
            raise GeneratorDecisionError(
                "generator generation conversation hook is invalid"
            )
        manager = hook(
            job,
            knowledge_proposal_workspace=knowledge_proposal_workspace,
        )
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
        lease: ClaimLease,
        *,
        heartbeat: _ClaimHeartbeat,
        asset_lease: PackageAssetLease,
    ) -> None:
        job = lease.job
        token = lease.token
        if job.target_package_id is None or job.apex_domain_id is None:
            raise WorkflowRunnerError("generation target is incomplete")
        asset_lease.validate()
        self._write(lambda store: store.assert_generation_fence(token))
        proposal_round = KnowledgeProposalRound(
            job_id=job.job_id,
            apex_domain_id=job.apex_domain_id,
            review_epoch=token.epoch,
        )
        (
            job,
            proposal_state,
            proposal_workspace,
            proposal_bound_commit,
        ) = self._prepare_claim_proposal(
            lease,
            proposal_round=proposal_round,
        )
        if proposal_state == "sealed":
            commit = job.candidate_commit_oid
            if job.state != STATE_VALIDATING or commit != proposal_bound_commit:
                raise WorkflowRunnerError(
                    "sealed knowledge proposal is not the validating candidate"
                )
            assert commit is not None
            self._complete_validation(
                token=token,
                commit_oid=commit,
                proposal_round=proposal_round,
                heartbeat=heartbeat,
            )
            return

        current_ref = self.repository.candidate_commit(job.job_id, token.epoch)
        base_commit = self._generation_base_commit(
            job,
            current_ref=current_ref,
        )
        feedback: str | None = None
        if job.state == STATE_VALIDATING:
            assert job.candidate_commit_oid is not None
            try:
                already_validated = self._validate_candidate_commit(
                    token,
                    commit_oid=job.candidate_commit_oid,
                    heartbeat=heartbeat,
                )
            except BaseException as exc:
                feedback = self._validation_failure_feedback(
                    exc,
                    token=token,
                    heartbeat=heartbeat,
                    message="interrupted candidate validation is unavailable",
                )
            else:
                if already_validated:
                    return
                self._complete_validation(
                    token=token,
                    commit_oid=job.candidate_commit_oid,
                    proposal_round=proposal_round,
                    heartbeat=heartbeat,
                )
                return

        source = None
        if base_commit is not None:
            source = self.exports.materialize(
                package_id=job.target_package_id,
                commit_oid=base_commit,
            ).source
        workspace = self.workspaces.prepare(
            job_id=job.job_id,
            claim_epoch=token.epoch,
            source=source,
        )
        with self._target_generation_conversation(
            job,
            knowledge_proposal_workspace=proposal_workspace,
        ):
            self._run_generation_loop(
                job=job,
                token=token,
                heartbeat=heartbeat,
                asset_lease=asset_lease,
                workspace=workspace,
                proposal_round=proposal_round,
                proposal_workspace=proposal_workspace,
                proposal_bound_commit=proposal_bound_commit,
                base_commit=base_commit,
                feedback=feedback,
            )

    def _run_generation_loop(
        self,
        *,
        job: JobSnapshot,
        token: ClaimToken,
        heartbeat: _ClaimHeartbeat,
        asset_lease: PackageAssetLease,
        workspace: Path,
        proposal_round: KnowledgeProposalRound,
        proposal_workspace: Path,
        proposal_bound_commit: str | None,
        base_commit: str | None,
        feedback: str | None,
    ) -> None:
        seen_failures: set[str] = set()
        while True:
            heartbeat.renew_now()
            expected_ref = self.repository.candidate_commit(job.job_id, token.epoch)
            disposition = self.generator.generate(
                GenerationRequest(
                    job=job,
                    workspace=workspace,
                    knowledge_proposal_workspace=proposal_workspace,
                    validation_feedback=feedback,
                    authoring_handoff=asset_lease.authoring_handoff(),
                )
            )
            heartbeat.raise_if_failed()
            if disposition is GenerationDisposition.STOP:
                self._write(lambda store: store.request_abort(token))
                heartbeat.stop()
                self._run_cleanup(job.job_id, STATE_ABORTING)
                return
            if disposition is not GenerationDisposition.READY:
                raise GeneratorDecisionError(
                    "generator generate must return READY or STOP"
                )

            asset_lease.validate()
            committed = self.repository.commit_candidate(
                package_id=job.target_package_id,
                job_id=job.job_id,
                claim_epoch=token.epoch,
                expected_current=expected_ref,
                base_commit=base_commit,
            )
            commit = committed.commit_oid
            if expected_ref is not None and commit == expected_ref:
                if feedback is None:
                    raise GeneratorDecisionError(
                        "generator returned READY without changing the claim workspace"
                    )
                fingerprint = _validation_feedback_fingerprint(feedback)
                heartbeat.stop()
                self._release_claim_if_current(token)
                raise ValidationStateNoProgress(
                    candidate_commit_oid=commit,
                    validation_fingerprint=fingerprint,
                    validation_feedback=feedback,
                    failure_types=(),
                    reason="ready_without_candidate_delta",
                )

            self.knowledge_proposals.bind_candidate(
                proposal_round.bind(commit),
                expected_commit_oid=proposal_bound_commit,
            )
            proposal_bound_commit = commit
            coordination = self._package_coordination(job.target_package_id)

            def bind_candidate(store):
                if coordination.current_commit_oid != commit:
                    store.fence_runtime_change(token)
                if job.state == STATE_GENERATING:
                    return store.mark_validating(token, commit)
                if job.state == STATE_VALIDATING:
                    expected_commit = job.candidate_commit_oid
                    if expected_commit is None:
                        raise WorkflowRunnerError(
                            "validating job lost its candidate commit"
                        )
                    return store.replace_validating_candidate(
                        token,
                        expected_commit_oid=expected_commit,
                        replacement_commit_oid=commit,
                    )
                raise WorkflowConflict("generation state changed")

            job = self._write(bind_candidate)

            base_commit = commit
            feedback = None
            try:
                already_validated = self._validate_candidate_commit(
                    token,
                    commit_oid=commit,
                    heartbeat=heartbeat,
                )
            except BaseException as exc:
                feedback = self._validation_failure_feedback(
                    exc,
                    token=token,
                    heartbeat=heartbeat,
                    message="candidate validation infrastructure is unavailable",
                )
                fingerprint = _validation_feedback_fingerprint(feedback)
                if fingerprint in seen_failures:
                    heartbeat.stop()
                    self._release_claim_if_current(token)
                    raise ValidationStateNoProgress(
                        candidate_commit_oid=commit,
                        validation_fingerprint=fingerprint,
                        validation_feedback=feedback,
                        failure_types=_failure_type_names(exc),
                        reason="same_validation_failure_after_candidate_delta",
                    ) from exc
                seen_failures.add(fingerprint)
                continue

            if already_validated:
                return
            self._complete_validation(
                token=token,
                commit_oid=commit,
                proposal_round=proposal_round,
                heartbeat=heartbeat,
            )
            return

    def _prepare_claim_proposal(
        self,
        lease: ClaimLease,
        *,
        proposal_round: KnowledgeProposalRound,
    ) -> tuple[
        JobSnapshot,
        Literal["draft", "sealed"],
        Path,
        str | None,
    ]:
        """Recover only a durably bound candidate; otherwise start clean."""

        job = lease.job
        token = lease.token
        bound = self.knowledge_proposals.bound_identity(job.job_id)
        if bound is None:
            if job.state == STATE_VALIDATING:
                raise WorkflowRunnerError(
                    "validating candidate lacks a durable knowledge proposal binding"
                )
            return self._start_clean_proposal(job, token, proposal_round)

        state = self.knowledge_proposals.has_bound(bound)
        if state is None:
            raise WorkflowRunnerError(
                "knowledge proposal binding lacks its exact durable state"
            )
        if job.state == STATE_GENERATING and state == "sealed":
            # Human Modify and activation revision both start a new proposal
            # round. If their post-commit cleanup was interrupted, the sealed
            # review remains stale evidence rather than a generation takeover.
            return self._start_clean_proposal(job, token, proposal_round)
        if (
            bound.job_id != job.job_id
            or bound.apex_domain_id != job.apex_domain_id
            or bound.review_epoch >= token.epoch
        ):
            raise WorkflowRunnerError("knowledge proposal takeover fence is invalid")

        commit = self.repository.require_commit(bound.candidate_commit_oid)
        if job.state == STATE_GENERATING or job.candidate_commit_oid != commit:
            if (
                self.repository.candidate_commit(job.job_id, bound.review_epoch)
                != commit
            ):
                raise WorkflowRunnerError(
                    "bound orphan candidate lacks its exact claim ref"
                )
        assert job.target_package_id is not None
        coordination = self._package_coordination(job.target_package_id)

        def adopt_candidate(store):
            if coordination.current_commit_oid != commit:
                store.fence_runtime_change(token)
            if job.state == STATE_GENERATING:
                return store.mark_validating(token, commit)
            if job.state == STATE_VALIDATING:
                current = job.candidate_commit_oid
                if current is None:
                    raise WorkflowRunnerError(
                        "validating job lost its candidate commit"
                    )
                if current != commit:
                    return store.replace_validating_candidate(
                        token,
                        expected_commit_oid=current,
                        replacement_commit_oid=commit,
                    )
                return job
            raise WorkflowConflict("generation state changed")

        job = self._write(adopt_candidate)

        target_ref = self.repository.candidate_commit(job.job_id, token.epoch)
        if target_ref is None:
            self.repository.retain_candidate(
                job_id=job.job_id,
                claim_epoch=token.epoch,
                commit_oid=commit,
                expected=None,
            )
        elif target_ref != commit:
            raise WorkflowRunnerError("claim candidate ref conflicts with takeover")
        target = KnowledgeProposalIdentity(
            job_id=job.job_id,
            apex_domain_id=bound.apex_domain_id,
            candidate_commit_oid=commit,
            review_epoch=token.epoch,
        )
        adopted = self.knowledge_proposals.adopt_bound(
            target,
            before_epoch=token.epoch,
        )
        if adopted is None:
            raise WorkflowRunnerError("bound knowledge proposal could not be adopted")
        self._discard_prior_claim_assets(
            job.job_id,
            keep_epoch=token.epoch,
        )
        return job, adopted.state, adopted.workspace, commit

    def _start_clean_proposal(
        self,
        job: JobSnapshot,
        token: ClaimToken,
        proposal_round: KnowledgeProposalRound,
    ) -> tuple[JobSnapshot, Literal["draft"], Path, None]:
        """Start a clean round while preserving only its DB-authoritative base."""

        self.knowledge_proposals.discard_job(job.job_id)
        current = self.repository.candidate_commit(job.job_id, token.epoch)
        base = job.candidate_commit_oid
        if base is None:
            if current is not None:
                self.repository.delete_job_claim_refs(job.job_id, token.epoch)
                self.workspaces.discard_claim(job.job_id, token.epoch)
        else:
            base = self.repository.require_commit(base)
            if current is None:
                self.repository.retain_candidate(
                    job_id=job.job_id,
                    claim_epoch=token.epoch,
                    commit_oid=base,
                    expected=None,
                )
            elif current != base:
                raise WorkflowRunnerError(
                    "claim candidate ref conflicts with the DB candidate"
                )
        workspace = self.knowledge_proposals.prepare(proposal_round)
        self._discard_prior_claim_assets(
            job.job_id,
            keep_epoch=token.epoch,
        )
        return job, "draft", workspace, None

    def _discard_prior_claim_assets(self, job_id: int, *, keep_epoch: int) -> None:
        for ref, _commit in self.repository.job_claim_refs(job_id):
            epoch = int(ref.split("/")[3])
            if epoch != keep_epoch:
                self.repository.delete_job_claim_refs(job_id, epoch)
        self.workspaces.discard_other_claims(
            job_id,
            keep_claim_epoch=keep_epoch,
        )

    def _generation_base_commit(
        self,
        job: JobSnapshot,
        *,
        current_ref: str | None,
    ) -> str | None:
        if current_ref is not None:
            return current_ref
        if job.candidate_commit_oid is not None:
            return self.repository.require_commit(job.candidate_commit_oid)
        if job.target_package_id is None:
            return None
        return self._package_coordination(job.target_package_id).current_commit_oid

    def _package_coordination(self, package_id: int):
        coordination = self._read(
            lambda store: store.lock_package_coordination(package_id)
        )
        if coordination is None:
            raise WorkflowConflict("generation package no longer exists")
        return coordination

    def _validation_failure_feedback(
        self,
        error: BaseException,
        *,
        token: ClaimToken,
        heartbeat: _ClaimHeartbeat,
        message: str,
    ) -> str:
        policy = self.validation.failure_policy(error)
        if policy == "revise":
            return _bounded_feedback(
                error,
                credential_redactor=self._feedback_credential_redactor,
            )
        if policy == "retry":
            heartbeat.stop()
            self._release_claim_if_current(token)
            raise PublicationRetry(
                message,
                failure_type=type(error).__name__,
                failure_types=_failure_type_names(error),
            ) from error
        raise WorkflowRunnerError(
            f"invalid validation failure policy: {policy!r}"
        ) from error

    def _complete_validation(
        self,
        *,
        token: ClaimToken,
        commit_oid: str,
        proposal_round: KnowledgeProposalRound,
        heartbeat: _ClaimHeartbeat,
    ) -> None:
        heartbeat.renew_now()
        heartbeat.stop()
        heartbeat.raise_if_failed()
        expected_best = self.repository.candidate_commit(
            token.job_id,
            token.epoch,
            kind="best",
        )
        self.repository.retain_best(
            job_id=token.job_id,
            claim_epoch=token.epoch,
            commit_oid=commit_oid,
            expected=expected_best,
        )
        self.knowledge_proposals.seal(proposal_round.bind(commit_oid))
        self._write(lambda store: store.mark_awaiting_review(token, commit_oid))


__all__ = []
