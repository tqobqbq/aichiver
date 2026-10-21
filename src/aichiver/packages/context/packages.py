"""Route URLs to their current package and ask it to admit them."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.db.models import ApexDomain
from aichiver.packages.context.parent import PackageAdmission
from aichiver.packages.routing import apex_routes
from aichiver.url_identity import canonical_wire_url, extract_domain_parts


def apex_packages(session: Session, hostnames: Iterable[str]) -> dict[str, int]:
    """Resolve identities without imposing a business operation's state policy."""

    rows = session.execute(
        select(ApexDomain.apex_hostname, ApexDomain.site_ai_package_id)
        .where(ApexDomain.apex_hostname.in_(set(hostnames)))
    ).all()
    return {row.apex_hostname: row.site_ai_package_id for row in rows}


def url_package_id(session: Session, url: str) -> int:
    apex_hostname, _subdomain = extract_domain_parts(url)
    if not apex_hostname:
        raise ValueError("URL has no routable apex identity")
    return apex_packages(session, (apex_hostname,)).get(apex_hostname, 0)


class DirectPackages:
    """Ask the URL's current package whether it admits the URL."""

    def __init__(self, session: Session, *, admission: PackageAdmission) -> None:
        self._session = session
        self._admission = admission

    def can_admit_url(self, url: str) -> bool:
        canonical = canonical_wire_url(url)
        hostname, _ = extract_domain_parts(canonical)
        route = apex_routes(self._session, (hostname,)).get(hostname)
        if route is not None and route.blacklisted:
            return False
        if route is not None and route.state in {"modifying", "unavailable"}:
            return True
        package_id = 0 if route is None else route.package_id
        return self._admission.can_admit_many(package_id=package_id, urls=[canonical])[0]


__all__ = ["DirectPackages", "apex_packages", "url_package_id"]
