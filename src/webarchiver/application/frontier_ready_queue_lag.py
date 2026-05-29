from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from typing import Any


def profile(
    rows: list[Any],
    *,
    limit: int,
    shard_id: int | None,
    ready_at_lte: datetime,
    sample_truncated: bool,
) -> dict[str, object]:
    profile_now = _aware_datetime(ready_at_lte)
    ready_times = [_aware_datetime(row.ready_at) for row in rows if row.ready_at is not None]
    oldest_ready_at = min(ready_times) if ready_times else None
    newest_ready_at = max(ready_times) if ready_times else None
    shard_profiles = _shard_profiles(rows, profile_now, limit=limit)
    bucket_profiles = _bucket_profiles(rows, profile_now, limit=limit)
    return {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-profile-v1",
        "source": "frontier_ready_queue",
        "limit": limit,
        "shard_id": shard_id,
        "ready_at_lte": profile_now.isoformat(),
        "ready_row_sample_limit": limit,
        "ready_row_sample_count": len(rows),
        "ready_row_sample_truncated": sample_truncated,
        "oldest_ready_at": oldest_ready_at.isoformat() if oldest_ready_at is not None else None,
        "newest_ready_at": newest_ready_at.isoformat() if newest_ready_at is not None else None,
        "oldest_ready_lag_seconds": _ready_lag_seconds(profile_now, oldest_ready_at),
        "newest_ready_lag_seconds": _ready_lag_seconds(profile_now, newest_ready_at),
        "status_counts": dict(sorted(Counter(str(row.crawl_status) for row in rows).items())),
        "shard_profile_limit": limit,
        "shard_profile_count": len(shard_profiles),
        "shard_profiles_truncated": len(shard_profiles) < len({int(row.shard_id) for row in rows}),
        "shard_profiles": shard_profiles,
        "ready_bucket_profile_limit": limit,
        "ready_bucket_profile_count": len(bucket_profiles),
        "ready_bucket_profiles_truncated": len(bucket_profiles)
        < len({(int(row.shard_id), int(row.ready_bucket)) for row in rows}),
        "ready_bucket_profiles": bucket_profiles,
        "limitations": [
            "compact_profile_only",
            "bounded_ready_rows_only",
            "not_exact_queue_depth",
            "not_throughput_metric",
            "not_worker_lease",
            "raw_urls_not_returned",
        ],
    }


def validate_lag_profile_inputs(*, limit: int, shard_id: int | None) -> None:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be >= 1")
    if limit > 10_000:
        raise ValueError("limit must be <= 10000")
    if shard_id is not None and (isinstance(shard_id, bool) or shard_id < 0):
        raise ValueError("shard_id must be >= 0")


def _shard_profiles(
    rows: list[Any],
    now: datetime,
    *,
    limit: int,
) -> list[dict[str, object]]:
    by_shard: dict[int, list[Any]] = {}
    for row in rows:
        by_shard.setdefault(int(row.shard_id), []).append(row)
    profiles: list[dict[str, object]] = []
    for shard, shard_rows in by_shard.items():
        ready_times = [_aware_datetime(row.ready_at) for row in shard_rows if row.ready_at is not None]
        oldest_ready_at = min(ready_times) if ready_times else None
        profiles.append(
            {
                "shard_id": shard,
                "ready_row_count": len(shard_rows),
                "oldest_ready_at": oldest_ready_at.isoformat() if oldest_ready_at is not None else None,
                "oldest_ready_lag_seconds": _ready_lag_seconds(now, oldest_ready_at),
                "ready_bucket_count": len({int(row.ready_bucket) for row in shard_rows}),
                "status_counts": dict(sorted(Counter(str(row.crawl_status) for row in shard_rows).items())),
            }
        )
    profiles.sort(
        key=lambda item: (
            -int(item["oldest_ready_lag_seconds"] or 0),
            -int(item["ready_row_count"]),
            int(item["shard_id"]),
        )
    )
    return profiles[:limit]


def _bucket_profiles(
    rows: list[Any],
    now: datetime,
    *,
    limit: int,
) -> list[dict[str, object]]:
    by_bucket: dict[tuple[int, int], list[Any]] = {}
    for row in rows:
        by_bucket.setdefault((int(row.shard_id), int(row.ready_bucket)), []).append(row)
    profiles: list[dict[str, object]] = []
    for (shard, bucket), bucket_rows in by_bucket.items():
        ready_times = [_aware_datetime(row.ready_at) for row in bucket_rows if row.ready_at is not None]
        oldest_ready_at = min(ready_times) if ready_times else None
        profiles.append(
            {
                "shard_id": shard,
                "ready_bucket": bucket,
                "ready_row_count": len(bucket_rows),
                "oldest_ready_at": oldest_ready_at.isoformat() if oldest_ready_at is not None else None,
                "oldest_ready_lag_seconds": _ready_lag_seconds(now, oldest_ready_at),
                "max_priority_score": max(int(row.priority_score) for row in bucket_rows),
                "status_counts": dict(sorted(Counter(str(row.crawl_status) for row in bucket_rows).items())),
            }
        )
    profiles.sort(
        key=lambda item: (
            -int(item["oldest_ready_lag_seconds"] or 0),
            -int(item["ready_row_count"]),
            int(item["shard_id"]),
            int(item["ready_bucket"]),
        )
    )
    return profiles[:limit]


def _aware_datetime(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _ready_lag_seconds(now: datetime, ready_at: datetime | None) -> int | None:
    if ready_at is None:
        return None
    return max(0, int((_aware_datetime(now) - _aware_datetime(ready_at)).total_seconds()))
