"""Route URLs to their current package and ask it to admit them."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from aichiver.db.enums import ApexDomainStatus
from aichiver.db.models import ApexDomain, SiteAiPackage
from aichiver.packages.context.parent import PackageAdmission
from aichiver.packages.contracts import PackageUnavailable
from aichiver.url_identity import canonical_wire_url, extract_domain_parts


# An apex routes to its package only while both are active and no authoring
# job is replacing the package. Queries join ``SiteAiPackage`` for this.
APEX_ROUTABLE = and_(
    ApexDomain.status == ApexDomainStatus.ACTIVE,
    ApexDomain.site_ai_package_waiting.is_(False),
    SiteAiPackage.is_active.is_(True),
)


def apex_packages(session: Session, hostnames: Iterable[str]) -> dict[str, int]:
    """Map known apexes to their routable package; unknown apexes route to Package 0."""

    rows = session.execute(
        select(ApexDomain.apex_hostname, ApexDomain.site_ai_package_id, APEX_ROUTABLE.label("routable"))
        .join(SiteAiPackage, SiteAiPackage.id == ApexDomain.site_ai_package_id)
        .where(ApexDomain.apex_hostname.in_(set(hostnames)))
    ).all()
    for row in rows:
        if not row.routable:
            raise PackageUnavailable(f"target apex package is unavailable: {row.apex_hostname}")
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
        package_id = url_package_id(self._session, canonical)
        return self._admission.can_admit_many(package_id=package_id, urls=[canonical])[0]


__all__ = ["APEX_ROUTABLE", "DirectPackages", "apex_packages", "url_package_id"]
