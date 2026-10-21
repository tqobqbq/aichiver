"""Frontier operator use cases backed by the execution database."""

from __future__ import annotations

from sqlalchemy.orm import Session

from aichiver.archive.persistence import (
    latest_get_capture_id,
    latest_get_capture_ids,
)
from aichiver.capture_identity import capture_id_wire
from aichiver.db.models import ApexDomain, FullDomain, GetUrl, GetUrlState, SweepState
from aichiver.time import unix_seconds
from aichiver.url_identity import reconstruct_persisted_url


class FrontierItemNotFound(LookupError):
    """The requested frontier item does not exist."""


def _serialize_url(
    item: GetUrl,
    state: GetUrlState,
    full_domain: FullDomain,
    apex: ApexDomain,
    *,
    latest_capture_id: int | None,
) -> dict[str, object]:
    return {
        "id": item.id,
        "url_id": item.id,
        "url": reconstruct_persisted_url(
            apex_hostname=str(apex.apex_hostname),
            subdomain=full_domain.subdomain,
            is_https=bool(item.is_https),
            path=str(item.path),
        ),
        "score": state.score,
        "topic_score": state.topic_score,
        "one_hop_score": state.one_hop_score,
        "discovery_score": state.discovery_score,
        "uncertainty": state.uncertainty,
        "score_version": state.score_version,
        "suppression_reason": state.suppression_reason,
        "last_processing_attempted_at": unix_seconds(
            state.last_processing_attempted_at
        ),
        "last_processing_success_at": unix_seconds(state.last_processing_success_at),
        "last_processing_error_kind": (
            str(state.last_processing_error_kind)
            if state.last_processing_error_kind is not None
            else None
        ),
        "processing_completed_count": state.processing_completed_count,
        "processing_consecutive_failures": state.processing_consecutive_failures,
        "last_fetch_attempted_at": unix_seconds(state.last_fetch_attempted_at),
        "last_fetch_success_at": unix_seconds(state.last_fetch_success_at),
        "last_fetch_error_kind": (
            str(state.last_fetch_error_kind)
            if state.last_fetch_error_kind is not None
            else None
        ),
        "last_http_status": state.last_http_status,
        "last_complete_get_capture": (
            {
                "kind": "get",
                "id": capture_id_wire(latest_capture_id),
            }
            if latest_capture_id is not None
            else None
        ),
    }


def frontier_sweep(db: Session) -> dict[str, object] | None:
    """Project the live durable sweep round; never a cached display value.

    ``None`` means no round has started. Every cursor value, including 0, is a
    real scan position, so the absence of a round is not encoded as one.
    """

    sweep = db.get(SweepState, 1)
    if sweep is None:
        return None
    return {
        "persisted_cursor": int(sweep.cursor),
        "sweep_started_at": unix_seconds(sweep.sweep_started_at),
        "fixed_tail": int(sweep.fixed_tail),
        "threshold_round": int(sweep.threshold_round),
        "urgency_policy_state": str(sweep.urgency_policy_state),
    }


def frontier_page(
    db: Session,
    *,
    after_url_id: int | None,
    limit: int,
) -> dict[str, object]:
    query = (
        db.query(GetUrl, GetUrlState, FullDomain, ApexDomain)
        .join(GetUrlState, GetUrlState.url_id == GetUrl.id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
    )
    if after_url_id is not None:
        query = query.filter(GetUrl.id > after_url_id)
    rows = query.order_by(GetUrl.id.asc()).limit(limit + 1).all()
    page_rows = rows[:limit]
    latest_capture_ids = latest_get_capture_ids(
        db, [int(entry[0].id) for entry in page_rows]
    )
    return {
        "after_url_id": after_url_id,
        "limit": limit,
        "has_more": len(rows) > limit,
        "next_cursor": page_rows[-1][0].id if page_rows else after_url_id,
        "items": [
            _serialize_url(
                item,
                state,
                domain,
                apex,
                latest_capture_id=latest_capture_ids.get(int(item.id)),
            )
            for item, state, domain, apex in page_rows
        ],
    }


def _frontier_url_or_404(
    db: Session,
    frontier_id: int,
) -> tuple[GetUrl, GetUrlState, FullDomain, ApexDomain]:
    row = (
        db.query(GetUrl, GetUrlState, FullDomain, ApexDomain)
        .join(GetUrlState, GetUrlState.url_id == GetUrl.id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .filter(GetUrl.id == frontier_id)
        .one_or_none()
    )
    if row is None:
        raise FrontierItemNotFound(frontier_id)
    return row


def retry_frontier(db: Session, frontier_id: int) -> dict[str, object]:
    """Clear processing eligibility without rewriting fetch or capture facts."""

    item, state, full_domain, apex = _frontier_url_or_404(db, frontier_id)
    state.last_processing_attempted_at = None
    state.last_processing_error_kind = None
    state.processing_consecutive_failures = 0
    state.suppression_reason = None
    db.commit()
    return _serialize_url(
        item,
        state,
        full_domain,
        apex,
        latest_capture_id=latest_get_capture_id(db, int(item.id)),
    )


def suppress_frontier(
    db: Session,
    frontier_id: int,
    *,
    reason: str,
) -> dict[str, object]:
    item, state, full_domain, apex = _frontier_url_or_404(db, frontier_id)
    state.suppression_reason = reason
    db.commit()
    return _serialize_url(
        item,
        state,
        full_domain,
        apex,
        latest_capture_id=latest_get_capture_id(db, int(item.id)),
    )


__all__ = [
    "FrontierItemNotFound",
    "frontier_page",
    "frontier_sweep",
    "retry_frontier",
    "suppress_frontier",
]
