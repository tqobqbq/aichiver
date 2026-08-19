from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from types import ModuleType

from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.db.enums import ApexDomainStatus
from aichiver.db.models import ApexDomain, SiteAiPackage
from aichiver.scheduler.domain_identity import extract_domain_parts
from aichiver.site_ai.runtime.context.base import RouteIdentity
from aichiver.site_ai.runtime.package_registry import (
    PackageRegistry,
    PackageSnapshotError,
)
from aichiver.url_identity import canonical_wire_url


@dataclass(frozen=True, slots=True)
class RoutedPackage:
    canonical_url: str
    context: object
    router: ModuleType


class DirectPackages:
    """Low-level in-process package resolver exposed as ``ctx.packages``."""

    def __init__(
        self,
        session: Session,
        *,
        registry: PackageRegistry,
        route_context_factory: Callable[[RouteIdentity], object],
    ) -> None:
        if not isinstance(session, Session):
            raise TypeError("direct packages require a SQLAlchemy Session")
        if type(registry) is not PackageRegistry:
            raise TypeError("direct packages require a PackageRegistry")
        if not callable(route_context_factory):
            raise TypeError("route_context_factory must be callable")
        self._session = session
        self._registry = registry
        self._route_context_factory = route_context_factory

    def route_for_url(self, url: str) -> RoutedPackage:
        canonical = canonical_wire_url(url)
        apex_hostname, _subdomain = extract_domain_parts(canonical)
        if not apex_hostname:
            raise ValueError("URL has no routable apex identity")
        row = self._session.execute(
            select(
                ApexDomain.id,
                ApexDomain.site_ai_package_id,
                ApexDomain.apex_hostname,
                ApexDomain.status,
                ApexDomain.site_ai_package_waiting,
                SiteAiPackage.is_active,
            )
            .outerjoin(
                SiteAiPackage,
                SiteAiPackage.id == ApexDomain.site_ai_package_id,
            )
            .where(ApexDomain.apex_hostname == apex_hostname)
        ).one_or_none()
        if row is not None and (
            row.status != ApexDomainStatus.ACTIVE
            or row.site_ai_package_waiting is not False
            or row.is_active is not True
        ):
            raise PackageSnapshotError(
                f"target apex current package is unavailable: {apex_hostname}"
            )
        identity = RouteIdentity(
            package_id=0 if row is None else int(row.site_ai_package_id),
            apex_domain_id=None if row is None else int(row.id),
            apex_hostname=apex_hostname if row is None else str(row.apex_hostname),
        )
        loaded = self._registry.pin_live(identity.package_id)
        return RoutedPackage(
            canonical_url=canonical,
            context=self._route_context_factory(identity),
            router=loaded.router,
        )


__all__ = ["DirectPackages", "RoutedPackage"]
