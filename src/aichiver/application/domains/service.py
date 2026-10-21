"""Domain queries and read-side use cases used by transport adapters."""

from __future__ import annotations

from collections.abc import Mapping
import sqlalchemy as sa
from sqlalchemy.orm import Session

from aichiver.application.domains.models import (
    DomainCapturePage,
    DomainCaptureView,
    DomainStatus,
    DomainView,
)
from aichiver.capture_identity import unpack_capture_id
from aichiver.db.enums import ApexDomainStatus as StoredDomainStatus
from aichiver.db.models import ApexDomain
from aichiver.archive.replay.capture_lookup import (
    ReplaySelection,
    capture_selections,
    domain_capture_ids,
)
from aichiver.packages.routing import ApexRoute, apex_routes
from aichiver.authoring.policy import AuthoringPolicy, AuthoringPolicyRepository


_CAPTURE_SOURCES = (("get", 1), ("post", 0))


def list_domains(
    db: Session,
    *,
    query_text: str,
    status: DomainStatus | None,
    after: tuple[str, int] | None,
    limit: int,
) -> tuple[list[DomainView], bool]:
    query = db.query(ApexDomain)
    if query_text:
        query = query.filter(ApexDomain.apex_hostname.ilike(f"%{query_text}%"))
    if status is not None:
        query = query.filter(
            ApexDomain.status == StoredDomainStatus(status.value)
        )
    if after is not None:
        hostname, apex_id = after
        query = query.filter(
            sa.or_(
                ApexDomain.apex_hostname > hostname,
                sa.and_(
                    ApexDomain.apex_hostname == hostname,
                    ApexDomain.id > apex_id,
                ),
            )
        )
    rows = (
        query.order_by(ApexDomain.apex_hostname.asc(), ApexDomain.id.asc())
        .limit(limit + 1)
        .all()
    )
    if not rows:
        return [], False
    policy = AuthoringPolicyRepository().read(db)
    routes = apex_routes(db, (row.apex_hostname for row in rows[:limit]))
    return [_domain_view(row, policy, routes[row.apex_hostname]) for row in rows[:limit]], len(rows) > limit


def _get_domain(db: Session, apex_domain_id: int) -> ApexDomain | None:
    return (
        db.query(ApexDomain)
        .filter(ApexDomain.id == apex_domain_id)
        .one_or_none()
    )


def update_domain_status(
    db: Session,
    apex_domain_id: int,
    status: DomainStatus,
) -> DomainView | None:
    """Set and commit the status of one apex domain.

    The application boundary owns the mutation and its transaction exactly as
    the original HTTP handler did.  Returning ``None`` keeps not-found
    handling at the transport boundary, where it can be mapped to the API's
    existing 404 response.
    """

    apex = _get_domain(db, apex_domain_id)
    if apex is None:
        return None
    apex.status = StoredDomainStatus(status.value)
    db.commit()
    return _domain_view(apex, AuthoringPolicyRepository().read(db), apex_routes(db, (apex.apex_hostname,))[apex.apex_hostname])


def domain_capture_page(
    db: Session,
    *,
    apex_domain_id: int,
    positions: Mapping[str, int],
    limit: int,
) -> DomainCapturePage | None:
    """Merge the two persisted capture streams into one stable page."""

    apex = _get_domain(db, apex_domain_id)
    if apex is None:
        return None

    next_positions = dict(positions)
    candidates: list[
        tuple[tuple[int, int, int], str, int]
    ] = []
    for source, kind_order in _CAPTURE_SOURCES:
        capture_ids = domain_capture_ids(
            db,
            capture_kind=source,
            apex_domain_id=apex_domain_id,
            max_capture_id=positions.get(source),
            limit=limit + 1,
        )
        if source not in next_positions:
            next_positions[source] = (
                capture_ids[0] if capture_ids else 0
            )
        candidates.extend(
            (_domain_capture_key(capture_id, kind_order), source, capture_id)
            for capture_id in capture_ids
        )

    candidates.sort(key=lambda candidate: candidate[0], reverse=True)
    selected = candidates[:limit]
    for _key, source, capture_id in selected:
        next_positions[source] = min(
            next_positions[source],
            capture_id - 1,
        )
    verified = {
        (source, selection.capture.id): selection
        for source, _ in _CAPTURE_SOURCES
        for selection in capture_selections(
            db, capture_kind=source,
            capture_ids=[capture_id for _, kind, capture_id in selected if kind == source],
        )
    }
    return DomainCapturePage(
        domain=_domain_view(apex, AuthoringPolicyRepository().read(db), apex_routes(db, (apex.apex_hostname,))[apex.apex_hostname]),
        entries=tuple(
            _domain_capture_view(source, verified[source, capture_id])
            for _key, source, capture_id in selected
        ),
        next_positions=next_positions,
        has_more=len(candidates) > limit,
    )


def _domain_view(row: ApexDomain, policy: AuthoringPolicy, route: ApexRoute) -> DomainView:
    return DomainView(
        id=int(row.id),
        apex_hostname=str(row.apex_hostname),
        status=DomainStatus(row.status.value),
        site_ai_package_id=int(row.site_ai_package_id),
        pending_site_ai_package_id=route.pending_package_id,
        site_ai_package_waiting=route.binding_pending,
        route_state=route.state,
        success_count=row.success_count,
        failure_count=row.failure_count,
        automatic_authoring_count=row.automatic_authoring_count,
        score=policy.score(
            package_id=row.site_ai_package_id, successes=row.success_count, failures=row.failure_count,
        ),
        next_threshold=policy.threshold_for(row.automatic_authoring_count),
    )


def _domain_capture_view(
    source: str,
    selection: ReplaySelection,
) -> DomainCaptureView:
    capture = selection.capture
    return DomainCaptureView(
        source=source,
        capture_id=int(capture.id),
        final_url=str(capture.final_url_override or selection.original_url),
        http_status=capture.http_status,
        capture_second=int(selection.capture_second),
    )


def _domain_capture_key(
    capture_id: int,
    kind_order: int,
) -> tuple[int, int, int]:
    return (
        unpack_capture_id(capture_id).finished_project_second,
        kind_order,
        capture_id,
    )


__all__ = [
    "DomainCapturePage",
    "DomainCaptureView",
    "DomainStatus",
    "DomainView",
    "domain_capture_page",
    "list_domains",
    "update_domain_status",
]
