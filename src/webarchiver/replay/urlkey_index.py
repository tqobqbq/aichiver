from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import format_datetime
from typing import Any

from sqlalchemy import or_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from webarchiver.db.models import ContentTypeCode, Artifact, GetCapture, PostCapture, ReplayUrlkeyCaptureIndex
from webarchiver.replay.memento import cdxj_timestamp, cdxj_urlkey


REPLAY_URLKEY_INDEX_COVERAGE_PROFILE = "outbackcdx-pywb-inspired-replay-urlkey-index-coverage-profile-v1"


@dataclass(frozen=True)
class ReplayUrlkeyIndexTimemapEntry:
    timemap_entry: dict[str, object]
    index_row: ReplayUrlkeyCaptureIndex
    http_status: int | None
    mime: str | None
    digest: str | None


@dataclass(frozen=True)
class ReplayUrlkeyIndexNearestEntry:
    timemap_entry: dict[str, object]
    index_row: ReplayUrlkeyCaptureIndex
    http_status: int | None
    mime: str | None
    digest: str | None
    distance_seconds: int | None
    lookup_evidence: dict[str, object]


def build_replay_urlkey_index_values(
    capture: object,
    *,
    capture_kind: str,
    artifact: object | None = None,
    content_type: str | None = None,
) -> dict[str, object] | None:
    capture_id = _positive_int(getattr(capture, "id", None))
    final_url = getattr(capture, "final_url", None)
    capture_datetime = _capture_datetime(capture)
    if capture_id is None or not isinstance(final_url, str) or not final_url.strip() or capture_datetime is None:
        return None
    urlkey = cdxj_urlkey(final_url.strip())
    return {
        "urlkey_hash_prefix": hashlib.sha256(urlkey.encode("utf-8")).hexdigest()[:16],
        "urlkey": urlkey,
        "timestamp": cdxj_timestamp(capture_datetime),
        "capture_datetime": capture_datetime,
        "capture_kind": str(capture_kind),
        "capture_id": capture_id,
        "url_id": _positive_int(getattr(capture, "url_id", None)),
        "http_status": _http_status(capture),
        "mime": _capture_mime(capture, content_type=content_type),
        "digest": _artifact_digest(artifact),
    }


def upsert_replay_urlkey_capture_index(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
    commit: bool = True,
    raise_on_error: bool | None = None,
) -> ReplayUrlkeyCaptureIndex | None:
    """Index one capture, optionally joining the caller's transaction.

    Legacy callers invoke this after the capture's own commit and retain the
    default commit-on-index behavior. The storage primitive passes
    ``commit=False`` so capture and replay identity are persisted atomically.

    The atomic ``commit=False`` storage path raises database errors so its
    outer capture transaction can roll back. Legacy post-commit callers keep
    best-effort behavior by default; pass ``raise_on_error=True`` when the
    caller wants strict propagation.
    """

    if raise_on_error is None:
        raise_on_error = not commit

    nested = db.begin_nested()
    try:
        row = _upsert_replay_urlkey_capture_index(db, capture_kind=capture_kind, capture_id=capture_id)
        nested.commit()
    except SQLAlchemyError:
        nested.rollback()
        if raise_on_error:
            raise
        return None
    if commit:
        try:
            db.commit()
        except SQLAlchemyError:
            db.rollback()
            if raise_on_error:
                raise
            return None
    return row


def _upsert_replay_urlkey_capture_index(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
) -> ReplayUrlkeyCaptureIndex | None:
    capture = _capture_row(db, capture_kind=capture_kind, capture_id=capture_id)
    if capture is None:
        return None
    artifact = _response_artifact_row(db, capture=capture, capture_kind=capture_kind)
    values = build_replay_urlkey_index_values(
        capture,
        capture_kind=capture_kind,
        artifact=artifact,
        content_type=_lookup_content_type_name(db, getattr(capture, "content_type_code", None)),
    )
    if values is None:
        return None
    row = (
        db.query(ReplayUrlkeyCaptureIndex)
        .filter(
            ReplayUrlkeyCaptureIndex.capture_kind == str(capture_kind),
            ReplayUrlkeyCaptureIndex.capture_id == int(capture_id),
        )
        .one_or_none()
    )
    if row is None:
        row = ReplayUrlkeyCaptureIndex(**values)
        db.add(row)
    else:
        for key, value in values.items():
            setattr(row, key, value)
    db.flush()
    return row


