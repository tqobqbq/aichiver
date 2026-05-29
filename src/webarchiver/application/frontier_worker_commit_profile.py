from __future__ import annotations

import hashlib
from collections import Counter
from datetime import UTC, datetime
from typing import Any


TERMINAL_ATTEMPT_STATUSES = (
    "captured",
    "trial_captured",
    "failed",
    "trial_failed",
    "blocked_trial_quota",
    "expired",
)


def profile(
    *,
    ready_rows: list[Any],
    attempt_rows: list[Any],
    ledger_attempt_ids: set[int],
    limit: int,
    attempt_limit: int,
    shard_id: int | None,
    sampled_at: datetime,
    ready_rows_truncated: bool,
    attempt_rows_truncated: bool,
    worker_lease_policy_required: bool,
) -> dict[str, object]:
    ready_profiles = [ready_row_profile(row, now=sampled_at) for row in ready_rows]
    attempt_profiles = [
        attempt_profile(
            attempt,
            ledger_attempt_ids=ledger_attempt_ids,
        )
        for attempt in attempt_rows
    ]

    ready_counts = Counter()
    for item in ready_profiles:
        ready_counts["claimed_ready_rows"] += 1
        if item["has_worker_claim_evidence"]:
            ready_counts["worker_claim_evidence_rows"] += 1
        else:
            ready_counts["missing_worker_claim_evidence_rows"] += 1
        if item["has_claim_marker_id"]:
            ready_counts["claim_marker_id_rows"] += 1
        if item["has_frontier_attempt_id"]:
            ready_counts["claim_frontier_attempt_id_rows"] += 1
        if item["claim_status"] != "claimed":
            ready_counts["non_claimed_claim_status_rows"] += 1

    attempt_counts = Counter()
    ledger_status_counts = Counter()
    attempt_status_counts = Counter(str(item["attempt_status"]) for item in attempt_profiles)
    for item in attempt_profiles:
        attempt_counts["terminal_attempts"] += 1
        if item["has_result_commit_evidence"]:
            attempt_counts["result_commit_evidence_attempts"] += 1
        else:
            attempt_counts["missing_result_commit_evidence_attempts"] += 1
        if item["has_commit_key"]:
            attempt_counts["commit_key_attempts"] += 1
        if item["has_ledger_status"]:
            attempt_counts["ledger_status_attempts"] += 1
            ledger_status_counts[str(item["ledger_status"])] += 1
        else:
            attempt_counts["missing_ledger_status_attempts"] += 1
        if item["has_frontier_result_commit_ledger_row"]:
            attempt_counts["frontier_result_commit_ledger_rows"] += 1

    claimed_row_count = int(ready_counts["claimed_ready_rows"])
    terminal_attempt_count = int(attempt_counts["terminal_attempts"])
    return {
        "profile": "sidekiq-temporal-inspired-frontier-worker-commit-profile-v1",
        "source": "frontier_ready_queue_and_frontier_attempts",
        "limit": limit,
        "attempt_limit": attempt_limit,
        "shard_id": shard_id,
        "sampled_at": sampled_at.isoformat(),
        "claimed_ready_row_sample_count": len(ready_profiles),
        "claimed_ready_row_sample_truncated": ready_rows_truncated,
        "terminal_attempt_sample_count": len(attempt_profiles),
        "terminal_attempt_sample_truncated": attempt_rows_truncated,
        "worker_claim_coverage": {
            **dict(sorted(ready_counts.items())),
            "worker_claim_evidence_rate": _safe_ratio(
                ready_counts["worker_claim_evidence_rows"],
                claimed_row_count,
            ),
            "claim_marker_id_rate": _safe_ratio(
                ready_counts["claim_marker_id_rows"],
                claimed_row_count,
            ),
            "claim_frontier_attempt_id_rate": _safe_ratio(
                ready_counts["claim_frontier_attempt_id_rows"],
                claimed_row_count,
            ),
            "worker_lease_policy_required": worker_lease_policy_required,
        },
        "result_commit_coverage": {
            **dict(sorted(attempt_counts.items())),
            "attempt_status_counts": dict(sorted(attempt_status_counts.items())),
            "ledger_status_counts": dict(sorted(ledger_status_counts.items())),
            "result_commit_evidence_rate": _safe_ratio(
                attempt_counts["result_commit_evidence_attempts"],
                terminal_attempt_count,
            ),
            "ledger_status_rate": _safe_ratio(
                attempt_counts["ledger_status_attempts"],
                terminal_attempt_count,
            ),
            "frontier_result_commit_ledger_row_rate": _safe_ratio(
                attempt_counts["frontier_result_commit_ledger_rows"],
                terminal_attempt_count,
            ),
        },
        "idempotency_contract": {
            "reference_model": "sidekiq_at_least_once_idempotent_jobs",
            "current_commit_evidence": "frontier_result_commit",
            "ledger_table": "frontier_result_commits",
            "unique_constraint": "uq_frontier_result_commits_commit_key",
            "commit_key_scope": "claim_marker_attempt_url",
            "worker_claim_source": "frontier_worker_leases",
            "retry_policy": "late_or_duplicate_worker_results_must_reuse_commit_key",
            "raw_worker_identity_returned": False,
            "raw_urls_returned": False,
        },
        "ready_queue_claim_profiles": ready_profiles,
        "terminal_attempt_profiles": attempt_profiles,
        "limitations": [
            "read_only_profile",
            "bounded_claimed_ready_rows_only",
            "bounded_recent_terminal_attempts_only",
            "not_live_claim",
            "not_worker_tick",
            "not_claim_renewal",
            "not_result_commit_writer",
            "not_exactly_once_commit",
            "raw_urls_not_returned",
            "raw_worker_identity_not_returned",
            "payload_bytes_not_read",
        ],
    }


