from __future__ import annotations

import hashlib
from collections import Counter

from sqlalchemy.orm import Session

from webarchiver.db.models import TopicFrontierState, TopicPageLabelRecord, Url


def select_candidates(
    db: Session,
    *,
    active_scorer_version: str,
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
        db.query(TopicFrontierState, Url)
        .join(Url, Url.id == TopicFrontierState.url_id)
        .filter(
            Url.is_deleted.is_(False),
            TopicFrontierState.crawl_status.in_(("queued", "retry", "revisit", "captured")),
        )
        .order_by(
            TopicFrontierState.uncertainty_score.desc(),
            TopicFrontierState.topic_score.desc(),
            TopicFrontierState.priority_score.desc(),
            TopicFrontierState.id.asc(),
        )
        .limit(bounded_pool_limit)
        .all()
    )
    labeled_url_ids = _labeled_url_ids(db, rows)
    candidates = [
        candidate
        for row in rows
        if (candidate := _row_candidate(row, labeled_url_ids, active_scorer_version=active_scorer_version)) is not None
    ]
    candidates.sort(key=lambda item: (-int(item["review_priority"]), int(item["url_id"])))
    selected = candidates[:bounded_limit]
    reason_counts = Counter(str(item["sample_reason"]) for item in selected)
    return {
        "profile": "river-vowpal-inspired-topic-active-learning-candidate-selection-v1",
        "source": "topic_frontier_states_join_urls",
        "active_scorer_version": active_scorer_version,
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


def _labeled_url_ids(db: Session, rows: list[object]) -> set[int]:
    url_ids: set[int] = set()
    for row in rows:
        state, url = _state_url_pair(row)
        value = getattr(state, "url_id", None) if state is not None else getattr(url, "id", None) if url is not None else None
        if isinstance(value, int):
            url_ids.add(value)
    if not url_ids:
        return set()
    labels = db.query(TopicPageLabelRecord).filter(TopicPageLabelRecord.url_id.in_(sorted(url_ids))).all()
    return {int(label.url_id) for label in labels if isinstance(getattr(label, "url_id", None), int)}


def _row_candidate(
    row: object,
    labeled_url_ids: set[int],
    *,
    active_scorer_version: str,
) -> dict[str, object] | None:
    state, url = _state_url_pair(row)
    if state is None or url is None or int(getattr(state, "url_id", 0) or 0) in labeled_url_ids:
        return None
    return _candidate(state, url, active_scorer_version=active_scorer_version)


def _state_url_pair(row: object) -> tuple[TopicFrontierState | None, Url | None]:
    if isinstance(row, tuple) and len(row) >= 2:
        first, second = row[0], row[1]
        if isinstance(first, TopicFrontierState) and isinstance(second, Url):
            return first, second
        if isinstance(first, Url) and isinstance(second, TopicFrontierState):
            return second, first
    return None, None


def _candidate(
    state: TopicFrontierState,
    url: Url,
    *,
    active_scorer_version: str,
) -> dict[str, object] | None:
    topic_score = _bounded_int(getattr(state, "topic_score", 0), minimum=0, maximum=100)
    uncertainty_score = _bounded_int(getattr(state, "uncertainty_score", 0), minimum=0, maximum=100)
    priority_score = _bounded_int(getattr(state, "priority_score", 0), minimum=0, maximum=100)
    novelty_score = _novelty_score(state)
    boundary_bonus = max(0, 40 - abs(topic_score - 50))
    if uncertainty_score >= 70 or boundary_bonus >= 30:
        sample_reason = "uncertain_topic_score"
        review_priority = priority_score + uncertainty_score + boundary_bonus
    elif novelty_score >= 70:
        sample_reason = "novel_link_neighborhood"
        review_priority = priority_score + novelty_score + 15
    else:
        return None
    original_url = str(getattr(url, "original_url", "") or "")
    return {
        "url_id": int(url.id),
        "topic_frontier_state_id": int(state.id),
        "topic_score": topic_score,
        "uncertainty_score": uncertainty_score,
        "priority_score": priority_score,
        "novelty_score": novelty_score,
        "sample_reason": sample_reason,
        "review_priority": int(review_priority),
        "scorer_version": _state_scorer_version(state, fallback=active_scorer_version),
        "topic_bucket": topic_score_bucket(topic_score),
        "url_digest64": hashlib.sha256(original_url.encode("utf-8")).hexdigest()[:16],
    }


def _novelty_score(state: TopicFrontierState) -> int:
    breakdown = getattr(state, "score_breakdown_json", None)
    if isinstance(breakdown, dict):
        for key in ("novelty_score", "novel_link_neighborhood", "graph_novelty_score"):
            value = breakdown.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return _bounded_int(value, minimum=0, maximum=100)
    return 0


def _state_scorer_version(state: TopicFrontierState, *, fallback: str) -> str:
    breakdown = getattr(state, "score_breakdown_json", None)
    if isinstance(breakdown, dict):
        value = breakdown.get("scorer_version")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return fallback


def _bounded_int(value: object, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return minimum
    return max(minimum, min(maximum, int(value)))


__all__ = ["select_candidates", "topic_score_bucket"]
