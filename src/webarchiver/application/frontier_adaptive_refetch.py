from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from typing import Any


def status_profile(
    rows: list[Any],
    *,
    limit: int,
    sample_truncated: bool,
    now: datetime,
    refetch_policy: dict[str, object],
) -> dict[str, object]:
    status_counts: Counter[str] = Counter()
    revisit_hint_counts: Counter[str] = Counter()
    due_reason_counts: Counter[str] = Counter()
    waiting_reason_counts: Counter[str] = Counter()
    overdue_bucket_counts: Counter[str] = Counter()
    future_wait_bucket_counts: Counter[str] = Counter()
    retry_waiting_count = 0
    revisit_waiting_count = 0
    due_now_count = 0
    waiting_count = 0
    stale_due_count = 0
    adaptive_signature_count = 0
    adaptive_interval_evidence_count = 0
    selected_count_total = 0
    success_count_total = 0
    failure_count_total = 0
    for row in rows:
        status = str(getattr(row, "crawl_status", "unknown") or "unknown")
        status_counts[status] += 1
        selected_count_total += _safe_int(getattr(row, "selected_count", 0))
        success_count_total += _safe_int(getattr(row, "success_count", 0))
        failure_count_total += _safe_int(getattr(row, "failure_count", 0))
        if isinstance(getattr(row, "last_content_signature", None), str) and row.last_content_signature:
            adaptive_signature_count += 1
        if getattr(row, "revisit_after", None) is not None or getattr(row, "retry_after", None) is not None:
            adaptive_interval_evidence_count += 1
        revisit_hint = revisit_hint_for_state(row, refetch_policy=refetch_policy)
        if revisit_hint is not None:
            revisit_hint_counts[revisit_hint] += 1
        next_due = due_at(row)
        if status in {"queued", "retry", "revisit"} and (
            next_due is None or _aware_datetime(next_due) <= _aware_datetime(now)
        ):
            due_now_count += 1
            due_reason_counts[due_reason(row, next_due=next_due)] += 1
            if next_due is not None:
                overdue_seconds = int((_aware_datetime(now) - _aware_datetime(next_due)).total_seconds())
                if overdue_seconds > 0:
                    stale_due_count += 1
                    overdue_bucket_counts[_duration_bucket(overdue_seconds)] += 1
            continue
        if status in {"queued", "retry", "revisit"} and next_due is not None:
            waiting_count += 1
            if status == "retry":
                retry_waiting_count += 1
            elif status == "revisit":
                revisit_waiting_count += 1
            wait_seconds = int((_aware_datetime(next_due) - _aware_datetime(now)).total_seconds())
            future_wait_bucket_counts[_duration_bucket(wait_seconds)] += 1
            waiting_reason_counts[waiting_reason(row, next_due=next_due)] += 1

    return {
        "profile": "nutch-stormcrawler-inspired-frontier-adaptive-refetch-status-profile-v1",
        "source": "topic_frontier_states_refetch_metadata",
        "sample_limit": limit,
        "sampled_state_count": len(rows),
        "sample_truncated": sample_truncated,
        "status_counts": dict(sorted(status_counts.items())),
        "due_now_count": due_now_count,
        "waiting_count": waiting_count,
        "retry_waiting_count": retry_waiting_count,
        "revisit_waiting_count": revisit_waiting_count,
        "stale_due_count": stale_due_count,
        "due_reason_counts": dict(sorted(due_reason_counts.items())),
        "waiting_reason_counts": dict(sorted(waiting_reason_counts.items())),
        "overdue_bucket_counts": dict(sorted(overdue_bucket_counts.items())),
        "future_wait_bucket_counts": dict(sorted(future_wait_bucket_counts.items())),
        "revisit_hint_counts": dict(sorted(revisit_hint_counts.items())),
        "adaptive_refetch_evidence": {
            "last_content_signature_count": adaptive_signature_count,
            "interval_evidence_count": adaptive_interval_evidence_count,
            "selected_count_total": selected_count_total,
            "success_count_total": success_count_total,
            "failure_count_total": failure_count_total,
        },
        "adaptive_refetch_policy": {
            "reference_model": "nutch_adaptive_fetchschedule_and_stormcrawler_next_fetch_date",
            "current_due_field": "topic_frontier_states.next_eligible_at",
            "fallback_due_fields": ["topic_frontier_states.retry_after", "topic_frontier_states.revisit_after"],
            "content_change_signal": "topic_frontier_states.last_content_signature",
            "interval_policy_source": "FrontierStrategyDescriptor.refetch_policy",
            "status_stream_field": "crawl_status",
            "raw_urls_returned": False,
        },
        "limitations": [
            "read_only_profile",
            "bounded_recent_frontier_states_only",
            "not_full_due_window_scan",
            "not_adaptive_fetchschedule_runtime",
            "not_status_stream_runtime",
            "not_ready_queue_mutation",
            "not_http_validator",
            "not_content_change_detector",
            "not_frontier_claim",
            "not_worker_lease",
            "raw_urls_not_returned",
            "payload_bytes_not_read",
        ],
    }


