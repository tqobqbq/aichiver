"""Public workflow runner contracts and coordination value objects."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Literal, Protocol

from aichiver.integer_limits import validate_nonzero_signed_int32
from aichiver.site_ai.package.asset_lock import AuthoringProcessHandoff
from aichiver.site_ai.package.contract import LifecycleContractError
from aichiver.site_ai.runtime.ports import (
    ActivationBackendProbe,
    OperationExecutor,
    ValidationBackendProbe,
)
from aichiver.site_ai.workflow.state import JobSnapshot
from aichiver.site_ai.workflow.store.store import WorkflowStore


class WorkflowRunnerError(RuntimeError):
    """Base class for a runner failure that leaves a recoverable durable state."""


class CoordinationCommitOutcomeUnknown(WorkflowRunnerError):
    """A short coordination COMMIT did not return a trustworthy outcome."""


class PublicationOutcomeUnknown(WorkflowRunnerError):
    """Activation state could not be classified after COMMIT started."""


class ValidationOutcomeUnknown(WorkflowRunnerError):
    """Validation rollback/result state could not be classified safely."""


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
            "profile": "aichiver-validation-state-progress-v1",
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
            "profile": "aichiver-validation-revision-admission-v1",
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


@dataclass(frozen=True, slots=True)
class ValidationRuntime:
    operation_executor: OperationExecutor
    backend_probe: ValidationBackendProbe
    failure_policy: ValidationFailurePolicy = lambda error: (
        "revise" if isinstance(error, LifecycleContractError) else "retry"
    )

    def __post_init__(self) -> None:
        if not callable(getattr(self.operation_executor, "execute", None)):
            raise TypeError("validation operation_executor must define execute(envelope)")
        if not callable(self.backend_probe):
            raise TypeError("validation backend_probe must be callable")


@dataclass(frozen=True, slots=True)
class ActivationRuntime:
    operation_executor: OperationExecutor
    backend_probe: ActivationBackendProbe
    failure_policy: PrepareFailurePolicy = lambda _error: "revise"

    def __post_init__(self) -> None:
        if not callable(getattr(self.operation_executor, "execute", None)):
            raise TypeError("activation operation_executor must define execute(envelope)")
        if not callable(self.backend_probe):
            raise TypeError("activation backend_probe must be callable")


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


class ReviewAssetCleanup(Protocol):
    """Remove unapproved review assets for one terminal workflow."""

    def __call__(
        self,
        *,
        apex_domain_id: int,
        candidate_scope_id: str,
    ) -> bool: ...


class CredentialAssignmentRedactor(Protocol):
    """Redact credential assignments before validation feedback reaches a model."""

    def __call__(self, value: str) -> tuple[str, int, bool]: ...
