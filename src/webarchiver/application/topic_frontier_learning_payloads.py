from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from webarchiver.application import frontier_attempt_audit, topic_active_learning
from webarchiver.application.frontier_evidence import FrontierDecisionEvidence
from webarchiver.db.enums import TopicPageLabel
from webarchiver.db.models import FrontierAttempt, TopicPageLabelRecord


def build_topic_frontier_learning_profile(db: Session, *, limit: int = 100) -> dict[str, object]:
    bounded_limit = _bounded_positive_limit(limit, maximum=1000)
    attempts = (
        db.query(FrontierAttempt)
        .order_by(FrontierAttempt.created_at.desc(), FrontierAttempt.id.desc())
        .limit(bounded_limit)
        .all()
    )
    audits = frontier_attempt_audit.decision_audits_from_attempts(attempts, limit=bounded_limit)
    attempts_by_id = {_safe_int_id(getattr(attempt, "id", None)): attempt for attempt in attempts}
    attempts_by_url_id = _latest_frontier_attempts_by_url_id(attempts)
    labels_by_url_id = _latest_topic_labels_by_url_id(db, audits)

    ranking_rows = [_frontier_ranking_row(audit) for audit in audits if _audit_has_ranking_event(audit)]
    reward_rows = [
        _frontier_reward_join_row(
            audit,
            _joined_attempt(audit, attempts_by_id=attempts_by_id, attempts_by_url_id=attempts_by_url_id),
            labels_by_url_id.get(_safe_int_id(getattr(audit, "selected_url_id", None)) or 0),
        )
        for audit in audits
        if _safe_int_id(getattr(audit, "selected_url_id", None)) is not None
    ]
    candidate_action_rows = [row for audit in audits for row in _frontier_candidate_action_rows(audit)]
    return {
        "profile": "topic-frontier-learning-profile-v1",
        "source": "frontier_attempts.result_json.frontier_decision_audit",
        "limit": bounded_limit,
        "attempt_count": len(attempts),
        "decision_count": len(audits),
        "ranking_row_count": len(ranking_rows),
        "reward_row_count": len(reward_rows),
        "candidate_action_row_count": len(candidate_action_rows),
        "ranking_rows": ranking_rows,
        "reward_rows": reward_rows,
        "candidate_action_rows": candidate_action_rows,
        "limitations": [
            "bounded_recent_attempt_window",
            "latest_label_per_selected_url",
            "not_counterfactual_policy_evaluation",
            "not_persisted_learning_dataset",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
        ],
    }


def _latest_frontier_attempts_by_url_id(attempts: list[FrontierAttempt]) -> dict[int, FrontierAttempt]:
    attempts_by_url_id: dict[int, FrontierAttempt] = {}
    for attempt in attempts:
        url_id = _safe_int_id(getattr(attempt, "url_id", None))
        if url_id is not None and url_id not in attempts_by_url_id:
            attempts_by_url_id[url_id] = attempt
    return attempts_by_url_id


def _latest_topic_labels_by_url_id(
    db: Session,
    audits: list[FrontierDecisionEvidence],
) -> dict[int, TopicPageLabelRecord]:
    url_ids = sorted(
        {
            url_id
            for audit in audits
            if (url_id := _safe_int_id(getattr(audit, "selected_url_id", None))) is not None
        }
    )
    if not url_ids:
        return {}
    labels = (
        db.query(TopicPageLabelRecord)
        .filter(TopicPageLabelRecord.url_id.in_(url_ids))
        .order_by(TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc())
        .all()
    )
    labels_by_url_id: dict[int, TopicPageLabelRecord] = {}
    for label in labels:
        url_id = _safe_int_id(getattr(label, "url_id", None))
        if url_id is not None and url_id not in labels_by_url_id:
            labels_by_url_id[url_id] = label
    return labels_by_url_id


