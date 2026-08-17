"""Crash-recoverable execution of the fresh Site-AI workflow.

The database row is the coordination journal; candidate seals, job-scoped Git
refs, immutable releases, and the runtime pointer are the external saga facts.
Every method is safe to call again after an exception.  Human review is the
only path into ``publishing``, and therefore the only path that creates Git
commits.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum
import asyncio
import hashlib
import json
import re
from pathlib import Path
from threading import Event, Lock, RLock, Thread, current_thread
from typing import Any, Iterator, Literal, Protocol

from webarchiver.integer_limits import (
    validate_nonzero_signed_int32,
    validate_signed_int32,
)
from webarchiver.route_packages.gates import ExecutionGateQuarantine, GateBackend
from webarchiver.site_ai.candidate_store import (
    CandidateReview,
    CandidateScope,
    CandidateStore,
    CandidateStoreError,
)
from webarchiver.site_ai.lifecycle_contract import (
    LifecycleContractError,
    LifecycleLoadError,
    MissingCandidateModule,
    ResolvedPackageContract,
    parse_package_contract,
    validate_package_contract,
    validate_package_imports,
)
from webarchiver.site_ai.lifecycle_executor import (
    AcceptedPrepareFailed,
    ActivationCommitOutcomeUnknown,
    ActivationTransaction,
    ActivationTransactionScope,
    ActivationFenceCheck,
    ContextFactory,
    FenceCheck,
    TransactionScope,
    ValidationTransaction,
    ValidationSupervisor,
    ValidationPlanEvidenceMissing,
    ValidationTargetEvidenceMissing,
    execute_accepted_prepare,
    validate_lifecycle,
)
from webarchiver.site_ai.limits import LifecycleLimits
from webarchiver.site_ai.package_releases import (
    PackageRelease,
    PackageReleaseError,
    PackageReleaseStore,
)
from webarchiver.site_ai.package_asset_lock import (
    AuthoringProcessHandoff,
    PackageAssetLease,
    package_asset_lock,
)
from webarchiver.site_ai.package_repository import (
    AcceptedRefState,
    PackageRepository,
    PackageRepositoryError,
    PreparedPackageCommit,
)
from webarchiver.site_ai.package_tree import PackageTree
from webarchiver.site_ai.review_workflow import ReviewResult, ReviewWorkflow
from webarchiver.site_ai.review_assets import remove_candidate_knowledge_scope
from webarchiver.site_ai.workflow_state import (
    EXISTING_CHANGE_OPERATIONS,
    OP_CREATE,
    OP_REPAIR,
    OP_SELECT,
    PACKAGE_ACTIVE,
    PACKAGE_STATES,
    PACKAGE_UPDATING,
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
    ClaimLease,
    ClaimToken,
    JobSnapshot,
    WorkflowConflict,
    WorkflowInvariantError,
    WorkflowNotFound,
)
from webarchiver.site_ai.workflow_store import WorkflowStore


class WorkflowRunnerError(RuntimeError):
    """Base class for a runner failure that leaves a recoverable durable state."""


class CoordinationCommitOutcomeUnknown(WorkflowRunnerError):
    """A short coordination COMMIT did not return a trustworthy outcome."""


class PublicationOutcomeUnknown(WorkflowRunnerError):
    """Activation state could not be classified after COMMIT started."""


class PublicationRetry(WorkflowRunnerError):
    """Publication remains fenced and can be retried without new review."""

    def __init__(
        self,
        message: str,
        *,
        failure_type: str | None = None,
        failure_types: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message)
        names: list[str] = []
        for value in (failure_type, *failure_types):
            if isinstance(value, str) and value.isidentifier() and value not in names:
                names.append(value)
        self.failure_types = tuple(names[:16])
        self.failure_type = self.failure_types[0] if self.failure_types else None


class ValidationStateNoProgress(WorkflowRunnerError):
    """A candidate revision revisited a validation state without progress."""

    def __init__(
        self,
        *,
        candidate_digest: str,
        validation_fingerprint: str,
        validation_feedback: str,
        failure_types: tuple[str, ...],
        reason: Literal[
            "exact_candidate_validation_state_cycle",
            "ready_without_candidate_delta",
            "same_validation_failure_after_candidate_delta",
        ],
    ) -> None:
        if reason == "exact_candidate_validation_state_cycle":
            message = (
                "candidate returned to an exact previously repaired validation "
                "state; automatic revision stopped without progress"
            )
        elif reason == "ready_without_candidate_delta":
            message = (
                "candidate remained byte-identical after explicit no-op repair; "
                "automatic revision stopped without progress"
            )
        elif reason == "same_validation_failure_after_candidate_delta":
            message = (
                "candidate changed after a repair but reproduced the same validation "
                "failure; automatic revision stopped without semantic progress"
            )
        else:  # pragma: no cover - guarded by the typed internal call sites
            raise ValueError("validation no-progress reason is invalid")
        super().__init__(message)
        self.candidate_digest = candidate_digest
        self.validation_fingerprint = validation_fingerprint
        self.validation_feedback = validation_feedback
        self.failure_types = tuple(failure_types[:16])
        self.failure_type = self.failure_types[0] if self.failure_types else None
        self.revision_control = {
            "profile": "webarchiver-validation-state-progress-v1",
            "fingerprint": validation_fingerprint,
            "candidate_digest": candidate_digest,
            "decision": "stop_no_progress",
            "reason": reason,
        }


class NoOpValidationRevision(WorkflowRunnerError):
    """A READY validation revision did not change the candidate bytes."""

    def __init__(self) -> None:
        super().__init__(
            "validation revision produced no candidate digest delta; "
            "change the implicated draft bytes, then validate immediately"
        )


class ValidationRevisionBudgetStop(WorkflowRunnerError):
    """A host admission policy preserved the sealed candidate without a model call."""

    def __init__(
        self,
        *,
        candidate_digest: str,
        validation_fingerprint: str,
        validation_feedback: str,
        failure_types: tuple[str, ...],
    ) -> None:
        super().__init__(
            "candidate revision was not started because the remaining host "
            "budget cannot support a minimum viable model turn"
        )
        self.candidate_digest = candidate_digest
        self.validation_fingerprint = validation_fingerprint
        self.validation_feedback = validation_feedback
        self.failure_types = tuple(failure_types[:16])
        self.failure_type = self.failure_types[0] if self.failure_types else None
        self.revision_control = {
            "profile": "webarchiver-validation-revision-admission-v1",
            "fingerprint": validation_fingerprint,
            "candidate_digest": candidate_digest,
            "decision": "stop_without_model",
            "reason": "minimum_viable_next_turn_unavailable",
        }


class GeneratorDecisionError(WorkflowRunnerError):
    """The injected generator returned an invalid decision."""


class TargetKind(str, Enum):
    NONE = "none"
    CREATE = "create"
    EXISTING = "existing"


class GenerationDisposition(str, Enum):
    READY = "ready"
    STOP = "stop"


class ValidationRevisionAdmission(str, Enum):
    PROCEED = "proceed"
    STOP_WITH_CURRENT_CANDIDATE = "stop_with_current_candidate"


def _failure_type_names(failure: BaseException) -> tuple[str, ...]:
    """Return a bounded, value-independent exception type chain for diagnostics."""

    pending = [failure]
    seen: set[int] = set()
    names: list[str] = []
    while pending and len(names) < 16:
        current = pending.pop()
        identity = id(current)
        if identity in seen:
            continue
        seen.add(identity)
        name = type(current).__name__
        if name.isidentifier() and name not in names:
            names.append(name)
        link = _visible_exception_link(current)
        if link is not None:
            pending.append(link)
        if isinstance(current, BaseExceptionGroup):
            pending.extend(reversed(current.exceptions))
    return tuple(names)


def _visible_exception_link(error: BaseException) -> BaseException | None:
    """Follow the same explicit-cause/suppressed-context rules as traceback."""

    if error.__cause__ is not None:
        return error.__cause__
    if not error.__suppress_context__:
        return error.__context__
    return None


@dataclass(frozen=True, slots=True)
class TargetDecision:
    kind: TargetKind
    package_id: int | None = None

    def __post_init__(self) -> None:
        if self.kind is TargetKind.EXISTING:
            try:
                validate_nonzero_signed_int32(
                    self.package_id,
                    label="existing target package id",
                )
            except ValueError as exc:
                raise GeneratorDecisionError(
                    "existing target decision requires a nonzero signed "
                    "32-bit package id"
                ) from exc
        elif self.package_id is not None:
            raise GeneratorDecisionError(
                "only an existing target decision may contain a package id"
            )


@dataclass(frozen=True, slots=True)
class GenerationRequest:
    job: JobSnapshot
    workspace: Path
    validation_feedback: str | None
    authoring_handoff: AuthoringProcessHandoff


@dataclass(frozen=True, slots=True)
class ValidationRevisionAdmissionRequest:
    candidate_digest: str
    validation_fingerprint: str


class PackageGenerator(Protocol):
    """LLM adapter; it, rather than the runner, decides when to stop revising."""

    def select_target(self, job: JobSnapshot) -> TargetDecision: ...

    def generate(self, request: GenerationRequest) -> GenerationDisposition: ...


SessionScope = Callable[[], AbstractContextManager[Any]]
StoreFactory = Callable[[Any], WorkflowStore]
Clock = Callable[[], datetime]
ValidationFailurePolicy = Callable[[BaseException], Literal["revise", "retry"]]
PrepareFailurePolicy = Callable[[BaseException], Literal["revise", "retry"]]
GlobalLimitsProvider = Callable[[], LifecycleLimits | Mapping[str, object]]


class ValidationFenceStore(Protocol):
    def assert_validation_fence(
        self,
        token: ClaimToken,
        *,
        expected_digest: str,
    ) -> JobSnapshot: ...

    def assert_publication_fence(
        self,
        token: ClaimToken,
        *,
        expected_digest: str,
    ) -> Any: ...


class ActivationStore(ValidationFenceStore, Protocol):
    def activate(
        self,
        token: ClaimToken,
        *,
        expected_digest: str,
        expected_current_package_id: int,
    ) -> JobSnapshot: ...


ValidationStoreFactory = Callable[[ValidationTransaction], ValidationFenceStore]
ValidationTargetProvider = Callable[[int], Sequence[str]]


@dataclass(frozen=True, slots=True)
class ValidationRuntime:
    global_limits: GlobalLimitsProvider
    gate_backend: GateBackend
    quarantine: ExecutionGateQuarantine
    context_factory: ContextFactory
    supervisor: ValidationSupervisor
    store_factory: ValidationStoreFactory
    transaction_scope: TransactionScope
    fence_check: FenceCheck | None = None
    gate_timeout: float | None = None
    target_urls: ValidationTargetProvider | None = None
    failure_policy: ValidationFailurePolicy = lambda error: (
        "revise" if isinstance(error, LifecycleContractError) else "retry"
    )


ActivationStoreFactory = Callable[[ActivationTransaction], ActivationStore]


@dataclass(frozen=True, slots=True)
class ActivationRuntime:
    gate_backend: GateBackend
    quarantine: ExecutionGateQuarantine
    context_factory: ContextFactory
    supervisor: ValidationSupervisor
    store_factory: ActivationStoreFactory
    transaction_scope: ActivationTransactionScope
    fence_check: ActivationFenceCheck | None = None
    gate_timeout: float | None = None
    failure_policy: PrepareFailurePolicy = lambda _error: "revise"


@dataclass(frozen=True, slots=True)
class ReconcileFailure:
    job_id: int
    error: BaseException


@dataclass(frozen=True, slots=True)
class ReconcileReport:
    visited: tuple[int, ...]
    progressed: tuple[int, ...]
    failures: tuple[ReconcileFailure, ...]


@dataclass(frozen=True, slots=True)
class StorageReconcileFailure:
    subject: str
    error: BaseException


@dataclass(frozen=True, slots=True)
class StorageReconcileReport:
    scanned_packages: tuple[int, ...]
    orphan_updating_packages: tuple[int, ...]
    removed_orphan_refs: tuple[tuple[int, str], ...]
    removed_orphan_releases: tuple[tuple[int, str], ...]
    removed_orphan_runtime_packages: tuple[int, ...]
    removed_orphan_candidate_jobs: tuple[int, ...]
    repaired_runtime_pointers: tuple[int, ...]
    failures: tuple[StorageReconcileFailure, ...]


class DeleteReconciler(Protocol):
    def reconcile(self) -> Any: ...


@dataclass(frozen=True, slots=True)
class ReconcileCycleReport:
    deletions: Any | None
    workflows: ReconcileReport
    storage: StorageReconcileReport
    maintenance: Any | None
    maintenance_error: BaseException | None

    @property
    def failures(self) -> tuple[Any, ...]:
        deletion_failures = (
            ()
            if self.deletions is None
            else tuple(getattr(self.deletions, "failures", ()))
        )
        return (
            *deletion_failures,
            *self.workflows.failures,
            *self.storage.failures,
        )


class WorkflowRunner:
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
        candidate_knowledge_cleanup: Callable[..., bool] = (
            remove_candidate_knowledge_scope
        ),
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
        if validation.gate_backend is not activation.gate_backend:
            raise ValueError("validation and activation must share one gate backend")
        if validation.quarantine is not activation.quarantine:
            raise ValueError("validation and activation must share one quarantine")
        if not callable(candidate_knowledge_cleanup):
            raise TypeError("candidate_knowledge_cleanup must be callable")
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
        removed_runtime = self.releases.discard_package(package_id)
        return removed_accepted, removed_runtime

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

        # The package row stays locked through this external mutation window.
        # Every workflow that can expose a new protected ref first takes the
        # same row lock, while the outer asset lock excludes existing writers.
        release_candidates = self.releases.release_commits(package_id)
        accepted = self.repository.accepted_commit(package_id)
        protected = set() if accepted is None else {accepted}
        for journal in self.repository.publishing_refs():
            if journal.package_id != package_id:
                continue
            if journal.base_oid is not None:
                protected.add(journal.base_oid)
            if journal.candidate_oid is not None:
                protected.add(journal.candidate_oid)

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

        discarded: list[str] = []
        for commit_oid in release_candidates:
            if commit_oid in protected:
                continue
            if self.releases.discard_release(
                package_id,
                commit_oid=commit_oid,
            ):
                discarded.append(commit_oid)
        return tuple(discarded), repaired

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

    # -- Generation and rollback validation ----------------------------------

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
                contract = validate_package_contract(
                    tree,
                    global_limits=self.validation.global_limits(),
                )
                self._validate_candidate(
                    token,
                    contract,
                    apex_domain_id=int(job.apex_domain_id),
                    source=self.candidates.snapshot_path(seal),
                    heartbeat=heartbeat,
                )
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
                feedback = _bounded_feedback(exc)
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

            heartbeat.renew_now()
            heartbeat.stop()
            heartbeat.raise_if_failed()
            self.candidates.mark_reviewed(
                seal,
                claim_scope=scope,
                effective_limits=contract.effective_limits,
            )
            self._consumed_validation_states.pop(job.job_id, None)
            self._consumed_validation_fingerprints.pop(job.job_id, None)
            self._write(lambda store: store.mark_awaiting_review(token, seal.digest))
            return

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
            contract = validate_package_contract(
                tree,
                global_limits=self.validation.global_limits(),
            )
            self._validate_candidate(
                token,
                contract,
                apex_domain_id=int(job.apex_domain_id),
                source=self.candidates.snapshot_path(seal),
                heartbeat=heartbeat,
            )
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
            feedback = _bounded_feedback(exc)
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

        heartbeat.renew_now()
        heartbeat.stop()
        heartbeat.raise_if_failed()
        self.candidates.mark_reviewed(
            seal,
            claim_scope=scope,
            effective_limits=contract.effective_limits,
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
        contract: ResolvedPackageContract,
        *,
        apex_domain_id: int,
        source: Path,
        heartbeat: _ClaimHeartbeat,
    ) -> None:
        def fence(
            transaction: ValidationTransaction,
            lease: Any,
            resolved: ResolvedPackageContract,
        ) -> None:
            self.validation.store_factory(transaction).assert_validation_fence(
                token,
                expected_digest=resolved.digest,
            )
            if self.validation.fence_check is not None:
                self.validation.fence_check(transaction, lease, resolved)

        heartbeat.renew_now()
        heartbeat.pause()
        heartbeat.raise_if_failed()
        try:
            target_urls: Sequence[str] = ()
            provider = self.validation.target_urls
            if provider is not None:
                raw_urls = provider(int(apex_domain_id))
                if isinstance(raw_urls, (str, bytes, bytearray)):
                    raise TypeError("validation target URL provider returned text")
                target_urls = tuple(
                    value.strip()
                    for value in raw_urls
                    if isinstance(value, str) and value.strip()
                )[:10]
            validate_lifecycle(
                contract,
                source=source,
                apex_domain_id=int(apex_domain_id),
                gate_backend=self.validation.gate_backend,
                quarantine=self.validation.quarantine,
                fence_check=fence,
                transaction_scope=self.validation.transaction_scope,
                context_factory=self.validation.context_factory,
                supervisor=self.validation.supervisor,
                gate_timeout=self.validation.gate_timeout,
                required_target_urls=target_urls,
            )
        finally:
            heartbeat.resume()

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
            contract = validate_package_contract(
                tree,
                global_limits=self.validation.global_limits(),
            )
            self._validate_candidate(
                token,
                contract,
                apex_domain_id=int(job.apex_domain_id),
                source=self.candidates.snapshot_path(seal),
                heartbeat=heartbeat,
            )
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

        heartbeat.renew_now()
        heartbeat.stop()
        heartbeat.raise_if_failed()
        self.candidates.mark_reviewed(
            seal,
            claim_scope=scope,
            effective_limits=contract.effective_limits,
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
    ) -> ResolvedPackageContract:
        if review is None:
            raise CandidateStoreError("reviewed effective limits are missing")
        if review.digest != tree.digest:
            raise CandidateStoreError("reviewed limits belong to another candidate")
        package = parse_package_contract(tree)
        validate_package_imports(package)
        return ResolvedPackageContract(
            package=package,
            effective_limits=review.effective_limits,
        )

    # -- Accepted publication -------------------------------------------------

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
            self.candidates.fence_claim(
                scope,
                package_id=job.target_package_id,
                retain_reviewed=True,
            )
            try:
                tree = self._publishing_tree(job)
                tree.require_digest(job.candidate_digest)
                contract = self._publication_contract(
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

            fenced_current_package_id: int | None = None

            def fence(
                transaction: ActivationTransaction,
                global_lease: Any,
                package_lease: Any,
                resolved: ResolvedPackageContract,
            ) -> None:
                nonlocal fenced_current_package_id
                observed = self.activation.store_factory(
                    transaction
                ).assert_publication_fence(
                    token,
                    expected_digest=resolved.digest,
                )
                fenced_current_package_id = int(observed.apex_current_package_id)
                if self.activation.fence_check is not None:
                    self.activation.fence_check(
                        transaction,
                        global_lease,
                        package_lease,
                        resolved,
                    )
                self._publish_release(prepared, release)

            def activate(transaction: ActivationTransaction) -> JobSnapshot:
                store = self.activation.store_factory(transaction)
                if fenced_current_package_id is None:
                    raise WorkflowRunnerError("publication fence did not run")
                return store.activate(
                    token,
                    expected_digest=job.candidate_digest,
                    expected_current_package_id=fenced_current_package_id,
                )

            try:
                heartbeat.renew_now()
                heartbeat.stop()
                heartbeat.raise_if_failed()
                execute_accepted_prepare(
                    contract,
                    package_id=job.target_package_id,
                    source=release.source,
                    apex_domain_id=int(job.apex_domain_id),
                    gate_backend=self.activation.gate_backend,
                    quarantine=self.activation.quarantine,
                    fence_check=fence,
                    transaction_scope=self.activation.transaction_scope,
                    context_factory=self.activation.context_factory,
                    supervisor=self.activation.supervisor,
                    activate=activate,
                    gate_timeout=self.activation.gate_timeout,
                )
            except ActivationCommitOutcomeUnknown as exc:
                try:
                    outcome = self._activation_outcome(job)
                except BaseException as observation_error:
                    raise PublicationOutcomeUnknown(
                        "activation COMMIT outcome cannot be read reliably"
                    ) from observation_error
                if outcome == "committed":
                    self._finish_activation(token, heartbeat=heartbeat)
                    return
                if outcome == "not_committed":
                    self._release_claim_if_current(token)
                    raise PublicationRetry(
                        "activation COMMIT was proven not to have committed"
                    ) from exc
                raise PublicationOutcomeUnknown(
                    "activation COMMIT outcome remains indeterminate"
                ) from exc
            except AcceptedPrepareFailed as exc:
                policy = self.activation.failure_policy(exc)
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
                        "accepted prepare failed before COMMIT"
                    ) from exc
                raise WorkflowRunnerError(
                    f"invalid prepare failure policy: {policy!r}"
                ) from exc

            self._finish_activation(token, heartbeat=heartbeat)

    def _publication_contract(
        self,
        job: JobSnapshot,
        tree: PackageTree,
    ) -> ResolvedPackageContract:
        review = self.candidates.reviewed(job.job_id)
        if review is None or review.digest != tree.digest:
            raise CandidateStoreError("publishing candidate lost its reviewed limits")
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
    ) -> None:
        self.repository.advance_accepted(prepared)
        self.releases.activate(
            release,
            expected_current=prepared.runtime_predecessor_oid,
        )

    def _activation_outcome(
        self,
        expected: JobSnapshot,
    ) -> Literal["committed", "not_committed", "unknown"]:
        try:
            observed = self._read(
                lambda store: store.observe_activation(expected.job_id)
            )
        except WorkflowNotFound:
            if expected.apex_domain_id is None or expected.target_package_id is None:
                return "unknown"
            binding = self._read(
                lambda store: store.observe_binding(
                    apex_domain_id=expected.apex_domain_id,
                    package_id=expected.target_package_id,
                )
            )
            return (
                "committed"
                if (
                    binding.package_status == "active"
                    and binding.apex_current_package_id == expected.target_package_id
                    and binding.apex_pending_package_id is None
                    and not binding.apex_waiting
                )
                else "unknown"
            )
        job = observed.job
        if (
            job.state == STATE_ACTIVATED
            and job.target_package_id == expected.target_package_id
            and observed.package_status == "active"
            and observed.apex_current_package_id == expected.target_package_id
            and observed.apex_pending_package_id is None
            and not observed.apex_waiting
        ):
            return "committed"
        if (
            job.state == STATE_PUBLISHING
            and job.candidate_digest == expected.candidate_digest
            and job.target_package_id == expected.target_package_id
            and observed.package_status == "updating"
            and observed.apex_pending_package_id == expected.target_package_id
            and observed.apex_waiting
        ):
            return "not_committed"
        return "unknown"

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

    # -- Abort, cancel, and reject settlement --------------------------------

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
        self.releases.discard_package(package_id)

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

    # -- Small boundaries -----------------------------------------------------

    @contextmanager
    def _target_claim(
        self,
        job_id: int,
        *,
        states: tuple[str, ...],
    ) -> Iterator[tuple[ClaimLease, _ClaimHeartbeat, Any]]:
        """Acquire the package asset lease before advancing the claim epoch."""

        observed = self._read(lambda store: store.get_job(job_id))
        package_id = observed.target_package_id
        if package_id is None:
            raise WorkflowRunnerError("package-scoped workflow has no target")
        with package_asset_lock(self.repository.layout, package_id) as asset_lease:
            with self._claim_under_asset(
                job_id,
                package_id=package_id,
                states=states,
            ) as (lease, heartbeat):
                yield lease, heartbeat, asset_lease

    @contextmanager
    def _claim_under_asset(
        self,
        job_id: int,
        *,
        package_id: int,
        states: tuple[str, ...],
        allow_unselected: bool = False,
    ) -> Iterator[tuple[ClaimLease, _ClaimHeartbeat]]:
        lease = self._take_claim(job_id, states=states)
        target_matches = lease.job.target_package_id == package_id
        selection_matches = (
            allow_unselected
            and lease.job.operation == OP_SELECT
            and lease.job.target_package_id is None
        )
        if not target_matches and not selection_matches:
            self._release_claim_if_current(lease.token)
            raise WorkflowConflict("workflow target changed while awaiting asset lock")
        with self._claim_heartbeat(lease.token) as heartbeat:
            yield lease, heartbeat

    def _take_claim(self, job_id: int, *, states: tuple[str, ...]) -> ClaimLease:
        now = self.clock()
        return self._write(
            lambda store: store.take_claim(
                job_id,
                owner=self.owner,
                now=now,
                expires_at=now + self.claim_ttl,
                states=states,
            )
        )

    @contextmanager
    def _claim_heartbeat(self, token: ClaimToken) -> Iterator[_ClaimHeartbeat]:
        heartbeat = _ClaimHeartbeat(
            token=token,
            interval_seconds=self.claim_renew_interval.total_seconds(),
            renew=lambda: self._write(
                lambda store: store.renew_claim(
                    token,
                    expires_at=self.clock() + self.claim_ttl,
                )
            ),
        )
        with heartbeat:
            yield heartbeat

    def _release_claim_if_current(self, token: ClaimToken) -> None:
        try:
            self._write(lambda store: store.release_claim(token))
        except (WorkflowConflict, WorkflowNotFound):
            pass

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


class _ClaimHeartbeat:
    """Renew one claim while an injected LLM or lifecycle hook is blocking."""

    def __init__(
        self,
        *,
        token: ClaimToken,
        interval_seconds: float,
        renew: Callable[[], Any],
    ) -> None:
        self.token = token
        self.interval_seconds = interval_seconds
        self._renew = renew
        self._stop = Event()
        self._renew_lock = Lock()
        self._failure_lock = Lock()
        self._failure: BaseException | None = None
        self._thread: Thread | None = None
        self._started = False
        self._closed = False

    def __enter__(self) -> _ClaimHeartbeat:
        self.resume()
        return self

    def __exit__(
        self,
        exception_type: object,
        exception: object,
        traceback: object,
    ) -> None:
        self.stop()
        if exception is None:
            self.raise_if_failed()

    def renew_now(self) -> None:
        self.raise_if_failed()
        if self._stop.is_set():
            return
        self._renew_once()
        self.raise_if_failed()

    def raise_if_failed(self) -> None:
        with self._failure_lock:
            failure = self._failure
        if failure is not None:
            raise WorkflowConflict("workflow claim renewal failed") from failure

    def stop(self) -> None:
        self._closed = True
        self.pause()

    def pause(self) -> None:
        self._stop.set()
        thread = self._thread
        if self._started and thread is not None and thread is not current_thread():
            thread.join(timeout=max(1.0, min(self.interval_seconds, 5.0)))
            if thread.is_alive():
                self._record_failure(
                    WorkflowRunnerError("workflow claim renewer did not stop")
                )
        self._thread = None
        self._started = False

    def resume(self) -> None:
        self.raise_if_failed()
        if self._closed or self._started:
            return
        self._stop = Event()
        self._thread = Thread(
            target=self._run,
            name=f"site-ai-claim-{self.token.job_id}-{self.token.epoch}",
            daemon=True,
        )
        self._thread.start()
        self._started = True

    def _run(self) -> None:
        while not self._stop.wait(self.interval_seconds):
            self._renew_once()
            if self._stop.is_set():
                return

    def _renew_once(self) -> None:
        with self._renew_lock:
            if self._stop.is_set():
                return
            try:
                self._renew()
            except BaseException as exc:
                self._record_failure(exc)
                self._stop.set()

    def _record_failure(self, failure: BaseException) -> None:
        with self._failure_lock:
            if self._failure is None:
                self._failure = failure


class WorkflowReconciler:
    """Small lifecycle wrapper suitable for an application lifespan task."""

    def __init__(
        self,
        runner: WorkflowRunner,
        *,
        deletion_reconciler: DeleteReconciler | None = None,
        maintenance: Callable[[], Any] | None = None,
        interval_seconds: float = 1.0,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("reconciler interval must be positive")
        self.runner = runner
        self.deletion_reconciler = deletion_reconciler
        if maintenance is not None and not callable(maintenance):
            raise TypeError("maintenance must be callable or None")
        self.maintenance = maintenance
        self.interval_seconds = float(interval_seconds)
        self.last_report: ReconcileCycleReport | None = None
        self.last_error: BaseException | None = None
        self._stop: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None

    def reconcile_once(self) -> ReconcileCycleReport:
        deletions = (
            None
            if self.deletion_reconciler is None
            else self.deletion_reconciler.reconcile()
        )
        workflows = self.runner.reconcile()
        storage = self.runner.reconcile_storage()
        preliminary = ReconcileCycleReport(
            deletions=deletions,
            workflows=workflows,
            storage=storage,
            maintenance=None,
            maintenance_error=None,
        )
        if preliminary.failures or self.maintenance is None:
            return preliminary
        try:
            maintenance = self.maintenance()
        except BaseException as exc:
            return ReconcileCycleReport(
                deletions=deletions,
                workflows=workflows,
                storage=storage,
                maintenance=None,
                maintenance_error=exc,
            )
        return ReconcileCycleReport(
            deletions=deletions,
            workflows=workflows,
            storage=storage,
            maintenance=maintenance,
            maintenance_error=None,
        )

    def start(self) -> asyncio.Task[None]:
        if self._task is not None and not self._task.done():
            return self._task
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(
            self.run(self._stop),
            name="site-ai-workflow-reconciler",
        )
        return self._task

    async def stop(self) -> None:
        task = self._task
        stop = self._stop
        if task is None or stop is None:
            return
        stop.set()
        await task
        self._task = None
        self._stop = None

    async def run(self, stop: asyncio.Event) -> None:
        """Reconcile until stopped; blocking workflow work stays off the loop."""

        while not stop.is_set():
            try:
                self.last_report = await asyncio.to_thread(self.reconcile_once)
                self.last_error = None
            except asyncio.CancelledError:
                raise
            except BaseException as exc:
                # DB/storage outages are fail-closed facts, not a reason to
                # permanently lose the startup reconciler.
                self.last_error = exc
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.interval_seconds)
            except TimeoutError:
                pass


def _without_lifecycle(tree: PackageTree) -> tuple[object, ...]:
    return tuple(entry for entry in tree.entries if entry.path != "lifecycle.py")


def _bounded_feedback(error: BaseException, *, limit: int = 4000) -> str:
    from webarchiver.site_ai.lifecycle_contract import lifecycle_feedback_issue
    from webarchiver.site_ai.invocation_supervisor import (
        InvocationFailed,
        invocation_feedback_projection,
    )
    from webarchiver.site_ai.validation_feedback_codec import (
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
        if isinstance(current, InvocationFailed):
            projection = invocation_feedback_projection(current)
            stage = projection.stage if projection is not None else None
            # The invocation's own exception chain and candidate code frames
            # are this run's single-round symptom.  They cross to repair
            # feedback after infrastructure coordinates are scrubbed; the
            # cause/context links stay terminal because the chain already
            # carries them in bounded form.  Any post-construction tampering
            # that fails canonical validation drops the extra detail rather
            # than crossing or crashing.
            try:
                diagnostics.append(
                    invocation_diagnostic(
                        stage=stage,
                        candidate_error=_candidate_error_feedback(current),
                        frames=_candidate_frame_feedback(current),
                    )
                )
            except ValidationFeedbackError:
                diagnostics.append(invocation_diagnostic(stage=stage))
            continue
        fixed_codes = {
            LifecycleContractError: "LifecycleContractError",
            LifecycleLoadError: "LifecycleLoadError",
            MissingCandidateModule: "MissingCandidateModule",
            ValidationPlanEvidenceMissing: "ValidationPlanEvidenceMissing",
            ValidationTargetEvidenceMissing: "ValidationTargetEvidenceMissing",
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


def _candidate_frame_feedback(
    error: BaseException,
) -> list[dict[str, object]] | None:
    frames = getattr(error, "frames", ()) or ()
    wire = [
        {
            "role": frame.role,
            "path": frame.path,
            "line": frame.line,
            "function": frame.function,
        }
        for frame in frames
    ]
    return wire or None


def _candidate_error_feedback(
    error: BaseException,
) -> list[dict[str, object]] | None:
    entries: list[dict[str, object]] = []
    for item in getattr(error, "candidate_errors", ()) or ():
        entry: dict[str, object] = {"type": item.type}
        message = _scrub_single_round_message(item.message) if item.message else None
        if message:
            entry["message"] = message
        entries.append(entry)
    return entries or None


def _scrub_single_round_message(text: str) -> str | None:
    """Remove infrastructure coordinates from this run's own symptom text.

    The sandboxed invocation cannot observe prior rounds or host secrets, so
    only defense-in-depth patterns are replaced: loopback endpoints (the proxy
    pool lives behind one) and host-absolute path prefixes.  Credential-shaped
    assignment values are redacted with the central model-visibility rule; an
    ambiguous assignment drops the whole message rather than risk a partial
    value crossing.
    """

    from webarchiver.site_ai.model_visibility import (
        redact_model_visible_credential_assignment_values,
    )

    scrubbed = _LOCAL_ENDPOINT_RE.sub("[local-endpoint]", text)
    scrubbed = _HOST_PATH_RE.sub("[host-path]", scrubbed)
    redacted, _count, ambiguous = redact_model_visible_credential_assignment_values(
        scrubbed
    )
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

    from webarchiver.site_ai.validation_feedback_codec import (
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

    from webarchiver.site_ai.validation_feedback_codec import loads_summary

    decoded = loads_summary(feedback)
    canonical = json.dumps(
        {
            "profile": "webarchiver-validation-fingerprint-v1",
            "feedback": decoded,
        },
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


__all__ = [
    "ActivationRuntime",
    "CoordinationCommitOutcomeUnknown",
    "GenerationDisposition",
    "GenerationRequest",
    "GeneratorDecisionError",
    "NoOpValidationRevision",
    "PackageGenerator",
    "PublicationOutcomeUnknown",
    "PublicationRetry",
    "ReconcileCycleReport",
    "ReconcileFailure",
    "ReconcileReport",
    "StorageReconcileFailure",
    "StorageReconcileReport",
    "TargetDecision",
    "TargetKind",
    "ValidationRevisionAdmission",
    "ValidationRevisionAdmissionRequest",
    "ValidationRevisionBudgetStop",
    "ValidationStateNoProgress",
    "ValidationRuntime",
    "WorkflowReconciler",
    "WorkflowRunner",
    "WorkflowRunnerError",
]
