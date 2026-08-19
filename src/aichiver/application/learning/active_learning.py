"""Candidate selection for active topic review."""

from __future__ import annotations

import hashlib
from collections import Counter

from sqlalchemy.orm import Session

from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    TopicPageLabelRecord,
)
from aichiver.url_identity import reconstruct_persisted_url


def select_candidates(
    db: Session,
    *,
    limit: int = 100,
    candidate_pool_limit: int = 1000,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be >= 1")
    if isinstance(candidate_pool_limit, bool) or candidate_pool_limit < 1:
        raise ValueError("candidate_pool_limit must be >= 1")
    bounded_limit = min(limit, 1000)
    bounded_pool_limit = min(max(candidate_pool_limit, bounded_limit), 10_000)
    rows = (
        db.query(GetUrl, GetUrlState, FullDomain, ApexDomain)
        .join(GetUrlState, GetUrlState.url_id == GetUrl.id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .filter(
            GetUrlState.suppression_reason.is_(None),
        )
        .order_by(
            GetUrlState.uncertainty.desc(),
            GetUrlState.topic_score.desc(),
            GetUrlState.score.desc(),
            GetUrl.id.asc(),
        )
        .limit(bounded_pool_limit)
        .all()
    )
    labeled_url_ids = _labeled_url_ids(
        db,
        [url for url, _state, _domain, _apex in rows],
    )
    candidates = [
        candidate
        for url, state, full_domain, apex in rows
        if url.id not in labeled_url_ids
        and (
            candidate := _candidate(
                url,
                state,
                original_url=reconstruct_persisted_url(
                    apex_hostname=str(apex.apex_hostname),
                    subdomain=full_domain.subdomain,
                    is_https=bool(url.is_https),
                    path=str(url.path),
                ),
            )
        )
        is not None
    ]
    candidates.sort(key=lambda item: (-int(item["review_priority"]), int(item["url_id"])))
    selected = candidates[:bounded_limit]
    reason_counts = Counter(str(item["sample_reason"]) for item in selected)
    return {
        "profile": "river-vowpal-inspired-topic-active-learning-candidate-selection-v1",
        "source": "urls",
        "limit": bounded_limit,
        "candidate_pool_limit": bounded_pool_limit,
        "candidate_pool_count": len(rows),
        "returned_count": len(selected),
        "reason_counts": dict(sorted(reason_counts.items())),
        "items": selected,
        "limitations": [
            "bounded_candidate_pool",
            "not_review_queue_persistence",
            "not_labeling_job",
            "not_online_training_job",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
        ],
    }


def topic_score_bucket(topic_score: int) -> str:
    if topic_score < 20:
        return "0-19"
    if topic_score < 40:
        return "20-39"
    if topic_score < 60:
        return "40-59"
    if topic_score < 80:
        return "60-79"
    return "80-100"


def _labeled_url_ids(db: Session, rows: list[GetUrl]) -> set[int]:
    url_ids = sorted({int(url.id) for url in rows})
    if not url_ids:
        return set()
    labels = db.query(TopicPageLabelRecord).filter(TopicPageLabelRecord.url_id.in_(url_ids)).all()
    return {int(label.url_id) for label in labels if isinstance(getattr(label, "url_id", None), int)}


def _candidate(
    url: GetUrl,
    state: GetUrlState,
    *,
    original_url: str,
) -> dict[str, object] | None:
    topic_score = _bounded_int(state.topic_score, minimum=0, maximum=100)
    uncertainty_score = _bounded_int(state.uncertainty, minimum=0, maximum=100)
    priority_score = _bounded_int(state.score, minimum=0, maximum=100)
    boundary_bonus = max(0, 40 - abs(topic_score - 50))
    if uncertainty_score < 70 and boundary_bonus < 30:
        return None
    return {
        "url_id": int(url.id),
        "topic_score": topic_score,
        "uncertainty_score": uncertainty_score,
        "priority_score": priority_score,
        "sample_reason": "uncertain_topic_score",
        "review_priority": int(priority_score + uncertainty_score + boundary_bonus),
        "topic_bucket": topic_score_bucket(topic_score),
        "url_digest64": hashlib.sha256(original_url.encode("utf-8")).hexdigest()[:16],
    }


def _bounded_int(value: object, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return minimum
    return max(minimum, min(maximum, int(value)))


__all__ = ["select_candidates", "topic_score_bucket"]