def _joined_attempt(
    audit: FrontierDecisionEvidence,
    *,
    attempts_by_id: dict[int | None, FrontierAttempt],
    attempts_by_url_id: dict[int, FrontierAttempt],
) -> FrontierAttempt | None:
    attempt = attempts_by_id.get(_safe_int_id(getattr(audit, "id", None)))
    if attempt is not None:
        return attempt
    selected_url_id = _safe_int_id(getattr(audit, "selected_url_id", None))
    return attempts_by_url_id.get(selected_url_id or 0)


def _frontier_ranking_row(audit: FrontierDecisionEvidence) -> dict[str, object]:
    topic_score = _audit_int_value(audit, ("selected_topic_score", "topic_score", "topic_hit_score"))
    uncertainty_score = _audit_int_value(
        audit,
        ("selected_uncertainty_score", "uncertainty_score", "topic_uncertainty_score"),
    )
    priority = _audit_int_value(audit, ("selected_priority", "priority_score", "suggested_priority"))
    return {
        "profile": "metarank-inspired-frontier-compact-ranking-row-v1",
        "decision_id": _safe_int_id(getattr(audit, "id", None)) or 0,
        "decision_day": _frontier_decision_day(audit),
        "decision_kind": _safe_text(getattr(audit, "decision_kind", None)),
        "selected_url_id": _safe_int_id(getattr(audit, "selected_url_id", None)) or 0,
        "selected_status": _candidate_action_status_bucket(getattr(audit, "selected_status", None)),
        "behavior_policy_id": _audit_behavior_policy_id(audit),
        "action_probability_present": _audit_has_logged_feedback_fields(audit),
        "candidate_set_hash_prefix": _audit_candidate_set_hash_prefix(audit),
        "candidate_action_count": _candidate_action_count(audit),
        "selection_mode": _frontier_selection_mode(topic_score=topic_score, uncertainty_score=uncertainty_score),
        "topic_score_bucket": _topic_score_bucket(topic_score),
        "topic_score_observed": topic_score is not None,
        "uncertainty_bucket": _uncertainty_bucket(uncertainty_score),
        "uncertainty_observed": uncertainty_score is not None,
        "suggested_priority_bucket": _candidate_action_priority_bucket(priority),
        "raw_url_persisted": False,
        "raw_page_text_persisted": False,
    }


def _frontier_reward_join_row(
    audit: FrontierDecisionEvidence,
    attempt: FrontierAttempt | None,
    label: TopicPageLabelRecord | None,
) -> dict[str, object]:
    label_bucket = _topic_label_reward_bucket(label)
    capture_bucket = _attempt_capture_success_bucket(attempt)
    saved_bucket = _attempt_saved_information_bucket(attempt)
    reward_bucket = _frontier_reward_bucket(
        topic_label_bucket=label_bucket,
        capture_success_bucket=capture_bucket,
        saved_information_bucket=saved_bucket,
    )
    return {
        "profile": "feast-inspired-frontier-compact-reward-row-v1",
        "decision_id": _safe_int_id(getattr(audit, "id", None)) or 0,
        "selected_url_id": _safe_int_id(getattr(audit, "selected_url_id", None)) or 0,
        "attempt_id": _safe_int_id(getattr(attempt, "id", None)) if attempt is not None else None,
        "topic_label_id": _safe_int_id(getattr(label, "id", None)) if label is not None else None,
        "logged_feedback_ready": _audit_has_logged_feedback_fields(audit),
        "behavior_policy_id": _audit_behavior_policy_id(audit),
        "action_probability_present": _audit_has_logged_feedback_fields(audit),
        "topic_label_bucket": label_bucket,
        "capture_success_bucket": capture_bucket,
        "saved_information_bucket": saved_bucket,
        "reward_bucket": reward_bucket,
        "reward_observed": reward_bucket != "reward_missing",
        "raw_url_persisted": False,
        "raw_page_text_persisted": False,
    }


