from __future__ import annotations

import math
from datetime import datetime

from sqlalchemy import func
from sqlalchemy.orm import Session

from webarchiver.db.models import CaptureSearchDocument, GetArtifact, GetCapture, PostCapture, TopicFrontierState, Url
from webarchiver.extract.page_type_classifier import classify_page_type
from webarchiver.readable_text import READABLE_TEXT_EXTRACTION_DESCRIPTOR, readability_signal, readable_text_preview
from webarchiver.storage.factory import build_artifact_storage

_SEARCH_ARTIFACT_PREVIEW_BYTES = 65536
_SEARCH_STORED_TEXT_MAX_CHARS = 8192
_SEARCH_DOCUMENT_STORAGE_PROFILE = "tantivy-inspired-indexed-vs-stored-text-v1"
DEFAULT_FTS_CONFIG = "english"


def search_inverted_index_capacity_plan(
    *,
    expected_document_count: int = 1_000_000_000,
    average_unique_terms_per_document: int = 300,
    expected_unique_term_count: int = 100_000_000,
    average_posting_bytes: int = 12,
    average_term_dictionary_bytes: int = 64,
    average_stored_preview_bytes: int = 2048,
    average_doc_values_bytes: int = 128,
    shard_count: int = 1024,
) -> dict[str, object]:
    if isinstance(expected_document_count, bool) or expected_document_count < 1:
        raise ValueError("expected_document_count must be >= 1")
    if isinstance(average_unique_terms_per_document, bool) or average_unique_terms_per_document < 1:
        raise ValueError("average_unique_terms_per_document must be >= 1")
    if isinstance(expected_unique_term_count, bool) or expected_unique_term_count < 1:
        raise ValueError("expected_unique_term_count must be >= 1")
    if isinstance(average_posting_bytes, bool) or average_posting_bytes < 1:
        raise ValueError("average_posting_bytes must be >= 1")
    if isinstance(average_term_dictionary_bytes, bool) or average_term_dictionary_bytes < 1:
        raise ValueError("average_term_dictionary_bytes must be >= 1")
    if isinstance(average_stored_preview_bytes, bool) or average_stored_preview_bytes < 1:
        raise ValueError("average_stored_preview_bytes must be >= 1")
    if isinstance(average_doc_values_bytes, bool) or average_doc_values_bytes < 1:
        raise ValueError("average_doc_values_bytes must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    posting_count = expected_document_count * average_unique_terms_per_document
    postings_bytes = posting_count * average_posting_bytes
    term_dictionary_bytes = expected_unique_term_count * average_term_dictionary_bytes
    stored_fields_bytes = expected_document_count * average_stored_preview_bytes
    doc_values_bytes = expected_document_count * average_doc_values_bytes
    per_shard_document_count = math.ceil(expected_document_count / shard_count)
    per_shard_posting_count = math.ceil(posting_count / shard_count)
    per_shard_unique_term_count = math.ceil(expected_unique_term_count / shard_count)
    per_shard_postings_bytes = per_shard_posting_count * average_posting_bytes
    per_shard_term_dictionary_bytes = per_shard_unique_term_count * average_term_dictionary_bytes
    per_shard_stored_bytes = per_shard_document_count * average_stored_preview_bytes
    per_shard_doc_values_bytes = per_shard_document_count * average_doc_values_bytes

    return {
        "profile": "lucene-tantivy-inspired-search-inverted-index-plan-v1",
        "source": "search.indexing.search_inverted_index_capacity_plan",
        "index_model": "inverted_index_plus_bounded_stored_fields_doc_values",
        "expected_document_count": expected_document_count,
        "expected_unique_term_count": expected_unique_term_count,
        "average_unique_terms_per_document": average_unique_terms_per_document,
        "estimated_posting_count": posting_count,
        "schema_boundaries": {
            "indexed_text_fields": ["url", "title", "readable_text", "structured_fields", "topic_relevance"],
            "stored_fields": ["capture_kind", "capture_id", "url_id", "title", "snippet_preview", "readability_signal"],
            "doc_values_fields": ["capture_kind", "http_status", "language", "readability_status", "captured_at", "topic_score"],
            "full_payload_source": "capture_artifacts_or_derived_corpus",
        },
        "postings": {
            "average_posting_bytes": average_posting_bytes,
            "estimated_bytes": postings_bytes,
            "estimated_tebibytes": round(postings_bytes / (1024**4), 3),
            "per_shard_posting_count": per_shard_posting_count,
            "per_shard_estimated_bytes": per_shard_postings_bytes,
            "per_shard_estimated_gibibytes": round(per_shard_postings_bytes / (1024**3), 3),
        },
        "term_dictionary": {
            "average_term_dictionary_bytes": average_term_dictionary_bytes,
            "estimated_bytes": term_dictionary_bytes,
            "estimated_gibibytes": round(term_dictionary_bytes / (1024**3), 3),
            "per_shard_unique_term_count": per_shard_unique_term_count,
            "per_shard_estimated_bytes": per_shard_term_dictionary_bytes,
            "per_shard_estimated_mibibytes": round(per_shard_term_dictionary_bytes / (1024**2), 3),
        },
        "stored_fields": {
            "average_stored_preview_bytes": average_stored_preview_bytes,
            "estimated_bytes": stored_fields_bytes,
            "estimated_tebibytes": round(stored_fields_bytes / (1024**4), 3),
            "per_shard_document_count": per_shard_document_count,
            "per_shard_estimated_bytes": per_shard_stored_bytes,
            "per_shard_estimated_gibibytes": round(per_shard_stored_bytes / (1024**3), 3),
            "bounded_preview_only": True,
        },
        "doc_values": {
            "average_doc_values_bytes": average_doc_values_bytes,
            "estimated_bytes": doc_values_bytes,
            "estimated_gibibytes": round(doc_values_bytes / (1024**3), 3),
            "per_shard_estimated_bytes": per_shard_doc_values_bytes,
            "per_shard_estimated_mibibytes": round(per_shard_doc_values_bytes / (1024**2), 3),
        },
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "document_id_hash_or_url_id_hash",
            "per_shard_document_count": per_shard_document_count,
        },
        "raw_payload_persisted": False,
        "limitations": [
            "capacity_plan_only",
            "not_runtime_search_backend",
            "not_lucene_index_writer",
            "not_full_bm25_statistics",
            "not_index_side_aggregation",
            "not_raw_artifact_store",
        ],
    }


