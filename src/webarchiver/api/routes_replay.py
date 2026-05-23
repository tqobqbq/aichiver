from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import func, or_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import archive_service
from webarchiver.application.capture_manifest import build_capture_export_package
from webarchiver.db.models import ContentTypeCode, GetArtifact, GetCapture, PendingNetworkResponse, PostCapture
from webarchiver.shared_storage import pending_network_response_body
from webarchiver.replay.export import decide_replay_rewrite
from webarchiver.replay.memento import (
    cdxj_lookup_key_evidence,
    cdxj_timestamp,
    cdxj_urlkey,
    memento_headers_for_capture,
    memento_timemap_entry_for_capture,
    replay_urlkey_index_plan,
    timemap_link_relations,
)
from webarchiver.replay.urlkey_index import (
    replay_urlkey_index_coverage_profile,
    replay_urlkey_index_nearest_entry,
    replay_urlkey_index_timemap_entries,
)
from webarchiver.replay.rewriter import rewrite_replay_css, rewrite_replay_html
from webarchiver.storage.factory import build_artifact_storage

router = APIRouter(prefix="/api/replay", tags=["replay"])
service = archive_service


@router.get("/cdxj-lookup-key")
def replay_cdxj_lookup_key(
    url: str = Query(...),
    datetime_value: str = Query(..., alias="datetime"),
) -> dict[str, object]:
    try:
        parsed_datetime = datetime.fromisoformat(datetime_value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid cdxj lookup datetime") from exc
    return cdxj_lookup_key_evidence(url, capture_datetime=parsed_datetime)


@router.get("/urlkey-index-plan")
def replay_urlkey_index_capacity_plan(
    expected_url_count: int = 1_000_000_000,
    expected_capture_count: int = 100_000_000_000,
    average_index_record_bytes: int = 192,
    average_latest_pointer_bytes: int = 80,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return replay_urlkey_index_plan(
            expected_url_count=expected_url_count,
            expected_capture_count=expected_capture_count,
            average_index_record_bytes=average_index_record_bytes,
            average_latest_pointer_bytes=average_latest_pointer_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/urlkey-index-coverage-profile")
def replay_urlkey_index_coverage(limit: int = 100, db: Session = Depends(db_session)) -> dict[str, object]:
    return replay_urlkey_index_coverage_profile(db, limit=limit)


@router.get("/lookup-profile")
def replay_lookup_profile(
    url: str = Query(...),
    datetime_value: str | None = Query(default=None, alias="datetime"),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    requested_datetime = _parse_timegate_datetime(datetime_value)
    return _replay_lookup_profile(db, url, requested_datetime=requested_datetime)


@router.get("/temporal-coverage-profile")
def replay_temporal_coverage_profile(
    url: str = Query(...),
    stale_gap_days: int = 30,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    if stale_gap_days < 1 or stale_gap_days > 3650:
        raise HTTPException(status_code=400, detail="stale_gap_days must be between 1 and 3650")
    return _replay_temporal_coverage_profile(db, url, stale_gap_days=stale_gap_days)


@router.get("/timegate-preview")
def replay_timegate_preview(
    url: str = Query(...),
    datetime_value: str | None = Query(default=None, alias="datetime"),
    accept_datetime: str | None = Header(default=None, alias="Accept-Datetime"),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    requested_datetime = _parse_timegate_datetime(datetime_value or accept_datetime)
    return _replay_timegate_preview(db, url, requested_datetime=requested_datetime)


@router.get("/{capture_kind}/{capture_id}/readiness-profile")
def replay_readiness_profile(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    package = build_capture_export_package(db, capture_kind=capture_kind, capture_id=capture_id)
    capture = _capture_row(db, capture_kind=capture_kind, capture_id=capture_id)
    if package is None or capture is None:
        raise HTTPException(status_code=404, detail="capture not found")
    return _replay_readiness_profile(package, capture, capture_kind=capture_kind, capture_id=capture_id)


@router.get("/timemap", response_model=None)
def replay_timemap(
    url: str = Query(...),
    timemap_format: str | None = Query(default=None, alias="format"),
    limit: int = 1000,
    cursor: str | None = None,
    accept: str | None = Header(default=None, alias="Accept"),
    db: Session = Depends(db_session),
) -> object:
    selected_format = _resolve_timemap_format(timemap_format, accept)
    if selected_format not in {"json", "link", "cdxj", "ndjson"}:
        raise HTTPException(status_code=400, detail="unsupported timemap format")
    page_limit = _timemap_page_limit(limit)
    after = _decode_timemap_cursor(cursor)
    indexed_mementos = _indexed_timemap_records_for_url(db, url, limit=page_limit + 1, after=after)
    indexed_source_available = bool(indexed_mementos) or (
        after is not None and bool(_indexed_timemap_records_for_url(db, url, limit=1, after=None))
    )
    if indexed_source_available:
        page = indexed_mementos[:page_limit]
        mementos = [entry for entry, _row in page]
        cdxj_mementos = page
        has_more = len(indexed_mementos) > page_limit
        index_source = "replay_urlkey_capture_index"
    else:
        fallback_mementos = _fallback_timemap_records_for_url(db, url, limit=page_limit + 1, after=after)
        fallback_mementos.sort(key=lambda item: _timemap_entry_sort_key(item[0]))
        has_more = len(fallback_mementos) > page_limit
        cdxj_mementos = fallback_mementos[:page_limit]
        mementos = [entry for entry, _capture in cdxj_mementos]
        index_source = "capture_table_scan_fallback"
    mementos.sort(key=_timemap_entry_sort_key)
    cdxj_mementos.sort(key=lambda item: _timemap_entry_sort_key(item[0]))
    next_cursor = _timemap_next_cursor(mementos) if has_more else None
    if selected_format == "link":
        return Response(content=_timemap_link_format(url, mementos), media_type="application/link-format")
    if selected_format == "cdxj":
        return Response(content=_timemap_cdxj_format(url, cdxj_mementos), media_type="application/cdxj+plain")
    if selected_format == "ndjson":
        return Response(content=_timemap_ndjson_format(url, mementos), media_type="application/x-ndjson")
    if selected_format != "json":
        raise HTTPException(status_code=400, detail="unsupported timemap format")
    return {
        "original_url": url,
        "timemap_format": "application/json",
        "timegate_url": _timegate_url(url),
        "timemap_urls": _timemap_urls(url),
        "count": len(mementos),
        "page": {
            "limit": page_limit,
            "returned_count": len(mementos),
            "has_more": has_more,
            "next_cursor": next_cursor,
            "index_source": index_source,
            "cursor": cursor,
            "raw_url_persisted": False,
            "payload_bytes_returned": False,
            "limitations": [
                "bounded_timemap_page",
                "cursor_uses_urlkey_timestamp_capture_id",
                "not_full_timemap_when_has_more",
                "not_global_cdx_server",
                "not_access_control_decision",
                "raw_url_not_returned",
                "payload_bytes_not_returned",
            ],
        },
        "mementos": mementos,
    }


def _resolve_timemap_format(query_format: str | None, accept: str | None) -> str:
    if query_format is not None:
        normalized = query_format.strip().lower()
        return normalized or "json"
    selected: tuple[float, int, str] | None = None
    if accept:
        for index, media_range in enumerate(accept.split(",")):
            timemap_format = _timemap_format_for_media_range(media_range)
            if timemap_format is None:
                continue
            quality = _media_range_quality(media_range)
            if quality <= 0:
                continue
            candidate = (quality, -index, timemap_format)
            if selected is None or candidate > selected:
                selected = candidate
    if selected is not None:
        return selected[2]
    return "json"


def _timemap_format_for_media_range(media_range: str) -> str | None:
    media_type = media_range.split(";", 1)[0].strip().lower()
    if media_type == "application/link-format":
        return "link"
    if media_type == "application/cdxj+plain":
        return "cdxj"
    if media_type == "application/x-ndjson":
        return "ndjson"
    if media_type in {"application/json", "application/*", "*/*"}:
        return "json"
    return None


def _media_range_quality(media_range: str) -> float:
    for parameter in media_range.split(";")[1:]:
        key, separator, value = parameter.strip().partition("=")
        if separator and key.lower() == "q":
            try:
                return float(value)
            except ValueError:
                return 0.0
    return 1.0


@router.get("/timegate")
def replay_timegate(
    url: str = Query(...),
    datetime_value: str | None = Query(default=None, alias="datetime"),
    accept_datetime: str | None = Header(default=None, alias="Accept-Datetime"),
    db: Session = Depends(db_session),
) -> RedirectResponse:
    requested_datetime = _parse_timegate_datetime(datetime_value or accept_datetime)
    selected = _indexed_timegate_memento_for_url(db, url, requested_datetime=requested_datetime)
    if selected is None:
        indexed_mementos = _indexed_timemap_records_for_url(db, url)
        if indexed_mementos:
            mementos = [entry for entry, _row in indexed_mementos]
        else:
            mementos = []
            for capture_kind, capture in _memento_captures_for_url(db, url):
                entry = memento_timemap_entry_for_capture(capture, capture_kind=capture_kind)
                if entry is not None:
                    mementos.append(entry)
        selected = _select_timegate_memento(mementos, requested_datetime=requested_datetime)
    if selected is None:
        raise HTTPException(status_code=404, detail="memento not found")
    memento_url = selected.get("memento_url")
    memento_datetime = selected.get("datetime")
    if not isinstance(memento_url, str) or not isinstance(memento_datetime, str):
        raise HTTPException(status_code=404, detail="memento not found")
    response = RedirectResponse(url=memento_url, status_code=302)
    response.headers["Vary"] = "accept-datetime"
    response.headers["Link"] = _timegate_link_header(
        url,
        memento_url=memento_url,
        memento_datetime=memento_datetime,
    )
    return response


def _parse_timegate_datetime(value: str | None) -> datetime | None:
    if value is None or not value.strip():
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="invalid memento datetime") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _select_timegate_memento(
    entries: list[dict[str, object]],
    *,
    requested_datetime: datetime | None,
) -> dict[str, object] | None:
    dated_entries = []
    for entry in entries:
        parsed = _parse_memento_entry_datetime(entry)
        if parsed is not None:
            dated_entries.append((entry, parsed))
    if not dated_entries:
        return None
    if requested_datetime is None:
        return max(dated_entries, key=lambda item: (item[1], _memento_entry_sort_key(item[0])))[0]
    return min(
        dated_entries,
        key=lambda item: (
            abs((item[1] - requested_datetime).total_seconds()),
            item[1],
            _memento_entry_sort_key(item[0]),
        ),
    )[0]


def _parse_memento_entry_datetime(entry: dict[str, object]) -> datetime | None:
    value = entry.get("datetime")
    if not isinstance(value, str):
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _replay_lookup_profile(
    db: Session,
    url: str,
    *,
    requested_datetime: datetime | None,
) -> dict[str, object]:
    indexed_entries = _lookup_profile_entries_from_persisted_index(db, url)
    if indexed_entries:
        return _replay_lookup_profile_from_entries(
            url,
            requested_datetime=requested_datetime,
            entries=indexed_entries,
            source="replay_urlkey_capture_index",
            index_source="persisted_urlkey_index",
            limitations=[
                "compact_profile_only",
                "persisted_urlkey_index_metadata_only",
                "not_global_cdx_server",
                "not_warc_record_locator",
                "not_access_control_decision",
                "raw_url_not_returned",
                "payload_bytes_not_returned",
            ],
        )
    entries: list[dict[str, object]] = []
    capture_kind_counts: dict[str, int] = {}
    for capture_kind, capture in _memento_captures_for_url(db, url):
        entry = memento_timemap_entry_for_capture(capture, capture_kind=capture_kind)
        if entry is None:
            continue
        entries.append(entry)
        capture_kind_counts[capture_kind] = capture_kind_counts.get(capture_kind, 0) + 1
    return _replay_lookup_profile_from_entries(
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
            "not_warc_record_locator",
            "not_access_control_decision",
            "raw_url_not_returned",
            "payload_bytes_not_returned",
        ],
    )


def _lookup_profile_entries_from_persisted_index(db: Session, url: str) -> list[dict[str, object]]:
    return [entry for entry, _row in _indexed_timemap_records_for_url(db, url)]


def _replay_timegate_preview(
    db: Session,
    url: str,
    *,
    requested_datetime: datetime | None,
) -> dict[str, object]:
    indexed_entries = _lookup_profile_entries_from_persisted_index(db, url)
    if indexed_entries:
        return _replay_timegate_preview_from_entries(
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
                "not_warc_record_locator",
                "not_access_control_decision",
                "raw_url_not_returned",
                "payload_bytes_not_returned",
            ],
        )
    entries: list[dict[str, object]] = []
    for capture_kind, capture in _memento_captures_for_url(db, url):
        entry = memento_timemap_entry_for_capture(capture, capture_kind=capture_kind)
        if entry is not None:
            entries.append(entry)
    return _replay_timegate_preview_from_entries(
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
            "not_warc_record_locator",
            "not_access_control_decision",
            "raw_url_not_returned",
            "payload_bytes_not_returned",
        ],
    )


def _replay_timegate_preview_from_entries(
    url: str,
    *,
    requested_datetime: datetime | None,
    entries: list[dict[str, object]],
    source: str,
    index_source: str,
    limitations: list[str],
) -> dict[str, object]:
    urlkey = cdxj_urlkey(url)
    entries.sort(key=_memento_entry_sort_key)
    selected = _select_timegate_memento(entries, requested_datetime=requested_datetime)
    if selected is None:
        raise HTTPException(status_code=404, detail="memento not found")
    return {
        "profile": "memento-pywb-openwayback-inspired-replay-timegate-preview-v1",
        "source": source,
        "index_source": index_source,
        "lookup_scope": "urlkey_nearest_memento_preview",
        "urlkey": urlkey,
        "urlkey_hash_prefix": hashlib.sha256(urlkey.encode("utf-8")).hexdigest()[:16],
        "requested_timestamp": cdxj_timestamp(requested_datetime) if requested_datetime is not None else None,
        "capture_count": len(entries),
        "selected_memento": _lookup_profile_memento(selected, urlkey=urlkey),
        "selection_policy": "nearest_datetime",
        "redirect_status_if_executed": 302,
        "raw_url_persisted": False,
        "payload_bytes_returned": False,
        "execution_policy": {"redirect": False, "read_only": True},
        "limitations": limitations,
    }


def _indexed_timemap_records_for_url(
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


def _fallback_timemap_records_for_url(
    db: Session,
    url: str,
    *,
    limit: int,
    after: tuple[str, str, int] | None,
) -> list[tuple[dict[str, object], object]]:
    records: list[tuple[dict[str, object], object]] = []
    records.extend(_fallback_timemap_records_for_model(db, GetCapture, "get", url, limit=limit, after=after))
    records.extend(_fallback_timemap_records_for_model(db, PostCapture, "post", url, limit=limit, after=after))
    records.sort(key=lambda item: _timemap_entry_sort_key(item[0]))
    return records[:limit]


def _fallback_timemap_records_for_model(
    db: Session,
    model: type[GetCapture] | type[PostCapture],
    capture_kind: str,
    url: str,
    *,
    limit: int,
    after: tuple[str, str, int] | None,
) -> list[tuple[dict[str, object], object]]:
    capture_datetime = func.coalesce(model.finished_at, model.started_at)
    query = db.query(model).filter(
        model.final_url == url,
        model.is_deleted.is_(False),
        capture_datetime.is_not(None),
    )
    if after is not None:
        after_timestamp, after_capture_kind, after_capture_id = after
        after_datetime = _timemap_cursor_datetime(after_timestamp)
        same_timestamp = capture_datetime == after_datetime
        if capture_kind > after_capture_kind:
            query = query.filter(or_(capture_datetime > after_datetime, same_timestamp))
        elif capture_kind == after_capture_kind:
            query = query.filter(or_(capture_datetime > after_datetime, same_timestamp & (model.id > after_capture_id)))
        else:
            query = query.filter(capture_datetime > after_datetime)
    rows = query.order_by(capture_datetime.asc(), model.id.asc()).limit(limit).all()
    records: list[tuple[dict[str, object], object]] = []
    for capture in rows:
        entry = memento_timemap_entry_for_capture(capture, capture_kind=capture_kind)
        if entry is not None and _timemap_cursor_after(entry, after=after):
            records.append((entry, capture))
    return records


def _indexed_timegate_memento_for_url(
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


def _replay_lookup_profile_from_entries(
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
        capture_kind_counts = {}
        for entry in entries:
            capture_kind = entry.get("capture_kind")
            if isinstance(capture_kind, str):
                capture_kind_counts[capture_kind] = capture_kind_counts.get(capture_kind, 0) + 1
    entries.sort(key=_memento_entry_sort_key)
    dated_entries = [
        (entry, parsed)
        for entry in entries
        if (parsed := _parse_memento_entry_datetime(entry)) is not None
    ]
    nearest = _select_timegate_memento(entries, requested_datetime=requested_datetime)
    latest = max(dated_entries, key=lambda item: (item[1], _memento_entry_sort_key(item[0])))[0] if dated_entries else None
    return {
        "profile": "openwayback-outbackcdx-inspired-replay-lookup-profile-v1",
        "source": source,
        "index_source": index_source,
        "lookup_scope": "urlkey_timestamp",
        "urlkey": urlkey,
        "urlkey_hash_prefix": hashlib.sha256(urlkey.encode("utf-8")).hexdigest()[:16],
        "requested_timestamp": cdxj_timestamp(requested_datetime) if requested_datetime is not None else None,
        "capture_count": len(entries),
        "capture_kind_counts": dict(sorted(capture_kind_counts.items())),
        "datetime_range": _lookup_datetime_range(dated_entries),
        "nearest_memento": _lookup_profile_memento(nearest, urlkey=urlkey),
        "latest_memento": _lookup_profile_memento(latest, urlkey=urlkey),
        "formats": ["json", "link", "cdxj", "ndjson"],
        "raw_url_persisted": False,
        "payload_bytes_returned": False,
        "limitations": limitations,
    }


def _lookup_datetime_range(dated_entries: list[tuple[dict[str, object], datetime]]) -> dict[str, object]:
    if not dated_entries:
        return {"first": None, "latest": None}
    ordered = sorted(dated_entries, key=lambda item: (item[1], _memento_entry_sort_key(item[0])))
    return {
        "first": ordered[0][0].get("datetime"),
        "latest": ordered[-1][0].get("datetime"),
    }


def _lookup_profile_memento(entry: dict[str, object] | None, *, urlkey: str) -> dict[str, object] | None:
    if entry is None:
        return None
    timestamp = _cdxj_timestamp(entry)
    return {
        "capture_kind": entry.get("capture_kind"),
        "capture_id": entry.get("capture_id"),
        "datetime": entry.get("datetime"),
        "memento_url": entry.get("memento_url"),
        "lookup_key": f"{urlkey} {timestamp}" if timestamp is not None else None,
    }


def _replay_temporal_coverage_profile(
    db: Session,
    url: str,
    *,
    stale_gap_days: int,
) -> dict[str, object]:
    indexed_entries = _lookup_profile_entries_from_persisted_index(db, url)
    if indexed_entries:
        return _replay_temporal_coverage_profile_from_entries(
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
                "not_warc_record_locator",
                "raw_url_not_returned",
                "payload_bytes_not_returned",
            ],
        )
    entries: list[dict[str, object]] = []
    capture_kind_counts: dict[str, int] = {}
    for capture_kind, capture in _memento_captures_for_url(db, url):
        entry = memento_timemap_entry_for_capture(capture, capture_kind=capture_kind)
        if entry is None:
            continue
        entries.append(entry)
        capture_kind_counts[capture_kind] = capture_kind_counts.get(capture_kind, 0) + 1
    return _replay_temporal_coverage_profile_from_entries(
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
            "not_warc_record_locator",
            "raw_url_not_returned",
            "payload_bytes_not_returned",
        ],
    )


def _replay_temporal_coverage_profile_from_entries(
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
    display_urlkey = cdxj_urlkey(url.split("?", 1)[0])
    if capture_kind_counts is None:
        capture_kind_counts = {}
        for entry in entries:
            capture_kind = entry.get("capture_kind")
            if isinstance(capture_kind, str):
                capture_kind_counts[capture_kind] = capture_kind_counts.get(capture_kind, 0) + 1
    entries.sort(key=_memento_entry_sort_key)
    dated_entries = [
        (entry, parsed)
        for entry in entries
        if (parsed := _parse_memento_entry_datetime(entry)) is not None
    ]
    dated_entries.sort(key=lambda item: (item[1], _memento_entry_sort_key(item[0])))
    threshold_seconds = stale_gap_days * 86_400
    interval_profiles: list[dict[str, object]] = []
    gap_seconds_values: list[int] = []
    gap_bucket_counts: dict[str, int] = {}
    for (from_entry, from_datetime), (to_entry, to_datetime) in zip(dated_entries, dated_entries[1:]):
        gap_seconds = int((to_datetime - from_datetime).total_seconds())
        gap_seconds_values.append(gap_seconds)
        bucket = _temporal_gap_bucket(gap_seconds, stale_gap_threshold_seconds=threshold_seconds)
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
        "urlkey": display_urlkey,
        "urlkey_hash_prefix": hashlib.sha256(urlkey.encode("utf-8")).hexdigest()[:16],
        "capture_count": len(entries),
        "dated_capture_count": len(dated_entries),
        "capture_kind_counts": dict(sorted(capture_kind_counts.items())),
        "datetime_range": _lookup_datetime_range(dated_entries),
        "gap_summary": {
            "gap_count": len(gap_seconds_values),
            "max_gap_seconds": max(gap_seconds_values) if gap_seconds_values else 0,
            "average_gap_seconds": int(sum(gap_seconds_values) / len(gap_seconds_values)) if gap_seconds_values else 0,
            "stale_gap_threshold_seconds": threshold_seconds,
            "stale_gap_count": stale_gap_count,
            "gap_bucket_counts": dict(sorted(gap_bucket_counts.items())),
        },
        "coverage_status": _temporal_coverage_status(
            capture_count=len(entries),
            dated_capture_count=len(dated_entries),
            stale_gap_count=stale_gap_count,
        ),
        "interval_profiles": interval_profiles,
        "raw_url_persisted": False,
        "payload_bytes_returned": False,
        "limitations": limitations,
    }


def _temporal_gap_bucket(gap_seconds: int, *, stale_gap_threshold_seconds: int) -> str:
    if gap_seconds > stale_gap_threshold_seconds:
        return "over_threshold"
    if gap_seconds <= 86_400:
        return "0_1_days"
    if gap_seconds <= 7 * 86_400:
        return "1_7_days"
    if gap_seconds <= 30 * 86_400:
        return "7_30_days"
    return "30_days_plus"


def _temporal_coverage_status(*, capture_count: int, dated_capture_count: int, stale_gap_count: int) -> str:
    if capture_count == 0:
        return "no_mementos"
    if dated_capture_count == 0:
        return "no_dated_mementos"
    if stale_gap_count:
        return "stale_gaps_present"
    return "covered"


def _replay_readiness_profile(
    package: dict[str, object],
    capture: object,
    *,
    capture_kind: str,
    capture_id: int,
) -> dict[str, object]:
    original_url = getattr(capture, "final_url", None)
    replay_qa = package.get("replay_qa") if isinstance(package.get("replay_qa"), dict) else {}
    replay_interpretation = (
        package.get("replay_interpretation") if isinstance(package.get("replay_interpretation"), dict) else {}
    )
    portable_formats = package.get("portable_formats") if isinstance(package.get("portable_formats"), dict) else {}
    return {
        "profile": "replayweb-pywb-inspired-uri-m-replay-readiness-profile-v1",
        "source": "capture_export_package_and_memento_headers",
        "capture": {"kind": capture_kind, "id": capture_id},
        "original_url_hash_prefix": _optional_url_hash_prefix(original_url),
        "memento": _memento_readiness_summary(capture),
        "replay_ready": bool(package.get("replay_ready")),
        "replay_qa": {
            "status": _optional_str_value(replay_qa.get("status")),
            "failure_count": _list_count(replay_qa.get("failures")),
            "qa_version": _optional_str_value(replay_qa.get("qa_version")),
        },
        "rewrite_profile": _rewrite_readiness_summary(replay_interpretation),
        "dependency_profile": _dependency_readiness_summary(replay_interpretation),
        "portable_format_profile": _portable_format_readiness_summary(portable_formats),
        "limitations": [
            "compact_profile_only",
            "single_capture_only",
            "not_full_browser_replay",
            "not_full_wacz_schema_validation",
            "not_access_control_decision",
            "raw_url_not_returned",
            "artifact_paths_not_returned",
            "payload_bytes_not_returned",
        ],
    }


def _memento_readiness_summary(capture: object) -> dict[str, object]:
    headers = memento_headers_for_capture(capture)
    link_header = headers.get("Link", "")
    return {
        "status": "uri_m_headers_ready" if headers else "uri_m_headers_not_available",
        "memento_datetime_present": "Memento-Datetime" in headers,
        "link_relation_count": _link_relation_count(link_header),
        "timegate_relation_present": 'rel="timegate"' in link_header,
        "timemap_relation_count": link_header.count('rel="timemap"'),
    }


def _rewrite_readiness_summary(replay_interpretation: dict[str, object]) -> dict[str, object]:
    mode_counts: dict[str, int] = {}
    rewritable_artifact_count = 0
    pass_through_artifact_count = 0
    for entry in replay_interpretation.get("dependency_indexes", []):
        if not isinstance(entry, dict):
            continue
        index = entry.get("index")
        if not isinstance(index, dict):
            continue
        decision = index.get("rewrite_decision")
        if not isinstance(decision, dict):
            continue
        mode = _optional_str_value(decision.get("mode")) or "unknown"
        mode_counts[mode] = mode_counts.get(mode, 0) + 1
        if decision.get("should_rewrite") is True:
            rewritable_artifact_count += 1
        else:
            pass_through_artifact_count += 1
    return {
        "mode_counts": dict(sorted(mode_counts.items())),
        "rewritable_artifact_count": rewritable_artifact_count,
        "pass_through_artifact_count": pass_through_artifact_count,
    }


def _dependency_readiness_summary(replay_interpretation: dict[str, object]) -> dict[str, object]:
    dependency_qa = replay_interpretation.get("dependency_qa")
    qa = dependency_qa if isinstance(dependency_qa, dict) else {}
    missing_by_source = qa.get("missing_by_source")
    return {
        "dependency_index_count": _list_count(replay_interpretation.get("dependency_indexes")),
        "dependency_index_failure_count": _list_count(replay_interpretation.get("dependency_index_failures")),
        "checked_dependency_count": _int_value(qa.get("checked_dependency_count")),
        "archived_dependency_count": _int_value(qa.get("archived_dependency_count")),
        "missing_dependency_count": _int_value(qa.get("missing_dependency_count")),
        "missing_by_source": missing_by_source if isinstance(missing_by_source, list) else [],
    }


def _portable_format_readiness_summary(portable_formats: dict[str, object]) -> dict[str, object]:
    warc = portable_formats.get("warc")
    wacz = portable_formats.get("wacz")
    warc_dict = warc if isinstance(warc, dict) else {}
    wacz_dict = wacz if isinstance(wacz, dict) else {}
    component_status_counts: dict[str, int] = {}
    components = wacz_dict.get("component_descriptors")
    if isinstance(components, dict):
        for component in components.values():
            if not isinstance(component, dict):
                continue
            status = _optional_str_value(component.get("status")) or "unknown"
            component_status_counts[status] = component_status_counts.get(status, 0) + 1
    return {
        "warc_status": _optional_str_value(warc_dict.get("status")),
        "wacz_status": _optional_str_value(wacz_dict.get("status")),
        "wacz_component_status_counts": dict(sorted(component_status_counts.items())),
    }


def _optional_url_hash_prefix(value: object) -> str | None:
    text = _optional_str_value(value)
    if text is None:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _optional_str_value(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _list_count(value: object) -> int:
    return len(value) if isinstance(value, list) else 0


def _int_value(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


def _link_relation_count(link_header: str) -> int:
    if not link_header:
        return 0
    return link_header.count("rel=")


def _timegate_link_header(original_url: str, *, memento_url: str, memento_datetime: str) -> str:
    safe_original = _link_uri(original_url)
    links = [
        f'<{safe_original}>; rel="original"',
        *timemap_link_relations(safe_original),
        f'<{memento_url}>; rel="memento"; datetime="{memento_datetime}"',
    ]
    return ", ".join(links)


def _timemap_link_format(original_url: str, mementos: list[dict[str, object]]) -> str:
    safe_original = _link_uri(original_url)
    encoded_original = quote(safe_original, safe="")
    lines = [
        f'<{safe_original}>; rel="original"',
        f'</api/replay/timegate?url={encoded_original}>; rel="timegate"',
        f'</api/replay/timemap?url={encoded_original}&format=link>; rel="self"; type="application/link-format"',
    ]
    for entry in mementos:
        memento_url = entry.get("memento_url")
        memento_datetime = entry.get("datetime")
        if isinstance(memento_url, str) and isinstance(memento_datetime, str):
            lines.append(f'<{memento_url}>; rel="memento"; datetime="{memento_datetime}"')
    return "\n".join(lines)


def _timegate_url(original_url: str) -> str:
    safe_original = _link_uri(original_url)
    return f"/api/replay/timegate?url={quote(safe_original, safe='')}"


def _timemap_urls(original_url: str) -> dict[str, str]:
    safe_original = _link_uri(original_url)
    encoded_original = quote(safe_original, safe="")
    base = f"/api/replay/timemap?url={encoded_original}"
    return {
        "json": base,
        "link": f"{base}&format=link",
        "cdxj": f"{base}&format=cdxj",
        "ndjson": f"{base}&format=ndjson",
    }


def _timemap_page_limit(limit: int) -> int:
    if isinstance(limit, bool) or limit < 1 or limit > 5000:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 5000")
    return limit


def _decode_timemap_cursor(cursor: str | None) -> tuple[str, str, int] | None:
    if cursor is None or not cursor.strip():
        return None
    timestamp, separator, rest = cursor.strip().partition(":")
    if not separator:
        raise HTTPException(status_code=400, detail="invalid timemap cursor")
    capture_kind, separator, capture_id_text = rest.partition(":")
    if not separator:
        raise HTTPException(status_code=400, detail="invalid timemap cursor")
    if len(timestamp) != 14 or not timestamp.isdigit() or capture_kind not in {"get", "post"}:
        raise HTTPException(status_code=400, detail="invalid timemap cursor")
    try:
        capture_id = int(capture_id_text)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid timemap cursor") from exc
    if capture_id < 1:
        raise HTTPException(status_code=400, detail="invalid timemap cursor")
    return timestamp, capture_kind, capture_id


def _timemap_cursor_after(entry: dict[str, object], *, after: tuple[str, str, int] | None) -> bool:
    if after is None:
        return True
    value = _timemap_cursor_value(entry)
    return value is not None and value > after


def _timemap_entry_sort_key(entry: dict[str, object]) -> tuple[str, str, int]:
    value = _timemap_cursor_value(entry)
    if value is not None:
        return value
    timestamp = _cdxj_timestamp(entry) or ""
    capture_kind = entry.get("capture_kind")
    capture_id = entry.get("capture_id")
    return (
        timestamp,
        capture_kind if isinstance(capture_kind, str) else "",
        capture_id if isinstance(capture_id, int) else -1,
    )


def _timemap_next_cursor(mementos: list[dict[str, object]]) -> str | None:
    if not mementos:
        return None
    value = _timemap_cursor_value(mementos[-1])
    if value is None:
        return None
    timestamp, capture_kind, capture_id = value
    return f"{timestamp}:{capture_kind}:{capture_id}"


def _timemap_cursor_value(entry: dict[str, object]) -> tuple[str, str, int] | None:
    timestamp = _cdxj_timestamp(entry)
    capture_kind = entry.get("capture_kind")
    capture_id = entry.get("capture_id")
    if timestamp is None or not isinstance(capture_kind, str) or not isinstance(capture_id, int):
        return None
    return timestamp, capture_kind, capture_id


def _timemap_cursor_datetime(timestamp: str) -> datetime:
    return datetime.strptime(timestamp, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)


def _timemap_cdxj_format(original_url: str, mementos: list[tuple[dict[str, object], object]]) -> str:
    safe_original = _link_uri(original_url)
    urlkey = _cdxj_urlkey(safe_original)
    lines = []
    for entry, capture in mementos:
        timestamp = _cdxj_timestamp(entry)
        if timestamp is None:
            continue
        metadata = {
            "url": safe_original,
            "mime": _capture_mime(capture),
            "status": _capture_status(capture),
            "memento_url": entry.get("memento_url"),
            "capture_kind": entry.get("capture_kind"),
            "capture_id": entry.get("capture_id"),
        }
        lines.append(f"{urlkey} {timestamp} {json.dumps(metadata, separators=(',', ':'), ensure_ascii=True)}")
    return "\n".join(lines)


def _timemap_ndjson_format(original_url: str, mementos: list[dict[str, object]]) -> str:
    safe_original = _link_uri(original_url)
    lines = []
    for entry in mementos:
        item = {"original_url": safe_original, **entry}
        lines.append(json.dumps(item, separators=(",", ":"), ensure_ascii=True))
    return "\n".join(lines)


def _cdxj_timestamp(entry: dict[str, object]) -> str | None:
    parsed = _parse_memento_entry_datetime(entry)
    if parsed is None:
        return None
    return cdxj_timestamp(parsed)


def _cdxj_urlkey(url: str) -> str:
    return cdxj_urlkey(url)


def _capture_mime(capture: object) -> str:
    direct_mime = getattr(capture, "mime", None)
    if isinstance(direct_mime, str) and direct_mime.strip():
        return direct_mime.split(";", 1)[0].strip().lower() or "application/octet-stream"
    headers = getattr(capture, "response_headers_json", None)
    if isinstance(headers, dict):
        for key, value in headers.items():
            if isinstance(key, str) and key.lower() == "content-type" and isinstance(value, str):
                return value.split(";", 1)[0].strip().lower() or "application/octet-stream"
    return "application/octet-stream"


def _capture_status(capture: object) -> str:
    try:
        return str(int(getattr(capture, "http_status", 0) or 0))
    except (TypeError, ValueError):
        return "0"


def _link_uri(value: str) -> str:
    return value.strip().replace("\r", "").replace("\n", "").replace("<", "%3C").replace(">", "%3E")


def _memento_entry_sort_key(entry: dict[str, object]) -> tuple[object, int, int]:
    value = entry.get("datetime")
    capture_id = entry.get("capture_id")
    try:
        parsed = parsedate_to_datetime(value) if isinstance(value, str) else None
    except (TypeError, ValueError):
        parsed = None
    return (
        parsed or "",
        capture_id if isinstance(capture_id, int) else -1,
        0 if entry.get("capture_kind") == "get" else 1,
    )


@router.get("/{capture_kind}/{capture_id}/render", response_class=HTMLResponse)
def render_replay_capture(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> HTMLResponse:
    capture = _capture_row(db, capture_kind=capture_kind, capture_id=capture_id)
    if capture is None:
        raise HTTPException(status_code=404, detail="capture not found")
    html = service.render_capture(db, capture_kind=capture_kind, capture_id=capture_id)
    rewritten = rewrite_replay_html(
        html,
        base_url=getattr(capture, "final_url", None),
        capture_kind=capture_kind,
        capture_id=capture_id,
    )
    return HTMLResponse(content=rewritten, headers=memento_headers_for_capture(capture))


@router.get("/{capture_kind}/{capture_id}/resource")
def replay_resource(
    capture_kind: str,
    capture_id: int,
    url: str = Query(...),
    db: Session = Depends(db_session),
) -> Response:
    parent_capture = _capture_row(db, capture_kind=capture_kind, capture_id=capture_id)
    if parent_capture is None:
        raise HTTPException(status_code=404, detail="capture not found")
    capture = _response_capture_for_url(db, url, not_after=getattr(parent_capture, "finished_at", None))
    if capture is None:
        pending_response = _pending_response_for_parent_capture(
            db,
            url,
            source_capture_kind=capture_kind,
            source_capture_id=capture_id,
        )
        if pending_response is None:
            raise HTTPException(status_code=404, detail="replay resource not archived")
        return _pending_response_replay_response(
            pending_response,
            url=url,
            parent_capture_kind=capture_kind,
            parent_capture_id=capture_id,
        )
    artifact_id = _response_artifact_id(capture)
    artifact = _artifact_row(db, artifact_id)
    if artifact is None:
        raise HTTPException(status_code=404, detail="replay resource artifact missing")
    content = _read_artifact_bytes(artifact.storage_path)
    content_type = _resolve_content_type(db, capture=capture, artifact=artifact)
    decoded_text = content.decode("utf-8", errors="ignore")
    rewrite_decision = decide_replay_rewrite(content_type, decoded_text=decoded_text)
    if rewrite_decision.mode == "css":
        rewritten = rewrite_replay_css(
            decoded_text,
            base_url=getattr(capture, "final_url", None) or url,
            capture_kind=str(getattr(capture, "kind", "get")),
            capture_id=int(getattr(capture, "id")),
        )
        return Response(content=rewritten, media_type=content_type)
    if rewrite_decision.mode == "html":
        rewritten = rewrite_replay_html(
            decoded_text,
            base_url=getattr(capture, "final_url", None) or url,
            capture_kind=str(getattr(capture, "kind", "get")),
            capture_id=int(getattr(capture, "id")),
        )
        return HTMLResponse(content=rewritten)
    return Response(content=content, media_type=content_type or "application/octet-stream")


def _pending_response_for_parent_capture(
    db: Session,
    url: str,
    *,
    source_capture_kind: str,
    source_capture_id: int,
) -> PendingNetworkResponse | None:
    row = (
        db.query(PendingNetworkResponse)
        .filter(
            PendingNetworkResponse.url == url,
            PendingNetworkResponse.source_capture_kind == source_capture_kind,
            PendingNetworkResponse.source_capture_id == source_capture_id,
        )
        .order_by(PendingNetworkResponse.id.desc())
        .limit(1)
        .one_or_none()
    )
    if row is None:
        return None
    if getattr(row, "url", None) != url:
        return None
    if getattr(row, "source_capture_kind", None) != source_capture_kind:
        return None
    if getattr(row, "source_capture_id", None) != source_capture_id:
        return None
    return row


def _pending_response_replay_response(
    pending_response: PendingNetworkResponse,
    *,
    url: str,
    parent_capture_kind: str,
    parent_capture_id: int,
) -> Response:
    content = pending_network_response_body(pending_response)
    content_type = _pending_response_content_type(pending_response)
    decoded_text = content.decode("utf-8", errors="ignore")
    rewrite_decision = decide_replay_rewrite(content_type, decoded_text=decoded_text)
    if rewrite_decision.mode == "css":
        rewritten = rewrite_replay_css(
            decoded_text,
            base_url=url,
            capture_kind=parent_capture_kind,
            capture_id=parent_capture_id,
        )
        return Response(content=rewritten, media_type=content_type)
    if rewrite_decision.mode == "html":
        rewritten = rewrite_replay_html(
            decoded_text,
            base_url=url,
            capture_kind=parent_capture_kind,
            capture_id=parent_capture_id,
        )
        return HTMLResponse(content=rewritten)
    return Response(content=content, media_type=content_type or "application/octet-stream")


def _pending_response_content_type(pending_response: PendingNetworkResponse) -> str | None:
    content_type = getattr(pending_response, "content_type", None)
    if isinstance(content_type, str) and content_type.strip():
        return content_type.split(";", 1)[0].strip().lower()
    headers = getattr(pending_response, "headers_json", None)
    if isinstance(headers, dict):
        for key, value in headers.items():
            if isinstance(key, str) and key.lower() == "content-type" and isinstance(value, str):
                return value.split(";", 1)[0].strip().lower()
    return None


def _capture_row(db: Session, *, capture_kind: str, capture_id: int) -> object | None:
    if capture_kind == "get":
        return db.query(GetCapture).filter(GetCapture.id == capture_id, GetCapture.is_deleted.is_(False)).one_or_none()
    if capture_kind == "post":
        return db.query(PostCapture).filter(PostCapture.id == capture_id, PostCapture.is_deleted.is_(False)).one_or_none()
    return None


def _response_capture_for_url(db: Session, url: str, *, not_after: datetime | None = None) -> object | None:
    get_query = db.query(GetCapture).filter(GetCapture.final_url == url, GetCapture.is_deleted.is_(False))
    if not_after is not None:
        get_query = get_query.filter(GetCapture.finished_at <= not_after)
    get_capture = get_query.order_by(GetCapture.finished_at.desc().nullslast(), GetCapture.id.desc()).limit(1).one_or_none()
    post_query = db.query(PostCapture).filter(PostCapture.final_url == url, PostCapture.is_deleted.is_(False))
    if not_after is not None:
        post_query = post_query.filter(PostCapture.finished_at <= not_after)
    post_capture = post_query.order_by(PostCapture.finished_at.desc().nullslast(), PostCapture.id.desc()).limit(1).one_or_none()
    candidates = [(capture, kind) for capture, kind in ((get_capture, "get"), (post_capture, "post")) if capture is not None]
    if not candidates:
        return None
    capture, kind = max(candidates, key=lambda item: _capture_lookup_sort_key(item[0], item[1]))
    setattr(capture, "kind", kind)
    return capture


def _capture_lookup_sort_key(capture: object, capture_kind: str) -> tuple[int, str, int, int]:
    finished_at = getattr(capture, "finished_at", None)
    return (
        1 if hasattr(finished_at, "isoformat") else 0,
        finished_at.isoformat() if hasattr(finished_at, "isoformat") else "",
        int(getattr(capture, "id", 0) or 0),
        0 if capture_kind == "get" else 1,
    )


def _memento_captures_for_url(db: Session, url: str) -> list[tuple[str, object]]:
    get_captures = (
        db.query(GetCapture)
        .filter(GetCapture.final_url == url, GetCapture.is_deleted.is_(False))
        .order_by(GetCapture.id.asc())
        .all()
    )
    post_captures = (
        db.query(PostCapture)
        .filter(PostCapture.final_url == url, PostCapture.is_deleted.is_(False))
        .order_by(PostCapture.id.asc())
        .all()
    )
    return [("get", capture) for capture in get_captures] + [("post", capture) for capture in post_captures]


def _response_artifact_id(capture: object) -> int | None:
    if getattr(capture, "kind", "get") == "post":
        value = getattr(capture, "response_artifact_id", None)
    else:
        value = getattr(capture, "artifact_id", None)
    return value if isinstance(value, int) else None


def _artifact_row(db: Session, artifact_id: int | None) -> GetArtifact | None:
    if artifact_id is None:
        return None
    return db.query(GetArtifact).filter(GetArtifact.id == artifact_id, GetArtifact.is_deleted.is_(False)).one_or_none()


def _read_artifact_bytes(storage_key: str) -> bytes:
    return build_artifact_storage().get_bytes(storage_key)


def _resolve_content_type(db: Session, *, capture: object, artifact: object) -> str | None:
    for code_id in (getattr(artifact, "content_type_code", None), getattr(capture, "content_type_code", None)):
        if code_id is None:
            continue
        row = db.query(ContentTypeCode).filter(ContentTypeCode.id == code_id).one_or_none()
        if row is not None and getattr(row, "name", None):
            return str(row.name).split(";", 1)[0].strip().lower()
    headers = getattr(capture, "response_headers_json", None)
    if isinstance(headers, dict):
        for key, value in headers.items():
            if isinstance(key, str) and key.lower() == "content-type" and isinstance(value, str):
                return value.split(";", 1)[0].strip().lower()
    return None