def replay_urlkey_index_timemap_entries(
    db: Session,
    url: str,
    *,
    limit: int = 1000,
    after: tuple[str, str, int] | None = None,
) -> list[ReplayUrlkeyIndexTimemapEntry]:
    urlkey = cdxj_urlkey(url)
    urlkey_hash_prefix = hashlib.sha256(urlkey.encode("utf-8")).hexdigest()[:16]
    query = db.query(ReplayUrlkeyCaptureIndex).filter(
        ReplayUrlkeyCaptureIndex.urlkey_hash_prefix == urlkey_hash_prefix,
        ReplayUrlkeyCaptureIndex.urlkey == urlkey,
    )
    if after is not None:
        after_timestamp, after_capture_kind, after_capture_id = after
        query = query.filter(
            or_(
                ReplayUrlkeyCaptureIndex.timestamp > after_timestamp,
                (
                    (ReplayUrlkeyCaptureIndex.timestamp == after_timestamp)
                    & (ReplayUrlkeyCaptureIndex.capture_kind > after_capture_kind)
                ),
                (
                    (ReplayUrlkeyCaptureIndex.timestamp == after_timestamp)
                    & (ReplayUrlkeyCaptureIndex.capture_kind == after_capture_kind)
                    & (ReplayUrlkeyCaptureIndex.capture_id > after_capture_id)
                ),
            )
        )
    rows = (
        query.order_by(
            ReplayUrlkeyCaptureIndex.timestamp.asc(),
            ReplayUrlkeyCaptureIndex.capture_kind.asc(),
            ReplayUrlkeyCaptureIndex.capture_id.asc(),
        )
        .limit(limit)
        .all()
    )
    entries: list[ReplayUrlkeyIndexTimemapEntry] = []
    for row in rows:
        capture_datetime = _datetime_or_none(getattr(row, "capture_datetime", None))
        capture_kind = getattr(row, "capture_kind", None)
        capture_id = _positive_int(getattr(row, "capture_id", None))
        if capture_datetime is None or not isinstance(capture_kind, str) or capture_id is None:
            continue
        entries.append(
            ReplayUrlkeyIndexTimemapEntry(
                timemap_entry={
                    "capture_kind": capture_kind,
                    "capture_id": capture_id,
                    "datetime": format_datetime(capture_datetime.astimezone(timezone.utc), usegmt=True),
                    "memento_url": f"/api/replay/{capture_kind}/{capture_id}/render",
                },
                index_row=row,
                http_status=_http_status(row),
                mime=_optional_str(getattr(row, "mime", None)),
                digest=_optional_str(getattr(row, "digest", None)),
            )
        )
    return entries


def replay_urlkey_index_nearest_entry(
    db: Session,
    url: str,
    *,
    capture_datetime: datetime | None = None,
) -> ReplayUrlkeyIndexNearestEntry | None:
    urlkey = cdxj_urlkey(url)
    urlkey_hash_prefix = hashlib.sha256(urlkey.encode("utf-8")).hexdigest()[:16]
    requested_datetime = _datetime_or_none(capture_datetime)
    requested_timestamp = cdxj_timestamp(requested_datetime) if requested_datetime is not None else None
    base_query = db.query(ReplayUrlkeyCaptureIndex).filter(
        ReplayUrlkeyCaptureIndex.urlkey_hash_prefix == urlkey_hash_prefix,
        ReplayUrlkeyCaptureIndex.urlkey == urlkey,
    )
    candidates: list[tuple[str, ReplayUrlkeyCaptureIndex]] = []
    if requested_timestamp is None:
        latest = (
            base_query.order_by(
                ReplayUrlkeyCaptureIndex.timestamp.desc(),
                ReplayUrlkeyCaptureIndex.capture_kind.asc(),
                ReplayUrlkeyCaptureIndex.capture_id.asc(),
            )
            .limit(1)
            .one_or_none()
        )
        if latest is not None:
            candidates.append(("latest", latest))
    else:
        before = (
            base_query.filter(ReplayUrlkeyCaptureIndex.timestamp <= requested_timestamp)
            .order_by(
                ReplayUrlkeyCaptureIndex.timestamp.desc(),
                ReplayUrlkeyCaptureIndex.capture_kind.asc(),
                ReplayUrlkeyCaptureIndex.capture_id.asc(),
            )
            .limit(1)
            .one_or_none()
        )
        after = (
            base_query.filter(ReplayUrlkeyCaptureIndex.timestamp > requested_timestamp)
            .order_by(
                ReplayUrlkeyCaptureIndex.timestamp.asc(),
                ReplayUrlkeyCaptureIndex.capture_kind.asc(),
                ReplayUrlkeyCaptureIndex.capture_id.asc(),
            )
            .limit(1)
            .one_or_none()
        )
        if before is not None:
            candidates.append(("before", before))
        if after is not None:
            candidates.append(("after", after))
    ranked: list[tuple[tuple[float, int, str, str, int], str, ReplayUrlkeyCaptureIndex, int | None]] = []
    for side, row in candidates:
        row_datetime = _datetime_or_none(getattr(row, "capture_datetime", None))
        capture_kind = getattr(row, "capture_kind", None)
        capture_id = _positive_int(getattr(row, "capture_id", None))
        timestamp = _optional_str(getattr(row, "timestamp", None))
        if row_datetime is None or not isinstance(capture_kind, str) or capture_id is None or timestamp is None:
            continue
        distance_seconds: int | None = None
        if requested_datetime is not None:
            distance_seconds = int(abs((row_datetime - requested_datetime).total_seconds()))
        side_rank = 0 if side in {"before", "latest"} else 1
        distance_rank = float(distance_seconds) if distance_seconds is not None else 0.0
        ranked.append(((distance_rank, side_rank, timestamp, capture_kind, capture_id), side, row, distance_seconds))
    if not ranked:
        return None
    _rank, selected_side, selected, distance_seconds = min(ranked, key=lambda item: item[0])
    return _nearest_entry_from_row(
        selected,
        urlkey=urlkey,
        urlkey_hash_prefix=urlkey_hash_prefix,
        requested_timestamp=requested_timestamp,
        selected_side=selected_side,
        distance_seconds=distance_seconds,
    )


