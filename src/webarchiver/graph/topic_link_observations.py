from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from webarchiver.db.models import TopicLinkEdge, TopicLinkObservation


def record_topic_link_observation(
    db: Session,
    *,
    source_url_id: int | None = None,
    target_url_id: int | None = None,
    source_url: str,
    target_url: str,
    anchor_text: str | None,
    surrounding_text: str | None,
    dom_region: str | None,
    score_json: dict | None = None,
) -> TopicLinkObservation:
    row = TopicLinkObservation(
        source_url_id=source_url_id,
        target_url_id=target_url_id,
        source_url=source_url,
        target_url=target_url,
        anchor_text=anchor_text,
        surrounding_text=surrounding_text,
        dom_region=dom_region,
        score_json=score_json,
    )
    db.add(row)
    _record_topic_link_edge(
        db,
        source_url_id=source_url_id,
        target_url_id=target_url_id,
        score_json=score_json,
    )
    db.flush()
    return row


def _record_topic_link_edge(
    db: Session,
    *,
    source_url_id: int | None,
    target_url_id: int | None,
    score_json: dict | None,
) -> TopicLinkEdge | None:
    if source_url_id is None or target_url_id is None:
        return None
    now = datetime.now(UTC)
    edge = (
        db.query(TopicLinkEdge)
        .filter(
            TopicLinkEdge.source_url_id == source_url_id,
            TopicLinkEdge.target_url_id == target_url_id,
        )
        .one_or_none()
    )
    topic_score = _score_value(score_json, "hit_score")
    scorer_version = _string_value(score_json, "scorer_version")
    if edge is None:
        edge = TopicLinkEdge(
            source_url_id=source_url_id,
            target_url_id=target_url_id,
            observation_count=1,
            first_observed_at=now,
            last_observed_at=now,
            last_topic_score=topic_score,
            max_topic_score=topic_score,
            last_scorer_version=scorer_version,
        )
        db.add(edge)
        return edge
    edge.observation_count = (edge.observation_count or 0) + 1
    if edge.first_observed_at is None:
        edge.first_observed_at = now
    edge.last_observed_at = now
    edge.last_topic_score = topic_score
    if topic_score is not None:
        edge.max_topic_score = topic_score if edge.max_topic_score is None else max(edge.max_topic_score, topic_score)
    edge.last_scorer_version = scorer_version
    return edge


def _score_value(score_json: dict | None, key: str) -> int | None:
    if not isinstance(score_json, dict):
        return None
    value = score_json.get(key)
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def _string_value(score_json: dict | None, key: str) -> str | None:
    if not isinstance(score_json, dict):
        return None
    value = score_json.get(key)
    return value if isinstance(value, str) and value else None
