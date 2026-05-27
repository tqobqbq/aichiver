from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
import hashlib
import json
import secrets
from urllib import error as urllib_error
from urllib import request as urllib_request
from urllib.parse import ParseResult, urlparse

from sqlalchemy import and_, func
from sqlalchemy.orm import Session

from webarchiver.db.models import (
    CaptureSearchDocument,
    GeneratedSiteCrawlerPayload,
    GetArtifact,
    GetCapture,
    PostCapture,
    SearchIndexAlertNotification,
    SearchIndexWorkerFleetRecommendation,
    SearchIndexWorkerFleetTarget,
    SearchIndexWorkerLease,
    SearchIndexWorkItem,
    TopicFrontierState,
    Url,
)
from webarchiver.extract.page_type_classifier import classify_page_type
from webarchiver.readable_text import READABLE_TEXT_EXTRACTION_DESCRIPTOR, readability_signal, readable_text_preview
from webarchiver.storage.factory import build_artifact_storage

_SEARCH_ARTIFACT_PREVIEW_BYTES = 65536
_SEARCH_STORED_TEXT_MAX_CHARS = 8192
_SEARCH_DOCUMENT_STORAGE_PROFILE = "tantivy-inspired-indexed-vs-stored-text-v1"
DEFAULT_FTS_CONFIG = "english"
GENERATED_SITE_PAYLOAD_SEARCH_KIND = "site_payload"
_SEARCH_WORK_ITEM_RUNBOOK_ACTIONS = {
    "queue.pending_due_work_items": {
        "recommended_action": "start_or_scale_search_index_work_item_consumers",
        "operator_steps": [
            "check_search_index_work_item_daemon_process_count",
            "run_search_index_work_queue_lag_profile",
            "increase_search_index_work_item_max_work_items_per_tick_if_capacity_allows",
        ],
        "related_cli": [
            "search-index-work-item-daemon",
            "search-index-work-queue-lag-profile",
        ],
        "related_api": [
            "GET /api/search/work-queue-lag-profile",
        ],
    },
    "queue.oldest_due_age_seconds": {
        "recommended_action": "reduce_search_index_queue_age",
        "operator_steps": [
            "run_search_index_work_queue_lag_profile",
            "check_search_index_work_item_daemon_tick_errors",
            "start_additional_search_index_work_item_consumers_if_safe",
        ],
        "related_cli": [
            "search-index-work-queue-lag-profile",
            "search-index-work-item-daemon",
        ],
        "related_api": [
            "GET /api/search/work-queue-lag-profile",
        ],
    },
    "queue.retry_pending_work_items": {
        "recommended_action": "inspect_retrying_search_index_work_items",
        "operator_steps": [
            "run_search_index_work_queue_lag_profile",
            "review_low_cardinality_last_error_kind_counts",
            "fix_payload_or_index_writer_failures_before_scaling_consumers",
        ],
        "related_cli": [
            "search-index-work-queue-lag-profile",
            "search-index-work-item",
        ],
        "related_api": [
            "GET /api/search/work-queue-lag-profile",
        ],
    },
    "queue.expired_claimed_work_items": {
        "recommended_action": "reclaim_expired_search_index_work_item_claims",
        "operator_steps": [
            "run_search_index_work_item_reclaim",
            "check_worker_visibility_timeout_and_processing_duration",
            "review_worker_crash_or_shutdown_events",
        ],
        "related_cli": [
            "search-index-work-item-reclaim",
            "search-index-work-item-liveness-profile",
        ],
        "related_api": [
            "POST /api/search/work-item-reclaim",
            "GET /api/search/work-item-liveness-profile",
        ],
    },
    "worker_liveness.expiring_soon_claimed_work_items": {
        "recommended_action": "renew_or_finish_expiring_search_index_work_item_claims",
        "operator_steps": [
            "check_claimed_work_item_processing_duration",
            "renew_valid_long_running_claims",
            "reduce_work_item_payload_preview_or_batch_size_if_needed",
        ],
        "related_cli": [
            "search-index-work-item-renew",
            "search-index-work-item-liveness-profile",
        ],
        "related_api": [
            "POST /api/search/work-item-renew",
            "GET /api/search/work-item-liveness-profile",
        ],
    },
    "worker_liveness.expired_claimed_work_items": {
        "recommended_action": "reclaim_expired_search_index_work_item_claims",
        "operator_steps": [
            "run_search_index_work_item_reclaim",
            "check_worker_crash_or_shutdown_events",
            "consider_shorter_retry_delay_after_reclaim",
        ],
        "related_cli": [
            "search-index-work-item-reclaim",
            "search-index-work-item-liveness-profile",
        ],
        "related_api": [
            "POST /api/search/work-item-reclaim",
            "GET /api/search/work-item-liveness-profile",
        ],
    },
    "worker_liveness.missing_lease_claimed_work_items": {
        "recommended_action": "inspect_claim_lifecycle_metadata_consistency",
        "operator_steps": [
            "run_search_index_work_item_liveness_profile",
            "reclaim_rows_with_invalid_claim_metadata_after_review",
            "check_recent_claim_next_and_process_claimed_call_paths",
        ],
        "related_cli": [
            "search-index-work-item-liveness-profile",
            "search-index-work-item-reclaim",
        ],
        "related_api": [
            "GET /api/search/work-item-liveness-profile",
            "POST /api/search/work-item-reclaim",
        ],
    },
    "worker_liveness.stale_heartbeat_claimed_work_items": {
        "recommended_action": "check_search_index_worker_process_and_heartbeat_calls",
        "operator_steps": [
            "check_worker_process_health",
            "run_search_index_work_item_liveness_profile",
            "verify_heartbeat_or_renewal_is_called_during_long_work_items",
        ],
        "related_cli": [
            "search-index-work-item-heartbeat",
            "search-index-work-item-liveness-profile",
        ],
        "related_api": [
            "POST /api/search/work-item-heartbeat",
            "GET /api/search/work-item-liveness-profile",
        ],
    },
    "worker_liveness.missing_heartbeat_claimed_work_items": {
        "recommended_action": "add_or_verify_search_index_work_item_heartbeat_calls",
        "operator_steps": [
            "verify_workers_call_heartbeat_after_claim",
            "run_search_index_work_item_liveness_profile",
            "reclaim_expired_claims_if_workers_are_dead",
        ],
        "related_cli": [
            "search-index-work-item-heartbeat",
            "search-index-work-item-reclaim",
        ],
        "related_api": [
            "POST /api/search/work-item-heartbeat",
            "POST /api/search/work-item-reclaim",
        ],
    },
    "worker_liveness.oldest_expired_lease_age_seconds": {
        "recommended_action": "prioritize_oldest_expired_search_index_work_item_claims",
        "operator_steps": [
            "run_search_index_work_item_reclaim",
            "check_background_maintenance_search_index_work_item_reclaim_health",
            "review_visibility_timeout_against_processing_time",
        ],
        "related_cli": [
            "search-index-work-item-reclaim",
            "search-index-work-item-liveness-profile",
        ],
        "related_api": [
            "POST /api/search/work-item-reclaim",
            "GET /api/search/work-item-liveness-profile",
        ],
    },
}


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
            "not_warc_wacz_export",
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