def validate_limit(limit: int) -> None:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("limit must be >= 1")
    if limit > 10000:
        raise ValueError("limit must be <= 10000")


def due_at(row: object) -> datetime | None:
    next_eligible_at = getattr(row, "next_eligible_at", None)
    if isinstance(next_eligible_at, datetime):
        return next_eligible_at
    status = str(getattr(row, "crawl_status", "") or "")
    retry_after = getattr(row, "retry_after", None)
    if status == "retry" and isinstance(retry_after, datetime):
        return retry_after
    revisit_after = getattr(row, "revisit_after", None)
    if status == "revisit" and isinstance(revisit_after, datetime):
        return revisit_after
    return None


def due_reason(row: object, *, next_due: datetime | None) -> str:
    if next_due is None:
        return "no_due_timestamp"
    status = str(getattr(row, "crawl_status", "") or "")
    if status == "retry" and getattr(row, "retry_after", None) == next_due:
        return "retry_after_due"
    if status == "revisit" and getattr(row, "revisit_after", None) == next_due:
        return "revisit_after_due"
    return "next_eligible_due"


def waiting_reason(row: object, *, next_due: datetime) -> str:
    status = str(getattr(row, "crawl_status", "") or "")
    if status == "retry" and getattr(row, "retry_after", None) == next_due:
        return "retry_after_future"
    if status == "revisit" and getattr(row, "revisit_after", None) == next_due:
        return "revisit_after_future"
    return "next_eligible_future"


def revisit_hint_for_state(row: object, *, refetch_policy: dict[str, object]) -> str | None:
    if str(getattr(row, "crawl_status", "") or "") != "revisit":
        return None
    revisit_after = getattr(row, "revisit_after", None)
    last_selected_at = getattr(row, "last_selected_at", None)
    if not isinstance(revisit_after, datetime) or not isinstance(last_selected_at, datetime):
        return "unknown"
    elapsed_seconds = max(0, int((_aware_datetime(revisit_after) - _aware_datetime(last_selected_at)).total_seconds()))
    for hint in ("rapid", "normal", "slow", "rare"):
        policy_seconds = refetch_policy.get(f"{hint}_revisit_seconds")
        if isinstance(policy_seconds, int) and policy_seconds > 0 and abs(elapsed_seconds - policy_seconds) <= 1:
            return hint
    return "custom"


def _safe_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


def _aware_datetime(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _duration_bucket(seconds: int) -> str:
    if seconds < 300:
        return "0-5m"
    if seconds < 3600:
        return "5m-1h"
    if seconds < 86_400:
        return "1h-1d"
    if seconds < 604_800:
        return "1d-7d"
    return "7d+"
