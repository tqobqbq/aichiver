from __future__ import annotations

from datetime import datetime
import json

from sqlalchemy import and_, func
from sqlalchemy.orm import Session

from webarchiver.db.models import (
    CaptureSearchDocument,
    GeneratedSiteCrawlerPayload,
    Artifact,
    GetCapture,
    PostCapture,
    TopicFrontierState,
    Url,
)
from webarchiver.extract.page_type_classifier import classify_page_type
from webarchiver.extract.readable_text import READABLE_TEXT_EXTRACTION_DESCRIPTOR, readability_signal, readable_text_preview
from webarchiver.storage.factory import build_artifact_storage

_SEARCH_ARTIFACT_PREVIEW_BYTES = 65536
_SEARCH_STORED_TEXT_MAX_CHARS = 8192
_SEARCH_DOCUMENT_STORAGE_PROFILE = "tantivy-inspired-indexed-vs-stored-text-v1"
DEFAULT_FTS_CONFIG = "english"
GENERATED_SITE_PAYLOAD_SEARCH_KIND = "site_payload"


def build_search_vector_expression(document_text: str, config: str = DEFAULT_FTS_CONFIG) -> object:
    """Build a SQLAlchemy expression that computes a tsvector for a document.

    Returns a SQL expression (not a value) suitable for assignment to the
    ``search_vector`` column. Falls back to ``None`` when the document is empty.
    """
    if not document_text:
        return None
    return func.to_tsvector(config, document_text)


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
    classification_url = final_url or original_url
    if classification_url:
        readable_text_extraction = fields.get("readable_text_extraction") if isinstance(fields, dict) else None
        signal = (
            readable_text_extraction.get("readability_signal")
            if isinstance(readable_text_extraction, dict)
            else None
        )
        paragraph_count = signal.get("paragraph_count", 0) if isinstance(signal, dict) else 0
        content_block_count = signal.get("content_block_count", 0) if isinstance(signal, dict) else 0
        title = (
            signal.get("derived_metadata", {}).get("document_title")
            if isinstance(signal, dict)
            else None
        )
        classification = classify_page_type(
            url=classification_url,
            title=title,
            content_blocks=content_block_count,
            paragraph_count=paragraph_count,
            structured_fields=structured_fields,
        )
        _add_non_empty_mapping(
            indexed_fields,
            "page_type_classification",
            {
                "page_type": classification.page_type,
                "confidence": round(classification.confidence, 3),
                "matched_signals": list(classification.matched_signals),
                "classifier_version": classification.classifier_version,
            },
        )
    search_vector_document = build_search_document(*_document_text_values(indexed_fields))
    stored_indexed_fields, storage_metadata = _compact_indexed_fields_for_storage(indexed_fields)
    if storage_metadata is not None:
        stored_indexed_fields["search_document_storage"] = storage_metadata
    document = build_search_document(*_document_text_values(stored_indexed_fields))
    payload: dict[str, object] = {
        "capture_kind": capture_kind,
        "capture_id": capture_id,
        "url_id": url_id,
        "captured_at": captured_at,
        "final_url": final_url,
        "original_url": original_url,
        "http_status": http_status,
        "document": document,
        "indexed_fields_json": stored_indexed_fields,
        "content_hash": content_hash,
    }
    if search_vector_document != document:
        payload["_search_vector_document"] = search_vector_document
    return payload


def rebuild_capture_search_documents(
    db: Session,
    *,
    storage: object | None = None,
    limit: int = 500,
) -> dict[str, object]:
    storage = storage or build_artifact_storage()
    captures = _capture_rows_for_indexing(db, limit=limit)
    url_rows = _url_rows_by_id(db, [row for row, _kind in captures])
    topic_frontier_states = _topic_frontier_states_by_url_id(db, [row for row, _kind in captures])
    artifact_rows = _response_artifact_rows_by_id(db, captures)
    indexed_count = 0
    for row, kind in captures:
        url_row = url_rows.get(getattr(row, "url_id", None))
        artifact_id = _response_artifact_id(row, kind)
        artifact = artifact_rows.get(artifact_id) if artifact_id is not None else None
        artifact_preview = _artifact_preview(storage, artifact) if artifact is not None else None
        artifact_text = artifact_preview["readable_text"] if artifact_preview is not None else None
        readable_text_extraction = _readable_text_extraction_metadata(artifact_preview)
        topic_relevance = _topic_relevance_metadata(topic_frontier_states.get(getattr(row, "url_id", None)))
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
                "readable_text_extraction": readable_text_extraction,
                "topic_relevance": topic_relevance,
            },
            content_hash=getattr(artifact, "content_hash", None) if artifact is not None else None,
        )
        _upsert_capture_search_document(db, payload)
        indexed_count += 1
    db.flush()
    return {"indexed_count": indexed_count, "limit": limit}