def _frontier_candidate_action_rows(audit: FrontierDecisionEvidence) -> list[dict[str, object]]:
    snapshot = _audit_candidate_snapshot(audit)
    items = snapshot.get("items") if isinstance(snapshot, dict) else None
    if not isinstance(items, list):
        return []
    selected_url_id = _safe_int_id(getattr(audit, "selected_url_id", None))
    candidate_set_hash_prefix = _audit_candidate_set_hash_prefix(audit)
    rows: list[dict[str, object]] = []
    for rank, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        candidate_url_id = _safe_int_id(item.get("url_id"))
        rows.append(
            _frontier_candidate_action_row(
                audit,
                item,
                rank=rank,
                selected_url_id=selected_url_id,
                selected=candidate_url_id is not None and candidate_url_id == selected_url_id,
                candidate_set_hash_prefix=candidate_set_hash_prefix,
            )
        )
    return rows


def _frontier_candidate_action_row(
    audit: FrontierDecisionEvidence,
    item: dict[str, object],
    *,
    rank: int,
    selected_url_id: int | None,
    selected: bool,
    candidate_set_hash_prefix: str | None,
) -> dict[str, object]:
    topic_score = _safe_non_negative_int(item.get("topic_hit_score"))
    uncertainty_score = _safe_non_negative_int(item.get("topic_uncertainty_score"))
    return {
        "profile": "open-bandit-metarank-inspired-frontier-compact-candidate-action-row-v1",
        "decision_id": _safe_int_id(getattr(audit, "id", None)) or 0,
        "selected_url_id": selected_url_id,
        "candidate_url_id": _safe_int_id(item.get("url_id")) or 0,
        "candidate_frontier_id": _safe_int_id(item.get("frontier_id")),
        "candidate_rank": rank,
        "candidate_status": _candidate_action_status_bucket(item.get("status")),
        "selected": selected,
        "candidate_set_hash_prefix": candidate_set_hash_prefix,
        "behavior_policy_id": _audit_behavior_policy_id(audit),
        "action_probability_present": _audit_has_logged_feedback_fields(audit),
        "topic_score_bucket": topic_active_learning.topic_score_bucket(topic_score),
        "uncertainty_bucket": _uncertainty_bucket(uncertainty_score),
        "suggested_priority_bucket": _candidate_action_priority_bucket(item.get("suggested_priority")),
        "suppression_bucket": "suppressed" if item.get("suppression_hint") is not None else "not_suppressed",
        "raw_url_persisted": False,
        "raw_page_text_persisted": False,
        "raw_branch_scope_key_persisted": False,
    }


def _audit_candidate_snapshot(audit: FrontierDecisionEvidence) -> dict[str, object] | None:
    for payload in (getattr(audit, "decision_json", None), getattr(audit, "result_json", None)):
        if not isinstance(payload, dict):
            continue
        snapshot = payload.get("candidate_snapshot")
        if isinstance(snapshot, dict):
            return snapshot
    return None


def _audit_candidate_set_hash_prefix(audit: FrontierDecisionEvidence) -> str | None:
    for payload in (getattr(audit, "decision_json", None), getattr(audit, "result_json", None)):
        if not isinstance(payload, dict):
            continue
        logged_feedback = payload.get("logged_bandit_feedback")
        if isinstance(logged_feedback, dict):
            value = logged_feedback.get("candidate_set_hash_prefix")
            if isinstance(value, str) and value.strip():
                return value.strip()
        value = payload.get("candidate_set_hash_prefix")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _candidate_action_count(audit: FrontierDecisionEvidence) -> int | None:
    value = _audit_int_value(audit, ("candidate_action_count",))
    if value is not None:
        return max(0, value)
    snapshot = _audit_candidate_snapshot(audit)
    items = snapshot.get("items") if isinstance(snapshot, dict) else None
    return len(items) if isinstance(items, list) else None


def _audit_has_logged_feedback_fields(audit: FrontierDecisionEvidence) -> bool:
    for payload in (getattr(audit, "decision_json", None), getattr(audit, "result_json", None)):
        if not isinstance(payload, dict):
            continue
        if payload.get("action_probability") is not None or payload.get("selection_probability") is not None:
            return True
        if isinstance(payload.get("logged_bandit_feedback"), dict):
            return True
    return False


