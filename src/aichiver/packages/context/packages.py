"""Route URLs to their current package and ask it to admit them."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy.orm import Session

from aichiver.packages.context.parent import PackageAdmission
from aichiver.packages.routing import apex_routes
from aichiver.url_identity import canonical_wire_url, extract_apex_domain


def route_admission(
    session: Session, admission: PackageAdmission, items: Sequence[tuple[str, str]],
) -> dict[str, bool]:
    """Admit unique canonical URLs grouped by target package, in first-seen order."""
    routes = apex_routes(session, dict.fromkeys(hostname for hostname, _ in items))
    accepted: dict[str, bool] = {}
    targets: dict[int, list[str]] = {}
    for hostname, url in items:
        route = routes.get(hostname)
        if route is not None and route.blacklisted:
            accepted[url] = False
        elif route is not None and route.state in {"modifying", "unavailable"}:
            accepted[url] = True
        else:
            targets.setdefault(0 if route is None else route.package_id, []).append(url)
    for package_id, urls in targets.items():
        accepted.update(zip(urls, admission.can_admit_many(package_id=package_id, urls=urls), strict=True))
    return accepted


class DirectPackages:
    """Ask the URL's current package whether it admits the URL."""

    def __init__(self, session: Session, *, admission: PackageAdmission) -> None:
        self._session = session
        self._admission = admission

    def can_admit_url(self, url: str) -> bool:
        canonical = canonical_wire_url(url)
        hostname = extract_apex_domain(canonical)
        return route_admission(self._session, self._admission, [(hostname, canonical)])[canonical]


__all__ = ["DirectPackages", "route_admission"]
