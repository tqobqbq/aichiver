from __future__ import annotations

import logging
import re

from sqlalchemy import and_, func
from sqlalchemy.orm import Session

from webarchiver.db.models import CaptureSearchDocument, GetArtifact, GetCapture, PostCapture, Url
from webarchiver.search.query import SearchFilters
from webarchiver.storage.factory import build_artifact_storage

_SEARCH_ARTIFACT_PREVIEW_BYTES = 65536
_SEARCH_SNIPPET_CONTEXT_BEFORE = 60
_SEARCH_SNIPPET_CONTEXT_AFTER = 100
_DEFAULT_FTS_CONFIG = "english"

logger = logging.getLogger(__name__)
_FIELD_RANK_WEIGHTS = {
    "final_url": 100,
    "original_url": 90,
    "last_error_kind": 80,
    "status": 40,
    "http_status": 30,
    "last_http_status": 30,
    "structured_fields.title": 70,
    "structured_fields": 50,
    "useful_payload": 55,
    "field_evidence_summary.field_names": 45,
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
    terms = _query_terms(needle)
    if not terms:
        return []
    return [(name, value) for name, value in fields if _matches_any_query_term(value, terms)]


def _query_terms(needle: str) -> list[str]:
    return [term for term in re.findall(r"\w+", needle.casefold()) if term]


def _matches_any_query_term(value: str | None, terms: list[str]) -> bool:
    if not value:
        return False
    haystack = value.casefold()
    return any(term in haystack for term in terms)


def _matches_all_query_terms(value: str | None, terms: list[str]) -> bool:
    if not terms:
        return True
    if not value:
        return False
    haystack = value.casefold()
    return all(term in haystack for term in terms)


def _matched_query_terms(value: str | None, terms: list[str]) -> list[str]:
    if not value:
        return []
    haystack = value.casefold()
    return [term for term in dict.fromkeys(terms) if term in haystack]


def _term_field_matches(fields: list[tuple[str, str]], terms: list[str]) -> list[dict[str, object]]:
    matches: list[dict[str, object]] = []
    for term in dict.fromkeys(terms):
        matched_fields = [name for name, value in fields if term in value.casefold()]
        if matched_fields:
            matches.append({"term": term, "fields": list(dict.fromkeys(matched_fields))})
    return matches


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


def summarize_search_facets(items: list[dict]) -> dict[str, list[dict[str, object]]]:
    capture_kind_counts: dict[str, int] = {}
    http_status_counts: dict[str, int] = {}
    matched_field_counts: dict[str, int] = {}
    search_source_counts: dict[str, int] = {}
    language_counts: dict[str, int] = {}
    readability_status_counts: dict[str, int] = {}
    for item in items:
        _increment_facet(capture_kind_counts, _facet_value(item.get("capture_kind")))
        _increment_facet(http_status_counts, _facet_value(item.get("http_status")))
        matched_fields = item.get("matched_fields")
        if isinstance(matched_fields, list):
            for field in matched_fields:
                _increment_facet(matched_field_counts, _facet_value(field))
        _increment_facet(search_source_counts, _facet_value(item.get("search_source") or "fallback"))
        _increment_facet(language_counts, _facet_value(item.get("language")))
        _increment_facet(readability_status_counts, _facet_value(item.get("readability_status")))
    return {
        "capture_kind": _facet_items(capture_kind_counts),
        "http_status": _facet_items(http_status_counts),
        "matched_fields": _facet_items(matched_field_counts),
        "search_source": _facet_items(search_source_counts),
        "language": _facet_items(language_counts),
        "readability_status": _facet_items(readability_status_counts),
    }


def _increment_facet(counts: dict[str, int], value: str) -> None:
    counts[value] = counts.get(value, 0) + 1


def _facet_value(value: object) -> str:
    text = _value_text(value)
    return text if text is not None else "unknown"


def _facet_items(counts: dict[str, int]) -> list[dict[str, object]]:
    return [
        {"value": value, "count": count}
        for value, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]


def _deduplicate_by_content_hash(items: list[dict]) -> list[dict]:
    seen: dict[str, dict] = {}
    deduplicated: list[dict] = []
    for item in items:
        dedupe_keys = _dedupe_keys(item)
        kept = _first_seen_duplicate(seen, dedupe_keys)
        if dedupe_keys:
            if kept is not None:
                dropped = {
                    "capture_id": item.get("capture_id"),
                    "capture_kind": item.get("capture_kind"),
                    "rank": item.get("rank"),
                }
                deduplication_payload = {
                    "kept": True,
                    "dropped_count": 0,
                    "dropped_duplicates": [],
                }
                content_hash = kept.get("content_hash")
                if isinstance(content_hash, str) and content_hash:
                    deduplication_payload["content_hash"] = content_hash
                useful_text_signature = kept.get("useful_text_signature")
                if isinstance(useful_text_signature, str) and useful_text_signature:
                    deduplication_payload["useful_text_signature"] = useful_text_signature
                deduplication = kept.setdefault(
                    "deduplication",
                    deduplication_payload,
                )
                if isinstance(deduplication, dict):
                    deduplication["dropped_count"] = int(deduplication["dropped_count"]) + 1
                    cast_duplicates = deduplication.get("dropped_duplicates")
                    if isinstance(cast_duplicates, list):
                        cast_duplicates.append(dropped)
                continue
            for dedupe_key in dedupe_keys:
                seen.setdefault(dedupe_key, item)
        deduplicated.append(item)
    return deduplicated


def _first_seen_duplicate(seen: dict[str, dict], dedupe_keys: list[str]) -> dict | None:
    for dedupe_key in dedupe_keys:
        kept = seen.get(dedupe_key)
        if kept is not None:
            return kept
    return None


def _dedupe_keys(item: dict) -> list[str]:
    keys: list[str] = []
    useful_text_signature = item.get("useful_text_signature")
    if isinstance(useful_text_signature, str) and useful_text_signature:
        keys.append(f"useful_text:{useful_text_signature}")
    content_hash = item.get("content_hash")
    if isinstance(content_hash, str) and content_hash:
        keys.append(f"content:{content_hash}")
    return keys


def _build_snippet(value: str | None, needle: str, terms: list[str] | None = None) -> str | None:
    if not value:
        return None
    if not needle:
        return value[: _SEARCH_SNIPPET_CONTEXT_BEFORE + _SEARCH_SNIPPET_CONTEXT_AFTER]
    index, match_length = _snippet_match(value, needle, terms or _query_terms(needle))
    if index < 0:
        return value[: _SEARCH_SNIPPET_CONTEXT_BEFORE + _SEARCH_SNIPPET_CONTEXT_AFTER]
    start = max(0, index - _SEARCH_SNIPPET_CONTEXT_BEFORE)
    end = min(len(value), index + match_length + _SEARCH_SNIPPET_CONTEXT_AFTER)
    snippet = value[start:end]
    if start > 0:
        snippet = f"...{snippet}"
    if end < len(value):
        snippet = f"{snippet}..."
    return snippet


def _snippet_match(value: str, needle: str, terms: list[str]) -> tuple[int, int]:
    haystack = value.casefold()
    phrase = needle.casefold()
    phrase_index = haystack.find(phrase)
    if phrase_index >= 0:
        return phrase_index, len(needle)
    term_matches = [(index, len(term)) for term in dict.fromkeys(terms) if (index := haystack.find(term)) >= 0]
    if not term_matches:
        return -1, 0
    return min(term_matches, key=lambda item: item[0])


def search_captures(
    db: Session,
    query_text: str,
    *,
    filters: SearchFilters | None = None,
    topic: str | None = None,
    deduplicate: bool = False,
) -> list[dict]:
    needle = query_text.casefold().strip()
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


def _search_indexed_captures_fts(
    db: Session,
    needle: str,
    *,
    filters: SearchFilters,
    topic: str | None,
    config: str = _DEFAULT_FTS_CONFIG,
) -> list[dict]:
    """Full-text search using PostgreSQL tsvector/GIN index.

    Uses ``plainto_tsquery`` to convert the user query into a tsquery, then
    matches against the ``search_vector`` column and ranks by ``ts_rank``.
    """
    tsquery = func.plainto_tsquery(config, needle)
    rows = (
        db.query(CaptureSearchDocument)
        .filter(CaptureSearchDocument.search_vector.op("@@")(tsquery))
        .order_by(func.ts_rank(CaptureSearchDocument.search_vector, tsquery).desc())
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


def _search_indexed_captures(
    db: Session,
    needle: str,
    *,
    filters: SearchFilters,
    topic: str | None,
) -> list[dict]:
    if not needle:
        return []
    query_terms = _query_terms(needle)
    if not query_terms:
        return []
    # Try full-text search via tsvector/GIN index first.
    try:
        fts_results = _search_indexed_captures_fts(db, needle, filters=filters, topic=topic)
        if fts_results:
            return fts_results
        # FTS returned zero results.  This can mean either (a) genuinely no
        # matches, or (b) the search_vector column is not yet populated (e.g.
        # during migration).  Probe whether any vectors exist so we can avoid
        # a redundant ILIKE scan on a fully-migrated table.
        has_vectors = (
            db.query(CaptureSearchDocument.id)
            .filter(CaptureSearchDocument.search_vector.isnot(None))
            .limit(1)
            .first()
        )
        if has_vectors:
            return []  # FTS is active; trust the empty result.
    except Exception:
        logger.debug("FTS search unavailable, falling back to ILIKE", exc_info=True)
    # ILIKE fallback – original O(n) per-term scan.
    rows = (
        db.query(CaptureSearchDocument)
        .filter(and_(*(CaptureSearchDocument.document.ilike(f"%{term}%") for term in query_terms)))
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
    query_terms = _query_terms(needle)
    matches = _matched_fields(flattened_fields, needle)
    stored_text_truncated = _stored_text_truncated(fields)
    if needle and not stored_text_truncated and not _matches_all_query_terms(str(row.document or ""), query_terms):
        return None
    snippet_source_field = matches[0][0] if matches else "document"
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
        "snippet": _build_snippet(snippet_source, needle, query_terms),
        "snippet_diagnostics": {
            "source_field": snippet_source_field,
            "matched_terms": _matched_query_terms(snippet_source, query_terms),
            "term_field_matches": _term_field_matches(flattened_fields, query_terms),
        },
        "search_source": "index",
    }
    if stored_text_truncated:
        result["snippet_diagnostics"]["stored_text_truncated"] = True
    if topic_score > 0:
        result["topic"] = topic
        result["topic_score"] = topic_score
    if fields.get("script_version") is not None:
        result["script_version"] = fields.get("script_version")
    language = _indexed_language(fields)
    if language is not None:
        result["language"] = language
    readability_signal = _indexed_readability_signal(fields)
    readability_status = _readability_status(readability_signal)
    if readability_status is not None:
        result["readability_status"] = readability_status
    if isinstance(readability_signal, dict):
        if readability_signal.get("score") is not None:
            result["readability_score"] = readability_signal.get("score")
        if readability_signal.get("template_noise_ratio") is not None:
            result["template_noise_ratio"] = readability_signal.get("template_noise_ratio")
        useful_text_signature = _indexed_useful_text_signature(readability_signal)
        if useful_text_signature is not None:
            result["useful_text_signature"] = useful_text_signature
        near_duplicate_signature = _indexed_near_duplicate_signature(readability_signal)
        if near_duplicate_signature is not None:
            result["near_duplicate_signature"] = near_duplicate_signature
    if getattr(row, "content_hash", None):
        result["content_hash"] = getattr(row, "content_hash", None)
    return result


def _indexed_near_duplicate_signature(signal: dict[str, object]) -> str | None:
    signature = signal.get("near_duplicate_signature")
    if not isinstance(signature, dict):
        return None
    fingerprint = signature.get("fingerprint_hex")
    return fingerprint if isinstance(fingerprint, str) and fingerprint else None


def _indexed_useful_text_signature(signal: dict[str, object]) -> str | None:
    signature = signal.get("useful_text_signature")
    if not isinstance(signature, dict):
        return None
    digest = signature.get("digest")
    return digest if isinstance(digest, str) and digest else None


def _indexed_readability_signal(fields: dict[str, object]) -> dict[str, object] | None:
    readable_text_extraction = fields.get("readable_text_extraction")
    if not isinstance(readable_text_extraction, dict):
        return None
    signal = readable_text_extraction.get("readability_signal")
    return signal if isinstance(signal, dict) else None


def _stored_text_truncated(fields: dict[str, object]) -> bool:
    storage = fields.get("search_document_storage")
    if not isinstance(storage, dict):
        return False
    return storage.get("stored_text_truncated") is True


def _readability_status(signal: dict[str, object] | None) -> str | None:
    if not isinstance(signal, dict):
        return None
    is_probably_readable = signal.get("is_probably_readable")
    if is_probably_readable is True:
        return "probably_readable"
    if is_probably_readable is False:
        return "not_probably_readable"
    return None


def _readability_float(signal: dict[str, object] | None, field: str) -> float | None:
    if not isinstance(signal, dict):
        return None
    value = signal.get(field)
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _indexed_language(fields: dict[str, object]) -> str | None:
    readable_text_extraction = fields.get("readable_text_extraction")
    if not isinstance(readable_text_extraction, dict):
        return None
    signal = readable_text_extraction.get("readability_signal")
    if not isinstance(signal, dict):
        return None
    derived_metadata = signal.get("derived_metadata")
    if not isinstance(derived_metadata, dict):
        return None
    return _value_text(derived_metadata.get("language"))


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
    if (
        filters.language
        or filters.readability_status
        or filters.max_template_noise_ratio is not None
        or filters.min_readability_score is not None
    ):
        return False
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
    if filters.language:
        language = _indexed_language(fields)
        if language is None or language.casefold() != filters.language.casefold():
            return False
    if filters.readability_status:
        readability_status = _readability_status(_indexed_readability_signal(fields))
        if readability_status is None or readability_status.casefold() != filters.readability_status.casefold():
            return False
    if filters.max_template_noise_ratio is not None:
        template_noise_ratio = _readability_float(_indexed_readability_signal(fields), "template_noise_ratio")
        if template_noise_ratio is None or template_noise_ratio > filters.max_template_noise_ratio:
            return False
    if filters.min_readability_score is not None:
        readability_score = _readability_float(_indexed_readability_signal(fields), "score")
        if readability_score is None or readability_score < filters.min_readability_score:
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
