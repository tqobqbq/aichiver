from __future__ import annotations

from datetime import datetime

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from webarchiver.replay import capture_lookup, memento_formats, memento_profiles
from webarchiver.replay.memento import memento_timemap_entry_for_capture
from webarchiver.replay.urlkey_index import (
    replay_urlkey_index_nearest_entry,
    replay_urlkey_index_timemap_entries,
)


def timemap_page_records(
    db: Session,
    url: str,
    *,
    page_limit: int,
    after: tuple[str, str, int] | None,
) -> dict[str, object]:
    indexed_mementos = indexed_timemap_records_for_url(db, url, limit=page_limit + 1, after=after)
    indexed_source_available = bool(indexed_mementos) or (
        after is not None and bool(indexed_timemap_records_for_url(db, url, limit=1, after=None))
    )
    if indexed_source_available:
        page = indexed_mementos[:page_limit]
        mementos = [entry for entry, _row in page]
        cdxj_mementos = page
        has_more = len(indexed_mementos) > page_limit
        index_source = "replay_urlkey_capture_index"
    else:
        fallback_mementos = capture_lookup.fallback_timemap_records_for_url(db, url, limit=page_limit + 1, after=after)
        fallback_mementos.sort(key=lambda item: memento_formats.timemap_entry_sort_key(item[0]))
        has_more = len(fallback_mementos) > page_limit
        cdxj_mementos = fallback_mementos[:page_limit]
        mementos = [entry for entry, _capture in cdxj_mementos]
        index_source = "capture_table_scan_fallback"
    mementos.sort(key=memento_formats.timemap_entry_sort_key)
    cdxj_mementos.sort(key=lambda item: memento_formats.timemap_entry_sort_key(item[0]))
    return {
        "mementos": mementos,
        "cdxj_mementos": cdxj_mementos,
        "has_more": has_more,
        "index_source": index_source,
    }


def timegate_memento(
    db: Session,
    url: str,
    *,
    requested_datetime: datetime | None,
) -> dict[str, object] | None:
    selected = indexed_timegate_memento_for_url(db, url, requested_datetime=requested_datetime)
    if selected is not None:
        return selected
    indexed_mementos = indexed_timemap_records_for_url(db, url)
    if indexed_mementos:
        mementos = [entry for entry, _row in indexed_mementos]
    else:
        mementos = memento_entries_from_capture_scan(db, url)[0]
    return memento_profiles.select_timegate_memento(mementos, requested_datetime=requested_datetime)


def lookup_profile(
    db: Session,
    url: str,
    *,
    requested_datetime: datetime | None,
) -> dict[str, object]:
    indexed_entries = lookup_profile_entries_from_persisted_index(db, url)
    if indexed_entries:
        return memento_profiles.lookup_profile_from_entries(
            url,
            requested_datetime=requested_datetime,
            entries=indexed_entries,
            source="replay_urlkey_capture_index",
            index_source="persisted_urlkey_index",
            limitations=[
                "compact_profile_only",
                "persisted_urlkey_index_metadata_only",
                "not_global_cdx_server",
                "not_archive_record_locator",
                "not_access_control_decision",
                "raw_url_not_returned",
                "payload_bytes_not_returned",
            ],
        )
    entries, capture_kind_counts = memento_entries_from_capture_scan(db, url)
    return memento_profiles.lookup_profile_from_entries(
        url,
        requested_datetime=requested_datetime,
        entries=entries,
        capture_kind_counts=capture_kind_counts,
        source="replay_memento_capture_lookup",
        index_source="capture_table_scan",
        limitations=[
            "compact_profile_only",
            "bounded_current_lookup_only",
            "capture_table_scan_fallback",
            "not_global_cdx_server",
            "not_archive_record_locator",
            "not_access_control_decision",
            "raw_url_not_returned",
            "payload_bytes_not_returned",
        ],
    )