def search_segment_merge_capacity_plan(
    *,
    expected_document_count: int = 1_000_000_000,
    flush_segment_document_count: int = 100_000,
    max_merged_segment_document_count: int = 10_000_000,
    merge_factor: int = 10,
    shard_count: int = 1024,
) -> dict[str, object]:
    if isinstance(expected_document_count, bool) or expected_document_count < 1:
        raise ValueError("expected_document_count must be >= 1")
    if isinstance(flush_segment_document_count, bool) or flush_segment_document_count < 1:
        raise ValueError("flush_segment_document_count must be >= 1")
    if isinstance(max_merged_segment_document_count, bool) or max_merged_segment_document_count < 1:
        raise ValueError("max_merged_segment_document_count must be >= 1")
    if max_merged_segment_document_count < flush_segment_document_count:
        raise ValueError("max_merged_segment_document_count must be >= flush_segment_document_count")
    if isinstance(merge_factor, bool) or merge_factor < 2:
        raise ValueError("merge_factor must be >= 2")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    per_shard_document_count = math.ceil(expected_document_count / shard_count)
    initial_segment_count = math.ceil(expected_document_count / flush_segment_document_count)
    per_shard_initial_segment_count = math.ceil(per_shard_document_count / flush_segment_document_count)
    target_segment_count = math.ceil(expected_document_count / max_merged_segment_document_count)
    per_shard_target_segment_count = math.ceil(per_shard_document_count / max_merged_segment_document_count)
    segments_to_merge = max(0, initial_segment_count - target_segment_count)
    per_shard_segments_to_merge = max(0, per_shard_initial_segment_count - per_shard_target_segment_count)
    segment_fanout_ratio = round(initial_segment_count / target_segment_count, 3)
    per_shard_segment_fanout_ratio = round(per_shard_initial_segment_count / per_shard_target_segment_count, 3)
    merge_levels = math.ceil(
        math.log(max_merged_segment_document_count / flush_segment_document_count, merge_factor)
    )
    if per_shard_initial_segment_count <= merge_factor:
        pressure = "moderate"
    elif per_shard_initial_segment_count <= merge_factor * merge_factor:
        pressure = "high"
    else:
        pressure = "very_high"

    return {
        "profile": "lucene-tantivy-inspired-search-segment-merge-plan-v1",
        "source": "search.indexing.search_segment_merge_capacity_plan",
        "segment_model": "immutable_segments_with_background_merges",
        "expected_document_count": expected_document_count,
        "flush_policy": {
            "flush_segment_document_count": flush_segment_document_count,
            "initial_segment_count": initial_segment_count,
            "per_shard_initial_segment_count": per_shard_initial_segment_count,
        },
        "merge_policy": {
            "merge_factor": merge_factor,
            "max_merged_segment_document_count": max_merged_segment_document_count,
            "estimated_merge_levels": merge_levels,
        },
        "target_segments": {
            "target_segment_count": target_segment_count,
            "per_shard_target_segment_count": per_shard_target_segment_count,
            "segments_to_merge": segments_to_merge,
            "per_shard_segments_to_merge": per_shard_segments_to_merge,
        },
        "sharding": {
            "shard_count": shard_count,
            "per_shard_document_count": per_shard_document_count,
        },
        "merge_pressure": {
            "segment_fanout_ratio": segment_fanout_ratio,
            "per_shard_segment_fanout_ratio": per_shard_segment_fanout_ratio,
            "pressure": pressure,
        },
        "raw_payload_persisted": False,
        "limitations": [
            "capacity_plan_only",
            "not_runtime_search_backend",
            "not_lucene_index_writer",
            "not_tantivy_index_writer",
            "not_merge_scheduler",
            "not_raw_artifact_store",
        ],
    }


