"""Calls, observations and failures shared by host resources and package Cells."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from aichiver.db.enums import GetUrlErrorKind


class PackageRuntimeError(RuntimeError):
    """Base class for package-runtime failures."""


class PackageUnavailable(PackageRuntimeError):
    """The selected package has no callable current source."""


class PackageDraining(PackageRuntimeError):
    """The package is temporarily refusing new calls inside ``drain``."""


class PackageRevisionChanged(PackageRuntimeError):
    """The caller's source revision no longer matches the current package."""


class PackageCellCrashed(PackageRuntimeError):
    """The package process ended before a complete response."""


class PackageCallCancelled(PackageCellCrashed):
    """An explicit cancellation stopped this package call."""


class PackageCallTimedOut(PackageRuntimeError):
    """A call exceeded its deadline and was cancelled before its result."""


class PackageCallCycle(PackageRuntimeError):
    """A nested call re-entered a package already in the current call stack."""


class PackageContractError(PackageRuntimeError):
    """A fixed package file or callable violates the runtime contract."""


class PackageCallFailed(PackageRuntimeError):
    """Package code raised inside its operation transaction."""

    def __init__(self, error_kind: str, message: str, remote_traceback: str = "") -> None:
        self.error_kind = error_kind
        self.remote_message = message
        self.remote_traceback = remote_traceback
        super().__init__(f"{error_kind}: {message}")

    def __reduce__(self):
        return type(self), (self.error_kind, self.remote_message, self.remote_traceback)


@dataclass(frozen=True, slots=True)
class FetchFailureObservation:
    """Confirmed selected-GET transport failure, independent of package SQL."""

    url_id: int
    attempted_at: datetime
    error_kind: GetUrlErrorKind


@dataclass(frozen=True, slots=True)
class FetchSuccessObservation:
    """The selected-GET success written by this operation's known COMMIT."""

    url_id: int
    attempted_at: datetime
    http_status: int | None


@dataclass(slots=True)
class CallObservations:
    """Host-only observations the caller settles after the package transaction."""

    fetch_failure: FetchFailureObservation | None = None
    committed_fetch_success: FetchSuccessObservation | None = None


class CancellationSignal(Protocol):
    def is_set(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class Invocation:
    package_id: int
    entry: str  # router, frontend, periodic, admission or lifecycle
    function_name: str
    kwargs: Mapping[str, object] = field(default_factory=dict)
    url: str | None = None
    commit: bool = True
    deadline: float | None = None


__all__ = [
    "CallObservations",
    "CancellationSignal",
    "FetchFailureObservation",
    "FetchSuccessObservation",
    "Invocation",
    "PackageCallCancelled",
    "PackageCallCycle",
    "PackageCallFailed",
    "PackageCallTimedOut",
    "PackageCellCrashed",
    "PackageContractError",
    "PackageDraining",
    "PackageRevisionChanged",
    "PackageRuntimeError",
    "PackageUnavailable",
]