def rebuild_search_documents(
    db: Session,
    *,
    storage: object | None = None,
    limit: int = 500,
) -> dict[str, object]:
    storage = storage or build_artifact_storage()
    capture_result = rebuild_capture_search_documents(db, storage=storage, limit=limit)
    site_payload_result = rebuild_generated_site_crawler_payload_search_documents(db, storage=storage, limit=limit)
    capture_indexed_count = _safe_int(capture_result.get("indexed_count")) or 0
    site_payload_indexed_count = _safe_int(site_payload_result.get("indexed_count")) or 0
    return {
        "profile": "webarchiver-search-document-refresh-v1",
        "source": "capture_search_documents_refresh",
        "indexed_count": capture_indexed_count + site_payload_indexed_count,
        "capture_indexed_count": capture_indexed_count,
        "site_payload_indexed_count": site_payload_indexed_count,
        "site_payload_skipped_missing_payload_count": site_payload_result.get("skipped_missing_payload_count", 0),
        "limit": limit,
        "document_kinds": ["get", "post", GENERATED_SITE_PAYLOAD_SEARCH_KIND],
        "limitations": [
            "bounded_search_document_refresh",
            "bounded_payload_preview_read",
            "postgres_fts_capture_and_useful_payload_search_documents_only",
            "not_distributed_search_backend",
        ],
    }


def rebuild_generated_site_crawler_payload_search_documents(
    db: Session,
    *,
    storage: object | None = None,
    limit: int = 500,
) -> dict[str, object]:
    storage = storage or build_artifact_storage()
    rows = _generated_site_payload_rows_for_indexing(db, limit=limit)
    source_captures = _source_capture_rows_by_kind_and_id(db, rows)
    indexed_count = 0
    skipped_missing_payload_count = 0
    for row in rows:
        payload_preview = _generated_site_payload_preview(storage, row)
        if payload_preview is None:
            skipped_missing_payload_count += 1
            continue
        source_capture = source_captures.get(
            (str(getattr(row, "source_capture_kind", "") or ""), _safe_int(getattr(row, "source_capture_id", None)) or 0)
        )
        payload = build_generated_site_crawler_payload_search_document(
            payload_row=row,
            payload_preview=payload_preview,
            source_capture=source_capture,
        )
        _upsert_capture_search_document(db, payload)
        indexed_count += 1
    db.flush()
    return {
        "profile": "generated-site-crawler-useful-payload-search-index-refresh-v1",
        "source": "generated_site_crawler_payloads",
        "indexed_count": indexed_count,
        "skipped_missing_payload_count": skipped_missing_payload_count,
        "limit": limit,
        "search_document_kind": GENERATED_SITE_PAYLOAD_SEARCH_KIND,
        "policy": {
            "reads_external_payload_preview": True,
            "stored_payload_preview_bounded": True,
            "raw_field_values_from_provenance_indexed": False,
        },
        "limitations": [
            "bounded_generated_site_payload_search_index_refresh",
            "stored_payloads_only",
            "external_payload_preview_read",
            "not_raw_provenance_index",
            "not_portable_archive_export",
            "not_distributed_search_backend",
        ],
    }