def _audit_has_ranking_event(audit: FrontierDecisionEvidence) -> bool:
    if _safe_int_id(getattr(audit, "selected_url_id", None)) is not None:
        return True
    if str(getattr(audit, "status", "") or "").strip().lower() == "selected":
        return True
    if str(getattr(audit, "selected_status", "") or "").strip():
        return True
    return any(
        _audit_int_value(audit, keys) is not None
        for keys in (
            ("selected_topic_score", "topic_score", "topic_hit_score"),
            ("selected_uncertainty_score", "uncertainty_score", "topic_uncertainty_score"),
            ("selected_priority", "priority_score"),
        )
    )


def _audit_behavior_policy_id(audit: FrontierDecisionEvidence) -> str | None:
    for payload in (getattr(audit, "decision_json", None), getattr(audit, "result_json", None)):
        if not isinstance(payload, dict):
            continue
        value = payload.get("behavior_policy_id")
        if isinstance(value, str) and value.strip():
            return value.strip()
        logged_feedback = payload.get("logged_bandit_feedback")
        if isinstance(logged_feedback, dict):
            nested_value = logged_feedback.get("behavior_policy_id")
            if isinstance(nested_value, str) and nested_value.strip():
                return nested_value.strip()
    return _audit_strategy_version(audit)


def _audit_strategy_version(audit: FrontierDecisionEvidence) -> str | None:
    for payload in (getattr(audit, "decision_json", None), getattr(audit, "result_json", None)):
        value = _nested_payload_value(payload, ("strategy_version", "version"))
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _audit_int_value(audit: FrontierDecisionEvidence, keys: tuple[str, ...]) -> int | None:
    for payload in (
        getattr(audit, "decision_json", None),
        getattr(audit, "result_json", None),
        getattr(audit, "counts_json", None),
    ):
        value = _nested_payload_value(payload, keys)
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            return int(value)
    return None


def _nested_payload_value(payload: object, keys: tuple[str, ...]) -> object | None:
    if not isinstance(payload, dict):
        return None
    for key in keys:
        if key in payload:
            return payload[key]
    nested_keys = (
        "selected",
        "candidate",
        "selected_item",
        "strategy",
        "ranking",
        "frontier",
        "logged_bandit_feedback",
    )
    for nested_key in nested_keys:
        nested = payload.get(nested_key)
        if isinstance(nested, dict):
            for key in keys:
                if key in nested:
                    return nested[key]
    return None


def _frontier_decision_day(audit: FrontierDecisionEvidence) -> str | None:
    created_at = _as_utc_datetime(getattr(audit, "created_at", None))
    return created_at.date().isoformat() if created_at is not None else None


def _frontier_selection_mode(*, topic_score: int | None, uncertainty_score: int | None) -> str:
    if uncertainty_score is not None and uncertainty_score >= 70:
        return "uncertainty_exploration"
    if topic_score is not None and topic_score < 40:
        return "low_score_exploration"
    if topic_score is not None or uncertainty_score is not None:
        return "exploitation"
    return "selection_mode_unknown"


def _topic_score_bucket(topic_score: int | None) -> str:
    if topic_score is None:
        return "topic_score_missing"
    return topic_active_learning.topic_score_bucket(max(0, topic_score))


def _uncertainty_bucket(uncertainty_score: int | None) -> str:
    if uncertainty_score is None:
        return "uncertainty_missing"
    if uncertainty_score < 25:
        return "0-24"
    if uncertainty_score < 50:
        return "25-49"
    if uncertainty_score < 75:
        return "50-74"
    return "75-100"


def _candidate_action_status_bucket(value: object) -> str:
    status = str(value or "").strip().lower()
    if status in {"queued", "retry", "revisit"}:
        return "candidate_selectable"
    if status in {"blocked", "suppressed"}:
        return "candidate_blocked"
    if status in {"captured", "failed", "retired"}:
        return "candidate_terminal"
    return "candidate_unknown"


