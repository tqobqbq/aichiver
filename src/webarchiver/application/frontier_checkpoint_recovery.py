from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from typing import Any


def readiness_profile(
    *,
    ready_rows: list[Any],
    attempt_rows: list[Any],
    limit: int,
    attempt_limit: int,
    shard_id: int | None,
    sampled_at: datetime,
    ready_rows_truncated: bool,
    attempt_rows_truncated: bool,
) -> dict[str, object]:
    checkpoint_profiles = [ready_row_profile(row) for row in ready_rows]
    replay_profiles = [attempt_profile(attempt, now=sampled_at) for attempt in attempt_rows]

    checkpoint_status_counts = Counter(str(item["crawl_status"]) for item in checkpoint_profiles)
    replay_status_counts = Counter(str(item["attempt_status"]) for item in replay_profiles)
    claim_payload_rows = sum(1 for item in checkpoint_profiles if item["has_claim_payload"])
    row_key_evidence_rows = sum(1 for item in checkpoint_profiles if item["has_row_key_evidence"])
    replay_event_time_rows = sum(1 for item in replay_profiles if item["event_time_present"])
    replay_commit_evidence_rows = sum(1 for item in replay_profiles if item["has_result_commit_evidence"])
    replay_frontier_state_rows = sum(1 for item in replay_profiles if item["has_topic_frontier_state_id"])
    replay_claim_marker_rows = sum(1 for item in replay_profiles if item["has_claim_marker_id"])
    restore_blockers: list[str] = []
    if not checkpoint_profiles:
        restore_blockers.append("missing_hot_state_checkpoint_sample")
    if not replay_profiles:
        restore_blockers.append("missing_replay_tail_sample")
    if replay_profiles and replay_event_time_rows < len(replay_profiles):
        restore_blockers.append("replay_tail_event_time_gap")
    if checkpoint_profiles and row_key_evidence_rows < len(checkpoint_profiles):
        restore_blockers.append("checkpoint_row_key_evidence_gap")
    if replay_profiles and replay_commit_evidence_rows < len(replay_profiles):
        restore_blockers.append("result_commit_evidence_gap")

    return {
        "profile": "flink-delta-inspired-frontier-checkpoint-recovery-readiness-profile-v1",
        "source": "frontier_ready_queue_and_frontier_attempts",
        "limit": limit,
        "attempt_limit": attempt_limit,
        "shard_id": shard_id,
        "sampled_at": sampled_at.isoformat(),
        "checkpoint_state_sample_count": len(checkpoint_profiles),
        "checkpoint_state_sample_truncated": ready_rows_truncated,
        "replay_tail_sample_count": len(replay_profiles),
        "replay_tail_sample_truncated": attempt_rows_truncated,
        "recovery_readiness": {
            "status": "checkpoint_recovery_profile_ready" if not restore_blockers else "needs_checkpoint_recovery_evidence",
            "blockers": restore_blockers,
            "checkpoint_row_key_evidence_rate": _safe_ratio(row_key_evidence_rows, len(checkpoint_profiles)),
            "checkpoint_claim_payload_rate": _safe_ratio(claim_payload_rows, len(checkpoint_profiles)),
            "replay_tail_event_time_rate": _safe_ratio(replay_event_time_rows, len(replay_profiles)),
            "replay_tail_result_commit_evidence_rate": _safe_ratio(
                replay_commit_evidence_rows,
                len(replay_profiles),
            ),
            "replay_tail_frontier_state_link_rate": _safe_ratio(
                replay_frontier_state_rows,
                len(replay_profiles),
            ),
            "replay_tail_claim_marker_link_rate": _safe_ratio(replay_claim_marker_rows, len(replay_profiles)),
        },
        "checkpoint_state_status_counts": dict(sorted(checkpoint_status_counts.items())),
        "replay_tail_status_counts": dict(sorted(replay_status_counts.items())),
        "checkpoint_state_profiles": checkpoint_profiles,
        "replay_tail_profiles": replay_profiles,
        "checkpoint_recovery_contract": {
            "reference_model": "flink_checkpoint_plus_delta_change_feed_replay_tail",
            "checkpoint_state_source": "frontier_ready_queue_latest_hot_state_sample",
            "replay_tail_source": "frontier_attempts_ordered_by_updated_at_desc",
            "event_time_field": "finished_at_or_started_at_or_created_at",
            "restore_path": ["load_latest_completed_checkpoint", "replay_attempt_tail_after_checkpoint"],
            "state_key": ["url_id"],
            "partition_key": "shard_id_plus_url_id_hash",
            "raw_urls_returned": False,
            "raw_error_text_returned": False,
            "raw_worker_identity_returned": False,
        },
        "limitations": [
            "read_only_profile",
            "bounded_hot_state_rows_only",
            "bounded_recent_attempts_only",
            "not_runtime_checkpoint",
            "not_checkpoint_writer",
            "not_recovery_executor",
            "not_point_in_time_correct_replay",
            "not_worker_lease",
            "not_exactly_once_guarantee",
            "not_failure_detector",
            "raw_urls_not_returned",
            "raw_error_text_not_returned",
            "raw_worker_identity_not_returned",
        ],
    }


