from __future__ import annotations

from dataclasses import dataclass

from site_package_sdk import ProcessUrlRequest

from aichiver.site_ai.runtime.context.base import RouteIdentity


@dataclass(frozen=True, slots=True)
class ProcessUrlBinding:
    package_id: int
    request: ProcessUrlRequest

    def __post_init__(self) -> None:
        if (
            type(self.package_id) is not int
            or not -(2**31) <= self.package_id <= 2**31 - 1
        ):
            raise ValueError("package_id must be a signed 32-bit integer")
        if type(self.request) is not ProcessUrlRequest:
            raise TypeError("request must be ProcessUrlRequest")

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


__all__ = ["PeriodicBinding", "ProcessUrlBinding", "RenderBinding"]
