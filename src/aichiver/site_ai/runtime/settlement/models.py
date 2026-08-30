from __future__ import annotations

from dataclasses import dataclass, field

from site_package_sdk import ProcessUrlRequest

from aichiver.db.enums import GetUrlErrorKind
from aichiver.integer_limits import SIGNED_INT16_MAX, SIGNED_INT16_MIN
from aichiver.site_ai.runtime.context.base import RouteIdentity
from aichiver.time import validate_project_second


@dataclass(frozen=True, slots=True)
class FetchObservationBaseline:
    last_fetch_attempted_at: int | None = None
    last_fetch_success_at: int | None = None
    last_http_status: int | None = None
    last_fetch_error_kind: GetUrlErrorKind | None = None

    def __post_init__(self) -> None:
        for label in ("last_fetch_attempted_at", "last_fetch_success_at"):
            value = getattr(self, label)
            if value is not None:
                object.__setattr__(self, label, validate_project_second(value))
        status = self.last_http_status
        if status is not None and (
            isinstance(status, bool)
            or not isinstance(status, int)
            or not SIGNED_INT16_MIN <= status <= SIGNED_INT16_MAX
        ):
            raise ValueError("last_http_status must fit a signed 16-bit integer")
        error_kind = self.last_fetch_error_kind
        if error_kind is not None and not isinstance(error_kind, GetUrlErrorKind):
            raise TypeError("last_fetch_error_kind must be GetUrlErrorKind or None")


@dataclass(frozen=True, slots=True)
class StandardFetchFailureObservation:
    error_kind: GetUrlErrorKind

    def __post_init__(self) -> None:
        if not isinstance(self.error_kind, GetUrlErrorKind):
            raise TypeError("error_kind must be GetUrlErrorKind")


@dataclass(frozen=True, slots=True)
class ProcessUrlBinding:
    package_id: int
    request: ProcessUrlRequest
    fetch_baseline: FetchObservationBaseline = field(
        default_factory=FetchObservationBaseline
    )

    def __post_init__(self) -> None:
        if (
            type(self.package_id) is not int
            or not -(2**31) <= self.package_id <= 2**31 - 1
        ):
            raise ValueError("package_id must be a signed 32-bit integer")
        if type(self.request) is not ProcessUrlRequest:
            raise TypeError("request must be ProcessUrlRequest")
        if not isinstance(self.fetch_baseline, FetchObservationBaseline):
            raise TypeError("fetch_baseline must be FetchObservationBaseline")

    @property
    def identity(self) -> RouteIdentity:
        return RouteIdentity(
            package_id=self.package_id,
            apex_domain_id=self.request.apex_domain_id,
            apex_hostname=self.request.apex_hostname,
        )


@dataclass(frozen=True, slots=True)
class PeriodicBinding:
    package_id: int
    apex_domain_id: int | None
    apex_hostname: str | None

    def __post_init__(self) -> None:
        identity = RouteIdentity(
            package_id=self.package_id,
            apex_domain_id=self.apex_domain_id,
            apex_hostname=self.apex_hostname,
        )
        object.__setattr__(self, "package_id", identity.package_id)

    @property
    def identity(self) -> RouteIdentity:
        return RouteIdentity(
            package_id=self.package_id,
            apex_domain_id=self.apex_domain_id,
            apex_hostname=self.apex_hostname,
        )


@dataclass(frozen=True, slots=True)
class RenderBinding:
    package_id: int
    apex_domain_id: int
    apex_hostname: str

    def __post_init__(self) -> None:
        RouteIdentity(
            package_id=self.package_id,
            apex_domain_id=self.apex_domain_id,
            apex_hostname=self.apex_hostname,
        )

    @property
    def identity(self) -> RouteIdentity:
        return RouteIdentity(
            package_id=self.package_id,
            apex_domain_id=self.apex_domain_id,
            apex_hostname=self.apex_hostname,
        )


__all__ = [
    "FetchObservationBaseline",
    "PeriodicBinding",
    "ProcessUrlBinding",
    "RenderBinding",
    "StandardFetchFailureObservation",
]