def enqueue_capture_search_index_work_item(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
    source: str = "manual_enqueue",
    max_attempts: int = 3,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_kind = _required_capture_kind(capture_kind)
    normalized_capture_id = _required_positive_int(capture_id, field_name="capture_id")
    normalized_source = _required_queue_text(source, field_name="source", max_length=64)
    if isinstance(max_attempts, bool) or max_attempts < 1 or max_attempts > 100:
        raise ValueError("max_attempts must be between 1 and 100")
    enqueue_now = now or datetime.now(timezone.utc)
    queue_key = _search_index_queue_key(capture_kind=normalized_kind, capture_id=normalized_capture_id)
    existing = db.query(SearchIndexWorkItem).filter(SearchIndexWorkItem.queue_key == queue_key).one_or_none()
    if existing is not None:
        return {
            "profile": "search-index-work-queue-enqueue-v1",
            "source": "search_index_work_items",
            "enqueue_result": "skipped_existing_work_item",
            "queue_key": queue_key,
            "work_item_id": getattr(existing, "id", None),
            "capture_kind": normalized_kind,
            "capture_id": normalized_capture_id,
            "status": getattr(existing, "status", None),
            "enqueued_work_item_count": 0,
            "skipped_existing_work_item_count": 1,
            "limitations": _search_index_work_queue_limitations(),
        }
    row = SearchIndexWorkItem(
        queue_key=queue_key,
        capture_kind=normalized_kind,
        capture_id=normalized_capture_id,
        source=normalized_source,
        status="pending",
        attempt_count=0,
        max_attempts=max_attempts,
        next_attempt_at=enqueue_now,
        work_item_json={
            "profile": "search-index-work-item-v1",
            "capture_kind": normalized_kind,
            "capture_id": normalized_capture_id,
            "source": normalized_source,
            "raw_url_persisted": False,
            "payload_bytes_persisted": False,
            "artifact_path_persisted": False,
        },
    )
    db.add(row)
    db.flush()
    return {
        "profile": "search-index-work-queue-enqueue-v1",
        "source": "search_index_work_items",
        "enqueue_result": "enqueued",
        "queue_key": queue_key,
        "work_item_id": getattr(row, "id", None),
        "capture_kind": normalized_kind,
        "capture_id": normalized_capture_id,
        "status": "pending",
        "enqueued_work_item_count": 1,
        "skipped_existing_work_item_count": 0,
        "limitations": _search_index_work_queue_limitations(),
    }


def claim_next_search_index_work_item(
    db: Session,
    *,
    worker_id: str,
    visibility_timeout_seconds: int = 300,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_worker_id = _required_queue_text(worker_id, field_name="worker_id", max_length=255)
    if isinstance(visibility_timeout_seconds, bool) or not 1 <= visibility_timeout_seconds <= 3600:
        raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
    claim_now = now or datetime.now(timezone.utc)
    lease_expires_at = claim_now + timedelta(seconds=visibility_timeout_seconds)
    rows = list(
        db.query(SearchIndexWorkItem)
        .filter(
            SearchIndexWorkItem.status == "pending",
            SearchIndexWorkItem.next_attempt_at <= claim_now,
        )
        .order_by(SearchIndexWorkItem.next_attempt_at.asc(), SearchIndexWorkItem.id.asc())
        .with_for_update(skip_locked=True)
        .limit(1)
        .all()
    )
    row = rows[0] if rows else None
    if row is None:
        return _search_index_work_item_claim_next_response(
            row=None,
            claim_next_result="no_pending_work_item",
            worker_id=normalized_worker_id,
            visibility_timeout_seconds=visibility_timeout_seconds,
            claim_token=None,
            claim_token_hash_prefix=None,
            claimed_at=claim_now,
            lease_expires_at=lease_expires_at,
        )

    claim_token, claim = _claim_search_index_work_item_row(
        row,
        worker_id=normalized_worker_id,
        claimed_at=claim_now,
        visibility_timeout_seconds=visibility_timeout_seconds,
    )
    db.flush()
    return _search_index_work_item_claim_next_response(
        row=row,
        claim_next_result="claimed",
        worker_id=normalized_worker_id,
        visibility_timeout_seconds=visibility_timeout_seconds,
        claim_token=claim_token,
        claim_token_hash_prefix=claim["claim_token_hash_prefix"],
        claimed_at=claim_now,
        lease_expires_at=row.lease_expires_at,
    )


def process_next_search_index_work_item(
    db: Session,
    *,
    storage: object | None = None,
    worker_id: str,
    visibility_timeout_seconds: int = 300,
    retry_delay_seconds: int = 300,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_worker_id = _required_queue_text(worker_id, field_name="worker_id", max_length=255)
    if isinstance(visibility_timeout_seconds, bool) or not 1 <= visibility_timeout_seconds <= 3600:
        raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
    if isinstance(retry_delay_seconds, bool) or not 0 <= retry_delay_seconds <= 86_400:
        raise ValueError("retry_delay_seconds must be between 0 and 86400")
    run_now = now or datetime.now(timezone.utc)
    row = (
        db.query(SearchIndexWorkItem)
        .filter(
            SearchIndexWorkItem.status == "pending",
            SearchIndexWorkItem.next_attempt_at <= run_now,
        )
        .order_by(SearchIndexWorkItem.next_attempt_at.asc(), SearchIndexWorkItem.id.asc())
        .with_for_update(skip_locked=True)
        .limit(1)
        .one_or_none()
    )
    if row is None:
        return {
            "profile": "search-index-work-item-consumer-run-v1",
            "source": "search_index_work_items",
            "worker_id": normalized_worker_id,
            "queue_consumer_result": "idle",
            "indexed_count": 0,
            "execution_policy": _search_index_work_item_execution_policy(),
            "limitations": _search_index_work_item_consumer_limitations(),
        }
    _claim_token, claim = _claim_search_index_work_item_row(
        row,
        worker_id=normalized_worker_id,
        claimed_at=run_now,
        visibility_timeout_seconds=visibility_timeout_seconds,
    )
    heartbeat = _record_search_index_work_item_heartbeat_metadata(
        row,
        worker_id=normalized_worker_id,
        worker_stage="indexing_document",
        heartbeat_at=run_now,
    )
    capture_kind = _required_capture_kind(getattr(row, "capture_kind", None))
    capture_id = _required_positive_int(getattr(row, "capture_id", None), field_name="capture_id")
    try:
        indexed_count = _index_single_capture_search_document(
            db,
            storage=storage,
            capture_kind=capture_kind,
            capture_id=capture_id,
        )
    except Exception as exc:
        max_attempts = _safe_int(getattr(row, "max_attempts", None)) or 3
        if row.attempt_count >= max_attempts:
            row.status = "failed"
            completion_result = "failed"
        else:
            row.status = "pending"
            completion_result = "retry"
            row.next_attempt_at = run_now + timedelta(seconds=retry_delay_seconds)
        row.claimed_by = None
        row.lease_expires_at = None
        row.last_result_status = "index_error"
        row.last_error_kind = type(exc).__name__[:120]
        row.work_item_json = _search_index_work_item_json(row, result_status="index_error")
        db.flush()
        return {
            "profile": "search-index-work-item-consumer-run-v1",
            "source": "search_index_work_items",
            "worker_id": normalized_worker_id,
            "queue_consumer_result": completion_result,
            "work_item_id": getattr(row, "id", None),
            "capture_kind": capture_kind,
            "capture_id": capture_id,
            "indexed_count": 0,
            "error_kind": type(exc).__name__[:120],
            "claim_token_hash_prefix": claim["claim_token_hash_prefix"],
            "heartbeat": heartbeat,
            "execution_policy": _search_index_work_item_execution_policy(),
            "limitations": _search_index_work_item_consumer_limitations(),
        }
    row.status = "completed"
    row.claimed_by = None
    row.lease_expires_at = None
    row.last_result_status = "indexed" if indexed_count else "capture_missing"
    row.last_error_kind = None
    row.work_item_json = _search_index_work_item_json(row, result_status=row.last_result_status)
    db.flush()
    return {
        "profile": "search-index-work-item-consumer-run-v1",
        "source": "search_index_work_items",
        "worker_id": normalized_worker_id,
        "queue_consumer_result": "completed",
        "work_item_id": getattr(row, "id", None),
        "capture_kind": capture_kind,
        "capture_id": capture_id,
        "indexed_count": indexed_count,
        "claim_token_hash_prefix": claim["claim_token_hash_prefix"],
        "heartbeat": heartbeat,
        "execution_policy": _search_index_work_item_execution_policy(),
        "limitations": _search_index_work_item_consumer_limitations(),
    }


def process_claimed_search_index_work_item(
    db: Session,
    *,
    storage: object | None = None,
    work_item_id: int,
    worker_id: str,
    claim_token: str,
    retry_delay_seconds: int = 300,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_work_item_id = _required_positive_int(work_item_id, field_name="work_item_id")
    normalized_worker_id = _required_queue_text(worker_id, field_name="worker_id", max_length=255)
    normalized_claim_token = _required_queue_text(claim_token, field_name="claim_token", max_length=512)
    if isinstance(retry_delay_seconds, bool) or not 0 <= retry_delay_seconds <= 86_400:
        raise ValueError("retry_delay_seconds must be between 0 and 86400")
    process_now = now or datetime.now(timezone.utc)
    row = (
        db.query(SearchIndexWorkItem)
        .filter(SearchIndexWorkItem.id == normalized_work_item_id)
        .with_for_update()
        .one_or_none()
    )
    if row is None:
        return _search_index_work_item_process_claimed_response(
            row=None,
            process_result="not_found",
            worker_id=normalized_worker_id,
            processed_at=process_now,
            lease_status="unknown",
        )
    lease_status = _search_index_work_item_claim_guard(
        row,
        worker_id=normalized_worker_id,
        claim_token=normalized_claim_token,
        now=process_now,
    )
    if lease_status != "active":
        return _search_index_work_item_process_claimed_response(
            row=row,
            process_result=lease_status,
            worker_id=normalized_worker_id,
            processed_at=process_now,
            lease_status=lease_status,
            claim_token_hash_prefix=_search_index_work_item_claim_token_hash_prefix(row),
        )

    heartbeat = _record_search_index_work_item_heartbeat_metadata(
        row,
        worker_id=normalized_worker_id,
        worker_stage="indexing_document",
        heartbeat_at=process_now,
    )
    capture_kind = _required_capture_kind(getattr(row, "capture_kind", None))
    capture_id = _required_positive_int(getattr(row, "capture_id", None), field_name="capture_id")
    try:
        indexed_count = _index_single_capture_search_document(
            db,
            storage=storage,
            capture_kind=capture_kind,
            capture_id=capture_id,
        )
    except Exception as exc:
        max_attempts = _safe_int(getattr(row, "max_attempts", None)) or 3
        if (_safe_int(getattr(row, "attempt_count", None)) or 0) >= max_attempts:
            row.status = "failed"
            process_result = "failed"
        else:
            row.status = "pending"
            process_result = "retry"
            row.next_attempt_at = process_now + timedelta(seconds=retry_delay_seconds)
        row.claimed_by = None
        row.lease_expires_at = None
        row.last_result_status = "index_error"
        row.last_error_kind = type(exc).__name__[:120]
        row.work_item_json = _search_index_work_item_json(row, result_status="index_error")
        db.flush()
        return _search_index_work_item_process_claimed_response(
            row=row,
            process_result=process_result,
            worker_id=normalized_worker_id,
            processed_at=process_now,
            lease_status="active",
            indexed_count=0,
            error_kind=type(exc).__name__[:120],
            heartbeat=heartbeat,
            claim_token_hash_prefix=_search_index_work_item_claim_token_hash_prefix_from_summary(row),
        )

    row.status = "completed"
    row.claimed_by = None
    row.lease_expires_at = None
    row.last_result_status = "indexed" if indexed_count else "capture_missing"
    row.last_error_kind = None
    row.work_item_json = _search_index_work_item_json(row, result_status=row.last_result_status)
    db.flush()
    return _search_index_work_item_process_claimed_response(
        row=row,
        process_result="completed",
        worker_id=normalized_worker_id,
        processed_at=process_now,
        lease_status="active",
        indexed_count=indexed_count,
        heartbeat=heartbeat,
        claim_token_hash_prefix=_search_index_work_item_claim_token_hash_prefix_from_summary(row),
    )


def search_index_work_queue_lag_profile(
    db: Session,
    *,
    limit: int = 100,
    now: datetime | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    profile_now = now or datetime.now(timezone.utc)
    rows = list(
        db.query(SearchIndexWorkItem)
        .order_by(SearchIndexWorkItem.next_attempt_at.asc().nullslast(), SearchIndexWorkItem.id.asc())
        .limit(limit + 1)
        .all()
    )
    sampled_rows = rows[:limit]
    status_counts: dict[str, int] = {}
    result_status_counts: dict[str, int] = {}
    error_kind_counts: dict[str, int] = {}
    pending_due_count = 0
    pending_delayed_count = 0
    retry_pending_count = 0
    claimed_active_count = 0
    claimed_expired_count = 0
    oldest_due_age_seconds: int | None = None
    oldest_expired_lease_age_seconds: int | None = None
    work_item_profiles: list[dict[str, object]] = []

    for row in sampled_rows:
        status = _text_value(getattr(row, "status", None)) or "unknown"
        status_counts[status] = status_counts.get(status, 0) + 1
        result_status = _text_value(getattr(row, "last_result_status", None))
        if result_status is not None:
            result_status_counts[result_status] = result_status_counts.get(result_status, 0) + 1
        error_kind = _text_value(getattr(row, "last_error_kind", None))
        if error_kind is not None:
            error_kind_counts[error_kind] = error_kind_counts.get(error_kind, 0) + 1

        attempt_count = _safe_int(getattr(row, "attempt_count", None)) or 0
        next_attempt_at = _datetime_or_none(getattr(row, "next_attempt_at", None), reference=profile_now)
        seconds_until_next_attempt = _seconds_until(profile_now, next_attempt_at)
        due_lag_seconds = None
        if status == "pending" and next_attempt_at is not None:
            if next_attempt_at <= profile_now:
                pending_due_count += 1
                due_lag_seconds = max(0, int((profile_now - next_attempt_at).total_seconds()))
                oldest_due_age_seconds = max(oldest_due_age_seconds or 0, due_lag_seconds)
            else:
                pending_delayed_count += 1
            if attempt_count > 0:
                retry_pending_count += 1

        lease_expires_at = _datetime_or_none(getattr(row, "lease_expires_at", None), reference=profile_now)
        lease_status = "not_claimed"
        lease_expired_age_seconds = None
        if status == "claimed":
            if lease_expires_at is not None and lease_expires_at <= profile_now:
                claimed_expired_count += 1
                lease_status = "expired"
                lease_expired_age_seconds = max(0, int((profile_now - lease_expires_at).total_seconds()))
                oldest_expired_lease_age_seconds = max(
                    oldest_expired_lease_age_seconds or 0,
                    lease_expired_age_seconds,
                )
            else:
                claimed_active_count += 1
                lease_status = "active"

        work_item_profiles.append(
            {
                "work_item_id": getattr(row, "id", None),
                "queue_key_hash_prefix": _hash_prefix(getattr(row, "queue_key", None)),
                "capture_kind": getattr(row, "capture_kind", None),
                "capture_id": getattr(row, "capture_id", None),
                "source": getattr(row, "source", None),
                "status": status,
                "attempt_count": attempt_count,
                "max_attempts": _safe_int(getattr(row, "max_attempts", None)),
                "seconds_until_next_attempt": seconds_until_next_attempt,
                "due_lag_seconds": due_lag_seconds,
                "lease_status": lease_status,
                "lease_expired_age_seconds": lease_expired_age_seconds,
                "last_result_status": result_status,
                "last_error_kind": error_kind,
                "raw_url_returned": False,
                "payload_bytes_returned": False,
                "artifact_path_returned": False,
            }
        )

    return {
        "profile": "search-index-work-queue-lag-profile-v1",
        "source": "search_index_work_items",
        "as_of": profile_now.isoformat(),
        "sample_coverage": {
            "limit": limit,
            "sampled_work_item_count": len(sampled_rows),
            "work_item_sample_truncated": len(rows) > limit,
        },
        "queue_status_counts": status_counts,
        "result_status_counts": result_status_counts,
        "error_kind_counts": error_kind_counts,
        "lag_summary": {
            "pending_due_count": pending_due_count,
            "pending_delayed_count": pending_delayed_count,
            "retry_pending_count": retry_pending_count,
            "claimed_active_count": claimed_active_count,
            "claimed_expired_count": claimed_expired_count,
            "oldest_due_age_seconds": oldest_due_age_seconds,
            "oldest_expired_lease_age_seconds": oldest_expired_lease_age_seconds,
        },
        "work_item_profiles": work_item_profiles,
        "execution_policy": {
            "metadata_only": True,
            "bounded_queue_sample": True,
            "payload_bytes_read": False,
            "search_document_write": False,
            "queue_mutation": False,
            "raw_urls_returned": False,
        },
        "limitations": [
            "bounded_search_index_work_queue_lag_profile",
            "metadata_only_queue_sample",
            "not_full_queue_scan",
            "not_queue_repair_sweeper",
            "not_worker_liveness_probe",
            "not_distributed_search_backend",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def _severity_for_thresholds(value: int, *, warning_threshold: int, critical_threshold: int) -> str:
    if value >= critical_threshold:
        return "critical"
    if value >= warning_threshold:
        return "warning"
    return "ok"


def _validate_alert_threshold(value: int, *, name: str) -> None:
    if isinstance(value, bool) or value < 0:
        raise ValueError(f"{name} must be >= 0")


def search_index_work_queue_alert_profile(
    db: Session,
    *,
    limit: int = 100,
    pending_due_warning_threshold: int = 1,
    pending_due_critical_threshold: int = 100,
    oldest_due_age_warning_seconds: int = 300,
    oldest_due_age_critical_seconds: int = 1800,
    retry_pending_warning_threshold: int = 1,
    retry_pending_critical_threshold: int = 100,
    claimed_expired_warning_threshold: int = 1,
    claimed_expired_critical_threshold: int = 10,
    now: datetime | None = None,
) -> dict[str, object]:
    thresholds = {
        "pending_due_warning_threshold": pending_due_warning_threshold,
        "pending_due_critical_threshold": pending_due_critical_threshold,
        "oldest_due_age_warning_seconds": oldest_due_age_warning_seconds,
        "oldest_due_age_critical_seconds": oldest_due_age_critical_seconds,
        "retry_pending_warning_threshold": retry_pending_warning_threshold,
        "retry_pending_critical_threshold": retry_pending_critical_threshold,
        "claimed_expired_warning_threshold": claimed_expired_warning_threshold,
        "claimed_expired_critical_threshold": claimed_expired_critical_threshold,
    }
    for name, value in thresholds.items():
        _validate_alert_threshold(value, name=name)
    for warning_name, critical_name in (
        ("pending_due_warning_threshold", "pending_due_critical_threshold"),
        ("oldest_due_age_warning_seconds", "oldest_due_age_critical_seconds"),
        ("retry_pending_warning_threshold", "retry_pending_critical_threshold"),
        ("claimed_expired_warning_threshold", "claimed_expired_critical_threshold"),
    ):
        if thresholds[warning_name] > thresholds[critical_name]:
            raise ValueError(f"{warning_name} must be <= {critical_name}")

    lag_profile = search_index_work_queue_lag_profile(db, limit=limit, now=now)
    lag_summary = lag_profile["lag_summary"]
    assert isinstance(lag_summary, dict)
    alert_specs = [
        (
            "pending_due_work_items",
            int(lag_summary.get("pending_due_count") or 0),
            pending_due_warning_threshold,
            pending_due_critical_threshold,
        ),
        (
            "oldest_due_age_seconds",
            int(lag_summary.get("oldest_due_age_seconds") or 0),
            oldest_due_age_warning_seconds,
            oldest_due_age_critical_seconds,
        ),
        (
            "retry_pending_work_items",
            int(lag_summary.get("retry_pending_count") or 0),
            retry_pending_warning_threshold,
            retry_pending_critical_threshold,
        ),
        (
            "claimed_expired_work_items",
            int(lag_summary.get("claimed_expired_count") or 0),
            claimed_expired_warning_threshold,
            claimed_expired_critical_threshold,
        ),
    ]
    alerts: list[dict[str, object]] = []
    severity_order = {"ok": 0, "warning": 1, "critical": 2}
    alert_status = "ok"
    alert_counts = {"ok": 0, "warning": 0, "critical": 0}
    for alert_name, observed_value, warning_threshold, critical_threshold in alert_specs:
        severity = _severity_for_thresholds(
            observed_value,
            warning_threshold=warning_threshold,
            critical_threshold=critical_threshold,
        )
        alert_counts[severity] += 1
        if severity_order[severity] > severity_order[alert_status]:
            alert_status = severity
        alerts.append(
            {
                "alert_name": alert_name,
                "severity": severity,
                "observed_value": observed_value,
                "warning_threshold": warning_threshold,
                "critical_threshold": critical_threshold,
                "source": "search_index_work_queue_lag_profile",
            }
        )

    return {
        "profile": "search-index-work-queue-alert-profile-v1",
        "source": "search_index_work_items",
        "as_of": lag_profile["as_of"],
        "alert_status": alert_status,
        "alert_counts": alert_counts,
        "alerts": alerts,
        "thresholds": thresholds,
        "sample_coverage": lag_profile["sample_coverage"],
        "queue_status_counts": lag_profile["queue_status_counts"],
        "result_status_counts": lag_profile["result_status_counts"],
        "error_kind_counts": lag_profile["error_kind_counts"],
        "lag_summary": lag_summary,
        "execution_policy": {
            "metadata_only": True,
            "bounded_queue_sample": True,
            "payload_bytes_read": False,
            "search_document_write": False,
            "queue_mutation": False,
            "raw_urls_returned": False,
            "derived_from_lag_profile": True,
        },
        "limitations": [
            "bounded_search_index_work_queue_alert_profile",
            "derived_from_search_index_work_queue_lag_profile",
            "metadata_only_queue_sample",
            "not_prometheus_rule_engine",
            "not_notification_delivery",
            "not_full_queue_scan",
            "not_worker_liveness_probe",
            "not_distributed_search_backend",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def heartbeat_search_index_work_item(
    db: Session,
    *,
    work_item_id: int,
    worker_id: str,
    claim_token: str,
    worker_stage: str = "working",
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_work_item_id = _required_positive_int(work_item_id, field_name="work_item_id")
    normalized_worker_id = _required_queue_text(worker_id, field_name="worker_id", max_length=255)
    normalized_claim_token = _required_queue_text(claim_token, field_name="claim_token", max_length=512)
    normalized_worker_stage = _required_queue_text(worker_stage, field_name="worker_stage", max_length=32)
    heartbeat_at = now or datetime.now(timezone.utc)
    row = (
        db.query(SearchIndexWorkItem)
        .filter(SearchIndexWorkItem.id == normalized_work_item_id)
        .with_for_update()
        .one_or_none()
    )
    if row is None:
        return _search_index_work_item_heartbeat_response(
            work_item_id=normalized_work_item_id,
            worker_id=normalized_worker_id,
            worker_stage=normalized_worker_stage,
            heartbeat_result="not_found",
            heartbeat_at=heartbeat_at,
            lease_status="unknown",
        )
    lease_status = _search_index_work_item_claim_guard(
        row,
        worker_id=normalized_worker_id,
        claim_token=normalized_claim_token,
        now=heartbeat_at,
    )
    if lease_status != "active":
        return _search_index_work_item_heartbeat_response(
            work_item_id=normalized_work_item_id,
            worker_id=normalized_worker_id,
            worker_stage=normalized_worker_stage,
            heartbeat_result=lease_status,
            heartbeat_at=heartbeat_at,
            lease_status=lease_status,
            claim_token_hash_prefix=_search_index_work_item_claim_token_hash_prefix(row),
        )
    heartbeat = _record_search_index_work_item_heartbeat_metadata(
        row,
        worker_id=normalized_worker_id,
        worker_stage=normalized_worker_stage,
        heartbeat_at=heartbeat_at,
    )
    db.flush()
    return _search_index_work_item_heartbeat_response(
        work_item_id=normalized_work_item_id,
        worker_id=normalized_worker_id,
        worker_stage=normalized_worker_stage,
        heartbeat_result="recorded",
        heartbeat_at=heartbeat_at,
        lease_status=lease_status,
        heartbeat=heartbeat,
        claim_token_hash_prefix=_search_index_work_item_claim_token_hash_prefix(row),
    )


def renew_search_index_work_item_claim(
    db: Session,
    *,
    work_item_id: int,
    worker_id: str,
    claim_token: str,
    visibility_timeout_seconds: int = 300,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_work_item_id = _required_positive_int(work_item_id, field_name="work_item_id")
    normalized_worker_id = _required_queue_text(worker_id, field_name="worker_id", max_length=255)
    normalized_claim_token = _required_queue_text(claim_token, field_name="claim_token", max_length=512)
    if isinstance(visibility_timeout_seconds, bool) or not 1 <= visibility_timeout_seconds <= 3600:
        raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
    renewed_at = now or datetime.now(timezone.utc)
    row = (
        db.query(SearchIndexWorkItem)
        .filter(SearchIndexWorkItem.id == normalized_work_item_id)
        .with_for_update()
        .one_or_none()
    )
    if row is None:
        return _search_index_work_item_renewal_response(
            row=None,
            renewal_result="not_found",
            worker_id=normalized_worker_id,
            renewed_at=renewed_at,
            lease_status="unknown",
            visibility_timeout_seconds=visibility_timeout_seconds,
        )
    lease_status = _search_index_work_item_claim_guard(
        row,
        worker_id=normalized_worker_id,
        claim_token=normalized_claim_token,
        now=renewed_at,
    )
    if lease_status != "active":
        return _search_index_work_item_renewal_response(
            row=row,
            renewal_result=lease_status,
            worker_id=normalized_worker_id,
            renewed_at=renewed_at,
            lease_status=lease_status,
            visibility_timeout_seconds=visibility_timeout_seconds,
            claim_token_hash_prefix=_search_index_work_item_claim_token_hash_prefix(row),
        )
    row.lease_expires_at = renewed_at + timedelta(seconds=visibility_timeout_seconds)
    renewal = _record_search_index_work_item_renewal_metadata(
        row,
        worker_id=normalized_worker_id,
        renewed_at=renewed_at,
        lease_expires_at=row.lease_expires_at,
        visibility_timeout_seconds=visibility_timeout_seconds,
    )
    db.flush()
    return _search_index_work_item_renewal_response(
        row=row,
        renewal_result="renewed",
        worker_id=normalized_worker_id,
        renewed_at=renewed_at,
        lease_status="active",
        visibility_timeout_seconds=visibility_timeout_seconds,
        renewal=renewal,
        claim_token_hash_prefix=_search_index_work_item_claim_token_hash_prefix(row),
    )


def search_index_work_item_liveness_profile(
    db: Session,
    *,
    limit: int = 100,
    expiring_soon_seconds: int = 60,
    heartbeat_stale_after_seconds: int = 120,
    now: datetime | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    if isinstance(expiring_soon_seconds, bool) or not 0 <= expiring_soon_seconds <= 86_400:
        raise ValueError("expiring_soon_seconds must be between 0 and 86400")
    if isinstance(heartbeat_stale_after_seconds, bool) or not 1 <= heartbeat_stale_after_seconds <= 86_400:
        raise ValueError("heartbeat_stale_after_seconds must be between 1 and 86400")
    profile_now = now or datetime.now(timezone.utc)
    rows = list(
        db.query(SearchIndexWorkItem)
        .filter(SearchIndexWorkItem.status == "claimed")
        .order_by(SearchIndexWorkItem.lease_expires_at.asc().nullslast(), SearchIndexWorkItem.id.asc())
        .limit(limit + 1)
        .all()
    )
    claimed_rows = [row for row in rows if _text_value(getattr(row, "status", None)) == "claimed"]
    sampled_rows = claimed_rows[:limit]
    lease_status_counts: dict[str, int] = {}
    heartbeat_status_counts: dict[str, int] = {
        "active_heartbeat": 0,
        "stale_heartbeat": 0,
        "missing_heartbeat": 0,
    }
    heartbeat_stage_counts: dict[str, int] = {}
    worker_profiles_by_id: dict[str, dict[str, object]] = {}
    work_item_profiles: list[dict[str, object]] = []
    active_lease_count = 0
    expiring_soon_lease_count = 0
    expired_lease_count = 0
    missing_lease_count = 0
    oldest_expired_lease_age_seconds: int | None = None
    soonest_lease_seconds: int | None = None
    latest_heartbeat_at: datetime | None = None
    claim_token_guarded_count = 0
    missing_claim_token_count = 0

    for row in sampled_rows:
        worker_id = _text_value(getattr(row, "claimed_by", None)) or "unknown"
        lease_expires_at = _datetime_or_none(getattr(row, "lease_expires_at", None), reference=profile_now)
        seconds_until_lease_expires = _seconds_until(profile_now, lease_expires_at)
        expired_lease_age_seconds = None
        if lease_expires_at is None:
            lease_status = "missing_lease"
            missing_lease_count += 1
        elif lease_expires_at <= profile_now:
            lease_status = "expired"
            expired_lease_count += 1
            expired_lease_age_seconds = max(0, int((profile_now - lease_expires_at).total_seconds()))
            oldest_expired_lease_age_seconds = max(
                oldest_expired_lease_age_seconds or 0,
                expired_lease_age_seconds,
            )
        else:
            active_lease_count += 1
            seconds_until = max(0, int((lease_expires_at - profile_now).total_seconds()))
            soonest_lease_seconds = (
                seconds_until
                if soonest_lease_seconds is None
                else min(soonest_lease_seconds, seconds_until)
            )
            if seconds_until <= expiring_soon_seconds:
                lease_status = "expiring_soon"
                expiring_soon_lease_count += 1
            else:
                lease_status = "active"
        lease_status_counts[lease_status] = lease_status_counts.get(lease_status, 0) + 1
        worker_profile = worker_profiles_by_id.setdefault(
            worker_id,
            {
                "worker_id": worker_id,
                "claimed_work_item_count": 0,
                "active_lease_count": 0,
                "expiring_soon_lease_count": 0,
                "expired_lease_count": 0,
                "missing_lease_count": 0,
                "active_heartbeat_count": 0,
                "stale_heartbeat_count": 0,
                "missing_heartbeat_count": 0,
                "claim_token_guarded_count": 0,
                "missing_claim_token_count": 0,
                "capture_kind_counts": {},
                "heartbeat_stage_counts": {},
                "oldest_expired_lease_age_seconds": None,
                "soonest_lease_seconds": None,
            },
        )
        worker_profile["claimed_work_item_count"] = int(worker_profile["claimed_work_item_count"]) + 1
        if lease_status in {"active", "expiring_soon"}:
            worker_profile["active_lease_count"] = int(worker_profile["active_lease_count"]) + 1
        if lease_status == "expiring_soon":
            worker_profile["expiring_soon_lease_count"] = int(worker_profile["expiring_soon_lease_count"]) + 1
        if lease_status == "expired":
            worker_profile["expired_lease_count"] = int(worker_profile["expired_lease_count"]) + 1
            existing_oldest = _safe_int(worker_profile.get("oldest_expired_lease_age_seconds"))
            worker_profile["oldest_expired_lease_age_seconds"] = max(
                existing_oldest or 0,
                expired_lease_age_seconds or 0,
            )
        if lease_status == "missing_lease":
            worker_profile["missing_lease_count"] = int(worker_profile["missing_lease_count"]) + 1
        claim_token_hash_prefix = _search_index_work_item_claim_token_hash_prefix(row)
        if claim_token_hash_prefix is None:
            missing_claim_token_count += 1
            worker_profile["missing_claim_token_count"] = int(worker_profile["missing_claim_token_count"]) + 1
            claim_token_status = "missing_claim_token"
        else:
            claim_token_guarded_count += 1
            worker_profile["claim_token_guarded_count"] = int(worker_profile["claim_token_guarded_count"]) + 1
            claim_token_status = "claim_token_guarded"
        if seconds_until_lease_expires is not None and seconds_until_lease_expires >= 0:
            existing_soonest = _safe_int(worker_profile.get("soonest_lease_seconds"))
            worker_profile["soonest_lease_seconds"] = (
                seconds_until_lease_expires
                if existing_soonest is None
                else min(existing_soonest, seconds_until_lease_expires)
            )
        capture_kind = _text_value(getattr(row, "capture_kind", None)) or "unknown"
        capture_kind_counts = worker_profile["capture_kind_counts"]
        assert isinstance(capture_kind_counts, dict)
        capture_kind_counts[capture_kind] = int(capture_kind_counts.get(capture_kind, 0)) + 1
        heartbeat = _search_index_work_item_last_heartbeat_metadata(row, reference=profile_now)
        heartbeat_at = heartbeat.get("heartbeat_at") if isinstance(heartbeat, dict) else None
        worker_stage = _text_value(heartbeat.get("worker_stage") if isinstance(heartbeat, dict) else None)
        heartbeat_age_seconds = (
            max(0, int((profile_now - heartbeat_at).total_seconds())) if isinstance(heartbeat_at, datetime) else None
        )
        if heartbeat_age_seconds is None:
            heartbeat_status = "missing_heartbeat"
        elif heartbeat_age_seconds > heartbeat_stale_after_seconds:
            heartbeat_status = "stale_heartbeat"
        else:
            heartbeat_status = "active_heartbeat"
        heartbeat_status_counts[heartbeat_status] = heartbeat_status_counts.get(heartbeat_status, 0) + 1
        if heartbeat_status == "active_heartbeat":
            worker_profile["active_heartbeat_count"] = int(worker_profile["active_heartbeat_count"]) + 1
        elif heartbeat_status == "stale_heartbeat":
            worker_profile["stale_heartbeat_count"] = int(worker_profile["stale_heartbeat_count"]) + 1
        else:
            worker_profile["missing_heartbeat_count"] = int(worker_profile["missing_heartbeat_count"]) + 1
        if isinstance(heartbeat_at, datetime) and (latest_heartbeat_at is None or heartbeat_at > latest_heartbeat_at):
            latest_heartbeat_at = heartbeat_at
        if worker_stage is not None:
            heartbeat_stage_counts[worker_stage] = heartbeat_stage_counts.get(worker_stage, 0) + 1
            worker_heartbeat_stage_counts = worker_profile["heartbeat_stage_counts"]
            assert isinstance(worker_heartbeat_stage_counts, dict)
            worker_heartbeat_stage_counts[worker_stage] = int(worker_heartbeat_stage_counts.get(worker_stage, 0)) + 1
        work_item_profiles.append(
            {
                "work_item_id": getattr(row, "id", None),
                "queue_key_hash_prefix": _hash_prefix(getattr(row, "queue_key", None)),
                "worker_id": worker_id,
                "capture_kind": capture_kind,
                "capture_id": getattr(row, "capture_id", None),
                "attempt_count": _safe_int(getattr(row, "attempt_count", None)) or 0,
                "max_attempts": _safe_int(getattr(row, "max_attempts", None)),
                "lease_status": lease_status,
                "seconds_until_lease_expires": seconds_until_lease_expires,
                "expired_lease_age_seconds": expired_lease_age_seconds,
                "heartbeat_status": heartbeat_status,
                "heartbeat_age_seconds": heartbeat_age_seconds,
                "heartbeat_at": heartbeat_at.isoformat() if isinstance(heartbeat_at, datetime) else None,
                "worker_stage": worker_stage,
                "claim_token_status": claim_token_status,
                "claim_token_hash_prefix": claim_token_hash_prefix,
                "raw_url_returned": False,
                "payload_bytes_returned": False,
                "artifact_path_returned": False,
            }
        )

    worker_profiles = sorted(worker_profiles_by_id.values(), key=lambda profile: str(profile["worker_id"]))
    return {
        "profile": "search-index-work-item-liveness-profile-v1",
        "source": "search_index_work_items",
        "as_of": profile_now.isoformat(),
        "sample_coverage": {
            "limit": limit,
            "claimed_work_item_sampled_count": len(sampled_rows),
            "claimed_work_item_sample_truncated": len(claimed_rows) > limit,
        },
        "liveness_summary": {
            "claimed_work_item_count": len(sampled_rows),
            "worker_count": len(worker_profiles),
            "active_lease_count": active_lease_count,
            "expiring_soon_lease_count": expiring_soon_lease_count,
            "expired_lease_count": expired_lease_count,
            "missing_lease_count": missing_lease_count,
            "oldest_expired_lease_age_seconds": oldest_expired_lease_age_seconds,
            "soonest_lease_seconds": soonest_lease_seconds,
            "expiring_soon_seconds": expiring_soon_seconds,
            "active_heartbeat_count": heartbeat_status_counts.get("active_heartbeat", 0),
            "stale_heartbeat_count": heartbeat_status_counts.get("stale_heartbeat", 0),
            "missing_heartbeat_count": heartbeat_status_counts.get("missing_heartbeat", 0),
            "heartbeat_stale_after_seconds": heartbeat_stale_after_seconds,
            "latest_heartbeat_at": latest_heartbeat_at.isoformat() if latest_heartbeat_at is not None else None,
            "claim_token_guarded_count": claim_token_guarded_count,
            "missing_claim_token_count": missing_claim_token_count,
        },
        "lease_status_counts": lease_status_counts,
        "heartbeat_status_counts": heartbeat_status_counts,
        "heartbeat_stage_counts": heartbeat_stage_counts,
        "worker_profiles": worker_profiles,
        "work_item_profiles": work_item_profiles,
        "execution_policy": {
            "metadata_only": True,
            "bounded_claimed_work_item_scan": True,
            "heartbeat_metadata_only": True,
            "payload_bytes_read": False,
            "search_document_write": False,
            "queue_mutation": False,
            "raw_urls_returned": False,
        },
        "limitations": [
            "search_index_work_item_liveness_profile",
            "metadata_only_liveness_profile",
            "bounded_claimed_work_item_scan",
            "heartbeat_metadata_only",
            "claim_lease_metadata_only",
            "not_worker_process_probe",
            "not_background_heartbeat_loop",
            "not_distributed_search_backend",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def acquire_search_index_worker_lease(
    db: Session,
    *,
    worker_id: str,
    worker_group: str = "default",
    lease_duration_seconds: int = 30,
    heartbeat_interval_seconds: int = 10,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_worker_id = _required_queue_text(worker_id, field_name="worker_id", max_length=255)
    normalized_worker_group = _required_queue_text(worker_group, field_name="worker_group", max_length=96)
    if isinstance(lease_duration_seconds, bool) or not 1 <= lease_duration_seconds <= 3600:
        raise ValueError("lease_duration_seconds must be between 1 and 3600")
    if isinstance(heartbeat_interval_seconds, bool) or not 1 <= heartbeat_interval_seconds <= 3600:
        raise ValueError("heartbeat_interval_seconds must be between 1 and 3600")
    if heartbeat_interval_seconds > lease_duration_seconds:
        raise ValueError("heartbeat_interval_seconds must be <= lease_duration_seconds")
    lease_now = now or datetime.now(timezone.utc)
    worker_hash_prefix = _hash_prefix(normalized_worker_id) or ""
    expires_at = lease_now + timedelta(seconds=lease_duration_seconds)
    row = (
        db.query(SearchIndexWorkerLease)
        .filter(
            SearchIndexWorkerLease.worker_group == normalized_worker_group,
            SearchIndexWorkerLease.worker_id == normalized_worker_id,
        )
        .one_or_none()
    )
    if row is not None and (
        _text_value(getattr(row, "worker_group", None)) != normalized_worker_group
        or _text_value(getattr(row, "worker_id", None)) != normalized_worker_id
    ):
        row = None
    previous_generation = _safe_int(getattr(row, "lease_generation", None)) if row is not None else None
    previous_status = _text_value(getattr(row, "status", None)) if row is not None else None
    if row is None:
        row = SearchIndexWorkerLease(
            worker_id=normalized_worker_id,
            worker_id_hash_prefix=worker_hash_prefix,
            worker_group=normalized_worker_group,
            lease_generation=1,
            status="active",
            acquired_at=lease_now,
            renewed_at=lease_now,
            expires_at=expires_at,
            lease_duration_seconds=lease_duration_seconds,
            heartbeat_interval_seconds=heartbeat_interval_seconds,
            transition_count=0,
            worker_json={},
        )
        db.add(row)
    else:
        row.worker_id_hash_prefix = worker_hash_prefix
        row.lease_generation = (_safe_int(getattr(row, "lease_generation", None)) or 0) + 1
        row.status = "active"
        row.acquired_at = lease_now
        row.renewed_at = lease_now
        row.expires_at = expires_at
        row.lease_duration_seconds = lease_duration_seconds
        row.heartbeat_interval_seconds = heartbeat_interval_seconds
        row.transition_count = (_safe_int(getattr(row, "transition_count", None)) or 0) + 1
    row.worker_json = _search_index_worker_lease_metadata(
        row,
        event_status="acquired",
        observed_at=lease_now,
        previous_generation=previous_generation,
        previous_status=previous_status,
    )
    db.flush()
    return _search_index_worker_lease_response(
        row,
        result="acquired",
        observed_at=lease_now,
        previous_generation=previous_generation,
        previous_status=previous_status,
    )


def renew_search_index_worker_lease(
    db: Session,
    *,
    worker_id: str,
    lease_generation: int,
    worker_group: str = "default",
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_worker_id = _required_queue_text(worker_id, field_name="worker_id", max_length=255)
    normalized_worker_group = _required_queue_text(worker_group, field_name="worker_group", max_length=96)
    if isinstance(lease_generation, bool) or not isinstance(lease_generation, int) or lease_generation < 1:
        raise ValueError("lease_generation must be >= 1")
    lease_now = now or datetime.now(timezone.utc)
    row = (
        db.query(SearchIndexWorkerLease)
        .filter(
            SearchIndexWorkerLease.worker_group == normalized_worker_group,
            SearchIndexWorkerLease.worker_id == normalized_worker_id,
            SearchIndexWorkerLease.lease_generation == lease_generation,
            SearchIndexWorkerLease.status == "active",
            SearchIndexWorkerLease.expires_at > lease_now,
        )
        .one_or_none()
    )
    if row is None or not _search_index_worker_lease_matches(
        row,
        worker_id=normalized_worker_id,
        worker_group=normalized_worker_group,
        lease_generation=lease_generation,
        now=lease_now,
    ):
        return {
            "profile": "search-index-worker-lease-renewal-v1",
            "source": "search_index_worker_leases",
            "renewal_result": "not_active",
            "worker_id_hash_prefix": _hash_prefix(normalized_worker_id),
            "worker_group": normalized_worker_group,
            "lease_generation": lease_generation,
            "renewed_at": lease_now.isoformat(),
            "raw_worker_id_returned": False,
            "execution_policy": {
                "lease_mutation": False,
                "raw_worker_id_returned": False,
            },
            "limitations": [
                "matching_active_search_index_worker_lease_required",
                "raw_worker_ids_not_returned",
                "not_worker_process_probe",
            ],
        }
    row.renewed_at = lease_now
    row.expires_at = lease_now + timedelta(seconds=int(getattr(row, "lease_duration_seconds", None) or 30))
    row.worker_json = _search_index_worker_lease_metadata(row, event_status="renewed", observed_at=lease_now)
    db.flush()
    return _search_index_worker_lease_response(row, result="renewed", observed_at=lease_now)


def release_search_index_worker_lease(
    db: Session,
    *,
    worker_id: str,
    lease_generation: int,
    worker_group: str = "default",
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_worker_id = _required_queue_text(worker_id, field_name="worker_id", max_length=255)
    normalized_worker_group = _required_queue_text(worker_group, field_name="worker_group", max_length=96)
    if isinstance(lease_generation, bool) or not isinstance(lease_generation, int) or lease_generation < 1:
        raise ValueError("lease_generation must be >= 1")
    lease_now = now or datetime.now(timezone.utc)
    row = (
        db.query(SearchIndexWorkerLease)
        .filter(
            SearchIndexWorkerLease.worker_group == normalized_worker_group,
            SearchIndexWorkerLease.worker_id == normalized_worker_id,
            SearchIndexWorkerLease.lease_generation == lease_generation,
            SearchIndexWorkerLease.status == "active",
        )
        .one_or_none()
    )
    if row is None or not _search_index_worker_lease_matches(
        row,
        worker_id=normalized_worker_id,
        worker_group=normalized_worker_group,
        lease_generation=lease_generation,
        now=lease_now,
        require_unexpired=False,
    ):
        return {
            "profile": "search-index-worker-lease-release-v1",
            "source": "search_index_worker_leases",
            "lease_result": "not_active",
            "release_result": "not_active",
            "worker_id_hash_prefix": _hash_prefix(normalized_worker_id),
            "worker_group": normalized_worker_group,
            "lease_generation": lease_generation,
            "released_at": lease_now.isoformat(),
            "raw_worker_id_returned": False,
            "execution_policy": {
                "lease_mutation": False,
                "raw_worker_id_returned": False,
            },
            "limitations": [
                "matching_active_search_index_worker_lease_required",
                "search_index_worker_lease_liveness_only",
                "not_work_item_claim",
                "not_worker_process_probe",
                "not_worker_membership_registry",
                "not_exactly_once_worker_runtime",
                "raw_worker_ids_not_returned",
            ],
        }
    previous_status = _text_value(getattr(row, "status", None))
    row.status = "released"
    row.renewed_at = lease_now
    row.expires_at = lease_now
    row.transition_count = (_safe_int(getattr(row, "transition_count", None)) or 0) + 1
    row.worker_json = _search_index_worker_lease_metadata(
        row,
        event_status="released",
        observed_at=lease_now,
        previous_generation=lease_generation,
        previous_status=previous_status,
    )
    db.flush()
    response = _search_index_worker_lease_response(
        row,
        result="released",
        observed_at=lease_now,
        previous_generation=lease_generation,
        previous_status=previous_status,
    )
    response["release_result"] = "released"
    response["released_at"] = lease_now.isoformat()
    return response


def expire_stale_search_index_worker_leases(
    db: Session,
    *,
    limit: int = 100,
    worker_group: str | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    normalized_worker_group = None
    if worker_group is not None:
        normalized_worker_group = _required_queue_text(worker_group, field_name="worker_group", max_length=96)
    expire_now = now or datetime.now(timezone.utc)
    query = db.query(SearchIndexWorkerLease).filter(
        SearchIndexWorkerLease.status == "active",
        SearchIndexWorkerLease.expires_at <= expire_now,
    )
    if normalized_worker_group is not None:
        query = query.filter(SearchIndexWorkerLease.worker_group == normalized_worker_group)
    rows = list(
        query.order_by(SearchIndexWorkerLease.expires_at.asc(), SearchIndexWorkerLease.id.asc())
        .with_for_update(skip_locked=True)
        .limit(limit + 1)
        .all()
    )
    expired_rows = []
    for row in rows:
        row_group = _text_value(getattr(row, "worker_group", None))
        expires_at = _datetime_or_none(getattr(row, "expires_at", None), reference=expire_now)
        if normalized_worker_group is not None and row_group != normalized_worker_group:
            continue
        if _text_value(getattr(row, "status", None)) == "active" and expires_at is not None:
            if expires_at <= expire_now:
                expired_rows.append(row)
    sampled_rows = expired_rows[:limit]
    expired_profiles: list[dict[str, object]] = []
    for row in sampled_rows:
        previous_status = _text_value(getattr(row, "status", None))
        expires_at = _datetime_or_none(getattr(row, "expires_at", None), reference=expire_now)
        expired_lease_age_seconds = None
        if expires_at is not None:
            expired_lease_age_seconds = max(0, int((expire_now - expires_at).total_seconds()))
        row.status = "expired"
        row.transition_count = (_safe_int(getattr(row, "transition_count", None)) or 0) + 1
        row.worker_json = _search_index_worker_lease_metadata(
            row,
            event_status="expired",
            observed_at=expire_now,
            previous_generation=_safe_int(getattr(row, "lease_generation", None)),
            previous_status=previous_status,
        )
        expired_profiles.append(
            {
                "worker_lease_id": getattr(row, "id", None),
                "worker_id_hash_prefix": _text_value(getattr(row, "worker_id_hash_prefix", None))
                or _hash_prefix(getattr(row, "worker_id", None)),
                "worker_group": _text_value(getattr(row, "worker_group", None)),
                "lease_generation": _safe_int(getattr(row, "lease_generation", None)),
                "previous_status": previous_status,
                "status": "expired",
                "expires_at": expires_at.isoformat() if expires_at is not None else None,
                "expired_lease_age_seconds": expired_lease_age_seconds,
                "transition_count": _safe_int(getattr(row, "transition_count", None)) or 0,
                "raw_worker_id_returned": False,
            }
        )
    db.flush()
    return {
        "profile": "search-index-worker-lease-expire-stale-v1",
        "source": "search_index_worker_leases",
        "as_of": expire_now.isoformat(),
        "worker_group_filter": normalized_worker_group,
        "sample_coverage": {
            "limit": limit,
            "expired_worker_lease_sampled_count": len(sampled_rows),
            "expired_worker_lease_sample_truncated": len(expired_rows) > limit,
        },
        "expired_worker_lease_count": len(sampled_rows),
        "expired_lease_profiles": expired_profiles,
        "execution_policy": {
            "metadata_only": True,
            "bounded_stale_worker_lease_scan": True,
            "lease_mutation": True,
            "work_item_claim": False,
            "worker_process_probe": False,
            "raw_worker_id_returned": False,
        },
        "limitations": [
            "bounded_search_index_worker_lease_expire_stale",
            "metadata_only_search_index_worker_lease_scan",
            "search_index_worker_lease_liveness_only",
            "not_work_item_claim",
            "not_worker_process_probe",
            "not_worker_membership_registry",
            "not_autoscaler",
            "not_exactly_once_worker_runtime",
            "raw_worker_ids_not_returned",
        ],
    }


def search_index_worker_lease_liveness_profile(
    db: Session,
    *,
    limit: int = 100,
    worker_group: str | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    normalized_worker_group = None
    if worker_group is not None:
        normalized_worker_group = _required_queue_text(worker_group, field_name="worker_group", max_length=96)
    profile_now = now or datetime.now(timezone.utc)
    query = db.query(SearchIndexWorkerLease)
    if normalized_worker_group is not None:
        query = query.filter(SearchIndexWorkerLease.worker_group == normalized_worker_group)
    rows = list(
        query.order_by(SearchIndexWorkerLease.expires_at.asc(), SearchIndexWorkerLease.id.asc())
        .limit(limit + 1)
        .all()
    )
    if normalized_worker_group is not None:
        rows = [
            row
            for row in rows
            if _text_value(getattr(row, "worker_group", None)) == normalized_worker_group
        ]
    sampled_rows = rows[:limit]
    status_counts: dict[str, int] = {}
    liveness_counts: dict[str, int] = {}
    worker_group_counts: dict[str, int] = {}
    worker_hash_counts: dict[str, int] = {}
    lease_profiles: list[dict[str, object]] = []
    active_worker_count = 0
    expiring_soon_worker_count = 0
    expired_active_worker_count = 0
    latest_renewed_at: datetime | None = None

    for row in sampled_rows:
        status = _text_value(getattr(row, "status", None)) or "unknown"
        status_counts[status] = status_counts.get(status, 0) + 1
        group = _text_value(getattr(row, "worker_group", None)) or "unknown"
        worker_group_counts[group] = worker_group_counts.get(group, 0) + 1
        worker_hash = _text_value(getattr(row, "worker_id_hash_prefix", None)) or (_hash_prefix(getattr(row, "worker_id", None)) or "unknown")
        worker_hash_counts[worker_hash] = worker_hash_counts.get(worker_hash, 0) + 1
        expires_at = _datetime_or_none(getattr(row, "expires_at", None), reference=profile_now)
        renewed_at = _datetime_or_none(getattr(row, "renewed_at", None), reference=profile_now)
        if renewed_at is not None and (latest_renewed_at is None or renewed_at > latest_renewed_at):
            latest_renewed_at = renewed_at
        seconds_until_expiry = _seconds_until(profile_now, expires_at)
        heartbeat_interval = _safe_int(getattr(row, "heartbeat_interval_seconds", None)) or 0
        renewable = status == "active" and expires_at is not None and expires_at > profile_now
        if renewable:
            if seconds_until_expiry is not None and heartbeat_interval > 0 and seconds_until_expiry <= heartbeat_interval:
                liveness = "expiring_soon"
                expiring_soon_worker_count += 1
            else:
                liveness = "active"
                active_worker_count += 1
        elif status == "active":
            liveness = "expired_active"
            expired_active_worker_count += 1
        else:
            liveness = status
        liveness_counts[liveness] = liveness_counts.get(liveness, 0) + 1
        lease_profiles.append(
            {
                "worker_lease_id": getattr(row, "id", None),
                "worker_id_hash_prefix": worker_hash,
                "worker_group": group,
                "lease_generation": _safe_int(getattr(row, "lease_generation", None)),
                "status": status,
                "liveness": liveness,
                "renewable": renewable,
                "renewed_at": renewed_at.isoformat() if renewed_at is not None else None,
                "expires_at": expires_at.isoformat() if expires_at is not None else None,
                "seconds_until_expiry": seconds_until_expiry,
                "heartbeat_interval_seconds": heartbeat_interval,
                "transition_count": _safe_int(getattr(row, "transition_count", None)) or 0,
                "raw_worker_id_returned": False,
            }
        )

    return {
        "profile": "search-index-worker-lease-liveness-profile-v1",
        "source": "search_index_worker_leases",
        "as_of": profile_now.isoformat(),
        "worker_group_filter": normalized_worker_group,
        "sample_coverage": {
            "limit": limit,
            "sampled_worker_lease_count": len(sampled_rows),
            "worker_lease_sample_truncated": len(rows) > limit,
        },
        "liveness_summary": {
            "worker_lease_count": len(sampled_rows),
            "active_worker_count": active_worker_count,
            "expiring_soon_worker_count": expiring_soon_worker_count,
            "expired_active_worker_count": expired_active_worker_count,
            "latest_renewed_at": latest_renewed_at.isoformat() if latest_renewed_at is not None else None,
        },
        "status_counts": status_counts,
        "liveness_counts": liveness_counts,
        "worker_group_counts": worker_group_counts,
        "worker_hash_counts": worker_hash_counts,
        "lease_profiles": lease_profiles,
        "execution_policy": {
            "metadata_only": True,
            "bounded_worker_lease_scan": True,
            "lease_mutation": False,
            "worker_process_probe": False,
            "raw_worker_id_returned": False,
        },
        "limitations": [
            "search_index_worker_lease_liveness_profile",
            "metadata_only_search_index_worker_lease_liveness_profile",
            "bounded_search_index_worker_lease_scan",
            "not_worker_process_probe",
            "not_background_heartbeat_loop",
            "not_worker_membership_registry",
            "not_autoscaler",
            "not_exactly_once_worker_runtime",
            "raw_worker_ids_not_returned",
        ],
    }


def search_index_work_item_worker_fleet_profile(
    db: Session,
    *,
    limit: int = 100,
    expiring_soon_seconds: int = 60,
    heartbeat_stale_after_seconds: int = 120,
    target_ready_backlog_per_worker: int = 50,
    max_recommended_worker_count: int = 1000,
    now: datetime | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    if (
        isinstance(target_ready_backlog_per_worker, bool)
        or not isinstance(target_ready_backlog_per_worker, int)
        or not 1 <= target_ready_backlog_per_worker <= 1_000_000
    ):
        raise ValueError("target_ready_backlog_per_worker must be between 1 and 1000000")
    if (
        isinstance(max_recommended_worker_count, bool)
        or not isinstance(max_recommended_worker_count, int)
        or not 1 <= max_recommended_worker_count <= 100_000
    ):
        raise ValueError("max_recommended_worker_count must be between 1 and 100000")
    profile_now = now or datetime.now(timezone.utc)
    queue_profile = search_index_work_queue_lag_profile(db, limit=limit, now=profile_now)
    liveness_profile = search_index_work_item_liveness_profile(
        db,
        limit=limit,
        expiring_soon_seconds=expiring_soon_seconds,
        heartbeat_stale_after_seconds=heartbeat_stale_after_seconds,
        now=profile_now,
    )
    worker_lease_profile = search_index_worker_lease_liveness_profile(
        db,
        limit=limit,
        now=profile_now,
    )
    lag_summary = queue_profile.get("lag_summary")
    if not isinstance(lag_summary, dict):
        lag_summary = {}
    liveness_summary = liveness_profile.get("liveness_summary")
    if not isinstance(liveness_summary, dict):
        liveness_summary = {}
    worker_lease_summary = worker_lease_profile.get("liveness_summary")
    if not isinstance(worker_lease_summary, dict):
        worker_lease_summary = {}
    pending_due_count = _safe_int(lag_summary.get("pending_due_count")) or 0
    pending_delayed_count = _safe_int(lag_summary.get("pending_delayed_count")) or 0
    retry_pending_count = _safe_int(lag_summary.get("retry_pending_count")) or 0
    claimed_active_count = _safe_int(lag_summary.get("claimed_active_count")) or 0
    claimed_expired_count = _safe_int(lag_summary.get("claimed_expired_count")) or 0
    ready_backlog_count = pending_due_count + claimed_expired_count
    observed_workload_count = ready_backlog_count + claimed_active_count

    worker_profiles = liveness_profile.get("worker_profiles")
    if not isinstance(worker_profiles, list):
        worker_profiles = []
    worker_samples_by_hash: dict[str, dict[str, object]] = {}
    for worker_profile in worker_profiles:
        if not isinstance(worker_profile, dict):
            continue
        worker_hash = _hash_prefix(worker_profile.get("worker_id"))
        if not worker_hash:
            continue
        active_lease_count = _safe_int(worker_profile.get("active_lease_count")) or 0
        expiring_soon_lease_count = _safe_int(worker_profile.get("expiring_soon_lease_count")) or 0
        expired_lease_count = _safe_int(worker_profile.get("expired_lease_count")) or 0
        missing_lease_count = _safe_int(worker_profile.get("missing_lease_count")) or 0
        active_heartbeat_count = _safe_int(worker_profile.get("active_heartbeat_count")) or 0
        stale_heartbeat_count = _safe_int(worker_profile.get("stale_heartbeat_count")) or 0
        missing_heartbeat_count = _safe_int(worker_profile.get("missing_heartbeat_count")) or 0
        claimed_work_item_count = _safe_int(worker_profile.get("claimed_work_item_count")) or 0
        worker_samples_by_hash[worker_hash] = {
            "worker_id_hash_prefix": worker_hash,
            "worker_state": "unknown",
            "worker_observation_sources": ["claimed_work_item_liveness_profile"],
            "claimed_work_item_count": claimed_work_item_count,
            "active_lease_count": active_lease_count,
            "expiring_soon_lease_count": expiring_soon_lease_count,
            "expired_lease_count": expired_lease_count,
            "missing_lease_count": missing_lease_count,
            "active_heartbeat_count": active_heartbeat_count,
            "stale_heartbeat_count": stale_heartbeat_count,
            "missing_heartbeat_count": missing_heartbeat_count,
            "soonest_lease_seconds": _safe_int(worker_profile.get("soonest_lease_seconds")),
            "worker_lease_profile_observed": False,
            "worker_lease_liveness": None,
            "worker_lease_generation": None,
            "worker_lease_seconds_until_expiry": None,
            "raw_worker_id_returned": False,
        }

    worker_lease_profiles = worker_lease_profile.get("lease_profiles")
    if not isinstance(worker_lease_profiles, list):
        worker_lease_profiles = []
    for lease_profile in worker_lease_profiles:
        if not isinstance(lease_profile, dict):
            continue
        worker_hash = _text_value(lease_profile.get("worker_id_hash_prefix"))
        if not worker_hash:
            continue
        sample = worker_samples_by_hash.get(worker_hash)
        if sample is None:
            sample = {
                "worker_id_hash_prefix": worker_hash,
                "worker_state": "unknown",
                "worker_observation_sources": [],
                "claimed_work_item_count": 0,
                "active_lease_count": 0,
                "expiring_soon_lease_count": 0,
                "expired_lease_count": 0,
                "missing_lease_count": 0,
                "active_heartbeat_count": 0,
                "stale_heartbeat_count": 0,
                "missing_heartbeat_count": 0,
                "soonest_lease_seconds": None,
                "worker_lease_profile_observed": False,
                "worker_lease_liveness": None,
                "worker_lease_generation": None,
                "worker_lease_seconds_until_expiry": None,
                "raw_worker_id_returned": False,
            }
            worker_samples_by_hash[worker_hash] = sample
        sources = sample.get("worker_observation_sources")
        if not isinstance(sources, list):
            sources = []
            sample["worker_observation_sources"] = sources
        if "search_index_worker_lease_liveness_profile" not in sources:
            sources.append("search_index_worker_lease_liveness_profile")
        sample["worker_lease_profile_observed"] = True
        sample["worker_lease_liveness"] = _text_value(lease_profile.get("liveness"))
        sample["worker_lease_generation"] = _safe_int(lease_profile.get("lease_generation"))
        sample["worker_lease_seconds_until_expiry"] = _safe_int(lease_profile.get("seconds_until_expiry"))

    worker_samples = list(worker_samples_by_hash.values())
    worker_samples.sort(key=lambda sample: str(sample.get("worker_id_hash_prefix") or ""))
    healthy_worker_count = 0
    degraded_worker_count = 0
    active_worker_count = 0
    worker_lease_observed_worker_count = 0
    worker_lease_active_worker_count = 0
    worker_lease_expiring_soon_worker_count = 0
    worker_lease_expired_active_worker_count = 0
    for sample in worker_samples:
        active_lease_count = _safe_int(sample.get("active_lease_count")) or 0
        expired_lease_count = _safe_int(sample.get("expired_lease_count")) or 0
        missing_lease_count = _safe_int(sample.get("missing_lease_count")) or 0
        active_heartbeat_count = _safe_int(sample.get("active_heartbeat_count")) or 0
        stale_heartbeat_count = _safe_int(sample.get("stale_heartbeat_count")) or 0
        missing_heartbeat_count = _safe_int(sample.get("missing_heartbeat_count")) or 0
        claimed_work_item_count = _safe_int(sample.get("claimed_work_item_count")) or 0
        worker_lease_liveness = _text_value(sample.get("worker_lease_liveness"))
        worker_lease_observed = bool(sample.get("worker_lease_profile_observed"))
        if worker_lease_observed:
            worker_lease_observed_worker_count += 1
        if worker_lease_liveness == "active":
            worker_lease_active_worker_count += 1
        elif worker_lease_liveness == "expiring_soon":
            worker_lease_expiring_soon_worker_count += 1
        elif worker_lease_liveness == "expired_active":
            worker_lease_expired_active_worker_count += 1
        worker_has_active_capacity = worker_lease_liveness in {"active", "expiring_soon"} or active_lease_count > 0
        if worker_has_active_capacity:
            active_worker_count += 1
        worker_state = "healthy"
        if worker_lease_liveness == "expired_active":
            worker_state = "degraded"
        elif expired_lease_count > 0 or missing_lease_count > 0 or stale_heartbeat_count > 0:
            worker_state = "degraded"
        elif claimed_work_item_count > 0 and active_lease_count <= 0:
            worker_state = "degraded"
        elif claimed_work_item_count > 0 and active_heartbeat_count <= 0:
            worker_state = "degraded"
        elif claimed_work_item_count > 0 and missing_heartbeat_count > 0:
            worker_state = "degraded"
        elif not worker_has_active_capacity:
            worker_state = "degraded"
        sample["worker_state"] = worker_state
        if worker_state == "healthy":
            healthy_worker_count += 1
        else:
            degraded_worker_count += 1

    recommended_worker_count = 0
    if observed_workload_count > 0:
        recommended_worker_count = min(
            max_recommended_worker_count,
            max(1, math.ceil(observed_workload_count / target_ready_backlog_per_worker)),
        )
    worker_gap_count = max(0, recommended_worker_count - healthy_worker_count)
    sample_coverage = {
        "queue_sample_coverage": queue_profile.get("sample_coverage"),
        "liveness_sample_coverage": liveness_profile.get("sample_coverage"),
        "worker_lease_sample_coverage": worker_lease_profile.get("sample_coverage"),
    }
    queue_sample = queue_profile.get("sample_coverage")
    liveness_sample = liveness_profile.get("sample_coverage")
    worker_lease_sample = worker_lease_profile.get("sample_coverage")
    sample_truncated = False
    if isinstance(queue_sample, dict):
        sample_truncated = bool(queue_sample.get("work_item_sample_truncated"))
    if isinstance(liveness_sample, dict):
        sample_truncated = sample_truncated or bool(liveness_sample.get("claimed_work_item_sample_truncated"))
    if isinstance(worker_lease_sample, dict):
        sample_truncated = sample_truncated or bool(worker_lease_sample.get("worker_lease_sample_truncated"))

    readiness_reasons: list[str] = []
    if ready_backlog_count > 0 and healthy_worker_count == 0:
        readiness_status = "critical"
        readiness_reasons.append("ready_backlog_without_healthy_workers")
    elif worker_gap_count > 0:
        readiness_status = "warning"
        readiness_reasons.append("healthy_worker_count_below_recommended_count")
    else:
        readiness_status = "ok"
    if degraded_worker_count > 0:
        readiness_reasons.append("degraded_workers_observed")
        if readiness_status == "ok":
            readiness_status = "warning"
    if claimed_expired_count > 0:
        readiness_reasons.append("expired_claims_observed")
        if readiness_status == "ok":
            readiness_status = "warning"
    if sample_truncated:
        readiness_reasons.append("bounded_sample_truncated")
        if readiness_status == "ok":
            readiness_status = "warning"
    if not readiness_reasons:
        readiness_reasons.append("worker_fleet_matches_observed_queue_pressure")

    if readiness_status == "critical":
        recommended_action = "start_search_index_work_item_workers"
    elif worker_gap_count > 0:
        recommended_action = "scale_search_index_work_item_workers"
    elif degraded_worker_count > 0 or claimed_expired_count > 0:
        recommended_action = "inspect_or_reclaim_search_index_work_item_workers"
    else:
        recommended_action = "no_worker_fleet_change"

    return {
        "profile": "search-index-work-item-worker-fleet-profile-v1",
        "source": "search_index_work_items",
        "as_of": profile_now.isoformat(),
        "readiness_status": readiness_status,
        "readiness_reasons": readiness_reasons,
        "fleet_summary": {
            "observed_worker_count": len(worker_samples),
            "active_worker_count": active_worker_count,
            "healthy_worker_count": healthy_worker_count,
            "degraded_worker_count": degraded_worker_count,
            "worker_lease_observed_worker_count": worker_lease_observed_worker_count,
            "worker_lease_active_worker_count": worker_lease_active_worker_count,
            "worker_lease_expiring_soon_worker_count": worker_lease_expiring_soon_worker_count,
            "worker_lease_expired_active_worker_count": worker_lease_expired_active_worker_count,
            "pending_due_count": pending_due_count,
            "pending_delayed_count": pending_delayed_count,
            "retry_pending_count": retry_pending_count,
            "claimed_active_count": claimed_active_count,
            "claimed_expired_count": claimed_expired_count,
            "ready_backlog_count": ready_backlog_count,
            "observed_workload_count": observed_workload_count,
            "target_ready_backlog_per_worker": target_ready_backlog_per_worker,
            "recommended_worker_count": recommended_worker_count,
            "worker_gap_count": worker_gap_count,
            "max_recommended_worker_count": max_recommended_worker_count,
            "sample_truncated": sample_truncated,
        },
        "scaling_recommendation": {
            "recommended_action": recommended_action,
            "recommended_worker_count": recommended_worker_count,
            "healthy_worker_count": healthy_worker_count,
            "worker_gap_count": worker_gap_count,
            "scale_basis": "observed_workload_count_per_target_ready_backlog_per_worker",
        },
        "sample_coverage": sample_coverage,
        "queue_status_counts": queue_profile.get("queue_status_counts"),
        "lease_status_counts": liveness_profile.get("lease_status_counts"),
        "heartbeat_status_counts": liveness_profile.get("heartbeat_status_counts"),
        "worker_lease_liveness_counts": worker_lease_profile.get("liveness_counts"),
        "worker_lease_status_counts": worker_lease_profile.get("status_counts"),
        "worker_samples": worker_samples,
        "execution_policy": {
            "metadata_only": True,
            "bounded_worker_fleet_sample": True,
            "derived_from_queue_lag_profile": True,
            "derived_from_liveness_profile": True,
            "derived_from_worker_lease_liveness_profile": True,
            "payload_bytes_read": False,
            "search_document_write": False,
            "queue_mutation": False,
            "worker_process_probe": False,
            "worker_ids_returned": False,
            "worker_ids_hash_only_returned": True,
            "raw_urls_returned": False,
        },
        "limitations": [
            "search_index_work_item_worker_fleet_profile",
            "bounded_search_index_work_item_worker_fleet_profile",
            "metadata_only_worker_fleet_profile",
            "derived_from_search_index_work_queue_lag_profile",
            "derived_from_search_index_work_item_liveness_profile",
            "derived_from_search_index_worker_lease_liveness_profile",
            "search_index_worker_lease_liveness_only",
            "not_worker_process_probe",
            "not_worker_membership_registry",
            "not_background_heartbeat_loop",
            "not_autoscaler",
            "not_distributed_search_backend",
            "raw_worker_ids_not_returned",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def record_search_index_work_item_worker_fleet_recommendation(
    db: Session,
    *,
    worker_group: str = "default",
    limit: int = 100,
    expiring_soon_seconds: int = 60,
    heartbeat_stale_after_seconds: int = 120,
    target_ready_backlog_per_worker: int = 50,
    max_recommended_worker_count: int = 1000,
    force_record: bool = False,
    now: datetime | None = None,
) -> dict[str, object]:
    recommendation_now = now or datetime.now(timezone.utc)
    normalized_worker_group = _required_queue_text(worker_group, field_name="worker_group", max_length=96)
    if not isinstance(force_record, bool):
        raise ValueError("force_record must be a boolean")
    fleet_profile = search_index_work_item_worker_fleet_profile(
        db,
        limit=limit,
        expiring_soon_seconds=expiring_soon_seconds,
        heartbeat_stale_after_seconds=heartbeat_stale_after_seconds,
        target_ready_backlog_per_worker=target_ready_backlog_per_worker,
        max_recommended_worker_count=max_recommended_worker_count,
        now=recommendation_now,
    )
    readiness_status = _text_value(fleet_profile.get("readiness_status")) or "unknown"
    scaling_recommendation = fleet_profile.get("scaling_recommendation")
    if not isinstance(scaling_recommendation, dict):
        scaling_recommendation = {}
    recommended_action = _text_value(scaling_recommendation.get("recommended_action")) or "unknown"
    recommendation_required = force_record or recommended_action != "no_worker_fleet_change" or readiness_status in {
        "warning",
        "critical",
    }
    compact_payload = _search_worker_fleet_recommendation_payload(
        fleet_profile,
        worker_group=normalized_worker_group,
        recorded_at=recommendation_now,
    )
    if not recommendation_required:
        return {
            "profile": "search-index-work-item-worker-fleet-recommendation-record-v1",
            "source": "search_index_work_item_worker_fleet_profile",
            "recommendation_result": "skipped_no_worker_fleet_change",
            "recorded_recommendation_count": 0,
            "worker_group": normalized_worker_group,
            "readiness_status": readiness_status,
            "recommended_action": recommended_action,
            "recommended_worker_count": _safe_int(scaling_recommendation.get("recommended_worker_count")) or 0,
            "healthy_worker_count": _safe_int(scaling_recommendation.get("healthy_worker_count")) or 0,
            "worker_gap_count": _safe_int(scaling_recommendation.get("worker_gap_count")) or 0,
            "recommendation": compact_payload,
            "execution_policy": _search_worker_fleet_recommendation_execution_policy(ledger_write=False),
            "limitations": _search_worker_fleet_recommendation_limitations(),
        }

    recommendation_key = _search_worker_fleet_recommendation_key(
        worker_group=normalized_worker_group,
        readiness_status=readiness_status,
        recommended_action=recommended_action,
        recommended_worker_count=_safe_int(scaling_recommendation.get("recommended_worker_count")) or 0,
        healthy_worker_count=_safe_int(scaling_recommendation.get("healthy_worker_count")) or 0,
        worker_gap_count=_safe_int(scaling_recommendation.get("worker_gap_count")) or 0,
        now=recommendation_now,
    )
    if _is_sqlalchemy_session(db):
        execution_policy = _search_worker_fleet_recommendation_execution_policy(ledger_write=False)
        execution_policy["removed_ledger_table_query"] = False
        return {
            "profile": "search-index-work-item-worker-fleet-recommendation-record-v1",
            "source": "search_index_work_item_worker_fleet_profile",
            "recommendation_result": "skipped_removed_ledger",
            "recorded_recommendation_count": 0,
            "recommendation_id": None,
            "recommendation_key_hash_prefix": _hash_prefix(recommendation_key),
            "worker_group": normalized_worker_group,
            "readiness_status": readiness_status,
            "recommended_action": recommended_action,
            "recommended_worker_count": _safe_int(scaling_recommendation.get("recommended_worker_count")) or 0,
            "healthy_worker_count": _safe_int(scaling_recommendation.get("healthy_worker_count")) or 0,
            "worker_gap_count": _safe_int(scaling_recommendation.get("worker_gap_count")) or 0,
            "recommendation": compact_payload,
            "ledger_table": None,
            "removed_table": "search_index_worker_fleet_recommendations",
            "removed_ledger_table_query": False,
            "execution_policy": execution_policy,
            "limitations": [
                *_search_worker_fleet_recommendation_limitations(),
                "search_index_worker_fleet_recommendation_ledger_removed",
                "no_persisted_worker_fleet_recommendation_rows",
            ],
        }
    existing = (
        db.query(SearchIndexWorkerFleetRecommendation)
        .filter(SearchIndexWorkerFleetRecommendation.recommendation_key == recommendation_key)
        .one_or_none()
    )
    if existing is not None:
        return {
            "profile": "search-index-work-item-worker-fleet-recommendation-record-v1",
            "source": "search_index_worker_fleet_recommendations",
            "recommendation_result": "skipped_existing_recommendation",
            "recorded_recommendation_count": 0,
            "recommendation_id": getattr(existing, "id", None),
            "recommendation_key_hash_prefix": _hash_prefix(recommendation_key),
            "worker_group": normalized_worker_group,
            "readiness_status": readiness_status,
            "recommended_action": recommended_action,
            "recommended_worker_count": _safe_int(scaling_recommendation.get("recommended_worker_count")) or 0,
            "healthy_worker_count": _safe_int(scaling_recommendation.get("healthy_worker_count")) or 0,
            "worker_gap_count": _safe_int(scaling_recommendation.get("worker_gap_count")) or 0,
            "recommendation": compact_payload,
            "execution_policy": _search_worker_fleet_recommendation_execution_policy(ledger_write=False),
            "limitations": _search_worker_fleet_recommendation_limitations(),
        }

    fleet_summary = fleet_profile.get("fleet_summary")
    if not isinstance(fleet_summary, dict):
        fleet_summary = {}
    row = SearchIndexWorkerFleetRecommendation(
        recommendation_key=recommendation_key,
        worker_group=normalized_worker_group,
        status="recorded",
        readiness_status=readiness_status,
        recommended_action=recommended_action,
        recommended_worker_count=_safe_int(scaling_recommendation.get("recommended_worker_count")) or 0,
        healthy_worker_count=_safe_int(scaling_recommendation.get("healthy_worker_count")) or 0,
        worker_gap_count=_safe_int(scaling_recommendation.get("worker_gap_count")) or 0,
        ready_backlog_count=_safe_int(fleet_summary.get("ready_backlog_count")) or 0,
        observed_workload_count=_safe_int(fleet_summary.get("observed_workload_count")) or 0,
        target_ready_backlog_per_worker=_safe_int(fleet_summary.get("target_ready_backlog_per_worker")) or 0,
        max_recommended_worker_count=_safe_int(fleet_summary.get("max_recommended_worker_count")) or 0,
        recommendation_json=compact_payload,
    )
    db.add(row)
    db.flush()
    return {
        "profile": "search-index-work-item-worker-fleet-recommendation-record-v1",
        "source": "search_index_worker_fleet_recommendations",
        "recommendation_result": "recorded",
        "recorded_recommendation_count": 1,
        "recommendation_id": getattr(row, "id", None),
        "recommendation_key_hash_prefix": _hash_prefix(recommendation_key),
        "worker_group": normalized_worker_group,
        "readiness_status": readiness_status,
        "recommended_action": recommended_action,
        "recommended_worker_count": _safe_int(scaling_recommendation.get("recommended_worker_count")) or 0,
        "healthy_worker_count": _safe_int(scaling_recommendation.get("healthy_worker_count")) or 0,
        "worker_gap_count": _safe_int(scaling_recommendation.get("worker_gap_count")) or 0,
        "recommendation": compact_payload,
        "execution_policy": _search_worker_fleet_recommendation_execution_policy(ledger_write=True),
        "limitations": _search_worker_fleet_recommendation_limitations(),
    }


def search_index_worker_fleet_recommendation_profile(
    db: Session,
    *,
    limit: int = 100,
    worker_group: str | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    normalized_worker_group = None
    if worker_group is not None:
        normalized_worker_group = _required_queue_text(worker_group, field_name="worker_group", max_length=96)
    profile_now = now or datetime.now(timezone.utc)
    if _is_sqlalchemy_session(db):
        return _removed_search_worker_fleet_recommendation_profile(
            limit=limit,
            worker_group=normalized_worker_group,
            now=profile_now,
        )
    query = db.query(SearchIndexWorkerFleetRecommendation)
    if normalized_worker_group is not None:
        query = query.filter(SearchIndexWorkerFleetRecommendation.worker_group == normalized_worker_group)
    rows = list(
        query.order_by(SearchIndexWorkerFleetRecommendation.created_at.desc(), SearchIndexWorkerFleetRecommendation.id.desc())
        .limit(limit + 1)
        .all()
    )
    if normalized_worker_group is not None:
        rows = [
            row
            for row in rows
            if _text_value(getattr(row, "worker_group", None)) == normalized_worker_group
        ]
    sampled_rows = rows[:limit]
    status_counts: dict[str, int] = {}
    readiness_counts: dict[str, int] = {}
    action_counts: dict[str, int] = {}
    latest_created_at: datetime | None = None
    recommendation_rows: list[dict[str, object]] = []
    for row in sampled_rows:
        status = _text_value(getattr(row, "status", None)) or "unknown"
        readiness_status = _text_value(getattr(row, "readiness_status", None)) or "unknown"
        recommended_action = _text_value(getattr(row, "recommended_action", None)) or "unknown"
        status_counts[status] = status_counts.get(status, 0) + 1
        readiness_counts[readiness_status] = readiness_counts.get(readiness_status, 0) + 1
        action_counts[recommended_action] = action_counts.get(recommended_action, 0) + 1
        created_at = _datetime_or_none(getattr(row, "created_at", None), reference=profile_now)
        if created_at is not None and (latest_created_at is None or created_at > latest_created_at):
            latest_created_at = created_at
        recommendation_rows.append(
            {
                "recommendation_id": getattr(row, "id", None),
                "recommendation_key_hash_prefix": _hash_prefix(getattr(row, "recommendation_key", None)),
                "worker_group": _text_value(getattr(row, "worker_group", None)),
                "status": status,
                "readiness_status": readiness_status,
                "recommended_action": recommended_action,
                "recommended_worker_count": _safe_int(getattr(row, "recommended_worker_count", None)) or 0,
                "healthy_worker_count": _safe_int(getattr(row, "healthy_worker_count", None)) or 0,
                "worker_gap_count": _safe_int(getattr(row, "worker_gap_count", None)) or 0,
                "ready_backlog_count": _safe_int(getattr(row, "ready_backlog_count", None)) or 0,
                "observed_workload_count": _safe_int(getattr(row, "observed_workload_count", None)) or 0,
                "created_at": created_at.isoformat() if created_at is not None else None,
            }
        )
    return {
        "profile": "search-index-worker-fleet-recommendation-ledger-profile-v1",
        "source": "search_index_worker_fleet_recommendations",
        "as_of": profile_now.isoformat(),
        "worker_group_filter": normalized_worker_group,
        "sample_coverage": {
            "limit": limit,
            "sampled_recommendation_count": len(sampled_rows),
            "recommendation_sample_truncated": len(rows) > limit,
        },
        "recommendation_summary": {
            "recommendation_count": len(sampled_rows),
            "latest_created_at": latest_created_at.isoformat() if latest_created_at is not None else None,
        },
        "status_counts": status_counts,
        "readiness_counts": readiness_counts,
        "recommended_action_counts": action_counts,
        "recommendation_rows": recommendation_rows,
        "execution_policy": {
            "metadata_only": True,
            "bounded_recommendation_ledger_scan": True,
            "payload_bytes_read": False,
            "search_document_write": False,
            "queue_mutation": False,
            "worker_process_probe": False,
            "worker_process_mutation": False,
            "raw_worker_ids_returned": False,
        },
        "limitations": [
            "search_index_worker_fleet_recommendation_ledger_profile",
            "bounded_search_index_worker_fleet_recommendation_ledger_profile",
            "metadata_only_worker_fleet_recommendation_ledger_scan",
            "not_autoscaler",
            "not_worker_membership_registry",
            "not_worker_process_probe",
            "not_worker_process_mutation",
            "not_distributed_search_backend",
            "raw_worker_ids_not_returned",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def record_search_index_worker_fleet_target(
    db: Session,
    *,
    worker_group: str = "default",
    recommendation_limit: int = 100,
    current_worker_count: int | None = None,
    min_worker_count: int = 0,
    max_worker_count: int = 1000,
    force_record: bool = False,
    now: datetime | None = None,
) -> dict[str, object]:
    target_now = now or datetime.now(timezone.utc)
    normalized_worker_group = _required_queue_text(worker_group, field_name="worker_group", max_length=96)
    if (
        isinstance(recommendation_limit, bool)
        or not isinstance(recommendation_limit, int)
        or not 1 <= recommendation_limit <= 1000
    ):
        raise ValueError("recommendation_limit must be between 1 and 1000")
    if current_worker_count is not None and (
        isinstance(current_worker_count, bool)
        or not isinstance(current_worker_count, int)
        or current_worker_count < 0
    ):
        raise ValueError("current_worker_count must be >= 0")
    if isinstance(min_worker_count, bool) or not isinstance(min_worker_count, int) or min_worker_count < 0:
        raise ValueError("min_worker_count must be >= 0")
    if isinstance(max_worker_count, bool) or not isinstance(max_worker_count, int) or max_worker_count < 1:
        raise ValueError("max_worker_count must be >= 1")
    if min_worker_count > max_worker_count:
        raise ValueError("min_worker_count must be <= max_worker_count")
    if not isinstance(force_record, bool):
        raise ValueError("force_record must be a boolean")

    if _is_sqlalchemy_session(db):
        execution_policy = _search_worker_fleet_target_execution_policy(ledger_write=False)
        execution_policy["removed_recommendation_ledger_table_query"] = False
        execution_policy["removed_target_ledger_table_query"] = False
        return {
            "profile": "search-index-worker-fleet-target-record-v1",
            "source": "search_index_worker_fleet_recommendations",
            "target_result": "skipped_removed_recommendation_ledger",
            "recorded_target_count": 0,
            "target_id": None,
            "worker_group": normalized_worker_group,
            "recommendation_ledger_table": None,
            "target_ledger_table": None,
            "removed_table": "search_index_worker_fleet_recommendations",
            "removed_target_table": "search_index_worker_fleet_targets",
            "removed_ledger_table_query": False,
            "execution_policy": execution_policy,
            "limitations": [
                *_search_worker_fleet_target_limitations(),
                "search_index_worker_fleet_recommendation_ledger_removed",
                "search_index_worker_fleet_target_ledger_removed",
                "no_persisted_worker_fleet_recommendation_rows",
                "no_persisted_worker_fleet_target_rows",
            ],
        }

    recommendation_rows = list(
        db.query(SearchIndexWorkerFleetRecommendation)
        .filter(SearchIndexWorkerFleetRecommendation.worker_group == normalized_worker_group)
        .filter(SearchIndexWorkerFleetRecommendation.status == "recorded")
        .order_by(
            SearchIndexWorkerFleetRecommendation.created_at.desc(),
            SearchIndexWorkerFleetRecommendation.id.desc(),
        )
        .limit(recommendation_limit)
        .all()
    )
    latest_recommendation = recommendation_rows[0] if recommendation_rows else None
    if latest_recommendation is None:
        return {
            "profile": "search-index-worker-fleet-target-record-v1",
            "source": "search_index_worker_fleet_recommendations",
            "target_result": "skipped_no_recommendation",
            "recorded_target_count": 0,
            "worker_group": normalized_worker_group,
            "execution_policy": _search_worker_fleet_target_execution_policy(ledger_write=False),
            "limitations": _search_worker_fleet_target_limitations(),
        }

    recommended_worker_count = _safe_int(getattr(latest_recommendation, "recommended_worker_count", None)) or 0
    healthy_worker_count = _safe_int(getattr(latest_recommendation, "healthy_worker_count", None)) or 0
    observed_current_worker_count = current_worker_count if current_worker_count is not None else healthy_worker_count
    desired_worker_count = max(min_worker_count, min(max_worker_count, recommended_worker_count))
    orchestration_action = _search_worker_fleet_target_action(
        desired_worker_count=desired_worker_count,
        current_worker_count=observed_current_worker_count,
    )
    recommended_action = _text_value(getattr(latest_recommendation, "recommended_action", None)) or "unknown"
    target_payload = _search_worker_fleet_target_payload(
        latest_recommendation,
        worker_group=normalized_worker_group,
        target_recorded_at=target_now,
        current_worker_count=observed_current_worker_count,
        desired_worker_count=desired_worker_count,
        min_worker_count=min_worker_count,
        max_worker_count=max_worker_count,
        orchestration_action=orchestration_action,
    )
    if orchestration_action == "hold_steady" and not force_record:
        return {
            "profile": "search-index-worker-fleet-target-record-v1",
            "source": "search_index_worker_fleet_recommendations",
            "target_result": "skipped_no_orchestration_change",
            "recorded_target_count": 0,
            "worker_group": normalized_worker_group,
            "orchestration_action": orchestration_action,
            "desired_worker_count": desired_worker_count,
            "current_worker_count": observed_current_worker_count,
            "recommended_action": recommended_action,
            "recommended_worker_count": recommended_worker_count,
            "target": target_payload,
            "execution_policy": _search_worker_fleet_target_execution_policy(ledger_write=False),
            "limitations": _search_worker_fleet_target_limitations(),
        }

    target_key = _search_worker_fleet_target_key(
        worker_group=normalized_worker_group,
        source_recommendation_key=getattr(latest_recommendation, "recommendation_key", None),
        source_recommendation_id=_safe_int(getattr(latest_recommendation, "id", None)),
        desired_worker_count=desired_worker_count,
        current_worker_count=observed_current_worker_count,
        min_worker_count=min_worker_count,
        max_worker_count=max_worker_count,
        orchestration_action=orchestration_action,
        now=target_now,
    )
    existing = (
        db.query(SearchIndexWorkerFleetTarget)
        .filter(SearchIndexWorkerFleetTarget.target_key == target_key)
        .one_or_none()
    )
    if existing is not None:
        return {
            "profile": "search-index-worker-fleet-target-record-v1",
            "source": "search_index_worker_fleet_targets",
            "target_result": "skipped_existing_target",
            "recorded_target_count": 0,
            "target_id": getattr(existing, "id", None),
            "target_key_hash_prefix": _hash_prefix(target_key),
            "worker_group": normalized_worker_group,
            "orchestration_action": orchestration_action,
            "desired_worker_count": desired_worker_count,
            "current_worker_count": observed_current_worker_count,
            "recommended_action": recommended_action,
            "recommended_worker_count": recommended_worker_count,
            "target": target_payload,
            "execution_policy": _search_worker_fleet_target_execution_policy(ledger_write=False),
            "limitations": _search_worker_fleet_target_limitations(),
        }

    row = SearchIndexWorkerFleetTarget(
        target_key=target_key,
        worker_group=normalized_worker_group,
        status="pending",
        orchestration_action=orchestration_action,
        desired_worker_count=desired_worker_count,
        current_worker_count=observed_current_worker_count,
        min_worker_count=min_worker_count,
        max_worker_count=max_worker_count,
        source_recommendation_id=getattr(latest_recommendation, "id", None),
        source_recommendation_key_hash_prefix=_hash_prefix(getattr(latest_recommendation, "recommendation_key", None)),
        recommended_action=recommended_action,
        recommended_worker_count=recommended_worker_count,
        healthy_worker_count=healthy_worker_count,
        worker_gap_count=_safe_int(getattr(latest_recommendation, "worker_gap_count", None)) or 0,
        ready_backlog_count=_safe_int(getattr(latest_recommendation, "ready_backlog_count", None)) or 0,
        target_json=target_payload,
    )
    db.add(row)
    db.flush()
    return {
        "profile": "search-index-worker-fleet-target-record-v1",
        "source": "search_index_worker_fleet_targets",
        "target_result": "recorded",
        "recorded_target_count": 1,
        "target_id": getattr(row, "id", None),
        "target_key_hash_prefix": _hash_prefix(target_key),
        "worker_group": normalized_worker_group,
        "orchestration_action": orchestration_action,
        "desired_worker_count": desired_worker_count,
        "current_worker_count": observed_current_worker_count,
        "recommended_action": recommended_action,
        "recommended_worker_count": recommended_worker_count,
        "target": target_payload,
        "execution_policy": _search_worker_fleet_target_execution_policy(ledger_write=True),
        "limitations": _search_worker_fleet_target_limitations(),
    }


def search_index_worker_fleet_target_profile(
    db: Session,
    *,
    limit: int = 100,
    worker_group: str | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    normalized_worker_group = None
    if worker_group is not None:
        normalized_worker_group = _required_queue_text(worker_group, field_name="worker_group", max_length=96)
    profile_now = now or datetime.now(timezone.utc)
    if _is_sqlalchemy_session(db):
        return _removed_search_worker_fleet_target_profile(
            limit=limit,
            worker_group=normalized_worker_group,
            now=profile_now,
        )
    query = db.query(SearchIndexWorkerFleetTarget)
    if normalized_worker_group is not None:
        query = query.filter(SearchIndexWorkerFleetTarget.worker_group == normalized_worker_group)
    rows = list(
        query.order_by(SearchIndexWorkerFleetTarget.created_at.desc(), SearchIndexWorkerFleetTarget.id.desc())
        .limit(limit + 1)
        .all()
    )
    if normalized_worker_group is not None:
        rows = [
            row
            for row in rows
            if _text_value(getattr(row, "worker_group", None)) == normalized_worker_group
        ]
    sampled_rows = rows[:limit]
    status_counts: dict[str, int] = {}
    action_counts: dict[str, int] = {}
    latest_created_at: datetime | None = None
    target_rows: list[dict[str, object]] = []
    for row in sampled_rows:
        status = _text_value(getattr(row, "status", None)) or "unknown"
        orchestration_action = _text_value(getattr(row, "orchestration_action", None)) or "unknown"
        status_counts[status] = status_counts.get(status, 0) + 1
        action_counts[orchestration_action] = action_counts.get(orchestration_action, 0) + 1
        created_at = _datetime_or_none(getattr(row, "created_at", None), reference=profile_now)
        claimed_at = _datetime_or_none(getattr(row, "claimed_at", None), reference=profile_now)
        claim_expires_at = _datetime_or_none(getattr(row, "claim_expires_at", None), reference=profile_now)
        completed_at = _datetime_or_none(getattr(row, "completed_at", None), reference=profile_now)
        applied_at = _datetime_or_none(getattr(row, "applied_at", None), reference=profile_now)
        claim_lease_status = "not_claimed"
        if status == "claimed":
            claim_lease_status = (
                "expired"
                if claim_expires_at is not None and claim_expires_at <= profile_now
                else "active"
            )
        if created_at is not None and (latest_created_at is None or created_at > latest_created_at):
            latest_created_at = created_at
        target_rows.append(
            {
                "target_id": getattr(row, "id", None),
                "target_key_hash_prefix": _hash_prefix(getattr(row, "target_key", None)),
                "worker_group": _text_value(getattr(row, "worker_group", None)),
                "status": status,
                "orchestration_action": orchestration_action,
                "desired_worker_count": _safe_int(getattr(row, "desired_worker_count", None)) or 0,
                "current_worker_count": _safe_int(getattr(row, "current_worker_count", None)) or 0,
                "min_worker_count": _safe_int(getattr(row, "min_worker_count", None)) or 0,
                "max_worker_count": _safe_int(getattr(row, "max_worker_count", None)) or 0,
                "source_recommendation_id": getattr(row, "source_recommendation_id", None),
                "source_recommendation_key_hash_prefix": _text_value(
                    getattr(row, "source_recommendation_key_hash_prefix", None)
                ),
                "recommended_action": _text_value(getattr(row, "recommended_action", None)),
                "recommended_worker_count": _safe_int(getattr(row, "recommended_worker_count", None)) or 0,
                "healthy_worker_count": _safe_int(getattr(row, "healthy_worker_count", None)) or 0,
                "worker_gap_count": _safe_int(getattr(row, "worker_gap_count", None)) or 0,
                "ready_backlog_count": _safe_int(getattr(row, "ready_backlog_count", None)) or 0,
                "orchestrator_id_hash_prefix": _text_value(getattr(row, "orchestrator_id_hash_prefix", None)),
                "claim_token_hash_prefix": _search_worker_fleet_target_claim_token_hash_prefix(row),
                "claim_lease_status": claim_lease_status,
                "claimed_at": claimed_at.isoformat() if claimed_at is not None else None,
                "claim_expires_at": claim_expires_at.isoformat() if claim_expires_at is not None else None,
                "completed_at": completed_at.isoformat() if completed_at is not None else None,
                "applied_at": applied_at.isoformat() if applied_at is not None else None,
                "result_status": _text_value(getattr(row, "result_status", None)),
                "last_error_kind": _text_value(getattr(row, "last_error_kind", None)),
                "attempt_count": _safe_int(getattr(row, "attempt_count", None)) or 0,
                "max_attempts": _safe_int(getattr(row, "max_attempts", None)) or 0,
                "created_at": created_at.isoformat() if created_at is not None else None,
            }
        )
    return {
        "profile": "search-index-worker-fleet-target-profile-v1",
        "source": "search_index_worker_fleet_targets",
        "as_of": profile_now.isoformat(),
        "worker_group_filter": normalized_worker_group,
        "sample_coverage": {
            "limit": limit,
            "sampled_target_count": len(sampled_rows),
            "target_sample_truncated": len(rows) > limit,
        },
        "target_summary": {
            "target_count": len(sampled_rows),
            "latest_created_at": latest_created_at.isoformat() if latest_created_at is not None else None,
        },
        "status_counts": status_counts,
        "orchestration_action_counts": action_counts,
        "target_rows": target_rows,
        "execution_policy": {
            "metadata_only": True,
            "bounded_target_ledger_scan": True,
            "payload_bytes_read": False,
            "search_document_write": False,
            "queue_mutation": False,
            "worker_process_probe": False,
            "worker_process_mutation": False,
            "external_orchestrator_invoked": False,
            "external_orchestrator_completion_recorded": False,
            "raw_worker_ids_returned": False,
            "raw_orchestrator_ids_returned": False,
        },
        "limitations": [
            "search_index_worker_fleet_target_profile",
            "bounded_search_index_worker_fleet_target_profile",
            "metadata_only_worker_fleet_target_ledger_scan",
            "orchestrator_handoff_observation_only",
            "not_kubernetes_api_call",
            "not_hpa_adapter",
            "not_worker_membership_registry",
            "not_worker_process_probe",
            "not_worker_process_mutation",
            "not_distributed_search_backend",
            "raw_worker_ids_not_returned",
            "raw_orchestrator_ids_not_returned",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def claim_next_search_index_worker_fleet_target(
    db: Session,
    *,
    orchestrator_id: str,
    worker_group: str | None = None,
    visibility_timeout_seconds: int = 300,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_orchestrator_id = _required_queue_text(
        orchestrator_id,
        field_name="orchestrator_id",
        max_length=255,
    )
    normalized_worker_group = None
    if worker_group is not None:
        normalized_worker_group = _required_queue_text(worker_group, field_name="worker_group", max_length=96)
    if (
        isinstance(visibility_timeout_seconds, bool)
        or not isinstance(visibility_timeout_seconds, int)
        or not 1 <= visibility_timeout_seconds <= 3600
    ):
        raise ValueError("visibility_timeout_seconds must be between 1 and 3600")
    claim_now = now or datetime.now(timezone.utc)
    if _is_sqlalchemy_session(db):
        return _removed_search_worker_fleet_target_claim_response(
            orchestrator_id=normalized_orchestrator_id,
            worker_group=normalized_worker_group,
            visibility_timeout_seconds=visibility_timeout_seconds,
            claimed_at=claim_now,
        )
    query = db.query(SearchIndexWorkerFleetTarget).filter(SearchIndexWorkerFleetTarget.status == "pending")
    if normalized_worker_group is not None:
        query = query.filter(SearchIndexWorkerFleetTarget.worker_group == normalized_worker_group)
    rows = list(
        query.order_by(SearchIndexWorkerFleetTarget.created_at.asc(), SearchIndexWorkerFleetTarget.id.asc())
        .with_for_update(skip_locked=True)
        .limit(1)
        .all()
    )
    row = rows[0] if rows else None
    if row is None:
        return _search_worker_fleet_target_claim_response(
            row=None,
            claim_result="no_pending_target",
            orchestrator_id=normalized_orchestrator_id,
            worker_group=normalized_worker_group,
            visibility_timeout_seconds=visibility_timeout_seconds,
            claim_token=None,
            claim_token_hash_prefix=None,
            claimed_at=claim_now,
            claim_expires_at=claim_now + timedelta(seconds=visibility_timeout_seconds),
        )

    claim_token, claim = _claim_search_worker_fleet_target_row(
        row,
        orchestrator_id=normalized_orchestrator_id,
        claimed_at=claim_now,
        visibility_timeout_seconds=visibility_timeout_seconds,
    )
    db.flush()
    return _search_worker_fleet_target_claim_response(
        row=row,
        claim_result="claimed",
        orchestrator_id=normalized_orchestrator_id,
        worker_group=_text_value(getattr(row, "worker_group", None)),
        visibility_timeout_seconds=visibility_timeout_seconds,
        claim_token=claim_token,
        claim_token_hash_prefix=claim["claim_token_hash_prefix"],
        claimed_at=claim_now,
        claim_expires_at=getattr(row, "claim_expires_at", None),
    )


def complete_search_index_worker_fleet_target(
    db: Session,
    *,
    target_id: int,
    orchestrator_id: str,
    claim_token: str,
    completion_status: str,
    observed_worker_count: int | None = None,
    error_kind: str | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    normalized_target_id = _required_positive_int(target_id, field_name="target_id")
    normalized_orchestrator_id = _required_queue_text(
        orchestrator_id,
        field_name="orchestrator_id",
        max_length=255,
    )
    normalized_claim_token = _required_queue_text(claim_token, field_name="claim_token", max_length=512)
    normalized_completion_status = _required_queue_text(
        completion_status,
        field_name="completion_status",
        max_length=32,
    )
    if normalized_completion_status not in {"applied", "failed", "rejected"}:
        raise ValueError("completion_status must be applied, failed, or rejected")
    if observed_worker_count is not None and (
        isinstance(observed_worker_count, bool)
        or not isinstance(observed_worker_count, int)
        or observed_worker_count < 0
    ):
        raise ValueError("observed_worker_count must be >= 0")
    normalized_error_kind = None
    if error_kind is not None:
        normalized_error_kind = _required_queue_text(error_kind, field_name="error_kind", max_length=120)
    complete_now = now or datetime.now(timezone.utc)
    if _is_sqlalchemy_session(db):
        result = _search_worker_fleet_target_complete_response(
            row=None,
            completion_result="skipped_removed_ledger",
            orchestrator_id=normalized_orchestrator_id,
            completed_at=complete_now,
            lease_status="unknown",
        )
        result.update(
            {
                "ledger_table": None,
                "removed_table": "search_index_worker_fleet_targets",
                "removed_ledger_table_query": False,
            }
        )
        execution_policy = result.get("execution_policy")
        if isinstance(execution_policy, dict):
            execution_policy["removed_target_ledger_table_query"] = False
        limitations = result.get("limitations")
        if isinstance(limitations, list):
            limitations.extend(
                [
                    "search_index_worker_fleet_target_ledger_removed",
                    "no_persisted_worker_fleet_target_rows",
                ]
            )
        return result
    row = (
        db.query(SearchIndexWorkerFleetTarget)
        .filter(SearchIndexWorkerFleetTarget.id == normalized_target_id)
        .with_for_update()
        .one_or_none()
    )
    if row is None:
        return _search_worker_fleet_target_complete_response(
            row=None,
            completion_result="not_found",
            orchestrator_id=normalized_orchestrator_id,
            completed_at=complete_now,
            lease_status="unknown",
        )

    lease_status = _search_worker_fleet_target_claim_guard(
        row,
        orchestrator_id=normalized_orchestrator_id,
        claim_token=normalized_claim_token,
        now=complete_now,
    )
    if lease_status != "active":
        return _search_worker_fleet_target_complete_response(
            row=row,
            completion_result=lease_status,
            orchestrator_id=normalized_orchestrator_id,
            completed_at=complete_now,
            lease_status=lease_status,
            claim_token_hash_prefix=_search_worker_fleet_target_claim_token_hash_prefix(row),
        )

    row.status = normalized_completion_status
    row.result_status = normalized_completion_status
    row.last_error_kind = normalized_error_kind
    row.completed_at = complete_now
    row.applied_at = complete_now if normalized_completion_status == "applied" else None
    row.target_json = _search_worker_fleet_target_json_with_completion(
        row,
        orchestrator_id=normalized_orchestrator_id,
        completion_status=normalized_completion_status,
        completed_at=complete_now,
        observed_worker_count=observed_worker_count,
        error_kind=normalized_error_kind,
    )
    db.flush()
    return _search_worker_fleet_target_complete_response(
        row=row,
        completion_result="completed",
        orchestrator_id=normalized_orchestrator_id,
        completed_at=complete_now,
        lease_status="active",
        completion_status=normalized_completion_status,
        observed_worker_count=observed_worker_count,
        error_kind=normalized_error_kind,
        claim_token_hash_prefix=_search_worker_fleet_target_claim_token_hash_prefix(row),
    )


def reclaim_expired_search_index_worker_fleet_targets(
    db: Session,
    *,
    limit: int = 100,
    worker_group: str | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    normalized_worker_group = None
    if worker_group is not None:
        normalized_worker_group = _required_queue_text(worker_group, field_name="worker_group", max_length=96)
    reclaim_now = now or datetime.now(timezone.utc)
    if _is_sqlalchemy_session(db):
        return _removed_search_worker_fleet_target_reclaim_response(
            limit=limit,
            worker_group=normalized_worker_group,
            now=reclaim_now,
        )
    query = db.query(SearchIndexWorkerFleetTarget).filter(
        SearchIndexWorkerFleetTarget.status == "claimed",
        SearchIndexWorkerFleetTarget.claim_expires_at <= reclaim_now,
    )
    if normalized_worker_group is not None:
        query = query.filter(SearchIndexWorkerFleetTarget.worker_group == normalized_worker_group)
    candidate_rows = list(
        query.order_by(
            SearchIndexWorkerFleetTarget.claim_expires_at.asc(),
            SearchIndexWorkerFleetTarget.id.asc(),
        )
        .with_for_update(skip_locked=True)
        .limit(limit)
        .all()
    )
    expired_rows: list[object] = []
    for row in candidate_rows:
        if _text_value(getattr(row, "status", None)) != "claimed":
            continue
        if normalized_worker_group is not None and _text_value(getattr(row, "worker_group", None)) != normalized_worker_group:
            continue
        claim_expires_at = _datetime_or_none(getattr(row, "claim_expires_at", None), reference=reclaim_now)
        if claim_expires_at is None or claim_expires_at > reclaim_now:
            continue
        expired_rows.append(row)
        if len(expired_rows) >= limit:
            break

    reclaimed_count = 0
    failed_count = 0
    target_rows: list[dict[str, object]] = []
    for row in expired_rows:
        claim_expires_at = _datetime_or_none(getattr(row, "claim_expires_at", None), reference=reclaim_now)
        claim_token_hash_prefix = _search_worker_fleet_target_claim_token_hash_prefix(row)
        orchestrator_id_hash_prefix = _text_value(getattr(row, "orchestrator_id_hash_prefix", None))
        attempt_count = _safe_int(getattr(row, "attempt_count", None)) or 0
        max_attempts = max(1, _safe_int(getattr(row, "max_attempts", None)) or 1)
        if attempt_count >= max_attempts:
            reclaim_result = "failed_max_attempts"
            status = "failed"
            row.status = status
            row.result_status = "failed"
            row.last_error_kind = "target_claim_expired_max_attempts"
            row.completed_at = reclaim_now
            row.applied_at = None
            failed_count += 1
        else:
            reclaim_result = "reclaimed"
            status = "pending"
            row.status = status
            row.result_status = "reclaimed"
            row.last_error_kind = "target_claim_expired"
            row.completed_at = None
            row.applied_at = None
            reclaimed_count += 1
        target_json = _search_worker_fleet_target_json(row)
        target_json.update(
            {
                "status": status,
                "last_reclaim": {
                    "profile": "search-index-worker-fleet-target-expired-claim-reclaim-v1",
                    "reclaim_result": reclaim_result,
                    "reclaimed_at": reclaim_now.isoformat(),
                    "claim_expires_at": claim_expires_at.isoformat() if claim_expires_at is not None else None,
                    "attempt_count": attempt_count,
                    "max_attempts": max_attempts,
                    "orchestrator_id_hash_prefix": orchestrator_id_hash_prefix,
                    "claim_token_hash_prefix": claim_token_hash_prefix,
                    "claim_token_hash_only_persisted": True,
                    "raw_orchestrator_id_persisted": False,
                    "kubernetes_api_called_by_webarchiver": False,
                    "worker_process_mutation_by_webarchiver": False,
                },
                "external_orchestrator_completion_recorded": False,
                "kubernetes_api_called_by_webarchiver": False,
                "worker_process_mutation_by_webarchiver": False,
            }
        )
        row.target_json = target_json
        row.orchestrator_id_hash = None
        row.orchestrator_id_hash_prefix = None
        row.claim_token_hash = None
        row.claimed_at = None
        row.claim_expires_at = None
        target_rows.append(
            {
                "target_id": getattr(row, "id", None),
                "target_key_hash_prefix": _hash_prefix(getattr(row, "target_key", None)),
                "worker_group": _text_value(getattr(row, "worker_group", None)),
                "reclaim_result": reclaim_result,
                "status": status,
                "orchestration_action": _text_value(getattr(row, "orchestration_action", None)),
                "desired_worker_count": _safe_int(getattr(row, "desired_worker_count", None)) or 0,
                "current_worker_count": _safe_int(getattr(row, "current_worker_count", None)) or 0,
                "attempt_count": attempt_count,
                "max_attempts": max_attempts,
                "claim_expires_at": claim_expires_at.isoformat() if claim_expires_at is not None else None,
                "orchestrator_id_hash_prefix": orchestrator_id_hash_prefix,
                "claim_token_hash_prefix": claim_token_hash_prefix,
                "raw_worker_ids_returned": False,
                "raw_orchestrator_ids_returned": False,
            }
        )
    if expired_rows:
        db.flush()
    reclaim_result = "idle" if not expired_rows else "reclaimed"
    if failed_count and failed_count == len(expired_rows):
        reclaim_result = "failed"
    elif failed_count:
        reclaim_result = "mixed"
    return {
        "profile": "search-index-worker-fleet-target-expired-claim-reclaim-v1",
        "source": "search_index_worker_fleet_targets",
        "reclaim_result": reclaim_result,
        "worker_group_filter": normalized_worker_group,
        "sample_coverage": {
            "limit": limit,
            "expired_claim_count": len(expired_rows),
            "candidate_count": len(candidate_rows),
            "candidate_sample_truncated": len(candidate_rows) >= limit,
        },
        "reclaimed_target_count": reclaimed_count,
        "failed_target_count": failed_count,
        "target_rows": target_rows,
        "execution_policy": {
            "metadata_only": True,
            "expired_claim_scan": True,
            "target_reclaim_mutation": bool(expired_rows),
            "claim_token_hash_cleared": bool(expired_rows),
            "external_orchestrator_invoked": False,
            "kubernetes_api_called": False,
            "worker_process_probe": False,
            "worker_process_mutation": False,
            "search_document_write": False,
            "queue_mutation": False,
            "raw_worker_ids_returned": False,
            "raw_orchestrator_ids_returned": False,
        },
        "limitations": [
            "search_index_worker_fleet_target_expired_claim_reclaim",
            "bounded_search_index_worker_fleet_target_expired_claim_reclaim",
            "metadata_only_expired_target_claim_scan",
            "target_claim_reclaim_only",
            "claim_token_hash_cleared_on_reclaim",
            "external_orchestrator_consumption_recovery",
            "not_kubernetes_api_call",
            "not_hpa_adapter",
            "not_autoscaler",
            "not_worker_membership_registry",
            "not_worker_process_probe",
            "not_worker_process_mutation",
            "not_distributed_search_backend",
            "raw_worker_ids_not_returned",
            "raw_orchestrator_ids_not_returned",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def _removed_search_worker_fleet_recommendation_profile(
    *,
    limit: int,
    worker_group: str | None,
    now: datetime,
) -> dict[str, object]:
    return {
        "profile": "search-index-worker-fleet-recommendation-ledger-profile-v1",
        "source": "search_index_work_item_worker_fleet_profile",
        "ledger_table": None,
        "removed_table": "search_index_worker_fleet_recommendations",
        "removed_ledger_table_query": False,
        "ledger_status": "skipped_removed_ledger",
        "as_of": now.isoformat(),
        "worker_group_filter": worker_group,
        "sample_coverage": {
            "limit": limit,
            "sampled_recommendation_count": 0,
            "recommendation_sample_truncated": False,
        },
        "recommendation_summary": {
            "recommendation_count": 0,
            "latest_created_at": None,
        },
        "status_counts": {"skipped_removed_ledger": 1},
        "readiness_counts": {},
        "recommended_action_counts": {},
        "recommendation_rows": [],
        "execution_policy": {
            "metadata_only": True,
            "bounded_recommendation_ledger_scan": False,
            "removed_ledger_table_query": False,
            "payload_bytes_read": False,
            "search_document_write": False,
            "queue_mutation": False,
            "worker_process_probe": False,
            "worker_process_mutation": False,
            "raw_worker_ids_returned": False,
        },
        "limitations": [
            "search_index_worker_fleet_recommendation_ledger_removed",
            "no_persisted_worker_fleet_recommendation_rows",
            "metadata_only_worker_fleet_recommendation_ledger_scan",
            "not_autoscaler",
            "not_worker_membership_registry",
            "not_worker_process_probe",
            "not_worker_process_mutation",
            "not_distributed_search_backend",
            "raw_worker_ids_not_returned",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def _removed_search_worker_fleet_target_profile(
    *,
    limit: int,
    worker_group: str | None,
    now: datetime,
) -> dict[str, object]:
    return {
        "profile": "search-index-worker-fleet-target-profile-v1",
        "source": "search_index_worker_fleet_recommendations",
        "ledger_table": None,
        "removed_table": "search_index_worker_fleet_targets",
        "removed_ledger_table_query": False,
        "ledger_status": "skipped_removed_ledger",
        "as_of": now.isoformat(),
        "worker_group_filter": worker_group,
        "sample_coverage": {
            "limit": limit,
            "sampled_target_count": 0,
            "target_sample_truncated": False,
        },
        "target_summary": {
            "target_count": 0,
            "latest_created_at": None,
        },
        "status_counts": {"skipped_removed_ledger": 1},
        "orchestration_action_counts": {},
        "target_rows": [],
        "execution_policy": {
            "metadata_only": True,
            "bounded_target_ledger_scan": False,
            "removed_target_ledger_table_query": False,
            "payload_bytes_read": False,
            "search_document_write": False,
            "queue_mutation": False,
            "worker_process_probe": False,
            "worker_process_mutation": False,
            "external_orchestrator_invoked": False,
            "external_orchestrator_completion_recorded": False,
            "raw_worker_ids_returned": False,
            "raw_orchestrator_ids_returned": False,
        },
        "limitations": [
            "search_index_worker_fleet_target_ledger_removed",
            "no_persisted_worker_fleet_target_rows",
            "metadata_only_worker_fleet_target_ledger_scan",
            "orchestrator_handoff_observation_only",
            "not_kubernetes_api_call",
            "not_hpa_adapter",
            "not_worker_membership_registry",
            "not_worker_process_probe",
            "not_worker_process_mutation",
            "not_distributed_search_backend",
            "raw_worker_ids_not_returned",
            "raw_orchestrator_ids_not_returned",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def _removed_search_worker_fleet_target_claim_response(
    *,
    orchestrator_id: str,
    worker_group: str | None,
    visibility_timeout_seconds: int,
    claimed_at: datetime,
) -> dict[str, object]:
    result = _search_worker_fleet_target_claim_response(
        row=None,
        claim_result="skipped_removed_ledger",
        orchestrator_id=orchestrator_id,
        worker_group=worker_group,
        visibility_timeout_seconds=visibility_timeout_seconds,
        claim_token=None,
        claim_token_hash_prefix=None,
        claimed_at=claimed_at,
        claim_expires_at=claimed_at + timedelta(seconds=visibility_timeout_seconds),
    )
    result.update(
        {
            "ledger_table": None,
            "removed_table": "search_index_worker_fleet_targets",
            "removed_ledger_table_query": False,
        }
    )
    execution_policy = result.get("execution_policy")
    if isinstance(execution_policy, dict):
        execution_policy["removed_target_ledger_table_query"] = False
    limitations = result.get("limitations")
    if isinstance(limitations, list):
        limitations.extend(
            [
                "search_index_worker_fleet_target_ledger_removed",
                "no_persisted_worker_fleet_target_rows",
            ]
        )
    return result


def _removed_search_worker_fleet_target_reclaim_response(
    *,
    limit: int,
    worker_group: str | None,
    now: datetime,
) -> dict[str, object]:
    return {
        "profile": "search-index-worker-fleet-target-expired-claim-reclaim-v1",
        "source": "search_index_worker_fleet_recommendations",
        "ledger_table": None,
        "removed_table": "search_index_worker_fleet_targets",
        "removed_ledger_table_query": False,
        "reclaim_result": "skipped_removed_ledger",
        "worker_group_filter": worker_group,
        "sample_coverage": {
            "limit": limit,
            "expired_claim_count": 0,
            "candidate_count": 0,
            "candidate_sample_truncated": False,
        },
        "reclaimed_target_count": 0,
        "failed_target_count": 0,
        "target_rows": [],
        "execution_policy": {
            "metadata_only": True,
            "expired_claim_scan": False,
            "removed_target_ledger_table_query": False,
            "target_reclaim_mutation": False,
            "claim_token_hash_cleared": False,
            "external_orchestrator_invoked": False,
            "kubernetes_api_called": False,
            "worker_process_probe": False,
            "worker_process_mutation": False,
            "search_document_write": False,
            "queue_mutation": False,
            "raw_worker_ids_returned": False,
            "raw_orchestrator_ids_returned": False,
        },
        "limitations": [
            "search_index_worker_fleet_target_ledger_removed",
            "no_persisted_worker_fleet_target_rows",
            "metadata_only_expired_target_claim_scan",
            "target_claim_reclaim_only",
            "not_kubernetes_api_call",
            "not_hpa_adapter",
            "not_autoscaler",
            "not_worker_membership_registry",
            "not_worker_process_probe",
            "not_worker_process_mutation",
            "not_distributed_search_backend",
            "raw_worker_ids_not_returned",
            "raw_orchestrator_ids_not_returned",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def _search_worker_fleet_recommendation_key(
    *,
    worker_group: str,
    readiness_status: str,
    recommended_action: str,
    recommended_worker_count: int,
    healthy_worker_count: int,
    worker_gap_count: int,
    now: datetime,
) -> str:
    bucket_at = now
    if bucket_at.tzinfo is not None:
        bucket_at = bucket_at.astimezone(timezone.utc)
    bucket_minute = (bucket_at.minute // 5) * 5
    bucket_text = bucket_at.replace(minute=bucket_minute, second=0, microsecond=0).isoformat()
    key_payload = {
        "worker_group": worker_group,
        "readiness_status": readiness_status,
        "recommended_action": recommended_action,
        "recommended_worker_count": recommended_worker_count,
        "healthy_worker_count": healthy_worker_count,
        "worker_gap_count": worker_gap_count,
        "five_minute_bucket": bucket_text,
    }
    digest = hashlib.sha256(json.dumps(key_payload, sort_keys=True).encode("utf-8")).hexdigest()[:32]
    return f"search-worker-fleet:{digest}"


def _search_worker_fleet_recommendation_payload(
    fleet_profile: dict[str, object],
    *,
    worker_group: str,
    recorded_at: datetime,
) -> dict[str, object]:
    fleet_summary = fleet_profile.get("fleet_summary")
    if not isinstance(fleet_summary, dict):
        fleet_summary = {}
    scaling_recommendation = fleet_profile.get("scaling_recommendation")
    if not isinstance(scaling_recommendation, dict):
        scaling_recommendation = {}
    readiness_reasons = fleet_profile.get("readiness_reasons")
    if not isinstance(readiness_reasons, list):
        readiness_reasons = []
    return {
        "profile": "search-index-worker-fleet-recommendation-compact-v1",
        "source_profile": fleet_profile.get("profile"),
        "source_as_of": fleet_profile.get("as_of"),
        "recorded_at": recorded_at.isoformat(),
        "worker_group": worker_group,
        "readiness_status": _text_value(fleet_profile.get("readiness_status")) or "unknown",
        "readiness_reasons": [
            str(reason)
            for reason in readiness_reasons
            if isinstance(reason, str) and reason
        ][:20],
        "fleet_summary": {
            "observed_worker_count": _safe_int(fleet_summary.get("observed_worker_count")) or 0,
            "active_worker_count": _safe_int(fleet_summary.get("active_worker_count")) or 0,
            "healthy_worker_count": _safe_int(fleet_summary.get("healthy_worker_count")) or 0,
            "degraded_worker_count": _safe_int(fleet_summary.get("degraded_worker_count")) or 0,
            "ready_backlog_count": _safe_int(fleet_summary.get("ready_backlog_count")) or 0,
            "observed_workload_count": _safe_int(fleet_summary.get("observed_workload_count")) or 0,
            "target_ready_backlog_per_worker": (
                _safe_int(fleet_summary.get("target_ready_backlog_per_worker")) or 0
            ),
            "recommended_worker_count": _safe_int(fleet_summary.get("recommended_worker_count")) or 0,
            "worker_gap_count": _safe_int(fleet_summary.get("worker_gap_count")) or 0,
            "max_recommended_worker_count": _safe_int(fleet_summary.get("max_recommended_worker_count")) or 0,
            "sample_truncated": bool(fleet_summary.get("sample_truncated")),
        },
        "scaling_recommendation": {
            "recommended_action": _text_value(scaling_recommendation.get("recommended_action")) or "unknown",
            "recommended_worker_count": _safe_int(scaling_recommendation.get("recommended_worker_count")) or 0,
            "healthy_worker_count": _safe_int(scaling_recommendation.get("healthy_worker_count")) or 0,
            "worker_gap_count": _safe_int(scaling_recommendation.get("worker_gap_count")) or 0,
            "scale_basis": _text_value(scaling_recommendation.get("scale_basis")) or "unknown",
        },
        "sample_coverage": fleet_profile.get("sample_coverage") if isinstance(fleet_profile.get("sample_coverage"), dict) else {},
        "raw_worker_ids_persisted": False,
        "raw_urls_persisted": False,
        "payload_bytes_persisted": False,
        "artifact_paths_persisted": False,
        "worker_process_mutation": False,
    }


def _search_worker_fleet_recommendation_execution_policy(*, ledger_write: bool) -> dict[str, object]:
    return {
        "metadata_only": True,
        "derived_from_worker_fleet_profile": True,
        "recommendation_ledger_write": ledger_write,
        "external_autoscaler_invoked": False,
        "worker_process_probe": False,
        "worker_process_mutation": False,
        "search_document_write": False,
        "queue_mutation": False,
        "raw_worker_ids_returned": False,
    }


def _search_worker_fleet_recommendation_limitations() -> list[str]:
    return [
        "search_index_worker_fleet_recommendation_ledger",
        "bounded_search_index_worker_fleet_recommendation",
        "derived_from_search_index_work_item_worker_fleet_profile",
        "durable_recommendation_only",
        "not_autoscaler",
        "not_worker_membership_registry",
        "not_worker_process_probe",
        "not_worker_process_mutation",
        "not_distributed_search_backend",
        "raw_worker_ids_not_returned",
        "raw_urls_not_returned",
        "payload_bytes_not_returned",
        "artifact_paths_not_returned",
    ]


def _search_worker_fleet_target_action(*, desired_worker_count: int, current_worker_count: int) -> str:
    if desired_worker_count > current_worker_count:
        return "scale_out"
    if desired_worker_count < current_worker_count:
        return "scale_in"
    return "hold_steady"


def _search_worker_fleet_target_key(
    *,
    worker_group: str,
    source_recommendation_key: object,
    source_recommendation_id: int | None,
    desired_worker_count: int,
    current_worker_count: int,
    min_worker_count: int,
    max_worker_count: int,
    orchestration_action: str,
    now: datetime,
) -> str:
    bucket_at = now
    if bucket_at.tzinfo is not None:
        bucket_at = bucket_at.astimezone(timezone.utc)
    bucket_minute = (bucket_at.minute // 5) * 5
    bucket_text = bucket_at.replace(minute=bucket_minute, second=0, microsecond=0).isoformat()
    key_payload = {
        "worker_group": worker_group,
        "source_recommendation_key_hash_prefix": _hash_prefix(source_recommendation_key),
        "source_recommendation_id": source_recommendation_id,
        "desired_worker_count": desired_worker_count,
        "current_worker_count": current_worker_count,
        "min_worker_count": min_worker_count,
        "max_worker_count": max_worker_count,
        "orchestration_action": orchestration_action,
        "five_minute_bucket": bucket_text,
    }
    digest = hashlib.sha256(json.dumps(key_payload, sort_keys=True).encode("utf-8")).hexdigest()[:32]
    return f"search-worker-fleet-target:{digest}"


def _search_worker_fleet_target_payload(
    recommendation: object,
    *,
    worker_group: str,
    target_recorded_at: datetime,
    current_worker_count: int,
    desired_worker_count: int,
    min_worker_count: int,
    max_worker_count: int,
    orchestration_action: str,
) -> dict[str, object]:
    recommendation_json = getattr(recommendation, "recommendation_json", None)
    if not isinstance(recommendation_json, dict):
        recommendation_json = {}
    return {
        "profile": "search-index-worker-fleet-target-compact-v1",
        "source_profile": "search-index-work-item-worker-fleet-recommendation-record-v1",
        "target_recorded_at": target_recorded_at.isoformat(),
        "worker_group": worker_group,
        "status": "pending",
        "orchestration_action": orchestration_action,
        "desired_worker_count": desired_worker_count,
        "current_worker_count": current_worker_count,
        "min_worker_count": min_worker_count,
        "max_worker_count": max_worker_count,
        "source_recommendation_id": getattr(recommendation, "id", None),
        "source_recommendation_key_hash_prefix": _hash_prefix(getattr(recommendation, "recommendation_key", None)),
        "recommended_action": _text_value(getattr(recommendation, "recommended_action", None)) or "unknown",
        "recommended_worker_count": _safe_int(getattr(recommendation, "recommended_worker_count", None)) or 0,
        "healthy_worker_count": _safe_int(getattr(recommendation, "healthy_worker_count", None)) or 0,
        "worker_gap_count": _safe_int(getattr(recommendation, "worker_gap_count", None)) or 0,
        "ready_backlog_count": _safe_int(getattr(recommendation, "ready_backlog_count", None)) or 0,
        "recommendation_readiness_status": _text_value(getattr(recommendation, "readiness_status", None)) or "unknown",
        "recommendation_sample": {
            "profile": recommendation_json.get("profile"),
            "source_as_of": recommendation_json.get("source_as_of"),
            "readiness_status": recommendation_json.get("readiness_status"),
            "scaling_recommendation": recommendation_json.get("scaling_recommendation")
            if isinstance(recommendation_json.get("scaling_recommendation"), dict)
            else {},
        },
        "external_orchestrator_handoff": True,
        "external_orchestrator_invoked": False,
        "kubernetes_api_called": False,
        "worker_process_mutation": False,
        "raw_worker_ids_persisted": False,
        "raw_urls_persisted": False,
        "payload_bytes_persisted": False,
        "artifact_paths_persisted": False,
    }


def _search_worker_fleet_target_execution_policy(*, ledger_write: bool) -> dict[str, object]:
    return {
        "metadata_only": True,
        "derived_from_worker_fleet_recommendation": True,
        "target_ledger_write": ledger_write,
        "external_orchestrator_handoff": ledger_write,
        "external_orchestrator_invoked": False,
        "kubernetes_api_called": False,
        "worker_process_probe": False,
        "worker_process_mutation": False,
        "search_document_write": False,
        "queue_mutation": False,
        "raw_worker_ids_returned": False,
    }


def _search_worker_fleet_target_limitations() -> list[str]:
    return [
        "search_index_worker_fleet_target_ledger",
        "bounded_search_index_worker_fleet_target",
        "derived_from_search_index_worker_fleet_recommendation_ledger",
        "orchestrator_handoff_only",
        "durable_target_only",
        "not_kubernetes_api_call",
        "not_hpa_adapter",
        "not_autoscaler",
        "not_worker_membership_registry",
        "not_worker_process_probe",
        "not_worker_process_mutation",
        "not_distributed_search_backend",
        "raw_worker_ids_not_returned",
        "raw_urls_not_returned",
        "payload_bytes_not_returned",
        "artifact_paths_not_returned",
    ]


def _search_worker_fleet_target_orchestrator_hash(orchestrator_id: str) -> str:
    return hashlib.sha256(orchestrator_id.encode("utf-8")).hexdigest()


def _search_worker_fleet_target_claim_token_hash(claim_token: str) -> str:
    return hashlib.sha256(claim_token.encode("utf-8")).hexdigest()


def _search_worker_fleet_target_json(row: object) -> dict[str, object]:
    payload = getattr(row, "target_json", None)
    if isinstance(payload, dict):
        return dict(payload)
    return {}


def _claim_search_worker_fleet_target_row(
    row: object,
    *,
    orchestrator_id: str,
    claimed_at: datetime,
    visibility_timeout_seconds: int,
) -> tuple[str, dict[str, object]]:
    claim_token = secrets.token_urlsafe(32)
    claim_token_hash = _search_worker_fleet_target_claim_token_hash(claim_token)
    orchestrator_hash = _search_worker_fleet_target_orchestrator_hash(orchestrator_id)
    claim_expires_at = claimed_at + timedelta(seconds=visibility_timeout_seconds)
    claim = {
        "profile": "search-index-worker-fleet-target-claim-v1",
        "claimed_at": claimed_at.isoformat(),
        "claim_expires_at": claim_expires_at.isoformat(),
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "orchestrator_id_hash_prefix": orchestrator_hash[:16],
        "claim_token_hash": claim_token_hash,
        "claim_token_hash_prefix": claim_token_hash[:16],
        "raw_orchestrator_id_persisted": False,
        "claim_token_hash_only_persisted": True,
    }
    row.status = "claimed"
    row.orchestrator_id_hash = orchestrator_hash
    row.orchestrator_id_hash_prefix = orchestrator_hash[:16]
    row.claim_token_hash = claim_token_hash
    row.claimed_at = claimed_at
    row.claim_expires_at = claim_expires_at
    row.result_status = "claimed"
    row.last_error_kind = None
    row.attempt_count = (_safe_int(getattr(row, "attempt_count", None)) or 0) + 1
    target_json = _search_worker_fleet_target_json(row)
    target_json.update(
        {
            "status": "claimed",
            "last_claim": claim,
            "external_orchestrator_claimed": True,
            "external_orchestrator_completion_recorded": False,
            "kubernetes_api_called_by_webarchiver": False,
            "worker_process_mutation_by_webarchiver": False,
        }
    )
    row.target_json = target_json
    return claim_token, claim


def _search_worker_fleet_target_claim_response(
    *,
    row: object | None,
    claim_result: str,
    orchestrator_id: str,
    worker_group: str | None,
    visibility_timeout_seconds: int,
    claim_token: str | None,
    claim_token_hash_prefix: str | None,
    claimed_at: datetime,
    claim_expires_at: datetime | None,
) -> dict[str, object]:
    orchestrator_hash = _search_worker_fleet_target_orchestrator_hash(orchestrator_id)
    target = _search_worker_fleet_target_public_payload(row) if row is not None else None
    return {
        "profile": "search-index-worker-fleet-target-claim-next-v1",
        "source": "search_index_worker_fleet_targets",
        "claim_result": claim_result,
        "target_id": getattr(row, "id", None) if row is not None else None,
        "target_key_hash_prefix": _hash_prefix(getattr(row, "target_key", None)) if row is not None else None,
        "worker_group": _text_value(getattr(row, "worker_group", None)) if row is not None else worker_group,
        "orchestrator_id_hash_prefix": orchestrator_hash[:16],
        "claim_token": claim_token,
        "claim_token_returned_once": claim_token is not None,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "claim_token_hash_only_persisted": True,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "claimed_at": claimed_at.isoformat(),
        "claim_expires_at": claim_expires_at.isoformat() if claim_expires_at is not None else None,
        "target": target,
        "execution_policy": _search_worker_fleet_target_claim_execution_policy(claimed=row is not None),
        "limitations": _search_worker_fleet_target_claim_limitations(),
    }


def _search_worker_fleet_target_public_payload(row: object) -> dict[str, object]:
    return {
        "profile": "search-index-worker-fleet-target-public-v1",
        "target_id": getattr(row, "id", None),
        "target_key_hash_prefix": _hash_prefix(getattr(row, "target_key", None)),
        "worker_group": _text_value(getattr(row, "worker_group", None)),
        "status": _text_value(getattr(row, "status", None)),
        "orchestration_action": _text_value(getattr(row, "orchestration_action", None)),
        "desired_worker_count": _safe_int(getattr(row, "desired_worker_count", None)) or 0,
        "current_worker_count": _safe_int(getattr(row, "current_worker_count", None)) or 0,
        "min_worker_count": _safe_int(getattr(row, "min_worker_count", None)) or 0,
        "max_worker_count": _safe_int(getattr(row, "max_worker_count", None)) or 0,
        "source_recommendation_id": getattr(row, "source_recommendation_id", None),
        "source_recommendation_key_hash_prefix": _text_value(
            getattr(row, "source_recommendation_key_hash_prefix", None)
        ),
        "recommended_action": _text_value(getattr(row, "recommended_action", None)),
        "recommended_worker_count": _safe_int(getattr(row, "recommended_worker_count", None)) or 0,
        "healthy_worker_count": _safe_int(getattr(row, "healthy_worker_count", None)) or 0,
        "worker_gap_count": _safe_int(getattr(row, "worker_gap_count", None)) or 0,
        "ready_backlog_count": _safe_int(getattr(row, "ready_backlog_count", None)) or 0,
        "raw_worker_ids_returned": False,
        "raw_orchestrator_ids_returned": False,
        "raw_urls_returned": False,
        "payload_bytes_returned": False,
        "artifact_paths_returned": False,
    }


def _search_worker_fleet_target_claim_guard(
    row: object,
    *,
    orchestrator_id: str,
    claim_token: str,
    now: datetime,
) -> str:
    if _text_value(getattr(row, "status", None)) != "claimed":
        return "not_claimed"
    expected_orchestrator_hash = _text_value(getattr(row, "orchestrator_id_hash", None))
    if expected_orchestrator_hash is None:
        return "missing_orchestrator_claim"
    if _search_worker_fleet_target_orchestrator_hash(orchestrator_id) != expected_orchestrator_hash:
        return "orchestrator_mismatch"
    expected_claim_token_hash = _text_value(getattr(row, "claim_token_hash", None))
    if expected_claim_token_hash is None:
        return "missing_claim_token"
    if _search_worker_fleet_target_claim_token_hash(claim_token) != expected_claim_token_hash:
        return "claim_token_mismatch"
    claim_expires_at = _datetime_or_none(getattr(row, "claim_expires_at", None), reference=now)
    if claim_expires_at is not None and claim_expires_at <= now:
        return "lease_expired"
    return "active"


def _search_worker_fleet_target_json_with_completion(
    row: object,
    *,
    orchestrator_id: str,
    completion_status: str,
    completed_at: datetime,
    observed_worker_count: int | None,
    error_kind: str | None,
) -> dict[str, object]:
    orchestrator_hash = _search_worker_fleet_target_orchestrator_hash(orchestrator_id)
    claim_token_hash_prefix = _search_worker_fleet_target_claim_token_hash_prefix(row)
    completion = {
        "profile": "search-index-worker-fleet-target-completion-v1",
        "completed_at": completed_at.isoformat(),
        "completion_status": completion_status,
        "orchestrator_id_hash_prefix": orchestrator_hash[:16],
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "observed_worker_count": observed_worker_count,
        "error_kind": error_kind,
        "raw_orchestrator_id_persisted": False,
        "claim_token_hash_only_verified": True,
        "kubernetes_api_called_by_webarchiver": False,
        "worker_process_mutation_by_webarchiver": False,
    }
    target_json = _search_worker_fleet_target_json(row)
    target_json.update(
        {
            "status": completion_status,
            "last_completion": completion,
            "external_orchestrator_completion_recorded": True,
            "kubernetes_api_called_by_webarchiver": False,
            "worker_process_mutation_by_webarchiver": False,
        }
    )
    return target_json


def _search_worker_fleet_target_complete_response(
    *,
    row: object | None,
    completion_result: str,
    orchestrator_id: str,
    completed_at: datetime,
    lease_status: str,
    completion_status: str | None = None,
    observed_worker_count: int | None = None,
    error_kind: str | None = None,
    claim_token_hash_prefix: str | None = None,
) -> dict[str, object]:
    orchestrator_hash = _search_worker_fleet_target_orchestrator_hash(orchestrator_id)
    return {
        "profile": "search-index-worker-fleet-target-completion-v1",
        "source": "search_index_worker_fleet_targets",
        "completion_result": completion_result,
        "completion_status": completion_status,
        "target_id": getattr(row, "id", None) if row is not None else None,
        "target_key_hash_prefix": _hash_prefix(getattr(row, "target_key", None)) if row is not None else None,
        "worker_group": _text_value(getattr(row, "worker_group", None)) if row is not None else None,
        "status": _text_value(getattr(row, "status", None)) if row is not None else None,
        "lease_status": lease_status,
        "orchestrator_id_hash_prefix": orchestrator_hash[:16],
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "claim_token_hash_only_verified": completion_result == "completed",
        "observed_worker_count": observed_worker_count,
        "error_kind": error_kind,
        "completed_at": completed_at.isoformat(),
        "execution_policy": _search_worker_fleet_target_completion_execution_policy(
            completed=completion_result == "completed"
        ),
        "limitations": _search_worker_fleet_target_completion_limitations(),
    }


def _search_worker_fleet_target_claim_token_hash_prefix(row: object) -> str | None:
    claim_token_hash = _text_value(getattr(row, "claim_token_hash", None))
    if claim_token_hash is not None:
        return claim_token_hash[:16]
    target_json = _search_worker_fleet_target_json(row)
    last_claim = target_json.get("last_claim")
    if isinstance(last_claim, dict):
        claim_token_hash_prefix = _text_value(last_claim.get("claim_token_hash_prefix"))
        if claim_token_hash_prefix is not None:
            return claim_token_hash_prefix
    return None


def _search_worker_fleet_target_claim_execution_policy(*, claimed: bool) -> dict[str, object]:
    return {
        "metadata_only": True,
        "target_claim_mutation": claimed,
        "claim_token_returned_once": claimed,
        "claim_token_hash_write": claimed,
        "external_orchestrator_handoff": claimed,
        "kubernetes_api_called": False,
        "worker_process_probe": False,
        "worker_process_mutation": False,
        "search_document_write": False,
        "queue_mutation": False,
        "raw_worker_ids_returned": False,
        "raw_orchestrator_ids_returned": False,
    }


def _search_worker_fleet_target_claim_limitations() -> list[str]:
    return [
        "search_index_worker_fleet_target_claim_next",
        "bounded_pending_target_claim",
        "target_claim_token_returned_once",
        "claim_token_hash_only_persisted",
        "orchestrator_id_hash_only_persisted",
        "external_orchestrator_consumption_protocol",
        "not_kubernetes_api_call",
        "not_hpa_adapter",
        "not_autoscaler",
        "not_worker_membership_registry",
        "not_worker_process_probe",
        "not_worker_process_mutation",
        "not_distributed_search_backend",
        "raw_worker_ids_not_returned",
        "raw_orchestrator_ids_not_returned",
        "raw_urls_not_returned",
        "payload_bytes_not_returned",
        "artifact_paths_not_returned",
    ]


def _search_worker_fleet_target_completion_execution_policy(*, completed: bool) -> dict[str, object]:
    return {
        "metadata_only": True,
        "target_completion_mutation": completed,
        "claim_token_required": True,
        "claim_token_hash_only_verified": completed,
        "external_orchestrator_result_recorded": completed,
        "kubernetes_api_called": False,
        "worker_process_probe": False,
        "worker_process_mutation_by_webarchiver": False,
        "search_document_write": False,
        "queue_mutation": False,
        "raw_worker_ids_returned": False,
        "raw_orchestrator_ids_returned": False,
    }


def _search_worker_fleet_target_completion_limitations() -> list[str]:
    return [
        "search_index_worker_fleet_target_completion",
        "target_completion_only",
        "claim_token_required",
        "claim_token_hash_only_verified",
        "orchestrator_id_hash_only_verified",
        "external_orchestrator_result_recorded",
        "not_kubernetes_api_call",
        "not_hpa_adapter",
        "not_autoscaler",
        "not_worker_membership_registry",
        "not_worker_process_probe",
        "not_worker_process_mutation",
        "not_distributed_search_backend",
        "raw_worker_ids_not_returned",
        "raw_orchestrator_ids_not_returned",
        "raw_urls_not_returned",
        "payload_bytes_not_returned",
        "artifact_paths_not_returned",
    ]


def search_index_work_item_liveness_alert_profile(
    db: Session,
    *,
    limit: int = 100,
    expiring_soon_seconds: int = 60,
    heartbeat_stale_after_seconds: int = 120,
    expiring_soon_warning_threshold: int = 1,
    expiring_soon_critical_threshold: int = 100,
    expired_lease_warning_threshold: int = 1,
    expired_lease_critical_threshold: int = 10,
    missing_lease_warning_threshold: int = 1,
    missing_lease_critical_threshold: int = 5,
    stale_heartbeat_warning_threshold: int = 1,
    stale_heartbeat_critical_threshold: int = 10,
    missing_heartbeat_warning_threshold: int = 1,
    missing_heartbeat_critical_threshold: int = 10,
    oldest_expired_lease_age_warning_seconds: int = 300,
    oldest_expired_lease_age_critical_seconds: int = 1800,
    now: datetime | None = None,
) -> dict[str, object]:
    thresholds = {
        "expiring_soon_warning_threshold": expiring_soon_warning_threshold,
        "expiring_soon_critical_threshold": expiring_soon_critical_threshold,
        "expired_lease_warning_threshold": expired_lease_warning_threshold,
        "expired_lease_critical_threshold": expired_lease_critical_threshold,
        "missing_lease_warning_threshold": missing_lease_warning_threshold,
        "missing_lease_critical_threshold": missing_lease_critical_threshold,
        "stale_heartbeat_warning_threshold": stale_heartbeat_warning_threshold,
        "stale_heartbeat_critical_threshold": stale_heartbeat_critical_threshold,
        "missing_heartbeat_warning_threshold": missing_heartbeat_warning_threshold,
        "missing_heartbeat_critical_threshold": missing_heartbeat_critical_threshold,
        "oldest_expired_lease_age_warning_seconds": oldest_expired_lease_age_warning_seconds,
        "oldest_expired_lease_age_critical_seconds": oldest_expired_lease_age_critical_seconds,
    }
    for name, value in thresholds.items():
        _validate_alert_threshold(value, name=name)
    for warning_name, critical_name in (
        ("expiring_soon_warning_threshold", "expiring_soon_critical_threshold"),
        ("expired_lease_warning_threshold", "expired_lease_critical_threshold"),
        ("missing_lease_warning_threshold", "missing_lease_critical_threshold"),
        ("stale_heartbeat_warning_threshold", "stale_heartbeat_critical_threshold"),
        ("missing_heartbeat_warning_threshold", "missing_heartbeat_critical_threshold"),
        ("oldest_expired_lease_age_warning_seconds", "oldest_expired_lease_age_critical_seconds"),
    ):
        if thresholds[warning_name] > thresholds[critical_name]:
            raise ValueError(f"{warning_name} must be <= {critical_name}")

    liveness_profile = search_index_work_item_liveness_profile(
        db,
        limit=limit,
        expiring_soon_seconds=expiring_soon_seconds,
        heartbeat_stale_after_seconds=heartbeat_stale_after_seconds,
        now=now,
    )
    liveness_summary = liveness_profile["liveness_summary"]
    assert isinstance(liveness_summary, dict)
    alert_specs = [
        (
            "expiring_soon_claimed_work_items",
            int(liveness_summary.get("expiring_soon_lease_count") or 0),
            expiring_soon_warning_threshold,
            expiring_soon_critical_threshold,
        ),
        (
            "expired_claimed_work_items",
            int(liveness_summary.get("expired_lease_count") or 0),
            expired_lease_warning_threshold,
            expired_lease_critical_threshold,
        ),
        (
            "missing_lease_claimed_work_items",
            int(liveness_summary.get("missing_lease_count") or 0),
            missing_lease_warning_threshold,
            missing_lease_critical_threshold,
        ),
        (
            "stale_heartbeat_claimed_work_items",
            int(liveness_summary.get("stale_heartbeat_count") or 0),
            stale_heartbeat_warning_threshold,
            stale_heartbeat_critical_threshold,
        ),
        (
            "missing_heartbeat_claimed_work_items",
            int(liveness_summary.get("missing_heartbeat_count") or 0),
            missing_heartbeat_warning_threshold,
            missing_heartbeat_critical_threshold,
        ),
        (
            "oldest_expired_lease_age_seconds",
            int(liveness_summary.get("oldest_expired_lease_age_seconds") or 0),
            oldest_expired_lease_age_warning_seconds,
            oldest_expired_lease_age_critical_seconds,
        ),
    ]
    alerts: list[dict[str, object]] = []
    severity_order = {"ok": 0, "warning": 1, "critical": 2}
    alert_status = "ok"
    alert_counts = {"ok": 0, "warning": 0, "critical": 0}
    for alert_name, observed_value, warning_threshold, critical_threshold in alert_specs:
        severity = _severity_for_thresholds(
            observed_value,
            warning_threshold=warning_threshold,
            critical_threshold=critical_threshold,
        )
        alert_counts[severity] += 1
        if severity_order[severity] > severity_order[alert_status]:
            alert_status = severity
        alerts.append(
            {
                "alert_name": alert_name,
                "severity": severity,
                "observed_value": observed_value,
                "warning_threshold": warning_threshold,
                "critical_threshold": critical_threshold,
                "source": "search_index_work_item_liveness_profile",
            }
        )

    return {
        "profile": "search-index-work-item-liveness-alert-profile-v1",
        "source": "search_index_work_items",
        "as_of": liveness_profile["as_of"],
        "alert_status": alert_status,
        "alert_counts": alert_counts,
        "alerts": alerts,
        "thresholds": thresholds,
        "sample_coverage": liveness_profile["sample_coverage"],
        "liveness_summary": liveness_summary,
        "lease_status_counts": liveness_profile["lease_status_counts"],
        "heartbeat_status_counts": liveness_profile["heartbeat_status_counts"],
        "heartbeat_stage_counts": liveness_profile["heartbeat_stage_counts"],
        "execution_policy": {
            "metadata_only": True,
            "bounded_claimed_work_item_scan": True,
            "heartbeat_metadata_only": True,
            "payload_bytes_read": False,
            "search_document_write": False,
            "queue_mutation": False,
            "raw_urls_returned": False,
            "derived_from_liveness_profile": True,
        },
        "limitations": [
            "bounded_search_index_work_item_liveness_alert_profile",
            "derived_from_search_index_work_item_liveness_profile",
            "metadata_only_liveness_profile",
            "bounded_claimed_work_item_scan",
            "heartbeat_metadata_only",
            "not_prometheus_rule_engine",
            "not_notification_delivery",
            "not_worker_process_probe",
            "not_background_heartbeat_loop",
            "not_distributed_search_backend",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def search_index_work_item_slo_profile(
    db: Session,
    *,
    limit: int = 100,
    expiring_soon_seconds: int = 60,
    heartbeat_stale_after_seconds: int = 120,
    now: datetime | None = None,
) -> dict[str, object]:
    profile_now = now or datetime.now(timezone.utc)
    queue_alert_profile = search_index_work_queue_alert_profile(db, limit=limit, now=profile_now)
    liveness_alert_profile = search_index_work_item_liveness_alert_profile(
        db,
        limit=limit,
        expiring_soon_seconds=expiring_soon_seconds,
        heartbeat_stale_after_seconds=heartbeat_stale_after_seconds,
        now=profile_now,
    )
    objectives: list[dict[str, object]] = []
    for source_profile, category in (
        (queue_alert_profile, "queue"),
        (liveness_alert_profile, "worker_liveness"),
    ):
        alerts = source_profile.get("alerts")
        if not isinstance(alerts, list):
            continue
        for alert in alerts:
            if not isinstance(alert, dict):
                continue
            alert_name = _text_value(alert.get("alert_name")) or "unknown"
            severity = _text_value(alert.get("severity")) or "unknown"
            objectives.append(
                {
                    "objective_name": f"{category}.{alert_name}",
                    "category": category,
                    "slo_state": severity,
                    "observed_value": _safe_int(alert.get("observed_value")) or 0,
                    "warning_threshold": _safe_int(alert.get("warning_threshold")) or 0,
                    "critical_threshold": _safe_int(alert.get("critical_threshold")) or 0,
                    "source_profile": source_profile.get("profile"),
                    "source_alert_name": alert_name,
                }
            )
    severity_order = {"ok": 0, "warning": 1, "critical": 2}
    slo_status = "ok"
    objective_counts = {"ok": 0, "warning": 0, "critical": 0, "unknown": 0}
    for objective in objectives:
        state = _text_value(objective.get("slo_state")) or "unknown"
        if state not in objective_counts:
            state = "unknown"
        objective_counts[state] += 1
        if severity_order.get(state, -1) > severity_order.get(slo_status, -1):
            slo_status = state
    violating_objective_count = objective_counts["warning"] + objective_counts["critical"]
    return {
        "profile": "search-index-work-item-slo-profile-v1",
        "source": "search_index_work_items",
        "as_of": profile_now.isoformat(),
        "slo_status": slo_status,
        "objective_counts": objective_counts,
        "error_budget_summary": {
            "objective_count": len(objectives),
            "violating_objective_count": violating_objective_count,
            "critical_objective_count": objective_counts["critical"],
            "warning_objective_count": objective_counts["warning"],
            "error_budget_state": slo_status,
        },
        "objectives": objectives,
        "queue_alert_status": queue_alert_profile.get("alert_status"),
        "queue_alert_counts": queue_alert_profile.get("alert_counts"),
        "liveness_alert_status": liveness_alert_profile.get("alert_status"),
        "liveness_alert_counts": liveness_alert_profile.get("alert_counts"),
        "sample_coverage": {
            "limit": limit,
            "queue_sample_coverage": queue_alert_profile.get("sample_coverage"),
            "liveness_sample_coverage": liveness_alert_profile.get("sample_coverage"),
        },
        "queue_lag_summary": queue_alert_profile.get("lag_summary"),
        "liveness_summary": liveness_alert_profile.get("liveness_summary"),
        "execution_policy": {
            "metadata_only": True,
            "bounded_queue_sample": True,
            "bounded_claimed_work_item_scan": True,
            "derived_from_alert_profiles": True,
            "payload_bytes_read": False,
            "search_document_write": False,
            "queue_mutation": False,
            "notification_delivery": False,
            "metrics_export": False,
        },
        "limitations": [
            "search_index_work_item_slo_profile",
            "metadata_only_slo_profile",
            "derived_from_search_index_work_queue_alert_profile",
            "derived_from_search_index_work_item_liveness_alert_profile",
            "bounded_queue_and_claimed_work_item_scan",
            "not_prometheus_rule_engine",
            "not_opentelemetry_exporter",
            "not_notification_delivery",
            "not_on_call_runbook",
            "not_worker_process_probe",
            "not_background_heartbeat_loop",
            "not_distributed_search_backend",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def search_index_work_item_runbook_profile(
    db: Session,
    *,
    limit: int = 100,
    expiring_soon_seconds: int = 60,
    heartbeat_stale_after_seconds: int = 120,
    now: datetime | None = None,
) -> dict[str, object]:
    slo_profile = search_index_work_item_slo_profile(
        db,
        limit=limit,
        expiring_soon_seconds=expiring_soon_seconds,
        heartbeat_stale_after_seconds=heartbeat_stale_after_seconds,
        now=now,
    )
    objectives = slo_profile.get("objectives")
    recommended_actions: list[dict[str, object]] = []
    action_counts = {"warning": 0, "critical": 0, "unknown": 0}
    if isinstance(objectives, list):
        for objective in objectives:
            if not isinstance(objective, dict):
                continue
            state = _text_value(objective.get("slo_state")) or "unknown"
            if state == "ok":
                continue
            if state not in action_counts:
                state = "unknown"
            action_counts[state] += 1
            action = _search_work_item_runbook_action(objective)
            recommended_actions.append(
                {
                    "objective_name": _text_value(objective.get("objective_name")) or "unknown",
                    "category": _text_value(objective.get("category")) or "unknown",
                    "slo_state": state,
                    "observed_value": _safe_int(objective.get("observed_value")) or 0,
                    "warning_threshold": _safe_int(objective.get("warning_threshold")) or 0,
                    "critical_threshold": _safe_int(objective.get("critical_threshold")) or 0,
                    "recommended_action": action["recommended_action"],
                    "operator_steps": action["operator_steps"],
                    "related_cli": action["related_cli"],
                    "related_api": action["related_api"],
                    "automation_policy": {
                        "auto_remediation": False,
                        "requires_operator_review": True,
                    },
                }
            )
    return {
        "profile": "search-index-work-item-runbook-profile-v1",
        "source": "search_index_work_item_slo_profile",
        "as_of": slo_profile.get("as_of"),
        "runbook_status": slo_profile.get("slo_status"),
        "action_counts": action_counts,
        "recommended_action_count": len(recommended_actions),
        "recommended_actions": recommended_actions,
        "slo_summary": {
            "slo_status": slo_profile.get("slo_status"),
            "objective_counts": slo_profile.get("objective_counts"),
            "error_budget_summary": slo_profile.get("error_budget_summary"),
        },
        "sample_coverage": slo_profile.get("sample_coverage"),
        "execution_policy": {
            "metadata_only": True,
            "read_only": True,
            "derived_from_slo_profile": True,
            "payload_bytes_read": False,
            "search_document_write": False,
            "queue_mutation": False,
            "notification_delivery": False,
            "auto_remediation": False,
        },
        "limitations": [
            "search_index_work_item_runbook_profile",
            "metadata_only_runbook_profile",
            "derived_from_search_index_work_item_slo_profile",
            "bounded_queue_and_claimed_work_item_scan",
            "operator_guidance_only",
            "not_alertmanager_rule",
            "not_notification_delivery",
            "not_auto_remediation",
            "not_on_call_rotation_system",
            "not_worker_process_probe",
            "not_background_heartbeat_loop",
            "raw_urls_not_returned",
            "worker_ids_not_returned",
            "claim_tokens_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def search_index_work_item_prometheus_metrics(
    db: Session,
    *,
    limit: int = 100,
    expiring_soon_seconds: int = 60,
    heartbeat_stale_after_seconds: int = 120,
    now: datetime | None = None,
) -> str:
    slo_profile = search_index_work_item_slo_profile(
        db,
        limit=limit,
        expiring_soon_seconds=expiring_soon_seconds,
        heartbeat_stale_after_seconds=heartbeat_stale_after_seconds,
        now=now,
    )
    status = _text_value(slo_profile.get("slo_status")) or "unknown"
    status_value = {"ok": 0, "warning": 1, "critical": 2}.get(status, -1)
    objective_counts = slo_profile.get("objective_counts")
    if not isinstance(objective_counts, dict):
        objective_counts = {}
    error_budget_summary = slo_profile.get("error_budget_summary")
    if not isinstance(error_budget_summary, dict):
        error_budget_summary = {}

    lines = [
        "# HELP webarchiver_search_work_item_slo_status Search index work item SLO status (0 ok, 1 warning, 2 critical, -1 unknown).",
        "# TYPE webarchiver_search_work_item_slo_status gauge",
        _prometheus_metric_line("webarchiver_search_work_item_slo_status", status_value),
        "# HELP webarchiver_search_work_item_objectives_total Search index work item SLO objective count by state.",
        "# TYPE webarchiver_search_work_item_objectives_total gauge",
    ]
    for state in ("ok", "warning", "critical", "unknown"):
        lines.append(
            _prometheus_metric_line(
                "webarchiver_search_work_item_objectives_total",
                _safe_int(objective_counts.get(state)) or 0,
                {"state": state},
            )
        )

    lines.extend(
        [
            "# HELP webarchiver_search_work_item_error_budget_violating_objectives Search index work item SLO objectives currently warning or critical.",
            "# TYPE webarchiver_search_work_item_error_budget_violating_objectives gauge",
            _prometheus_metric_line(
                "webarchiver_search_work_item_error_budget_violating_objectives",
                _safe_int(error_budget_summary.get("violating_objective_count")) or 0,
            ),
            "# HELP webarchiver_search_work_item_error_budget_critical_objectives Search index work item SLO objectives currently critical.",
            "# TYPE webarchiver_search_work_item_error_budget_critical_objectives gauge",
            _prometheus_metric_line(
                "webarchiver_search_work_item_error_budget_critical_objectives",
                _safe_int(error_budget_summary.get("critical_objective_count")) or 0,
            ),
            "# HELP webarchiver_search_work_item_error_budget_warning_objectives Search index work item SLO objectives currently warning.",
            "# TYPE webarchiver_search_work_item_error_budget_warning_objectives gauge",
            _prometheus_metric_line(
                "webarchiver_search_work_item_error_budget_warning_objectives",
                _safe_int(error_budget_summary.get("warning_objective_count")) or 0,
            ),
            "# HELP webarchiver_search_work_item_objective_observed_value Search index work item SLO objective observed value.",
            "# TYPE webarchiver_search_work_item_objective_observed_value gauge",
            "# HELP webarchiver_search_work_item_objective_warning_threshold Search index work item SLO objective warning threshold.",
            "# TYPE webarchiver_search_work_item_objective_warning_threshold gauge",
            "# HELP webarchiver_search_work_item_objective_critical_threshold Search index work item SLO objective critical threshold.",
            "# TYPE webarchiver_search_work_item_objective_critical_threshold gauge",
        ]
    )

    objectives = slo_profile.get("objectives")
    if isinstance(objectives, list):
        for objective in objectives:
            if not isinstance(objective, dict):
                continue
            labels = {
                "category": _text_value(objective.get("category")) or "unknown",
                "objective": _text_value(objective.get("source_alert_name")) or "unknown",
                "state": _text_value(objective.get("slo_state")) or "unknown",
            }
            lines.append(
                _prometheus_metric_line(
                    "webarchiver_search_work_item_objective_observed_value",
                    _safe_int(objective.get("observed_value")) or 0,
                    labels,
                )
            )
            threshold_labels = {
                "category": labels["category"],
                "objective": labels["objective"],
            }
            lines.append(
                _prometheus_metric_line(
                    "webarchiver_search_work_item_objective_warning_threshold",
                    _safe_int(objective.get("warning_threshold")) or 0,
                    threshold_labels,
                )
            )
            lines.append(
                _prometheus_metric_line(
                    "webarchiver_search_work_item_objective_critical_threshold",
                    _safe_int(objective.get("critical_threshold")) or 0,
                    threshold_labels,
                )
            )

    lines.extend(
        [
            "# HELP webarchiver_search_work_item_slo_sample_limit Bounded row sample limit used to derive the search work item SLO metrics snapshot.",
            "# TYPE webarchiver_search_work_item_slo_sample_limit gauge",
            _prometheus_metric_line("webarchiver_search_work_item_slo_sample_limit", limit),
        ]
    )
    return "\n".join(lines) + "\n"


def search_index_work_item_prometheus_alert_rules() -> str:
    return "\n".join(
        [
            "# profile: search-index-work-item-prometheus-alert-rules-v1",
            "# limitations: prometheus_alert_rule_template,not_prometheus_rule_engine,not_alertmanager_delivery,not_notification_delivery",
            "groups:",
            "- name: webarchiver.search_work_item_slo",
            "  rules:",
            "  - alert: WebArchiverSearchWorkItemSloCritical",
            "    expr: webarchiver_search_work_item_slo_status >= 2",
            "    for: 2m",
            "    labels:",
            "      severity: critical",
            "      service: webarchiver",
            "      subsystem: search",
            "    annotations:",
            "      summary: Search index work item SLO is critical",
            "      description: Search index work item queue or worker liveness SLO has critical objectives.",
            "      runbook: GET /api/search/work-item-runbook-profile",
            "  - alert: WebArchiverSearchWorkItemSloWarning",
            "    expr: webarchiver_search_work_item_slo_status == 1",
            "    for: 5m",
            "    labels:",
            "      severity: warning",
            "      service: webarchiver",
            "      subsystem: search",
            "    annotations:",
            "      summary: Search index work item SLO is warning",
            "      description: Search index work item queue or worker liveness SLO has warning objectives.",
            "      runbook: GET /api/search/work-item-runbook-profile",
            "  - alert: WebArchiverSearchWorkItemErrorBudgetViolations",
            "    expr: webarchiver_search_work_item_error_budget_violating_objectives > 0",
            "    for: 5m",
            "    labels:",
            "      severity: warning",
            "      service: webarchiver",
            "      subsystem: search",
            "    annotations:",
            "      summary: Search index work item SLO has violating objectives",
            "      description: One or more search index work item SLO objectives are warning or critical.",
            "      runbook: GET /api/search/work-item-runbook-profile",
        ]
    ) + "\n"


def _validated_webhook_url(webhook_url: str, *, allow_insecure_http: bool = False) -> tuple[str, ParseResult]:
    webhook_url_text = _required_queue_text(webhook_url, field_name="webhook_url", max_length=2048)
    parsed_url = urlparse(webhook_url_text)
    if parsed_url.scheme not in {"https", "http"} or not parsed_url.netloc:
        raise ValueError("webhook_url must be an absolute https URL")
    if parsed_url.scheme != "https" and not allow_insecure_http:
        raise ValueError("webhook_url must use https unless allow_insecure_http is true")
    return webhook_url_text, parsed_url


def _search_alert_status_meets_minimum(status: str, min_status: str) -> bool:
    severity_order = {"ok": 0, "warning": 1, "critical": 2, "unknown": -1}
    return severity_order.get(status, -1) >= severity_order[min_status]


def _search_work_item_alert_webhook_payload(
    runbook_profile: dict[str, object],
    *,
    min_status: str,
) -> dict[str, object]:
    return {
        "profile": "search-index-work-item-alert-webhook-payload-v1",
        "source": "search_index_work_item_runbook_profile",
        "alert_status": _text_value(runbook_profile.get("runbook_status")) or "unknown",
        "min_status": min_status,
        "recommended_action_count": runbook_profile.get("recommended_action_count"),
        "action_counts": runbook_profile.get("action_counts"),
        "recommended_actions": runbook_profile.get("recommended_actions"),
        "slo_summary": runbook_profile.get("slo_summary"),
        "sample_coverage": runbook_profile.get("sample_coverage"),
        "delivery_boundaries": {
            "low_cardinality_payload_only": True,
            "raw_urls_included": False,
            "worker_ids_included": False,
            "claim_tokens_included": False,
            "artifact_paths_included": False,
            "webhook_url_included": False,
        },
    }


def _post_search_alert_webhook_payload(
    webhook_url: str,
    payload: dict[str, object],
    *,
    timeout_seconds: int,
) -> tuple[int | None, str | None]:
    request_body = json.dumps(payload, sort_keys=True).encode("utf-8")
    webhook_request = urllib_request.Request(
        webhook_url,
        data=request_body,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "webarchiver-search-work-item-alert/1",
        },
        method="POST",
    )
    try:
        with urllib_request.urlopen(webhook_request, timeout=timeout_seconds) as response:
            http_status = _safe_int(getattr(response, "status", None))
            if http_status is None:
                http_status = _safe_int(response.getcode())
            return http_status or 0, None
    except urllib_error.HTTPError as exc:
        return _safe_int(getattr(exc, "code", None)), type(exc).__name__
    except Exception as exc:  # pragma: no cover - exact urllib exception classes vary by runtime.
        return None, type(exc).__name__


def _search_alert_notification_execution_policy(*, notification_delivery: bool) -> dict[str, object]:
    return {
        "notification_delivery": notification_delivery,
        "durable_notification_queue": True,
        "delivery_ledger": True,
        "dry_run_default": True,
        "https_required_by_default": True,
        "low_cardinality_payload_only": True,
        "payload_bytes_read": False,
        "search_document_write": False,
        "webhook_url_hash_only_persisted": True,
        "webhook_url_returned": False,
        "auto_remediation": False,
    }


def _search_alert_notification_limitations() -> list[str]:
    return [
        "search_index_work_item_alert_notification_delivery_queue",
        "bounded_single_notification_delivery",
        "low_cardinality_notification_payload",
        "webhook_url_hash_only_persisted",
        "webhook_url_required_at_delivery_time",
        "not_raw_webhook_url_store",
        "not_secret_manager",
        "not_alertmanager_delivery",
        "not_on_call_rotation_system",
        "not_auto_remediation",
        "raw_urls_not_returned",
        "worker_ids_not_returned",
        "claim_tokens_not_returned",
        "payload_bytes_not_returned",
        "artifact_paths_not_returned",
    ]


def _is_sqlalchemy_session(db: object) -> bool:
    return isinstance(db, Session)


def _removed_search_index_alert_notification_queue_profile(
    *,
    limit: int,
    target_key: str | None,
    now: datetime,
) -> dict[str, object]:
    return {
        "profile": "search-index-alert-notification-queue-profile-v1",
        "source": "search_index_work_item_runbook_profile",
        "queue_table": None,
        "removed_table": "search_index_alert_notifications",
        "removed_queue_table_query": False,
        "queue_status": "skipped_removed_queue",
        "as_of": now.isoformat(),
        "target_key_filter": target_key,
        "sample_coverage": {
            "limit": limit,
            "sampled_notification_count": 0,
            "notification_sample_truncated": False,
        },
        "notification_status_counts": {"skipped_removed_queue": 1},
        "alert_status_counts": {},
        "notification_kind_counts": {},
        "error_kind_counts": {},
        "http_status_counts": {},
        "delivery_summary": {
            "pending_due_count": 0,
            "pending_delayed_count": 0,
            "retry_pending_count": 0,
            "sent_count": 0,
            "failed_count": 0,
            "oldest_due_age_seconds": None,
            "oldest_pending_created_age_seconds": None,
        },
        "notification_profiles": [],
        "execution_policy": {
            "metadata_only": True,
            "bounded_notification_sample": False,
            "removed_queue_table_query": False,
            "payload_bytes_read": False,
            "search_document_write": False,
            "queue_mutation": False,
            "notification_delivery": False,
            "webhook_url_returned": False,
            "webhook_url_hash_only_returned": True,
        },
        "limitations": [
            "search_index_alert_notification_queue_removed",
            "no_persisted_notification_queue_rows",
            "metadata_only_notification_queue_sample",
            "not_notification_delivery",
            "not_secret_manager",
            "not_alertmanager_delivery",
            "not_on_call_rotation_system",
            "webhook_url_hash_only_returned",
            "raw_webhook_urls_not_returned",
            "raw_urls_not_returned",
            "worker_ids_not_returned",
            "claim_tokens_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def _search_alert_notification_key(
    *,
    target_key: str,
    min_status: str,
    alert_status: str,
    action_count: int,
    now: datetime,
) -> str:
    bucket_at = now
    if bucket_at.tzinfo is not None:
        bucket_at = bucket_at.astimezone(timezone.utc)
    bucket_text = bucket_at.replace(minute=0, second=0, microsecond=0).isoformat()
    key_payload = {
        "target_key": target_key,
        "min_status": min_status,
        "alert_status": alert_status,
        "action_count": action_count,
        "hour_bucket": bucket_text,
    }
    digest = hashlib.sha256(json.dumps(key_payload, sort_keys=True).encode("utf-8")).hexdigest()[:32]
    return f"search-alert:{digest}"


def deliver_search_index_work_item_alert_webhook(
    db: Session,
    *,
    webhook_url: str,
    dry_run: bool = True,
    min_status: str = "warning",
    timeout_seconds: int = 5,
    limit: int = 100,
    expiring_soon_seconds: int = 60,
    heartbeat_stale_after_seconds: int = 120,
    allow_insecure_http: bool = False,
    now: datetime | None = None,
) -> dict[str, object]:
    webhook_url_text, parsed_url = _validated_webhook_url(webhook_url, allow_insecure_http=allow_insecure_http)
    if min_status not in {"warning", "critical"}:
        raise ValueError("min_status must be warning or critical")
    if isinstance(timeout_seconds, bool) or not 1 <= timeout_seconds <= 30:
        raise ValueError("timeout_seconds must be between 1 and 30")

    runbook_profile = search_index_work_item_runbook_profile(
        db,
        limit=limit,
        expiring_soon_seconds=expiring_soon_seconds,
        heartbeat_stale_after_seconds=heartbeat_stale_after_seconds,
        now=now,
    )
    runbook_status = _text_value(runbook_profile.get("runbook_status")) or "unknown"
    notification_required = _search_alert_status_meets_minimum(runbook_status, min_status)
    payload = _search_work_item_alert_webhook_payload(runbook_profile, min_status=min_status)
    delivery_result = "dry_run"
    sent = False
    http_status: int | None = None
    error_kind: str | None = None
    if not dry_run and notification_required:
        http_status, error_kind = _post_search_alert_webhook_payload(
            webhook_url_text,
            payload,
            timeout_seconds=timeout_seconds,
        )
        sent = http_status is not None and 200 <= http_status < 300
        if sent:
            delivery_result = "sent"
        elif http_status is not None:
            delivery_result = "http_error"
        else:
            delivery_result = "failed"
    elif not notification_required:
        delivery_result = "skipped_below_threshold"

    return {
        "profile": "search-index-work-item-alert-webhook-notification-v1",
        "source": "search_index_work_item_runbook_profile",
        "delivery_result": delivery_result,
        "dry_run": dry_run,
        "sent": sent,
        "notification_required": notification_required,
        "alert_status": runbook_status,
        "min_status": min_status,
        "http_status": http_status,
        "error_kind": error_kind,
        "webhook_url_hash_prefix": _hash_prefix(webhook_url_text),
        "webhook_scheme": parsed_url.scheme,
        "payload_profile": payload["profile"],
        "payload": payload,
        "execution_policy": {
            "notification_delivery": bool(not dry_run and notification_required),
            "dry_run_default": True,
            "https_required_by_default": True,
            "low_cardinality_payload_only": True,
            "payload_bytes_read": False,
            "search_document_write": False,
            "queue_mutation": False,
            "webhook_url_returned": False,
            "auto_remediation": False,
        },
        "limitations": [
            "search_index_work_item_alert_webhook_notification",
            "explicit_send_required",
            "webhook_url_hash_only_returned",
            "low_cardinality_notification_payload",
            "derived_from_search_index_work_item_runbook_profile",
            "not_notification_retry_queue",
            "not_delivery_ledger",
            "not_secret_manager",
            "not_on_call_rotation_system",
            "not_alertmanager_delivery",
            "not_auto_remediation",
            "raw_urls_not_returned",
            "worker_ids_not_returned",
            "claim_tokens_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def enqueue_search_index_work_item_alert_notification(
    db: Session,
    *,
    webhook_url: str,
    target_key: str = "default",
    min_status: str = "warning",
    max_attempts: int = 3,
    limit: int = 100,
    expiring_soon_seconds: int = 60,
    heartbeat_stale_after_seconds: int = 120,
    allow_insecure_http: bool = False,
    now: datetime | None = None,
) -> dict[str, object]:
    enqueue_now = now or datetime.now(timezone.utc)
    target_key_text = _required_queue_text(target_key, field_name="target_key", max_length=96)
    webhook_url_text, parsed_url = _validated_webhook_url(webhook_url, allow_insecure_http=allow_insecure_http)
    if min_status not in {"warning", "critical"}:
        raise ValueError("min_status must be warning or critical")
    if isinstance(max_attempts, bool) or not 1 <= max_attempts <= 10:
        raise ValueError("max_attempts must be between 1 and 10")

    runbook_profile = search_index_work_item_runbook_profile(
        db,
        limit=limit,
        expiring_soon_seconds=expiring_soon_seconds,
        heartbeat_stale_after_seconds=heartbeat_stale_after_seconds,
        now=enqueue_now,
    )
    alert_status = _text_value(runbook_profile.get("runbook_status")) or "unknown"
    notification_required = _search_alert_status_meets_minimum(alert_status, min_status)
    payload = _search_work_item_alert_webhook_payload(runbook_profile, min_status=min_status)
    if not notification_required:
        return {
            "profile": "search-index-work-item-alert-notification-enqueue-v1",
            "source": "search_index_work_item_runbook_profile",
            "enqueue_result": "skipped_below_threshold",
            "enqueued_notification_count": 0,
            "notification_required": False,
            "alert_status": alert_status,
            "min_status": min_status,
            "target_key": target_key_text,
            "target_url_hash_prefix": _hash_prefix(webhook_url_text),
            "payload_profile": payload["profile"],
            "execution_policy": _search_alert_notification_execution_policy(notification_delivery=False),
            "limitations": _search_alert_notification_limitations(),
        }

    notification_key = _search_alert_notification_key(
        target_key=target_key_text,
        min_status=min_status,
        alert_status=alert_status,
        action_count=_safe_int(runbook_profile.get("recommended_action_count")) or 0,
        now=enqueue_now,
    )
    if _is_sqlalchemy_session(db):
        execution_policy = _search_alert_notification_execution_policy(notification_delivery=False)
        execution_policy["durable_notification_queue"] = False
        execution_policy["delivery_ledger"] = False
        execution_policy["removed_queue_table_query"] = False
        return {
            "profile": "search-index-work-item-alert-notification-enqueue-v1",
            "source": "search_index_work_item_runbook_profile",
            "enqueue_result": "skipped_removed_queue",
            "enqueued_notification_count": 0,
            "notification_id": None,
            "notification_key_hash_prefix": _hash_prefix(notification_key),
            "notification_required": True,
            "alert_status": alert_status,
            "min_status": min_status,
            "target_key": target_key_text,
            "target_url_hash_prefix": _hash_prefix(webhook_url_text),
            "payload_profile": payload["profile"],
            "queue_table": None,
            "removed_table": "search_index_alert_notifications",
            "removed_queue_table_query": False,
            "execution_policy": execution_policy,
            "limitations": [
                *_search_alert_notification_limitations(),
                "search_index_alert_notification_queue_removed",
                "no_persisted_notification_queue_rows",
            ],
        }
    existing = (
        db.query(SearchIndexAlertNotification)
        .filter(SearchIndexAlertNotification.notification_key == notification_key)
        .one_or_none()
    )
    if existing is not None:
        return {
            "profile": "search-index-work-item-alert-notification-enqueue-v1",
            "source": "search_index_work_item_runbook_profile",
            "enqueue_result": "skipped_existing_notification",
            "enqueued_notification_count": 0,
            "notification_id": getattr(existing, "id", None),
            "notification_key_hash_prefix": _hash_prefix(notification_key),
            "notification_required": True,
            "alert_status": alert_status,
            "min_status": min_status,
            "target_key": target_key_text,
            "target_url_hash_prefix": _hash_prefix(webhook_url_text),
            "payload_profile": payload["profile"],
            "execution_policy": _search_alert_notification_execution_policy(notification_delivery=False),
            "limitations": _search_alert_notification_limitations(),
        }

    row = SearchIndexAlertNotification(
        notification_key=notification_key,
        target_key=target_key_text,
        target_url_hash_prefix=_hash_prefix(webhook_url_text) or "",
        notification_kind="search_work_item_slo",
        status="pending",
        min_status=min_status,
        alert_status=alert_status,
        attempt_count=0,
        max_attempts=max_attempts,
        next_attempt_at=enqueue_now,
        payload_json=payload,
        delivery_json={
            "profile": "search-index-work-item-alert-notification-delivery-metadata-v1",
            "webhook_scheme": parsed_url.scheme,
            "webhook_url_persisted": False,
            "webhook_url_hash_prefix": _hash_prefix(webhook_url_text),
            "created_from_runbook_profile": runbook_profile.get("profile"),
        },
    )
    db.add(row)
    db.flush()
    return {
        "profile": "search-index-work-item-alert-notification-enqueue-v1",
        "source": "search_index_work_item_runbook_profile",
        "enqueue_result": "enqueued",
        "enqueued_notification_count": 1,
        "notification_id": getattr(row, "id", None),
        "notification_key_hash_prefix": _hash_prefix(notification_key),
        "notification_required": True,
        "alert_status": alert_status,
        "min_status": min_status,
        "target_key": target_key_text,
        "target_url_hash_prefix": _hash_prefix(webhook_url_text),
        "payload_profile": payload["profile"],
        "execution_policy": _search_alert_notification_execution_policy(notification_delivery=False),
        "limitations": _search_alert_notification_limitations(),
    }


def deliver_next_search_index_work_item_alert_notification(
    db: Session,
    *,
    webhook_url: str,
    target_key: str = "default",
    dry_run: bool = True,
    retry_delay_seconds: int = 300,
    timeout_seconds: int = 5,
    allow_insecure_http: bool = False,
    now: datetime | None = None,
) -> dict[str, object]:
    delivery_now = now or datetime.now(timezone.utc)
    target_key_text = _required_queue_text(target_key, field_name="target_key", max_length=96)
    webhook_url_text, parsed_url = _validated_webhook_url(webhook_url, allow_insecure_http=allow_insecure_http)
    if isinstance(retry_delay_seconds, bool) or not 0 <= retry_delay_seconds <= 86_400:
        raise ValueError("retry_delay_seconds must be between 0 and 86400")
    if isinstance(timeout_seconds, bool) or not 1 <= timeout_seconds <= 30:
        raise ValueError("timeout_seconds must be between 1 and 30")
    if _is_sqlalchemy_session(db):
        execution_policy = _search_alert_notification_execution_policy(notification_delivery=False)
        execution_policy["durable_notification_queue"] = False
        execution_policy["delivery_ledger"] = False
        execution_policy["removed_queue_table_query"] = False
        return {
            "profile": "search-index-work-item-alert-notification-delivery-v1",
            "source": "search_index_work_item_runbook_profile",
            "delivery_result": "skipped_removed_queue",
            "dry_run": dry_run,
            "sent": False,
            "target_key": target_key_text,
            "target_url_hash_prefix": _hash_prefix(webhook_url_text),
            "queue_table": None,
            "removed_table": "search_index_alert_notifications",
            "removed_queue_table_query": False,
            "execution_policy": execution_policy,
            "limitations": [
                *_search_alert_notification_limitations(),
                "search_index_alert_notification_queue_removed",
                "no_persisted_notification_queue_rows",
            ],
        }
    rows = list(
        db.query(SearchIndexAlertNotification)
        .filter(
            SearchIndexAlertNotification.status == "pending",
            SearchIndexAlertNotification.target_key == target_key_text,
            SearchIndexAlertNotification.next_attempt_at <= delivery_now,
        )
        .order_by(SearchIndexAlertNotification.next_attempt_at.asc(), SearchIndexAlertNotification.id.asc())
        .with_for_update(skip_locked=True)
        .limit(2)
        .all()
    )
    due_rows = [
        row
        for row in rows
        if _text_value(getattr(row, "status", None)) == "pending"
        and _text_value(getattr(row, "target_key", None)) == target_key_text
        and (_datetime_or_none(getattr(row, "next_attempt_at", None), reference=delivery_now) or delivery_now)
        <= delivery_now
    ]
    if not due_rows:
        return {
            "profile": "search-index-work-item-alert-notification-delivery-v1",
            "source": "search_index_alert_notifications",
            "delivery_result": "idle",
            "dry_run": dry_run,
            "sent": False,
            "target_key": target_key_text,
            "target_url_hash_prefix": _hash_prefix(webhook_url_text),
            "execution_policy": _search_alert_notification_execution_policy(notification_delivery=False),
            "limitations": _search_alert_notification_limitations(),
        }
    row = due_rows[0]
    expected_url_hash_prefix = _text_value(getattr(row, "target_url_hash_prefix", None))
    actual_url_hash_prefix = _hash_prefix(webhook_url_text)
    if expected_url_hash_prefix != actual_url_hash_prefix:
        return {
            "profile": "search-index-work-item-alert-notification-delivery-v1",
            "source": "search_index_alert_notifications",
            "delivery_result": "target_url_hash_mismatch",
            "dry_run": dry_run,
            "sent": False,
            "notification_id": getattr(row, "id", None),
            "target_key": target_key_text,
            "target_url_hash_prefix": actual_url_hash_prefix,
            "expected_target_url_hash_prefix": expected_url_hash_prefix,
            "execution_policy": _search_alert_notification_execution_policy(notification_delivery=False),
            "limitations": _search_alert_notification_limitations(),
        }

    payload = getattr(row, "payload_json", None)
    if not isinstance(payload, dict):
        payload = {"profile": "search-index-work-item-alert-webhook-payload-v1", "payload_missing": True}
    delivery_result = "dry_run"
    sent = False
    http_status: int | None = None
    error_kind: str | None = None
    if not dry_run:
        http_status, error_kind = _post_search_alert_webhook_payload(
            webhook_url_text,
            payload,
            timeout_seconds=timeout_seconds,
        )
        sent = http_status is not None and 200 <= http_status < 300
        row.attempt_count = (_safe_int(getattr(row, "attempt_count", None)) or 0) + 1
        row.last_attempt_at = delivery_now
        row.last_http_status = http_status
        row.last_error_kind = error_kind
        if sent:
            delivery_result = "sent"
            row.status = "sent"
            row.delivered_at = delivery_now
        else:
            max_attempts = _safe_int(getattr(row, "max_attempts", None)) or 3
            if row.attempt_count >= max_attempts:
                delivery_result = "failed"
                row.status = "failed"
            else:
                delivery_result = "retry_scheduled"
                row.status = "pending"
                row.next_attempt_at = delivery_now + timedelta(seconds=retry_delay_seconds)
        row.delivery_json = {
            "profile": "search-index-work-item-alert-notification-delivery-result-v1",
            "delivery_result": delivery_result,
            "webhook_scheme": parsed_url.scheme,
            "webhook_url_persisted": False,
            "webhook_url_hash_prefix": actual_url_hash_prefix,
            "attempt_count": row.attempt_count,
            "http_status": http_status,
            "error_kind": error_kind,
        }
        db.flush()
    return {
        "profile": "search-index-work-item-alert-notification-delivery-v1",
        "source": "search_index_alert_notifications",
        "delivery_result": delivery_result,
        "dry_run": dry_run,
        "sent": sent,
        "notification_id": getattr(row, "id", None),
        "notification_status": getattr(row, "status", None),
        "attempt_count": getattr(row, "attempt_count", None),
        "target_key": target_key_text,
        "target_url_hash_prefix": actual_url_hash_prefix,
        "payload_profile": payload.get("profile"),
        "http_status": http_status,
        "error_kind": error_kind,
        "execution_policy": _search_alert_notification_execution_policy(
            notification_delivery=bool(not dry_run),
        ),
        "limitations": _search_alert_notification_limitations(),
    }


def search_index_alert_notification_queue_profile(
    db: Session,
    *,
    limit: int = 100,
    target_key: str | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    target_key_text = None
    if target_key is not None:
        target_key_text = _required_queue_text(target_key, field_name="target_key", max_length=96)
    profile_now = now or datetime.now(timezone.utc)
    if _is_sqlalchemy_session(db):
        return _removed_search_index_alert_notification_queue_profile(
            limit=limit,
            target_key=target_key_text,
            now=profile_now,
        )
    query = db.query(SearchIndexAlertNotification)
    if target_key_text is not None:
        query = query.filter(SearchIndexAlertNotification.target_key == target_key_text)
    rows = list(
        query.order_by(
            SearchIndexAlertNotification.next_attempt_at.asc().nullslast(),
            SearchIndexAlertNotification.id.asc(),
        )
        .limit(limit + 1)
        .all()
    )
    if target_key_text is not None:
        rows = [row for row in rows if _text_value(getattr(row, "target_key", None)) == target_key_text]
    sampled_rows = rows[:limit]

    status_counts: dict[str, int] = {}
    alert_status_counts: dict[str, int] = {}
    notification_kind_counts: dict[str, int] = {}
    error_kind_counts: dict[str, int] = {}
    http_status_counts: dict[str, int] = {}
    pending_due_count = 0
    pending_delayed_count = 0
    retry_pending_count = 0
    sent_count = 0
    failed_count = 0
    oldest_due_age_seconds: int | None = None
    oldest_pending_created_age_seconds: int | None = None
    notification_profiles: list[dict[str, object]] = []

    for row in sampled_rows:
        status = _text_value(getattr(row, "status", None)) or "unknown"
        status_counts[status] = status_counts.get(status, 0) + 1
        alert_status = _text_value(getattr(row, "alert_status", None)) or "unknown"
        alert_status_counts[alert_status] = alert_status_counts.get(alert_status, 0) + 1
        notification_kind = _text_value(getattr(row, "notification_kind", None)) or "unknown"
        notification_kind_counts[notification_kind] = notification_kind_counts.get(notification_kind, 0) + 1
        error_kind = _text_value(getattr(row, "last_error_kind", None))
        if error_kind is not None:
            error_kind_counts[error_kind] = error_kind_counts.get(error_kind, 0) + 1
        http_status = _safe_int(getattr(row, "last_http_status", None))
        if http_status is not None:
            http_status_key = str(http_status)
            http_status_counts[http_status_key] = http_status_counts.get(http_status_key, 0) + 1

        attempt_count = _safe_int(getattr(row, "attempt_count", None)) or 0
        next_attempt_at = _datetime_or_none(getattr(row, "next_attempt_at", None), reference=profile_now)
        seconds_until_next_attempt = _seconds_until(profile_now, next_attempt_at)
        due_lag_seconds = None
        if status == "pending" and next_attempt_at is not None:
            if next_attempt_at <= profile_now:
                pending_due_count += 1
                due_lag_seconds = max(0, int((profile_now - next_attempt_at).total_seconds()))
                oldest_due_age_seconds = max(oldest_due_age_seconds or 0, due_lag_seconds)
            else:
                pending_delayed_count += 1
            if attempt_count > 0:
                retry_pending_count += 1
        elif status == "sent":
            sent_count += 1
        elif status == "failed":
            failed_count += 1

        created_at = _datetime_or_none(getattr(row, "created_at", None), reference=profile_now)
        pending_created_age_seconds = None
        if status == "pending" and created_at is not None:
            pending_created_age_seconds = max(0, int((profile_now - created_at).total_seconds()))
            oldest_pending_created_age_seconds = max(
                oldest_pending_created_age_seconds or 0,
                pending_created_age_seconds,
            )

        payload = getattr(row, "payload_json", None)
        if not isinstance(payload, dict):
            payload = {}
        delivery = getattr(row, "delivery_json", None)
        if not isinstance(delivery, dict):
            delivery = {}
        notification_profiles.append(
            {
                "notification_id": getattr(row, "id", None),
                "notification_key_hash_prefix": _hash_prefix(getattr(row, "notification_key", None)),
                "target_key": _text_value(getattr(row, "target_key", None)),
                "target_url_hash_prefix": _text_value(getattr(row, "target_url_hash_prefix", None)),
                "notification_kind": notification_kind,
                "status": status,
                "min_status": _text_value(getattr(row, "min_status", None)),
                "alert_status": alert_status,
                "attempt_count": attempt_count,
                "max_attempts": _safe_int(getattr(row, "max_attempts", None)),
                "seconds_until_next_attempt": seconds_until_next_attempt,
                "due_lag_seconds": due_lag_seconds,
                "pending_created_age_seconds": pending_created_age_seconds,
                "last_http_status": http_status,
                "last_error_kind": error_kind,
                "payload_profile": _text_value(payload.get("profile")),
                "delivery_profile": _text_value(delivery.get("profile")),
                "webhook_url_returned": False,
                "raw_urls_returned": False,
                "worker_ids_returned": False,
                "claim_tokens_returned": False,
                "payload_bytes_returned": False,
                "artifact_paths_returned": False,
            }
        )

    return {
        "profile": "search-index-alert-notification-queue-profile-v1",
        "source": "search_index_alert_notifications",
        "as_of": profile_now.isoformat(),
        "target_key_filter": target_key_text,
        "sample_coverage": {
            "limit": limit,
            "sampled_notification_count": len(sampled_rows),
            "notification_sample_truncated": len(rows) > limit,
        },
        "notification_status_counts": status_counts,
        "alert_status_counts": alert_status_counts,
        "notification_kind_counts": notification_kind_counts,
        "error_kind_counts": error_kind_counts,
        "http_status_counts": http_status_counts,
        "delivery_summary": {
            "pending_due_count": pending_due_count,
            "pending_delayed_count": pending_delayed_count,
            "retry_pending_count": retry_pending_count,
            "sent_count": sent_count,
            "failed_count": failed_count,
            "oldest_due_age_seconds": oldest_due_age_seconds,
            "oldest_pending_created_age_seconds": oldest_pending_created_age_seconds,
        },
        "notification_profiles": notification_profiles,
        "execution_policy": {
            "metadata_only": True,
            "bounded_notification_sample": True,
            "payload_bytes_read": False,
            "search_document_write": False,
            "queue_mutation": False,
            "notification_delivery": False,
            "webhook_url_returned": False,
            "webhook_url_hash_only_returned": True,
        },
        "limitations": [
            "bounded_search_index_alert_notification_queue_profile",
            "metadata_only_notification_queue_sample",
            "not_full_notification_queue_scan",
            "not_notification_delivery",
            "not_secret_manager",
            "not_alertmanager_delivery",
            "not_on_call_rotation_system",
            "webhook_url_hash_only_returned",
            "raw_webhook_urls_not_returned",
            "raw_urls_not_returned",
            "worker_ids_not_returned",
            "claim_tokens_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def reclaim_expired_search_index_work_items(
    db: Session,
    *,
    limit: int = 100,
    retry_delay_seconds: int = 300,
    now: datetime | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    if isinstance(retry_delay_seconds, bool) or not 0 <= retry_delay_seconds <= 86_400:
        raise ValueError("retry_delay_seconds must be between 0 and 86400")
    reclaim_now = now or datetime.now(timezone.utc)
    rows = list(
        db.query(SearchIndexWorkItem)
        .filter(
            SearchIndexWorkItem.status == "claimed",
            SearchIndexWorkItem.lease_expires_at <= reclaim_now,
        )
        .order_by(SearchIndexWorkItem.lease_expires_at.asc(), SearchIndexWorkItem.id.asc())
        .with_for_update(skip_locked=True)
        .limit(limit + 1)
        .all()
    )
    expired_rows = []
    for row in rows:
        lease_expires_at = _datetime_or_none(getattr(row, "lease_expires_at", None), reference=reclaim_now)
        if _text_value(getattr(row, "status", None)) == "claimed" and lease_expires_at is not None:
            if lease_expires_at <= reclaim_now:
                expired_rows.append(row)
    sampled_rows = expired_rows[:limit]
    reclaimed_count = 0
    dead_lettered_count = 0
    reclaim_profiles: list[dict[str, object]] = []
    for row in sampled_rows:
        attempt_count = _safe_int(getattr(row, "attempt_count", None)) or 0
        max_attempts = _safe_int(getattr(row, "max_attempts", None)) or 3
        lease_expires_at = _datetime_or_none(getattr(row, "lease_expires_at", None), reference=reclaim_now)
        expired_age_seconds = None
        if lease_expires_at is not None:
            expired_age_seconds = max(0, int((reclaim_now - lease_expires_at).total_seconds()))
        if attempt_count >= max_attempts:
            row.status = "failed"
            row.last_result_status = "lease_expired_dead_lettered"
            dead_lettered_count += 1
            reclaim_result = "dead_lettered"
        else:
            row.status = "pending"
            row.next_attempt_at = reclaim_now + timedelta(seconds=retry_delay_seconds)
            row.last_result_status = "lease_expired_reclaimed"
            reclaimed_count += 1
            reclaim_result = "reclaimed"
        row.claimed_by = None
        row.lease_expires_at = None
        row.last_error_kind = "LeaseExpired"
        row.work_item_json = _search_index_work_item_json(row, result_status=row.last_result_status)
        reclaim_profiles.append(
            {
                "work_item_id": getattr(row, "id", None),
                "queue_key_hash_prefix": _hash_prefix(getattr(row, "queue_key", None)),
                "capture_kind": getattr(row, "capture_kind", None),
                "capture_id": getattr(row, "capture_id", None),
                "attempt_count": attempt_count,
                "max_attempts": max_attempts,
                "expired_lease_age_seconds": expired_age_seconds,
                "reclaim_result": reclaim_result,
                "status": row.status,
                "raw_url_returned": False,
                "payload_bytes_returned": False,
                "artifact_path_returned": False,
            }
        )
    db.flush()
    return {
        "profile": "search-index-work-item-expired-claim-reclaim-v1",
        "source": "search_index_work_items",
        "as_of": reclaim_now.isoformat(),
        "sample_coverage": {
            "limit": limit,
            "expired_claim_sampled_count": len(sampled_rows),
            "expired_claim_sample_truncated": len(expired_rows) > limit,
        },
        "reclaimed_work_item_count": reclaimed_count,
        "dead_lettered_work_item_count": dead_lettered_count,
        "reclaim_profiles": reclaim_profiles,
        "execution_policy": {
            "metadata_only": True,
            "bounded_expired_claim_reclaim": True,
            "payload_bytes_read": False,
            "search_document_write": False,
            "queue_mutation": True,
            "raw_urls_returned": False,
        },
        "limitations": [
            "bounded_search_index_work_item_expired_claim_reclaim",
            "metadata_only_expired_claim_scan",
            "payload_bytes_not_read",
            "not_search_index_worker",
            "not_worker_process_probe",
            "not_distributed_search_backend",
            "not_exactly_once_worker_runtime",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def enqueue_missing_capture_search_index_work_items(
    db: Session,
    *,
    limit: int = 100,
    source: str = "coverage_repair_sweeper",
    max_attempts: int = 3,
    now: datetime | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or not 1 <= limit <= 1000:
        raise ValueError("limit must be between 1 and 1000")
    normalized_source = _required_queue_text(source, field_name="source", max_length=64)
    if isinstance(max_attempts, bool) or not 1 <= max_attempts <= 100:
        raise ValueError("max_attempts must be between 1 and 100")
    sweep_now = now or datetime.now(timezone.utc)
    candidates = _search_index_missing_capture_candidates(db, limit=limit + 1)
    sampled_candidates = candidates[:limit]
    enqueued_count = 0
    skipped_existing_count = 0
    repaired_profiles: list[dict[str, object]] = []
    for capture_kind, capture_id in sampled_candidates:
        queue_key = _search_index_queue_key(capture_kind=capture_kind, capture_id=capture_id)
        existing = db.query(SearchIndexWorkItem).filter(SearchIndexWorkItem.queue_key == queue_key).one_or_none()
        if existing is not None:
            skipped_existing_count += 1
            repaired_profiles.append(
                _search_index_coverage_repair_profile_row(
                    capture_kind=capture_kind,
                    capture_id=capture_id,
                    queue_key=queue_key,
                    repair_result="skipped_existing_work_item",
                    work_item_id=getattr(existing, "id", None),
                    status=getattr(existing, "status", None),
                )
            )
            continue
        row = SearchIndexWorkItem(
            queue_key=queue_key,
            capture_kind=capture_kind,
            capture_id=capture_id,
            source=normalized_source,
            status="pending",
            attempt_count=0,
            max_attempts=max_attempts,
            next_attempt_at=sweep_now,
            work_item_json={
                "profile": "search-index-work-item-v1",
                "capture_kind": capture_kind,
                "capture_id": capture_id,
                "source": normalized_source,
                "repair_source": "missing_capture_search_document_sweeper",
                "raw_url_persisted": False,
                "payload_bytes_persisted": False,
                "artifact_path_persisted": False,
            },
        )
        db.add(row)
        enqueued_count += 1
        repaired_profiles.append(
            _search_index_coverage_repair_profile_row(
                capture_kind=capture_kind,
                capture_id=capture_id,
                queue_key=queue_key,
                repair_result="enqueued",
                work_item_id=getattr(row, "id", None),
                status="pending",
            )
        )
    db.flush()
    return {
        "profile": "search-index-coverage-repair-enqueue-sweep-v1",
        "source": "capture_search_documents_coverage_repair",
        "sample_coverage": {
            "limit": limit,
            "candidate_count": len(sampled_candidates),
            "candidate_sample_truncated": len(candidates) > limit,
        },
        "enqueued_work_item_count": enqueued_count,
        "skipped_existing_work_item_count": skipped_existing_count,
        "repair_profiles": repaired_profiles,
        "execution_policy": {
            "metadata_only": True,
            "missing_search_document_scan": True,
            "durable_queue_enqueue": True,
            "payload_bytes_read": False,
            "search_document_write": False,
            "raw_urls_returned": False,
        },
        "limitations": [
            "bounded_search_index_coverage_repair_enqueue_sweep",
            "durable_queue_enqueue_only",
            "metadata_only_missing_search_document_scan",
            "not_search_index_worker",
            "not_payload_reader",
            "not_distributed_search_backend",
            "not_lucene_tantivy_opensearch_vespa_writer",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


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


def _prometheus_label_value(value: object) -> str:
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _prometheus_metric_line(name: str, value: int | float, labels: dict[str, object] | None = None) -> str:
    if not labels:
        return f"{name} {value}"
    label_text = ",".join(f'{key}="{_prometheus_label_value(label_value)}"' for key, label_value in labels.items())
    return f"{name}{{{label_text}}} {value}"


def _search_work_item_runbook_action(objective: dict[str, object]) -> dict[str, object]:
    objective_name = _text_value(objective.get("objective_name")) or ""
    action = _SEARCH_WORK_ITEM_RUNBOOK_ACTIONS.get(objective_name)
    if action is not None:
        return action
    return {
        "recommended_action": "review_search_index_work_item_slo_objective",
        "operator_steps": [
            "run_search_index_work_item_slo_profile",
            "run_search_index_work_queue_lag_profile",
            "run_search_index_work_item_liveness_profile",
        ],
        "related_cli": [
            "search-index-work-item-slo-profile",
            "search-index-work-queue-lag-profile",
            "search-index-work-item-liveness-profile",
        ],
        "related_api": [
            "GET /api/search/work-item-slo-profile",
            "GET /api/search/work-queue-lag-profile",
            "GET /api/search/work-item-liveness-profile",
        ],
    }


def _capture_rows_for_indexing(db: Session, *, limit: int) -> list[tuple[object, str]]:
    get_rows = _capture_rows_for_kind(db, GetCapture, "get", limit=limit)
    post_rows = _capture_rows_for_kind(db, PostCapture, "post", limit=limit)
    return [(row, "get") for row in get_rows] + [(row, "post") for row in post_rows]


def _index_single_capture_search_document(
    db: Session,
    *,
    storage: object | None,
    capture_kind: str,
    capture_id: int,
) -> int:
    if capture_kind == GENERATED_SITE_PAYLOAD_SEARCH_KIND:
        return _index_single_generated_site_payload_search_document(
            db,
            storage=storage,
            payload_id=capture_id,
        )
    model = GetCapture if capture_kind == "get" else PostCapture
    row = (
        db.query(model)
        .filter(model.id == capture_id, model.is_deleted.is_(False))
        .one_or_none()
    )
    if row is None:
        return 0
    storage = storage or build_artifact_storage()
    url_row = db.query(Url).filter(Url.id == getattr(row, "url_id", None)).one_or_none()
    topic_frontier_state = (
        db.query(TopicFrontierState)
        .filter(TopicFrontierState.url_id == getattr(row, "url_id", None))
        .one_or_none()
    )
    artifact_id = _response_artifact_id(row, capture_kind)
    artifact = db.query(GetArtifact).filter(GetArtifact.id == artifact_id).one_or_none() if artifact_id is not None else None
    artifact_preview = _artifact_preview(storage, artifact) if artifact is not None else None
    artifact_text = artifact_preview["readable_text"] if artifact_preview is not None else None
    payload = build_capture_search_document(
        capture_kind=capture_kind,
        capture_id=row.id,
        url_id=getattr(row, "url_id", None),
        captured_at=getattr(row, "finished_at", None),
        final_url=getattr(row, "final_url", None),
        original_url=getattr(url_row, "original_url", None) if url_row is not None else None,
        http_status=getattr(row, "http_status", None),
        fields={
            "status": _text_value(getattr(row, "status", None)),
            "last_http_status": _text_value(getattr(url_row, "last_http_status", None)) if url_row is not None else None,
            "last_error_kind": _text_value(getattr(url_row, "last_error_kind", None)) if url_row is not None else None,
            "response_body": artifact_text,
            "readable_text_extraction": _readable_text_extraction_metadata(artifact_preview),
            "topic_relevance": _topic_relevance_metadata(topic_frontier_state),
        },
        content_hash=getattr(artifact, "content_hash", None) if artifact is not None else None,
    )
    _upsert_capture_search_document(db, payload)
    return 1


def _index_single_generated_site_payload_search_document(
    db: Session,
    *,
    storage: object | None,
    payload_id: int,
) -> int:
    row = (
        db.query(GeneratedSiteCrawlerPayload)
        .filter(
            GeneratedSiteCrawlerPayload.id == payload_id,
            GeneratedSiteCrawlerPayload.storage_decision == "stored",
            GeneratedSiteCrawlerPayload.payload_storage_key.isnot(None),
        )
        .one_or_none()
    )
    if row is None:
        return 0
    storage = storage or build_artifact_storage()
    payload_preview = _generated_site_payload_preview(storage, row)
    if payload_preview is None:
        return 0
    source_capture = _source_capture_row_for_payload(db, row)
    payload = build_generated_site_crawler_payload_search_document(
        payload_row=row,
        payload_preview=payload_preview,
        source_capture=source_capture,
    )
    _upsert_capture_search_document(db, payload)
    return 1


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


def _source_capture_row_for_payload(db: Session, row: object) -> object | None:
    kind = _text_value(getattr(row, "source_capture_kind", None))
    source_id = _safe_int(getattr(row, "source_capture_id", None))
    if kind not in {"get", "post"} or source_id is None:
        return None
    model = GetCapture if kind == "get" else PostCapture
    return db.query(model).filter(model.id == source_id).one_or_none()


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
    if text.startswith("sha256:") and len(text) == 71:
        return text.removeprefix("sha256:")
    return text


def _readable_text_extraction_metadata(artifact_preview: dict[str, object] | None) -> dict[str, object] | None:
    if artifact_preview is None:
        return None
    metadata: dict[str, object] = dict(READABLE_TEXT_EXTRACTION_DESCRIPTOR)
    metadata["readability_signal"] = artifact_preview["readability_signal"]
    return metadata


def _required_capture_kind(value: object) -> str:
    if value not in {"get", "post", GENERATED_SITE_PAYLOAD_SEARCH_KIND}:
        raise ValueError("capture_kind must be get, post, or site_payload")
    return str(value)


def _search_index_worker_lease_metadata(
    row: SearchIndexWorkerLease,
    *,
    event_status: str,
    observed_at: datetime,
    previous_generation: int | None = None,
    previous_status: str | None = None,
) -> dict[str, object]:
    return {
        "profile": "search-index-worker-lease-metadata-v1",
        "source": "search_index_worker_leases",
        "event_status": event_status,
        "worker_id_hash_prefix": _text_value(getattr(row, "worker_id_hash_prefix", None)),
        "worker_group": _text_value(getattr(row, "worker_group", None)),
        "lease_generation": _safe_int(getattr(row, "lease_generation", None)),
        "previous_generation": previous_generation,
        "previous_status": previous_status,
        "lease_duration_seconds": _safe_int(getattr(row, "lease_duration_seconds", None)),
        "heartbeat_interval_seconds": _safe_int(getattr(row, "heartbeat_interval_seconds", None)),
        "renewed_at": observed_at.isoformat(),
        "expires_at": getattr(row, "expires_at", None).isoformat()
        if isinstance(getattr(row, "expires_at", None), datetime)
        else None,
        "transition_count": _safe_int(getattr(row, "transition_count", None)) or 0,
        "raw_worker_id_persisted_in_metadata": False,
        "work_item_claim_boundary": {
            "table": "search_index_work_items",
            "not_replaced_by_worker_lease": True,
            "claim_token_still_required": True,
        },
        "limitations": [
            "worker_liveness_only",
            "not_work_item_claim",
            "not_worker_process_probe",
            "not_exactly_once_worker_runtime",
            "raw_worker_ids_not_returned",
        ],
    }


def _search_index_worker_lease_response(
    row: SearchIndexWorkerLease,
    *,
    result: str,
    observed_at: datetime,
    previous_generation: int | None = None,
    previous_status: str | None = None,
) -> dict[str, object]:
    profile_by_result = {
        "acquired": "search-index-worker-lease-acquire-v1",
        "renewed": "search-index-worker-lease-renewal-v1",
        "released": "search-index-worker-lease-release-v1",
    }
    return {
        "profile": profile_by_result.get(result, "search-index-worker-lease-renewal-v1"),
        "source": "search_index_worker_leases",
        "lease_result": result,
        "worker_lease_id": getattr(row, "id", None),
        "worker_id_hash_prefix": _text_value(getattr(row, "worker_id_hash_prefix", None)),
        "worker_group": _text_value(getattr(row, "worker_group", None)),
        "lease_generation": _safe_int(getattr(row, "lease_generation", None)),
        "previous_generation": previous_generation,
        "previous_status": previous_status,
        "status": _text_value(getattr(row, "status", None)),
        "acquired_at": getattr(row, "acquired_at", None).isoformat()
        if isinstance(getattr(row, "acquired_at", None), datetime)
        else None,
        "renewed_at": getattr(row, "renewed_at", None).isoformat()
        if isinstance(getattr(row, "renewed_at", None), datetime)
        else observed_at.isoformat(),
        "expires_at": getattr(row, "expires_at", None).isoformat()
        if isinstance(getattr(row, "expires_at", None), datetime)
        else None,
        "lease_duration_seconds": _safe_int(getattr(row, "lease_duration_seconds", None)),
        "heartbeat_interval_seconds": _safe_int(getattr(row, "heartbeat_interval_seconds", None)),
        "transition_count": _safe_int(getattr(row, "transition_count", None)) or 0,
        "lease": getattr(row, "worker_json", None) if isinstance(getattr(row, "worker_json", None), dict) else {},
        "raw_worker_id_returned": False,
        "execution_policy": {
            "lease_mutation": True,
            "worker_process_probe": False,
            "work_item_claim": False,
            "raw_worker_id_returned": False,
        },
        "limitations": [
            "search_index_worker_lease_liveness_only",
            "not_work_item_claim",
            "not_worker_process_probe",
            "not_worker_membership_registry",
            "not_exactly_once_worker_runtime",
            "raw_worker_ids_not_returned",
        ],
    }


def _search_index_worker_lease_matches(
    row: SearchIndexWorkerLease,
    *,
    worker_id: str,
    worker_group: str,
    lease_generation: int,
    now: datetime,
    require_unexpired: bool = True,
) -> bool:
    expires_at = _datetime_or_none(getattr(row, "expires_at", None), reference=now)
    identity_matches = (
        _text_value(getattr(row, "worker_id", None)) == worker_id
        and _text_value(getattr(row, "worker_group", None)) == worker_group
        and (_safe_int(getattr(row, "lease_generation", None)) or 0) == lease_generation
        and _text_value(getattr(row, "status", None)) == "active"
    )
    if not identity_matches:
        return False
    if not require_unexpired:
        return True
    return expires_at is not None and expires_at > now


def _required_positive_int(value: object, *, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{field_name} must be a positive integer")
    return value


def _required_queue_text(value: object, *, field_name: str, max_length: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} is required")
    return value.strip()[:max_length]


def _safe_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _datetime_or_none(value: object, *, reference: datetime | None = None) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if reference is None:
        return value
    if value.tzinfo is None and reference.tzinfo is not None:
        return value.replace(tzinfo=reference.tzinfo)
    if value.tzinfo is not None and reference.tzinfo is None:
        return value.replace(tzinfo=None)
    return value


def _seconds_until(now: datetime, value: datetime | None) -> int | None:
    if value is None:
        return None
    return int((value - now).total_seconds())


def _hash_prefix(value: object, *, length: int = 16) -> str | None:
    text = _text_value(value)
    if text is None:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:length]


def _search_index_queue_key(*, capture_kind: str, capture_id: int) -> str:
    digest = hashlib.sha256(f"{capture_kind}:{capture_id}".encode("utf-8")).hexdigest()[:32]
    return f"search-index:{digest}"


def _generate_search_index_work_item_claim_token() -> str:
    return secrets.token_urlsafe(32)


def _search_index_work_item_claim_token_hash(claim_token: str) -> str:
    return hashlib.sha256(claim_token.encode("utf-8")).hexdigest()


def _claim_search_index_work_item_row(
    row: object,
    *,
    worker_id: str,
    claimed_at: datetime,
    visibility_timeout_seconds: int,
) -> tuple[str, dict[str, object]]:
    row.status = "claimed"
    row.claimed_by = worker_id
    row.lease_expires_at = claimed_at + timedelta(seconds=visibility_timeout_seconds)
    row.attempt_count = (_safe_int(getattr(row, "attempt_count", None)) or 0) + 1
    claim_token = _generate_search_index_work_item_claim_token()
    claim_token_hash = _search_index_work_item_claim_token_hash(claim_token)
    claim = _record_search_index_work_item_claim_metadata(
        row,
        worker_id=worker_id,
        claimed_at=claimed_at,
        lease_expires_at=row.lease_expires_at,
        visibility_timeout_seconds=visibility_timeout_seconds,
        attempt_count=_safe_int(getattr(row, "attempt_count", None)) or 0,
        claim_token_hash=claim_token_hash,
    )
    return claim_token, claim


def _record_search_index_work_item_claim_metadata(
    row: object,
    *,
    worker_id: str,
    claimed_at: datetime,
    lease_expires_at: datetime,
    visibility_timeout_seconds: int,
    attempt_count: int,
    claim_token_hash: str,
) -> dict[str, object]:
    claim = {
        "profile": "search-index-work-item-claim-metadata-v1",
        "worker_id": worker_id,
        "claimed_at": claimed_at.isoformat(),
        "lease_expires_at": lease_expires_at.isoformat(),
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "attempt_count": attempt_count,
        "claim_token_hash": claim_token_hash,
        "claim_token_hash_prefix": claim_token_hash[:16],
        "claim_token_hash_only_persisted": True,
        "raw_claim_token_persisted": False,
        "payload_bytes_read": False,
        "search_document_write": False,
    }
    metadata = dict(getattr(row, "work_item_json", None) or {})
    metadata["claim"] = claim
    row.work_item_json = metadata
    return claim


def _record_search_index_work_item_renewal_metadata(
    row: object,
    *,
    worker_id: str,
    renewed_at: datetime,
    lease_expires_at: datetime,
    visibility_timeout_seconds: int,
) -> dict[str, object]:
    metadata = dict(getattr(row, "work_item_json", None) or {})
    claim = dict(metadata.get("claim") if isinstance(metadata.get("claim"), dict) else {})
    claim_token_hash_prefix = _search_index_work_item_claim_token_hash_prefix_from_metadata(metadata)
    renewal_count = (_safe_int(claim.get("renewal_count")) or 0) + 1
    claim.update(
        {
            "lease_expires_at": lease_expires_at.isoformat(),
            "renewed_at": renewed_at.isoformat(),
            "renewal_count": renewal_count,
        }
    )
    metadata["claim"] = claim
    renewal = {
        "profile": "search-index-work-item-claim-renewal-metadata-v1",
        "worker_id": worker_id,
        "renewed_at": renewed_at.isoformat(),
        "lease_expires_at": lease_expires_at.isoformat(),
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "renewal_count": renewal_count,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "claim_token_hash_only_verified": True,
        "raw_claim_token_persisted": False,
        "payload_bytes_read": False,
        "search_document_write": False,
    }
    metadata["last_renewal"] = renewal
    row.work_item_json = metadata
    return renewal


def _record_search_index_work_item_heartbeat_metadata(
    row: object,
    *,
    worker_id: str,
    worker_stage: str,
    heartbeat_at: datetime,
) -> dict[str, object]:
    metadata = dict(getattr(row, "work_item_json", None) or {})
    claim_token_hash_prefix = _search_index_work_item_claim_token_hash_prefix_from_metadata(metadata)
    heartbeat = {
        "profile": "search-index-work-item-heartbeat-metadata-v1",
        "worker_id": worker_id,
        "worker_stage": worker_stage,
        "heartbeat_at": heartbeat_at.isoformat(),
        "heartbeat_only": True,
        "payload_bytes_read": False,
        "search_document_write": False,
    }
    if claim_token_hash_prefix is not None:
        heartbeat["claim_token_hash_prefix"] = claim_token_hash_prefix
    metadata["last_heartbeat"] = heartbeat
    row.work_item_json = metadata
    return heartbeat


def _search_index_work_item_claim_guard(
    row: object,
    *,
    worker_id: str,
    claim_token: str,
    now: datetime,
) -> str:
    if _text_value(getattr(row, "status", None)) != "claimed":
        return "not_claimed"
    if _text_value(getattr(row, "claimed_by", None)) != worker_id:
        return "worker_mismatch"
    lease_expires_at = _datetime_or_none(getattr(row, "lease_expires_at", None), reference=now)
    if lease_expires_at is None:
        return "lease_missing"
    if lease_expires_at <= now:
        return "lease_expired"
    claim_metadata = _search_index_work_item_claim_metadata(row)
    claim_token_hash = _text_value(claim_metadata.get("claim_token_hash") if claim_metadata else None)
    if claim_token_hash is None:
        return "claim_token_missing"
    if _search_index_work_item_claim_token_hash(claim_token) != claim_token_hash:
        return "claim_token_mismatch"
    return "active"


def _search_index_work_item_claim_metadata(row: object) -> dict[str, object] | None:
    metadata = getattr(row, "work_item_json", None)
    if not isinstance(metadata, dict):
        return None
    claim = metadata.get("claim")
    if not isinstance(claim, dict):
        return None
    return claim


def _search_index_work_item_claim_token_hash_prefix(row: object) -> str | None:
    metadata = getattr(row, "work_item_json", None)
    if not isinstance(metadata, dict):
        return None
    return _search_index_work_item_claim_token_hash_prefix_from_metadata(metadata)


def _search_index_work_item_claim_token_hash_prefix_from_summary(row: object) -> str | None:
    metadata = getattr(row, "work_item_json", None)
    if not isinstance(metadata, dict):
        return None
    last_claim = metadata.get("last_claim")
    if not isinstance(last_claim, dict):
        return None
    return _text_value(last_claim.get("claim_token_hash_prefix"))


def _search_index_work_item_claim_token_hash_prefix_from_metadata(metadata: dict[str, object]) -> str | None:
    claim = metadata.get("claim")
    if not isinstance(claim, dict):
        return None
    claim_token_hash_prefix = _text_value(claim.get("claim_token_hash_prefix"))
    if claim_token_hash_prefix is not None:
        return claim_token_hash_prefix
    claim_token_hash = _text_value(claim.get("claim_token_hash"))
    if claim_token_hash is None:
        return None
    return claim_token_hash[:16]


def _search_index_work_item_claim_summary_from_metadata(metadata: dict[str, object]) -> dict[str, object] | None:
    claim = metadata.get("claim")
    if not isinstance(claim, dict):
        return None
    claim_token_hash_prefix = _search_index_work_item_claim_token_hash_prefix_from_metadata(metadata)
    if claim_token_hash_prefix is None:
        return None
    return {
        "profile": "search-index-work-item-claim-summary-v1",
        "worker_id": _text_value(claim.get("worker_id")),
        "claimed_at": _text_value(claim.get("claimed_at")),
        "lease_expires_at": _text_value(claim.get("lease_expires_at")),
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "claim_token_hash_only_persisted": True,
        "raw_claim_token_persisted": False,
    }


def _search_index_work_item_last_heartbeat_metadata(
    row: object,
    *,
    reference: datetime | None = None,
) -> dict[str, object] | None:
    metadata = getattr(row, "work_item_json", None)
    if not isinstance(metadata, dict):
        return None
    heartbeat = metadata.get("last_heartbeat")
    if not isinstance(heartbeat, dict):
        return None
    heartbeat_at = _parse_search_index_iso_datetime(heartbeat.get("heartbeat_at"), reference=reference)
    if heartbeat_at is None:
        return None
    return {
        "heartbeat_at": heartbeat_at,
        "worker_id": _text_value(heartbeat.get("worker_id")),
        "worker_stage": _text_value(heartbeat.get("worker_stage")),
    }


def _parse_search_index_iso_datetime(value: object, *, reference: datetime | None = None) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return _datetime_or_none(parsed, reference=reference)


def _search_index_work_item_heartbeat_response(
    *,
    work_item_id: int,
    worker_id: str,
    worker_stage: str,
    heartbeat_result: str,
    heartbeat_at: datetime,
    lease_status: str,
    heartbeat: dict[str, object] | None = None,
    claim_token_hash_prefix: str | None = None,
) -> dict[str, object]:
    return {
        "profile": "search-index-work-item-heartbeat-v1",
        "source": "search_index_work_items",
        "work_item_id": work_item_id,
        "worker_id": worker_id,
        "worker_stage": worker_stage,
        "heartbeat_result": heartbeat_result,
        "heartbeat_at": heartbeat_at.isoformat(),
        "lease_status": lease_status,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "heartbeat": heartbeat,
        "execution_policy": {
            "heartbeat_only": True,
            "worker_id_required": True,
            "claim_token_required": True,
            "claim_token_hash_only_verified": True,
            "payload_bytes_read": False,
            "search_document_write": False,
            "queue_mutation": heartbeat_result == "recorded",
            "lease_renewal": False,
        },
        "limitations": [
            "search_index_work_item_heartbeat",
            "heartbeat_only",
            "worker_id_claim_token_and_unexpired_lease_guard",
            "claim_token_required",
            "claim_token_hash_only_verified",
            "not_claim_renewal",
            "not_background_heartbeat_loop",
            "not_worker_process_probe",
            "payload_bytes_not_read",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def _search_index_work_item_claim_next_response(
    *,
    row: object | None,
    claim_next_result: str,
    worker_id: str,
    visibility_timeout_seconds: int,
    claim_token: str | None,
    claim_token_hash_prefix: str | None,
    claimed_at: datetime,
    lease_expires_at: datetime,
) -> dict[str, object]:
    return {
        "profile": "search-index-work-item-claim-next-v1",
        "source": "search_index_work_items",
        "claim_next_result": claim_next_result,
        "claimed_work_item_count": 1 if row is not None else 0,
        "work_item_id": getattr(row, "id", None) if row is not None else None,
        "worker_id": worker_id,
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "claimed_at": claimed_at.isoformat(),
        "lease_expires_at": lease_expires_at.isoformat(),
        "claim_token": claim_token,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "claim_token_returned_once": claim_token is not None,
        "work_item": _serialize_search_index_work_item(row, status="claimed" if row is not None else None),
        "execution_policy": {
            "claim_next_only": True,
            "durable_queue_claim": True,
            "worker_id_required": True,
            "claim_token_returned_once": True,
            "claim_token_hash_write": row is not None,
            "raw_claim_token_persisted": False,
            "payload_bytes_read": False,
            "search_document_write": False,
            "lease_renewal": False,
        },
        "limitations": [
            "search_index_work_item_claim_next",
            "claim_next_only",
            "bounded_pending_scan",
            "claim_token_returned_once",
            "claim_token_hash_only_persisted",
            "payload_bytes_not_read",
            "not_search_document_write",
            "not_claim_renewal",
            "not_background_heartbeat_loop",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
            "not_exactly_once_worker_runtime",
        ],
    }


def _search_index_work_item_process_claimed_response(
    *,
    row: object | None,
    process_result: str,
    worker_id: str,
    processed_at: datetime,
    lease_status: str,
    indexed_count: int = 0,
    error_kind: str | None = None,
    heartbeat: dict[str, object] | None = None,
    claim_token_hash_prefix: str | None = None,
) -> dict[str, object]:
    return {
        "profile": "search-index-work-item-process-claimed-v1",
        "source": "search_index_work_items",
        "worker_id": worker_id,
        "process_result": process_result,
        "queue_consumer_result": process_result,
        "work_item_id": getattr(row, "id", None) if row is not None else None,
        "capture_kind": getattr(row, "capture_kind", None) if row is not None else None,
        "capture_id": getattr(row, "capture_id", None) if row is not None else None,
        "processed_at": processed_at.isoformat(),
        "lease_status": lease_status,
        "indexed_count": indexed_count,
        "error_kind": error_kind,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "heartbeat": heartbeat,
        "work_item": _serialize_search_index_work_item(row),
        "execution_policy": {
            "claimed_work_item_consumer": True,
            "single_work_item": True,
            "worker_id_required": True,
            "claim_token_required": True,
            "claim_token_hash_only_verified": True,
            "raw_claim_token_persisted": False,
            "postgres_fts_writer": process_result in {"completed", "retry", "failed"},
            "payload_preview_read": process_result in {"completed", "retry", "failed"},
            "lease_renewal": False,
        },
        "limitations": [
            "search_index_work_item_process_claimed",
            "single_claimed_search_index_work_item_consumer",
            "worker_id_claim_token_and_unexpired_lease_guard",
            "claim_token_required",
            "claim_token_hash_only_verified",
            "claim_token_hash_only_persisted",
            "bounded_payload_preview_read",
            "postgres_fts_capture_search_documents_only",
            "postgres_fts_capture_and_useful_payload_search_documents_only",
            "not_claim_renewal",
            "not_background_heartbeat_loop",
            "not_distributed_search_backend",
            "not_lucene_tantivy_opensearch_vespa_writer",
            "not_segment_merge_scheduler",
            "not_query_fanout_executor",
            "not_exactly_once_worker_runtime",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def _search_index_work_item_renewal_response(
    *,
    row: object | None,
    renewal_result: str,
    worker_id: str,
    renewed_at: datetime,
    lease_status: str,
    visibility_timeout_seconds: int,
    renewal: dict[str, object] | None = None,
    claim_token_hash_prefix: str | None = None,
) -> dict[str, object]:
    return {
        "profile": "search-index-work-item-claim-renewal-v1",
        "source": "search_index_work_items",
        "renewal_result": renewal_result,
        "work_item_id": getattr(row, "id", None) if row is not None else None,
        "worker_id": worker_id,
        "renewed_at": renewed_at.isoformat(),
        "lease_status": lease_status,
        "lease_expires_at": (
            row.lease_expires_at.isoformat()
            if row is not None and isinstance(getattr(row, "lease_expires_at", None), datetime)
            else None
        ),
        "visibility_timeout_seconds": visibility_timeout_seconds,
        "claim_token_hash_prefix": claim_token_hash_prefix,
        "renewal": renewal,
        "work_item": _serialize_search_index_work_item(row),
        "execution_policy": {
            "renewal_only": True,
            "worker_id_required": True,
            "claim_token_required": True,
            "claim_token_hash_only_verified": True,
            "payload_bytes_read": False,
            "search_document_write": False,
            "raw_claim_token_persisted": False,
            "lease_renewal": renewal_result == "renewed",
        },
        "limitations": [
            "search_index_work_item_claim_renewal",
            "renewal_only",
            "worker_id_claim_token_and_unexpired_lease_guard",
            "claim_token_required",
            "claim_token_hash_only_verified",
            "claim_token_hash_only_persisted",
            "not_background_heartbeat_loop",
            "not_worker_process_probe",
            "payload_bytes_not_read",
            "not_search_document_write",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
            "not_exactly_once_worker_runtime",
        ],
    }


def _search_index_work_item_json(row: object, *, result_status: str) -> dict[str, object]:
    payload = {
        "profile": "search-index-work-item-v1",
        "capture_kind": getattr(row, "capture_kind", None),
        "capture_id": getattr(row, "capture_id", None),
        "source": getattr(row, "source", None),
        "status": getattr(row, "status", None),
        "attempt_count": _safe_int(getattr(row, "attempt_count", None)) or 0,
        "last_result_status": result_status,
        "last_error_kind": getattr(row, "last_error_kind", None),
        "raw_url_persisted": False,
        "payload_bytes_persisted": False,
        "artifact_path_persisted": False,
    }
    existing_metadata = getattr(row, "work_item_json", None)
    if isinstance(existing_metadata, dict):
        claim_summary = _search_index_work_item_claim_summary_from_metadata(existing_metadata)
        if claim_summary is not None:
            payload["last_claim"] = claim_summary
        if isinstance(existing_metadata.get("last_heartbeat"), dict):
            payload["last_heartbeat"] = existing_metadata["last_heartbeat"]
        if isinstance(existing_metadata.get("last_renewal"), dict):
            payload["last_renewal"] = existing_metadata["last_renewal"]
    return payload


def _serialize_search_index_work_item(row: object | None, *, status: str | None = None) -> dict[str, object] | None:
    if row is None:
        return None
    next_attempt_at = getattr(row, "next_attempt_at", None)
    lease_expires_at = getattr(row, "lease_expires_at", None)
    return {
        "work_item_id": getattr(row, "id", None),
        "queue_key_hash_prefix": _hash_prefix(getattr(row, "queue_key", None)),
        "capture_kind": getattr(row, "capture_kind", None),
        "capture_id": getattr(row, "capture_id", None),
        "source": getattr(row, "source", None),
        "status": status or getattr(row, "status", None),
        "attempt_count": _safe_int(getattr(row, "attempt_count", None)) or 0,
        "max_attempts": _safe_int(getattr(row, "max_attempts", None)),
        "next_attempt_at": next_attempt_at.isoformat() if isinstance(next_attempt_at, datetime) else None,
        "claimed_by": _text_value(getattr(row, "claimed_by", None)),
        "lease_expires_at": lease_expires_at.isoformat() if isinstance(lease_expires_at, datetime) else None,
        "claim_token_hash_prefix": _search_index_work_item_claim_token_hash_prefix(row)
        or _search_index_work_item_claim_token_hash_prefix_from_summary(row),
        "last_result_status": _text_value(getattr(row, "last_result_status", None)),
        "last_error_kind": _text_value(getattr(row, "last_error_kind", None)),
        "raw_url_returned": False,
        "payload_bytes_returned": False,
        "artifact_path_returned": False,
    }


def _search_index_work_queue_limitations() -> list[str]:
    return [
        "durable_incremental_search_index_queue",
        "compact_capture_reference_only",
        "not_distributed_search_backend",
        "not_lucene_tantivy_opensearch_vespa_writer",
        "raw_urls_not_returned",
        "payload_bytes_not_returned",
        "artifact_paths_not_returned",
    ]


def _search_index_work_item_execution_policy() -> dict[str, object]:
    return {
        "durable_queue_consumer": True,
        "single_work_item": True,
        "postgres_fts_writer": True,
        "payload_preview_read": True,
        "claim_token_hash_write": True,
        "raw_claim_token_persisted": False,
        "external_search_backend_write": False,
        "segment_merge_execution": False,
        "query_fanout_execution": False,
    }


def _search_index_work_item_consumer_limitations() -> list[str]:
    return [
        "single_search_index_work_item_consumer",
        "durable_incremental_search_index_queue",
        "claim_token_hash_only_persisted",
        "bounded_payload_preview_read",
        "postgres_fts_capture_search_documents_only",
        "postgres_fts_capture_and_useful_payload_search_documents_only",
        "not_distributed_search_backend",
        "not_lucene_tantivy_opensearch_vespa_writer",
        "not_segment_merge_scheduler",
        "not_query_fanout_executor",
        "not_exactly_once_worker_runtime",
        "raw_urls_not_returned",
        "payload_bytes_not_returned",
        "artifact_paths_not_returned",
    ]


def _search_index_missing_capture_candidates(db: Session, *, limit: int) -> list[tuple[str, int]]:
    candidates: list[tuple[str, int]] = []
    for capture_kind, model in (("get", GetCapture), ("post", PostCapture)):
        remaining = limit - len(candidates)
        if remaining <= 0:
            break
        for row in list(_unindexed_capture_rows(db, model, capture_kind, limit=remaining))[:remaining]:
            capture_id = _safe_int(getattr(row, "id", None))
            if capture_id is not None and capture_id > 0:
                candidates.append((capture_kind, capture_id))
    remaining = limit - len(candidates)
    if remaining > 0:
        for row in list(_unindexed_generated_site_payload_rows(db, limit=remaining))[:remaining]:
            payload_id = _safe_int(getattr(row, "id", None))
            if payload_id is not None and payload_id > 0:
                candidates.append((GENERATED_SITE_PAYLOAD_SEARCH_KIND, payload_id))
    return candidates


def _search_index_coverage_repair_profile_row(
    *,
    capture_kind: str,
    capture_id: int,
    queue_key: str,
    repair_result: str,
    work_item_id: object,
    status: object,
) -> dict[str, object]:
    return {
        "capture_kind": capture_kind,
        "capture_id": capture_id,
        "queue_key_hash_prefix": _hash_prefix(queue_key),
        "repair_result": repair_result,
        "work_item_id": work_item_id,
        "status": status,
        "raw_url_returned": False,
        "payload_bytes_returned": False,
        "artifact_path_returned": False,
    }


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