def build_generated_site_crawler_payload_search_document(
    *,
    payload_row: object,
    payload_preview: dict[str, object],
    source_capture: object | None = None,
) -> dict[str, object]:
    source_capture_kind = _text_value(getattr(payload_row, "source_capture_kind", None))
    source_capture_id = _safe_int(getattr(payload_row, "source_capture_id", None))
    final_url = _text_value(getattr(source_capture, "final_url", None)) if source_capture is not None else None
    fields = {
        "status": _text_value(getattr(payload_row, "storage_decision", None)),
        "decision_reason": _text_value(getattr(payload_row, "decision_reason", None)),
        "near_duplicate_decision": _text_value(getattr(payload_row, "near_duplicate_decision", None)),
        "payload_kind": _text_value(getattr(payload_row, "payload_kind", None)),
        "payload_role": _text_value(getattr(payload_row, "payload_role", None)),
        "payload_content_type": _text_value(getattr(payload_row, "payload_content_type", None)),
        "schema_version": _text_value(getattr(payload_row, "schema_version", None)),
        "selector_version": _text_value(getattr(payload_row, "selector_version", None)),
        "source_capture_kind": source_capture_kind,
        "source_capture_id": source_capture_id,
        "useful_payload": payload_preview.get("search_text"),
        "readable_text_extraction": _readable_text_extraction_metadata(payload_preview),
        "field_evidence_summary": _field_evidence_search_summary(getattr(payload_row, "provenance_json", None)),
    }
    return build_capture_search_document(
        capture_kind=GENERATED_SITE_PAYLOAD_SEARCH_KIND,
        capture_id=int(getattr(payload_row, "id")),
        url_id=getattr(source_capture, "url_id", None) if source_capture is not None else None,
        captured_at=getattr(payload_row, "created_at", None),
        final_url=final_url,
        original_url=None,
        http_status=None,
        fields=fields,
        content_hash=_payload_digest_hash(getattr(payload_row, "payload_digest", None)),
    )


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
        if name == "search_document_storage":
            continue
        if name == "topics" and isinstance(value, dict):
            values.extend(str(topic) for topic in value)
            continue
        values.extend(_flatten_text_values(value))
    return values


def _compact_indexed_fields_for_storage(
    fields: dict[str, object],
) -> tuple[dict[str, object], dict[str, object] | None]:
    truncated_fields: list[dict[str, object]] = []
    compacted = {
        name: _compact_indexed_value_for_storage(value, field_name=name, truncated_fields=truncated_fields)
        for name, value in fields.items()
    }
    if not truncated_fields:
        return compacted, None
    return compacted, {
        "profile": _SEARCH_DOCUMENT_STORAGE_PROFILE,
        "max_stored_text_chars": _SEARCH_STORED_TEXT_MAX_CHARS,
        "stored_text_truncated": True,
        "indexed_but_not_fully_stored_fields": truncated_fields,
    }


def _compact_indexed_value_for_storage(
    value: object,
    *,
    field_name: str,
    truncated_fields: list[dict[str, object]],
) -> object:
    if isinstance(value, dict):
        return {
            str(key): _compact_indexed_value_for_storage(
                item,
                field_name=f"{field_name}.{key}",
                truncated_fields=truncated_fields,
            )
            for key, item in value.items()
        }
    if not isinstance(value, str):
        return value
    text = _text_value(value)
    if text is None or len(text) <= _SEARCH_STORED_TEXT_MAX_CHARS:
        return value
    truncated_fields.append(
        {
            "field": field_name,
            "original_chars": len(text),
            "stored_chars": _SEARCH_STORED_TEXT_MAX_CHARS,
        }
    )
    return text[:_SEARCH_STORED_TEXT_MAX_CHARS]


def _text_value(value: object | None) -> str | None:
    if value is None:
        return None
    enum_value = getattr(value, "value", value)
    text = str(enum_value).strip()
    return text or None


def _capture_rows_for_indexing(db: Session, *, limit: int) -> list[tuple[object, str]]:
    get_rows = _capture_rows_for_kind(db, GetCapture, "get", limit=limit)
    post_rows = _capture_rows_for_kind(db, PostCapture, "post", limit=limit)
    return [(row, "get") for row in get_rows] + [(row, "post") for row in post_rows]


def _capture_rows_for_kind(db: Session, model: type, kind: str, *, limit: int) -> list[object]:
    if limit <= 0:
        return []
    rows = list(_unindexed_capture_rows(db, model, kind, limit=limit))
    if len(rows) >= limit:
        return rows
    selected_ids = {getattr(row, "id", None) for row in rows}
    for row in _recent_capture_rows_by_model(db, model, limit=limit):
        row_id = getattr(row, "id", None)
        if row_id in selected_ids:
            continue
        rows.append(row)
        selected_ids.add(row_id)
        if len(rows) >= limit:
            break
    return rows


def _unindexed_capture_rows(db: Session, model: type, kind: str, *, limit: int) -> list[object]:
    return (
        db.query(model)
        .outerjoin(
            CaptureSearchDocument,
            and_(
                CaptureSearchDocument.capture_kind == kind,
                CaptureSearchDocument.capture_id == model.id,
            ),
        )
        .filter(model.is_deleted.is_(False), CaptureSearchDocument.id.is_(None))
        .order_by(model.finished_at.desc().nullslast())
        .limit(limit)
        .all()
    )


