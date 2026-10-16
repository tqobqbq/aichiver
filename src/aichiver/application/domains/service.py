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
from aichiver.capture_identity import capture_finished_at
from aichiver.db.enums import ApexDomainStatus as StoredDomainStatus
from aichiver.db.models import ApexDomain
from aichiver.archive.replay.capture_lookup import (
    ReplaySelection,
    domain_capture_selections,
)
from aichiver.authoring.policy import AuthoringPolicy, AuthoringPolicyRepository
from aichiver.time import unix_microseconds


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
    return [_domain_view(row, policy) for row in rows[:limit]], len(rows) > limit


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
    return _domain_view(apex, AuthoringPolicyRepository().read(db))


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
        tuple[tuple[int, int, int], str, ReplaySelection]
    ] = []
    for source, kind_order in _CAPTURE_SOURCES:
        selections = domain_capture_selections(
            db,
            capture_kind=source,
            apex_domain_id=apex_domain_id,
            max_capture_id=positions.get(source),
            limit=limit + 1,
        )
        if source not in next_positions:
            next_positions[source] = (
                int(selections[0].capture.id) if selections else 0
            )
        candidates.extend(
            (_domain_capture_key(selection, kind_order), source, selection)
            for selection in selections
        )

    candidates.sort(key=lambda candidate: candidate[0], reverse=True)
    selected = candidates[:limit]
    for _key, source, selection in selected:
        next_positions[source] = min(
            next_positions[source],
            int(selection.capture.id) - 1,
        )
    return DomainCapturePage(
        domain=_domain_view(apex, AuthoringPolicyRepository().read(db)),
        entries=tuple(
            _domain_capture_view(source, selection)
            for _key, source, selection in selected
        ),
        next_positions=next_positions,
        has_more=len(candidates) > limit,
    )


def _domain_view(row: ApexDomain, policy: AuthoringPolicy) -> DomainView:
    return DomainView(
        id=int(row.id),
        apex_hostname=str(row.apex_hostname),
        status=DomainStatus(row.status.value),
        site_ai_package_id=int(row.site_ai_package_id),
        pending_site_ai_package_id=(
            int(row.pending_site_ai_package_id)
            if row.pending_site_ai_package_id is not None
            else None
        ),
        site_ai_package_waiting=bool(row.site_ai_package_waiting),
        success_count=row.success_count,
        failure_count=row.failure_count,
        automatic_authoring_count=row.automatic_authoring_count,
        score=policy.score(successes=row.success_count, failures=row.failure_count),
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
    selection: ReplaySelection,
    kind_order: int,
) -> tuple[int, int, int]:
    capture_id = int(selection.capture.id)
    return (
        unix_microseconds(capture_finished_at(capture_id)),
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
