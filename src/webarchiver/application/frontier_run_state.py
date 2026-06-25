from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from webarchiver.ai.online_model import update_expected_reward
from webarchiver.application import frontier_content_signature
from webarchiver.application.frontier_feedback import candidate_learning_reward
from webarchiver.application.frontier_types import RuntimeFrontierItem
from webarchiver.candidate_discovery.pending import PENDING_PROBES
from webarchiver.db.models import FrontierAttempt, TopicFrontierState


def ensure_runtime_frontier_state(
    db: Session,
    item: RuntimeFrontierItem,
    *,
    now: datetime,
) -> TopicFrontierState | None:
    if item.frontier_state is not None:
        return item.frontier_state
    try:
        state = db.query(TopicFrontierState).filter(TopicFrontierState.url_id == item.url.id).one_or_none()
    except Exception:
        return None
    if isinstance(state, TopicFrontierState):
        item.frontier_state = state
        return state
    state = TopicFrontierState(
        url_id=item.url.id,
        discovered_at=now,
        discovery_depth=0,
        crawl_status="queued",
        priority_score=item.hints.priority_hint,
        topic_score=item.topic_hit_score,
        uncertainty_score=item.topic_uncertainty_score,
        score_breakdown_json=item.topic_breakdown,
        selected_count=0,
        success_count=0,
        failure_count=0,
    )
    db.add(state)
    flush_if_possible(db)
    item.frontier_state = state
    return state


def mark_frontier_selected(state: TopicFrontierState, *, now: datetime) -> None:
    state.last_selected_at = now
    state.selected_count = (state.selected_count or 0) + 1


def record_frontier_attempt(
    db: Session,
    *,
    item: RuntimeFrontierItem,
    frontier_state: TopicFrontierState | None,
    now: datetime,
) -> FrontierAttempt:
    attempt = FrontierAttempt(
        url_id=item.url.id,
        topic_frontier_state_id=frontier_state.id if frontier_state is not None else None,
        status="selected",
        started_at=now,
    )
    db.add(attempt)
    return attempt


def record_failure(
    db: Session,
    *,
    item: RuntimeFrontierItem,
    frontier_state: TopicFrontierState | None,
    attempt: FrontierAttempt,
    payload: dict[str, object],
    status: str,
    error_kind: str,
    error_message: str,
) -> None:
    PENDING_PROBES.discard(item.url.id)
    item.url.consecutive_failures = (item.url.consecutive_failures or 0) + 1
    item.url.last_error_kind = error_kind
    if frontier_state is not None:
        frontier_state.failure_count = (frontier_state.failure_count or 0) + 1
        frontier_state.crawl_status = "retry"
    finish_frontier_attempt(attempt, status=status, result=payload, error_kind=error_kind, error_message=error_message)
    db.commit()


def record_success(
    db: Session,
    *,
    item: RuntimeFrontierItem,
    frontier_state: TopicFrontierState | None,
    attempt: FrontierAttempt,
    payload: dict[str, object],
    status: str,
    now: datetime,
) -> None:
    pending_probe = PENDING_PROBES.pop(item.url.id)
    if pending_probe is not None:
        payload["candidate_learning"] = {
            "profile": "in-memory-immediate-probe-learning-v1",
            "trained": True,
            "reward": candidate_learning_reward(payload),
        }
        update_expected_reward(pending_probe.x, float(payload["candidate_learning"]["reward"]))
    item.url.last_success_at = now
    capture_id = payload.get("capture_id")
    item.url.last_capture_id = int(capture_id) if isinstance(capture_id, int) and not isinstance(capture_id, bool) else None
    item.url.last_http_status = None
    item.url.last_error_kind = None
    item.url.consecutive_failures = 0
    item.apex_domain.crawl_count = (item.apex_domain.crawl_count or 0) + 1
    item.apex_domain.success_count = (item.apex_domain.success_count or 0) + 1
    if frontier_state is not None:
        frontier_state.success_count = (frontier_state.success_count or 0) + 1
        frontier_state.crawl_status = "revisit"
        content_signature = frontier_content_signature.content_signature(payload)
        if content_signature is not None:
            frontier_state.last_content_signature = content_signature
    finish_frontier_attempt(attempt, status=status, result=payload)
    db.commit()


def record_parked(
    db: Session,
    *,
    item: RuntimeFrontierItem,
    frontier_state: TopicFrontierState | None,
    attempt: FrontierAttempt,
    payload: dict[str, object],
    status: str,
    now: datetime,
) -> None:
    PENDING_PROBES.discard(item.url.id)
    item.url.last_attempted_at = now
    if frontier_state is not None:
        frontier_state.crawl_status = status
        frontier_state.last_selected_at = now
    finish_frontier_attempt(attempt, status=status, result=payload)
    db.commit()


def finish_frontier_attempt(
    attempt: FrontierAttempt,
    *,
    status: str,
    result: dict[str, object],
    error_kind: str | None = None,
    error_message: str | None = None,
) -> None:
    attempt.status = status
    attempt.result_json = result
    attempt.error_kind = error_kind
    attempt.error_message = error_message
    attempt.finished_at = datetime.now(UTC)


def flush_if_possible(db: Session) -> None:
    flush = getattr(db, "flush", None)
    if callable(flush):
        flush()


__all__ = [
    "ensure_runtime_frontier_state",
    "finish_frontier_attempt",
    "flush_if_possible",
    "mark_frontier_selected",
    "record_failure",
    "record_frontier_attempt",
    "record_parked",
    "record_success",
]
