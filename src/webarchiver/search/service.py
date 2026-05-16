from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.db.models import CaptureSearchDocument, GetArtifact, GetCapture, PostCapture, Url
from webarchiver.search.query import SearchFilters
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
    "structured_fields.title": 70,
    "structured_fields": 50,
    "readable_text": 20,
    "topics": 15,
    "script_version": 5,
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


def _rank_diagnostics(field_names: list[str], *, topic_score: float = 0.0) -> dict[str, object]:
    matched_fields = [
        {"field": name, "weight": _FIELD_RANK_WEIGHTS.get(name, 1)}
        for name in dict.fromkeys(field_names)
    ]
    field_score = sum(item["weight"] for item in matched_fields)
    topic_bonus = int(topic_score * 100)
    return {
        "matched_fields": matched_fields,
        "field_score": field_score,
        "topic_bonus": topic_bonus,
        "total_rank": field_score + topic_bonus,
    }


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


def _deduplicate_by_content_hash(items: list[dict]) -> list[dict]:
    seen: dict[str, dict] = {}
    deduplicated: list[dict] = []
    for item in items:
        content_hash = item.get("content_hash")
        if isinstance(content_hash, str) and content_hash:
            kept = seen.get(content_hash)
            if kept is not None:
                dropped = {
                    "capture_id": item.get("capture_id"),
                    "capture_kind": item.get("capture_kind"),
                    "rank": item.get("rank"),
                }
                deduplication = kept.setdefault(
                    "deduplication",
                    {
                        "content_hash": content_hash,
                        "kept": True,
                        "dropped_count": 0,
                        "dropped_duplicates": [],
                    },
                )
                if isinstance(deduplication, dict):
                    deduplication["dropped_count"] = int(deduplication["dropped_count"]) + 1
                    cast_duplicates = deduplication.get("dropped_duplicates")
                    if isinstance(cast_duplicates, list):
                        cast_duplicates.append(dropped)
                continue
            seen[content_hash] = item
        deduplicated.append(item)
    return deduplicated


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


def search_captures(
    db: Session,
    query_text: str,
    *,
    filters: SearchFilters | None = None,
    topic: str | None = None,
    deduplicate: bool = False,
) -> list[dict]:
    needle = query_text.lower().strip()
    filters = filters or SearchFilters()
    indexed_results = _search_indexed_captures(db, needle, filters=filters, topic=topic)
    if indexed_results:
        return _deduplicate_by_content_hash(indexed_results) if deduplicate else indexed_results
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
        if not _matches_row_filters(row, kind=kind, url_row=url_row, filters=filters):
            continue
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
        rank_diagnostics = _rank_diagnostics(matched_field_names)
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
                "rank": rank_diagnostics["total_rank"],
                "rank_diagnostics": rank_diagnostics,
                "snippet": _build_snippet(matches[0][1], needle) if matches else None,
            }
        )
    sorted_items = _sort_search_results(items)
    return _deduplicate_by_content_hash(sorted_items) if deduplicate else sorted_items


def _search_indexed_captures(
    db: Session,
    needle: str,
    *,
    filters: SearchFilters,
    topic: str | None,
) -> list[dict]:
    if not needle:
        return []
    rows = (
        db.query(CaptureSearchDocument)
        .filter(CaptureSearchDocument.document.ilike(f"%{needle}%"))
        .order_by(CaptureSearchDocument.captured_at.desc().nullslast())
        .limit(200)
        .all()
    )
    items = [
        item
        for row in rows
        if _matches_indexed_filters(row, filters=filters, topic=topic)
        if (item := _serialize_indexed_search_result(row, needle, topic=topic)) is not None
    ]
    return _sort_search_results(items)


def _serialize_indexed_search_result(
    row: CaptureSearchDocument,
    needle: str,
    *,
    topic: str | None = None,
) -> dict[str, object] | None:
    fields = row.indexed_fields_json if isinstance(row.indexed_fields_json, dict) else {}
    flattened_fields = _flatten_indexed_fields(fields)
    matches = _matched_fields(flattened_fields, needle)
    if needle and not matches and needle not in str(row.document or "").lower():
        return None
    snippet_source = matches[0][1] if matches else row.document
    matched_field_names = [name for name, _value in matches] if matches else ["document"]
    topic_score = _topic_score(fields, topic)
    rank_diagnostics = _rank_diagnostics(matched_field_names, topic_score=topic_score)
    result: dict[str, object] = {
        "capture_id": row.capture_id,
        "capture_kind": row.capture_kind,
        "captured_at": row.captured_at.isoformat() if row.captured_at else None,
        "final_url": row.final_url,
        "http_status": row.http_status,
        "original_url": row.original_url,
        "last_http_status": fields.get("last_http_status"),
        "last_error_kind": fields.get("last_error_kind"),
        "matched_fields": matched_field_names,
        "rank": rank_diagnostics["total_rank"],
        "rank_diagnostics": rank_diagnostics,
        "snippet": _build_snippet(snippet_source, needle),
        "search_source": "index",
    }
    if topic_score > 0:
        result["topic"] = topic
        result["topic_score"] = topic_score
    if fields.get("script_version") is not None:
        result["script_version"] = fields.get("script_version")
    if getattr(row, "content_hash", None):
        result["content_hash"] = getattr(row, "content_hash", None)
    return result


def _flatten_indexed_fields(fields: dict[str, object]) -> list[tuple[str, str]]:
    flattened: list[tuple[str, str]] = []
    for name, value in fields.items():
        flattened.extend(_flatten_indexed_field(str(name), value))
    return flattened


def _flatten_indexed_field(name: str, value: object) -> list[tuple[str, str]]:
    if isinstance(value, dict):
        return [
            part
            for key, item in value.items()
            for part in _flatten_indexed_field(f"{name}.{key}", item)
            if item is not None
        ]
    text = _value_text(value)
    return [(name, text)] if text else []


def _topic_score(fields: dict[str, object], topic: str | None) -> float:
    if not topic:
        return 0.0
    topics = fields.get("topics")
    if not isinstance(topics, dict):
        return 0.0
    value = topics.get(topic)
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _matches_row_filters(
    row: object,
    *,
    kind: str,
    url_row: Url | None,
    filters: SearchFilters,
) -> bool:
    if filters.capture_kind and kind != filters.capture_kind:
        return False
    if filters.url_id is not None and getattr(row, "url_id", None) != filters.url_id:
        return False
    if filters.url_contains:
        haystack = "\n".join(
            value
            for value in [
                _value_text(getattr(row, "final_url", None)),
                _value_text(getattr(url_row, "original_url", None)) if url_row else None,
            ]
            if value
        ).lower()
        if filters.url_contains.lower() not in haystack:
            return False
    return True


def _matches_indexed_filters(
    row: CaptureSearchDocument,
    *,
    filters: SearchFilters,
    topic: str | None,
) -> bool:
    fields = row.indexed_fields_json if isinstance(row.indexed_fields_json, dict) else {}
    if filters.capture_kind and row.capture_kind != filters.capture_kind:
        return False
    if filters.url_id is not None and getattr(row, "url_id", None) != filters.url_id:
        return False
    if filters.script_version and fields.get("script_version") != filters.script_version:
        return False
    if topic and _topic_score(fields, topic) <= 0:
        return False
    if filters.url_contains:
        haystack = "\n".join(
            value
            for value in [_value_text(row.final_url), _value_text(row.original_url)]
            if value
        ).lower()
        if filters.url_contains.lower() not in haystack:
            return False
    return True
