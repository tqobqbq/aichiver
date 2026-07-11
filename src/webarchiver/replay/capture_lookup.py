from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from webarchiver.db.models import ContentTypeCode, Artifact, GetCapture, PostCapture
from webarchiver.replay import memento_formats
from webarchiver.replay.memento import memento_timemap_entry_for_capture
from webarchiver.storage.factory import build_artifact_storage
from webarchiver.storage.shared import persisted_url_identity


def capture_row(db: Session, *, capture_kind: str, capture_id: int) -> object | None:
    if capture_kind == "get":
        return db.query(GetCapture).filter(GetCapture.id == capture_id, GetCapture.is_deleted.is_(False)).one_or_none()
    if capture_kind == "post":
        return db.query(PostCapture).filter(PostCapture.id == capture_id, PostCapture.is_deleted.is_(False)).one_or_none()
    return None


def response_capture_for_url(db: Session, url: str, *, not_after: datetime | None = None) -> object | None:
    """Return the newest replay-safe GET response for one HTTP(S) identity.

    POST responses are intentionally excluded: loading an ordinary page
    dependency must never substitute the result of a state-changing request.
    """

    target_identity = _http_url_identity(url)
    if target_identity is None:
        return None

    query = db.query(GetCapture).filter(
        GetCapture.final_url.is_not(None),
        GetCapture.is_deleted.is_(False),
    )
    if not_after is not None:
        query = query.filter(GetCapture.finished_at <= not_after)
    candidates = query.order_by(
        GetCapture.finished_at.desc().nullslast(),
        GetCapture.id.desc(),
    ).all()
    for capture in candidates:
        if _http_url_identity(getattr(capture, "final_url", None)) == target_identity:
            setattr(capture, "kind", "get")
            return capture
    return None


def _http_url_identity(value: object) -> tuple[str, str, str] | None:
    if not isinstance(value, str):
        return None
    try:
        return persisted_url_identity(value)
    except ValueError:
        return None


def capture_lookup_sort_key(capture: object, capture_kind: str) -> tuple[int, str, int, int]:
    finished_at = getattr(capture, "finished_at", None)
    return (
        1 if hasattr(finished_at, "isoformat") else 0,
        finished_at.isoformat() if hasattr(finished_at, "isoformat") else "",
        int(getattr(capture, "id", 0) or 0),
        0 if capture_kind == "get" else 1,
    )


def memento_captures_for_url(db: Session, url: str) -> list[tuple[str, object]]:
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


def fallback_timemap_records_for_url(
    db: Session,
    url: str,
    *,
    limit: int,
    after: tuple[str, str, int] | None,
) -> list[tuple[dict[str, object], object]]:
    records: list[tuple[dict[str, object], object]] = []
    records.extend(fallback_timemap_records_for_model(db, GetCapture, "get", url, limit=limit, after=after))
    records.extend(fallback_timemap_records_for_model(db, PostCapture, "post", url, limit=limit, after=after))
    records.sort(key=lambda item: memento_formats.timemap_entry_sort_key(item[0]))
    return records[:limit]


def fallback_timemap_records_for_model(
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
        after_datetime = memento_formats.timemap_cursor_datetime(after_timestamp)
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
        if entry is not None and memento_formats.timemap_cursor_after(entry, after=after):
            records.append((entry, capture))
    return records


def response_artifact_id(capture: object) -> int | None:
    if getattr(capture, "kind", "get") == "post":
        value = getattr(capture, "response_artifact_id", None)
    else:
        value = getattr(capture, "artifact_id", None)
    return value if isinstance(value, int) else None


def artifact_row(db: Session, artifact_id: int | None) -> Artifact | None:
    if artifact_id is None:
        return None
    return db.query(Artifact).filter(Artifact.id == artifact_id, Artifact.is_deleted.is_(False)).one_or_none()


def read_artifact_bytes(storage_key: str) -> bytes:
    return build_artifact_storage().get_bytes(storage_key)


def resolve_content_type(db: Session, *, capture: object, artifact: object) -> str | None:
    _ = artifact
    code_id = getattr(capture, "content_type_code", None)
    if code_id is not None:
        row = db.query(ContentTypeCode).filter(ContentTypeCode.id == code_id).one_or_none()
        if row is not None and getattr(row, "name", None):
            return str(row.name).strip().lower()
    return None


__all__ = [
    "artifact_row",
    "capture_lookup_sort_key",
    "capture_row",
    "fallback_timemap_records_for_model",
    "fallback_timemap_records_for_url",
    "memento_captures_for_url",
    "read_artifact_bytes",
    "resolve_content_type",
    "response_artifact_id",
    "response_capture_for_url",
]
