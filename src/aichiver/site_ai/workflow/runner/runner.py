"""Workflow command facade and deterministic commit-native stage routing."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from threading import RLock
from typing import Any

from aichiver.site_ai.workflow.proposals import (
    KnowledgeProposalError,
    KnowledgeProposalIdentity,
    KnowledgeProposalPort,
    require_knowledge_proposal_port,
)
from aichiver.site_ai.runtime.frontend import FrontendReleaseStorage
from aichiver.site_ai.source.exports import CommitExportStore
from aichiver.site_ai.source.repository import PackageRepository
from aichiver.site_ai.source.workspaces import CandidateWorkspaceStore
from aichiver.site_ai.workflow.review import ReviewResult, ReviewWorkflow
from aichiver.site_ai.workflow.runner.claims import _ClaimOperations
from aichiver.site_ai.workflow.runner.cleanup import _CleanupOperations
from aichiver.site_ai.workflow.runner.generation import _GenerationOperations
from aichiver.site_ai.workflow.runner.models import (
    ActivationRuntime,
    Clock,
    CoordinationCommitOutcomeUnknown,
    CredentialAssignmentRedactor,
    PackageGenerator,
    ReconcileFailure,
    ReconcileReport,
    SessionScope,
    StoreFactory,
    ValidationRuntime,
    WorkflowRunnerError,
)
from aichiver.site_ai.workflow.runner.publication import _PublicationOperations
from aichiver.site_ai.workflow.runner.validation import _ValidationOperations
from aichiver.site_ai.workflow.state import (
    STATE_ABORTING,
    STATE_ACTIVATED,
    STATE_ACTIVATION_FAILED,
    STATE_AWAITING_REVIEW,
    STATE_CANCELING,
    STATE_DRAINING,
    STATE_FENCING,
    STATE_GENERATING,
    STATE_PUBLISHING,
    STATE_REJECTING,
    STATE_VALIDATING,
    JobSnapshot,
    WorkflowConflict,
    WorkflowNotFound,
)
from aichiver.site_ai.workflow.store.store import WorkflowStore


class WorkflowRunner(
    _GenerationOperations,
    _ValidationOperations,
    _PublicationOperations,
    _CleanupOperations,
    _ClaimOperations,
):
    """Advance one workflow with DB claims and commit-addressed source."""

    def __init__(
        self,
        *,
        session_scope: SessionScope,
        workspaces: CandidateWorkspaceStore,
        repository: PackageRepository,
        exports: CommitExportStore,
        frontend_storage: FrontendReleaseStorage,
        knowledge_proposals: KnowledgeProposalPort,
        generator: PackageGenerator,
        validation: ValidationRuntime,
        activation: ActivationRuntime,
        owner: str,
        store_factory: StoreFactory = WorkflowStore,
        clock: Clock = lambda: datetime.now(UTC),
        claim_ttl: timedelta = timedelta(minutes=5),
        claim_renew_interval: timedelta | None = None,
        feedback_credential_redactor: CredentialAssignmentRedactor,
    ) -> None:
        normalized_owner = owner.strip() if isinstance(owner, str) else ""
        if not normalized_owner:
            raise ValueError("workflow runner owner is required")
        if claim_ttl <= timedelta(0):
            raise ValueError("claim_ttl must be positive")
        renew_interval = claim_renew_interval or claim_ttl / 3
        if renew_interval <= timedelta(0) or renew_interval >= claim_ttl:
            raise ValueError("claim renewal interval must be positive and below TTL")
        layout = repository.layout
        if workspaces.layout is not layout:
            raise ValueError("candidate workspaces and repository must share a layout")
        if exports.layout is not layout or exports.repository is not repository:
            raise ValueError("commit exports and repository must share a layout")
        if not isinstance(frontend_storage, FrontendReleaseStorage):
            raise TypeError("frontend_storage must be FrontendReleaseStorage")
        knowledge_proposals = require_knowledge_proposal_port(
            knowledge_proposals,
            expected_root=layout.knowledge_proposals,
        )
        if not callable(feedback_credential_redactor):
            raise TypeError("feedback_credential_redactor must be callable")
        self.session_scope = session_scope
        self.workspaces = workspaces
        self.repository = repository
        self.exports = exports
        self.frontend_storage = frontend_storage
        self.knowledge_proposals = knowledge_proposals
        self.generator = generator
        self.validation = validation
        self.activation = activation
        self.owner = normalized_owner
        self.store_factory = store_factory
        self.clock = clock
        self.claim_ttl = claim_ttl
        self.claim_renew_interval = renew_interval
        self._feedback_credential_redactor = feedback_credential_redactor
        self._coordination_lock = RLock()

    def accept(
        self,
        job_id: int,
        *,
        expected_commit_oid: str,
        expected_review_epoch: int,
    ) -> ReviewResult:
        self._ensure_review_proof(
            job_id,
            expected_commit_oid,
            expected_review_epoch,
        )
        return self._write(
            lambda store: ReviewWorkflow(store).accept(
                job_id,
                expected_commit_oid=expected_commit_oid,
                expected_review_epoch=expected_review_epoch,
            )
        )

    def modify(
        self,
        job_id: int,
        *,
        instruction: str,
        expected_commit_oid: str | None,
        expected_review_epoch: int,
    ) -> ReviewResult:
        if expected_commit_oid is not None:
            self._ensure_review_proof(
                job_id,
                expected_commit_oid,
                expected_review_epoch,
            )
        result = self._write(
            lambda store: ReviewWorkflow(store).modify(
                job_id,
                instruction=instruction,
                expected_commit_oid=expected_commit_oid,
                expected_review_epoch=expected_review_epoch,
            )
        )
        self.knowledge_proposals.discard_job(job_id)
        return result

    def reject(
        self,
        job_id: int,
        *,
        expected_commit_oid: str,
        expected_review_epoch: int,
    ) -> ReviewResult:
        self._ensure_review_proof(
            job_id,
            expected_commit_oid,
            expected_review_epoch,
        )
        result = self._write(
            lambda store: ReviewWorkflow(store).reject(
                job_id,
                expected_commit_oid=expected_commit_oid,
                expected_review_epoch=expected_review_epoch,
            )
        )
        return result

    def cancel(self, job_id: int) -> JobSnapshot:
        return self._write(lambda store: store.request_user_cancel(job_id))

    def run_once(self, job_id: int) -> bool:
        """Advance one job; return false only for a legitimate waiting state."""

        job = self._read(lambda store: store.get_job(job_id))
        if job.state in {STATE_GENERATING, STATE_VALIDATING}:
            self._run_generation(job_id)
            return True
        if job.state == STATE_PUBLISHING:
            self._run_publication(job_id)
            return True
        if job.state == STATE_ACTIVATED:
            with self._target_claim(
                job_id,
                states=(STATE_ACTIVATED,),
            ) as (lease, heartbeat, _asset_lease):
                self._finish_activation(lease.token, heartbeat=heartbeat)
            return True
        if job.state in {STATE_CANCELING, STATE_ABORTING, STATE_REJECTING}:
            self._run_cleanup(job_id, job.state)
            return True
        if job.state == STATE_ACTIVATION_FAILED:
            return False
        if job.state == STATE_AWAITING_REVIEW:
            if self._has_review_proof(job):
                return False
            self._run_review_revalidation(job.job_id)
            return True
        if job.state in {STATE_FENCING, STATE_DRAINING}:
            return False
        raise WorkflowRunnerError(f"unsupported workflow state: {job.state!r}")

    def reconcile(self) -> ReconcileReport:
        jobs = self._read(lambda store: store.list_jobs())
        visited: list[int] = []
        progressed: list[int] = []
        failures: list[ReconcileFailure] = []
        for job in jobs:
            visited.append(job.job_id)
            try:
                if self.run_once(job.job_id):
                    progressed.append(job.job_id)
            except (WorkflowConflict, WorkflowNotFound):
                continue
            except BaseException as exc:
                failures.append(ReconcileFailure(job.job_id, exc))
        return ReconcileReport(
            visited=tuple(visited),
            progressed=tuple(progressed),
            failures=tuple(failures),
        )

    def _ensure_review_proof(
        self,
        job_id: int,
        expected_commit_oid: str,
        expected_review_epoch: int,
    ) -> JobSnapshot:
        commit = self.repository.require_commit(expected_commit_oid)
        job = self._read(
            lambda store: store.assert_review_fence(
                job_id,
                expected_commit_oid=commit,
                expected_review_epoch=expected_review_epoch,
            )
        )
        if not self._has_review_proof(job):
            raise WorkflowConflict("review proof is unavailable")
        return job

    def _has_review_proof(self, job: JobSnapshot) -> bool:
        commit = job.candidate_commit_oid
        if (
            job.state != STATE_AWAITING_REVIEW
            or commit is None
            or job.apex_domain_id is None
            or job.claim_epoch <= 0
        ):
            return False
        try:
            if (
                self.repository.candidate_commit(job.job_id, job.claim_epoch)
                != commit
            ):
                return False
            self.knowledge_proposals.load(
                KnowledgeProposalIdentity(
                    job_id=job.job_id,
                    apex_domain_id=job.apex_domain_id,
                    candidate_commit_oid=commit,
                    review_epoch=job.claim_epoch,
                )
            )
        except (KnowledgeProposalError, OSError, ValueError):
            return False
        return True

    def _read(self, operation: Callable[[WorkflowStore], Any]) -> Any:
        with self._coordination_lock:
            with self.session_scope() as session:
                return operation(self.store_factory(session))

    def _write(self, operation: Callable[[WorkflowStore], Any]) -> Any:
        with self._coordination_lock:
            commit_started = False
            try:
                with self.session_scope() as session:
                    result = operation(self.store_factory(session))
                    commit_started = True
                    session.commit()
                    return result
            except BaseException as exc:
                if commit_started:
                    raise CoordinationCommitOutcomeUnknown(
                        "coordination COMMIT outcome must be reconciled"
                    ) from exc
                raise


__all__ = ["WorkflowRunner"]
