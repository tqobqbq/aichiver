from __future__ import annotations

import hashlib
from collections import Counter
from datetime import UTC, datetime
from typing import Any


def profile(
    rows: list[Any],
    *,
    limit: int,
    shard_id: int | None,
    observed_at: datetime,
    sample_truncated: bool,
) -> dict[str, object]:
    profile_now = _aware_datetime(observed_at)
    status_counts: Counter[str] = Counter()
    liveness_counts: Counter[str] = Counter()
    generation_counts: Counter[str] = Counter()
    active_shard_ids: set[int] = set()
    expired_shard_ids: set[int] = set()
    worker_hash_counts: Counter[str] = Counter()
    lease_profiles: list[dict[str, object]] = []
    for row in rows:
        status = str(row.status or "unknown")
        status_counts[status] += 1
        expires_at = _optional_aware_datetime(row.expires_at)
        renewed_at = _optional_aware_datetime(row.renewed_at)
        seconds_until_expiry = int((expires_at - profile_now).total_seconds()) if expires_at is not None else None
        renewable = status == "active" and expires_at is not None and expires_at > profile_now
        heartbeat_interval = int(row.heartbeat_interval_seconds or 0)
        if renewable:
            liveness = "active"
            if seconds_until_expiry is not None and heartbeat_interval > 0 and seconds_until_expiry <= heartbeat_interval:
                liveness = "expiring_soon"
            active_shard_ids.add(int(row.shard_id))
        elif status == "active":
            liveness = "expired_active"
            expired_shard_ids.add(int(row.shard_id))
        else:
            liveness = status or "unknown"
        liveness_counts[liveness] += 1
        generation_counts[str(int(row.lease_generation or 0))] += 1
        worker_hash = hashlib.sha256(str(row.worker_id or "").encode("utf-8")).hexdigest()[:16]
        worker_hash_counts[worker_hash] += 1
        lease_profiles.append(
            {
                "worker_lease_id": row.id,
                "worker_id_hash_prefix": worker_hash,
                "shard_id": row.shard_id,
                "host_partition_id": row.host_partition_id,
                "lease_generation": row.lease_generation,
                "status": status,
                "liveness": liveness,
                "renewable": renewable,
                "renewed_at": renewed_at.isoformat() if renewed_at is not None else None,
                "expires_at": expires_at.isoformat() if expires_at is not None else None,
                "seconds_until_expiry": seconds_until_expiry,
                "heartbeat_interval_seconds": row.heartbeat_interval_seconds,
                "transition_count": row.transition_count,
                "worker_set_hash_prefix": str(row.worker_set_hash)[:16] if row.worker_set_hash else None,
            }
        )
    return {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-profile-v1",
        "source": "frontier_worker_leases",
        "sample_coverage": {
            "lease_limit": limit,
            "sampled_lease_count": len(rows),
            "lease_sample_truncated": sample_truncated,
            "shard_id": shard_id,
            "observed_at": profile_now.isoformat(),
        },
        "status_counts": dict(sorted(status_counts.items())),
        "liveness_counts": dict(sorted(liveness_counts.items())),
        "worker_hash_counts": dict(sorted(worker_hash_counts.items())),
        "generation_counts": dict(sorted(generation_counts.items())),
        "ownership_summary": {
            "active_shard_count": len(active_shard_ids),
            "expired_active_shard_count": len(expired_shard_ids),
            "active_shard_ids": sorted(active_shard_ids)[:25],
            "expired_active_shard_ids": sorted(expired_shard_ids)[:25],
            "shard_sample_truncated": len(active_shard_ids) > 25 or len(expired_shard_ids) > 25,
        },
        "lease_profiles": lease_profiles,
        "execution_policy": {
            "metadata_only": True,
            "bounded_worker_lease_scan": True,
            "lease_mutation": False,
            "worker_process_probe": False,
            "raw_worker_identity_returned": False,
        },
        "limitations": [
            "metadata_only_worker_lease_liveness_profile",
            "bounded_worker_lease_scan",
            "not_worker_process_probe",
            "not_worker_membership_registry",
            "not_auto_rebalance",
            "not_leader_election",
            "not_exactly_once_worker_runtime",
            "raw_worker_identity_not_returned",
        ],
    }


def validate_liveness_profile_inputs(*, limit: int, shard_id: int | None) -> None:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be >= 1")
    if limit > 1000:
        raise ValueError("limit must be <= 1000")
    if shard_id is not None and (isinstance(shard_id, bool) or shard_id < 0):
        raise ValueError("shard_id must be >= 0")


def _optional_aware_datetime(value: object) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    return _aware_datetime(value)


def _aware_datetime(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value