def search_query_fanout_capacity_plan(
    *,
    shard_count: int = 1024,
    searched_shard_count: int = 1024,
    requested_top_k: int = 20,
    per_shard_candidate_multiplier: int = 4,
    average_candidate_bytes: int = 96,
    average_query_terms: int = 4,
    average_postings_per_term_per_shard: int = 50_000,
) -> dict[str, object]:
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")
    if isinstance(searched_shard_count, bool) or searched_shard_count < 1:
        raise ValueError("searched_shard_count must be >= 1")
    if searched_shard_count > shard_count:
        raise ValueError("searched_shard_count must be <= shard_count")
    if isinstance(requested_top_k, bool) or requested_top_k < 1:
        raise ValueError("requested_top_k must be >= 1")
    if isinstance(per_shard_candidate_multiplier, bool) or per_shard_candidate_multiplier < 1:
        raise ValueError("per_shard_candidate_multiplier must be >= 1")
    if isinstance(average_candidate_bytes, bool) or average_candidate_bytes < 1:
        raise ValueError("average_candidate_bytes must be >= 1")
    if isinstance(average_query_terms, bool) or average_query_terms < 1:
        raise ValueError("average_query_terms must be >= 1")
    if isinstance(average_postings_per_term_per_shard, bool) or average_postings_per_term_per_shard < 1:
        raise ValueError("average_postings_per_term_per_shard must be >= 1")

    per_shard_candidate_count = requested_top_k * per_shard_candidate_multiplier
    coordinator_candidate_count = searched_shard_count * per_shard_candidate_count
    coordinator_heap_bytes = coordinator_candidate_count * average_candidate_bytes
    estimated_postings_examined = searched_shard_count * average_query_terms * average_postings_per_term_per_shard

    return {
        "profile": "lucene-tantivy-inspired-search-query-fanout-plan-v1",
        "source": "search.indexing.search_query_fanout_capacity_plan",
        "query_model": "scatter_gather_shard_top_k_merge",
        "sharding": {
            "shard_count": shard_count,
            "searched_shard_count": searched_shard_count,
            "searched_shard_fraction": round(searched_shard_count / shard_count, 6),
            "routing_hint": "topic_or_time_partition_can_reduce_fanout",
        },
        "top_k": {
            "requested_top_k": requested_top_k,
            "per_shard_candidate_multiplier": per_shard_candidate_multiplier,
            "per_shard_candidate_count": per_shard_candidate_count,
            "coordinator_candidate_count": coordinator_candidate_count,
            "average_candidate_bytes": average_candidate_bytes,
            "coordinator_heap_bytes": coordinator_heap_bytes,
            "coordinator_heap_mibibytes": round(coordinator_heap_bytes / (1024**2), 3),
        },
        "postings_scan": {
            "average_query_terms": average_query_terms,
            "average_postings_per_term_per_shard": average_postings_per_term_per_shard,
            "estimated_postings_examined": estimated_postings_examined,
        },
        "execution_boundaries": {
            "ranking": "bm25_plus_field_weights_plus_topic_bonus",
            "filters": "doc_values_or_fast_fields_before_top_k_when_available",
            "payload_fetch": "selected_top_k_only",
            "facets": "bounded_result_side_or_index_side_aggregation_future",
        },
        "raw_payload_persisted": False,
        "limitations": [
            "capacity_plan_only",
            "not_runtime_search_backend",
            "not_distributed_query_executor",
            "not_full_bm25_statistics",
            "not_index_side_aggregation",
            "not_payload_fetch_plan",
        ],
    }


