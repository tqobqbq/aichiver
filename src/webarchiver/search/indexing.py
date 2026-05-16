from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from webarchiver.db.models import CaptureSearchDocument, GetArtifact, GetCapture, PostCapture, Url
from webarchiver.storage.factory import build_artifact_storage

_SEARCH_ARTIFACT_PREVIEW_BYTES = 65536


def build_search_document(*parts: str | None) -> str:
    return "\n".join(part.strip() for part in parts if part and part.strip())


def build_capture_search_document(
    *,
    capture_kind: str,
    capture_id: int,
    url_id: int | None,
    captured_at: datetime | None,
    final_url: str | None,
    original_url: str | None,
    http_status: int | None,
    fields: dict[str, object | None],
    readable_text: str | None = None,
    structured_fields: dict[str, object | None] | None = None,
    topics: dict[str, object | None] | None = None,
    script_version: str | None = None,
    content_hash: str | None = None,
) -> dict[str, object]:
    indexed_fields: dict[str, object] = {}
    _add_indexed_field(indexed_fields, "final_url", final_url)
    _add_indexed_field(indexed_fields, "original_url", original_url)
    _add_indexed_field(indexed_fields, "http_status", http_status)
    for name, value in fields.items():
        _add_indexed_field(indexed_fields, str(name), value)
    _add_indexed_field(indexed_fields, "readable_text", readable_text)
    _add_non_empty_mapping(indexed_fields, "structured_fields", structured_fields)
    _add_non_empty_mapping(indexed_fields, "topics", topics)
    _add_indexed_field(indexed_fields, "script_version", script_version)
    document = build_search_document(*_document_text_values(indexed_fields))
    return {
        "capture_kind": capture_kind,
        "capture_id": capture_id,
        "url_id": url_id,
        "captured_at": captured_at,
        "final_url": final_url,
        "original_url": original_url,
        "http_status": http_status,
        "document": document,
        "indexed_fields_json": indexed_fields,
        "content_hash": content_hash,
    }


def rebuild_capture_search_documents(
    db: Session,
    *,
    storage: object | None = None,
    limit: int = 500,
) -> dict[str, object]:
    storage = storage or build_artifact_storage()
    captures = _recent_capture_rows(db, limit=limit)
    url_rows = _url_rows_by_id(db, [row for row, _kind in captures])
    artifact_rows = _response_artifact_rows_by_id(db, captures)
    indexed_count = 0
    for row, kind in captures:
        url_row = url_rows.get(getattr(row, "url_id", None))
        artifact_id = _response_artifact_id(row, kind)
        artifact = artifact_rows.get(artifact_id) if artifact_id is not None else None
        artifact_text = _artifact_preview_text(storage, artifact) if artifact is not None else None
        payload = build_capture_search_document(
            capture_kind=kind,
            capture_id=row.id,
            url_id=getattr(row, "url_id", None),
            captured_at=getattr(row, "finished_at", None),
            final_url=getattr(row, "final_url", None),
            original_url=getattr(url_row, "original_url", None) if url_row is not None else None,
            http_status=getattr(row, "http_status", None),
            fields={
                "status": _text_value(getattr(row, "status", None)),
                "last_http_status": _text_value(getattr(url_row, "last_http_status", None))
                if url_row is not None
                else None,
                "last_error_kind": _text_value(getattr(url_row, "last_error_kind", None))
                if url_row is not None
                else None,
                "response_body": artifact_text,
            },
            content_hash=getattr(artifact, "content_hash", None) if artifact is not None else None,
        )
        _upsert_capture_search_document(db, payload)
        indexed_count += 1
    db.flush()
    return {"indexed_count": indexed_count, "limit": limit}


def _add_indexed_field(target: dict[str, object], name: str, value: object | None) -> None:
    text = _text_value(value)
    if text is None:
        return
    target[name] = value


def _add_non_empty_mapping(
    target: dict[str, object],
    name: str,
    value: dict[str, object | None] | None,
) -> None:
    if not value:
        return
    cleaned = {str(key): item for key, item in value.items() if _text_value(item) is not None}
    if cleaned:
        target[name] = cleaned


def _flatten_text_values(value: object) -> list[str]:
    if isinstance(value, dict):
        return [part for item in value.values() for part in _flatten_text_values(item)]
    text = _text_value(value)
    return [text] if text is not None else []


def _document_text_values(fields: dict[str, object]) -> list[str]:
    values: list[str] = []
    for name, value in fields.items():
        if name == "topics" and isinstance(value, dict):
            values.extend(str(topic) for topic in value)
            continue
        values.extend(_flatten_text_values(value))
    return values


def _text_value(value: object | None) -> str | None:
    if value is None:
        return None
    enum_value = getattr(value, "value", value)
    text = str(enum_value).strip()
    return text or None


def _recent_capture_rows(db: Session, *, limit: int) -> list[tuple[object, str]]:
    get_rows = (
        db.query(GetCapture)
        .filter(GetCapture.is_deleted.is_(False))
        .order_by(GetCapture.finished_at.desc().nullslast())
        .limit(limit)
        .all()
    )
    post_rows = (
        db.query(PostCapture)
        .filter(PostCapture.is_deleted.is_(False))
        .order_by(PostCapture.finished_at.desc().nullslast())
        .limit(limit)
        .all()
    )
    return [(row, "get") for row in get_rows] + [(row, "post") for row in post_rows]


def _url_rows_by_id(db: Session, rows: list[object]) -> dict[int, Url]:
    url_ids = {row.url_id for row in rows if getattr(row, "url_id", None) is not None}
    if not url_ids:
        return {}
    return {row.id: row for row in db.query(Url).filter(Url.id.in_(url_ids)).all()}


def _response_artifact_id(row: object, kind: str) -> int | None:
    field_name = "artifact_id" if kind == "get" else "response_artifact_id"
    artifact_id = getattr(row, field_name, None)
    return artifact_id if isinstance(artifact_id, int) else None


def _response_artifact_rows_by_id(db: Session, rows_with_kind: list[tuple[object, str]]) -> dict[int, GetArtifact]:
    artifact_ids = {
        artifact_id
        for row, kind in rows_with_kind
        if (artifact_id := _response_artifact_id(row, kind)) is not None
    }
    if not artifact_ids:
        return {}
    return {row.id: row for row in db.query(GetArtifact).filter(GetArtifact.id.in_(artifact_ids)).all()}


def _artifact_preview_text(storage: object, artifact: object) -> str | None:
    get_bytes = getattr(storage, "get_bytes", None)
    if not callable(get_bytes):
        raise RuntimeError(f"Artifact storage backend must implement get_bytes(): {type(storage).__name__}")
    try:
        raw = get_bytes(artifact.storage_path)
    except FileNotFoundError:
        return None
    return raw[:_SEARCH_ARTIFACT_PREVIEW_BYTES].decode("utf-8", errors="ignore")


def _upsert_capture_search_document(db: Session, payload: dict[str, object]) -> CaptureSearchDocument:
    row = (
        db.query(CaptureSearchDocument)
        .filter(
            CaptureSearchDocument.capture_kind == payload["capture_kind"],
            CaptureSearchDocument.capture_id == payload["capture_id"],
        )
        .one_or_none()
    )
    if row is None:
        row = CaptureSearchDocument()
        db.add(row)
    for key, value in payload.items():
        setattr(row, key, value)
    return row
