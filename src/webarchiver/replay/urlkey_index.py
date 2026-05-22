from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import format_datetime
from typing import Any

from sqlalchemy import or_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from webarchiver.db.models import GetArtifact, GetCapture, PostCapture, ReplayUrlkeyCaptureIndex
from webarchiver.replay.memento import cdxj_timestamp, cdxj_urlkey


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
        "mime": _capture_mime(capture),
        "digest": _artifact_digest(artifact),
    }


def upsert_replay_urlkey_capture_index(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
) -> ReplayUrlkeyCaptureIndex | None:
    nested = db.begin_nested()
    try:
        row = _upsert_replay_urlkey_capture_index(db, capture_kind=capture_kind, capture_id=capture_id)
        nested.commit()
    except SQLAlchemyError:
        nested.rollback()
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
    values = build_replay_urlkey_index_values(capture, capture_kind=capture_kind, artifact=artifact)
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


def _capture_row(db: Session, *, capture_kind: str, capture_id: int) -> object | None:
    if capture_kind == "get":
        return db.query(GetCapture).filter(GetCapture.id == capture_id, GetCapture.is_deleted.is_(False)).one_or_none()
    if capture_kind == "post":
        return db.query(PostCapture).filter(PostCapture.id == capture_id, PostCapture.is_deleted.is_(False)).one_or_none()
    return None


def _response_artifact_row(db: Session, *, capture: object, capture_kind: str) -> object | None:
    artifact_id = getattr(capture, "response_artifact_id" if capture_kind == "post" else "artifact_id", None)
    artifact_id = _positive_int(artifact_id)
    if artifact_id is None:
        return None
    return db.query(GetArtifact).filter(GetArtifact.id == artifact_id, GetArtifact.is_deleted.is_(False)).one_or_none()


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


def _capture_mime(capture: object) -> str | None:
    direct = _optional_str(getattr(capture, "mime", None))
    if direct is not None:
        return direct.split(";", 1)[0].strip().lower() or None
    headers = getattr(capture, "response_headers_json", None)
    if isinstance(headers, dict):
        for key, value in headers.items():
            if isinstance(key, str) and key.lower() == "content-type" and isinstance(value, str):
                return value.split(";", 1)[0].strip().lower() or None
    return None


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
    return digest if len(digest) == 64 else None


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