def _recent_capture_rows_by_model(db: Session, model: type, *, limit: int) -> list[object]:
    return (
        db.query(model)
        .filter(model.is_deleted.is_(False))
        .order_by(model.finished_at.desc().nullslast())
        .limit(limit)
        .all()
    )


def _generated_site_payload_rows_for_indexing(db: Session, *, limit: int) -> list[object]:
    if limit <= 0:
        return []
    rows = list(_unindexed_generated_site_payload_rows(db, limit=limit))
    if len(rows) >= limit:
        return rows
    selected_ids = {getattr(row, "id", None) for row in rows}
    for row in _recent_generated_site_payload_rows(db, limit=limit):
        row_id = getattr(row, "id", None)
        if row_id in selected_ids:
            continue
        rows.append(row)
        selected_ids.add(row_id)
        if len(rows) >= limit:
            break
    return rows


def _unindexed_generated_site_payload_rows(db: Session, *, limit: int) -> list[object]:
    return (
        db.query(GeneratedSiteCrawlerPayload)
        .outerjoin(
            CaptureSearchDocument,
            and_(
                CaptureSearchDocument.capture_kind == GENERATED_SITE_PAYLOAD_SEARCH_KIND,
                CaptureSearchDocument.capture_id == GeneratedSiteCrawlerPayload.id,
            ),
        )
        .filter(
            GeneratedSiteCrawlerPayload.storage_decision == "stored",
            GeneratedSiteCrawlerPayload.payload_storage_key.isnot(None),
            CaptureSearchDocument.id.is_(None),
        )
        .order_by(GeneratedSiteCrawlerPayload.created_at.desc().nullslast())
        .limit(limit)
        .all()
    )


def _recent_generated_site_payload_rows(db: Session, *, limit: int) -> list[object]:
    return (
        db.query(GeneratedSiteCrawlerPayload)
        .filter(
            GeneratedSiteCrawlerPayload.storage_decision == "stored",
            GeneratedSiteCrawlerPayload.payload_storage_key.isnot(None),
        )
        .order_by(GeneratedSiteCrawlerPayload.created_at.desc().nullslast())
        .limit(limit)
        .all()
    )


def _source_capture_rows_by_kind_and_id(db: Session, rows: list[object]) -> dict[tuple[str, int], object]:
    source_ids_by_kind: dict[str, set[int]] = {"get": set(), "post": set()}
    for row in rows:
        kind = _text_value(getattr(row, "source_capture_kind", None))
        source_id = _safe_int(getattr(row, "source_capture_id", None))
        if kind in source_ids_by_kind and source_id is not None:
            source_ids_by_kind[kind].add(source_id)
    result: dict[tuple[str, int], object] = {}
    for kind, model in (("get", GetCapture), ("post", PostCapture)):
        ids = source_ids_by_kind[kind]
        if not ids:
            continue
        for row in db.query(model).filter(model.id.in_(ids)).all():
            row_id = _safe_int(getattr(row, "id", None))
            if row_id is not None:
                result[(kind, row_id)] = row
    return result


def _url_rows_by_id(db: Session, rows: list[object]) -> dict[int, Url]:
    url_ids = {row.url_id for row in rows if getattr(row, "url_id", None) is not None}
    if not url_ids:
        return {}
    return {row.id: row for row in db.query(Url).filter(Url.id.in_(url_ids)).all()}


def _topic_frontier_states_by_url_id(db: Session, rows: list[object]) -> dict[int, TopicFrontierState]:
    url_ids = {row.url_id for row in rows if getattr(row, "url_id", None) is not None}
    if not url_ids:
        return {}
    return {row.url_id: row for row in db.query(TopicFrontierState).filter(TopicFrontierState.url_id.in_(url_ids)).all()}


def _topic_relevance_metadata(frontier_state: object | None) -> dict[str, object] | None:
    if frontier_state is None:
        return None
    score_breakdown = getattr(frontier_state, "score_breakdown_json", None) or {}
    scorer_version = score_breakdown.get("scorer_version") if isinstance(score_breakdown, dict) else None
    source = score_breakdown.get("source") if isinstance(score_breakdown, dict) else None
    return {
        "topic_score": getattr(frontier_state, "topic_score", 0),
        "uncertainty_score": getattr(frontier_state, "uncertainty_score", 100),
        "priority_score": getattr(frontier_state, "priority_score", 0),
        "scorer_version": scorer_version,
        "source": source or "topic_frontier_state",
    }


def _response_artifact_id(row: object, kind: str) -> int | None:
    field_name = "artifact_id" if kind == "get" else "response_artifact_id"
    artifact_id = getattr(row, field_name, None)
    return artifact_id if isinstance(artifact_id, int) else None


