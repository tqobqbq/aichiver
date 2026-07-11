from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from webarchiver.ai.online_model import update_expected_reward
from webarchiver.application import frontier_content_signature
from webarchiver.application.frontier_feedback import training_reward
from webarchiver.application.frontier_types import RuntimeFrontierItem
from webarchiver.candidate_discovery.pending import PENDING_TRAINING_FEATURES
from webarchiver.capture.base import is_html_content_type


def record_failure(
    db: Session,
    *,
    item: RuntimeFrontierItem,
    payload: dict[str, object],
    error_kind: str,
) -> None:
    PENDING_TRAINING_FEATURES.discard(item.url.id)
    item.url.state = "failed"
    item.url.consecutive_failures = (item.url.consecutive_failures or 0) + 1
    item.url.last_error_kind = error_kind
    db.commit()


def record_success(
    db: Session,
    *,
    item: RuntimeFrontierItem,
    payload: dict[str, object],
    now: datetime,
    state: str = "fetched",
) -> None:
    train_if_pending(item.url.id, payload)
    item.url.state = state
    item.url.last_success_at = now
    capture_id = payload.get("capture_id")
    item.url.last_capture_id = int(capture_id) if isinstance(capture_id, int) and not isinstance(capture_id, bool) else None
    item.url.last_http_status = None
    item.url.last_error_kind = None
    item.url.consecutive_failures = 0
    signature = frontier_content_signature.content_signature(payload)
    if signature is not None:
        item.url.content_signature = signature
    # Apex crawl/success counters are owned by the capture script layer
    # (baseline_script_base.capture_url), which sees trial captures too.
    db.commit()


def record_parked(
    db: Session,
    *,
    item: RuntimeFrontierItem,
    payload: dict[str, object],
    status: str,
    now: datetime,
) -> None:
    PENDING_TRAINING_FEATURES.discard(item.url.id)
    item.url.state = status
    item.url.last_attempted_at = now
    db.commit()


def train_if_pending(url_id: int, payload: dict[str, object]) -> None:
    """The only training entry point: pending hit + HTML page score, else drop.

    The gate is hard: the payload must carry both `page_topic_score` and an
    explicitly HTML `content_type`. A custom script that emits a score for
    non-HTML output — or omits the content type — cannot train; the informed
    cost is that header-less HTML captures never train either.
    """
    pending = PENDING_TRAINING_FEATURES.pop(url_id)
    if pending is None:
        return
    page_topic_score = payload.get("page_topic_score")
    if not isinstance(page_topic_score, int) or isinstance(page_topic_score, bool):
        return
    content_type = payload.get("content_type")
    if not isinstance(content_type, str) or not is_html_content_type(content_type):
        return
    reward = training_reward(page_topic_score)
    payload["candidate_learning"] = {
        "profile": "fast-feedback-training-v1",
        "trained": True,
        "page_topic_score": page_topic_score,
        "reward": reward,
    }
    update_expected_reward(pending.x, reward)


def flush_if_possible(db: Session) -> None:
    flush = getattr(db, "flush", None)
    if callable(flush):
        flush()


__all__ = [
    "flush_if_possible",
    "record_failure",
    "record_parked",
    "record_success",
    "train_if_pending",
]