def timegate_preview(
    db: Session,
    url: str,
    *,
    requested_datetime: datetime | None,
) -> dict[str, object] | None:
    indexed_entries = lookup_profile_entries_from_persisted_index(db, url)
    if indexed_entries:
        return memento_profiles.timegate_preview_from_entries(
            url,
            requested_datetime=requested_datetime,
            entries=indexed_entries,
            source="replay_urlkey_capture_index",
            index_source="persisted_urlkey_index",
            limitations=[
                "read_only_timegate_preview",
                "persisted_urlkey_index_metadata_only",
                "not_redirect_response",
                "not_global_cdx_server",
                "not_archive_record_locator",
                "not_access_control_decision",
                "raw_url_not_returned",
                "payload_bytes_not_returned",
            ],
        )
    entries = memento_entries_from_capture_scan(db, url)[0]
    return memento_profiles.timegate_preview_from_entries(
        url,
        requested_datetime=requested_datetime,
        entries=entries,
        source="replay_memento_capture_lookup",
        index_source="capture_table_scan",
        limitations=[
            "read_only_timegate_preview",
            "bounded_current_lookup_only",
            "capture_table_scan_fallback",
            "not_redirect_response",
            "not_global_cdx_server",
            "not_archive_record_locator",
            "not_access_control_decision",
            "raw_url_not_returned",
            "payload_bytes_not_returned",
        ],
    )


def temporal_coverage_profile(
    db: Session,
    url: str,
    *,
    stale_gap_days: int,
) -> dict[str, object]:
    indexed_entries = lookup_profile_entries_from_persisted_index(db, url)
    if indexed_entries:
        return memento_profiles.temporal_coverage_profile_from_entries(
            url,
            stale_gap_days=stale_gap_days,
            entries=indexed_entries,
            source="replay_urlkey_capture_index",
            index_source="persisted_urlkey_index",
            limitations=[
                "compact_profile_only",
                "persisted_urlkey_index_metadata_only",
                "not_global_cdx_server",
                "not_revisit_schedule",
                "not_archive_record_locator",
                "raw_url_not_returned",
                "payload_bytes_not_returned",
            ],
        )
    entries, capture_kind_counts = memento_entries_from_capture_scan(db, url)
    return memento_profiles.temporal_coverage_profile_from_entries(
        url,
        stale_gap_days=stale_gap_days,
        entries=entries,
        capture_kind_counts=capture_kind_counts,
        source="replay_memento_capture_lookup",
        index_source="capture_table_scan",
        limitations=[
            "compact_profile_only",
            "bounded_current_lookup_only",
            "capture_table_scan_fallback",
            "not_global_cdx_server",
            "not_revisit_schedule",
            "not_archive_record_locator",
            "raw_url_not_returned",
            "payload_bytes_not_returned",
        ],
    )


def indexed_timemap_records_for_url(
    db: Session,
    url: str,
    *,
    limit: int = 1000,
    after: tuple[str, str, int] | None = None,
) -> list[tuple[dict[str, object], object]]:
    try:
        indexed_entries = replay_urlkey_index_timemap_entries(db, url, limit=limit, after=after)
    except SQLAlchemyError:
        db.rollback()
        return []
    return [(entry.timemap_entry, entry.index_row) for entry in indexed_entries]


def indexed_timegate_memento_for_url(
    db: Session,
    url: str,
    *,
    requested_datetime: datetime | None,
) -> dict[str, object] | None:
    try:
        indexed_entry = replay_urlkey_index_nearest_entry(db, url, capture_datetime=requested_datetime)
    except SQLAlchemyError:
        db.rollback()
        return None
    if indexed_entry is None:
        return None
    return indexed_entry.timemap_entry


def lookup_profile_entries_from_persisted_index(db: Session, url: str) -> list[dict[str, object]]:
    return [entry for entry, _row in indexed_timemap_records_for_url(db, url)]


def memento_entries_from_capture_scan(db: Session, url: str) -> tuple[list[dict[str, object]], dict[str, int]]:
    entries: list[dict[str, object]] = []
    capture_kind_counts: dict[str, int] = {}
    for capture_kind, capture in capture_lookup.memento_captures_for_url(db, url):
        entry = memento_timemap_entry_for_capture(capture, capture_kind=capture_kind)
        if entry is None:
            continue
        entries.append(entry)
        capture_kind_counts[capture_kind] = capture_kind_counts.get(capture_kind, 0) + 1
    return entries, capture_kind_counts


__all__ = [
    "indexed_timegate_memento_for_url",
    "indexed_timemap_records_for_url",
    "lookup_profile",
    "lookup_profile_entries_from_persisted_index",
    "memento_entries_from_capture_scan",
    "temporal_coverage_profile",
    "timegate_memento",
    "timegate_preview",
    "timemap_page_records",
]