def _candidate_action_priority_bucket(value: object) -> str:
    if isinstance(value, bool) or value is None:
        return "priority_missing"
    try:
        priority = int(value)
    except (TypeError, ValueError):
        return "priority_missing"
    if priority < 20:
        return "0-19"
    if priority < 50:
        return "20-49"
    if priority < 80:
        return "50-79"
    return "80-plus"


def _topic_label_reward_bucket(label: TopicPageLabelRecord | None) -> str:
    if label is None:
        return "label_missing"
    label_value = _label_value(getattr(label, "label", None)).strip().lower()
    if label_value == TopicPageLabel.STRONG.value:
        return "topic_strong"
    if label_value == TopicPageLabel.WEAK.value:
        return "topic_weak"
    if label_value == TopicPageLabel.IRRELEVANT.value:
        return "topic_irrelevant"
    return "label_unknown"


def _attempt_capture_success_bucket(attempt: FrontierAttempt | None) -> str:
    if attempt is None:
        return "attempt_missing"
    status = str(getattr(attempt, "status", "") or "").strip().lower()
    if status in {"captured", "trial_captured", "completed"}:
        return "capture_success"
    if status in {"failed", "trial_failed", "blocked", "blocked_trial_quota", "expired"}:
        return "capture_unsuccessful"
    if _frontier_attempt_has_result_event(attempt):
        return "capture_result_observed"
    return "capture_unknown"


def _attempt_saved_information_bucket(attempt: FrontierAttempt | None) -> str:
    if attempt is None:
        return "saved_information_missing"
    result = getattr(attempt, "result_json", None)
    summary = result.get("saved_information_summary") if isinstance(result, dict) else None
    if not isinstance(summary, dict):
        return "saved_information_missing"
    saved_records = _safe_non_negative_int(summary.get("saved_record_count"))
    structured_fields = _safe_non_negative_int(summary.get("structured_field_count"))
    if saved_records > 0 or structured_fields > 0:
        return "saved_information_present"
    return "saved_information_empty"


def _frontier_reward_bucket(
    *,
    topic_label_bucket: str,
    capture_success_bucket: str,
    saved_information_bucket: str,
) -> str:
    if topic_label_bucket in {"topic_strong", "topic_weak"}:
        return "positive_topic_reward"
    if topic_label_bucket == "topic_irrelevant":
        return "negative_topic_reward"
    if saved_information_bucket == "saved_information_present":
        return "positive_saved_information_reward"
    if capture_success_bucket == "capture_success":
        return "capture_only_reward"
    if capture_success_bucket == "capture_unsuccessful":
        return "negative_capture_reward"
    return "reward_missing"


def _frontier_attempt_has_terminal_status(attempt: FrontierAttempt) -> bool:
    return str(getattr(attempt, "status", "") or "").strip().lower() in {
        "captured",
        "failed",
        "trial_captured",
        "trial_failed",
        "blocked",
        "blocked_trial_quota",
        "expired",
        "completed",
    }


def _frontier_attempt_has_result_event(attempt: FrontierAttempt) -> bool:
    result = getattr(attempt, "result_json", None)
    if isinstance(result, dict) and bool(result):
        return True
    return _frontier_attempt_has_terminal_status(attempt)


def _bounded_positive_limit(limit: int, *, maximum: int) -> int:
    if isinstance(limit, bool):
        raise ValueError("limit must be >= 1")
    try:
        parsed_limit = int(limit)
    except (TypeError, ValueError) as exc:
        raise ValueError("limit must be >= 1") from exc
    if parsed_limit < 1:
        raise ValueError("limit must be >= 1")
    return min(parsed_limit, maximum)


def _safe_non_negative_int(value: object) -> int:
    if isinstance(value, bool) or value is None:
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _safe_int_id(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _safe_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _as_utc_datetime(value: object) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _label_value(label: str | TopicPageLabel | None) -> str:
    if isinstance(label, TopicPageLabel):
        return label.value
    return str(label or "")


__all__ = ["build_topic_frontier_learning_profile"]
