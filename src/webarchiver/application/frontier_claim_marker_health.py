from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


def health_profile(
    *,
    rows: list[Any],
    limit: int,
    now: datetime,
    claim_marker_sample_truncated: bool,
    visibility_timeout_seconds: int,
) -> dict[str, object]:
    status_counts: dict[str, int] = {}
    claimed_age_buckets = {
        "lt_60s": 0,
        "60s_to_10m": 0,
        "10m_to_60m": 0,
        "gte_60m": 0,
        "unknown": 0,
    }
    stale_claimed_count = 0
    renewable_claimed_count = 0
    terminal_count = 0
    renewal_evidence_count = 0
    reclaim_evidence_count = 0
    oldest_claimed_age_seconds: int | None = None
    for row in rows:
        row_key_json = getattr(row, "row_key_json", None)
        claim_json = dict(row_key_json.get("claim") or {}) if isinstance(row_key_json, dict) else {}
        run_next_json = dict(row_key_json.get("run_next") or {}) if isinstance(row_key_json, dict) else {}
        reclaim_json = dict(row_key_json.get("reclaim") or {}) if isinstance(row_key_json, dict) else {}
        status = str(claim_json.get("status") or getattr(row, "crawl_status", "unknown") or "unknown")
        status_counts[status] = status_counts.get(status, 0) + 1
        if isinstance(claim_json.get("claim_renewal"), dict) or "claim_renewal" in run_next_json:
            renewal_evidence_count += 1
        if (
            "frontier_reclaim_evidence" in run_next_json
            or "frontier_reclaim_evidence" in reclaim_json
            or reclaim_json.get("profile") == "sqs-bullmq-inspired-ready-queue-visibility-reclaim-v1"
        ):
            reclaim_evidence_count += 1
        if status == "claimed":
            expires_at = _parse_optional_datetime(claim_json.get("claim_expires_at")) if claim_json else getattr(row, "expires_at", None)
            if isinstance(expires_at, datetime) and _aware_datetime(expires_at) <= _aware_datetime(now):
                stale_claimed_count += 1
            else:
                renewable_claimed_count += 1
            created_at = _parse_optional_datetime(claim_json.get("claimed_at")) if claim_json else getattr(row, "created_at", None)
            if created_at is None:
                claimed_age_buckets["unknown"] += 1
                continue
            age_seconds = max(0, int((_aware_datetime(now) - _aware_datetime(created_at)).total_seconds()))
            oldest_claimed_age_seconds = (
                age_seconds
                if oldest_claimed_age_seconds is None
                else max(oldest_claimed_age_seconds, age_seconds)
            )
            if age_seconds < 60:
                claimed_age_buckets["lt_60s"] += 1
            elif age_seconds < 600:
                claimed_age_buckets["60s_to_10m"] += 1
            elif age_seconds < 3600:
                claimed_age_buckets["10m_to_60m"] += 1
            else:
                claimed_age_buckets["gte_60m"] += 1
        elif status in {"completed", "failed", "blocked", "expired"}:
            terminal_count += 1
    return {
        "profile": "bullmq-sqs-inspired-ready-queue-claim-marker-health-profile-v1",
        "source": "frontier_ready_queue_claims_bounded_sample",
        "sampled_claim_marker_count": len(rows),
        "limit": limit,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "status_counts": dict(sorted(status_counts.items())),
        "claimed_count": status_counts.get("claimed", 0),
        "stale_claimed_count": stale_claimed_count,
        "renewable_claimed_count": renewable_claimed_count,
        "terminal_count": terminal_count,
        "renewal_evidence_count": renewal_evidence_count,
        "reclaim_evidence_count": reclaim_evidence_count,
        "claimed_age_buckets": claimed_age_buckets,
        "oldest_claimed_age_seconds": oldest_claimed_age_seconds,
        "sample_coverage": {
            "claim_marker_limit": limit,
            "sampled_claim_marker_count": len(rows),
            "claim_marker_sample_truncated": claim_marker_sample_truncated,
        },
        "limitations": [
            "bounded_recent_claim_marker_sample",
            "not_full_queue_scan",
            "not_worker_liveness_probe",
            "not_dead_letter_queue",
        ],
    }


def _parse_optional_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def _aware_datetime(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value