def _response_artifact_rows_by_id(db: Session, rows_with_kind: list[tuple[object, str]]) -> dict[int, Artifact]:
    artifact_ids = {
        artifact_id
        for row, kind in rows_with_kind
        if (artifact_id := _response_artifact_id(row, kind)) is not None
    }
    if not artifact_ids:
        return {}
    return {row.id: row for row in db.query(Artifact).filter(Artifact.id.in_(artifact_ids)).all()}


def _artifact_preview(storage: object, artifact: object) -> dict[str, object] | None:
    get_bytes = getattr(storage, "get_bytes", None)
    if not callable(get_bytes):
        raise RuntimeError(f"Artifact storage backend must implement get_bytes(): {type(storage).__name__}")
    try:
        raw = get_bytes(artifact.storage_path)
    except FileNotFoundError:
        return None
    preview = raw[:_SEARCH_ARTIFACT_PREVIEW_BYTES].decode("utf-8", errors="ignore")
    return {
        "readable_text": readable_text_preview(preview),
        "readability_signal": readability_signal(preview),
    }


def _generated_site_payload_preview(storage: object, row: object) -> dict[str, object] | None:
    storage_key = _text_value(getattr(row, "payload_storage_key", None))
    if storage_key is None:
        return None
    get_bytes = getattr(storage, "get_bytes", None)
    if not callable(get_bytes):
        raise RuntimeError(f"Artifact storage backend must implement get_bytes(): {type(storage).__name__}")
    try:
        raw = get_bytes(storage_key)
    except FileNotFoundError:
        return None
    preview = raw[:_SEARCH_ARTIFACT_PREVIEW_BYTES].decode("utf-8", errors="ignore")
    search_text = _generated_site_payload_search_text(preview)
    return {
        "readable_text": readable_text_preview(search_text),
        "search_text": search_text,
        "readability_signal": readability_signal(search_text),
    }


def _generated_site_payload_search_text(preview: str) -> str:
    try:
        parsed = json.loads(preview)
    except json.JSONDecodeError:
        return preview
    values = _flatten_text_values(parsed)
    return build_search_document(*values) or preview


def _field_evidence_search_summary(provenance: object) -> dict[str, object] | None:
    if not isinstance(provenance, dict):
        return None
    evidence = provenance.get("field_evidence")
    if not isinstance(evidence, dict):
        return None
    fields = evidence.get("fields")
    if not isinstance(fields, list):
        return None
    field_names: list[str] = []
    evidence_source_buckets: list[str] = []
    for item in fields[:50]:
        if not isinstance(item, dict):
            continue
        field_name = _text_value(item.get("field_name"))
        if field_name is not None:
            field_names.append(field_name)
        source_bucket = _text_value(item.get("evidence_source_bucket"))
        if source_bucket is not None:
            evidence_source_buckets.append(source_bucket)
    if not field_names and not evidence_source_buckets:
        return None
    return {
        "profile": "generated-site-crawler-field-evidence-search-summary-v1",
        "field_names": list(dict.fromkeys(field_names)),
        "evidence_source_buckets": list(dict.fromkeys(evidence_source_buckets)),
        "raw_field_values_indexed": False,
    }


def _payload_digest_hash(value: object) -> str | None:
    text = _text_value(value)
    if text is None:
        return None
    if text.startswith("xxh3-128:") and len(text) == 41:
        return text.removeprefix("xxh3-128:")
    if text.startswith("sha256:") and len(text) == 71:
        return text.removeprefix("sha256:")
    return text


def _readable_text_extraction_metadata(artifact_preview: dict[str, object] | None) -> dict[str, object] | None:
    if artifact_preview is None:
        return None
    metadata: dict[str, object] = dict(READABLE_TEXT_EXTRACTION_DESCRIPTOR)
    metadata["readability_signal"] = artifact_preview["readability_signal"]
    return metadata


def _safe_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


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
    search_vector_document = payload.get("_search_vector_document") or payload.get("document")
    for key, value in payload.items():
        if key == "_search_vector_document":
            continue
        setattr(row, key, value)
    # Populate full-text search vector from the concatenated document text.
    # This is a server-side SQL expression; SQLAlchemy sends it as part of
    # the INSERT/UPDATE statement rather than evaluating it in Python.
    if search_vector_document:
        row.search_vector = build_search_vector_expression(str(search_vector_document))
    return row