def replay_urlkey_index_coverage_profile(db: Session, *, limit: int = 100) -> dict[str, object]:
    sample_limit = min(max(int(limit), 1), 500)
    sampled_captures = _recent_indexable_captures(db, limit=sample_limit + 1)
    capture_sample = sampled_captures[:sample_limit]
    capture_profiles: list[dict[str, object]] = []
    coverage_status_counts: dict[str, int] = {}
    capture_kind_counts: dict[str, int] = {}
    latest_capture_datetime: datetime | None = None

    for capture_kind, capture in capture_sample:
        expected = build_replay_urlkey_index_values(capture, capture_kind=capture_kind)
        if expected is None:
            continue
        capture_datetime = _datetime_or_none(expected.get("capture_datetime"))
        if capture_datetime is not None and (
            latest_capture_datetime is None or capture_datetime > latest_capture_datetime
        ):
            latest_capture_datetime = capture_datetime
        capture_kind_counts[capture_kind] = capture_kind_counts.get(capture_kind, 0) + 1
        row = (
            db.query(ReplayUrlkeyCaptureIndex)
            .filter(
                ReplayUrlkeyCaptureIndex.capture_kind == capture_kind,
                ReplayUrlkeyCaptureIndex.capture_id == int(expected["capture_id"]),
            )
            .one_or_none()
        )
        mismatches = _replay_urlkey_index_mismatches(row, expected)
        if row is None:
            coverage_status = "missing_index_row"
        elif mismatches:
            coverage_status = "stale_index_metadata"
        else:
            coverage_status = "indexed_current"
        coverage_status_counts[coverage_status] = coverage_status_counts.get(coverage_status, 0) + 1
        capture_profiles.append(
            {
                "capture_kind": capture_kind,
                "capture_id": int(expected["capture_id"]),
                "urlkey_hash_prefix": expected["urlkey_hash_prefix"],
                "timestamp": expected["timestamp"],
                "capture_datetime": capture_datetime.isoformat() if capture_datetime is not None else None,
                "index_row_present": row is not None,
                "coverage_status": coverage_status,
                "metadata_mismatches": mismatches,
            }
        )

    recent_index_rows = _recent_replay_urlkey_index_rows(db, limit=sample_limit + 1)
    index_sample = recent_index_rows[:sample_limit]
    latest_index_datetime = _latest_replay_index_datetime(index_sample)
    sampled_capture_count = len(capture_profiles)
    indexed_current_count = coverage_status_counts.get("indexed_current", 0)
    missing_index_count = coverage_status_counts.get("missing_index_row", 0)
    stale_index_count = coverage_status_counts.get("stale_index_metadata", 0)
    if sampled_capture_count == 0:
        readiness_status = "no_indexable_captures"
    elif missing_index_count or stale_index_count:
        readiness_status = "coverage_gaps_present"
    else:
        readiness_status = "covered"
    return {
        "profile": REPLAY_URLKEY_INDEX_COVERAGE_PROFILE,
        "source": "recent_captures_and_replay_urlkey_capture_index",
        "sample_limit": sample_limit,
        "sampled_capture_count": sampled_capture_count,
        "capture_sample_truncated": len(sampled_captures) > sample_limit,
        "recent_index_row_count": len(index_sample),
        "recent_index_sample_truncated": len(recent_index_rows) > sample_limit,
        "coverage_status": readiness_status,
        "coverage_status_counts": dict(sorted(coverage_status_counts.items())),
        "capture_kind_counts": dict(sorted(capture_kind_counts.items())),
        "coverage_rates": {
            "indexed_current_rate": _safe_ratio(indexed_current_count, sampled_capture_count),
            "missing_index_rate": _safe_ratio(missing_index_count, sampled_capture_count),
            "stale_index_metadata_rate": _safe_ratio(stale_index_count, sampled_capture_count),
        },
        "freshness": {
            "latest_sampled_capture_datetime": latest_capture_datetime.isoformat()
            if latest_capture_datetime is not None
            else None,
            "latest_indexed_capture_datetime": latest_index_datetime.isoformat()
            if latest_index_datetime is not None
            else None,
            "index_lag_seconds": _datetime_lag_seconds(latest_capture_datetime, latest_index_datetime),
        },
        "capture_profiles": capture_profiles,
        "limitations": [
            "read_only_coverage_profile",
            "bounded_recent_capture_sample",
            "bounded_recent_index_sample",
            "not_full_index_scan",
            "not_index_repair_job",
            "not_global_cdx_server",
            "not_archive_record_locator",
            "not_payload_validation",
            "raw_url_not_returned",
            "artifact_paths_not_returned",
            "payload_bytes_not_returned",
        ],
    }


