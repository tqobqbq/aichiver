from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.db.models import CaptureSearchDocument, GetArtifact, GetCapture, PostCapture, Url
from webarchiver.storage.factory import build_artifact_storage

_SEARCH_ARTIFACT_PREVIEW_BYTES = 65536
_SEARCH_SNIPPET_CONTEXT_BEFORE = 60
_SEARCH_SNIPPET_CONTEXT_AFTER = 100
_FIELD_RANK_WEIGHTS = {
    "final_url": 100,
    "original_url": 90,
    "last_error_kind": 80,
    "status": 40,
    "http_status": 30,
    "last_http_status": 30,
    "response_body": 10,
    "document": 5,
}


def _value_text(value: object) -> str | None:
    if value is None:
        return None
    enum_value = getattr(value, "value", value)
    return str(enum_value)


def _url_rows_by_id(db: Session, rows: list[object]) -> dict[int, Url]:
    url_ids = {row.url_id for row in rows if getattr(row, "url_id", None) is not None}
    if not url_ids:
        return {}
    return {row.id: row for row in db.query(Url).filter(Url.id.in_(url_ids)).all()}


def _response_artifact_id(row: object, kind: str) -> int | None:
    field_name = "artifact_id" if kind == "get" else "response_artifact_id"
    artifact_id = getattr(row, field_name, None)
    return artifact_id if isinstance(artifact_id, int) else None


def _artifact_rows_by_id(db: Session, artifact_ids: set[int]) -> dict[int, GetArtifact]:
    if not artifact_ids:
        return {}
    return {row.id: row for row in db.query(GetArtifact).filter(GetArtifact.id.in_(artifact_ids)).all()}


def _artifact_texts_by_id(db: Session, rows_with_kind: list[tuple[object, str]]) -> dict[int, str]:
    artifact_ids = {
        artifact_id
        for row, kind in rows_with_kind
        if (artifact_id := _response_artifact_id(row, kind)) is not None
    }
    artifacts = _artifact_rows_by_id(db, artifact_ids)
    if not artifacts:
        return {}

    storage = build_artifact_storage()
    texts: dict[int, str] = {}
    for artifact_id, artifact in artifacts.items():
        try:
            raw = storage.get_bytes(artifact.storage_path)
        except FileNotFoundError:
            continue
        texts[artifact_id] = raw[:_SEARCH_ARTIFACT_PREVIEW_BYTES].decode("utf-8", errors="ignore")
    return texts


def _search_fields(
    *,
    row: object,
    url_row: Url | None,
    artifact_text: str | None,
) -> list[tuple[str, str]]:
    fields = [
        ("final_url", _value_text(row.final_url)),
        ("http_status", _value_text(row.http_status)),
        ("status", _value_text(row.status)),
        ("original_url", _value_text(url_row.original_url) if url_row else None),
        ("last_http_status", _value_text(url_row.last_http_status) if url_row else None),
        ("last_error_kind", _value_text(url_row.last_error_kind) if url_row else None),
        ("response_body", artifact_text),
    ]
    return [(name, value) for name, value in fields if value]


def _matched_fields(fields: list[tuple[str, str]], needle: str) -> list[tuple[str, str]]:
    if not needle:
        return []
    return [(name, value) for name, value in fields if needle in value.lower()]


def _rank_matched_fields(field_names: list[str]) -> int:
    return sum(_FIELD_RANK_WEIGHTS.get(name, 1) for name in dict.fromkeys(field_names))


def _result_sort_key(item: dict) -> tuple[int, str, int, str]:
    rank = item.get("rank", 0)
    capture_id = item.get("capture_id", -1)
    return (
        rank if isinstance(rank, int) else 0,
        str(item.get("captured_at") or ""),
        capture_id if isinstance(capture_id, int) else -1,
        str(item.get("capture_kind") or ""),
    )


def _sort_search_results(items: list[dict]) -> list[dict]:
    return sorted(items, key=_result_sort_key, reverse=True)


