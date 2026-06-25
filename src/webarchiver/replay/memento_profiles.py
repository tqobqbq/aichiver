from __future__ import annotations

import hashlib
from datetime import datetime

from webarchiver.replay import memento_formats
from webarchiver.replay.memento import cdxj_timestamp, cdxj_urlkey


def select_timegate_memento(
    entries: list[dict[str, object]],
    *,
    requested_datetime: datetime | None,
) -> dict[str, object] | None:
    dated_entries = dated_memento_entries(entries)
    if not dated_entries:
        return None
    if requested_datetime is None:
        return max(dated_entries, key=lambda item: (item[1], memento_formats.memento_entry_sort_key(item[0])))[0]
    return min(
        dated_entries,
        key=lambda item: (
            abs((item[1] - requested_datetime).total_seconds()),
            item[1],
            memento_formats.memento_entry_sort_key(item[0]),
        ),
    )[0]


def lookup_profile_from_entries(
    url: str,
    *,
    requested_datetime: datetime | None,
    entries: list[dict[str, object]],
    source: str,
    index_source: str,
    limitations: list[str],
    capture_kind_counts: dict[str, int] | None = None,
) -> dict[str, object]:
    urlkey = cdxj_urlkey(url)
    if capture_kind_counts is None:
        capture_kind_counts = capture_kind_counts_from_entries(entries)
    sorted_entries = sorted(entries, key=memento_formats.memento_entry_sort_key)
    dated_entries = dated_memento_entries(sorted_entries)
    nearest = select_timegate_memento(sorted_entries, requested_datetime=requested_datetime)
    latest = max(dated_entries, key=lambda item: (item[1], memento_formats.memento_entry_sort_key(item[0])))[0] if dated_entries else None
    return {
        "profile": "openwayback-outbackcdx-inspired-replay-lookup-profile-v1",
        "source": source,
        "index_source": index_source,
        "lookup_scope": "urlkey_timestamp",
        "urlkey": urlkey,
        "urlkey_hash_prefix": hash_prefix(urlkey),
        "requested_timestamp": cdxj_timestamp(requested_datetime) if requested_datetime is not None else None,
        "capture_count": len(entries),
        "capture_kind_counts": dict(sorted(capture_kind_counts.items())),
        "datetime_range": lookup_datetime_range(dated_entries),
        "nearest_memento": lookup_profile_memento(nearest, urlkey=urlkey),
        "latest_memento": lookup_profile_memento(latest, urlkey=urlkey),
        "formats": ["json", "link", "cdxj", "ndjson"],
        "raw_url_persisted": False,
        "payload_bytes_returned": False,
        "limitations": limitations,
    }


def timegate_preview_from_entries(
    url: str,
    *,
    requested_datetime: datetime | None,
    entries: list[dict[str, object]],
    source: str,
    index_source: str,
    limitations: list[str],
) -> dict[str, object] | None:
    urlkey = cdxj_urlkey(url)
    selected = select_timegate_memento(
        sorted(entries, key=memento_formats.memento_entry_sort_key),
        requested_datetime=requested_datetime,
    )
    if selected is None:
        return None
    return {
        "profile": "memento-pywb-openwayback-inspired-replay-timegate-preview-v1",
        "source": source,
        "index_source": index_source,
        "lookup_scope": "urlkey_nearest_memento_preview",
        "urlkey": urlkey,
        "urlkey_hash_prefix": hash_prefix(urlkey),
        "requested_timestamp": cdxj_timestamp(requested_datetime) if requested_datetime is not None else None,
        "capture_count": len(entries),
        "selected_memento": lookup_profile_memento(selected, urlkey=urlkey),
        "selection_policy": "nearest_datetime",
        "redirect_status_if_executed": 302,
        "raw_url_persisted": False,
        "payload_bytes_returned": False,
        "execution_policy": {"redirect": False, "read_only": True},
        "limitations": limitations,
    }