def _capture_row(db: Session, *, capture_kind: str, capture_id: int) -> object | None:
    if capture_kind == "get":
        return db.query(GetCapture).filter(GetCapture.id == capture_id, GetCapture.is_deleted.is_(False)).one_or_none()
    if capture_kind == "post":
        return db.query(PostCapture).filter(PostCapture.id == capture_id, PostCapture.is_deleted.is_(False)).one_or_none()
    return None


def _recent_indexable_captures(db: Session, *, limit: int) -> list[tuple[str, object]]:
    rows: list[tuple[str, object]] = []
    for capture_kind, model in (("get", GetCapture), ("post", PostCapture)):
        query = db.query(model).filter(
            model.final_url.is_not(None),
            model.is_deleted.is_(False),
            or_(model.finished_at.is_not(None), model.started_at.is_not(None)),
        )
        captures = query.order_by(model.finished_at.desc(), model.started_at.desc(), model.id.desc()).limit(limit).all()
        rows.extend((capture_kind, capture) for capture in captures)
    rows.sort(
        key=lambda item: (
            _capture_datetime(item[1]) or datetime.min.replace(tzinfo=timezone.utc),
            _positive_int(getattr(item[1], "id", None)) or 0,
        ),
        reverse=True,
    )
    return rows[:limit]


def _recent_replay_urlkey_index_rows(db: Session, *, limit: int) -> list[ReplayUrlkeyCaptureIndex]:
    return (
        db.query(ReplayUrlkeyCaptureIndex)
        .order_by(
            ReplayUrlkeyCaptureIndex.capture_datetime.desc(),
            ReplayUrlkeyCaptureIndex.capture_kind.asc(),
            ReplayUrlkeyCaptureIndex.capture_id.desc(),
        )
        .limit(limit)
        .all()
    )


def _replay_urlkey_index_mismatches(row: object | None, expected: dict[str, object]) -> list[str]:
    if row is None:
        return []
    mismatches: list[str] = []
    for field in ("urlkey_hash_prefix", "urlkey", "timestamp", "capture_kind", "capture_id", "url_id", "http_status", "mime"):
        if getattr(row, field, None) != expected.get(field):
            mismatches.append(field)
    if expected.get("digest") is not None and getattr(row, "digest", None) != expected.get("digest"):
        mismatches.append("digest")
    row_datetime = _datetime_or_none(getattr(row, "capture_datetime", None))
    expected_datetime = _datetime_or_none(expected.get("capture_datetime"))
    if row_datetime != expected_datetime:
        mismatches.append("capture_datetime")
    return sorted(mismatches)