def _build_snippet(value: str | None, needle: str) -> str | None:
    if not value:
        return None
    if not needle:
        return value[: _SEARCH_SNIPPET_CONTEXT_BEFORE + _SEARCH_SNIPPET_CONTEXT_AFTER]
    index = value.lower().find(needle)
    if index < 0:
        return value[: _SEARCH_SNIPPET_CONTEXT_BEFORE + _SEARCH_SNIPPET_CONTEXT_AFTER]
    start = max(0, index - _SEARCH_SNIPPET_CONTEXT_BEFORE)
    end = min(len(value), index + len(needle) + _SEARCH_SNIPPET_CONTEXT_AFTER)
    snippet = value[start:end]
    if start > 0:
        snippet = f"...{snippet}"
    if end < len(value):
        snippet = f"{snippet}..."
    return snippet


def search_captures(db: Session, query_text: str) -> list[dict]:
    needle = query_text.lower().strip()
    indexed_results = _search_indexed_captures(db, needle)
    if indexed_results:
        return indexed_results
    get_rows = (
        db.query(GetCapture)
        .filter(GetCapture.is_deleted.is_(False))
        .order_by(GetCapture.finished_at.desc().nullslast())
        .limit(200)
        .all()
    )
    post_rows = (
        db.query(PostCapture)
        .filter(PostCapture.is_deleted.is_(False))
        .order_by(PostCapture.finished_at.desc().nullslast())
        .limit(200)
        .all()
    )
    rows_with_kind = [(item, "get") for item in get_rows] + [(item, "post") for item in post_rows]
    url_rows = _url_rows_by_id(db, [row for row, _kind in rows_with_kind])
    artifact_texts = _artifact_texts_by_id(db, rows_with_kind) if needle else {}
    items: list[dict] = []
    for row, kind in rows_with_kind:
        url_row = url_rows.get(row.url_id)
        artifact_id = _response_artifact_id(row, kind)
        fields = _search_fields(
            row=row,
            url_row=url_row,
            artifact_text=artifact_texts.get(artifact_id) if artifact_id is not None else None,
        )
        matches = _matched_fields(fields, needle)
        if needle and not matches:
            continue
        matched_field_names = [name for name, _value in matches]
        items.append(
            {
                "capture_id": row.id,
                "capture_kind": kind,
                "captured_at": row.finished_at.isoformat() if row.finished_at else None,
                "final_url": row.final_url,
                "http_status": row.http_status,
                "original_url": url_row.original_url if url_row else None,
                "last_http_status": url_row.last_http_status if url_row else None,
                "last_error_kind": url_row.last_error_kind if url_row else None,
                "matched_fields": matched_field_names,
                "rank": _rank_matched_fields(matched_field_names),
                "snippet": _build_snippet(matches[0][1], needle) if matches else None,
            }
        )
    return _sort_search_results(items)


def _search_indexed_captures(db: Session, needle: str) -> list[dict]:
    if not needle:
        return []
    rows = (
        db.query(CaptureSearchDocument)
        .filter(CaptureSearchDocument.document.ilike(f"%{needle}%"))
        .order_by(CaptureSearchDocument.captured_at.desc().nullslast())
        .limit(200)
        .all()
    )
    return _sort_search_results([_serialize_indexed_search_result(row, needle) for row in rows])


def _serialize_indexed_search_result(row: CaptureSearchDocument, needle: str) -> dict[str, object]:
    fields = row.indexed_fields_json if isinstance(row.indexed_fields_json, dict) else {}
    matches = _matched_fields([(str(name), str(value)) for name, value in fields.items()], needle)
    snippet_source = matches[0][1] if matches else row.document
    matched_field_names = [name for name, _value in matches] if matches else ["document"]
    return {
        "capture_id": row.capture_id,
        "capture_kind": row.capture_kind,
        "captured_at": row.captured_at.isoformat() if row.captured_at else None,
        "final_url": row.final_url,
        "http_status": row.http_status,
        "original_url": row.original_url,
        "last_http_status": fields.get("last_http_status"),
        "last_error_kind": fields.get("last_error_kind"),
        "matched_fields": matched_field_names,
        "rank": _rank_matched_fields(matched_field_names),
        "snippet": _build_snippet(snippet_source, needle),
        "search_source": "index",
    }