def temporal_coverage_profile_from_entries(
    url: str,
    *,
    stale_gap_days: int,
    entries: list[dict[str, object]],
    source: str,
    index_source: str,
    limitations: list[str],
    capture_kind_counts: dict[str, int] | None = None,
) -> dict[str, object]:
    urlkey = cdxj_urlkey(url)
    if capture_kind_counts is None:
        capture_kind_counts = capture_kind_counts_from_entries(entries)
    dated_entries = dated_memento_entries(sorted(entries, key=memento_formats.memento_entry_sort_key))
    dated_entries.sort(key=lambda item: (item[1], memento_formats.memento_entry_sort_key(item[0])))
    threshold_seconds = stale_gap_days * 86_400
    interval_profiles: list[dict[str, object]] = []
    gap_seconds_values: list[int] = []
    gap_bucket_counts: dict[str, int] = {}
    for (from_entry, from_datetime), (to_entry, to_datetime) in zip(dated_entries, dated_entries[1:]):
        gap_seconds = int((to_datetime - from_datetime).total_seconds())
        gap_seconds_values.append(gap_seconds)
        bucket = temporal_gap_bucket(gap_seconds, stale_gap_threshold_seconds=threshold_seconds)
        gap_bucket_counts[bucket] = gap_bucket_counts.get(bucket, 0) + 1
        interval_profiles.append(
            {
                "from_capture_kind": from_entry.get("capture_kind"),
                "from_capture_id": from_entry.get("capture_id"),
                "from_datetime": from_entry.get("datetime"),
                "to_capture_kind": to_entry.get("capture_kind"),
                "to_capture_id": to_entry.get("capture_id"),
                "to_datetime": to_entry.get("datetime"),
                "gap_seconds": gap_seconds,
                "gap_days": round(gap_seconds / 86_400, 3),
            }
        )
    stale_gap_count = sum(1 for gap_seconds in gap_seconds_values if gap_seconds > threshold_seconds)
    return {
        "profile": "memento-pywb-inspired-replay-temporal-coverage-profile-v1",
        "source": source,
        "index_source": index_source,
        "lookup_scope": "urlkey_timestamp_coverage",
        "urlkey": cdxj_urlkey(url.split("?", 1)[0]),
        "urlkey_hash_prefix": hash_prefix(urlkey),
        "capture_count": len(entries),
        "dated_capture_count": len(dated_entries),
        "capture_kind_counts": dict(sorted(capture_kind_counts.items())),
        "datetime_range": lookup_datetime_range(dated_entries),
        "gap_summary": {
            "gap_count": len(gap_seconds_values),
            "max_gap_seconds": max(gap_seconds_values) if gap_seconds_values else 0,
            "average_gap_seconds": int(sum(gap_seconds_values) / len(gap_seconds_values)) if gap_seconds_values else 0,
            "stale_gap_threshold_seconds": threshold_seconds,
            "stale_gap_count": stale_gap_count,
            "gap_bucket_counts": dict(sorted(gap_bucket_counts.items())),
        },
        "coverage_status": temporal_coverage_status(
            capture_count=len(entries),
            dated_capture_count=len(dated_entries),
            stale_gap_count=stale_gap_count,
        ),
        "interval_profiles": interval_profiles,
        "raw_url_persisted": False,
        "payload_bytes_returned": False,
        "limitations": limitations,
    }


def dated_memento_entries(entries: list[dict[str, object]]) -> list[tuple[dict[str, object], datetime]]:
    return [
        (entry, parsed)
        for entry in entries
        if (parsed := memento_formats.parse_memento_datetime(entry)) is not None
    ]


def capture_kind_counts_from_entries(entries: list[dict[str, object]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for entry in entries:
        capture_kind = entry.get("capture_kind")
        if isinstance(capture_kind, str):
            counts[capture_kind] = counts.get(capture_kind, 0) + 1
    return counts


def lookup_datetime_range(dated_entries: list[tuple[dict[str, object], datetime]]) -> dict[str, object]:
    if not dated_entries:
        return {"first": None, "latest": None}
    ordered = sorted(dated_entries, key=lambda item: (item[1], memento_formats.memento_entry_sort_key(item[0])))
    return {
        "first": ordered[0][0].get("datetime"),
        "latest": ordered[-1][0].get("datetime"),
    }


def lookup_profile_memento(entry: dict[str, object] | None, *, urlkey: str) -> dict[str, object] | None:
    if entry is None:
        return None
    timestamp = memento_formats.cdxj_timestamp(entry)
    return {
        "capture_kind": entry.get("capture_kind"),
        "capture_id": entry.get("capture_id"),
        "datetime": entry.get("datetime"),
        "memento_url": entry.get("memento_url"),
        "lookup_key": f"{urlkey} {timestamp}" if timestamp is not None else None,
    }


def temporal_gap_bucket(gap_seconds: int, *, stale_gap_threshold_seconds: int) -> str:
    if gap_seconds > stale_gap_threshold_seconds:
        return "over_threshold"
    if gap_seconds <= 86_400:
        return "0_1_days"
    if gap_seconds <= 7 * 86_400:
        return "1_7_days"
    if gap_seconds <= 30 * 86_400:
        return "7_30_days"
    return "30_days_plus"


def temporal_coverage_status(*, capture_count: int, dated_capture_count: int, stale_gap_count: int) -> str:
    if capture_count == 0:
        return "no_mementos"
    if dated_capture_count == 0:
        return "no_dated_mementos"
    if stale_gap_count:
        return "stale_gaps_present"
    return "covered"


def hash_prefix(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


__all__ = [
    "capture_kind_counts_from_entries",
    "dated_memento_entries",
    "hash_prefix",
    "lookup_datetime_range",
    "lookup_profile_from_entries",
    "lookup_profile_memento",
    "select_timegate_memento",
    "temporal_coverage_profile_from_entries",
    "temporal_coverage_status",
    "temporal_gap_bucket",
    "timegate_preview_from_entries",
]
