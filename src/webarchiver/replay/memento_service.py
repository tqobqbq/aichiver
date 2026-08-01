from __future__ import annotations

import hashlib
from types import SimpleNamespace

from sqlalchemy.orm import Session

from webarchiver.db.models import ContentTypeCode
from webarchiver.replay import capture_lookup, memento_formats
from webarchiver.replay.memento import cdxj_urlkey, timemap_entry
from webarchiver.url_identity import canonical_wire_url


def timemap_page_records(
    db: Session,
    url: str,
    *,
    page_limit: int,
    after: tuple[int, int] | None,
) -> dict[str, object]:
    original = canonical_wire_url(url)
    selections = capture_lookup.get_capture_records(db, original)
    mime_by_code = _mime_by_content_type_code(db, selections)
    records = [
        (
            entry_for_selection(item, original_url=original),
            SimpleNamespace(
                http_status=getattr(item.capture, "http_status", None),
                replay_mime=mime_by_code.get(getattr(item.capture, "content_type_code", None)),
            ),
        )
        for item in selections
    ]
    records.sort(key=lambda item: memento_formats.timemap_entry_sort_key(item[0]))
    if after is not None:
        records = [item for item in records if memento_formats.timemap_cursor_after(item[0], after=after)]
    has_more = len(records) > page_limit
    page = records[:page_limit]
    return {
        "mementos": [entry for entry, _capture in page],
        "cdxj_mementos": page,
        "has_more": has_more,
        "source": "get_captures",
    }


def timegate_memento(db: Session, url: str, *, target_second: int | None) -> dict[str, object] | None:
    original = canonical_wire_url(url)
    selected = capture_lookup.nearest_get_capture(db, original, target_second)
    return entry_for_selection(selected, original_url=original) if selected is not None else None


def lookup_profile(db: Session, url: str, *, target_second: int | None) -> dict[str, object]:
    original = canonical_wire_url(url)
    records = capture_lookup.get_capture_records(db, original)
    entries = sorted(
        (entry_for_selection(item, original_url=original) for item in records),
        key=memento_formats.timemap_entry_sort_key,
    )
    nearest = capture_lookup.select_nearest_capture(records, target_second)
    return {
        "profile": "direct-get-capture-replay-lookup-v1",
        "source": "get_captures",
        "lookup_scope": "exact_url_nearest_unix_second",
        "urlkey": cdxj_urlkey(original),
        "urlkey_hash_prefix": _hash_prefix(cdxj_urlkey(original)),
        "requested_timestamp": target_second,
        "capture_count": len(entries),
        "capture_kind_counts": {"get": len(entries)} if entries else {},
        "timestamp_range": {
            "first": entries[0]["timestamp"] if entries else None,
            "latest": entries[-1]["timestamp"] if entries else None,
        },
        "nearest_memento": entry_for_selection(nearest, original_url=original) if nearest else None,
        "latest_memento": entries[-1] if entries else None,
        "selection_policy": "absolute_distance_then_older_then_capture_id",
    }


def timegate_preview(db: Session, url: str, *, target_second: int | None) -> dict[str, object] | None:
    original = canonical_wire_url(url)
    records = capture_lookup.get_capture_records(db, original)
    selected = capture_lookup.select_nearest_capture(records, target_second)
    if selected is None:
        return None
    return {
        "profile": "direct-get-capture-timegate-preview-v1",
        "source": "get_captures",
        "requested_timestamp": target_second,
        "capture_count": len(records),
        "selected_memento": entry_for_selection(selected, original_url=original),
        "selection_policy": "absolute_distance_then_older_then_capture_id",
        "redirect_status_if_executed": 302,
    }


def temporal_coverage_profile(db: Session, url: str, *, stale_gap_days: int) -> dict[str, object]:
    original = canonical_wire_url(url)
    entries = sorted(
        (
            entry_for_selection(item, original_url=original)
            for item in capture_lookup.get_capture_records(db, original)
        ),
        key=memento_formats.timemap_entry_sort_key,
    )
    threshold = stale_gap_days * 86_400
    intervals = []
    for previous, current in zip(entries, entries[1:]):
        gap = int(current["timestamp"]) - int(previous["timestamp"])
        intervals.append(
            {
                "from_capture_id": previous["capture_id"],
                "from_timestamp": previous["timestamp"],
                "to_capture_id": current["capture_id"],
                "to_timestamp": current["timestamp"],
                "gap_seconds": gap,
                "stale": gap > threshold,
            }
        )
    gaps = [int(item["gap_seconds"]) for item in intervals]
    return {
        "profile": "direct-get-capture-temporal-coverage-v1",
        "source": "get_captures",
        "capture_count": len(entries),
        "timestamp_range": {
            "first": entries[0]["timestamp"] if entries else None,
            "latest": entries[-1]["timestamp"] if entries else None,
        },
        "gap_summary": {
            "gap_count": len(gaps),
            "max_gap_seconds": max(gaps) if gaps else 0,
            "stale_gap_threshold_seconds": threshold,
            "stale_gap_count": sum(gap > threshold for gap in gaps),
        },
        "intervals": intervals,
    }


def entry_for_selection(
    selection: capture_lookup.ReplaySelection,
    *,
    original_url: str,
) -> dict[str, object]:
    return timemap_entry(
        capture_id=int(selection.capture.id),
        capture_second=selection.capture_second,
        original_url=original_url,
    )


def _hash_prefix(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _mime_by_content_type_code(
    db: Session,
    selections: list[capture_lookup.ReplaySelection],
) -> dict[int, str]:
    code_ids = {
        int(content_type_code)
        for item in selections
        if (content_type_code := getattr(item.capture, "content_type_code", None)) is not None
    }
    if not code_ids:
        return {}
    return {
        int(row.id): str(row.name)
        for row in db.query(ContentTypeCode).filter(ContentTypeCode.id.in_(code_ids)).all()
    }


__all__ = [
    "entry_for_selection",
    "lookup_profile",
    "temporal_coverage_profile",
    "timegate_memento",
    "timegate_preview",
    "timemap_page_records",
]