def search_routing_partition_capacity_plan(
    *,
    shard_count: int = 1024,
    topic_partition_count: int = 256,
    selected_topic_partition_count: int = 16,
    time_partition_count: int = 365,
    selected_time_partition_count: int = 30,
    language_partition_count: int = 32,
    selected_language_partition_count: int = 4,
    average_shards_per_partition: int = 4,
) -> dict[str, object]:
    _validate_positive_int("shard_count", shard_count)
    _validate_positive_int("topic_partition_count", topic_partition_count)
    _validate_positive_int("selected_topic_partition_count", selected_topic_partition_count)
    _validate_positive_int("time_partition_count", time_partition_count)
    _validate_positive_int("selected_time_partition_count", selected_time_partition_count)
    _validate_positive_int("language_partition_count", language_partition_count)
    _validate_positive_int("selected_language_partition_count", selected_language_partition_count)
    _validate_positive_int("average_shards_per_partition", average_shards_per_partition)
    if selected_topic_partition_count > topic_partition_count:
        raise ValueError("selected_topic_partition_count must be <= topic_partition_count")
    if selected_time_partition_count > time_partition_count:
        raise ValueError("selected_time_partition_count must be <= time_partition_count")
    if selected_language_partition_count > language_partition_count:
        raise ValueError("selected_language_partition_count must be <= language_partition_count")

    selected_partition_product = (
        selected_topic_partition_count * selected_time_partition_count * selected_language_partition_count
    )
    estimated_searched_shard_count = min(shard_count, selected_partition_product * average_shards_per_partition)
    estimated_searched_shard_fraction = round(estimated_searched_shard_count / shard_count, 6)
    return {
        "profile": "vespa-opensearch-inspired-search-routing-partition-plan-v1",
        "source": "search.indexing.search_routing_partition_capacity_plan",
        "routing_model": "metadata_partition_pruning_before_scatter_gather",
        "sharding": {
            "shard_count": shard_count,
            "average_shards_per_partition": average_shards_per_partition,
            "baseline_searched_shard_count": shard_count,
            "estimated_searched_shard_count": estimated_searched_shard_count,
            "estimated_searched_shard_fraction": estimated_searched_shard_fraction,
            "estimated_shard_reduction_fraction": round(1.0 - estimated_searched_shard_fraction, 6),
        },
        "partition_filters": {
            "topic": _partition_filter_profile(topic_partition_count, selected_topic_partition_count),
            "time": _partition_filter_profile(time_partition_count, selected_time_partition_count),
            "language": _partition_filter_profile(language_partition_count, selected_language_partition_count),
        },
        "routing_keys": ["topic_partition", "capture_time_bucket", "language"],
        "execution_boundaries": {
            "routing_phase": "metadata_only_partition_pruning",
            "ranking_phase": "scatter_gather_selected_shards_only",
            "payload_fetch": "selected_top_k_only",
        },
        "raw_payload_persisted": False,
        "limitations": [
            "capacity_plan_only",
            "not_runtime_search_backend",
            "not_distributed_query_executor",
            "not_cluster_routing_table",
            "not_index_side_aggregation",
            "not_payload_fetch_plan",
            "raw_urls_not_returned",
        ],
    }


def _validate_positive_int(name: str, value: int) -> None:
    if isinstance(value, bool) or value < 1:
        raise ValueError(f"{name} must be >= 1")


def _partition_filter_profile(partition_count: int, selected_partition_count: int) -> dict[str, object]:
    return {
        "partition_count": partition_count,
        "selected_partition_count": selected_partition_count,
        "selected_fraction": round(selected_partition_count / partition_count, 6),
    }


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
    captures = _recent_capture_rows(db, limit=limit)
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
    preview = _artifact_preview(storage, artifact)
    return preview["readable_text"] if preview is not None else None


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


def _readable_text_extraction_metadata(artifact_preview: dict[str, object] | None) -> dict[str, object] | None:
    if artifact_preview is None:
        return None
    metadata: dict[str, object] = dict(READABLE_TEXT_EXTRACTION_DESCRIPTOR)
    metadata["readability_signal"] = artifact_preview["readability_signal"]
    return metadata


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
