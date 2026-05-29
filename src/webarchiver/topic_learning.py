from __future__ import annotations

import hashlib
import re
from collections import Counter
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from webarchiver.db.enums import TopicPageLabel
from webarchiver.db.models import (
    BranchYieldMetric,
    FrontierAttempt,
    FrontierLearningEvent,
    TopicFrontierState,
    TopicLearningRun,
    TopicLinkObservation,
    TopicPageLabelRecord,
    TopicScorerVersion,
    Url,
)
from webarchiver.application.frontier_evidence import FrontierDecisionEvidence
from webarchiver.scoring.topic_scorer_versions import (
    DEFAULT_TOPIC_SCORER_PARAMETERS,
    scorer_parameters_from_json,
    scorer_parameters_to_json,
)


class TopicLearningService:
    minimum_examples = 4
    threshold_delta_limit = 20
    weight_delta_limit = 30

    def _frontier_attempt_decision_evidence(self, db: Session, *, limit: int) -> list[FrontierDecisionEvidence]:
        attempts = (
            db.query(FrontierAttempt)
            .order_by(FrontierAttempt.created_at.desc(), FrontierAttempt.id.desc())
            .limit(limit)
            .all()
        )
        audits: list[FrontierDecisionEvidence] = []
        for attempt in attempts:
            audit = self._frontier_attempt_decision_evidence_row(attempt)
            if audit is not None:
                audits.append(audit)
        return audits

    def _frontier_attempt_decision_evidence_row(self, attempt: FrontierAttempt) -> FrontierDecisionEvidence | None:
        result = getattr(attempt, "result_json", None)
        if not isinstance(result, dict):
            return None
        payload = result.get("frontier_decision_audit")
        if not isinstance(payload, dict):
            return None
        decision_json = payload.get("decision_json") if isinstance(payload.get("decision_json"), dict) else {}
        selected = decision_json.get("selected") if isinstance(decision_json, dict) else None
        selected_url = payload.get("selected_url")
        if not isinstance(selected_url, str) and isinstance(selected, dict):
            candidate_url = selected.get("url")
            selected_url = candidate_url if isinstance(candidate_url, str) else None
        return FrontierDecisionEvidence(
            id=getattr(attempt, "id", None),
            decision_kind=str(payload.get("decision_kind") or "") or None,
            status=str(payload.get("status") or getattr(attempt, "status", "") or "") or None,
            reason=str(payload.get("reason") or getattr(attempt, "decision_reason", "") or "") or None,
            selected_url_id=self._safe_int_id(payload.get("selected_url_id"))
            or self._safe_int_id(getattr(attempt, "url_id", None)),
            selected_url=selected_url,
            selected_status=payload.get("selected_status") if isinstance(payload.get("selected_status"), str) else None,
            decision_json=decision_json,
            counts_json=payload.get("counts_json") if isinstance(payload.get("counts_json"), dict) else {},
            result_json=payload.get("result_json") if isinstance(payload.get("result_json"), dict) else result,
            created_at=getattr(attempt, "started_at", None) or getattr(attempt, "created_at", None),
        )

    def _normalized_frontier_decision_audit(self, audit: object) -> FrontierDecisionEvidence:
        decision_json = getattr(audit, "decision_json", None) if isinstance(getattr(audit, "decision_json", None), dict) else {}
        result_json = getattr(audit, "result_json", None) if isinstance(getattr(audit, "result_json", None), dict) else {}
        selected = decision_json.get("selected")
        if isinstance(selected, dict):
            decision_json = dict(decision_json)
            if "selected_topic_score" not in decision_json and selected.get("topic_score") is not None:
                decision_json["selected_topic_score"] = selected.get("topic_score")
            if "selected_uncertainty_score" not in decision_json and selected.get("uncertainty_score") is not None:
                decision_json["selected_uncertainty_score"] = selected.get("uncertainty_score")
        return FrontierDecisionEvidence(
            id=getattr(audit, "id", None),
            decision_kind=getattr(audit, "decision_kind", None),
            status=getattr(audit, "status", None),
            reason=getattr(audit, "reason", None),
            selected_url_id=getattr(audit, "selected_url_id", None),
            selected_url=getattr(audit, "selected_url", None),
            selected_status=getattr(audit, "selected_status", None),
            decision_json=decision_json,
            counts_json=getattr(audit, "counts_json", None) if isinstance(getattr(audit, "counts_json", None), dict) else {},
            result_json=result_json,
            created_at=getattr(audit, "created_at", None),
        )

    def topic_feature_log_capacity_plan(
        self,
        *,
        expected_frontier_url_count: int = 1_000_000_000,
        labeled_sample_rate: float = 0.02,
        average_feature_log_bytes: int = 512,
        retained_scorer_version_count: int = 8,
        shard_count: int = 1024,
    ) -> dict[str, object]:
        if isinstance(expected_frontier_url_count, bool) or expected_frontier_url_count < 1:
            raise ValueError("expected_frontier_url_count must be >= 1")
        if isinstance(labeled_sample_rate, bool) or labeled_sample_rate <= 0 or labeled_sample_rate > 1:
            raise ValueError("labeled_sample_rate must be > 0 and <= 1")
        if isinstance(average_feature_log_bytes, bool) or average_feature_log_bytes < 1:
            raise ValueError("average_feature_log_bytes must be >= 1")
        if isinstance(retained_scorer_version_count, bool) or retained_scorer_version_count < 1:
            raise ValueError("retained_scorer_version_count must be >= 1")
        if isinstance(shard_count, bool) or shard_count < 1:
            raise ValueError("shard_count must be >= 1")

        labeled_example_count = int(expected_frontier_url_count * labeled_sample_rate)
        feature_row_count = labeled_example_count * retained_scorer_version_count
        estimated_bytes = feature_row_count * average_feature_log_bytes
        per_shard_feature_row_count = (feature_row_count + shard_count - 1) // shard_count
        per_shard_estimated_bytes = per_shard_feature_row_count * average_feature_log_bytes
        return {
            "profile": "vespa-river-inspired-topic-feature-log-capacity-plan-v1",
            "source": "topic_learning.topic_feature_log_capacity_plan",
            "feature_log_model": "compact_scoring_feature_rows_for_training_and_drift",
            "expected_frontier_url_count": expected_frontier_url_count,
            "labeled_sample_rate": labeled_sample_rate,
            "estimated_labeled_example_count": labeled_example_count,
            "retained_scorer_version_count": retained_scorer_version_count,
            "estimated_feature_row_count": feature_row_count,
            "average_feature_log_bytes": average_feature_log_bytes,
            "estimated_bytes": estimated_bytes,
            "estimated_gibibytes": round(estimated_bytes / (1024**3), 3),
            "sharding": {
                "shard_count": shard_count,
                "partition_key": "url_id_hash_or_topic_bucket",
                "per_shard_feature_row_count": per_shard_feature_row_count,
                "per_shard_estimated_bytes": per_shard_estimated_bytes,
                "per_shard_estimated_mibibytes": round(per_shard_estimated_bytes / (1024**2), 3),
            },
            "row_shape": {
                "keys": ["url_id", "scorer_version", "feature_schema_version"],
                "features": [
                    "same_domain",
                    "likely_content_path",
                    "looks_like_trap",
                    "dom_region",
                    "source_page_score",
                    "matched_signal_counts",
                    "graph_feature_digest",
                ],
                "labels": ["topic_page_label", "reviewed_at_bucket"],
                "raw_url_persisted": False,
            },
            "training_boundaries": {
                "snapshot_source": "bounded_feature_log_rows_plus_labels",
                "holdout": "deterministic_url_id_bucket",
                "online_update": "manual_learning_run_or_review_gate",
            },
            "limitations": [
                "capacity_plan_only",
                "not_runtime_feature_store",
                "not_online_training_job",
                "not_model_artifact_registry",
                "not_automatic_scorer_activation",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def frontier_ltr_feature_store_profile(
        self,
        db: Session,
        *,
        limit: int = 500,
    ) -> dict[str, object]:
        bounded_limit = self._bounded_positive_limit(limit, maximum=5_000)
        states = (
            db.query(TopicFrontierState)
            .order_by(TopicFrontierState.updated_at.desc(), TopicFrontierState.id.desc())
            .limit(bounded_limit)
            .all()
        )
        labels = (
            db.query(TopicPageLabelRecord)
            .order_by(TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc())
            .limit(bounded_limit)
            .all()
        )
        feature_name_counts: Counter[str] = Counter()
        scorer_version_counts: Counter[str] = Counter()
        score_bucket_counts: Counter[str] = Counter()
        uncertainty_bucket_counts: Counter[str] = Counter()
        feature_logged_state_count = 0
        graph_feature_logged_count = 0
        scalar_feature_value_count = 0
        malformed_feature_log_count = 0
        raw_like_feature_name_count = 0
        for state in states:
            score_bucket_counts[_active_learning_topic_bucket(getattr(state, "topic_score", 0) or 0)] += 1
            uncertainty_bucket_counts[self._uncertainty_bucket(getattr(state, "uncertainty_score", 0) or 0)] += 1
            scorer_version = str(getattr(state, "scorer_version", "") or "").strip()
            if scorer_version:
                scorer_version_counts[scorer_version] += 1
            metadata = getattr(state, "metadata_json", None)
            feature_log = metadata.get("topic_feature_log") if isinstance(metadata, dict) else None
            if not isinstance(feature_log, dict):
                continue
            feature_logged_state_count += 1
            names = self._ltr_feature_log_names(feature_log)
            if not names:
                malformed_feature_log_count += 1
                continue
            for name in names:
                if self._safe_ltr_feature_name(name):
                    feature_name_counts[name] += 1
                else:
                    raw_like_feature_name_count += 1
            if "graph_priority_adjustment" in names:
                graph_feature_logged_count += 1
            scalar_feature_value_count += sum(1 for value in feature_log.values() if isinstance(value, int | float | bool))

        label_counts: Counter[str] = Counter()
        for label in labels:
            raw_label = getattr(label, "label", None)
            label_value = raw_label.value if hasattr(raw_label, "value") else str(raw_label or "unknown")
            label_counts[str(label_value)] += 1

        feature_store_status = "ready_for_offline_training" if feature_logged_state_count and labels else "needs_more_evidence"
        if malformed_feature_log_count:
            feature_store_status = "feature_log_shape_needs_review"
        return {
            "profile": "solr-ltr-inspired-frontier-feature-store-profile-v1",
            "source": "topic_frontier_states_and_topic_page_labels",
            "limit": bounded_limit,
            "feature_store": {
                "name": "frontier_topic_ranking_v1",
                "namespace_model": "solr_ltr_feature_store",
                "feature_schema_version": "topic-frontier-feature-log-v1",
                "feature_format": "sparse_compact_json",
                "raw_url_persisted": False,
                "raw_page_text_persisted": False,
            },
            "model_store": {
                "candidate_model_family": "learning_to_rank_frontier_priority",
                "training_mode": "offline_review_gated",
                "runtime_rerank": "not_enabled",
                "activation": "manual_scorer_promotion_gate",
            },
            "sample": {
                "state_count": len(states),
                "feature_logged_state_count": feature_logged_state_count,
                "feature_log_coverage_rate": round(feature_logged_state_count / len(states), 4) if states else 0.0,
                "malformed_feature_log_count": malformed_feature_log_count,
                "judgment_count": len(labels),
                "label_counts": dict(sorted(label_counts.items())),
                "scorer_version_counts": dict(sorted(scorer_version_counts.items())),
                "topic_score_bucket_counts": dict(sorted(score_bucket_counts.items())),
                "uncertainty_bucket_counts": dict(sorted(uncertainty_bucket_counts.items())),
            },
            "feature_summary": {
                "distinct_feature_name_count": len(feature_name_counts),
                "feature_name_counts": dict(sorted(feature_name_counts.items())),
                "raw_like_feature_name_count": raw_like_feature_name_count,
                "scalar_feature_value_count": scalar_feature_value_count,
                "graph_feature_logged_count": graph_feature_logged_count,
            },
            "training_readiness": {
                "status": feature_store_status,
                "minimum_feature_logged_states": 1,
                "minimum_judgments": 1,
                "has_feature_logs": feature_logged_state_count > 0,
                "has_judgments": bool(labels),
            },
            "ltr_boundaries": {
                "feature_logging": "current_topic_feature_log_metadata",
                "judgments": "topic_page_label_records",
                "feature_store_upload": "not_solr_feature_store_upload",
                "model_store_upload": "not_model_store_upload",
                "reranking": "not_runtime_frontier_rerank",
            },
            "limitations": [
                "compact_profile_only",
                "bounded_recent_state_sample_only",
                "bounded_recent_judgment_sample_only",
                "not_runtime_feature_store",
                "not_ltr_model_training",
                "not_runtime_frontier_rerank",
                "not_automatic_scorer_activation",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def topic_scorer_feature_cache_plan(
        self,
        *,
        expected_frontier_url_count: int = 1_000_000_000,
        scored_url_fraction_per_day: float = 0.05,
        average_feature_cache_row_bytes: int = 384,
        cache_hit_rate: float = 0.85,
        retained_scorer_version_count: int = 2,
        shard_count: int = 4096,
    ) -> dict[str, object]:
        if isinstance(expected_frontier_url_count, bool) or expected_frontier_url_count < 1:
            raise ValueError("expected_frontier_url_count must be >= 1")
        if isinstance(scored_url_fraction_per_day, bool) or scored_url_fraction_per_day <= 0 or scored_url_fraction_per_day > 1:
            raise ValueError("scored_url_fraction_per_day must be > 0 and <= 1")
        if isinstance(average_feature_cache_row_bytes, bool) or average_feature_cache_row_bytes < 1:
            raise ValueError("average_feature_cache_row_bytes must be >= 1")
        if isinstance(cache_hit_rate, bool) or cache_hit_rate < 0 or cache_hit_rate > 1:
            raise ValueError("cache_hit_rate must be between 0 and 1")
        if isinstance(retained_scorer_version_count, bool) or retained_scorer_version_count < 1:
            raise ValueError("retained_scorer_version_count must be >= 1")
        if isinstance(shard_count, bool) or shard_count < 1:
            raise ValueError("shard_count must be >= 1")

        scored_url_count_per_day = int(expected_frontier_url_count * scored_url_fraction_per_day)
        feature_cache_row_count = expected_frontier_url_count * retained_scorer_version_count
        feature_cache_bytes = feature_cache_row_count * average_feature_cache_row_bytes
        cache_hit_count_per_day = int(scored_url_count_per_day * cache_hit_rate)
        cache_miss_count_per_day = scored_url_count_per_day - cache_hit_count_per_day
        rows_per_shard = (feature_cache_row_count + shard_count - 1) // shard_count
        bytes_per_shard = rows_per_shard * average_feature_cache_row_bytes

        return {
            "profile": "vespa-rocksdb-inspired-topic-scorer-feature-cache-plan-v1",
            "source": "topic_learning.topic_scorer_feature_cache_plan",
            "cache_model": "bounded_compact_feature_cache_for_online_topic_scoring",
            "expected_frontier_url_count": expected_frontier_url_count,
            "scored_url_fraction_per_day": scored_url_fraction_per_day,
            "estimated_scored_url_count_per_day": scored_url_count_per_day,
            "retained_scorer_version_count": retained_scorer_version_count,
            "estimated_feature_cache_row_count": feature_cache_row_count,
            "average_feature_cache_row_bytes": average_feature_cache_row_bytes,
            "estimated_feature_cache_bytes": feature_cache_bytes,
            "estimated_feature_cache_gibibytes": round(feature_cache_bytes / (1024**3), 3),
            "cache_hit_rate": cache_hit_rate,
            "estimated_cache_hit_count_per_day": cache_hit_count_per_day,
            "estimated_cache_miss_count_per_day": cache_miss_count_per_day,
            "sharding": {
                "shard_count": shard_count,
                "partition_key": "url_id_hash_plus_scorer_version",
                "estimated_rows_per_shard": rows_per_shard,
                "estimated_bytes_per_shard": bytes_per_shard,
                "estimated_mibibytes_per_shard": round(bytes_per_shard / (1024**2), 3),
            },
            "feature_cache_row_shape": {
                "keys": ["url_id", "scorer_version", "feature_schema_version"],
                "values": [
                    "url_digest64",
                    "apex_domain_id",
                    "path_pattern_bucket",
                    "link_context_bucket",
                    "graph_feature_digest",
                    "last_refresh_day_bucket",
                ],
                "raw_url_persisted": False,
                "raw_page_text_persisted": False,
            },
            "lookup_boundaries": {
                "online_lookup": "bounded_feature_cache_read_before_topic_scoring",
                "miss_policy": "recompute_compact_features_from_frontier_evidence",
                "activation_gate": "manual_scorer_review",
                "ttl_policy": "refresh_by_scorer_version_and_feature_schema_day_bucket",
            },
            "limitations": [
                "capacity_plan_only",
                "not_runtime_feature_store",
                "not_online_training_job",
                "not_model_registry",
                "not_automatic_scorer_activation",
                "not_frontier_claim",
                "not_crawler_execution",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def topic_embedding_capacity_plan(
        self,
        *,
        expected_document_count: int = 1_000_000_000,
        embedding_dimension: int = 384,
        bytes_per_dimension: int = 2,
        retained_embedding_versions: int = 2,
        indexed_document_fraction: float = 0.2,
        hnsw_index_overhead_ratio: float = 1.5,
        shard_count: int = 4096,
    ) -> dict[str, object]:
        if isinstance(expected_document_count, bool) or expected_document_count < 1:
            raise ValueError("expected_document_count must be >= 1")
        if isinstance(embedding_dimension, bool) or embedding_dimension < 1:
            raise ValueError("embedding_dimension must be >= 1")
        if isinstance(bytes_per_dimension, bool) or bytes_per_dimension < 1:
            raise ValueError("bytes_per_dimension must be >= 1")
        if isinstance(retained_embedding_versions, bool) or retained_embedding_versions < 1:
            raise ValueError("retained_embedding_versions must be >= 1")
        if isinstance(indexed_document_fraction, bool) or indexed_document_fraction <= 0 or indexed_document_fraction > 1:
            raise ValueError("indexed_document_fraction must be > 0 and <= 1")
        if isinstance(hnsw_index_overhead_ratio, bool) or hnsw_index_overhead_ratio < 0:
            raise ValueError("hnsw_index_overhead_ratio must be >= 0")
        if isinstance(shard_count, bool) or shard_count < 1:
            raise ValueError("shard_count must be >= 1")

        indexed_document_count = int(expected_document_count * indexed_document_fraction)
        retained_vector_count = indexed_document_count * retained_embedding_versions
        vector_bytes_per_row = embedding_dimension * bytes_per_dimension
        vector_storage_bytes = retained_vector_count * vector_bytes_per_row
        hnsw_index_bytes = int(vector_storage_bytes * hnsw_index_overhead_ratio)
        total_bytes = vector_storage_bytes + hnsw_index_bytes
        vectors_per_shard = (retained_vector_count + shard_count - 1) // shard_count
        vector_bytes_per_shard = vectors_per_shard * vector_bytes_per_row
        hnsw_bytes_per_shard = int(vector_bytes_per_shard * hnsw_index_overhead_ratio)

        return {
            "profile": "pgvector-inspired-topic-embedding-capacity-plan-v1",
            "source": "topic_learning.topic_embedding_capacity_plan",
            "embedding_model_contract": {
                "candidate_model_family": "small_local_sentence_embedding_model",
                "candidate_dimensions": [384, 768],
                "selected_dimension": embedding_dimension,
                "distance_metric": "cosine",
                "vector_type": "halfvec" if bytes_per_dimension == 2 else "vector",
                "embedding_model_version_required": True,
            },
            "injection_layer_plan": {
                "primary_layer": "capture_search_documents",
                "secondary_layer": "topic_centroids",
                "frontier_runtime_dependency": "bounded_lookup_only_after_capture_or_feature_refresh",
                "urls_table_embedding": "not_primary_storage_layer",
            },
            "expected_document_count": expected_document_count,
            "indexed_document_fraction": indexed_document_fraction,
            "estimated_indexed_document_count": indexed_document_count,
            "retained_embedding_versions": retained_embedding_versions,
            "estimated_retained_vector_count": retained_vector_count,
            "embedding_dimension": embedding_dimension,
            "bytes_per_dimension": bytes_per_dimension,
            "estimated_vector_bytes_per_row": vector_bytes_per_row,
            "estimated_vector_storage_bytes": vector_storage_bytes,
            "estimated_vector_storage_gibibytes": round(vector_storage_bytes / (1024**3), 3),
            "hnsw_index_overhead_ratio": hnsw_index_overhead_ratio,
            "estimated_hnsw_index_bytes": hnsw_index_bytes,
            "estimated_hnsw_index_gibibytes": round(hnsw_index_bytes / (1024**3), 3),
            "estimated_total_bytes": total_bytes,
            "estimated_total_gibibytes": round(total_bytes / (1024**3), 3),
            "sharding": {
                "shard_count": shard_count,
                "partition_key": "capture_document_id_hash_plus_embedding_version",
                "estimated_vectors_per_shard": vectors_per_shard,
                "estimated_vector_bytes_per_shard": vector_bytes_per_shard,
                "estimated_hnsw_index_bytes_per_shard": hnsw_bytes_per_shard,
                "estimated_total_mibibytes_per_shard": round((vector_bytes_per_shard + hnsw_bytes_per_shard) / (1024**2), 3),
            },
            "row_shape": {
                "keys": ["capture_search_document_id", "embedding_model_version", "embedding_schema_version"],
                "values": ["embedding_halfvec", "content_digest_prefix", "language_bucket", "topic_centroid_version", "created_day_bucket"],
                "raw_url_persisted": False,
                "raw_page_text_persisted": False,
            },
            "query_contract": {
                "candidate_query": "structured_filter_then_vector_cosine_top_k",
                "structured_filters": ["apex_domain_id", "language_bucket", "topic_centroid_version"],
                "semantic_signal": "topic_centroid_cosine_similarity",
                "runtime_scoring_role": "additive_candidate_feature_after_manual_review",
            },
            "limitations": [
                "capacity_plan_only",
                "not_pgvector_extension_install",
                "not_embedding_model_runtime",
                "not_embedding_table_migration",
                "not_hnsw_index_creation",
                "not_runtime_vector_search",
                "not_semantic_deduplication_decision",
                "not_automatic_scorer_activation",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def _bounded_positive_limit(self, limit: int, *, maximum: int) -> int:
        if isinstance(limit, bool):
            raise ValueError("limit must be >= 1")
        try:
            parsed_limit = int(limit)
        except (TypeError, ValueError) as exc:
            raise ValueError("limit must be >= 1") from exc
        if parsed_limit < 1:
            raise ValueError("limit must be >= 1")
        return min(parsed_limit, maximum)

    def _ltr_feature_log_names(self, feature_log: dict[str, object]) -> list[str]:
        names: set[str] = set()
        for key, value in feature_log.items():
            if not isinstance(key, str) or not key.strip():
                continue
            if isinstance(value, dict):
                names.add(key.strip())
            elif isinstance(value, int | float | bool | str) or value is None:
                names.add(key.strip())
        return sorted(names)

    def _safe_ltr_feature_name(self, name: str) -> bool:
        normalized = name.strip().lower()
        return normalized not in {"raw_url", "url", "raw_page_text", "page_text", "html", "raw_html"}

    def topic_scorer_refresh_backlog_plan(
        self,
        *,
        expected_frontier_url_count: int = 1_000_000_000,
        stale_score_fraction: float = 0.2,
        refresh_capacity_per_day: int = 25_000_000,
        target_refresh_days: int = 7,
        average_refresh_marker_bytes: int = 128,
        shard_count: int = 4096,
    ) -> dict[str, object]:
        if isinstance(expected_frontier_url_count, bool) or expected_frontier_url_count < 1:
            raise ValueError("expected_frontier_url_count must be >= 1")
        if isinstance(stale_score_fraction, bool) or stale_score_fraction <= 0 or stale_score_fraction > 1:
            raise ValueError("stale_score_fraction must be > 0 and <= 1")
        if isinstance(refresh_capacity_per_day, bool) or refresh_capacity_per_day < 1:
            raise ValueError("refresh_capacity_per_day must be >= 1")
        if isinstance(target_refresh_days, bool) or target_refresh_days < 1:
            raise ValueError("target_refresh_days must be >= 1")
        if isinstance(average_refresh_marker_bytes, bool) or average_refresh_marker_bytes < 1:
            raise ValueError("average_refresh_marker_bytes must be >= 1")
        if isinstance(shard_count, bool) or shard_count < 1:
            raise ValueError("shard_count must be >= 1")

        stale_score_row_count = int(expected_frontier_url_count * stale_score_fraction)
        target_refresh_capacity_count = refresh_capacity_per_day * target_refresh_days
        refresh_days_required = (stale_score_row_count + refresh_capacity_per_day - 1) // refresh_capacity_per_day
        backlog_over_target_count = max(stale_score_row_count - target_refresh_capacity_count, 0)
        backlog_over_target_bytes = backlog_over_target_count * average_refresh_marker_bytes
        stale_rows_per_shard = (stale_score_row_count + shard_count - 1) // shard_count
        stale_bytes_per_shard = stale_rows_per_shard * average_refresh_marker_bytes
        refresh_pressure = "over_target" if backlog_over_target_count > 0 else "within_target"

        return {
            "profile": "vespa-river-inspired-topic-scorer-refresh-backlog-plan-v1",
            "source": "topic_learning.topic_scorer_refresh_backlog_plan",
            "refresh_model": "bounded_stale_topic_score_refresh_after_scorer_or_schema_change",
            "expected_frontier_url_count": expected_frontier_url_count,
            "stale_score_fraction": stale_score_fraction,
            "estimated_stale_score_row_count": stale_score_row_count,
            "refresh_capacity_per_day": refresh_capacity_per_day,
            "target_refresh_days": target_refresh_days,
            "target_refresh_capacity_count": target_refresh_capacity_count,
            "estimated_refresh_days_required": refresh_days_required,
            "estimated_backlog_over_target_count": backlog_over_target_count,
            "average_refresh_marker_bytes": average_refresh_marker_bytes,
            "estimated_backlog_over_target_bytes": backlog_over_target_bytes,
            "estimated_backlog_over_target_gibibytes": round(backlog_over_target_bytes / (1024**3), 3),
            "refresh_pressure": refresh_pressure,
            "sharding": {
                "shard_count": shard_count,
                "partition_key": "url_id_hash_plus_refresh_generation",
                "estimated_stale_rows_per_shard": stale_rows_per_shard,
                "estimated_stale_bytes_per_shard": stale_bytes_per_shard,
                "estimated_stale_mibibytes_per_shard": round(stale_bytes_per_shard / (1024**2), 3),
            },
            "refresh_marker_shape": {
                "keys": ["refresh_generation", "url_id", "scorer_version", "feature_schema_version"],
                "values": ["priority_bucket", "stale_reason", "last_scored_day_bucket", "retry_count_bucket"],
                "raw_url_persisted": False,
                "raw_page_text_persisted": False,
            },
            "refresh_boundaries": {
                "enqueue_policy": "deterministic_url_id_bucket_after_manual_scorer_activation",
                "work_source": "frontier_score_metadata_without_raw_url_scan",
                "claim_boundary": "future_refresh_worker_must_use_frontier_lease_or_queue_claim",
                "completion_sink": "topic_score_metadata_and_feature_cache_generation_marker",
            },
            "limitations": [
                "capacity_plan_only",
                "not_runtime_refresh_queue",
                "not_refresh_worker",
                "not_frontier_claim",
                "not_crawler_execution",
                "not_online_training_job",
                "not_automatic_scorer_activation",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def topic_active_learning_sample_plan(
        self,
        *,
        expected_frontier_url_count: int = 1_000_000_000,
        uncertain_candidate_rate: float = 0.04,
        novelty_candidate_rate: float = 0.01,
        target_review_sample_rate: float = 0.1,
        average_candidate_row_bytes: int = 192,
        shard_count: int = 1024,
    ) -> dict[str, object]:
        if isinstance(expected_frontier_url_count, bool) or expected_frontier_url_count < 1:
            raise ValueError("expected_frontier_url_count must be >= 1")
        if isinstance(uncertain_candidate_rate, bool) or uncertain_candidate_rate < 0 or uncertain_candidate_rate > 1:
            raise ValueError("uncertain_candidate_rate must be between 0 and 1")
        if isinstance(novelty_candidate_rate, bool) or novelty_candidate_rate < 0 or novelty_candidate_rate > 1:
            raise ValueError("novelty_candidate_rate must be between 0 and 1")
        if isinstance(target_review_sample_rate, bool) or target_review_sample_rate <= 0 or target_review_sample_rate > 1:
            raise ValueError("target_review_sample_rate must be > 0 and <= 1")
        if isinstance(average_candidate_row_bytes, bool) or average_candidate_row_bytes < 1:
            raise ValueError("average_candidate_row_bytes must be >= 1")
        if isinstance(shard_count, bool) or shard_count < 1:
            raise ValueError("shard_count must be >= 1")

        uncertain_candidate_count = int(expected_frontier_url_count * uncertain_candidate_rate)
        novelty_candidate_count = int(expected_frontier_url_count * novelty_candidate_rate)
        candidate_count = uncertain_candidate_count + novelty_candidate_count
        review_sample_count = int(candidate_count * target_review_sample_rate)
        candidate_bytes = candidate_count * average_candidate_row_bytes
        review_sample_bytes = review_sample_count * average_candidate_row_bytes
        per_shard_candidate_count = (candidate_count + shard_count - 1) // shard_count
        per_shard_review_sample_count = (review_sample_count + shard_count - 1) // shard_count
        return {
            "profile": "river-vowpal-inspired-topic-active-learning-sample-plan-v1",
            "source": "topic_learning.topic_active_learning_sample_plan",
            "sample_model": "compact_uncertainty_novelty_review_candidates",
            "expected_frontier_url_count": expected_frontier_url_count,
            "uncertain_candidate_rate": uncertain_candidate_rate,
            "estimated_uncertain_candidate_count": uncertain_candidate_count,
            "novelty_candidate_rate": novelty_candidate_rate,
            "estimated_novelty_candidate_count": novelty_candidate_count,
            "estimated_candidate_count": candidate_count,
            "target_review_sample_rate": target_review_sample_rate,
            "target_review_sample_count": review_sample_count,
            "average_candidate_row_bytes": average_candidate_row_bytes,
            "estimated_candidate_bytes": candidate_bytes,
            "estimated_candidate_gibibytes": round(candidate_bytes / (1024**3), 3),
            "estimated_review_sample_bytes": review_sample_bytes,
            "estimated_review_sample_gibibytes": round(review_sample_bytes / (1024**3), 3),
            "sharding": {
                "shard_count": shard_count,
                "partition_key": "topic_bucket_or_url_id_hash",
                "per_shard_candidate_count": per_shard_candidate_count,
                "per_shard_review_sample_count": per_shard_review_sample_count,
                "per_shard_candidate_bytes": per_shard_candidate_count * average_candidate_row_bytes,
                "per_shard_review_sample_bytes": per_shard_review_sample_count * average_candidate_row_bytes,
            },
            "candidate_row_shape": {
                "keys": ["url_id", "topic_bucket", "scorer_version", "sample_reason"],
                "scores": ["topic_score", "uncertainty_score", "novelty_score", "priority_score"],
                "routing_fields": ["apex_domain_id", "frontier_status", "ready_bucket"],
                "raw_url_persisted": False,
                "raw_page_text_persisted": False,
            },
            "sampling_policy": {
                "primary_reasons": ["uncertain_topic_score", "novel_link_neighborhood"],
                "review_sample_selection": "deterministic_url_id_bucket_plus_score_priority",
                "dedupe_key": "url_id_plus_scorer_version_plus_sample_reason",
                "label_sink": "topic_page_labels",
            },
            "limitations": [
                "capacity_plan_only",
                "not_runtime_sampler",
                "not_review_queue_table",
                "not_labeling_job",
                "not_online_training_job",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def topic_active_learning_retention_plan(
        self,
        *,
        expected_candidate_count_per_day: int = 5_000_000,
        hot_retention_days: int = 14,
        cold_retention_days: int = 180,
        average_candidate_row_bytes: int = 192,
        review_completion_rate: float = 0.35,
        shard_count: int = 1024,
    ) -> dict[str, object]:
        if isinstance(expected_candidate_count_per_day, bool) or expected_candidate_count_per_day < 1:
            raise ValueError("expected_candidate_count_per_day must be >= 1")
        if isinstance(hot_retention_days, bool) or hot_retention_days < 1:
            raise ValueError("hot_retention_days must be >= 1")
        if isinstance(cold_retention_days, bool) or cold_retention_days < 1:
            raise ValueError("cold_retention_days must be >= 1")
        if isinstance(average_candidate_row_bytes, bool) or average_candidate_row_bytes < 1:
            raise ValueError("average_candidate_row_bytes must be >= 1")
        if isinstance(review_completion_rate, bool) or review_completion_rate < 0 or review_completion_rate > 1:
            raise ValueError("review_completion_rate must be between 0 and 1")
        if isinstance(shard_count, bool) or shard_count < 1:
            raise ValueError("shard_count must be >= 1")

        hot_candidate_count = expected_candidate_count_per_day * hot_retention_days
        reviewed_candidate_count = int(hot_candidate_count * review_completion_rate)
        expired_candidate_count = hot_candidate_count - reviewed_candidate_count
        hot_candidate_bytes = hot_candidate_count * average_candidate_row_bytes
        cold_evidence_count = expected_candidate_count_per_day * cold_retention_days
        cold_evidence_bytes = cold_evidence_count * average_candidate_row_bytes
        hot_rows_per_shard = (hot_candidate_count + shard_count - 1) // shard_count
        hot_bytes_per_shard = hot_rows_per_shard * average_candidate_row_bytes

        return {
            "profile": "river-label-studio-inspired-topic-active-learning-retention-plan-v1",
            "source": "topic_learning.topic_active_learning_retention_plan",
            "retention_model": "hot_review_candidate_window_plus_cold_compact_label_evidence",
            "expected_candidate_count_per_day": expected_candidate_count_per_day,
            "hot_retention_days": hot_retention_days,
            "cold_retention_days": cold_retention_days,
            "average_candidate_row_bytes": average_candidate_row_bytes,
            "review_completion_rate": review_completion_rate,
            "estimated_hot_candidate_row_count": hot_candidate_count,
            "estimated_reviewed_candidate_row_count": reviewed_candidate_count,
            "estimated_expired_candidate_row_count": expired_candidate_count,
            "estimated_hot_candidate_bytes": hot_candidate_bytes,
            "estimated_hot_candidate_gibibytes": round(hot_candidate_bytes / (1024**3), 3),
            "estimated_cold_evidence_row_count": cold_evidence_count,
            "estimated_cold_evidence_bytes": cold_evidence_bytes,
            "estimated_cold_evidence_gibibytes": round(cold_evidence_bytes / (1024**3), 3),
            "sharding": {
                "shard_count": shard_count,
                "partition_key": "candidate_day_plus_topic_bucket_or_url_id_hash",
                "estimated_hot_rows_per_shard": hot_rows_per_shard,
                "estimated_hot_bytes_per_shard": hot_bytes_per_shard,
                "estimated_hot_mibibytes_per_shard": round(hot_bytes_per_shard / (1024**2), 3),
            },
            "retention_boundaries": {
                "hot_window": "reviewable_candidates_only",
                "cold_window": "compact_label_evidence_and_sampling_statistics",
                "expiration_policy": "candidate_day_bucket_ttl_after_hot_retention",
                "dedupe_key": "url_id_plus_scorer_version_plus_sample_reason_plus_candidate_day",
                "label_sink": "topic_page_labels",
            },
            "candidate_row_shape": {
                "keys": ["candidate_day", "topic_bucket", "url_id", "scorer_version", "sample_reason"],
                "values": ["score_bucket", "uncertainty_bucket", "novelty_bucket", "review_status", "expires_at"],
                "raw_url_persisted": False,
                "raw_page_text_persisted": False,
            },
            "limitations": [
                "capacity_plan_only",
                "not_runtime_review_queue",
                "not_labeling_job",
                "not_candidate_delete_job",
                "not_online_training_job",
                "not_automatic_scorer_activation",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def topic_active_learning_aging_pressure_plan(
        self,
        *,
        expected_candidate_count_per_day: int = 5_000_000,
        review_capacity_per_day: int = 1_500_000,
        hot_retention_days: int = 14,
        target_backlog_days: int = 7,
        average_candidate_row_bytes: int = 192,
        shard_count: int = 1024,
    ) -> dict[str, object]:
        if isinstance(expected_candidate_count_per_day, bool) or expected_candidate_count_per_day < 1:
            raise ValueError("expected_candidate_count_per_day must be >= 1")
        if isinstance(review_capacity_per_day, bool) or review_capacity_per_day < 1:
            raise ValueError("review_capacity_per_day must be >= 1")
        if isinstance(hot_retention_days, bool) or hot_retention_days < 1:
            raise ValueError("hot_retention_days must be >= 1")
        if isinstance(target_backlog_days, bool) or target_backlog_days < 1:
            raise ValueError("target_backlog_days must be >= 1")
        if isinstance(average_candidate_row_bytes, bool) or average_candidate_row_bytes < 1:
            raise ValueError("average_candidate_row_bytes must be >= 1")
        if isinstance(shard_count, bool) or shard_count < 1:
            raise ValueError("shard_count must be >= 1")

        hot_inflow_count = expected_candidate_count_per_day * hot_retention_days
        review_capacity_count = review_capacity_per_day * hot_retention_days
        unreviewed_aging_count = max(hot_inflow_count - review_capacity_count, 0)
        target_backlog_count = review_capacity_per_day * target_backlog_days
        backlog_over_target_count = max(unreviewed_aging_count - target_backlog_count, 0)
        backlog_over_target_bytes = backlog_over_target_count * average_candidate_row_bytes
        aging_rows_per_shard = (unreviewed_aging_count + shard_count - 1) // shard_count
        aging_bytes_per_shard = aging_rows_per_shard * average_candidate_row_bytes
        recommended_acceptance_rate = min(round(review_capacity_per_day / expected_candidate_count_per_day, 3), 1.0)
        pressure_status = "over_capacity" if backlog_over_target_count > 0 else "within_target"

        return {
            "profile": "river-label-studio-inspired-topic-active-learning-aging-pressure-plan-v1",
            "source": "topic_learning.topic_active_learning_aging_pressure_plan",
            "pressure_model": "candidate_inflow_minus_review_capacity_with_bounded_hot_backlog",
            "expected_candidate_count_per_day": expected_candidate_count_per_day,
            "review_capacity_per_day": review_capacity_per_day,
            "hot_retention_days": hot_retention_days,
            "target_backlog_days": target_backlog_days,
            "average_candidate_row_bytes": average_candidate_row_bytes,
            "estimated_hot_candidate_inflow_count": hot_inflow_count,
            "estimated_review_capacity_count": review_capacity_count,
            "estimated_unreviewed_aging_count": unreviewed_aging_count,
            "target_hot_backlog_count": target_backlog_count,
            "estimated_backlog_over_target_count": backlog_over_target_count,
            "estimated_backlog_over_target_bytes": backlog_over_target_bytes,
            "estimated_backlog_over_target_gibibytes": round(backlog_over_target_bytes / (1024**3), 3),
            "recommended_candidate_acceptance_rate": recommended_acceptance_rate,
            "pressure_status": pressure_status,
            "sharding": {
                "shard_count": shard_count,
                "partition_key": "candidate_day_plus_review_status_plus_topic_bucket",
                "estimated_aging_rows_per_shard": aging_rows_per_shard,
                "estimated_aging_bytes_per_shard": aging_bytes_per_shard,
                "estimated_aging_mibibytes_per_shard": round(aging_bytes_per_shard / (1024**2), 3),
            },
            "control_boundaries": {
                "inflow_gate": "deterministic_candidate_acceptance_rate_before_label_task_creation",
                "aging_metric": "unreviewed_candidates_reaching_hot_retention_boundary",
                "target_backlog": "review_capacity_per_day_times_target_backlog_days",
                "dedupe_key": "url_id_plus_scorer_version_plus_sample_reason_plus_candidate_day",
                "label_sink": "topic_page_labels",
            },
            "candidate_row_shape": {
                "keys": ["candidate_day", "review_status", "topic_bucket", "url_id"],
                "values": ["age_bucket", "score_bucket", "sample_reason", "expires_at"],
                "raw_url_persisted": False,
                "raw_page_text_persisted": False,
            },
            "limitations": [
                "capacity_plan_only",
                "not_runtime_sampler",
                "not_runtime_review_queue",
                "not_labeling_job",
                "not_candidate_delete_job",
                "not_online_training_job",
                "not_automatic_scorer_activation",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def select_topic_active_learning_candidates(
        self,
        db: Session,
        *,
        limit: int = 100,
        candidate_pool_limit: int = 1000,
    ) -> dict[str, object]:
        if isinstance(limit, bool) or limit < 1:
            raise ValueError("limit must be >= 1")
        if isinstance(candidate_pool_limit, bool) or candidate_pool_limit < 1:
            raise ValueError("candidate_pool_limit must be >= 1")
        bounded_limit = min(limit, 1000)
        bounded_pool_limit = min(max(candidate_pool_limit, bounded_limit), 10_000)
        active_scorer_version = self._active_topic_scorer_version(db)
        rows = (
            db.query(TopicFrontierState, Url)
            .join(Url, Url.id == TopicFrontierState.url_id)
            .filter(
                Url.is_deleted.is_(False),
                TopicFrontierState.crawl_status.in_(("queued", "retry", "revisit", "captured")),
            )
            .order_by(
                TopicFrontierState.uncertainty_score.desc(),
                TopicFrontierState.topic_score.desc(),
                TopicFrontierState.priority_score.desc(),
                TopicFrontierState.id.asc(),
            )
            .limit(bounded_pool_limit)
            .all()
        )
        labeled_url_ids = self._labeled_url_ids(db, rows)
        candidates: list[dict[str, object]] = []
        for row in rows:
            state, url = self._state_url_pair(row)
            if state is None or url is None:
                continue
            if int(getattr(state, "url_id", 0) or 0) in labeled_url_ids:
                continue
            candidate = self._active_learning_candidate(
                state,
                url,
                active_scorer_version=active_scorer_version,
            )
            if candidate is not None:
                candidates.append(candidate)
        candidates.sort(
            key=lambda item: (
                -int(item["review_priority"]),
                int(item["url_id"]),
            )
        )
        selected = candidates[:bounded_limit]
        reason_counts = Counter(str(item["sample_reason"]) for item in selected)
        return {
            "profile": "river-vowpal-inspired-topic-active-learning-candidate-selection-v1",
            "source": "topic_frontier_states_join_urls",
            "active_scorer_version": active_scorer_version,
            "limit": bounded_limit,
            "candidate_pool_limit": bounded_pool_limit,
            "candidate_pool_count": len(rows),
            "returned_count": len(selected),
            "reason_counts": dict(sorted(reason_counts.items())),
            "items": selected,
            "limitations": [
                "bounded_candidate_pool",
                "not_review_queue_persistence",
                "not_labeling_job",
                "not_online_training_job",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def frontier_shard_capacity_plan(
        self,
        *,
        expected_frontier_url_count: int = 1_000_000_000,
        ready_queue_fraction: float = 0.05,
        average_ready_row_bytes: int = 160,
        shard_count: int = 4096,
        worker_count: int = 512,
        target_rows_per_worker: int = 100_000,
    ) -> dict[str, object]:
        if isinstance(expected_frontier_url_count, bool) or expected_frontier_url_count < 1:
            raise ValueError("expected_frontier_url_count must be >= 1")
        if isinstance(ready_queue_fraction, bool) or ready_queue_fraction <= 0 or ready_queue_fraction > 1:
            raise ValueError("ready_queue_fraction must be > 0 and <= 1")
        if isinstance(average_ready_row_bytes, bool) or average_ready_row_bytes < 1:
            raise ValueError("average_ready_row_bytes must be >= 1")
        if isinstance(shard_count, bool) or shard_count < 1:
            raise ValueError("shard_count must be >= 1")
        if isinstance(worker_count, bool) or worker_count < 1:
            raise ValueError("worker_count must be >= 1")
        if isinstance(target_rows_per_worker, bool) or target_rows_per_worker < 1:
            raise ValueError("target_rows_per_worker must be >= 1")

        ready_row_count = int(expected_frontier_url_count * ready_queue_fraction)
        ready_queue_bytes = ready_row_count * average_ready_row_bytes
        rows_per_shard = (ready_row_count + shard_count - 1) // shard_count
        shards_per_worker = (shard_count + worker_count - 1) // worker_count
        rows_per_worker = (ready_row_count + worker_count - 1) // worker_count
        worker_pressure = "within_target" if rows_per_worker <= target_rows_per_worker else "over_target"
        return {
            "profile": "ubicrawler-rendezvous-cassandra-inspired-frontier-shard-capacity-plan-v1",
            "source": "topic_learning.frontier_shard_capacity_plan",
            "capacity_model": "compact_frontier_ready_queue_shards",
            "expected_frontier_url_count": expected_frontier_url_count,
            "ready_queue_fraction": ready_queue_fraction,
            "estimated_ready_queue_row_count": ready_row_count,
            "average_ready_row_bytes": average_ready_row_bytes,
            "estimated_ready_queue_bytes": ready_queue_bytes,
            "estimated_ready_queue_gibibytes": round(ready_queue_bytes / (1024**3), 3),
            "sharding": {
                "shard_count": shard_count,
                "partition_key": "frontier_shard_id_from_url_id_hash_or_host_hash",
                "assignment_policy": "rendezvous_hash_worker_assignment",
                "estimated_rows_per_shard": rows_per_shard,
                "estimated_bytes_per_shard": rows_per_shard * average_ready_row_bytes,
                "estimated_mibibytes_per_shard": round((rows_per_shard * average_ready_row_bytes) / (1024**2), 3),
            },
            "worker_assignment": {
                "worker_count": worker_count,
                "estimated_shards_per_worker": shards_per_worker,
                "estimated_ready_rows_per_worker": rows_per_worker,
                "target_rows_per_worker": target_rows_per_worker,
                "worker_pressure": worker_pressure,
                "rebalance_trigger": "worker_rows_over_target_or_shard_skew_detected",
            },
            "ready_row_shape": {
                "keys": ["shard_id", "priority_bucket", "next_eligible_at_bucket", "url_id"],
                "values": [
                    "url_digest64",
                    "apex_domain_id",
                    "topic_score_bucket",
                    "crawl_status",
                    "lease_generation",
                ],
                "raw_url_persisted": False,
                "raw_page_text_persisted": False,
            },
            "limitations": [
                "capacity_plan_only",
                "not_runtime_queue_scan",
                "not_worker_rebalance_operation",
                "not_frontier_claim",
                "not_crawler_execution",
                "not_queue_table_creation",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
            ],
        }

    def topic_scorer_maintenance_profile(
        self,
        db: Session,
        *,
        limit: int = 500,
        now: datetime | None = None,
    ) -> dict[str, object]:
        bounded_limit = min(max(int(limit), 1), 5000)
        now = self._as_utc_datetime(now or datetime.now(UTC)) or datetime.now(UTC)
        active_scorer = self._active_topic_scorer(db)
        active_scorer_version = (
            active_scorer.version
            if active_scorer is not None and active_scorer.version
            else DEFAULT_TOPIC_SCORER_PARAMETERS.version
        )
        rows = self._recent_topic_label_rows(db, limit=bounded_limit)
        examples = [
            self._maintenance_example(label, state)
            for label, _url, state in rows
        ]
        examples = [example for example in examples if example is not None]
        label_counts = Counter(str(example["label"]) for example in examples)
        scorer_version_counts = Counter(str(example["scorer_version"]) for example in examples)
        labels_since_active = self._labels_since_active_scorer(examples, active_scorer)
        calibration = self._maintenance_calibration_summary(examples)
        window_drift = self._maintenance_window_drift(examples)
        flags = self._maintenance_flags(examples, calibration, window_drift)
        recommended_action = self._maintenance_recommended_action(
            flags,
            labels_since_active=labels_since_active,
            example_count=len(examples),
        )
        return {
            "profile": "evidently-river-inspired-topic-scorer-maintenance-profile-v1",
            "source": "recent_topic_labels_joined_to_frontier_state",
            "limit": bounded_limit,
            "active_scorer_version": active_scorer_version,
            "active_scorer": self._maintenance_active_scorer_summary(active_scorer, now=now),
            "counts": {
                "recent_label_count": len(rows),
                "profiled_label_count": len(examples),
                "labels_since_active_scorer": labels_since_active,
                "minimum_examples": self.minimum_examples,
            },
            "label_counts": {
                "irrelevant": int(label_counts.get(TopicPageLabel.IRRELEVANT.value, 0)),
                "strong": int(label_counts.get(TopicPageLabel.STRONG.value, 0)),
                "weak": int(label_counts.get(TopicPageLabel.WEAK.value, 0)),
            },
            "scorer_version_counts": dict(sorted(scorer_version_counts.items())),
            "calibration": calibration,
            "window_drift": window_drift,
            "maintenance_flags": flags,
            "recommended_action": recommended_action,
            "limitations": [
                "compact_profile_only",
                "recent_labels_only",
                "not_full_feature_store",
                "not_time_based_backtest",
                "not_online_ab_test",
                "raw_urls_not_returned",
                "does_not_create_learning_run",
                "does_not_auto_activate_scorer",
            ],
        }

    def create_learning_run(
        self,
        db: Session,
        *,
        limit: int = 100,
        auto_activate: bool = True,
        base_scorer_version: str | None = None,
    ) -> dict[str, object]:
        active_scorer = None
        if base_scorer_version is None:
            active_scorer = self._active_topic_scorer(db)
            base_scorer_version = active_scorer.version if active_scorer is not None else DEFAULT_TOPIC_SCORER_PARAMETERS.version
        base_parameters = self._base_scorer_parameters(
            db,
            version=base_scorer_version,
            known_scorer=active_scorer,
        )
        now = datetime.now(UTC)
        examples = self._training_examples(db, limit=limit, scorer_version=base_scorer_version)
        snapshot = self._training_snapshot(examples, limit=limit, scorer_version=base_scorer_version)

        run = TopicLearningRun(
            status="created",
            base_scorer_version=base_scorer_version,
            training_snapshot_json=snapshot,
        )
        db.add(run)
        db.flush()

        created_event = self._event(
            "topic_learning_run_created",
            scorer_version=base_scorer_version,
            effective_at=now,
            after_json={"status": "created", "base_scorer_version": base_scorer_version},
            evidence_json={"limit": limit, "training_snapshot": snapshot},
        )
        db.add(created_event)
        db.flush()
        run.created_event_id = created_event.id

        candidate_parameters = self._candidate_parameters(
            examples,
            base_scorer_version=base_scorer_version,
            base_parameters=base_parameters,
        )
        candidate_version = self._candidate_version(base_scorer_version, run.id)
        evaluation_report = self._evaluation_report(
            examples,
            base_parameters=base_parameters,
            candidate_parameters=candidate_parameters,
            candidate_version=candidate_version,
            base_scorer_version=base_scorer_version,
        )
        activation_decision = self._activation_decision(
            evaluation_report,
            auto_activate=auto_activate,
        )
        evaluation_report["activation_decision"] = activation_decision

        candidate_event = self._event(
            "topic_scorer_candidate_created",
            scorer_version=candidate_version,
            effective_at=now,
            before_json={"scorer_version": base_scorer_version},
            after_json={"scorer_version": candidate_version, "parameters": candidate_parameters},
            evidence_json={"learning_run_id": run.id, "evaluation_report": evaluation_report},
        )
        db.add(candidate_event)
        db.flush()

        activated = bool(activation_decision["activated"])
        if activated:
            self._deactivate_active_scorers(db, scorer_kind="rule_weighted_topic_link")
        scorer = TopicScorerVersion(
            version=candidate_version,
            status="active" if activated else "rejected",
            base_version=base_scorer_version,
            scorer_kind="rule_weighted_topic_link",
            weights_json=dict(candidate_parameters["weights"]),
            thresholds_json=dict(candidate_parameters["thresholds"]),
            evaluation_report_json=evaluation_report,
            created_by_event_id=candidate_event.id,
            activated_at=now if activated else None,
            metadata_json={"learning_run_id": run.id},
        )
        db.add(scorer)

        run.status = "auto_activated" if activated else "rejected"
        run.candidate_scorer_version = candidate_version
        run.evaluation_report_json = evaluation_report
        run.auto_activation_decision_json = activation_decision
        run.finished_at = now

        if activated:
            db.add(
                self._event(
                    "topic_scorer_auto_activated",
                    scorer_version=candidate_version,
                    effective_at=now,
                    before_json={"scorer_version": base_scorer_version},
                    after_json={"scorer_version": candidate_version, "status": "active"},
                    evidence_json={"learning_run_id": run.id, "activation_decision": activation_decision},
                )
            )

        db.commit()
        return self._serialize_learning_run(run)

    def list_learning_runs(self, db: Session, *, limit: int = 50) -> list[dict[str, object]]:
        rows = db.query(TopicLearningRun).order_by(TopicLearningRun.created_at.desc(), TopicLearningRun.id.desc()).limit(limit).all()
        return [self._serialize_learning_run(row) for row in rows]

    def list_scorer_versions(self, db: Session, *, limit: int = 50) -> list[dict[str, object]]:
        rows = (
            db.query(TopicScorerVersion)
            .order_by(TopicScorerVersion.created_at.desc(), TopicScorerVersion.id.desc())
            .limit(limit)
            .all()
        )
        return [self._serialize_scorer_version(row) for row in rows]

    def scorer_deployment_profile(self, db: Session, *, limit: int = 50) -> dict[str, object]:
        bounded_limit = min(max(int(limit), 1), 500)
        scorers = (
            db.query(TopicScorerVersion)
            .order_by(TopicScorerVersion.created_at.desc(), TopicScorerVersion.id.desc())
            .limit(bounded_limit)
            .all()
        )
        deployment_profiles = [self._scorer_deployment_profile_item(scorer) for scorer in scorers]
        status_counts = Counter(str(item["status"]) for item in deployment_profiles)
        deployment_status_counts = Counter(str(item["deployment_status"]) for item in deployment_profiles)
        active_versions = [
            str(item["scorer_version"])
            for item in deployment_profiles
            if item["status"] == "active"
        ]
        return {
            "profile": "mlflow-vespa-inspired-topic-scorer-deployment-profile-v1",
            "source": "topic_scorer_versions",
            "limit": bounded_limit,
            "active_scorer_version": active_versions[0] if active_versions else None,
            "scorer_version_count": len(scorers),
            "deployment_profile_count": len(deployment_profiles),
            "status_counts": dict(sorted(status_counts.items())),
            "deployment_status_counts": dict(sorted(deployment_status_counts.items())),
            "deployment_profiles": deployment_profiles,
            "limitations": [
                "compact_deployment_profile_only",
                "bounded_scorer_versions_only",
                "not_model_artifact_registry",
                "not_online_ab_test",
                "not_automatic_scorer_activation",
                "raw_training_examples_not_returned",
                "raw_urls_not_returned",
            ],
        }

    def scorer_promotion_risk_profile(self, db: Session, *, limit: int = 50) -> dict[str, object]:
        bounded_limit = min(max(int(limit), 1), 500)
        scorers = (
            db.query(TopicScorerVersion)
            .order_by(TopicScorerVersion.created_at.desc(), TopicScorerVersion.id.desc())
            .limit(bounded_limit)
            .all()
        )
        metrics = (
            db.query(BranchYieldMetric)
            .order_by(BranchYieldMetric.yield_score.desc(), BranchYieldMetric.id.desc())
            .limit(max(bounded_limit * 20, bounded_limit))
            .all()
        )
        metrics_by_version: dict[str, list[BranchYieldMetric]] = {}
        for metric in metrics:
            scorer_version = str(getattr(metric, "scorer_version", "") or "")
            if not scorer_version:
                continue
            metrics_by_version.setdefault(scorer_version, []).append(metric)
        candidate_profiles = [
            self._scorer_promotion_candidate_profile(
                scorer,
                branch_metrics=metrics_by_version.get(scorer.version, []),
            )
            for scorer in scorers
        ]
        candidate_profiles.sort(
            key=lambda item: (
                self._promotion_status_sort_key(str(item["promotion_status"])),
                -int(item["branch_selected_count"]),
                str(item["scorer_version"]),
            )
        )
        return {
            "profile": "vowpal-wabbit-inspired-topic-scorer-promotion-risk-profile-v1",
            "source": "topic_scorer_versions_and_branch_yield_metrics",
            "limit": bounded_limit,
            "scorer_version_count": len(scorers),
            "candidate_profile_limit": bounded_limit,
            "candidate_profile_count": len(candidate_profiles),
            "candidate_profile_total_count": len(scorers),
            "candidate_profile_truncated": len(scorers) > bounded_limit,
            "candidate_profiles": candidate_profiles,
            "limitations": [
                "bounded_scorer_versions_only",
                "branch_yield_metrics_only",
                "not_online_ab_test",
                "not_counterfactual_policy_evaluation",
                "not_automatic_scorer_activation",
                "raw_urls_not_returned",
                "raw_branch_scope_keys_not_returned",
            ],
        }

    def frontier_exploration_policy_profile(
        self,
        db: Session,
        *,
        limit: int = 50,
        target_exploration_rate: float = 0.1,
    ) -> dict[str, object]:
        bounded_limit = min(max(int(limit), 1), 500)
        if isinstance(target_exploration_rate, bool) or target_exploration_rate <= 0 or target_exploration_rate > 1:
            raise ValueError("target_exploration_rate must be > 0 and <= 1")
        audits = self._frontier_attempt_decision_evidence(db, limit=bounded_limit)
        metrics = (
            db.query(BranchYieldMetric)
            .order_by(BranchYieldMetric.updated_at.desc(), BranchYieldMetric.id.desc())
            .limit(max(bounded_limit * 10, bounded_limit))
            .all()
        )
        selection_mode_counts: Counter[str] = Counter()
        topic_score_bucket_counts: Counter[str] = Counter()
        uncertainty_bucket_counts: Counter[str] = Counter()
        strategy_version_counts: Counter[str] = Counter()
        logged_feedback_ready_count = 0
        selected_count = 0
        for audit in audits:
            topic_score = self._audit_int_value(audit, ("selected_topic_score", "topic_score", "topic_hit_score"))
            uncertainty_score = self._audit_int_value(
                audit,
                ("selected_uncertainty_score", "uncertainty_score", "topic_uncertainty_score"),
            )
            if topic_score is None and uncertainty_score is None and getattr(audit, "selected_url_id", None) is None:
                continue
            selected_count += 1
            topic_score = _bounded_int(topic_score if topic_score is not None else 0, minimum=0, maximum=100)
            uncertainty_score = _bounded_int(
                uncertainty_score if uncertainty_score is not None else 0,
                minimum=0,
                maximum=100,
            )
            selection_mode = self._frontier_selection_mode(topic_score=topic_score, uncertainty_score=uncertainty_score)
            selection_mode_counts[selection_mode] += 1
            topic_score_bucket_counts[_active_learning_topic_bucket(topic_score)] += 1
            uncertainty_bucket_counts[self._uncertainty_bucket(uncertainty_score)] += 1
            strategy_version = self._audit_strategy_version(audit)
            if strategy_version is not None:
                strategy_version_counts[strategy_version] += 1
            if self._audit_has_logged_feedback_fields(audit):
                logged_feedback_ready_count += 1
        exploration_selected_count = int(selection_mode_counts.get("uncertainty_exploration", 0)) + int(
            selection_mode_counts.get("low_score_exploration", 0)
        )
        exploitation_selected_count = int(selection_mode_counts.get("exploitation", 0))
        exploration_rate = round(exploration_selected_count / selected_count, 4) if selected_count else 0.0
        logged_feedback_coverage_rate = (
            round(logged_feedback_ready_count / selected_count, 4) if selected_count else 0.0
        )
        branch_summary = self._branch_yield_exploration_summary(metrics)
        policy_adjustment = self._exploration_policy_adjustment(
            exploration_rate=exploration_rate,
            target_exploration_rate=target_exploration_rate,
            branch_summary=branch_summary,
        )
        return {
            "profile": "open-bandit-vowpal-inspired-frontier-exploration-policy-profile-v1",
            "source": "frontier_attempts_result_json_frontier_decision_audit_and_branch_yield_metrics",
            "limit": bounded_limit,
            "target_exploration_rate": target_exploration_rate,
            "decision_count": len(audits),
            "selected_count": selected_count,
            "exploration_selected_count": exploration_selected_count,
            "exploitation_selected_count": exploitation_selected_count,
            "exploration_rate": exploration_rate,
            "logged_feedback_ready_count": logged_feedback_ready_count,
            "logged_feedback_coverage_rate": logged_feedback_coverage_rate,
            "selection_mode_counts": dict(sorted(selection_mode_counts.items())),
            "topic_score_bucket_counts": dict(sorted(topic_score_bucket_counts.items())),
            "uncertainty_bucket_counts": dict(sorted(uncertainty_bucket_counts.items())),
            "strategy_version_counts": dict(sorted(strategy_version_counts.items())),
            "branch_yield_summary": branch_summary,
            "policy_adjustment": policy_adjustment,
            "logged_bandit_feedback_shape": {
                "context": ["topic_score_bucket", "uncertainty_bucket", "strategy_version", "branch_yield_bucket"],
                "action": "selected_url_or_branch",
                "reward": "topic_label_or_capture_success_bucket",
                "action_probability": "logged_behavior_policy_propensity_or_future_explicit_exploration_probability",
                "raw_url_persisted": False,
                "raw_branch_scope_key_persisted": False,
            },
            "limitations": [
                "compact_profile_only",
                "bounded_recent_decisions_only",
                "not_runtime_bandit_policy",
                "not_counterfactual_policy_evaluation",
                "deterministic_selected_action_probability_only",
                "not_exploration_probability_logger",
                "not_automatic_strategy_activation",
                "raw_urls_not_returned",
                "raw_branch_scope_keys_not_returned",
            ],
        }

    def frontier_ranking_feedback_readiness_profile(
        self,
        db: Session,
        *,
        limit: int = 500,
    ) -> dict[str, object]:
        bounded_limit = self._bounded_positive_limit(limit, maximum=5_000)
        audits = self._frontier_attempt_decision_evidence(db, limit=bounded_limit)
        attempts = (
            db.query(FrontierAttempt)
            .order_by(FrontierAttempt.created_at.desc(), FrontierAttempt.id.desc())
            .limit(bounded_limit)
            .all()
        )
        labels = (
            db.query(TopicPageLabelRecord)
            .order_by(TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc())
            .limit(bounded_limit)
            .all()
        )
        metrics = (
            db.query(BranchYieldMetric)
            .order_by(BranchYieldMetric.updated_at.desc(), BranchYieldMetric.id.desc())
            .limit(bounded_limit)
            .all()
        )

        ranking_event_count = 0
        ranking_event_with_action_probability_count = 0
        ranking_event_with_strategy_version_count = 0
        selected_url_ids: set[int] = set()
        for audit in audits:
            if not self._audit_has_ranking_event(audit):
                continue
            ranking_event_count += 1
            selected_url_id = self._safe_int_id(getattr(audit, "selected_url_id", None))
            if selected_url_id is not None:
                selected_url_ids.add(selected_url_id)
            if self._audit_has_logged_feedback_fields(audit):
                ranking_event_with_action_probability_count += 1
            if self._audit_strategy_version(audit) is not None:
                ranking_event_with_strategy_version_count += 1

        attempt_url_ids = {
            url_id
            for attempt in attempts
            if (url_id := self._safe_int_id(getattr(attempt, "url_id", None))) is not None
        }
        label_url_ids = {
            url_id
            for label in labels
            if (url_id := self._safe_int_id(getattr(label, "url_id", None))) is not None
        }
        terminal_attempt_count = sum(1 for attempt in attempts if self._frontier_attempt_has_terminal_status(attempt))
        attempt_result_event_count = sum(1 for attempt in attempts if self._frontier_attempt_has_result_event(attempt))
        branch_yield_reward_signal_count = sum(1 for metric in metrics if self._branch_yield_metric_has_reward_signal(metric))
        reward_signal_event_count = attempt_result_event_count + len(labels) + branch_yield_reward_signal_count
        decision_to_attempt_join_ready_count = len(selected_url_ids & attempt_url_ids)
        decision_to_label_join_ready_count = len(selected_url_ids & label_url_ids)

        blockers: list[str] = []
        if selected_url_ids:
            selected_url_id_missing = False
        else:
            selected_url_id_missing = True
            blockers.append("selected_url_id_missing")
        if ranking_event_with_action_probability_count == 0:
            blockers.append("action_probability_missing")
        if reward_signal_event_count == 0:
            blockers.append("reward_signal_missing")
        readiness_status = "needs_more_feedback_evidence" if blockers else "ready_for_offline_feedback_join"

        return {
            "profile": "metarank-inspired-frontier-ranking-feedback-readiness-profile-v1",
            "source": "frontier_attempts_embedded_decision_audit_frontier_attempts_topic_labels_branch_yield_metrics",
            "limit": bounded_limit,
            "sample": {
                "decision_count": len(audits),
                "ranking_event_count": ranking_event_count,
                "ranking_event_with_action_probability_count": ranking_event_with_action_probability_count,
                "ranking_event_with_strategy_version_count": ranking_event_with_strategy_version_count,
                "selected_url_id_count": len(selected_url_ids),
                "attempt_count": len(attempts),
                "terminal_attempt_count": terminal_attempt_count,
                "attempt_result_event_count": attempt_result_event_count,
                "topic_label_event_count": len(labels),
                "branch_yield_metric_count": len(metrics),
            },
            "join_readiness": {
                "decision_to_attempt_join_ready_count": decision_to_attempt_join_ready_count,
                "decision_to_label_join_ready_count": decision_to_label_join_ready_count,
                "selected_url_id_without_attempt_count": max(
                    len(selected_url_ids) - decision_to_attempt_join_ready_count,
                    0,
                ),
                "selected_url_id_without_label_count": max(
                    len(selected_url_ids) - decision_to_label_join_ready_count,
                    0,
                ),
                "reward_signal_event_count": reward_signal_event_count,
                "reward_signal_sources": {
                    "frontier_attempt_result_event_count": attempt_result_event_count,
                    "topic_label_event_count": len(labels),
                    "branch_yield_metric_event_count": branch_yield_reward_signal_count,
                },
                "readiness_status": readiness_status,
                "blockers": blockers,
                "selected_url_id_missing": selected_url_id_missing,
                "action_probability_coverage_rate": (
                    round(ranking_event_with_action_probability_count / ranking_event_count, 4)
                    if ranking_event_count
                    else 0.0
                ),
                "decision_to_attempt_join_coverage_rate": (
                    round(decision_to_attempt_join_ready_count / len(selected_url_ids), 4)
                    if selected_url_ids
                    else 0.0
                ),
                "decision_to_label_join_coverage_rate": (
                    round(decision_to_label_join_ready_count / len(selected_url_ids), 4)
                    if selected_url_ids
                    else 0.0
                ),
            },
            "event_stream_contract": {
                "ranking_event": "frontier_attempts.result_json.frontier_decision_audit",
                "interaction_event": "frontier_attempts + topic_page_labels",
                "item_event": "topic_frontier_states/url_id metadata (not read here)",
                "reward_join_key": "selected_url_id/url_id",
                "action_probability_required": True,
            },
            "metarank_boundaries": {
                "ranking_events": "frontier_attempts.result_json.frontier_decision_audit",
                "interaction_events": "frontier_attempts_and_topic_page_labels",
                "feature_events": "compact_topic_feature_log",
                "feedback_join": "bounded_readiness_profile_only",
                "ranker_training": "not_runtime_ranker_training",
            },
            "limitations": [
                "compact_profile_only",
                "bounded_recent_decisions_only",
                "bounded_recent_attempts_only",
                "bounded_recent_labels_only",
                "bounded_branch_yield_metrics_only",
                "not_runtime_ranker",
                "not_feedback_join_job",
                "not_model_training",
                "not_counterfactual_policy_evaluation",
                "not_automatic_strategy_activation",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
                "raw_branch_scope_keys_not_returned",
            ],
        }

    def frontier_reward_join_profile(
        self,
        db: Session,
        *,
        limit: int = 500,
    ) -> dict[str, object]:
        bounded_limit = self._bounded_positive_limit(limit, maximum=5_000)
        audits = self._frontier_attempt_decision_evidence(db, limit=bounded_limit)
        attempts = (
            db.query(FrontierAttempt)
            .order_by(FrontierAttempt.created_at.desc(), FrontierAttempt.id.desc())
            .limit(bounded_limit)
            .all()
        )
        labels = (
            db.query(TopicPageLabelRecord)
            .order_by(TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc())
            .limit(bounded_limit)
            .all()
        )
        metrics = (
            db.query(BranchYieldMetric)
            .order_by(BranchYieldMetric.updated_at.desc(), BranchYieldMetric.id.desc())
            .limit(bounded_limit)
            .all()
        )

        attempts_by_url_id = self._latest_frontier_attempts_by_url_id(attempts)
        labels_by_url_id = self._latest_topic_labels_by_url_id(labels)
        branch_reward_summary = self._frontier_branch_reward_summary(metrics)
        reward_rows: list[dict[str, object]] = []
        reward_bucket_counts: Counter[str] = Counter()
        topic_label_bucket_counts: Counter[str] = Counter()
        capture_bucket_counts: Counter[str] = Counter()
        saved_information_bucket_counts: Counter[str] = Counter()
        joined_attempt_count = 0
        joined_label_count = 0
        selected_decision_count = 0
        logged_feedback_count = 0

        for audit in audits:
            if not self._audit_has_ranking_event(audit):
                continue
            selected_url_id = self._safe_int_id(getattr(audit, "selected_url_id", None))
            if selected_url_id is None:
                continue
            selected_decision_count += 1
            attempt = attempts_by_url_id.get(selected_url_id)
            label = labels_by_url_id.get(selected_url_id)
            if attempt is not None:
                joined_attempt_count += 1
            if label is not None:
                joined_label_count += 1
            if self._audit_has_logged_feedback_fields(audit):
                logged_feedback_count += 1
            reward_row = self._frontier_reward_join_row(audit, attempt, label)
            reward_rows.append(reward_row)
            reward_bucket_counts[str(reward_row["reward_bucket"])] += 1
            topic_label_bucket_counts[str(reward_row["topic_label_bucket"])] += 1
            capture_bucket_counts[str(reward_row["capture_success_bucket"])] += 1
            saved_information_bucket_counts[str(reward_row["saved_information_bucket"])] += 1

        blockers: list[str] = []
        if not reward_rows:
            blockers.append("selected_decision_missing")
        if logged_feedback_count == 0:
            blockers.append("action_probability_missing")
        if joined_attempt_count == 0:
            blockers.append("attempt_reward_missing")
        if joined_label_count == 0:
            blockers.append("topic_label_reward_missing")
        join_status = "reward_join_preview_ready" if not blockers else "needs_more_reward_evidence"
        return {
            "profile": "feast-inspired-frontier-reward-join-profile-v1",
            "source": "frontier_attempts_embedded_decision_audit_frontier_attempts_topic_labels_branch_yield_metrics",
            "limit": bounded_limit,
            "sample": {
                "decision_count": len(audits),
                "selected_decision_count": selected_decision_count,
                "logged_feedback_decision_count": logged_feedback_count,
                "attempt_count": len(attempts),
                "topic_label_count": len(labels),
                "branch_yield_metric_count": len(metrics),
                "joined_attempt_count": joined_attempt_count,
                "joined_topic_label_count": joined_label_count,
                "reward_row_count": len(reward_rows),
                "reward_row_truncated": len(reward_rows) >= bounded_limit,
            },
            "reward_join": {
                "join_status": join_status,
                "blockers": blockers,
                "decision_to_attempt_join_rate": (
                    round(joined_attempt_count / selected_decision_count, 4) if selected_decision_count else 0.0
                ),
                "decision_to_label_join_rate": (
                    round(joined_label_count / selected_decision_count, 4) if selected_decision_count else 0.0
                ),
                "logged_feedback_coverage_rate": (
                    round(logged_feedback_count / selected_decision_count, 4) if selected_decision_count else 0.0
                ),
                "reward_bucket_counts": dict(sorted(reward_bucket_counts.items())),
                "topic_label_bucket_counts": dict(sorted(topic_label_bucket_counts.items())),
                "capture_success_bucket_counts": dict(sorted(capture_bucket_counts.items())),
                "saved_information_bucket_counts": dict(sorted(saved_information_bucket_counts.items())),
                "branch_reward_summary": branch_reward_summary,
            },
            "reward_rows": reward_rows[:bounded_limit],
            "point_in_time_contract": {
                "entity_key": "selected_url_id",
                "event_time": "frontier_attempts.started_at_or_created_at",
                "attempt_join": "latest_frontier_attempt_for_selected_url_id_in_bounded_sample",
                "topic_label_join": "latest_topic_page_label_for_selected_url_id_in_bounded_sample",
                "reward_observed_after_decision": True,
                "raw_url_persisted": False,
                "raw_page_text_persisted": False,
                "raw_branch_scope_key_persisted": False,
            },
            "limitations": [
                "compact_profile_only",
                "bounded_recent_decisions_only",
                "bounded_recent_attempts_only",
                "bounded_recent_labels_only",
                "bounded_branch_yield_metrics_only",
                "not_materialized_training_table",
                "not_point_in_time_correct_export_job",
                "not_counterfactual_policy_evaluation",
                "not_online_training_job",
                "not_automatic_strategy_activation",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
                "raw_branch_scope_keys_not_returned",
            ],
        }

    def frontier_candidate_action_profile(
        self,
        db: Session,
        *,
        limit: int = 500,
    ) -> dict[str, object]:
        bounded_limit = self._bounded_positive_limit(limit, maximum=5_000)
        audits = self._frontier_attempt_decision_evidence(db, limit=bounded_limit)

        candidate_rows: list[dict[str, object]] = []
        decision_with_snapshot_count = 0
        logged_feedback_count = 0
        candidate_set_hashes: set[str] = set()
        truncated_candidate_set_count = 0
        selected_candidate_row_count = 0
        candidate_status_counts: Counter[str] = Counter()
        topic_score_bucket_counts: Counter[str] = Counter()
        uncertainty_bucket_counts: Counter[str] = Counter()

        for audit in audits:
            if self._audit_has_logged_feedback_fields(audit):
                logged_feedback_count += 1
            snapshot = self._audit_candidate_snapshot(audit)
            snapshot_items = snapshot.get("items") if isinstance(snapshot, dict) else None
            if not isinstance(snapshot_items, list):
                continue
            decision_with_snapshot_count += 1
            if bool(snapshot.get("truncated")):
                truncated_candidate_set_count += 1
            candidate_set_hash_prefix = self._audit_candidate_set_hash_prefix(audit)
            if candidate_set_hash_prefix is not None:
                candidate_set_hashes.add(candidate_set_hash_prefix)
            selected_url_id = self._safe_int_id(getattr(audit, "selected_url_id", None))
            for rank, item in enumerate(snapshot_items, start=1):
                if not isinstance(item, dict):
                    continue
                candidate_url_id = self._safe_int_id(item.get("url_id"))
                if candidate_url_id is None:
                    continue
                selected = selected_url_id is not None and candidate_url_id == selected_url_id
                if selected:
                    selected_candidate_row_count += 1
                row = self._frontier_candidate_action_row(
                    audit,
                    item,
                    rank=rank,
                    selected_url_id=selected_url_id,
                    selected=selected,
                    candidate_set_hash_prefix=candidate_set_hash_prefix,
                )
                candidate_rows.append(row)
                candidate_status_counts[str(row["candidate_status"])] += 1
                topic_score_bucket_counts[str(row["topic_score_bucket"])] += 1
                uncertainty_bucket_counts[str(row["uncertainty_bucket"])] += 1

        blockers: list[str] = []
        if not candidate_rows:
            blockers.append("candidate_action_snapshot_missing")
        if logged_feedback_count == 0:
            blockers.append("logged_feedback_metadata_missing")
        if not candidate_set_hashes:
            blockers.append("candidate_set_hash_missing")
        profile_status = "candidate_action_profile_ready" if not blockers else "needs_more_candidate_action_evidence"

        return {
            "profile": "open-bandit-metarank-inspired-frontier-candidate-action-profile-v1",
            "source": "frontier_attempts_result_json_frontier_decision_audit_candidate_snapshots_logged_feedback_metadata",
            "limit": bounded_limit,
            "sample": {
                "decision_count": len(audits),
                "decision_with_candidate_snapshot_count": decision_with_snapshot_count,
                "logged_feedback_decision_count": logged_feedback_count,
                "candidate_action_row_count": len(candidate_rows),
                "candidate_action_row_truncated": len(candidate_rows) >= bounded_limit,
                "selected_candidate_row_count": selected_candidate_row_count,
                "candidate_action_set_hash_count": len(candidate_set_hashes),
                "truncated_candidate_set_count": truncated_candidate_set_count,
            },
            "candidate_action_profile": {
                "profile_status": profile_status,
                "blockers": blockers,
                "candidate_snapshot_coverage_rate": (
                    round(decision_with_snapshot_count / len(audits), 4) if audits else 0.0
                ),
                "logged_feedback_coverage_rate": round(logged_feedback_count / len(audits), 4) if audits else 0.0,
                "selected_candidate_row_coverage_rate": (
                    round(selected_candidate_row_count / decision_with_snapshot_count, 4)
                    if decision_with_snapshot_count
                    else 0.0
                ),
                "candidate_status_counts": dict(sorted(candidate_status_counts.items())),
                "topic_score_bucket_counts": dict(sorted(topic_score_bucket_counts.items())),
                "uncertainty_bucket_counts": dict(sorted(uncertainty_bucket_counts.items())),
            },
            "candidate_action_rows": candidate_rows[:bounded_limit],
            "candidate_action_contract": {
                "action_set_source": (
                    "frontier_attempts.result_json.frontier_decision_audit.decision_json.candidate_snapshot.items"
                ),
                "candidate_set_digest_source": (
                    "frontier_attempts.result_json.frontier_decision_audit.decision_json."
                    "logged_bandit_feedback.candidate_set_hash_prefix"
                ),
                "join_key": "decision_id_plus_candidate_url_id",
                "position_field": "candidate_rank",
                "selected_action_field": "selected",
                "raw_url_persisted": False,
                "raw_page_text_persisted": False,
                "raw_branch_scope_key_persisted": False,
            },
            "limitations": [
                "compact_profile_only",
                "bounded_recent_decisions_only",
                "bounded_candidate_snapshot_only",
                "not_materialized_candidate_action_table",
                "not_full_candidate_action_export_job",
                "not_counterfactual_policy_evaluation",
                "not_online_training_job",
                "not_automatic_strategy_activation",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
                "raw_branch_scope_keys_not_returned",
            ],
        }

    def frontier_reward_training_export_readiness_profile(
        self,
        db: Session,
        *,
        limit: int = 500,
    ) -> dict[str, object]:
        bounded_limit = self._bounded_positive_limit(limit, maximum=5_000)
        audits = self._frontier_attempt_decision_evidence(db, limit=bounded_limit)
        attempts = (
            db.query(FrontierAttempt)
            .order_by(FrontierAttempt.created_at.desc(), FrontierAttempt.id.desc())
            .limit(bounded_limit)
            .all()
        )
        labels = (
            db.query(TopicPageLabelRecord)
            .order_by(TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc())
            .limit(bounded_limit)
            .all()
        )

        attempts_by_url_id = self._latest_frontier_attempts_by_url_id(attempts)
        labels_by_url_id = self._latest_topic_labels_by_url_id(labels)
        training_row_profiles: list[dict[str, object]] = []
        selected_decision_count = 0
        logged_feedback_count = 0
        behavior_policy_count = 0
        action_probability_count = 0
        reward_observed_count = 0
        event_time_count = 0
        candidate_snapshot_count = 0
        selected_candidate_action_count = 0
        candidate_set_hash_count = 0
        reward_bucket_counts: Counter[str] = Counter()
        partition_counts: Counter[str] = Counter()

        for audit in audits:
            if not self._audit_has_ranking_event(audit):
                continue
            selected_url_id = self._safe_int_id(getattr(audit, "selected_url_id", None))
            if selected_url_id is None:
                continue
            selected_decision_count += 1
            attempt = attempts_by_url_id.get(selected_url_id)
            label = labels_by_url_id.get(selected_url_id)
            reward_row = self._frontier_reward_join_row(audit, attempt, label)
            reward_bucket = str(reward_row["reward_bucket"])
            reward_bucket_counts[reward_bucket] += 1
            if bool(reward_row["reward_observed"]):
                reward_observed_count += 1
            if self._audit_has_logged_feedback_fields(audit):
                logged_feedback_count += 1
                action_probability_count += 1
            behavior_policy_id = self._audit_behavior_policy_id(audit)
            if behavior_policy_id is not None:
                behavior_policy_count += 1
            candidate_set_hash_prefix = self._audit_candidate_set_hash_prefix(audit)
            if candidate_set_hash_prefix is not None:
                candidate_set_hash_count += 1
            snapshot = self._audit_candidate_snapshot(audit)
            selected_candidate_rank = None
            if isinstance(snapshot, dict) and isinstance(snapshot.get("items"), list):
                candidate_snapshot_count += 1
                for rank, item in enumerate(snapshot["items"], start=1):
                    if not isinstance(item, dict):
                        continue
                    if self._safe_int_id(item.get("url_id")) == selected_url_id:
                        selected_candidate_rank = rank
                        selected_candidate_action_count += 1
                        break
            decision_day = self._frontier_decision_day(audit)
            if decision_day is not None:
                event_time_count += 1
                partition_counts[decision_day] += 1
            training_row_profiles.append(
                {
                    "profile": "feast-open-bandit-inspired-frontier-compact-training-row-profile-v1",
                    "decision_id": self._safe_int_id(getattr(audit, "id", None)) or 0,
                    "selected_url_id": selected_url_id,
                    "decision_day": decision_day,
                    "export_shard_id": selected_url_id % 4096,
                    "behavior_policy_id": behavior_policy_id,
                    "action_probability_present": self._audit_has_logged_feedback_fields(audit),
                    "candidate_snapshot_present": isinstance(snapshot, dict),
                    "selected_candidate_action_present": selected_candidate_rank is not None,
                    "selected_candidate_rank": selected_candidate_rank,
                    "candidate_set_hash_prefix": candidate_set_hash_prefix,
                    "reward_observed": bool(reward_row["reward_observed"]),
                    "reward_bucket": reward_bucket,
                    "topic_label_bucket": reward_row["topic_label_bucket"],
                    "capture_success_bucket": reward_row["capture_success_bucket"],
                    "saved_information_bucket": reward_row["saved_information_bucket"],
                    "raw_url_persisted": False,
                    "raw_page_text_persisted": False,
                    "raw_branch_scope_key_persisted": False,
                }
            )

        blockers: list[str] = []
        if not training_row_profiles:
            blockers.append("reward_rows_missing")
        if logged_feedback_count == 0:
            blockers.append("logged_feedback_missing")
        if reward_observed_count == 0:
            blockers.append("reward_observed_missing")
        if selected_candidate_action_count == 0:
            blockers.append("candidate_action_snapshot_missing")
        if candidate_set_hash_count == 0:
            blockers.append("candidate_set_hash_missing")
        if event_time_count < selected_decision_count:
            blockers.append("event_time_missing")
        export_status = "training_export_profile_ready" if not blockers else "needs_more_training_export_evidence"

        return {
            "profile": "feast-open-bandit-inspired-frontier-reward-training-export-readiness-profile-v1",
            "source": "frontier_reward_join_and_candidate_action_profiles",
            "limit": bounded_limit,
            "sample": {
                "decision_count": len(audits),
                "selected_decision_count": selected_decision_count,
                "logged_feedback_decision_count": logged_feedback_count,
                "behavior_policy_decision_count": behavior_policy_count,
                "action_probability_decision_count": action_probability_count,
                "candidate_snapshot_decision_count": candidate_snapshot_count,
                "selected_candidate_action_count": selected_candidate_action_count,
                "candidate_set_hash_count": candidate_set_hash_count,
                "reward_observed_count": reward_observed_count,
                "event_time_count": event_time_count,
                "training_row_profile_count": len(training_row_profiles),
                "training_row_profile_truncated": len(training_row_profiles) >= bounded_limit,
            },
            "training_export_readiness": {
                "export_status": export_status,
                "blockers": blockers,
                "logged_feedback_coverage_rate": (
                    round(logged_feedback_count / selected_decision_count, 4) if selected_decision_count else 0.0
                ),
                "behavior_policy_coverage_rate": (
                    round(behavior_policy_count / selected_decision_count, 4) if selected_decision_count else 0.0
                ),
                "candidate_snapshot_coverage_rate": (
                    round(candidate_snapshot_count / selected_decision_count, 4) if selected_decision_count else 0.0
                ),
                "selected_candidate_action_coverage_rate": (
                    round(selected_candidate_action_count / selected_decision_count, 4)
                    if selected_decision_count
                    else 0.0
                ),
                "candidate_set_hash_coverage_rate": (
                    round(candidate_set_hash_count / selected_decision_count, 4) if selected_decision_count else 0.0
                ),
                "reward_observed_coverage_rate": (
                    round(reward_observed_count / selected_decision_count, 4) if selected_decision_count else 0.0
                ),
                "event_time_coverage_rate": (
                    round(event_time_count / selected_decision_count, 4) if selected_decision_count else 0.0
                ),
                "reward_bucket_counts": dict(sorted(reward_bucket_counts.items())),
                "decision_day_partition_counts": dict(sorted(partition_counts.items())),
            },
            "training_row_profiles": training_row_profiles[:bounded_limit],
            "training_export_contract": {
                "entity_key": "selected_url_id",
                "event_time": "frontier_attempts.started_at_or_created_at",
                "partition_key": "decision_day_plus_selected_url_id_mod_4096",
                "reward_join": "bounded_latest_frontier_attempt_and_topic_label_for_selected_url_id",
                "candidate_action_join": "decision_id_plus_selected_url_id_from_candidate_snapshot",
                "behavior_policy_required": True,
                "action_probability_required": True,
                "candidate_set_hash_required": True,
                "point_in_time_correct_export_required_before_training": True,
                "raw_url_persisted": False,
                "raw_page_text_persisted": False,
                "raw_branch_scope_key_persisted": False,
            },
            "limitations": [
                "compact_profile_only",
                "bounded_recent_decisions_only",
                "bounded_recent_attempts_only",
                "bounded_recent_labels_only",
                "not_materialized_training_table",
                "not_point_in_time_correct_export_job",
                "not_logged_bandit_export_job",
                "not_full_candidate_action_export_job",
                "not_counterfactual_policy_evaluation",
                "not_online_training_job",
                "not_automatic_strategy_activation",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
                "raw_branch_scope_keys_not_returned",
            ],
        }

    def frontier_reward_training_snapshot_manifest_plan(
        self,
        db: Session,
        *,
        limit: int = 500,
        export_shard_count: int = 4096,
        checkpoint_interval_days: int = 7,
    ) -> dict[str, object]:
        bounded_limit = self._bounded_positive_limit(limit, maximum=5_000)
        if isinstance(export_shard_count, bool) or export_shard_count < 1:
            raise ValueError("export_shard_count must be >= 1")
        if isinstance(checkpoint_interval_days, bool) or checkpoint_interval_days < 1:
            raise ValueError("checkpoint_interval_days must be >= 1")

        audits = self._frontier_attempt_decision_evidence(db, limit=bounded_limit)

        partition_counts: Counter[str] = Counter()
        shard_counts: Counter[int] = Counter()
        behavior_policy_counts: Counter[str] = Counter()
        manifest_entry_profiles: list[dict[str, object]] = []
        selected_decision_count = 0
        logged_feedback_count = 0
        candidate_set_hash_count = 0
        event_time_count = 0
        point_in_time_cutoff_ready_count = 0

        for audit in audits:
            if not self._audit_has_ranking_event(audit):
                continue
            selected_url_id = self._safe_int_id(getattr(audit, "selected_url_id", None))
            if selected_url_id is None:
                continue
            selected_decision_count += 1
            decision_day = self._frontier_decision_day(audit)
            if decision_day is None:
                continue
            event_time_count += 1
            if self._audit_has_logged_feedback_fields(audit):
                logged_feedback_count += 1
            candidate_set_hash_prefix = self._audit_candidate_set_hash_prefix(audit)
            if candidate_set_hash_prefix is not None:
                candidate_set_hash_count += 1
            behavior_policy_id = self._audit_behavior_policy_id(audit) or "behavior_policy_missing"
            behavior_policy_counts[behavior_policy_id] += 1
            shard_id = selected_url_id % export_shard_count
            partition_key = f"{decision_day}/shard={shard_id:04d}"
            partition_counts[decision_day] += 1
            shard_counts[shard_id] += 1
            point_in_time_cutoff_ready_count += 1
            manifest_entry_profiles.append(
                {
                    "profile": "feast-open-bandit-inspired-frontier-reward-training-snapshot-manifest-entry-v1",
                    "decision_day": decision_day,
                    "export_shard_id": shard_id,
                    "partition_key": partition_key,
                    "row_count": 1,
                    "source_watermark": decision_day,
                    "point_in_time_cutoff": f"{decision_day}T23:59:59Z",
                    "behavior_policy_id": behavior_policy_id,
                    "candidate_set_hash_prefix_present": candidate_set_hash_prefix is not None,
                    "content_digest_present": False,
                    "raw_url_persisted": False,
                    "raw_page_text_persisted": False,
                    "raw_branch_scope_key_persisted": False,
                }
            )

        blockers: list[str] = []
        if not manifest_entry_profiles:
            blockers.append("snapshot_manifest_rows_missing")
        if logged_feedback_count == 0:
            blockers.append("logged_feedback_missing")
        if candidate_set_hash_count == 0:
            blockers.append("candidate_set_hash_missing")
        if event_time_count < selected_decision_count:
            blockers.append("event_time_missing")
        if point_in_time_cutoff_ready_count == 0:
            blockers.append("point_in_time_cutoff_missing")
        manifest_status = "snapshot_manifest_plan_ready" if not blockers else "needs_more_snapshot_manifest_evidence"

        return {
            "profile": "feast-delta-open-bandit-inspired-frontier-reward-training-snapshot-manifest-plan-v1",
            "source": "frontier_attempts_result_json_frontier_decision_audit_training_export_partition_metadata",
            "limit": bounded_limit,
            "snapshot_manifest_plan": {
                "manifest_status": manifest_status,
                "blockers": blockers,
                "export_shard_count": export_shard_count,
                "checkpoint_interval_days": checkpoint_interval_days,
                "selected_decision_count": selected_decision_count,
                "manifest_entry_count": len(manifest_entry_profiles),
                "manifest_entry_truncated": len(manifest_entry_profiles) >= bounded_limit,
                "point_in_time_cutoff_ready_count": point_in_time_cutoff_ready_count,
                "logged_feedback_coverage_rate": (
                    round(logged_feedback_count / selected_decision_count, 4) if selected_decision_count else 0.0
                ),
                "candidate_set_hash_coverage_rate": (
                    round(candidate_set_hash_count / selected_decision_count, 4) if selected_decision_count else 0.0
                ),
                "event_time_coverage_rate": (
                    round(event_time_count / selected_decision_count, 4) if selected_decision_count else 0.0
                ),
                "decision_day_partition_counts": dict(sorted(partition_counts.items())),
                "export_shard_count_observed": len(shard_counts),
                "behavior_policy_counts": dict(sorted(behavior_policy_counts.items())),
            },
            "manifest_entry_profiles": manifest_entry_profiles[:bounded_limit],
            "snapshot_manifest_contract": {
                "snapshot_key": "decision_day_plus_export_shard_id",
                "partition_key": "decision_day/selected_url_id_mod_export_shard_count",
                "source_watermark": "max_frontier_attempt_decision_audit_event_time_per_partition",
                "point_in_time_cutoff": "decision_day_end_utc_before_training_export",
                "manifest_entry_shape": "partition_key_row_count_watermark_cutoff_policy_counts_content_digest",
                "checkpoint_interval_days": checkpoint_interval_days,
                "content_digest_required_before_export": True,
                "raw_url_persisted": False,
                "raw_page_text_persisted": False,
                "raw_branch_scope_key_persisted": False,
            },
            "limitations": [
                "metadata_only",
                "bounded_recent_decisions_only",
                "not_runtime_export_job",
                "not_snapshot_writer",
                "not_delta_table",
                "not_materialized_training_table",
                "not_point_in_time_correct_export_job",
                "not_logged_bandit_export_job",
                "not_counterfactual_policy_evaluation",
                "not_online_training_job",
                "not_automatic_strategy_activation",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
                "raw_branch_scope_keys_not_returned",
            ],
        }

    def frontier_logged_bandit_feedback_capacity_plan(
        self,
        *,
        expected_decision_count: int = 100_000_000_000,
        logged_feedback_sample_rate: float = 0.1,
        average_feedback_row_bytes: int = 256,
        candidate_action_log_rate: float = 0.01,
        average_candidate_actions_per_decision: int = 20,
        average_candidate_action_row_bytes: int = 96,
        average_reward_join_row_bytes: int = 128,
        retained_policy_count: int = 4,
        average_policy_eval_row_bytes: int = 64,
        shard_count: int = 4096,
    ) -> dict[str, object]:
        if isinstance(expected_decision_count, bool) or expected_decision_count < 1:
            raise ValueError("expected_decision_count must be >= 1")
        if (
            isinstance(logged_feedback_sample_rate, bool)
            or logged_feedback_sample_rate <= 0
            or logged_feedback_sample_rate > 1
        ):
            raise ValueError("logged_feedback_sample_rate must be > 0 and <= 1")
        if isinstance(average_feedback_row_bytes, bool) or average_feedback_row_bytes < 1:
            raise ValueError("average_feedback_row_bytes must be >= 1")
        if (
            isinstance(candidate_action_log_rate, bool)
            or candidate_action_log_rate < 0
            or candidate_action_log_rate > 1
        ):
            raise ValueError("candidate_action_log_rate must be between 0 and 1")
        if isinstance(average_candidate_actions_per_decision, bool) or average_candidate_actions_per_decision < 1:
            raise ValueError("average_candidate_actions_per_decision must be >= 1")
        if isinstance(average_candidate_action_row_bytes, bool) or average_candidate_action_row_bytes < 1:
            raise ValueError("average_candidate_action_row_bytes must be >= 1")
        if isinstance(average_reward_join_row_bytes, bool) or average_reward_join_row_bytes < 1:
            raise ValueError("average_reward_join_row_bytes must be >= 1")
        if isinstance(retained_policy_count, bool) or retained_policy_count < 1:
            raise ValueError("retained_policy_count must be >= 1")
        if isinstance(average_policy_eval_row_bytes, bool) or average_policy_eval_row_bytes < 1:
            raise ValueError("average_policy_eval_row_bytes must be >= 1")
        if isinstance(shard_count, bool) or shard_count < 1:
            raise ValueError("shard_count must be >= 1")

        logged_feedback_row_count = int(expected_decision_count * logged_feedback_sample_rate)
        candidate_action_decision_count = int(expected_decision_count * candidate_action_log_rate)
        candidate_action_row_count = candidate_action_decision_count * average_candidate_actions_per_decision
        policy_evaluation_row_count = logged_feedback_row_count * retained_policy_count
        feedback_bytes = logged_feedback_row_count * average_feedback_row_bytes
        reward_join_bytes = logged_feedback_row_count * average_reward_join_row_bytes
        candidate_action_bytes = candidate_action_row_count * average_candidate_action_row_bytes
        policy_eval_bytes = policy_evaluation_row_count * average_policy_eval_row_bytes
        total_bytes = feedback_bytes + reward_join_bytes + candidate_action_bytes + policy_eval_bytes
        feedback_rows_per_shard = (logged_feedback_row_count + shard_count - 1) // shard_count
        candidate_rows_per_shard = (candidate_action_row_count + shard_count - 1) // shard_count
        total_bytes_per_shard = (total_bytes + shard_count - 1) // shard_count

        return {
            "profile": "open-bandit-vowpal-inspired-frontier-logged-bandit-feedback-capacity-plan-v1",
            "source": "topic_learning.frontier_logged_bandit_feedback_capacity_plan",
            "feedback_model": "compact_context_action_reward_propensity_rows",
            "external_references": [
                "open_bandit_pipeline_logged_bandit_feedback_off_policy_evaluation",
                "vowpal_wabbit_context_action_cost_probability_format",
            ],
            "expected_decision_count": expected_decision_count,
            "logged_feedback_sample_rate": logged_feedback_sample_rate,
            "estimated_logged_feedback_row_count": logged_feedback_row_count,
            "candidate_action_log_rate": candidate_action_log_rate,
            "estimated_candidate_action_decision_count": candidate_action_decision_count,
            "average_candidate_actions_per_decision": average_candidate_actions_per_decision,
            "estimated_candidate_action_row_count": candidate_action_row_count,
            "retained_policy_count": retained_policy_count,
            "estimated_policy_evaluation_row_count": policy_evaluation_row_count,
            "storage_estimate": {
                "average_feedback_row_bytes": average_feedback_row_bytes,
                "estimated_feedback_bytes": feedback_bytes,
                "average_reward_join_row_bytes": average_reward_join_row_bytes,
                "estimated_reward_join_bytes": reward_join_bytes,
                "average_candidate_action_row_bytes": average_candidate_action_row_bytes,
                "estimated_candidate_action_bytes": candidate_action_bytes,
                "average_policy_eval_row_bytes": average_policy_eval_row_bytes,
                "estimated_policy_eval_bytes": policy_eval_bytes,
                "estimated_total_bytes": total_bytes,
                "estimated_total_gibibytes": round(total_bytes / (1024**3), 3),
                "estimated_total_tebibytes": round(total_bytes / (1024**4), 3),
            },
            "sharding": {
                "shard_count": shard_count,
                "partition_key": "decision_day_plus_url_id_hash_or_host_hash",
                "estimated_feedback_rows_per_shard": feedback_rows_per_shard,
                "estimated_candidate_action_rows_per_shard": candidate_rows_per_shard,
                "estimated_total_bytes_per_shard": total_bytes_per_shard,
                "estimated_total_mibibytes_per_shard": round(total_bytes_per_shard / (1024**2), 3),
            },
            "logged_feedback_row_shape": {
                "keys": ["decision_day", "shard_id", "decision_id"],
                "context_fields": [
                    "topic_score_bucket",
                    "uncertainty_bucket",
                    "branch_yield_bucket",
                    "host_budget_bucket",
                    "ready_bucket",
                    "strategy_version",
                    "scorer_version",
                    "crawl_status",
                ],
                "action_fields": [
                    "selected_url_id",
                    "action_rank_bucket",
                    "action_type",
                    "candidate_set_hash_prefix",
                ],
                "propensity_fields": [
                    "behavior_policy_id",
                    "action_probability",
                    "exploration_mode",
                    "epsilon_or_temperature_bucket",
                ],
                "reward_fields": [
                    "topic_label_bucket",
                    "capture_success_bucket",
                    "saved_information_bucket",
                    "discovery_yield_bucket",
                    "reward_observed_at_bucket",
                ],
                "raw_url_persisted": False,
                "raw_page_text_persisted": False,
                "raw_branch_scope_key_persisted": False,
            },
            "ope_contract": {
                "vw_example_shape": "action:cost:probability | compact_context_features",
                "obp_feedback_keys": ["n_rounds", "context", "action", "reward", "pscore", "position"],
                "behavior_policy_required": True,
                "action_probability_required": True,
                "reward_delay_model": "delayed_join_from_frontier_attempts_topic_labels_saved_information",
                "candidate_action_logging": "sampled_compact_action_dependent_features",
            },
            "runtime_mapping": {
                "current_sources": [
                    "frontier_attempts.result_json.frontier_decision_audit",
                    "frontier_attempts",
                    "topic_page_labels",
                    "branch_yield_metrics",
                ],
                "current_gaps": [
                    "selected_runtime_action_probability_logged_as_deterministic_propensity_only",
                    "historical_decisions_may_lack_action_probability",
                    "candidate_action_set_compact_profile_only",
                    "candidate_action_set_not_materialized",
                    "reward_join_compact_profile_only",
                ],
            },
            "limitations": [
                "capacity_plan_only",
                "contract_plan_only",
                "not_runtime_bandit_policy",
                "not_logged_bandit_export_job",
                "not_counterfactual_policy_evaluation",
                "not_exploration_probability_logger",
                "not_full_candidate_action_export_job",
                "not_materialized_candidate_action_table",
                "not_point_in_time_correct_reward_export_job",
                "not_online_training_job",
                "not_automatic_strategy_activation",
                "raw_urls_not_returned",
                "raw_page_text_not_returned",
                "raw_branch_scope_keys_not_returned",
            ],
        }

    def activate_scorer_version(
        self,
        db: Session,
        *,
        scorer_version_id: int,
        reviewer: str | None,
    ) -> dict[str, object] | None:
        scorer = db.query(TopicScorerVersion).filter(TopicScorerVersion.id == scorer_version_id).one_or_none()
        if scorer is None:
            return None

        now = datetime.now(UTC)
        self._deactivate_active_scorers(db, scorer_kind=scorer.scorer_kind)
        scorer.status = "active"
        scorer.activated_at = now
        db.add(
            FrontierLearningEvent(
                event_type="topic_scorer_manually_activated",
                source="human",
                reviewed=True,
                reviewed_at=now,
                reviewer=reviewer,
                review_status="accepted",
                scorer_version=scorer.version,
                effective_at=now,
                after_json={"scorer_version": scorer.version, "status": "active"},
                evidence_json={"scorer_version_id": scorer.id},
            )
        )
        db.commit()
        return self._serialize_scorer_version(scorer)

    def list_branch_yield_metrics(self, db: Session, *, limit: int = 50) -> list[dict[str, object]]:
        rows = db.query(BranchYieldMetric).order_by(BranchYieldMetric.yield_score.desc()).limit(limit).all()
        return [self._serialize_branch_yield_metric(row) for row in rows]

    def recompute_branch_yield_metrics(
        self,
        db: Session,
        *,
        observations: list[TopicLinkObservation] | None = None,
        labels_by_url_id: dict[int, str | TopicPageLabel] | None = None,
        scorer_version: str | None = None,
    ) -> dict[str, object]:
        scorer_version = scorer_version or self._active_topic_scorer_version(db)
        if observations is None:
            observations = self._topic_link_observations_for_scorer(db, scorer_version=scorer_version)
        else:
            observations = [
                observation
                for observation in observations
                if self._observation_scorer_version(observation) == scorer_version
            ]
        if labels_by_url_id is None:
            labels_by_url_id = self._labels_by_url_id(db, observations)

        groups: dict[tuple[str, str], dict[str, object]] = {}
        for observation in observations:
            target_parts = urlsplit(observation.target_url)
            host_key = target_parts.netloc.lower()
            path_signature = self._path_signature(target_parts.path)
            score = self._observation_hit_score(observation)
            label = self._label_value(labels_by_url_id.get(observation.target_url_id or -1))

            scope_specs = [
                (
                    "source_url",
                    str(observation.source_url_id) if observation.source_url_id is not None else observation.source_url,
                    {
                        "source_url_id": observation.source_url_id,
                    },
                )
            ]
            if host_key:
                scope_specs.append(
                    (
                        "host",
                        host_key,
                        {
                            "host_key": host_key,
                        },
                    )
                )
                scope_specs.append(
                    (
                        "path_signature",
                        path_signature,
                        {
                            "path_signature": path_signature,
                        },
                    )
                )
            for scope_type, scope_key, attrs in scope_specs:
                group = groups.setdefault(
                    (scope_type, scope_key),
                    {
                        "scope_type": scope_type,
                        "scope_key": scope_key,
                        "source_url_id": attrs.get("source_url_id"),
                        "host_key": attrs.get("host_key"),
                        "path_signature": attrs.get("path_signature"),
                        "scores": [],
                        "labels": Counter(),
                        "last_observed_at": None,
                    },
                )
                group["scores"].append(score)
                group["labels"][label] += 1
                observed_at = getattr(observation, "created_at", None)
                if observed_at and (
                    group["last_observed_at"] is None or observed_at > group["last_observed_at"]
                ):
                    group["last_observed_at"] = observed_at

        existing_metrics = self._existing_branch_metrics(db, scorer_version)
        for key, group in groups.items():
            metric = existing_metrics.get(key)
            if metric is None:
                metric = BranchYieldMetric()
                db.add(metric)
            self._apply_branch_metric_values(metric, group, scorer_version=scorer_version)

        db.add(
            self._event(
                "branch_yield_metrics_updated",
                scorer_version=scorer_version,
                effective_at=datetime.now(UTC),
                evidence_json={"metric_count": len(groups)},
            )
        )
        db.commit()
        return {"metric_count": len(groups), "scorer_version": scorer_version}

    def _topic_link_observations_for_scorer(
        self,
        db: Session,
        *,
        scorer_version: str,
    ) -> list[TopicLinkObservation]:
        return (
            db.query(TopicLinkObservation)
            .filter(TopicLinkObservation.score_json["scorer_version"].as_string() == scorer_version)
            .order_by(TopicLinkObservation.created_at.desc(), TopicLinkObservation.id.desc())
            .limit(1000)
            .all()
        )

    def _active_topic_scorer_version(self, db: Session) -> str:
        row = self._active_topic_scorer(db)
        if row is not None and row.version:
            return row.version
        return DEFAULT_TOPIC_SCORER_PARAMETERS.version

    def _active_topic_scorer(self, db: Session) -> TopicScorerVersion | None:
        row = (
            db.query(TopicScorerVersion)
            .filter(
                TopicScorerVersion.scorer_kind == "rule_weighted_topic_link",
                TopicScorerVersion.status == "active",
            )
            .order_by(TopicScorerVersion.activated_at.desc().nullslast(), TopicScorerVersion.id.desc())
            .first()
        )
        return row if isinstance(row, TopicScorerVersion) else None

    def _base_scorer_parameters(
        self,
        db: Session,
        *,
        version: str,
        known_scorer: TopicScorerVersion | None,
    ):
        scorer = known_scorer
        if scorer is None and version != DEFAULT_TOPIC_SCORER_PARAMETERS.version:
            scorer = (
                db.query(TopicScorerVersion)
                .filter(
                    TopicScorerVersion.version == version,
                    TopicScorerVersion.scorer_kind == "rule_weighted_topic_link",
                )
                .order_by(TopicScorerVersion.id.desc())
                .first()
            )
            if not isinstance(scorer, TopicScorerVersion):
                scorer = None
        if scorer is None:
            return DEFAULT_TOPIC_SCORER_PARAMETERS
        return scorer_parameters_from_json(
            {
                "version": scorer.version,
                "weights": scorer.weights_json,
                "thresholds": scorer.thresholds_json,
            }
        )

    def _training_examples(
        self,
        db: Session,
        *,
        limit: int,
        scorer_version: str,
    ) -> list[dict[str, object]]:
        rows = (
            db.query(TopicPageLabelRecord, Url, TopicFrontierState)
            .join(Url, Url.id == TopicPageLabelRecord.url_id)
            .outerjoin(TopicFrontierState, TopicFrontierState.url_id == TopicPageLabelRecord.url_id)
            .filter(Url.is_deleted.is_(False))
            .order_by(TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc())
            .limit(limit)
            .all()
        )
        return [
            self._serialize_training_example(label, url, state, scorer_version=scorer_version)
            for label, url, state in rows
        ]

    def _recent_topic_label_rows(
        self,
        db: Session,
        *,
        limit: int,
    ) -> list[tuple[TopicPageLabelRecord, Url, TopicFrontierState | None]]:
        return (
            db.query(TopicPageLabelRecord, Url, TopicFrontierState)
            .join(Url, Url.id == TopicPageLabelRecord.url_id)
            .outerjoin(TopicFrontierState, TopicFrontierState.url_id == TopicPageLabelRecord.url_id)
            .filter(Url.is_deleted.is_(False))
            .order_by(TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc())
            .limit(limit)
            .all()
        )

    def _labeled_url_ids(self, db: Session, rows: list[object]) -> set[int]:
        url_ids: set[int] = set()
        for row in rows:
            state, url = self._state_url_pair(row)
            if state is not None:
                value = getattr(state, "url_id", None)
            elif url is not None:
                value = getattr(url, "id", None)
            else:
                value = None
            if isinstance(value, int):
                url_ids.add(value)
        if not url_ids:
            return set()
        labels = (
            db.query(TopicPageLabelRecord)
            .filter(TopicPageLabelRecord.url_id.in_(sorted(url_ids)))
            .all()
        )
        return {
            int(label.url_id)
            for label in labels
            if isinstance(getattr(label, "url_id", None), int)
        }

    def _state_url_pair(self, row: object) -> tuple[TopicFrontierState | None, Url | None]:
        if isinstance(row, tuple) and len(row) >= 2:
            first, second = row[0], row[1]
            if isinstance(first, TopicFrontierState) and isinstance(second, Url):
                return first, second
            if isinstance(first, Url) and isinstance(second, TopicFrontierState):
                return second, first
        return None, None

    def _active_learning_candidate(
        self,
        state: TopicFrontierState,
        url: Url,
        *,
        active_scorer_version: str,
    ) -> dict[str, object] | None:
        topic_score = _bounded_int(getattr(state, "topic_score", 0), minimum=0, maximum=100)
        uncertainty_score = _bounded_int(getattr(state, "uncertainty_score", 0), minimum=0, maximum=100)
        priority_score = _bounded_int(getattr(state, "priority_score", 0), minimum=0, maximum=100)
        novelty_score = self._active_learning_novelty_score(state)
        sample_reason = None
        boundary_bonus = max(0, 40 - abs(topic_score - 50))
        if uncertainty_score >= 70 or boundary_bonus >= 30:
            sample_reason = "uncertain_topic_score"
            review_priority = priority_score + uncertainty_score + boundary_bonus
        elif novelty_score >= 70:
            sample_reason = "novel_link_neighborhood"
            review_priority = priority_score + novelty_score + 15
        if sample_reason is None:
            return None
        original_url = str(getattr(url, "original_url", "") or "")
        return {
            "url_id": int(url.id),
            "topic_frontier_state_id": int(state.id),
            "topic_score": topic_score,
            "uncertainty_score": uncertainty_score,
            "priority_score": priority_score,
            "novelty_score": novelty_score,
            "sample_reason": sample_reason,
            "review_priority": int(review_priority),
            "scorer_version": self._state_scorer_version(state, fallback=active_scorer_version),
            "topic_bucket": _active_learning_topic_bucket(topic_score),
            "url_digest64": hashlib.sha256(original_url.encode("utf-8")).hexdigest()[:16],
        }

    def _active_learning_novelty_score(self, state: TopicFrontierState) -> int:
        breakdown = getattr(state, "score_breakdown_json", None)
        if isinstance(breakdown, dict):
            for key in ("novelty_score", "novel_link_neighborhood", "graph_novelty_score"):
                value = breakdown.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    return _bounded_int(value, minimum=0, maximum=100)
        return 0

    def _state_scorer_version(self, state: TopicFrontierState, *, fallback: str) -> str:
        breakdown = getattr(state, "score_breakdown_json", None)
        if isinstance(breakdown, dict):
            value = breakdown.get("scorer_version")
            if isinstance(value, str) and value.strip():
                return value.strip()
        return fallback

    def _maintenance_example(
        self,
        label: TopicPageLabelRecord,
        state: TopicFrontierState | None,
    ) -> dict[str, object] | None:
        if state is None:
            return None
        label_value = self._label_value(label.label)
        if label_value not in {
            TopicPageLabel.STRONG.value,
            TopicPageLabel.WEAK.value,
            TopicPageLabel.IRRELEVANT.value,
        }:
            return None
        score = max(0, min(100, int(getattr(state, "topic_score", 0) or 0)))
        breakdown = getattr(state, "score_breakdown_json", None)
        scorer_version = None
        if isinstance(breakdown, dict):
            scorer_version = breakdown.get("scorer_version")
        return {
            "label": label_value,
            "positive_label": label_value in {TopicPageLabel.STRONG.value, TopicPageLabel.WEAK.value},
            "topic_score": score,
            "predicted_positive": score >= 50,
            "scorer_version": str(scorer_version or "unknown"),
            "label_created_at": self._as_utc_datetime(getattr(label, "created_at", None)),
        }

    def _maintenance_active_scorer_summary(
        self,
        active_scorer: TopicScorerVersion | None,
        *,
        now: datetime,
    ) -> dict[str, object]:
        if active_scorer is None:
            return {
                "id": None,
                "status": "fallback",
                "version": DEFAULT_TOPIC_SCORER_PARAMETERS.version,
                "activated_at": None,
                "age_hours": None,
                "fallback_default": True,
            }
        activated_at = self._as_utc_datetime(active_scorer.activated_at)
        age_hours = None
        if activated_at is not None:
            age_hours = round(max((now - activated_at).total_seconds(), 0) / 3600, 2)
        return {
            "id": active_scorer.id,
            "status": active_scorer.status,
            "version": active_scorer.version,
            "activated_at": activated_at.isoformat() if activated_at else None,
            "age_hours": age_hours,
            "fallback_default": False,
        }

    def _labels_since_active_scorer(
        self,
        examples: list[dict[str, object]],
        active_scorer: TopicScorerVersion | None,
    ) -> int:
        activated_at = self._as_utc_datetime(active_scorer.activated_at) if active_scorer is not None else None
        if activated_at is None:
            return len(examples)
        count = 0
        for example in examples:
            created_at = self._as_utc_datetime(example.get("label_created_at"))
            if created_at is None or created_at >= activated_at:
                count += 1
        return count

    def _maintenance_calibration_summary(
        self,
        examples: list[dict[str, object]],
    ) -> dict[str, object]:
        true_positive = sum(1 for item in examples if item["positive_label"] and item["predicted_positive"])
        false_positive = sum(1 for item in examples if not item["positive_label"] and item["predicted_positive"])
        true_negative = sum(1 for item in examples if not item["positive_label"] and not item["predicted_positive"])
        false_negative = sum(1 for item in examples if item["positive_label"] and not item["predicted_positive"])
        return {
            "positive_threshold": 50,
            "confusion": {
                "true_positive": true_positive,
                "false_positive": false_positive,
                "true_negative": true_negative,
                "false_negative": false_negative,
            },
            "precision": round(self._ratio(true_positive, true_positive + false_positive), 3),
            "recall": round(self._ratio(true_positive, true_positive + false_negative), 3),
            "false_positive_rate": round(self._ratio(false_positive, false_positive + true_negative), 3),
        }

    def _maintenance_window_drift(
        self,
        examples: list[dict[str, object]],
    ) -> dict[str, object]:
        midpoint = len(examples) // 2
        current = examples[:midpoint]
        reference = examples[midpoint:]
        current_score = self._float_mean(int(item["topic_score"]) for item in current)
        reference_score = self._float_mean(int(item["topic_score"]) for item in reference)
        current_positive_rate = self._ratio(
            sum(1 for item in current if item["positive_label"]),
            len(current),
        )
        reference_positive_rate = self._ratio(
            sum(1 for item in reference if item["positive_label"]),
            len(reference),
        )
        return {
            "comparison": "recent_half_vs_older_half",
            "current_window": {
                "label_count": len(current),
                "mean_topic_score": current_score,
                "positive_label_rate": current_positive_rate,
            },
            "reference_window": {
                "label_count": len(reference),
                "mean_topic_score": reference_score,
                "positive_label_rate": reference_positive_rate,
            },
            "mean_topic_score_delta": round(current_score - reference_score, 4),
            "positive_label_rate_delta": round(current_positive_rate - reference_positive_rate, 4),
        }

    def _maintenance_flags(
        self,
        examples: list[dict[str, object]],
        calibration: dict[str, object],
        window_drift: dict[str, object],
    ) -> list[str]:
        if len(examples) < self.minimum_examples:
            return ["insufficient_recent_labels"]
        flags: list[str] = []
        confusion = calibration.get("confusion") if isinstance(calibration, dict) else {}
        if isinstance(confusion, dict) and int(confusion.get("false_positive") or 0) > int(confusion.get("true_positive") or 0):
            flags.append("false_positive_pressure")
        if abs(float(window_drift["mean_topic_score_delta"])) >= 20:
            flags.append("mean_score_shift")
        if abs(float(window_drift["positive_label_rate_delta"])) >= 0.25:
            flags.append("label_mix_shift")
        return flags

    def _maintenance_recommended_action(
        self,
        flags: list[str],
        *,
        labels_since_active: int,
        example_count: int,
    ) -> dict[str, object]:
        if "insufficient_recent_labels" in flags:
            return {
                "action": "none",
                "reason": "insufficient_recent_labels",
                "auto_activate": False,
            }
        if flags and labels_since_active >= self.minimum_examples:
            return {
                "action": "create_learning_run_manual_review",
                "reason": "drift_flags_with_new_labels",
                "auto_activate": False,
            }
        if flags:
            return {
                "action": "review_drift_profile",
                "reason": "drift_flags_without_enough_new_labels",
                "auto_activate": False,
            }
        if example_count >= self.minimum_examples and labels_since_active >= self.minimum_examples:
            return {
                "action": "recompute_branch_yield",
                "reason": "new_labels_without_calibration_drift",
                "auto_activate": False,
            }
        return {
            "action": "none",
            "reason": "no_maintenance_needed",
            "auto_activate": False,
        }

    def _serialize_training_example(
        self,
        label: TopicPageLabelRecord,
        url: Url,
        state: TopicFrontierState | None,
        *,
        scorer_version: str,
    ) -> dict[str, object]:
        label_value = label.label.value if isinstance(label.label, TopicPageLabel) else str(label.label)
        score_breakdown = state.score_breakdown_json if state and isinstance(state.score_breakdown_json, dict) else {}
        features = {
            "topic_hit_score": int(state.topic_score or 0) if state else 0,
            "topic_uncertainty_score": int(state.uncertainty_score or 0) if state else 100,
            "priority_score": int(state.priority_score or 0) if state else 0,
            "crawl_status": state.crawl_status if state else None,
            "score_breakdown": score_breakdown,
            "scorer_version": score_breakdown.get("scorer_version", scorer_version),
        }
        metadata = getattr(state, "metadata_json", None)
        feature_log = metadata.get("topic_feature_log") if isinstance(metadata, dict) else None
        if isinstance(feature_log, dict):
            features["feature_log"] = feature_log
        return {
            "url_id": label.url_id,
            "url": url.original_url,
            "label": label_value,
            "reviewer": label.reviewer,
            "evidence": label.evidence_json or {},
            "features": features,
        }

    def _training_snapshot(
        self,
        examples: list[dict[str, object]],
        *,
        limit: int,
        scorer_version: str,
    ) -> dict[str, object]:
        label_counts = Counter(str(example["label"]) for example in examples)
        return {
            "limit": limit,
            "scorer_version": scorer_version,
            "example_count": len(examples),
            "label_counts": dict(sorted(label_counts.items())),
            "examples": examples,
        }

    def _candidate_parameters(
        self,
        examples: list[dict[str, object]],
        *,
        base_scorer_version: str,
        base_parameters,
    ) -> dict[str, object]:
        parameters = scorer_parameters_to_json(base_parameters)
        parameters["version"] = base_scorer_version
        thresholds = dict(parameters["thresholds"])
        strong_scores = [self._topic_score(example) for example in examples if example["label"] == TopicPageLabel.STRONG.value]
        weak_scores = [self._topic_score(example) for example in examples if example["label"] == TopicPageLabel.WEAK.value]

        if strong_scores:
            thresholds["strong"] = max(40, min(int(thresholds["strong"]), min(strong_scores)))
        if weak_scores:
            thresholds["weak"] = max(20, min(int(thresholds["weak"]), min(weak_scores)))

        parameters["thresholds"] = thresholds
        return parameters

    def _evaluation_report(
        self,
        examples: list[dict[str, object]],
        *,
        base_parameters,
        candidate_parameters: dict[str, object],
        candidate_version: str,
        base_scorer_version: str,
    ) -> dict[str, object]:
        thresholds = candidate_parameters["thresholds"]
        baseline_thresholds = base_parameters.thresholds
        baseline_weak_threshold = int(baseline_thresholds["weak"])
        candidate_weak_threshold = int(thresholds["weak"])
        candidate_strong_threshold = int(thresholds["strong"])
        label_counts = Counter(str(example["label"]) for example in examples)
        irrelevant_examples = [example for example in examples if example["label"] == TopicPageLabel.IRRELEVANT.value]
        positive_examples = [
            example
            for example in examples
            if example["label"] in {TopicPageLabel.STRONG.value, TopicPageLabel.WEAK.value}
        ]
        strong_examples = [example for example in examples if example["label"] == TopicPageLabel.STRONG.value]
        positive_passes = [
            example
            for example in positive_examples
            if self._topic_score(example) >= candidate_weak_threshold
        ]
        strong_false_negatives = [
            example
            for example in strong_examples
            if self._topic_score(example) < candidate_strong_threshold
        ]
        baseline_false_positives = [
            example for example in irrelevant_examples if self._topic_score(example) >= baseline_weak_threshold
        ]
        candidate_false_positives = [
            example for example in irrelevant_examples if self._topic_score(example) >= candidate_weak_threshold
        ]
        feature_log_summary = self._feature_log_summary(examples)
        averages = {
            label: self._average(self._topic_score(example) for example in examples if example["label"] == label)
            for label in sorted(label_counts)
        }
        parameter_drift = self._parameter_drift_report(
            base_thresholds=baseline_thresholds,
            candidate_thresholds=thresholds,
            base_weights=base_parameters.weights,
            candidate_weights=candidate_parameters["weights"],
        )
        training_validation_split = self._training_validation_split_report(
            examples,
            baseline_weak_threshold=baseline_weak_threshold,
            candidate_weak_threshold=candidate_weak_threshold,
            candidate_strong_threshold=candidate_strong_threshold,
        )
        return {
            "candidate_scorer_version": candidate_version,
            "base_scorer_version": base_scorer_version,
            "example_count": len(examples),
            "label_counts": dict(sorted(label_counts.items())),
            "irrelevant_example_count": len(irrelevant_examples),
            "positive_example_count": len(positive_examples),
            "positive_pass_count": len(positive_passes),
            "strong_false_negative_count": len(strong_false_negatives),
            "average_topic_hit_score_by_label": averages,
            "baseline_false_positive_count": len(baseline_false_positives),
            "candidate_false_positive_count": len(candidate_false_positives),
            "false_positive_count": len(candidate_false_positives),
            "false_positive_regression": len(candidate_false_positives) > len(baseline_false_positives),
            "feature_log_coverage_count": feature_log_summary["feature_log_coverage_count"],
            "feature_log_coverage_rate": feature_log_summary["feature_log_coverage_rate"],
            "matched_signal_counts": feature_log_summary["matched_signal_counts"],
            "trap_feature_count": feature_log_summary["trap_feature_count"],
            "parameter_drift": parameter_drift,
            "training_validation_split": training_validation_split,
            "thresholds": dict(thresholds),
            "weights": dict(candidate_parameters["weights"]),
        }

    def _training_validation_split_report(
        self,
        examples: list[dict[str, object]],
        *,
        baseline_weak_threshold: int,
        candidate_weak_threshold: int,
        candidate_strong_threshold: int,
    ) -> dict[str, object]:
        train_examples, validation_examples = self._split_examples_by_validation_bucket(examples)
        return {
            "profile": "topic-learning-deterministic-holdout-v1",
            "split_key": "url_id_modulo_5",
            "validation_bucket_count": 1,
            "validation_bucket_values": [0],
            "train_example_count": len(train_examples),
            "validation_example_count": len(validation_examples),
            "train_label_counts": self._label_counts(train_examples),
            "validation_label_counts": self._label_counts(validation_examples),
            "validation_metrics": self._evaluation_metrics_for_examples(
                validation_examples,
                baseline_weak_threshold=baseline_weak_threshold,
                candidate_weak_threshold=candidate_weak_threshold,
                candidate_strong_threshold=candidate_strong_threshold,
            ),
            "limitations": [
                "deterministic_url_id_holdout_only",
                "not_time_based_backtest",
                "not_online_ab_test",
            ],
        }

    def _split_examples_by_validation_bucket(
        self,
        examples: list[dict[str, object]],
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
        train_examples: list[dict[str, object]] = []
        validation_examples: list[dict[str, object]] = []
        for example in examples:
            url_id = self._example_url_id(example)
            if url_id is not None and url_id % 5 == 0:
                validation_examples.append(example)
            else:
                train_examples.append(example)
        return train_examples, validation_examples

    def _example_url_id(self, example: dict[str, object]) -> int | None:
        try:
            url_id = int(example.get("url_id") or 0)
        except (TypeError, ValueError):
            return None
        return url_id if url_id > 0 else None

    def _label_counts(self, examples: list[dict[str, object]]) -> dict[str, int]:
        label_counts = Counter(str(example["label"]) for example in examples)
        return dict(sorted(label_counts.items()))

    def _evaluation_metrics_for_examples(
        self,
        examples: list[dict[str, object]],
        *,
        baseline_weak_threshold: int,
        candidate_weak_threshold: int,
        candidate_strong_threshold: int,
    ) -> dict[str, object]:
        irrelevant_examples = [example for example in examples if example["label"] == TopicPageLabel.IRRELEVANT.value]
        positive_examples = [
            example
            for example in examples
            if example["label"] in {TopicPageLabel.STRONG.value, TopicPageLabel.WEAK.value}
        ]
        strong_examples = [example for example in examples if example["label"] == TopicPageLabel.STRONG.value]
        positive_passes = [
            example
            for example in positive_examples
            if self._topic_score(example) >= candidate_weak_threshold
        ]
        strong_false_negatives = [
            example
            for example in strong_examples
            if self._topic_score(example) < candidate_strong_threshold
        ]
        baseline_false_positives = [
            example for example in irrelevant_examples if self._topic_score(example) >= baseline_weak_threshold
        ]
        candidate_false_positives = [
            example for example in irrelevant_examples if self._topic_score(example) >= candidate_weak_threshold
        ]
        return {
            "example_count": len(examples),
            "irrelevant_example_count": len(irrelevant_examples),
            "positive_example_count": len(positive_examples),
            "positive_pass_count": len(positive_passes),
            "strong_false_negative_count": len(strong_false_negatives),
            "baseline_false_positive_count": len(baseline_false_positives),
            "candidate_false_positive_count": len(candidate_false_positives),
            "false_positive_count": len(candidate_false_positives),
            "false_positive_regression": len(candidate_false_positives) > len(baseline_false_positives),
        }

    def _feature_log_summary(self, examples: list[dict[str, object]]) -> dict[str, object]:
        feature_log_coverage_count = 0
        matched_signal_counts: dict[str, int] = {}
        trap_feature_count = 0
        for example in examples:
            features = example.get("features")
            if not isinstance(features, dict):
                continue
            feature_log = features.get("feature_log")
            if not isinstance(feature_log, dict):
                continue
            feature_log_coverage_count += 1
            if bool(feature_log.get("looks_like_trap")):
                trap_feature_count += 1
            matched_signals = feature_log.get("matched_signals")
            if isinstance(matched_signals, list):
                for signal in matched_signals:
                    if isinstance(signal, str) and signal:
                        matched_signal_counts[signal] = matched_signal_counts.get(signal, 0) + 1

        return {
            "feature_log_coverage_count": feature_log_coverage_count,
            "feature_log_coverage_rate": round(feature_log_coverage_count / len(examples), 2) if examples else 0.0,
            "matched_signal_counts": dict(sorted(matched_signal_counts.items())),
            "trap_feature_count": trap_feature_count,
        }

    def _activation_decision(
        self,
        evaluation_report: dict[str, object],
        *,
        auto_activate: bool,
    ) -> dict[str, object]:
        example_count = int(evaluation_report["example_count"])
        if example_count < self.minimum_examples:
            return {
                "activated": False,
                "reason": "too_few_examples",
                "minimum_examples": self.minimum_examples,
                "example_count": example_count,
            }
        if not auto_activate:
            return {
                "activated": False,
                "reason": "auto_activation_disabled",
                "minimum_examples": self.minimum_examples,
                "example_count": example_count,
            }
        if int(evaluation_report.get("irrelevant_example_count") or 0) == 0:
            return {
                "activated": False,
                "reason": "missing_irrelevant_examples",
                "minimum_examples": self.minimum_examples,
                "example_count": example_count,
            }
        if int(evaluation_report.get("positive_example_count") or 0) == 0:
            return {
                "activated": False,
                "reason": "missing_positive_examples",
                "minimum_examples": self.minimum_examples,
                "example_count": example_count,
            }
        if int(evaluation_report.get("positive_pass_count") or 0) == 0:
            return {
                "activated": False,
                "reason": "missing_positive_signal",
                "minimum_examples": self.minimum_examples,
                "example_count": example_count,
            }
        if evaluation_report["false_positive_regression"]:
            return {
                "activated": False,
                "reason": "false_positive_regression",
                "minimum_examples": self.minimum_examples,
                "example_count": example_count,
            }
        parameter_drift = evaluation_report.get("parameter_drift")
        if isinstance(parameter_drift, dict) and self._parameter_drift_too_large(parameter_drift):
            return {
                "activated": False,
                "reason": "parameter_drift_too_large",
                "minimum_examples": self.minimum_examples,
                "example_count": example_count,
                "parameter_drift": parameter_drift,
            }
        return {
            "activated": True,
            "reason": "thresholds_passed",
            "minimum_examples": self.minimum_examples,
            "example_count": example_count,
        }

    def _parameter_drift_report(
        self,
        *,
        base_thresholds: dict[str, int],
        candidate_thresholds: dict[str, object],
        base_weights: dict[str, int],
        candidate_weights: dict[str, object],
    ) -> dict[str, object]:
        threshold_deltas = self._parameter_deltas(base_thresholds, candidate_thresholds)
        weight_deltas = self._parameter_deltas(base_weights, candidate_weights)
        return {
            "threshold_deltas": threshold_deltas,
            "weight_deltas": weight_deltas,
            "max_threshold_delta": max(threshold_deltas.values(), default=0),
            "max_weight_delta": max(weight_deltas.values(), default=0),
            "threshold_delta_limit": self.threshold_delta_limit,
            "weight_delta_limit": self.weight_delta_limit,
        }

    def _parameter_deltas(self, base_values: dict[str, int], candidate_values: dict[str, object]) -> dict[str, int]:
        keys = sorted(set(base_values) | set(candidate_values))
        return {
            key: abs(int(candidate_values.get(key, base_values.get(key, 0))) - int(base_values.get(key, 0)))
            for key in keys
        }

    def _parameter_drift_too_large(self, parameter_drift: dict[str, object]) -> bool:
        max_threshold_delta = int(parameter_drift.get("max_threshold_delta") or 0)
        max_weight_delta = int(parameter_drift.get("max_weight_delta") or 0)
        threshold_limit = int(parameter_drift.get("threshold_delta_limit") or self.threshold_delta_limit)
        weight_limit = int(parameter_drift.get("weight_delta_limit") or self.weight_delta_limit)
        return max_threshold_delta > threshold_limit or max_weight_delta > weight_limit

    def _candidate_version(self, base_scorer_version: str, run_id: int | None) -> str:
        suffix = run_id if run_id is not None else int(datetime.now(UTC).timestamp())
        if base_scorer_version.startswith("topic-link-rule-v"):
            return f"{base_scorer_version}-learned-{suffix}"
        return f"topic-link-rule-v1-learned-{suffix}"

    def _deactivate_active_scorers(self, db: Session, *, scorer_kind: str) -> None:
        rows = (
            db.query(TopicScorerVersion)
            .filter(
                TopicScorerVersion.scorer_kind == scorer_kind,
                TopicScorerVersion.status == "active",
            )
            .all()
        )
        for row in rows:
            row.status = "inactive"

    def _event(
        self,
        event_type: str,
        *,
        scorer_version: str,
        effective_at: datetime,
        before_json: dict[str, object] | None = None,
        after_json: dict[str, object] | None = None,
        evidence_json: dict[str, object] | None = None,
    ) -> FrontierLearningEvent:
        return FrontierLearningEvent(
            event_type=event_type,
            source="evaluation",
            reviewed=False,
            scorer_version=scorer_version,
            effective_at=effective_at,
            before_json=before_json,
            after_json=after_json,
            evidence_json=evidence_json,
        )

    def _serialize_learning_run(self, run: TopicLearningRun) -> dict[str, object]:
        return {
            "id": run.id,
            "status": run.status,
            "base_scorer_version": run.base_scorer_version,
            "candidate_scorer_version": run.candidate_scorer_version,
            "training_snapshot": run.training_snapshot_json or {},
            "evaluation_report": run.evaluation_report_json or {},
            "auto_activation_decision": run.auto_activation_decision_json or {},
            "created_event_id": run.created_event_id,
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            "error": run.error_json,
        }

    def _serialize_scorer_version(self, scorer: TopicScorerVersion) -> dict[str, object]:
        evaluation_report = scorer.evaluation_report_json or {}
        return {
            "id": scorer.id,
            "version": scorer.version,
            "status": scorer.status,
            "base_version": scorer.base_version,
            "scorer_kind": scorer.scorer_kind,
            "weights": scorer.weights_json,
            "thresholds": scorer.thresholds_json,
            "evaluation_report": evaluation_report,
            "model_ops_summary": self._model_ops_summary(scorer, evaluation_report),
            "created_by_event_id": scorer.created_by_event_id,
            "activated_at": scorer.activated_at.isoformat() if scorer.activated_at else None,
            "metadata": scorer.metadata_json or {},
        }

    def _scorer_promotion_candidate_profile(
        self,
        scorer: TopicScorerVersion,
        *,
        branch_metrics: list[BranchYieldMetric],
    ) -> dict[str, object]:
        evaluation_report = scorer.evaluation_report_json if isinstance(scorer.evaluation_report_json, dict) else {}
        activation_decision = evaluation_report.get("activation_decision")
        if not isinstance(activation_decision, dict):
            activation_decision = {}
        parameter_drift = evaluation_report.get("parameter_drift")
        parameter_drift_too_large = (
            bool(parameter_drift.get("too_large"))
            if isinstance(parameter_drift, dict) and "too_large" in parameter_drift
            else isinstance(parameter_drift, dict) and self._parameter_drift_too_large(parameter_drift)
        )
        false_positive_regression = bool(evaluation_report.get("false_positive_regression"))
        false_positive_count = int(
            evaluation_report.get("candidate_false_positive_count")
            or evaluation_report.get("false_positive_count")
            or 0
        )
        branch_selected_count = sum(max(int(getattr(metric, "selected_count", 0) or 0), 0) for metric in branch_metrics)
        positive_branch_metric_count = 0
        low_yield_branch_metric_count = 0
        yield_scores: list[int] = []
        for metric in branch_metrics:
            yield_score = int(getattr(metric, "yield_score", 0) or 0)
            yield_scores.append(yield_score)
            positive_count = int(getattr(metric, "strong_label_count", 0) or 0) + int(
                getattr(metric, "weak_label_count", 0) or 0
            )
            irrelevant_count = int(getattr(metric, "irrelevant_label_count", 0) or 0)
            if positive_count > irrelevant_count:
                positive_branch_metric_count += 1
            if int(getattr(metric, "selected_count", 0) or 0) > 0 and yield_score < 20:
                low_yield_branch_metric_count += 1
        risk_flags: list[str] = []
        if false_positive_regression:
            risk_flags.append("false_positive_regression")
        if parameter_drift_too_large:
            risk_flags.append("parameter_drift_too_large")
        if low_yield_branch_metric_count:
            risk_flags.append("low_branch_yield")
        if not branch_metrics:
            risk_flags.append("missing_branch_yield")
        if false_positive_regression or parameter_drift_too_large or low_yield_branch_metric_count:
            promotion_status = "blocked"
        elif not branch_metrics:
            promotion_status = "needs_branch_yield_review"
        else:
            promotion_status = "review_candidate"
        return {
            "scorer_version": scorer.version,
            "status": scorer.status,
            "base_version": scorer.base_version,
            "activation_decision": {
                "activated": bool(activation_decision.get("activated")),
                "reason": activation_decision.get("reason"),
                "example_count": activation_decision.get("example_count"),
            },
            "promotion_status": promotion_status,
            "risk_flags": risk_flags,
            "example_count": int(evaluation_report.get("example_count") or 0),
            "false_positive_count": false_positive_count,
            "false_positive_regression": false_positive_regression,
            "parameter_drift_too_large": parameter_drift_too_large,
            "branch_metric_count": len(branch_metrics),
            "branch_selected_count": branch_selected_count,
            "positive_branch_metric_count": positive_branch_metric_count,
            "low_yield_branch_metric_count": low_yield_branch_metric_count,
            "average_yield_score": round(sum(yield_scores) / len(yield_scores), 2) if yield_scores else 0.0,
        }

    def _promotion_status_sort_key(self, promotion_status: str) -> int:
        return {
            "review_candidate": 0,
            "needs_branch_yield_review": 1,
            "blocked": 2,
        }.get(promotion_status, 99)

    def _frontier_selection_mode(self, *, topic_score: int, uncertainty_score: int) -> str:
        if uncertainty_score >= 70:
            return "uncertainty_exploration"
        if topic_score < 40:
            return "low_score_exploration"
        return "exploitation"

    def _uncertainty_bucket(self, uncertainty_score: int) -> str:
        if uncertainty_score < 25:
            return "0-24"
        if uncertainty_score < 50:
            return "25-49"
        if uncertainty_score < 75:
            return "50-74"
        return "75-100"

    def _audit_int_value(self, audit: object, keys: tuple[str, ...]) -> int | None:
        for payload in (
            getattr(audit, "decision_json", None),
            getattr(audit, "result_json", None),
            getattr(audit, "counts_json", None),
        ):
            value = self._nested_payload_value(payload, keys)
            if isinstance(value, bool):
                continue
            if isinstance(value, (int, float)):
                return int(value)
        return None

    def _audit_strategy_version(self, audit: object) -> str | None:
        for payload in (getattr(audit, "decision_json", None), getattr(audit, "result_json", None)):
            value = self._nested_payload_value(payload, ("strategy_version", "version"))
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    def _audit_has_logged_feedback_fields(self, audit: object) -> bool:
        for payload in (getattr(audit, "decision_json", None), getattr(audit, "result_json", None)):
            if not isinstance(payload, dict):
                continue
            if payload.get("action_probability") is not None or payload.get("selection_probability") is not None:
                return True
            if isinstance(payload.get("logged_bandit_feedback"), dict):
                return True
        return False

    def _audit_has_ranking_event(self, audit: object) -> bool:
        if self._safe_int_id(getattr(audit, "selected_url_id", None)) is not None:
            return True
        if str(getattr(audit, "status", "") or "").strip().lower() == "selected":
            return True
        if str(getattr(audit, "selected_status", "") or "").strip():
            return True
        return any(
            self._audit_int_value(audit, keys) is not None
            for keys in (
                ("selected_topic_score", "topic_score", "topic_hit_score"),
                ("selected_uncertainty_score", "uncertainty_score", "topic_uncertainty_score"),
                ("selected_priority", "priority_score"),
            )
        )

    def _frontier_attempt_has_terminal_status(self, attempt: FrontierAttempt) -> bool:
        return str(getattr(attempt, "status", "") or "").strip().lower() in {
            "captured",
            "failed",
            "trial_captured",
            "trial_failed",
            "blocked",
            "blocked_trial_quota",
            "expired",
            "completed",
        }

    def _frontier_attempt_has_result_event(self, attempt: FrontierAttempt) -> bool:
        result = getattr(attempt, "result_json", None)
        if isinstance(result, dict) and bool(result):
            return True
        return self._frontier_attempt_has_terminal_status(attempt)

    def _branch_yield_metric_has_reward_signal(self, metric: BranchYieldMetric) -> bool:
        return any(
            int(getattr(metric, field_name, 0) or 0) > 0
            for field_name in (
                "selected_count",
                "success_count",
                "failure_count",
                "strong_label_count",
                "weak_label_count",
                "irrelevant_label_count",
            )
        )

    def _latest_frontier_attempts_by_url_id(self, attempts: list[FrontierAttempt]) -> dict[int, FrontierAttempt]:
        attempts_by_url_id: dict[int, FrontierAttempt] = {}
        for attempt in attempts:
            url_id = self._safe_int_id(getattr(attempt, "url_id", None))
            if url_id is None or url_id in attempts_by_url_id:
                continue
            attempts_by_url_id[url_id] = attempt
        return attempts_by_url_id

    def _latest_topic_labels_by_url_id(self, labels: list[TopicPageLabelRecord]) -> dict[int, TopicPageLabelRecord]:
        labels_by_url_id: dict[int, TopicPageLabelRecord] = {}
        for label in labels:
            url_id = self._safe_int_id(getattr(label, "url_id", None))
            if url_id is None or url_id in labels_by_url_id:
                continue
            labels_by_url_id[url_id] = label
        return labels_by_url_id

    def _frontier_decision_day(self, audit: object) -> str | None:
        created_at = self._as_utc_datetime(getattr(audit, "created_at", None))
        if created_at is None:
            return None
        return created_at.date().isoformat()

    def _frontier_reward_join_row(
        self,
        audit: object,
        attempt: FrontierAttempt | None,
        label: TopicPageLabelRecord | None,
    ) -> dict[str, object]:
        selected_url_id = self._safe_int_id(getattr(audit, "selected_url_id", None)) or 0
        label_bucket = self._topic_label_reward_bucket(label)
        capture_bucket = self._attempt_capture_success_bucket(attempt)
        saved_bucket = self._attempt_saved_information_bucket(attempt)
        reward_bucket = self._frontier_reward_bucket(
            topic_label_bucket=label_bucket,
            capture_success_bucket=capture_bucket,
            saved_information_bucket=saved_bucket,
        )
        return {
            "profile": "feast-inspired-frontier-compact-reward-row-v1",
            "decision_id": self._safe_int_id(getattr(audit, "id", None)) or 0,
            "selected_url_id": selected_url_id,
            "attempt_id": self._safe_int_id(getattr(attempt, "id", None)) if attempt is not None else None,
            "topic_label_id": self._safe_int_id(getattr(label, "id", None)) if label is not None else None,
            "logged_feedback_ready": self._audit_has_logged_feedback_fields(audit),
            "behavior_policy_id": self._audit_behavior_policy_id(audit),
            "action_probability_present": self._audit_has_logged_feedback_fields(audit),
            "topic_label_bucket": label_bucket,
            "capture_success_bucket": capture_bucket,
            "saved_information_bucket": saved_bucket,
            "reward_bucket": reward_bucket,
            "reward_observed": reward_bucket != "reward_missing",
            "raw_url_persisted": False,
            "raw_page_text_persisted": False,
        }

    def _frontier_candidate_action_row(
        self,
        audit: object,
        item: dict[str, object],
        *,
        rank: int,
        selected_url_id: int | None,
        selected: bool,
        candidate_set_hash_prefix: str | None,
    ) -> dict[str, object]:
        topic_score = self._safe_non_negative_int(item.get("topic_hit_score"))
        uncertainty_score = self._safe_non_negative_int(item.get("topic_uncertainty_score"))
        return {
            "profile": "open-bandit-metarank-inspired-frontier-compact-candidate-action-row-v1",
            "decision_id": self._safe_int_id(getattr(audit, "id", None)) or 0,
            "selected_url_id": selected_url_id,
            "candidate_url_id": self._safe_int_id(item.get("url_id")) or 0,
            "candidate_frontier_id": self._safe_int_id(item.get("frontier_id")),
            "candidate_rank": rank,
            "candidate_status": self._candidate_action_status_bucket(item.get("status")),
            "selected": selected,
            "candidate_set_hash_prefix": candidate_set_hash_prefix,
            "behavior_policy_id": self._audit_behavior_policy_id(audit),
            "action_probability_present": self._audit_has_logged_feedback_fields(audit),
            "topic_score_bucket": _active_learning_topic_bucket(topic_score),
            "uncertainty_bucket": self._uncertainty_bucket(uncertainty_score),
            "suggested_priority_bucket": self._candidate_action_priority_bucket(item.get("suggested_priority")),
            "suppression_bucket": "suppressed" if item.get("suppression_hint") is not None else "not_suppressed",
            "raw_url_persisted": False,
            "raw_page_text_persisted": False,
            "raw_branch_scope_key_persisted": False,
        }

    def _audit_candidate_snapshot(self, audit: object) -> dict[str, object] | None:
        for payload in (getattr(audit, "decision_json", None), getattr(audit, "result_json", None)):
            if not isinstance(payload, dict):
                continue
            snapshot = payload.get("candidate_snapshot")
            if isinstance(snapshot, dict):
                return snapshot
        return None

    def _audit_candidate_set_hash_prefix(self, audit: object) -> str | None:
        for payload in (getattr(audit, "decision_json", None), getattr(audit, "result_json", None)):
            if not isinstance(payload, dict):
                continue
            logged_feedback = payload.get("logged_bandit_feedback")
            if isinstance(logged_feedback, dict):
                value = logged_feedback.get("candidate_set_hash_prefix")
                if isinstance(value, str) and value.strip():
                    return value.strip()
            value = payload.get("candidate_set_hash_prefix")
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    def _candidate_action_status_bucket(self, value: object) -> str:
        status = str(value or "").strip().lower()
        if status in {"queued", "retry", "revisit"}:
            return "candidate_selectable"
        if status in {"blocked", "suppressed"}:
            return "candidate_blocked"
        if status in {"captured", "failed", "retired"}:
            return "candidate_terminal"
        return "candidate_unknown"

    def _candidate_action_priority_bucket(self, value: object) -> str:
        if isinstance(value, bool) or value is None:
            return "priority_missing"
        try:
            priority = int(value)
        except (TypeError, ValueError):
            return "priority_missing"
        if priority < 20:
            return "0-19"
        if priority < 50:
            return "20-49"
        if priority < 80:
            return "50-79"
        return "80-plus"

    def _topic_label_reward_bucket(self, label: TopicPageLabelRecord | None) -> str:
        if label is None:
            return "label_missing"
        label_value = self._label_value(getattr(label, "label", None)).strip().lower()
        if label_value == TopicPageLabel.STRONG.value:
            return "topic_strong"
        if label_value == TopicPageLabel.WEAK.value:
            return "topic_weak"
        if label_value == TopicPageLabel.IRRELEVANT.value:
            return "topic_irrelevant"
        return "label_unknown"

    def _attempt_capture_success_bucket(self, attempt: FrontierAttempt | None) -> str:
        if attempt is None:
            return "attempt_missing"
        status = str(getattr(attempt, "status", "") or "").strip().lower()
        if status in {"captured", "trial_captured", "completed"}:
            return "capture_success"
        if status in {"failed", "trial_failed", "blocked", "blocked_trial_quota", "expired"}:
            return "capture_unsuccessful"
        if self._frontier_attempt_has_result_event(attempt):
            return "capture_result_observed"
        return "capture_unknown"

    def _attempt_saved_information_bucket(self, attempt: FrontierAttempt | None) -> str:
        if attempt is None:
            return "saved_information_missing"
        result = getattr(attempt, "result_json", None)
        summary = result.get("saved_information_summary") if isinstance(result, dict) else None
        if not isinstance(summary, dict):
            return "saved_information_missing"
        saved_records = self._safe_non_negative_int(summary.get("saved_record_count"))
        structured_fields = self._safe_non_negative_int(summary.get("structured_field_count"))
        if saved_records > 0 or structured_fields > 0:
            return "saved_information_present"
        return "saved_information_empty"

    def _frontier_reward_bucket(
        self,
        *,
        topic_label_bucket: str,
        capture_success_bucket: str,
        saved_information_bucket: str,
    ) -> str:
        if topic_label_bucket in {"topic_strong", "topic_weak"}:
            return "positive_topic_reward"
        if topic_label_bucket == "topic_irrelevant":
            return "negative_topic_reward"
        if saved_information_bucket == "saved_information_present":
            return "positive_saved_information_reward"
        if capture_success_bucket == "capture_success":
            return "capture_only_reward"
        if capture_success_bucket == "capture_unsuccessful":
            return "negative_capture_reward"
        return "reward_missing"

    def _frontier_branch_reward_summary(self, metrics: list[BranchYieldMetric]) -> dict[str, object]:
        yield_scores = [int(getattr(metric, "yield_score", 0) or 0) for metric in metrics]
        return {
            "metric_count": len(metrics),
            "selected_count": sum(max(0, int(getattr(metric, "selected_count", 0) or 0)) for metric in metrics),
            "positive_metric_count": sum(1 for score in yield_scores if score >= 50),
            "low_yield_metric_count": sum(1 for score in yield_scores if score < 30),
            "average_yield_score": round(sum(yield_scores) / len(yield_scores), 2) if yield_scores else 0.0,
        }

    def _audit_behavior_policy_id(self, audit: object) -> str | None:
        for payload in (getattr(audit, "decision_json", None), getattr(audit, "result_json", None)):
            if not isinstance(payload, dict):
                continue
            value = payload.get("behavior_policy_id")
            if isinstance(value, str) and value.strip():
                return value.strip()
            logged_feedback = payload.get("logged_bandit_feedback")
            if isinstance(logged_feedback, dict):
                nested_value = logged_feedback.get("behavior_policy_id")
                if isinstance(nested_value, str) and nested_value.strip():
                    return nested_value.strip()
        return self._audit_strategy_version(audit)

    def _safe_non_negative_int(self, value: object) -> int:
        if isinstance(value, bool) or value is None:
            return 0
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return 0

    def _safe_int_id(self, value: object) -> int | None:
        if isinstance(value, bool) or value is None:
            return None
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return None
        return parsed if parsed > 0 else None

    def _nested_payload_value(self, payload: object, keys: tuple[str, ...]) -> object | None:
        if not isinstance(payload, dict):
            return None
        for key in keys:
            if key in payload:
                return payload[key]
        for nested_key in ("selected", "candidate", "selected_item", "strategy", "ranking", "frontier"):
            nested = payload.get(nested_key)
            if isinstance(nested, dict):
                for key in keys:
                    if key in nested:
                        return nested[key]
        return None

    def _branch_yield_exploration_summary(self, metrics: list[BranchYieldMetric]) -> dict[str, object]:
        selected_count = 0
        low_yield_metric_count = 0
        positive_metric_count = 0
        yield_scores: list[int] = []
        for metric in metrics:
            metric_selected_count = max(int(getattr(metric, "selected_count", 0) or 0), 0)
            selected_count += metric_selected_count
            yield_score = int(getattr(metric, "yield_score", 0) or 0)
            yield_scores.append(yield_score)
            positive_count = int(getattr(metric, "strong_label_count", 0) or 0) + int(
                getattr(metric, "weak_label_count", 0) or 0
            )
            irrelevant_count = int(getattr(metric, "irrelevant_label_count", 0) or 0)
            if positive_count > irrelevant_count:
                positive_metric_count += 1
            if metric_selected_count > 0 and yield_score < 20:
                low_yield_metric_count += 1
        return {
            "metric_count": len(metrics),
            "selected_count": selected_count,
            "positive_metric_count": positive_metric_count,
            "low_yield_metric_count": low_yield_metric_count,
            "average_yield_score": round(sum(yield_scores) / len(yield_scores), 2) if yield_scores else 0.0,
        }

    def _exploration_policy_adjustment(
        self,
        *,
        exploration_rate: float,
        target_exploration_rate: float,
        branch_summary: dict[str, object],
    ) -> dict[str, object]:
        low_yield_metric_count = int(branch_summary.get("low_yield_metric_count") or 0)
        if exploration_rate < target_exploration_rate:
            status = "increase_exploration"
            recommended_rate = target_exploration_rate
        elif exploration_rate > min(target_exploration_rate * 2, 1.0):
            status = "reduce_exploration"
            recommended_rate = target_exploration_rate
        elif low_yield_metric_count:
            status = "hold_and_review_low_yield_branches"
            recommended_rate = exploration_rate
        else:
            status = "within_target"
            recommended_rate = exploration_rate
        return {
            "status": status,
            "recommended_exploration_rate": round(recommended_rate, 4),
            "reason": status,
        }

    def _model_ops_summary(
        self,
        scorer: TopicScorerVersion,
        evaluation_report: dict[str, object],
    ) -> dict[str, object]:
        activation = evaluation_report.get("activation_decision")
        if not isinstance(activation, dict):
            activation = scorer.auto_activation_decision_json or {}

        parameter_drift = evaluation_report.get("parameter_drift")
        if isinstance(parameter_drift, dict):
            parameter_drift_summary = {
                "max_threshold_delta": parameter_drift.get("max_threshold_delta"),
                "max_weight_delta": parameter_drift.get("max_weight_delta"),
                "too_large": bool(parameter_drift.get("too_large")),
            }
        else:
            parameter_drift_summary = {}

        feature_log_coverage_rate = float(evaluation_report.get("feature_log_coverage_rate") or 0.0)
        summary = {
            "status": scorer.status,
            "base_version": scorer.base_version,
            "example_count": int(evaluation_report.get("example_count") or 0),
            "activation": {
                "activated": bool(activation.get("activated")),
                "reason": activation.get("reason"),
            },
            "false_positive_regression": bool(evaluation_report.get("false_positive_regression")),
            "feature_log_coverage_rate": feature_log_coverage_rate,
            "feature_log_coverage_status": self._feature_log_coverage_status(feature_log_coverage_rate),
            "trap_feature_count": int(evaluation_report.get("trap_feature_count") or 0),
            "parameter_drift": parameter_drift_summary,
        }
        validation_holdout = self._validation_holdout_summary(evaluation_report)
        if validation_holdout is not None:
            summary["validation_holdout"] = validation_holdout
        return summary

    def _scorer_deployment_profile_item(self, scorer: TopicScorerVersion) -> dict[str, object]:
        evaluation_report = scorer.evaluation_report_json if isinstance(scorer.evaluation_report_json, dict) else {}
        model_ops_summary = self._model_ops_summary(scorer, evaluation_report)
        activation = model_ops_summary.get("activation")
        activation_reason = activation.get("reason") if isinstance(activation, dict) else None
        validation_holdout_status = "available" if "validation_holdout" in model_ops_summary else "missing"
        deployment_status = self._scorer_deployment_status(
            str(scorer.status),
            model_ops_summary,
            activation_reason=activation_reason,
        )
        return {
            "scorer_version_id": scorer.id,
            "scorer_version": scorer.version,
            "status": scorer.status,
            "deployment_status": deployment_status,
            "base_version": scorer.base_version,
            "example_count": int(model_ops_summary.get("example_count") or 0),
            "feature_log_coverage_status": model_ops_summary.get("feature_log_coverage_status"),
            "activation_reason": activation_reason,
            "validation_holdout_status": validation_holdout_status,
            "activated_at": scorer.activated_at.isoformat() if scorer.activated_at else None,
        }

    def _scorer_deployment_status(
        self,
        status: str,
        model_ops_summary: dict[str, object],
        *,
        activation_reason: object,
    ) -> str:
        if status == "active":
            return "active"
        if bool(model_ops_summary.get("false_positive_regression")):
            return "blocked"
        parameter_drift = model_ops_summary.get("parameter_drift")
        if isinstance(parameter_drift, dict) and bool(parameter_drift.get("too_large")):
            return "blocked"
        if status in {"candidate", "rejected"}:
            return "needs_manual_review" if status == "candidate" else "blocked"
        if activation_reason in {"manual_review_required", "auto_activation_disabled"}:
            return "needs_manual_review"
        return "inactive"

    def _validation_holdout_summary(self, evaluation_report: dict[str, object]) -> dict[str, object] | None:
        split = evaluation_report.get("training_validation_split")
        if not isinstance(split, dict):
            return None
        metrics = split.get("validation_metrics")
        if not isinstance(metrics, dict):
            metrics = {}
        return {
            "profile": split.get("profile"),
            "status": "available",
            "validation_example_count": int(split.get("validation_example_count") or 0),
            "validation_label_counts": split.get("validation_label_counts") if isinstance(split.get("validation_label_counts"), dict) else {},
            "positive_pass_count": int(metrics.get("positive_pass_count") or 0),
            "false_positive_regression": bool(metrics.get("false_positive_regression")),
        }

    def _feature_log_coverage_status(self, coverage_rate: float) -> str:
        if coverage_rate >= 1:
            return "complete"
        if coverage_rate > 0:
            return "partial"
        return "missing"

    def _serialize_branch_yield_metric(self, metric: BranchYieldMetric) -> dict[str, object]:
        return {
            "id": metric.id,
            "scope_type": metric.scope_type,
            "scope_key": metric.scope_key,
            "source_url_id": metric.source_url_id,
            "host_key": metric.host_key,
            "path_signature": metric.path_signature,
            "selected_count": metric.selected_count,
            "success_count": metric.success_count,
            "failure_count": metric.failure_count,
            "strong_label_count": metric.strong_label_count,
            "weak_label_count": metric.weak_label_count,
            "irrelevant_label_count": metric.irrelevant_label_count,
            "average_topic_score": metric.average_topic_score,
            "yield_score": metric.yield_score,
            "last_observed_at": metric.last_observed_at.isoformat() if metric.last_observed_at else None,
            "scorer_version": metric.scorer_version,
            "metadata": metric.metadata_json or {},
        }

    def _topic_score(self, example: dict[str, object]) -> int:
        features = example.get("features")
        if not isinstance(features, dict):
            return 0
        return int(features.get("topic_hit_score") or 0)

    def _average(self, values: Any) -> int:
        items = list(values)
        if not items:
            return 0
        return int(round(sum(items) / len(items)))

    def _float_mean(self, values: Any) -> float:
        items = list(values)
        if not items:
            return 0.0
        return round(sum(items) / len(items), 4)

    def _ratio(self, numerator: int, denominator: int) -> float:
        if denominator <= 0:
            return 0.0
        return round(numerator / denominator, 4)

    def _as_utc_datetime(self, value: object) -> datetime | None:
        if not isinstance(value, datetime):
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    def _labels_by_url_id(
        self,
        db: Session,
        observations: list[TopicLinkObservation],
    ) -> dict[int, str]:
        target_ids = [observation.target_url_id for observation in observations if observation.target_url_id is not None]
        if not target_ids:
            return {}
        rows = (
            db.query(TopicPageLabelRecord)
            .filter(TopicPageLabelRecord.url_id.in_(target_ids))
            .order_by(TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc())
            .all()
        )
        labels = {}
        for row in rows:
            if row.url_id not in labels:
                labels[row.url_id] = self._label_value(row.label)
        return labels

    def _existing_branch_metrics(
        self,
        db: Session,
        scorer_version: str,
    ) -> dict[tuple[str, str], BranchYieldMetric]:
        rows = db.query(BranchYieldMetric).filter(BranchYieldMetric.scorer_version == scorer_version).all()
        return {(row.scope_type, row.scope_key): row for row in rows}

    def _apply_branch_metric_values(
        self,
        metric: BranchYieldMetric,
        group: dict[str, object],
        *,
        scorer_version: str,
    ) -> None:
        labels = group["labels"]
        strong_count = int(labels[TopicPageLabel.STRONG.value])
        weak_count = int(labels[TopicPageLabel.WEAK.value])
        irrelevant_count = int(labels[TopicPageLabel.IRRELEVANT.value])
        selected_count = len(group["scores"])
        success_count = strong_count + weak_count
        failure_count = irrelevant_count
        scores = group["scores"]
        average_topic_score = self._average(scores)
        if selected_count:
            raw_yield = ((strong_count * 100) + (weak_count * 50) - (irrelevant_count * 100)) / selected_count
        else:
            raw_yield = 0
        yield_score = max(-100, min(100, int(round(raw_yield))))
        metric.scope_type = str(group["scope_type"])
        metric.scope_key = str(group["scope_key"])
        metric.source_url_id = group["source_url_id"]
        metric.host_key = group["host_key"]
        metric.path_signature = group["path_signature"]
        metric.selected_count = selected_count
        metric.success_count = success_count
        metric.failure_count = failure_count
        metric.strong_label_count = strong_count
        metric.weak_label_count = weak_count
        metric.irrelevant_label_count = irrelevant_count
        metric.average_topic_score = average_topic_score
        metric.yield_score = yield_score
        metric.last_observed_at = group["last_observed_at"]
        metric.scorer_version = scorer_version
        metric.metadata_json = {"source": "topic_learning"}

    def _label_value(self, label: str | TopicPageLabel | None) -> str:
        if isinstance(label, TopicPageLabel):
            return label.value
        return str(label or "")

    def _observation_hit_score(self, observation: TopicLinkObservation) -> int:
        score = observation.score_json if isinstance(observation.score_json, dict) else {}
        return int(score.get("hit_score") or 0)

    def _observation_scorer_version(self, observation: TopicLinkObservation) -> str | None:
        score = observation.score_json if isinstance(observation.score_json, dict) else {}
        raw_version = score.get("scorer_version")
        return str(raw_version).strip() if raw_version is not None else None

    def _path_signature(self, path: str) -> str:
        normalized_path = path or "/"
        return re.sub(r"/\d+(?=/|$)", "/:id", normalized_path)


def _bounded_int(value: object, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return minimum
    return max(minimum, min(maximum, int(value)))


def _active_learning_topic_bucket(topic_score: int) -> str:
    if topic_score < 20:
        return "0-19"
    if topic_score < 40:
        return "20-39"
    if topic_score < 60:
        return "40-59"
    if topic_score < 80:
        return "60-79"
    return "80-100"
