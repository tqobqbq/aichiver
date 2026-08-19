"""Workflow command facade and deterministic stage routing."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from threading import RLock
from typing import Any

from aichiver.site_ai.source.candidates import CandidateStore, CandidateStoreError
from aichiver.site_ai.source.releases import PackageReleaseStore
from aichiver.site_ai.source.repository import AcceptedRefState, PackageRepository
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
    PublicationOutcomeUnknown,
    ReconcileFailure,
    ReconcileReport,
    ReviewAssetCleanup,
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
    """One deterministic worker plus review commands and saga recovery."""

    def __init__(
        self,
        *,
        session_scope: SessionScope,
        candidate_store: CandidateStore,
        repository: PackageRepository,
        release_store: PackageReleaseStore,
        generator: PackageGenerator,
        validation: ValidationRuntime,
        activation: ActivationRuntime,
        owner: str,
        store_factory: StoreFactory = WorkflowStore,
        clock: Clock = lambda: datetime.now(UTC),
        claim_ttl: timedelta = timedelta(minutes=5),
        claim_renew_interval: timedelta | None = None,
        candidate_knowledge_cleanup: ReviewAssetCleanup,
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
        if release_store.repository is not repository:
            raise ValueError("release store and runner must share a repository")
        if not callable(candidate_knowledge_cleanup):
            raise TypeError("candidate_knowledge_cleanup must be callable")
        if not callable(feedback_credential_redactor):
            raise TypeError("feedback_credential_redactor must be callable")
        self.session_scope = session_scope
        self.candidates = candidate_store
        self.repository = repository
        self.releases = release_store
        self.generator = generator
        self.validation = validation
        self.activation = activation
        self.owner = normalized_owner
        self.store_factory = store_factory
        self.clock = clock
        self.claim_ttl = claim_ttl
        self.claim_renew_interval = renew_interval
        self._candidate_knowledge_cleanup = candidate_knowledge_cleanup
        self._feedback_credential_redactor = feedback_credential_redactor
        self._coordination_lock = RLock()
        # A successful changed-candidate model turn consumes both the exact
        # content/failure state and its normalized failure identity. Reproducing
        # that failure on different bytes is not semantic validation progress.
        self._consumed_validation_states: dict[
            int,
            set[tuple[str, str]],
        ] = {}
        self._consumed_validation_fingerprints: dict[int, set[str]] = {}

    # -- Human commands -------------------------------------------------------

    def accept(
        self,
        job_id: int,
        *,
        expected_digest: str,
        expected_review_epoch: int,
    ) -> ReviewResult:
        self._ensure_review_proof(
            job_id,
            expected_digest,
            expected_review_epoch,
        )
        result = self._write(
            lambda store: ReviewWorkflow(store).accept(
                job_id,
                expected_digest=expected_digest,
                expected_review_epoch=expected_review_epoch,
            )
        )
        return result

    def modify(
        self,
        job_id: int,
        *,
        instruction: str,
        expected_digest: str | None,
        expected_review_epoch: int,
    ) -> ReviewResult:
        if expected_digest is not None:
            self._ensure_review_proof(
                job_id,
                expected_digest,
                expected_review_epoch,
            )
        result = self._write(
            lambda store: ReviewWorkflow(store).modify(
                job_id,
                instruction=instruction,
                expected_digest=expected_digest,
                expected_review_epoch=expected_review_epoch,
            )
        )
        return result

    def reject(
        self,
        job_id: int,
        *,
        expected_digest: str,
        expected_review_epoch: int,
    ) -> ReviewResult:
        job = self._ensure_review_proof(
            job_id,
            expected_digest,
            expected_review_epoch,
        )
        status = self._accepted_ref_status(job)
        if status is AcceptedRefState.UNKNOWN:
            self._write(
                lambda store: store.fence_indeterminate_review(
                    job_id,
                    expected_digest=expected_digest,
                    expected_review_epoch=expected_review_epoch,
                )
            )
            raise PublicationOutcomeUnknown(
                "accepted-ref state is indeterminate; review remains fenced"
            )
        result = self._write(
            lambda store: ReviewWorkflow(store).reject(
                job_id,
                expected_digest=expected_digest,
                expected_review_epoch=expected_review_epoch,
            )
        )
        return result

    def cancel(self, job_id: int) -> JobSnapshot:
        # The durable state/epoch CAS immediately invalidates every worker and
        # review command.  Candidate fencing belongs to `_run_cleanup`, where
        # it is serialized by the target package asset lock.
        return self._write(lambda store: store.request_user_cancel(job_id))

    # -- Worker dispatch ------------------------------------------------------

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
                self._write(
                    lambda store: store.assert_asset_fence(
                        lease.token,
                        expected_state=STATE_ACTIVATED,
                    )
                )
                self._finish_activation(lease.token, heartbeat=heartbeat)
            return True
        if job.state in {STATE_CANCELING, STATE_ABORTING, STATE_REJECTING}:
            self._run_cleanup(job_id, job.state)
            return True
        if job.state == STATE_ACTIVATION_FAILED:
            self._protect_activation_failed(job)
            return False
        if job.state == STATE_AWAITING_REVIEW:
            assert job.candidate_digest is not None
            try:
                seal = self.candidates.find(job.job_id, job.candidate_digest)
                self.candidates.tree(seal)
            except CandidateStoreError:
                pass
            if self._has_review_proof(job):
                return False
            self._run_review_revalidation(job.job_id)
            return True
        if job.state in {STATE_FENCING, STATE_DRAINING}:
            # The package-delete coordinator owns these states.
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
                # Another valid worker or reviewer won the CAS.
                continue
            except BaseException as exc:
                failures.append(ReconcileFailure(job.job_id, exc))
        return ReconcileReport(
            visited=tuple(visited),
            progressed=tuple(progressed),
            failures=tuple(failures),
        )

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
                # Operation/CAS failures happen before commit_started.  Once
                # commit() begins, neither a driver exception nor a context
                # cleanup exception proves that the transaction aborted.
                if commit_started:
                    raise CoordinationCommitOutcomeUnknown(
                        "coordination COMMIT outcome must be reconciled"
                    ) from exc
                raise
