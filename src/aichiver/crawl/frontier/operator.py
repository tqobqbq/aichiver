"""Frontier operator use cases backed by the execution database."""

from __future__ import annotations

from sqlalchemy.orm import Session

from aichiver.db.list_search import SearchMode, url_search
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
) -> dict[str, object]:
    return {
        "id": item.id,
        "full_domain_id": full_domain.id,
        "apex_domain_id": apex.id,
        "apex_hostname": apex.apex_hostname,
        "site_ai_package_id": apex.site_ai_package_id,
        "discovered_kind": state.discovered_kind.value,
        "response_kind": state.response_kind.value if state.response_kind else None,
        "processing_completed_count": state.processing_completed_count,
        "last_fetch_success_at": unix_seconds(state.last_fetch_success_at) if state.last_fetch_success_at else None,
        "url": reconstruct_persisted_url(
            apex_hostname=str(apex.apex_hostname),
            subdomain=full_domain.subdomain,
            is_https=bool(item.is_https),
            path=str(item.path),
        ),
        "score": state.score,
        "epistemic": state.epistemic,
        "page_percentile": state.page_pct,
        "best_parent_percentile": state.best_parent_pct,
        "frontier_rank": state.frontier_rank,
        "admission_propensity": state.admission_propensity,
        "admitted": state.admitted,
        "suppression_reason": state.suppression_reason,
        "last_processing_error_kind": (
            str(state.last_processing_error_kind)
            if state.last_processing_error_kind is not None
            else None
        ),
        "processing_consecutive_failures": state.processing_consecutive_failures,
        "last_fetch_error_kind": (
            str(state.last_fetch_error_kind)
            if state.last_fetch_error_kind is not None
            else None
        ),
        "last_http_status": state.last_http_status,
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
    before_url_id: int | None,
    limit: int,
    offset: int = 0,
    q: str = "",
    match: SearchMode = "exact",
) -> dict[str, object]:
    query = (
        db.query(GetUrl, GetUrlState, FullDomain, ApexDomain)
        .join(GetUrlState, GetUrlState.url_id == GetUrl.id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
    )
    if before_url_id is not None:
        query = query.filter(GetUrl.id < before_url_id)
    if q:
        query = query.filter(url_search(GetUrl, q, match))
    rows = query.order_by(GetUrl.id.desc()).offset(offset).limit(limit + 1).all()
    page_rows = rows[:limit]
    has_more = len(rows) > limit
    return {
        "has_more": has_more,
        "next_cursor": page_rows[-1][0].id if has_more else None,
        "items": [
            _serialize_url(item, state, domain, apex)
            for item, state, domain, apex in page_rows
        ],
    }


def retry_frontier(db: Session, frontier_id: int) -> None:
    """Clear processing eligibility without rewriting fetch or capture facts."""

    state = db.get(GetUrlState, frontier_id)
    if state is None:
        raise FrontierItemNotFound(frontier_id)
    state.last_processing_attempted_at = None
    state.last_processing_error_kind = None
    state.processing_consecutive_failures = 0
    state.suppression_reason = None
    db.commit()


def suppress_frontier(
    db: Session,
    frontier_id: int,
    *,
    reason: str,
) -> dict[str, object]:
    state = db.get(GetUrlState, frontier_id)
    if state is None:
        raise FrontierItemNotFound(frontier_id)
    state.suppression_reason = reason
    db.commit()
    return {"id": frontier_id, "suppression_reason": reason}


__all__ = [
    "FrontierItemNotFound",
    "frontier_page",
    "frontier_sweep",
    "retry_frontier",
    "suppress_frontier",
]