def ready_row_profile(row: Any, *, now: datetime) -> dict[str, object]:
    row_key_json = row.row_key_json if isinstance(row.row_key_json, dict) else {}
    claim = row_key_json.get("claim")
    claim_payload = claim if isinstance(claim, dict) else {}
    worker_claim_evidence = claim_payload.get("worker_claim_evidence")
    claimed_at = _parse_iso_datetime(claim_payload.get("claimed_at"))
    return {
        "ready_queue_id": row.id,
        "url_id": row.url_id,
        "shard_id": row.shard_id,
        "crawl_status": row.crawl_status,
        "claim_status": str(claim_payload.get("status") or "missing"),
        "has_claim_payload": bool(claim_payload),
        "has_worker_claim_evidence": isinstance(worker_claim_evidence, dict),
        "has_claim_marker_id": claim_payload.get("claim_marker_id") is not None,
        "has_frontier_attempt_id": claim_payload.get("frontier_attempt_id") is not None,
        "has_crawl_job_id": claim_payload.get("crawl_job_id") is not None,
        "claim_age_seconds": _lag_seconds(now, claimed_at),
    }


def attempt_profile(attempt: Any, *, ledger_attempt_ids: set[int]) -> dict[str, object]:
    result = attempt.result_json if isinstance(attempt.result_json, dict) else {}
    result_commit = result.get("frontier_result_commit")
    evidence = result_commit if isinstance(result_commit, dict) else {}
    commit_key = evidence.get("commit_key")
    commit_key_digest_prefix = None
    if isinstance(commit_key, str) and commit_key:
        commit_key_digest_prefix = hashlib.sha256(commit_key.encode("utf-8")).hexdigest()[:16]
    attempt_id = getattr(attempt, "id", None)
    return {
        "frontier_attempt_id": attempt_id,
        "url_id": attempt.url_id,
        "claim_marker_id": attempt.claim_marker_id,
        "attempt_status": attempt.status,
        "has_result_commit_evidence": bool(evidence),
        "has_commit_key": isinstance(commit_key, str) and bool(commit_key) and "unknown" not in commit_key,
        "commit_key_digest_prefix": commit_key_digest_prefix,
        "ledger_status": evidence.get("ledger_status") if isinstance(evidence.get("ledger_status"), str) else None,
        "has_ledger_status": isinstance(evidence.get("ledger_status"), str),
        "has_frontier_result_commit_id": evidence.get("frontier_result_commit_id") is not None,
        "has_frontier_result_commit_ledger_row": (
            attempt_id is not None and int(attempt_id) in ledger_attempt_ids
        ),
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


def _parse_iso_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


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