def _latest_replay_index_datetime(rows: list[object]) -> datetime | None:
    values = [_datetime_or_none(getattr(row, "capture_datetime", None)) for row in rows]
    dated = [value for value in values if value is not None]
    return max(dated) if dated else None


def _datetime_lag_seconds(latest_capture: datetime | None, latest_index: datetime | None) -> int | None:
    if latest_capture is None or latest_index is None:
        return None
    return max(0, int((latest_capture - latest_index).total_seconds()))


def _safe_ratio(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 4) if denominator else 0.0


def _response_artifact_row(db: Session, *, capture: object, capture_kind: str) -> object | None:
    artifact_id = getattr(capture, "response_artifact_id" if capture_kind == "post" else "artifact_id", None)
    artifact_id = _positive_int(artifact_id)
    if artifact_id is None:
        return None
    return db.query(Artifact).filter(Artifact.id == artifact_id, Artifact.is_deleted.is_(False)).one_or_none()


def _capture_datetime(capture: object) -> datetime | None:
    return _datetime_or_none(getattr(capture, "finished_at", None) or getattr(capture, "started_at", None))


def _nearest_entry_from_row(
    row: ReplayUrlkeyCaptureIndex,
    *,
    urlkey: str,
    urlkey_hash_prefix: str,
    requested_timestamp: str | None,
    selected_side: str,
    distance_seconds: int | None,
) -> ReplayUrlkeyIndexNearestEntry | None:
    capture_datetime = _datetime_or_none(getattr(row, "capture_datetime", None))
    capture_kind = getattr(row, "capture_kind", None)
    capture_id = _positive_int(getattr(row, "capture_id", None))
    if capture_datetime is None or not isinstance(capture_kind, str) or capture_id is None:
        return None
    timestamp = _optional_str(getattr(row, "timestamp", None)) or cdxj_timestamp(capture_datetime)
    timemap_entry = {
        "capture_kind": capture_kind,
        "capture_id": capture_id,
        "datetime": format_datetime(capture_datetime.astimezone(timezone.utc), usegmt=True),
        "memento_url": f"/api/replay/{capture_kind}/{capture_id}/render",
    }
    return ReplayUrlkeyIndexNearestEntry(
        timemap_entry=timemap_entry,
        index_row=row,
        http_status=_http_status(row),
        mime=_optional_str(getattr(row, "mime", None)),
        digest=_optional_str(getattr(row, "digest", None)),
        distance_seconds=distance_seconds,
        lookup_evidence={
            "profile": "outbackcdx-inspired-urlkey-nearest-lookup-v1",
            "lookup_scope": "urlkey_timestamp_nearest",
            "urlkey": urlkey,
            "urlkey_hash_prefix": urlkey_hash_prefix,
            "requested_timestamp": requested_timestamp,
            "selected_timestamp": timestamp,
            "selected_side": selected_side,
            "distance_seconds": distance_seconds,
            "raw_url_returned": False,
        },
    )


def _datetime_or_none(value: object) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _capture_mime(capture: object, *, content_type: str | None = None) -> str | None:
    direct = _optional_str(getattr(capture, "mime", None))
    if direct is not None:
        return direct.split(";", 1)[0].strip().lower() or None
    if isinstance(content_type, str):
        return content_type.split(";", 1)[0].strip().lower() or None
    headers = getattr(capture, "response_headers_json", None)
    if isinstance(headers, dict):
        for key, value in headers.items():
            if isinstance(key, str) and key.lower() == "content-type" and isinstance(value, str):
                return value.split(";", 1)[0].strip().lower() or None
    return None


def _lookup_content_type_name(db: Session, code_id: int | None) -> str | None:
    code_id = _positive_int(code_id)
    if code_id is None:
        return None
    row = db.query(ContentTypeCode).filter(ContentTypeCode.id == code_id).one_or_none()
    name = getattr(row, "name", None) if row is not None else None
    return name if isinstance(name, str) and name.strip() else None


def _http_status(capture: object) -> int | None:
    value = getattr(capture, "http_status", None)
    if isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _artifact_digest(artifact: object | None) -> str | None:
    digest = _optional_str(getattr(artifact, "content_hash", None))
    if digest is None:
        return None
    return digest if len(digest) in {32, 64} else None


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _optional_str(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None
