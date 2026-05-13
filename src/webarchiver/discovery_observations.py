from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.db.models import TopicLinkObservation


def record_topic_link_observation(
    db: Session,
    *,
    source_url: str,
    target_url: str,
    anchor_text: str | None,
    surrounding_text: str | None,
    dom_region: str | None,
    score_json: dict | None = None,
) -> TopicLinkObservation:
    row = TopicLinkObservation(
        source_url=source_url,
        target_url=target_url,
        anchor_text=anchor_text,
        surrounding_text=surrounding_text,
        dom_region=dom_region,
        score_json=score_json,
    )
    db.add(row)
    db.flush()
    return row
