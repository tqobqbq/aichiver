"""Calls, observations and failures shared by host resources and package Cells."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from typing import Literal

from aichiver.db.enums import GetUrlErrorKind


class PackageRuntimeError(RuntimeError):
    """Base class for package-runtime failures."""


class HostProcessingError(RuntimeError):
    """Host setup, supervision, infrastructure or post-processing failed."""


class PackageUnavailable(PackageRuntimeError):
    """The selected package has no callable current source."""


RouteState = Literal["ready", "waiting", "modifying", "unavailable"]


@dataclass(frozen=True, slots=True)
class CallDeferred:
    """No script ran. The caller decides how to handle this routing state."""

    state: RouteState


class PackageDraining(PackageRuntimeError):
    """Another writer already owns this package's modification barrier."""


class PackageRevisionChanged(PackageRuntimeError):
    """The caller's source revision no longer matches the current package."""


class PackageCellCrashed(PackageRuntimeError):
    """The package process ended before a complete response."""


class PackageCallCancelled(PackageRuntimeError):
    """An explicit cancellation stopped this package call."""


class PackageCallTimedOut(PackageRuntimeError):
    """A call exceeded its deadline and was cancelled before its result."""


class PackageCallCycle(PackageRuntimeError):
    """A nested call re-entered a package already in the current call stack."""


class PackageContractError(PackageRuntimeError):
    """A fixed package file or callable violates the runtime contract."""


class PackageSettlementFailed(PackageRuntimeError):
    """The host could not confirm durable settlement of acquisition receipts."""


class PackageCallFailed(PackageRuntimeError):
    """Package code raised; earlier committed stages may already exist."""

    def __init__(self, error_kind: str, message: str, remote_traceback: str = "") -> None:
        self.error_kind = error_kind
        self.remote_message = message
        self.remote_traceback = remote_traceback
        super().__init__(f"{error_kind}: {message}")

    def __reduce__(self):
        return type(self), (self.error_kind, self.remote_message, self.remote_traceback)


CONTROL_FAILURES = (
    PackageCallCancelled, PackageDraining, PackageUnavailable,
    PackageRevisionChanged, PackageSettlementFailed,
)


@dataclass(frozen=True, slots=True)
class FetchFailureObservation:
    """Confirmed selected-GET transport failure, independent of package SQL."""

    url_id: int
    attempted_at: datetime
    error_kind: GetUrlErrorKind


@dataclass(frozen=True, slots=True)
class FetchObservation:
    """The selected-GET response written by this operation's known COMMIT."""

    url_id: int
    attempted_at: datetime
    http_status: int | None
    success_at: datetime | None = None
    error_kind: GetUrlErrorKind | None = None


@dataclass(slots=True)
class CallObservations:
    """Host-only observations the caller settles after the package call."""

    started: bool = False
    http_status: int | None = None
    request_error: GetUrlErrorKind | None = None
    fetch_failure: FetchFailureObservation | None = None
    committed_fetch_observation: FetchObservation | None = None
    failure_count_owned: bool = False
    package_returned: bool = False
    host_failure: bool = False
    settled_score: int | None = None
    settled_page_pct: int | None = None
    host_phases: dict[str, dict[str, float | None]] = field(default_factory=dict)
    # SDK requests served for the entry task, by host function name.
    sdk_calls: Counter[str] = field(default_factory=Counter)
    validation_phase: str = "imports"
    validation_stages: dict[str, Counter[str]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ValidationError:
    error_type: str
    message: str
    traceback: str = ""

    def as_dict(self) -> dict[str, str]:
        return {"type": self.error_type, "message": self.message, "traceback": self.traceback}


@dataclass(frozen=True, slots=True)
class ValidationReport:
    """Lifecycle progress, including completed work when a validation fails."""

    seconds: float
    sdk_calls: Mapping[str, int]
    phase: str = "complete"
    stages: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    error: ValidationError | None = None
    validation_scope: str = "rollback_lifecycle"
    snapshot_id: str | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "status": "ok" if self.error is None else "error", "phase": self.phase,
            "validation_scope": self.validation_scope,
            **({"snapshot_id": self.snapshot_id} if self.snapshot_id is not None else {}),
            "not_covered": (["committed_call_reentry"]
                            if self.validation_scope == "rollback_lifecycle" else []),
            "seconds": round(self.seconds, 3), "sdk_calls": dict(sorted(self.sdk_calls.items())),
            "stages": {phase: dict(sorted(calls.items())) for phase, calls in self.stages.items()},
            "error": None if self.error is None else self.error.as_dict(),
        }


CallFailure = Literal["interrupted", "unsettled", "failed"]


def call_failure(failure: Exception, observations: CallObservations) -> CallFailure:
    """Classify a failed call for its caller's settlement.

    ``interrupted`` reached no package outcome; ``unsettled`` committed package
    work whose receipts could not be confirmed; ``failed`` is a processing failure.
    """
    if isinstance(failure, PackageSettlementFailed):
        return "unsettled"
    if isinstance(failure, (PackageCallCancelled, PackageDraining, PackageUnavailable)) or (
        isinstance(failure, PackageCallTimedOut) and not observations.started
    ):
        return "interrupted"
    return "failed"


class CancellationSignal(Protocol):
    def is_set(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class Invocation:
    package_id: int
    entry: str  # router, frontend, periodic, admission or lifecycle
    function_name: str
    kwargs: Mapping[str, object] = field(default_factory=dict)
    url: str | None = None
    deadline: float | None = None

    @property
    def commit(self) -> bool:
        return (self.entry, self.function_name) != ("lifecycle", "validate")


__all__ = [
    "CONTROL_FAILURES",
    "CallDeferred",
    "CallFailure",
    "CallObservations",
    "CancellationSignal",
    "FetchFailureObservation",
    "FetchObservation",
    "Invocation",
    "HostProcessingError",
    "PackageCallCancelled",
    "PackageCallCycle",
    "PackageCallFailed",
    "PackageCallTimedOut",
    "PackageCellCrashed",
    "PackageContractError",
    "PackageDraining",
    "PackageRevisionChanged",
    "PackageRuntimeError",
    "PackageSettlementFailed",
    "PackageUnavailable",
    "RouteState",
    "ValidationReport",
    "ValidationError",
    "call_failure",
]