def ready_row_profile(row: Any) -> dict[str, object]:
    row_key_json = row.row_key_json if isinstance(row.row_key_json, dict) else {}
    claim_payload = row_key_json.get("claim") if isinstance(row_key_json.get("claim"), dict) else {}
    return {
        "ready_queue_id": row.id,
        "url_id": row.url_id,
        "topic_frontier_state_id": row.topic_frontier_state_id,
        "shard_id": row.shard_id,
        "ready_bucket": row.ready_bucket,
        "crawl_status": row.crawl_status,
        "priority_score": row.priority_score,
        "topic_score_bucket": row.topic_score_bucket,
        "branch_yield_score": row.branch_yield_score,
        "has_row_key_evidence": bool(row_key_json),
        "has_claim_payload": bool(claim_payload),
        "has_canonical_hash_prefix": bool(row.canonical_hash_prefix),
        "has_host_hash_prefix": bool(row.host_hash_prefix),
        "updated_at": row.updated_at.isoformat() if getattr(row, "updated_at", None) is not None else None,
    }


def attempt_profile(attempt: Any, *, now: datetime) -> dict[str, object]:
    event_time = attempt.finished_at or attempt.started_at or attempt.created_at
    result = attempt.result_json if isinstance(attempt.result_json, dict) else {}
    result_commit = result.get("frontier_result_commit")
    commit_evidence = result_commit if isinstance(result_commit, dict) else {}
    event_lag_seconds = _lag_seconds(now, event_time) if event_time is not None else None
    return {
        "frontier_attempt_id": attempt.id,
        "url_id": attempt.url_id,
        "topic_frontier_state_id": attempt.topic_frontier_state_id,
        "claim_marker_id": attempt.claim_marker_id,
        "crawl_job_id": attempt.crawl_job_id,
        "attempt_status": attempt.status,
        "selected_frontier_status": attempt.selected_frontier_status,
        "selected_priority": attempt.selected_priority,
        "selected_topic_score_bucket": _topic_score_bucket(attempt.selected_topic_score),
        "event_time": event_time.isoformat() if event_time is not None else None,
        "event_lag_seconds": event_lag_seconds,
        "event_time_present": event_time is not None,
        "has_topic_frontier_state_id": attempt.topic_frontier_state_id is not None,
        "has_claim_marker_id": attempt.claim_marker_id is not None,
        "has_result_json": bool(result),
        "has_result_commit_evidence": bool(commit_evidence),
        "has_error_kind_bucket": bool(attempt.error_kind),
    }


def validate_limits(*, limit: int, attempt_limit: int, shard_id: int | None) -> None:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be >= 1")
    if limit > 1000:
        raise ValueError("limit must be <= 1000")
    if isinstance(attempt_limit, bool) or attempt_limit < 1:
        raise ValueError("attempt_limit must be >= 1")
    if attempt_limit > 1000:
        raise ValueError("attempt_limit must be <= 1000")
    if shard_id is not None and (isinstance(shard_id, bool) or shard_id < 0):
        raise ValueError("shard_id must be >= 0")


def _aware_datetime(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _lag_seconds(now: datetime, ready_at: datetime | None) -> int | None:
    if ready_at is None:
        return None
    return max(0, int((_aware_datetime(now) - _aware_datetime(ready_at)).total_seconds()))


def _safe_ratio(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0.0
    return round(numerator / denominator, 3)


def _topic_score_bucket(value: object) -> str:
    if isinstance(value, bool):
        score = 0
    elif isinstance(value, int):
        score = max(0, min(100, value))
    else:
        score = 0
    if score < 25:
        return "0-24"
    if score < 50:
        return "25-49"
    if score < 75:
        return "50-74"
    return "75-100"
