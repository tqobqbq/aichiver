from __future__ import annotations

from datetime import UTC, datetime
import hashlib
import json
import math
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker
import pytest

from webarchiver.application.capture_manifest import (
    build_capture_dependency_index,
    build_capture_export_package,
    build_capture_manifest,
    build_capture_warc,
    build_capture_wacz,
    capture_wacz_integrity_profile,
    capture_content_seen_observation_profile,
    capture_derived_corpus_capacity_plan,
    capture_http_validator_coverage_profile,
    capture_payload_digest_index_observation_profile,
    capture_warc_segment_index_plan,
    capture_wacz_multi_capture_build_manifest_plan,
    capture_payload_fixity_sample_plan,
    capture_payload_digest_index_key,
    capture_payload_dedupe_plan,
    capture_payload_chunk_dedupe_capacity_plan,
    capture_tier_readiness_plan,
    capture_system_storage_envelope_summary,
    capture_retention_compliance_lifecycle_plan,
    capture_archive_proxy_capture_plan,
    capture_warc_revisit_savings_plan,
    capture_preservation_event_log_capacity_plan,
    record_capture_preservation_event,
    capture_pending_response_body_storage_plan,
    capture_zstd_dictionary_training_plan,
    capture_preservation_replica_quorum_plan,
    capture_payload_reuse_observation_profile,
    capture_revisit_candidate_profile,
    capture_wacz_cdxj_shard_index_plan,
    capture_wacz_package_index_plan,
)
from webarchiver.db.models import GetArtifact, GetCapture, PostArtifact, PostCapture, PreservationEventLog


def test_pending_response_body_storage_plan_estimates_wal_savings_for_compressed_external_body_store() -> None:
    result = capture_pending_response_body_storage_plan(
        expected_pending_response_count=10_000_000_000,
        average_body_bytes=131_072,
        text_body_rate=0.75,
        text_compression_ratio=0.25,
        binary_compression_ratio=0.95,
        shard_count=2048,
    )

    assert result["profile"] == "pending-network-response-compressed-body-storage-plan-v1"
    assert result["storage_model"] == "metadata_row_plus_compressed_external_body_object"
    assert result["raw_body_bytes"] == 1_310_720_000_000_000
    assert result["estimated_compressed_body_bytes"] == 557_056_000_000_000
    assert result["estimated_postgres_wal_bytes_avoided"] == 1_310_720_000_000_000
    assert result["estimated_body_storage_bytes_saved"] == 753_664_000_000_000
    assert result["compression_policy"]["text_algorithm_candidates"] == ["brotli", "zstd", "gzip"]
    assert result["metadata_row"]["body_bytes_in_postgres"] is False
    assert result["sharding"]["shard_count"] == 2048
    assert result["sharding"]["per_shard_pending_response_count"] == 4_882_813
    assert "capacity_plan_only" in result["limitations"]
    assert "external_brotli_zstd_gzip_body_object_runtime" in result["limitations"]
    assert "gzip_fallback_when_optional_codecs_unavailable" in result["limitations"]
    assert "inline_gzip_envelope_backward_compatible" in result["limitations"]
    assert "external_body_metadata_columns_prepared" in result["limitations"]
    assert "zstd_brotli_not_runtime_codecs" not in result["limitations"]
    assert "not_external_body_object_store" not in result["limitations"]
    assert "not_pending_response_schema_migration" not in result["limitations"]


def test_pending_response_body_storage_plan_rejects_invalid_inputs() -> None:
    invalid_kwargs = [
        {"expected_pending_response_count": 0},
        {"average_body_bytes": 0},
        {"text_body_rate": 1.2},
        {"text_compression_ratio": 0},
        {"binary_compression_ratio": 1.1},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            capture_pending_response_body_storage_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_capture_zstd_dictionary_training_plan_sizes_dictionary_registry_and_mapping_index() -> None:
    result = capture_zstd_dictionary_training_plan(
        expected_compressed_object_count=1_000_000,
        average_compressed_body_bytes=32_768,
        dictionary_segment_count=128,
        samples_per_dictionary=1000,
        average_sample_bytes=4096,
        target_dictionary_bytes=65_536,
        dictionary_rotation_days=14,
        mapping_row_bytes=96,
        expected_dictionary_compression_savings_rate=0.1,
        shard_count=32,
    )

    assert result["profile"] == "zstd-dictionary-training-capacity-plan-v1"
    assert result["compression_model"] == "zstd_external_body_object_plus_segment_dictionary_registry"
    assert result["baseline_compressed_body_bytes"] == 32_768_000_000
    assert result["estimated_dictionary_compressed_body_bytes"] == 29_491_200_000
    assert result["estimated_incremental_body_bytes_saved"] == 3_276_800_000
    assert result["estimated_net_storage_bytes_saved"] == 3_172_411_392
    assert result["dictionary_training"]["dictionary_segment_count"] == 128
    assert result["dictionary_training"]["training_sample_bytes_per_dictionary"] == 4_096_000
    assert result["dictionary_training"]["estimated_training_sample_bytes"] == 524_288_000
    assert result["dictionary_artifacts"]["artifact_count"] == 128
    assert result["dictionary_artifacts"]["estimated_dictionary_artifact_bytes"] == 8_388_608
    assert result["dictionary_mapping_index"]["estimated_mapping_index_bytes"] == 96_000_000
    assert result["dictionary_mapping_index"]["objects_per_dictionary"] == 7813
    assert result["dictionary_mapping_index"]["raw_url_persisted"] is False
    assert result["rotation_policy"]["dictionary_rotation_days"] == 14
    assert result["rotation_policy"]["fallback"] == "compress_without_dictionary_or_existing_zstd_body_object_policy"
    assert result["sharding"]["dictionaries_per_shard"] == 4
    assert result["sharding"]["mapping_rows_per_shard"] == 31_250
    assert result["sharding"]["mapping_index_bytes_per_shard"] == 3_000_000
    assert "capacity_plan_only" in result["limitations"]
    assert "not_dictionary_trainer" in result["limitations"]
    assert "not_runtime_compressor" in result["limitations"]
    assert "payload_bytes_not_read" in result["limitations"]


def test_capture_zstd_dictionary_training_plan_rejects_invalid_inputs() -> None:
    invalid_kwargs = [
        {"expected_compressed_object_count": 0},
        {"average_compressed_body_bytes": 0},
        {"dictionary_segment_count": 0},
        {"samples_per_dictionary": 0},
        {"average_sample_bytes": 0},
        {"target_dictionary_bytes": 0},
        {"dictionary_rotation_days": 0},
        {"mapping_row_bytes": 0},
        {"expected_dictionary_compression_savings_rate": -0.1},
        {"expected_dictionary_compression_savings_rate": 1},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            capture_zstd_dictionary_training_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_capture_payload_chunk_dedupe_capacity_plan_estimates_savings_above_warc_revisit() -> None:
    result = capture_payload_chunk_dedupe_capacity_plan(
        expected_payload_object_count=1_000_000,
        average_payload_bytes=65_536,
        revisit_skip_rate=0.70,
        average_chunk_bytes=524_288,
        chunk_dedup_ratio=0.30,
        pack_file_bytes=16_777_216,
        pack_header_bytes=4_096,
        chunk_index_row_bytes=96,
        shard_count=32,
    )

    assert result["profile"] == "restic-inspired-payload-chunk-dedupe-capacity-plan-v1"
    assert result["dedup_model"] == "content_defined_chunking_above_per_response_revisit_dedupe"
    assert result["expected_payload_object_count"] == 1_000_000
    assert result["baseline_payload_bytes"] == 65_536_000_000
    assert result["revisit_skip_rate"] == 0.70
    assert result["revisit_skipped_bytes"] == 45_875_200_000
    assert result["post_revisit_payload_bytes"] == 19_660_800_000
    assert result["post_revisit_object_count"] == 300_000

    chunk_layer = result["chunk_layer"]
    assert chunk_layer["average_chunk_bytes"] == 524_288
    assert chunk_layer["chunk_count"] == 37_500
    assert chunk_layer["chunk_dedup_ratio"] == 0.30
    assert chunk_layer["distinct_chunk_count"] == 26_250
    assert chunk_layer["estimated_chunk_dedupe_bytes_saved"] == 5_898_240_000
    assert chunk_layer["stored_chunk_bytes"] == 13_762_560_000
    assert chunk_layer["chunk_id_algorithm"] == "sha256_content_addressed"
    assert chunk_layer["chunker"] == "content_defined_chunking_rabin_fingerprint"

    chunk_index = result["chunk_index"]
    assert chunk_index["row_count"] == 26_250
    assert chunk_index["estimated_chunk_index_bytes"] == 2_520_000
    assert chunk_index["raw_url_persisted"] is False
    assert chunk_index["payload_persisted"] is False
    assert chunk_index["artifact_path_persisted"] is False

    pack_files = result["pack_files"]
    assert pack_files["pack_file_bytes"] == 16_777_216
    assert pack_files["pack_file_count"] == 821
    assert pack_files["estimated_pack_header_overhead_bytes"] == 3_362_816
    assert pack_files["object_store_put_unit"] == "pack_file_not_individual_chunk"

    assert result["estimated_net_storage_bytes_saved"] == 5_892_357_184

    sharding = result["sharding"]
    assert sharding["shard_count"] == 32
    assert sharding["partition_key"] == "chunk_digest_hash_prefix"
    assert sharding["chunks_per_shard"] == 821
    assert sharding["pack_files_per_shard"] == 26

    complement_with = result["complement_with"]
    assert complement_with["warc_revisit_records"] == "per_response_payload_digest_dedupe_runs_first"
    assert complement_with["zstd_dictionary"] == "applied_per_chunk_or_per_pack_after_chunk_dedupe"

    limitations = result["limitations"]
    assert "capacity_plan_only" in limitations
    assert "not_runtime_chunker" in limitations
    assert "not_rabin_fingerprint_runtime" in limitations
    assert "not_warc_writer" in limitations
    assert "not_pack_file_writer" in limitations
    assert "not_replacement_for_warc_revisit_records" in limitations
    assert "not_replacement_for_payload_digest_index" in limitations
    assert "payload_bytes_not_read" in limitations
    assert "raw_urls_not_returned" in limitations


def test_capture_payload_chunk_dedupe_capacity_plan_rejects_invalid_inputs() -> None:
    invalid_kwargs = [
        {"expected_payload_object_count": 0},
        {"average_payload_bytes": 0},
        {"revisit_skip_rate": -0.1},
        {"revisit_skip_rate": 1.0},
        {"average_chunk_bytes": 0},
        {"chunk_dedup_ratio": -0.1},
        {"chunk_dedup_ratio": 1.0},
        {"pack_file_bytes": 0},
        {"pack_header_bytes": -1},
        {"chunk_index_row_bytes": 0},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            capture_payload_chunk_dedupe_capacity_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_capture_tier_readiness_plan_estimates_additive_tier_b_a_l_storage_and_savings() -> None:
    result = capture_tier_readiness_plan(
        expected_capture_count=1_000_000,
        tier_b_bytes_per_capture=8_192,
        tier_a_bytes_per_capture_addition=32_768,
        tier_l_bytes_per_capture_addition=524_288,
        tier_a_promotion_rate=0.02,
        tier_l_promotion_rate=0.001,
        shard_count=32,
    )

    assert result["profile"] == "clueweb22-inspired-capture-tier-readiness-plan-v1"
    assert result["source"] == "application.capture_manifest.capture_tier_readiness_plan"
    assert result["tier_model"] == "additive_tier_b_a_l_evidence_per_capture"
    assert result["expected_capture_count"] == 1_000_000

    tier_b = result["tier_b"]
    assert tier_b["tier_label"] == "metadata_plus_readable_text_plus_link_summary"
    assert tier_b["default_on"] is True
    assert tier_b["bytes_per_capture"] == 8_192
    assert tier_b["expected_count"] == 1_000_000
    assert tier_b["total_bytes"] == 8_192_000_000
    assert "capture_row_metadata" in tier_b["evidence_kinds"]
    assert "structured_link_summary" in tier_b["evidence_kinds"]

    tier_a = result["tier_a"]
    assert tier_a["promotion_rate"] == 0.02
    assert tier_a["bytes_per_capture_addition"] == 32_768
    assert tier_a["expected_count"] == 20_000
    assert tier_a["total_bytes"] == 655_360_000
    assert tier_a["promotion_gate"] == "frontier_topic_hit_or_route_package_request_or_generated_script_request"

    tier_l = result["tier_l"]
    assert tier_l["promotion_rate"] == 0.001
    assert tier_l["bytes_per_capture_addition"] == 524_288
    assert tier_l["expected_count"] == 1000
    assert tier_l["total_bytes"] == 524_288_000
    assert tier_l["promotion_gate"] == (
        "high_topic_hit_and_host_budget_allows_and_runtime_capability_grants_render"
    )
    assert "page_screenshot_artifact" in tier_l["evidence_kinds"]

    assert result["total_storage_bytes"] == 8_192_000_000 + 655_360_000 + 524_288_000
    assert result["baseline_uniform_tier_l_total_bytes"] == 1_000_000 * (8_192 + 32_768 + 524_288)
    assert result["estimated_storage_bytes_saved"] == (
        result["baseline_uniform_tier_l_total_bytes"] - result["total_storage_bytes"]
    )

    policy = result["tier_promotion_policy"]
    assert policy["additive"] == "higher_tier_never_replaces_lower_tier_evidence"
    assert "frontier_topic_hit_score_bucket" in policy["dynamic_promotion_signals"]
    assert policy["warc_raw_response_anchor"] == "tier_b_does_not_remove_warc_raw_response_evidence"

    sharding = result["sharding"]
    assert sharding["shard_count"] == 32
    assert sharding["partition_key"] == "capture_day_plus_capture_id_hash"
    assert sharding["tier_b_bytes_per_shard"] == math.ceil(8_192_000_000 / 32)

    complement = result["complement_with"]
    assert complement["warc_revisit_records"].startswith("tier_b_count_falls_when_revisit_dedupe")
    assert complement["payload_chunk_dedupe"] == "applied_to_response_bodies_before_tier_evidence_promotion"

    limitations = result["limitations"]
    assert "capacity_plan_only" in limitations
    assert "not_runtime_tier_promotion" in limitations
    assert "not_screenshot_renderer" in limitations
    assert "not_dom_extractor" in limitations
    assert "not_link_graph_builder" in limitations
    assert "not_capture_manifest_writer" in limitations
    assert "raw_urls_not_returned" in limitations
    assert "payload_bytes_not_read" in limitations


def test_capture_tier_readiness_plan_rejects_invalid_inputs() -> None:
    invalid_kwargs = [
        {"expected_capture_count": 0},
        {"tier_b_bytes_per_capture": 0},
        {"tier_a_bytes_per_capture_addition": 0},
        {"tier_l_bytes_per_capture_addition": 0},
        {"tier_a_promotion_rate": -0.1},
        {"tier_a_promotion_rate": 1.5},
        {"tier_l_promotion_rate": -0.1},
        {"tier_l_promotion_rate": 1.5},
        {"tier_l_promotion_rate": 0.5, "tier_a_promotion_rate": 0.1},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            capture_tier_readiness_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_capture_derived_corpus_capacity_plan_estimates_selective_wat_wet_with_on_demand_regen() -> None:
    result = capture_derived_corpus_capacity_plan(
        expected_capture_count=1_000_000,
        wat_bytes_per_capture=8_192,
        wet_bytes_per_capture=4_096,
        derived_corpus_coverage_rate=0.05,
        derived_corpus_index_row_bytes=64,
        regeneration_compute_bytes_per_capture=65_536,
        expected_on_demand_regeneration_rate=0.01,
        shard_count=32,
    )

    assert result["profile"] == "common-crawl-inspired-capture-derived-corpus-capacity-plan-v1"
    assert result["source"] == "application.capture_manifest.capture_derived_corpus_capacity_plan"
    assert result["derived_corpus_model"] == (
        "selective_wat_wet_derived_layer_above_raw_warc_with_on_demand_regeneration"
    )
    assert "common_crawl_warc_wat_wet_layered_corpus" in result["external_references"]
    assert result["expected_capture_count"] == 1_000_000

    baseline = result["baseline_uniform_full_coverage"]
    assert baseline["wat_bytes_per_capture"] == 8_192
    assert baseline["wet_bytes_per_capture"] == 4_096
    assert baseline["wat_total_bytes"] == 8_192_000_000
    assert baseline["wet_total_bytes"] == 4_096_000_000
    assert baseline["total_bytes"] == 12_288_000_000

    selective = result["selective_coverage"]
    assert selective["coverage_rate"] == 0.05
    assert selective["covered_capture_count"] == 50_000
    assert selective["wat_total_bytes"] == 409_600_000
    assert selective["wet_total_bytes"] == 204_800_000
    assert selective["promotion_gate"] == "tier_a_or_tier_l_capture_or_topic_review_or_search_corpus_request"

    index = result["derived_corpus_index"]
    assert index["row_count"] == 50_000
    assert index["row_bytes"] == 64
    assert index["total_bytes"] == 3_200_000
    assert "capture_id" in index["row_shape"]
    assert "wat_artifact_key_prefix" in index["row_shape"]
    assert "wet_artifact_key_prefix" in index["row_shape"]
    assert index["raw_url_persisted"] is False
    assert index["raw_text_persisted"] is False
    assert index["artifact_path_persisted"] is False

    on_demand = result["on_demand_regeneration"]
    assert on_demand["regeneration_rate"] == 0.01
    assert on_demand["regeneration_capture_count"] == 10_000
    assert on_demand["regeneration_compute_bytes_per_capture"] == 65_536
    assert on_demand["estimated_compute_bytes"] == 655_360_000
    assert on_demand["source_evidence"] == "raw_warc_response_record"
    assert on_demand["trigger"] == "external_corpus_consumer_request_or_replay_qa_request"
    assert on_demand["no_runtime_regeneration_on_search_request"] is True

    assert result["selective_total_bytes"] == 409_600_000 + 204_800_000 + 3_200_000
    assert result["estimated_storage_bytes_saved"] == 12_288_000_000 - result["selective_total_bytes"]
    assert result["estimated_savings_rate_vs_baseline"] > 0.9

    contract = result["derived_corpus_contract"]
    assert contract["raw_warc_remains_primary_anchor_evidence"] is True
    assert contract["wat_wet_are_regeneratable_derivatives"] is True
    assert contract["wat_wet_never_replace_raw_warc"] is True
    assert contract["deleting_wat_wet_is_not_a_capture_lifecycle_event"] is True
    assert contract["selective_coverage_governed_by_tier_readiness_or_corpus_request"] is True

    sharding = result["sharding"]
    assert sharding["shard_count"] == 32
    assert sharding["partition_key"] == "capture_day_plus_capture_id_hash"
    assert sharding["selective_bytes_per_shard"] > 0

    complement = result["complement_with"]
    assert complement["tier_readiness_plan"].startswith(
        "selective_wat_wet_coverage_aligns_with_tier_a_or_tier_l_promotion_gates"
    )
    assert complement["warc_revisit_records"].startswith("revisit_records_avoid_recomputing_wat_wet")
    assert complement["payload_chunk_dedupe_capacity_plan"].endswith("not_to_wat_wet_text_layer")
    assert complement["saved_information_yield_plan"].startswith(
        "ai_extracted_typed_fields_are_a_separate_layer"
    )

    limitations = result["limitations"]
    assert "capacity_plan_only" in limitations
    assert "not_runtime_wat_generator" in limitations
    assert "not_runtime_wet_generator" in limitations
    assert "not_runtime_warc_reader" in limitations
    assert "not_replacement_for_raw_warc" in limitations
    assert "not_replacement_for_readable_text_extraction" in limitations
    assert "not_search_index_writer" in limitations
    assert "raw_urls_not_returned" in limitations
    assert "raw_text_not_returned" in limitations
    assert "artifact_paths_not_returned" in limitations


def test_capture_derived_corpus_capacity_plan_rejects_invalid_inputs() -> None:
    invalid_kwargs = [
        {"expected_capture_count": 0},
        {"wat_bytes_per_capture": 0},
        {"wet_bytes_per_capture": 0},
        {"derived_corpus_coverage_rate": -0.1},
        {"derived_corpus_coverage_rate": 1.5},
        {"derived_corpus_index_row_bytes": 0},
        {"regeneration_compute_bytes_per_capture": 0},
        {"expected_on_demand_regeneration_rate": -0.1},
        {"expected_on_demand_regeneration_rate": 1.5},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            capture_derived_corpus_capacity_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_capture_system_storage_envelope_summary_aggregates_four_independent_storage_layers() -> None:
    result = capture_system_storage_envelope_summary(
        expected_capture_count=1_000_000,
        average_payload_bytes=65_536,
        revisit_skip_rate=0.70,
        chunk_dedup_ratio=0.30,
        tier_b_bytes_per_capture=8_192,
        tier_a_bytes_per_capture_addition=32_768,
        tier_l_bytes_per_capture_addition=524_288,
        tier_a_promotion_rate=0.02,
        tier_l_promotion_rate=0.001,
        wat_bytes_per_capture=8_192,
        wet_bytes_per_capture=4_096,
        derived_corpus_coverage_rate=0.05,
        baseline_extracted_bytes_per_capture=3_072,
        ai_extracted_bytes_per_capture=512,
        ai_script_coverage_rate=0.6,
    )

    assert result["profile"] == "webarchiver-system-storage-envelope-summary-v1"
    assert result["source"] == "application.capture_manifest.capture_system_storage_envelope_summary"
    assert result["summary_model"] == (
        "four_independent_layers_raw_payload_tier_evidence_derived_corpus_ai_extraction_each_with_own_baseline"
    )
    assert result["expected_capture_count"] == 1_000_000

    layers = {layer["layer"]: layer for layer in result["layers"]}
    assert set(layers.keys()) == {
        "a_raw_payload",
        "b_tier_evidence",
        "c_derived_corpus",
        "d_ai_extraction",
    }

    layer_a = layers["a_raw_payload"]
    assert "warc-revisit-records" in layer_a["underlying_plan_profiles"]
    assert "restic-inspired-payload-chunk-dedupe-capacity-plan-v1" in layer_a["underlying_plan_profiles"]
    assert layer_a["baseline_bytes"] == 65_536_000_000
    assert layer_a["after_savings_bytes"] == 13_762_560_000
    assert layer_a["savings_bytes"] == 65_536_000_000 - 13_762_560_000
    assert "warc_revisit_per_response_dedupe" in layer_a["savings_layers_applied"]
    assert "cdc_chunk_dedupe" in layer_a["savings_layers_applied"]

    layer_b = layers["b_tier_evidence"]
    assert "clueweb22-inspired-capture-tier-readiness-plan-v1" in layer_b["underlying_plan_profiles"]
    assert layer_b["baseline_bytes"] == 1_000_000 * (8_192 + 32_768 + 524_288)
    assert layer_b["after_savings_bytes"] == (
        1_000_000 * 8_192 + 20_000 * 32_768 + 1000 * 524_288
    )

    layer_c = layers["c_derived_corpus"]
    assert "common-crawl-inspired-capture-derived-corpus-capacity-plan-v1" in layer_c["underlying_plan_profiles"]
    assert layer_c["baseline_bytes"] == 1_000_000 * (8_192 + 4_096)
    assert layer_c["after_savings_bytes"] == int(1_000_000 * 0.05 * (8_192 + 4_096))

    layer_d = layers["d_ai_extraction"]
    assert (
        "extruct-trafilatura-inspired-generated-saved-information-yield-plan-v1"
        in layer_d["underlying_plan_profiles"]
    )
    assert layer_d["baseline_bytes"] == 1_000_000 * 3_072
    assert layer_d["after_savings_bytes"] == 600_000 * 512 + 400_000 * 3_072

    aggregate = result["aggregate"]
    assert aggregate["baseline_bytes"] == (
        layer_a["baseline_bytes"]
        + layer_b["baseline_bytes"]
        + layer_c["baseline_bytes"]
        + layer_d["baseline_bytes"]
    )
    assert aggregate["after_savings_bytes"] == (
        layer_a["after_savings_bytes"]
        + layer_b["after_savings_bytes"]
        + layer_c["after_savings_bytes"]
        + layer_d["after_savings_bytes"]
    )
    assert aggregate["savings_bytes"] == aggregate["baseline_bytes"] - aggregate["after_savings_bytes"]
    assert aggregate["aggregation_kind"] == "sum_of_layer_totals_each_with_own_baseline"

    contract = result["envelope_contract"]
    assert contract["raw_warc_remains_primary_anchor_evidence"] is True
    assert contract["no_layer_replaces_raw_warc"] is True
    assert contract["layer_baselines_are_not_a_shared_single_global_baseline"] is True
    assert contract["layer_savings_do_not_compose_arithmetically_into_one_savings_rate"] is True
    assert contract["operator_should_review_each_underlying_plan_for_full_contract"] is True
    assert contract["no_runtime_storage_decision_taken_by_this_summary"] is True

    complement = result["complement_with"]
    assert complement["warc_revisit_savings_plan"] == "live_warc_revisit_observation_for_layer_a"
    assert complement["payload_chunk_dedupe_capacity_plan"] == "chunk_layer_for_layer_a"
    assert complement["tier_readiness_plan"] == "layer_b_per_tier_breakdown"
    assert (
        complement["topic_link_graph_compression_capacity_plan"]
        == "link_graph_storage_is_an_independent_subsystem_not_included_in_capture_storage_envelope"
    )

    limitations = result["limitations"]
    assert "summary_only" in limitations
    assert "no_runtime_storage_decision" in limitations
    assert "independent_layers_treated_additively_not_overlap_modeled" in limitations
    assert "layer_baselines_are_per_layer_not_shared" in limitations
    assert "not_replacement_for_individual_capacity_plans" in limitations
    assert "not_warc_writer" in limitations
    assert "raw_urls_not_returned" in limitations
    assert "payload_bytes_not_read" in limitations


def test_capture_system_storage_envelope_summary_rejects_invalid_inputs() -> None:
    invalid_kwargs = [
        {"expected_capture_count": 0},
        {"average_payload_bytes": 0},
        {"revisit_skip_rate": -0.1},
        {"revisit_skip_rate": 1.0},
        {"chunk_dedup_ratio": -0.1},
        {"chunk_dedup_ratio": 1.0},
        {"tier_b_bytes_per_capture": 0},
        {"tier_a_bytes_per_capture_addition": 0},
        {"tier_l_bytes_per_capture_addition": 0},
        {"tier_a_promotion_rate": -0.1},
        {"tier_l_promotion_rate": 0.5, "tier_a_promotion_rate": 0.1},
        {"wat_bytes_per_capture": 0},
        {"wet_bytes_per_capture": 0},
        {"derived_corpus_coverage_rate": -0.1},
        {"derived_corpus_coverage_rate": 1.5},
        {"baseline_extracted_bytes_per_capture": 0},
        {"ai_extracted_bytes_per_capture": 0},
        {"ai_extracted_bytes_per_capture": 5_000, "baseline_extracted_bytes_per_capture": 3_000},
        {"ai_script_coverage_rate": -0.1},
        {"ai_script_coverage_rate": 1.5},
    ]

    for kwargs in invalid_kwargs:
        try:
            capture_system_storage_envelope_summary(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_capture_retention_compliance_lifecycle_plan_sizes_baseline_legal_redaction_dmca_subsets() -> None:
    result = capture_retention_compliance_lifecycle_plan(
        expected_capture_count=1_000_000,
        baseline_retention_years=10,
        expected_legal_hold_rate=0.001,
        expected_user_redaction_request_rate=0.001,
        expected_dmca_takedown_rate=0.0005,
        redaction_index_row_bytes=192,
        legal_hold_row_bytes=160,
        retention_decision_log_row_bytes=128,
        shard_count=32,
    )

    assert result["profile"] == "premis-gdpr-dmca-inspired-capture-retention-compliance-lifecycle-plan-v1"
    assert result["source"] == "application.capture_manifest.capture_retention_compliance_lifecycle_plan"
    assert result["lifecycle_model"] == (
        "baseline_retention_plus_legal_hold_plus_user_redaction_plus_dmca_takedown_layers"
    )
    assert "archivematica_premis_rights_metadata" in result["external_references"]
    assert "gdpr_article_17_right_to_erasure" in result["external_references"]
    assert "dmca_section_512_takedown_notice" in result["external_references"]
    assert result["expected_capture_count"] == 1_000_000
    assert result["baseline_retention_years"] == 10

    subsets = result["subsets"]
    assert subsets["baseline"]["count"] == 1_000_000 - 1_000 - 1_000 - 500
    assert subsets["baseline"]["retention_years"] == 10
    assert subsets["baseline"]["deletion_gate"] == (
        "automatic_after_retention_years_only_if_no_compliance_subset_membership"
    )

    legal = subsets["legal_hold"]
    assert legal["rate"] == 0.001
    assert legal["count"] == 1_000
    assert legal["row_bytes"] == 160
    assert legal["total_bytes"] == 160_000
    assert legal["deletion_gate"] == "blocked_until_reviewer_releases_legal_hold"
    assert "hold_ticket_id" in legal["row_shape"]
    assert "hold_review_due_day" in legal["row_shape"]
    assert "reviewer_id" in legal["row_shape"]

    redaction = subsets["user_redaction"]
    assert redaction["rate"] == 0.001
    assert redaction["count"] == 1_000
    assert redaction["row_bytes"] == 192
    assert redaction["total_bytes"] == 192_000
    assert redaction["redaction_kind"] == (
        "field_level_redaction_in_extraction_layer_warc_raw_preserved_under_sealed_access"
    )
    assert "redacted_field_set_digest" in redaction["row_shape"]
    assert "fulfilled_day" in redaction["row_shape"]

    dmca = subsets["dmca_takedown"]
    assert dmca["rate"] == 0.0005
    assert dmca["count"] == 500
    assert dmca["deletion_gate"] == (
        "access_blocked_no_destructive_deletion_warc_sealed_for_audit_evidence"
    )

    log = result["retention_decision_log"]
    assert log["row_count"] == 1_000 + 1_000 + 500 + 10_000  # compliance subsets + 1% baseline review
    assert log["row_bytes"] == 128
    assert "decision_kind" in log["row_shape"]
    assert "from_subset" in log["row_shape"]
    assert "to_subset" in log["row_shape"]
    assert log["raw_url_persisted"] is False
    assert log["raw_redacted_field_value_persisted"] is False
    assert log["raw_legal_text_persisted"] is False

    contract = result["compliance_contract"]
    assert contract["warc_raw_response_preserved_unless_explicit_legal_destruction_order"] is True
    assert contract["user_redaction_is_field_level_in_extraction_layer_not_warc_delete"] is True
    assert contract["dmca_takedown_blocks_access_does_not_destroy_evidence"] is True
    assert contract["legal_hold_overrides_retention_timer_until_reviewer_release"] is True
    assert contract["reviewer_required_for_every_compliance_subset_transition"] is True
    assert contract["every_decision_appended_to_retention_decision_log"] is True
    assert contract["deletion_of_retention_decision_log_row_is_NOT_supported"] is True
    assert contract["compliance_subset_membership_is_versioned_via_policy_version"] is True

    complement = result["complement_with"]
    assert complement["preservation_event_log_capacity_plan"].startswith(
        "every_compliance_transition_emits_a_premis_event"
    )
    assert complement["provenance_audit_ledger_plan"].startswith(
        "user_redaction_of_ai_extracted_fields_links_back_to_provenance_run_id"
    )
    assert complement["artifact_storage_object_lock_readiness_profile"].startswith(
        "legal_hold_subset_should_use_backend_object_lock_when_available"
    )

    sharding = result["sharding"]
    assert sharding["shard_count"] == 32
    assert sharding["partition_key"] == "capture_day_plus_capture_id_hash"
    assert sharding["compliance_subset_count"] == 1_000 + 1_000 + 500
    assert sharding["baseline_subset_count"] == 1_000_000 - 1_000 - 1_000 - 500

    limitations = result["limitations"]
    assert "capacity_plan_only" in limitations
    assert "contract_plan_only" in limitations
    assert "not_runtime_retention_executor" in limitations
    assert "not_runtime_legal_hold_writer" in limitations
    assert "not_runtime_redaction_executor" in limitations
    assert "not_runtime_dmca_takedown_executor" in limitations
    assert "not_reviewer_workflow_executor" in limitations
    assert "not_replacement_for_legal_review_process" in limitations
    assert "raw_urls_not_returned" in limitations
    assert "raw_redacted_field_values_not_returned" in limitations
    assert "raw_legal_text_not_returned" in limitations
    assert "raw_user_identity_not_returned" in limitations


def test_capture_retention_compliance_lifecycle_plan_rejects_invalid_inputs() -> None:
    invalid_kwargs = [
        {"expected_capture_count": 0},
        {"baseline_retention_years": 0},
        {"expected_legal_hold_rate": -0.1},
        {"expected_legal_hold_rate": 1.5},
        {"expected_user_redaction_request_rate": -0.1},
        {"expected_user_redaction_request_rate": 1.5},
        {"expected_dmca_takedown_rate": -0.1},
        {"expected_dmca_takedown_rate": 1.5},
        {
            "expected_legal_hold_rate": 0.5,
            "expected_user_redaction_request_rate": 0.5,
            "expected_dmca_takedown_rate": 0.5,
        },
        {"redaction_index_row_bytes": 0},
        {"legal_hold_row_bytes": 0},
        {"retention_decision_log_row_bytes": 0},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            capture_retention_compliance_lifecycle_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_capture_payload_fixity_sample_plan_sizes_bounded_payload_reads() -> None:
    result = capture_payload_fixity_sample_plan(
        expected_payload_object_count=1_000_000_000,
        daily_sample_rate=0.001,
        rolling_rescan_interval_days=365,
        average_payload_bytes=65_536,
        average_manifest_row_bytes=160,
        shard_count=1024,
    )

    assert result == {
        "profile": "bagit-warcio-inspired-payload-fixity-sample-plan-v1",
        "source": "application.capture_manifest.capture_payload_fixity_sample_plan",
        "fixity_model": "bounded_sampled_payload_reads_plus_compact_digest_manifest",
        "expected_payload_object_count": 1_000_000_000,
        "daily_sample_rate": 0.001,
        "rolling_rescan_interval_days": 365,
        "average_payload_bytes": 65_536,
        "average_manifest_row_bytes": 160,
        "estimated_daily_sample_object_count": 1_000_000,
        "estimated_daily_sample_payload_bytes": 65_536_000_000,
        "estimated_daily_sample_payload_tebibytes": 0.06,
        "estimated_daily_rolling_rescan_object_count": 2_739_727,
        "estimated_daily_rolling_rescan_payload_bytes": 179_550_748_672,
        "estimated_daily_rolling_rescan_payload_tebibytes": 0.163,
        "estimated_daily_fixity_object_count": 3_739_727,
        "estimated_daily_manifest_bytes": 598_356_320,
        "estimated_daily_manifest_gibibytes": 0.557,
        "sharding": {
            "shard_count": 1024,
            "partition_key": "payload_digest_prefix_plus_capture_day",
            "estimated_daily_rows_per_shard": 3653,
            "estimated_daily_manifest_bytes_per_shard": 584_480,
            "estimated_daily_manifest_mibibytes_per_shard": 0.557,
        },
        "manifest_row_shape": {
            "keys": ["capture_day", "payload_digest_prefix", "payload_digest", "artifact_kind", "artifact_id"],
            "values": ["content_length_bucket", "content_type_bucket", "storage_backend", "fixity_status"],
            "raw_url_persisted": False,
            "payload_persisted": False,
            "artifact_path_persisted": False,
        },
        "fixity_boundaries": {
            "digest_algorithm": "sha256",
            "payload_read_policy": "bounded_daily_sample_plus_even_rolling_rescan",
            "failure_sink": "operator_review_or_storage_audit",
            "warc_export_dependency": "WARC-Payload-Digest_recomputed_at_export_time",
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_fixity_verifier",
            "not_storage_inventory_reader",
            "not_warc_writer",
            "not_wacz_builder",
            "not_access_control_decision",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def test_capture_payload_fixity_sample_plan_rejects_invalid_inputs() -> None:
    invalid_kwargs = [
        {"expected_payload_object_count": 0},
        {"daily_sample_rate": -0.1},
        {"daily_sample_rate": 1.1},
        {"rolling_rescan_interval_days": 0},
        {"average_payload_bytes": 0},
        {"average_manifest_row_bytes": 0},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            capture_payload_fixity_sample_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_capture_preservation_replica_quorum_plan_sizes_quorum_audit_and_repair_queue() -> None:
    result = capture_preservation_replica_quorum_plan(
        expected_payload_object_count=1_000_000_000,
        average_payload_bytes=65_536,
        replica_count=4,
        tolerated_unavailable_replicas=1,
        quorum_audit_interval_days=180,
        average_audit_row_bytes=160,
        expected_repair_candidate_rate=0.0001,
        average_repair_queue_row_bytes=128,
        shard_count=1024,
    )

    assert result == {
        "profile": "lockss-inspired-payload-preservation-replica-quorum-plan-v1",
        "source": "application.capture_manifest.capture_preservation_replica_quorum_plan",
        "preservation_model": "multi_replica_payload_fixity_quorum_with_bounded_repair_queue",
        "expected_payload_object_count": 1_000_000_000,
        "average_payload_bytes": 65_536,
        "replica_count": 4,
        "tolerated_unavailable_replicas": 1,
        "single_replica_payload_bytes": 65_536_000_000_000,
        "single_replica_payload_pebibytes": 0.058,
        "replicated_payload_bytes": 262_144_000_000_000,
        "replicated_payload_pebibytes": 0.233,
        "quorum_policy": {
            "available_replica_count_after_tolerated_unavailable": 3,
            "quorum_replica_count": 2,
            "quorum_margin_replicas": 1,
            "vote_source": "payload_digest_and_size_metadata",
            "minority_mismatch_action": "enqueue_repair_candidate_for_operator_review",
        },
        "quorum_audit": {
            "audit_interval_days": 180,
            "daily_audited_object_count": 5_555_556,
            "daily_quorum_digest_reads": 16_666_668,
            "daily_quorum_payload_read_bytes": 1_092_266_754_048,
            "daily_quorum_payload_read_tebibytes": 0.993,
            "average_audit_row_bytes": 160,
            "estimated_daily_audit_manifest_bytes": 2_666_666_880,
            "estimated_daily_audit_manifest_gibibytes": 2.484,
            "manifest_row_shape": {
                "keys": ["audit_day", "payload_digest_prefix", "replica_set_id", "object_digest"],
                "values": [
                    "replica_digest_counts",
                    "quorum_status",
                    "replica_count",
                    "quorum_replica_count",
                    "repair_candidate",
                ],
                "raw_url_persisted": False,
                "payload_persisted": False,
                "artifact_path_persisted": False,
            },
        },
        "repair_queue": {
            "expected_repair_candidate_rate": 0.0001,
            "estimated_daily_repair_candidate_count": 1_667,
            "average_repair_queue_row_bytes": 128,
            "estimated_daily_repair_queue_bytes": 213_376,
            "estimated_daily_repair_queue_mibibytes": 0.203,
            "row_shape": {
                "keys": ["repair_day", "payload_digest_prefix", "replica_set_id"],
                "values": ["missing_or_mismatched_replica_count", "source_replica_hint", "repair_status"],
                "raw_url_persisted": False,
                "payload_persisted": False,
            },
        },
        "sharding": {
            "shard_count": 1024,
            "partition_key": "audit_day_plus_payload_digest_prefix",
            "estimated_daily_audit_rows_per_shard": 16_277,
            "estimated_daily_audit_manifest_bytes_per_shard": 2_604_320,
            "estimated_daily_audit_manifest_mibibytes_per_shard": 2.484,
        },
        "fixity_boundaries": {
            "digest_algorithm": "sha256",
            "payload_read_policy": "bounded_quorum_audit_window",
            "repair_policy": "operator_reviewed_repair_candidates_only",
            "bagit_manifest_compatible": True,
            "warc_export_dependency": "WARC-Payload-Digest_recomputed_at_export_time",
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_replicator",
            "not_runtime_quorum_protocol",
            "not_lockss_poll_daemon",
            "not_repair_execution",
            "not_storage_inventory_reader",
            "not_warc_writer",
            "not_wacz_builder",
            "not_access_control_decision",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def test_capture_preservation_replica_quorum_plan_rejects_invalid_inputs() -> None:
    invalid_kwargs = [
        {"expected_payload_object_count": 0},
        {"average_payload_bytes": 0},
        {"replica_count": 1},
        {"tolerated_unavailable_replicas": -1},
        {"tolerated_unavailable_replicas": 4},
        {"quorum_audit_interval_days": 0},
        {"average_audit_row_bytes": 0},
        {"expected_repair_candidate_rate": -0.1},
        {"expected_repair_candidate_rate": 1.1},
        {"average_repair_queue_row_bytes": 0},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            capture_preservation_replica_quorum_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_capture_preservation_event_log_capacity_plan_sizes_premis_event_ledger() -> None:
    result = capture_preservation_event_log_capacity_plan(
        expected_preserved_object_count=1_000_000,
        average_events_per_object_per_year=8.5,
        retention_years=7,
        average_event_row_bytes=192,
        agent_count=32,
        average_agent_row_bytes=144,
        event_type_count=12,
        average_event_type_row_bytes=80,
        hot_partition_days=14,
        shard_count=64,
    )

    assert result == {
        "profile": "premis-archivematica-inspired-preservation-event-log-capacity-plan-v1",
        "source": "application.capture_manifest.capture_preservation_event_log_capacity_plan",
        "event_log_model": "append_only_compact_preservation_event_ledger",
        "expected_preserved_object_count": 1_000_000,
        "average_events_per_object_per_year": 8.5,
        "retention_years": 7,
        "average_event_row_bytes": 192,
        "estimated_annual_event_count": 8_500_000,
        "estimated_retained_event_count": 59_500_000,
        "estimated_annual_event_log_bytes": 1_632_000_000,
        "estimated_annual_event_log_gibibytes": 1.52,
        "estimated_retained_event_log_bytes": 11_424_000_000,
        "estimated_retained_event_log_tebibytes": 0.01,
        "daily_event_window": {
            "estimated_daily_event_count": 23_288,
            "estimated_daily_event_log_bytes": 4_471_296,
            "estimated_daily_event_log_mibibytes": 4.264,
            "hot_partition_days": 14,
            "estimated_hot_partition_event_count": 326_032,
            "estimated_hot_partition_bytes": 62_598_144,
            "estimated_hot_partition_mibibytes": 59.698,
        },
        "sharding": {
            "shard_count": 64,
            "partition_key": "event_day_plus_object_digest_prefix",
            "sort_key": "event_time_plus_preservation_event_id",
            "estimated_retained_events_per_shard": 929_688,
            "estimated_event_log_bytes_per_shard": 178_500_096,
            "estimated_event_log_mibibytes_per_shard": 170.231,
            "cold_export_policy": "compact_parquet_or_jsonl_by_event_day",
        },
        "premis_entity_mapping": {
            "object_entity": "payload_or_warc_or_wacz_or_manifest_object_digest",
            "event_entity": "append_only_preservation_action",
            "agent_entity": "software_operator_or_storage_backend_identifier",
            "rights_entity": "compact_access_retention_and_deletion_policy_reference",
        },
        "event_row_shape": {
            "keys": [
                "preservation_event_id",
                "event_day",
                "object_digest_prefix",
                "object_identifier_digest",
            ],
            "values": [
                "event_type",
                "event_datetime",
                "event_outcome",
                "event_detail_bucket",
                "linking_agent_identifier",
                "linking_object_identifier",
                "related_capture_kind",
                "related_capture_id",
                "artifact_kind",
                "artifact_id",
                "payload_digest_prefix",
                "object_size_bucket",
            ],
            "raw_url_persisted": False,
            "payload_persisted": False,
            "artifact_path_persisted": False,
            "raw_event_detail_persisted": False,
        },
        "event_type_registry": {
            "event_type_count": 12,
            "average_event_type_row_bytes": 80,
            "estimated_event_type_registry_bytes": 960,
            "controlled_vocabulary": [
                "ingestion",
                "message_digest_calculation",
                "fixity_check",
                "virus_check",
                "format_identification",
                "validation",
                "replication",
                "repair",
                "deletion_approval",
                "warc_export",
                "wacz_export",
                "revisit_reference_selection",
            ],
        },
        "agent_registry": {
            "agent_count": 32,
            "average_agent_row_bytes": 144,
            "estimated_agent_registry_bytes": 4608,
            "agent_identifier_policy": "stable_software_operator_or_storage_backend_digest",
            "operator_identity_persisted": False,
        },
        "preservation_event_boundaries": {
            "reference_model": "premis_object_event_agent_rights",
            "implementation_reference": "archivematica_premis_event_agent_metadata",
            "event_outcome_values": ["success", "failure", "warning", "skipped", "manual_review_required"],
            "append_policy": "append_only_after_capture_or_preservation_action_commit",
            "source_tables": [
                "get_captures",
                "post_captures",
                "capture_payload_digest_index",
                "artifact_storage_deletion_approvals",
                "artifact_storage_inventory_reports",
            ],
        },
        "limitations": [
            "capacity_plan_only",
            "contract_plan_only",
            "not_runtime_event_writer",
            "not_full_premis_store",
            "not_mets_writer",
            "not_format_registry",
            "not_rights_management_system",
            "not_payload_fixity_verifier",
            "not_repair_execution",
            "not_access_control_decision",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
            "raw_event_detail_not_returned",
            "operator_identity_not_returned",
        ],
    }


def test_capture_preservation_event_log_capacity_plan_rejects_invalid_inputs() -> None:
    invalid_kwargs = [
        {"expected_preserved_object_count": 0},
        {"average_events_per_object_per_year": 0},
        {"average_events_per_object_per_year": float("inf")},
        {"retention_years": 0},
        {"average_event_row_bytes": 0},
        {"agent_count": 0},
        {"average_agent_row_bytes": 0},
        {"event_type_count": 0},
        {"average_event_type_row_bytes": 0},
        {"hot_partition_days": 0},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            capture_preservation_event_log_capacity_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_record_capture_preservation_event_writes_compact_append_only_event_without_raw_identifiers() -> None:
    db = MagicMock()
    object_identifier = "https://example.com/raw/page.html"
    agent_identifier = "operator@example.com"
    digest = "a" * 64
    event_time = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)

    result = record_capture_preservation_event(
        db,
        event_type="fixity_check",
        event_outcome="success",
        object_identifier=object_identifier,
        event_detail_bucket="verified",
        event_id="preservation-event:test-1",
        event_time=event_time,
        object_digest=f"sha256:{digest}",
        payload_digest=digest,
        object_size_bytes=1025,
        linking_agent_identifier=agent_identifier,
        linking_object_identifier="capture:get:7",
        related_capture_kind="get",
        related_capture_id=7,
        artifact_kind="get",
        artifact_id=11,
    )

    row = db.add.call_args.args[0]
    assert isinstance(row, PreservationEventLog)
    assert row.event_key.startswith("preservation-event:")
    assert row.preservation_event_id == "preservation-event:test-1"
    assert row.event_day == "2026-05-24"
    assert row.event_type == "fixity_check"
    assert row.event_outcome == "success"
    assert row.event_detail_bucket == "verified"
    assert row.object_identifier_hash_prefix == hashlib.sha256(object_identifier.encode("utf-8")).hexdigest()[:16]
    assert row.object_digest_prefix == digest[:16]
    assert row.payload_digest_prefix == digest[:16]
    assert row.object_size_bucket == "2KiB"
    assert row.linking_agent_identifier_hash_prefix == hashlib.sha256(agent_identifier.encode("utf-8")).hexdigest()[:16]
    assert row.related_capture_kind == "get"
    assert row.related_capture_id == 7
    assert row.artifact_kind == "get"
    assert row.artifact_id == 11
    assert row.event_json["raw_object_identifier_persisted"] is False
    assert row.event_json["payload_bytes_persisted"] is False
    db.commit.assert_called_once_with()
    db.refresh.assert_called_once_with(row)
    assert result["profile"] == "premis-inspired-compact-preservation-event-log-write-v1"
    assert result["event_log_policy"]["append_only"] is True
    assert result["event_log_policy"]["object_identifier_stored_as_hash"] is True
    assert "compact_preservation_event_writer" in result["limitations"]
    serialized = json.dumps(result, sort_keys=True) + json.dumps(row.event_json, sort_keys=True)
    assert object_identifier not in serialized
    assert agent_identifier not in serialized
    assert "raw/page.html" not in serialized


def test_record_capture_preservation_event_rejects_invalid_input_without_write() -> None:
    db = MagicMock()

    with pytest.raises(ValueError, match="event_outcome must be one of"):
        record_capture_preservation_event(
            db,
            event_type="fixity_check",
            event_outcome="maybe",
            object_identifier="object-a",
        )

    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_capture_revisit_candidate_profile_prefers_persisted_digest_index() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        artifact_id=99,
        http_status=200,
        content_type_code=12,
        finished_at=finished_at,
        final_url="https://example.com/current",
        is_deleted=False,
    )
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/current.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            GetArtifact: _ModelQuery(one=artifact),
            (GetCapture, GetArtifact): _ModelQuery(rows=[]),
            (PostCapture, GetArtifact): _ModelQuery(rows=[]),
        }
    )
    indexed_reference = SimpleNamespace(
        as_reference=lambda: {
            "kind": "get",
            "id": 3,
            "artifact_id": 55,
            "payload_digest": "sha256:" + "a" * 64,
            "content_length": 1234,
            "content_type_code": 12,
            "finished_at": "2026-05-10T08:00:00+00:00",
        }
    )

    with patch(
        "webarchiver.application.capture_manifest.payload_digest_index_reference_matches",
        return_value=[indexed_reference],
    ) as mock_index:
        result = capture_revisit_candidate_profile(db, capture_kind="get", capture_id=7, limit=5)

    mock_index.assert_called_once()
    assert result is not None
    assert result["status"] == "revisit_candidate"
    assert result["source"] == "capture_payload_digest_index"
    assert result["reference_captures"] == [indexed_reference.as_reference()]
    assert "persisted_payload_digest_index_metadata_only" in result["limitations"]


def test_capture_revisit_candidate_profile_rolls_back_and_falls_back_when_digest_index_unavailable() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    reference_finished_at = datetime(2026, 5, 10, 8, 0, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        artifact_id=99,
        http_status=200,
        content_type_code=12,
        finished_at=finished_at,
        final_url="https://example.com/current",
        is_deleted=False,
    )
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/current.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    reference_capture = SimpleNamespace(
        id=3,
        artifact_id=55,
        http_status=200,
        content_type_code=12,
        finished_at=reference_finished_at,
        final_url="https://example.com/reference",
        is_deleted=False,
    )
    reference_artifact = SimpleNamespace(
        id=55,
        storage_path="get-artifacts/reference.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            GetArtifact: _ModelQuery(one=artifact),
            (GetCapture, GetArtifact): _ModelQuery(rows=[(capture, artifact), (reference_capture, reference_artifact)]),
            (PostCapture, GetArtifact): _ModelQuery(rows=[]),
        }
    )
    db.rollback = MagicMock()

    with patch(
        "webarchiver.application.capture_manifest.payload_digest_index_reference_matches",
        side_effect=SQLAlchemyError("index relation missing"),
    ):
        result = capture_revisit_candidate_profile(db, capture_kind="get", capture_id=7, limit=5)

    db.rollback.assert_called_once_with()
    assert result is not None
    assert result["status"] == "revisit_candidate"
    assert result["source"] == "capture_response_artifact_digest"
    assert "payload_digest_index_unavailable" in result["limitations"]
    assert "artifact_table_scan_fallback" in result["limitations"]


def _query_returning(row):
    query = MagicMock()
    query.filter.return_value.one_or_none.return_value = row
    return query


def test_capture_payload_dedupe_plan_sizes_revisit_digest_index_for_web_scale() -> None:
    result = capture_payload_dedupe_plan(
        expected_capture_count=100_000_000_000,
        average_payload_bytes=65_536,
        duplicate_payload_rate=0.6,
        shard_count=1024,
    )

    assert result["profile"] == "warc-revisit-content-addressed-payload-dedupe-plan-v1"
    assert result["dedupe_model"] == "payload_digest_index_plus_warc_revisit_records"
    assert result["raw_payload_bytes"] == 6_553_600_000_000_000
    assert result["raw_payload_pebibytes"] == 5.821
    assert result["deduplicated_payload_bytes"] == 3_932_160_000_000_000
    assert result["deduplicated_payload_pebibytes"] == 3.492
    assert result["unique_payload_bytes"] == 2_621_440_000_000_000
    assert result["unique_payload_pebibytes"] == 2.328
    assert result["digest_index"] == {
        "digest_algorithm": "sha256",
        "row_bytes": 48,
        "total_index_bytes": 4_800_000_000_000,
        "total_index_tebibytes": 4.366,
        "shard_count": 1024,
        "per_shard_capture_count": 97_656_250,
        "per_shard_index_bytes": 4_687_500_000,
        "per_shard_index_gibibytes": 4.366,
        "key_fields": ["payload_digest", "content_length_bucket", "content_type_bucket"],
    }
    assert result["revisit_record_plan"] == {
        "warc_type": "revisit",
        "payload_persisted": False,
        "reference_fields": ["WARC-Refers-To", "WARC-Refers-To-Target-URI", "WARC-Refers-To-Date"],
        "payload_digest_field": "WARC-Payload-Digest",
    }
    assert "not_runtime_deduplication_store" in result["limitations"]
    assert "not_payload_byte_compare" in result["limitations"]


def test_capture_warc_revisit_savings_plan_estimates_record_overhead_and_net_storage_saved() -> None:
    result = capture_warc_revisit_savings_plan(
        expected_capture_count=100_000_000_000,
        average_payload_bytes=65_536,
        duplicate_payload_rate=0.6,
        average_revisit_record_bytes=96,
        shard_count=4096,
    )

    assert result == {
        "profile": "warcio-warc-revisit-storage-savings-plan-v1",
        "source": "application.capture_manifest.capture_warc_revisit_savings_plan",
        "savings_model": "identical_payload_digest_revisit_records_replace_duplicate_payload_bytes",
        "expected_capture_count": 100_000_000_000,
        "average_payload_bytes": 65_536,
        "duplicate_payload_rate": 0.6,
        "estimated_revisit_record_count": 60_000_000_000,
        "estimated_unique_payload_record_count": 40_000_000_000,
        "raw_payload_bytes": 6_553_600_000_000_000,
        "raw_payload_pebibytes": 5.821,
        "gross_payload_bytes_saved": 3_932_160_000_000_000,
        "gross_payload_pebibytes_saved": 3.492,
        "average_revisit_record_bytes": 96,
        "estimated_revisit_record_bytes": 5_760_000_000_000,
        "estimated_revisit_record_tebibytes": 5.239,
        "net_payload_bytes_saved": 3_926_400_000_000_000,
        "net_payload_pebibytes_saved": 3.487,
        "sharding": {
            "shard_count": 4096,
            "partition_key": "payload_digest_prefix_plus_capture_day",
            "estimated_revisit_records_per_shard": 14_648_438,
            "estimated_revisit_record_bytes_per_shard": 1_406_250_048,
            "estimated_revisit_record_mibibytes_per_shard": 1341.105,
        },
        "revisit_record_shape": {
            "keys": ["payload_digest_prefix", "payload_digest", "capture_timestamp", "capture_kind", "capture_id"],
            "values": ["refers_to_record_id", "refers_to_target_uri_hash", "refers_to_date", "content_length_bucket"],
            "warc_type": "revisit",
            "revisit_profile": "http://netpreserve.org/warc/1.1/revisit/identical-payload-digest",
            "payload_persisted": False,
            "raw_url_persisted": False,
        },
        "export_boundaries": {
            "selection_source": "capture_payload_digest_index_or_bounded_revisit_candidate_profile",
            "payload_validation": "export_recomputes_WARC-Payload-Digest_before_revisit_record",
            "fallback": "write_response_record_when_reference_evidence_is_missing_or_invalid",
            "access_control": "unchanged_by_revisit_savings_plan",
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_deduplication_store",
            "not_payload_byte_compare",
            "not_warc_writer",
            "not_wacz_builder",
            "not_access_control_decision",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def test_capture_warc_revisit_savings_plan_rejects_invalid_inputs() -> None:
    invalid_kwargs = [
        {"expected_capture_count": 0},
        {"average_payload_bytes": 0},
        {"duplicate_payload_rate": -0.1},
        {"duplicate_payload_rate": 1},
        {"average_revisit_record_bytes": 0},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            capture_warc_revisit_savings_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_capture_archive_proxy_capture_plan_sizes_warcprox_style_browser_traffic_capture() -> None:
    result = capture_archive_proxy_capture_plan(
        expected_browser_capture_count=1_000_000_000,
        average_network_exchange_count=80,
        average_http_record_bytes=16_384,
        average_proxy_metadata_row_bytes=192,
        warc_segment_target_bytes=1_073_741_824,
        shard_count=4096,
    )

    assert result["profile"] == "warcprox-inspired-archive-proxy-capture-plan-v1"
    assert result["source"] == "application.capture_manifest.capture_archive_proxy_capture_plan"
    assert result["capture_model"] == "browser_driver_network_via_archive_proxy_warc_writer"
    assert result["estimated_proxy_exchange_count"] == 80_000_000_000
    assert result["estimated_warc_payload_bytes"] == 1_310_720_000_000_000
    assert result["estimated_warc_payload_pebibytes"] == 1.164
    assert result["estimated_proxy_metadata_bytes"] == 15_360_000_000_000
    assert result["estimated_proxy_metadata_tebibytes"] == 13.97
    assert result["estimated_warc_segment_count"] == 1_220_704
    assert result["sharding"] == {
        "shard_count": 4096,
        "partition_key": "capture_day_plus_browser_capture_id_hash",
        "estimated_exchange_count_per_shard": 19_531_250,
        "estimated_proxy_metadata_bytes_per_shard": 3_750_000_000,
        "estimated_proxy_metadata_gibibytes_per_shard": 3.492,
        "estimated_warc_segments_per_shard": 299,
    }
    assert result["archive_proxy_capture_contract"]["reference_model"] == "warcprox_browser_traffic_proxy_warc_writer"
    assert result["archive_proxy_capture_contract"]["warc_record_policy"] == [
        "warcinfo",
        "request",
        "response",
        "revisit",
    ]
    assert result["proxy_metadata_row_shape"]["raw_url_persisted"] is False
    assert result["proxy_metadata_row_shape"]["payload_bytes_persisted_in_metadata"] is False
    assert result["current_runtime_mapping"] == {
        "archive_proxy": "not_configured",
        "current_warc_source": "persisted_capture_artifacts",
        "current_export_boundary": "export_warc_recomputes_payload_digest_from_artifact_bytes",
        "current_dependency_qa": "manifest_artifact_dependency_index",
    }
    assert "manual_archive_proxy_capability_flag" in result["migration_requirements"]
    assert "not_warcprox_runtime" in result["limitations"]
    assert "payload_bytes_not_read" in result["limitations"]


def test_capture_archive_proxy_capture_plan_rejects_invalid_inputs() -> None:
    invalid_kwargs = [
        {"expected_browser_capture_count": 0},
        {"average_network_exchange_count": 0},
        {"average_http_record_bytes": 0},
        {"average_proxy_metadata_row_bytes": 0},
        {"warc_segment_target_bytes": 0},
        {"shard_count": 0},
        {"expected_browser_capture_count": True},
    ]

    for kwargs in invalid_kwargs:
        with pytest.raises(ValueError):
            capture_archive_proxy_capture_plan(**kwargs)


def test_capture_payload_digest_index_key_compacts_digest_without_raw_url_or_payload() -> None:
    result = capture_payload_digest_index_key(
        payload_digest="SHA256:" + "a" * 64,
        content_length=65_537,
        content_type="Text/HTML; charset=utf-8",
        shard_count=1024,
    )

    assert result == {
        "profile": "warc-revisit-payload-digest-index-key-v1",
        "digest_algorithm": "sha256",
        "payload_digest": "sha256:" + "a" * 64,
        "digest_prefix": "aaaaaaaaaaaaaaaa",
        "shard_count": 1024,
        "shard_id": 682,
        "content_length": 65_537,
        "content_length_bucket_bytes": 131_072,
        "content_length_bucket": "128KiB",
        "content_type_bucket": "text/html",
        "index_key": "shard=0682|digest=aaaaaaaaaaaaaaaa|len=128KiB|type=text/html",
        "raw_url_persisted": False,
        "payload_persisted": False,
        "limitations": [
            "diagnostic_index_key_only",
            "not_runtime_lookup",
            "not_payload_integrity_verification",
            "not_access_control_decision",
        ],
    }


def test_capture_payload_reuse_observation_profile_summarizes_digest_clusters_without_raw_paths() -> None:
    duplicate_hash = "a" * 64
    unique_hash = "b" * 64
    get_rows = [
        SimpleNamespace(id=11, content_hash=duplicate_hash, size_bytes=1024, content_type_code=10, storage_path="/raw/a"),
        SimpleNamespace(id=12, content_hash=unique_hash, size_bytes=2048, content_type_code=11, storage_path="/raw/b"),
    ]
    post_rows = [
        SimpleNamespace(id=21, content_hash=duplicate_hash, size_bytes=1024, content_type_code=10, storage_path="/raw/c")
    ]
    get_query = MagicMock()
    get_query.filter.return_value.order_by.return_value.limit.return_value.all.return_value = get_rows
    post_query = MagicMock()
    post_query.filter.return_value.order_by.return_value.limit.return_value.all.return_value = post_rows
    db = MagicMock()
    db.query.side_effect = [get_query, post_query]

    result = capture_payload_reuse_observation_profile(db, limit=100)

    assert result == {
        "profile": "warc-revisit-payload-reuse-observation-profile-v1",
        "source": "get_artifacts_post_artifacts_content_hash_sample",
        "input_artifact_count": 3,
        "distinct_payload_digest_count": 2,
        "duplicate_payload_digest_count": 1,
        "duplicate_artifact_count": 1,
        "observed_payload_bytes": 4096,
        "dedupe_candidate_bytes": 1024,
        "observed_duplicate_artifact_rate": 0.33,
        "observed_dedupe_candidate_byte_rate": 0.25,
        "top_duplicate_payload_limit": 10,
        "top_duplicate_payload_count": 1,
        "top_duplicate_payload_truncated": False,
        "top_duplicate_payloads": [
            {
                "payload_digest_prefix": "sha256:" + ("a" * 16),
                "artifact_count": 2,
                "content_length": 1024,
                "content_type_code": 10,
                "dedupe_candidate_bytes": 1024,
            }
        ],
        "limitations": [
            "compact_profile_only",
            "bounded_artifact_sample_only",
            "digest_match_only",
            "not_payload_byte_compare",
            "not_runtime_deduplication_decision",
            "not_runtime_deduplication_store",
            "raw_url_not_returned",
            "artifact_paths_not_returned",
            "payload_bytes_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "/raw/" not in dumped
    assert duplicate_hash not in dumped


def test_capture_payload_reuse_observation_profile_marks_top_duplicates_truncated() -> None:
    get_rows = []
    post_rows = []
    for index in range(12):
        digest = f"{index:064x}"
        size = 1000 + index
        get_rows.append(
            SimpleNamespace(id=100 + index, content_hash=digest, size_bytes=size, content_type_code=10, storage_path="/raw/get")
        )
        post_rows.append(
            SimpleNamespace(id=200 + index, content_hash=digest, size_bytes=size, content_type_code=10, storage_path="/raw/post")
        )
    get_query = MagicMock()
    get_query.filter.return_value.order_by.return_value.limit.return_value.all.return_value = get_rows
    post_query = MagicMock()
    post_query.filter.return_value.order_by.return_value.limit.return_value.all.return_value = post_rows
    db = MagicMock()
    db.query.side_effect = [get_query, post_query]

    result = capture_payload_reuse_observation_profile(db, limit=100)

    assert result["duplicate_payload_digest_count"] == 12
    assert result["top_duplicate_payload_limit"] == 10
    assert result["top_duplicate_payload_count"] == 10
    assert result["top_duplicate_payload_truncated"] is True
    assert [item["content_length"] for item in result["top_duplicate_payloads"]] == list(range(1011, 1001, -1))
    dumped = json.dumps(result)
    assert "/raw/" not in dumped
    assert f"{11:064x}" not in dumped


def test_capture_payload_digest_index_observation_profile_summarizes_index_metadata_only() -> None:
    rows = [
        SimpleNamespace(
            id=4,
            payload_digest="sha256:" + "a" * 64,
            digest_prefix="a" * 16,
            shard_id=7,
            content_length=1024,
            content_length_bucket_bytes=1024,
            content_type_code=12,
        ),
        SimpleNamespace(
            id=3,
            payload_digest="sha256:" + "a" * 64,
            digest_prefix="a" * 16,
            shard_id=7,
            content_length=1024,
            content_length_bucket_bytes=1024,
            content_type_code=12,
        ),
        SimpleNamespace(
            id=2,
            payload_digest="sha256:" + "b" * 64,
            digest_prefix="b" * 16,
            shard_id=3,
            content_length=2048,
            content_length_bucket_bytes=2048,
            content_type_code=13,
        ),
        SimpleNamespace(
            id=1,
            payload_digest="sha256:" + "c" * 64,
            digest_prefix="broken-prefix",
            shard_id=2,
            content_length=512,
            content_length_bucket_bytes=512,
            content_type_code=14,
        ),
    ]
    query = MagicMock()
    query.order_by.return_value.limit.return_value.all.return_value = rows
    db = MagicMock()
    db.query.return_value = query

    result = capture_payload_digest_index_observation_profile(db, limit=100)

    assert result == {
        "profile": "warc-revisit-payload-digest-index-observation-profile-v1",
        "source": "capture_payload_digest_index_recent_sample",
        "input_index_row_count": 4,
        "usable_index_row_count": 3,
        "malformed_index_row_count": 1,
        "distinct_payload_digest_count": 2,
        "duplicate_payload_digest_count": 1,
        "duplicate_index_row_count": 1,
        "observed_duplicate_index_row_rate": 0.33,
        "top_duplicate_payload_limit": 10,
        "top_duplicate_payload_count": 1,
        "top_duplicate_payload_truncated": False,
        "top_duplicate_payloads": [
            {
                "payload_digest_prefix": "sha256:" + ("a" * 16),
                "index_row_count": 2,
                "content_length": 1024,
                "content_type_code": 12,
                "dedupe_candidate_bytes": 1024,
            }
        ],
        "top_shard_limit": 10,
        "top_shards": [{"shard_id": 7, "index_row_count": 2}, {"shard_id": 3, "index_row_count": 1}],
        "content_length_buckets": [
            {"content_length_bucket_bytes": 1024, "content_length_bucket": "1KiB", "index_row_count": 2},
            {"content_length_bucket_bytes": 2048, "content_length_bucket": "2KiB", "index_row_count": 1},
        ],
        "limitations": [
            "compact_profile_only",
            "bounded_payload_digest_index_sample_only",
            "index_metadata_only",
            "digest_match_only",
            "not_payload_byte_compare",
            "not_runtime_deduplication_decision",
            "not_runtime_deduplication_store",
            "raw_url_not_returned",
            "artifact_paths_not_returned",
            "payload_bytes_not_returned",
        ],
    }


def test_capture_payload_digest_index_observation_profile_rejects_invalid_limit() -> None:
    with pytest.raises(ValueError):
        capture_payload_digest_index_observation_profile(MagicMock(), limit=False)


def test_capture_content_seen_observation_profile_summarizes_digest_reuse_without_raw_urls() -> None:
    rows = [
        SimpleNamespace(
            id=5,
            payload_digest="sha256:" + "a" * 64,
            digest_prefix="a" * 16,
            shard_id=7,
            content_length=1024,
            content_type_code=12,
            capture_kind="get",
        ),
        SimpleNamespace(
            id=4,
            payload_digest="sha256:" + "a" * 64,
            digest_prefix="a" * 16,
            shard_id=7,
            content_length=1024,
            content_type_code=12,
            capture_kind="post",
        ),
        SimpleNamespace(
            id=3,
            payload_digest="sha256:" + "b" * 64,
            digest_prefix="b" * 16,
            shard_id=3,
            content_length=2048,
            content_type_code=13,
            capture_kind="get",
        ),
        SimpleNamespace(
            id=2,
            payload_digest="sha256:" + "c" * 64,
            digest_prefix="broken-prefix",
            shard_id=2,
            content_length=512,
            content_type_code=14,
            capture_kind="get",
            final_url="https://private.example.com/secret",
        ),
    ]
    query = MagicMock()
    query.order_by.return_value.limit.return_value.all.return_value = rows
    db = MagicMock()
    db.query.return_value = query

    result = capture_content_seen_observation_profile(db, limit=100)

    assert result == {
        "profile": "mercator-warc-revisit-inspired-content-seen-observation-profile-v1",
        "source": "capture_payload_digest_index_recent_sample",
        "input_index_row_count": 4,
        "usable_index_row_count": 3,
        "malformed_index_row_count": 1,
        "distinct_content_digest_count": 2,
        "reusable_content_digest_count": 1,
        "reusable_content_seen_row_count": 2,
        "observed_payload_bytes": 4096,
        "content_seen_reuse_rate": 0.5,
        "top_content_seen_digest_limit": 10,
        "top_content_seen_digest_count": 1,
        "top_content_seen_digest_truncated": False,
        "top_content_seen_digests": [
            {
                "payload_digest_prefix": "sha256:" + ("a" * 16),
                "content_seen_count": 2,
                "capture_kind_counts": {"get": 1, "post": 1},
                "content_length_min": 1024,
                "content_length_max": 1024,
                "content_type_codes": ["12"],
                "shard_ids": [7],
                "content_seen_status": "reusable_payload_digest",
            }
        ],
        "top_shard_limit": 10,
        "top_shards": [{"shard_id": 7, "content_seen_row_count": 2}, {"shard_id": 3, "content_seen_row_count": 1}],
        "content_type_code_counts": [
            {"content_type_code": 12, "content_seen_row_count": 2},
            {"content_type_code": 13, "content_seen_row_count": 1},
        ],
        "content_seen_boundaries": {
            "content_seen_key": "sha256_payload_digest_plus_content_length",
            "url_seen_boundary": "separate_canonical_url_seen_filter_or_store",
            "warc_revisit_reference": "identical_payload_digest_revisit_candidate_evidence",
            "payload_byte_compare_required_before_runtime_deduplication": True,
            "raw_url_persisted": False,
            "payload_bytes_persisted": False,
            "artifact_path_persisted": False,
        },
        "limitations": [
            "compact_profile_only",
            "bounded_payload_digest_index_sample_only",
            "index_metadata_only",
            "content_seen_observation_only",
            "not_url_seen_store",
            "not_runtime_content_seen_store",
            "not_payload_byte_compare",
            "not_runtime_deduplication_decision",
            "not_warc_revisit_decision",
            "raw_url_not_returned",
            "artifact_paths_not_returned",
            "payload_bytes_not_returned",
        ],
    }
    dumped = json.dumps(result, sort_keys=True)
    assert "https://private.example.com" not in dumped
    assert "secret" not in dumped


def test_capture_content_seen_observation_profile_rejects_invalid_limit() -> None:
    with pytest.raises(ValueError):
        capture_content_seen_observation_profile(MagicMock(), limit=False)


def test_capture_http_validator_coverage_profile_summarizes_validators_without_raw_values() -> None:
    captured_at = datetime(2026, 5, 23, 12, 0, tzinfo=UTC)
    get_capture_rows = [
        SimpleNamespace(
            id=7,
            artifact_id=70,
            http_status=200,
            content_type_code=12,
            response_headers_json={
                "ETag": "secret-etag-value",
                "Last-Modified": "Sat, 23 May 2026 10:00:00 GMT",
                "Cache-Control": "max-age=60",
            },
            final_url="https://private.example.com/secret",
            finished_at=captured_at,
        ),
        SimpleNamespace(
            id=6,
            artifact_id=71,
            http_status=304,
            content_type_code=12,
            response_headers_json={},
            final_url="https://private.example.com/not-modified",
            finished_at=datetime(2026, 5, 23, 11, 0, tzinfo=UTC),
        ),
    ]
    post_capture_rows = [
        SimpleNamespace(
            id=3,
            response_artifact_id=30,
            http_status=200,
            content_type_code=13,
            response_headers_json={"x-template": "secret-header-value"},
            final_url="https://private.example.com/post",
            finished_at=datetime(2026, 5, 23, 9, 0, tzinfo=UTC),
        )
    ]
    get_artifacts = [SimpleNamespace(id=70, content_hash="a" * 64, storage_path="/raw/get")]
    post_artifacts = [SimpleNamespace(id=30, content_hash="b" * 64, storage_path="/raw/post")]
    get_capture_query = MagicMock()
    get_capture_query.filter.return_value.order_by.return_value.limit.return_value.all.return_value = get_capture_rows
    post_capture_query = MagicMock()
    post_capture_query.filter.return_value.order_by.return_value.limit.return_value.all.return_value = post_capture_rows
    get_artifact_query = MagicMock()
    get_artifact_query.filter.return_value.all.return_value = get_artifacts
    post_artifact_query = MagicMock()
    post_artifact_query.filter.return_value.all.return_value = post_artifacts
    db = MagicMock()
    db.query.side_effect = [get_capture_query, post_capture_query, get_artifact_query, post_artifact_query]

    result = capture_http_validator_coverage_profile(db, limit=100)

    assert result == {
        "profile": "norconex-nutch-inspired-capture-http-validator-coverage-profile-v1",
        "source": "recent_get_post_capture_response_header_metadata",
        "sample": {
            "requested_limit": 100,
            "bounded_limit": 100,
            "capture_count": 3,
            "get_capture_count": 2,
            "post_capture_count": 1,
            "capture_profile_count": 3,
            "capture_profile_truncated": False,
        },
        "validator_coverage": {
            "status": "validator_ready",
            "validator_ready_capture_count": 1,
            "etag_capture_count": 1,
            "last_modified_capture_count": 1,
            "both_validator_capture_count": 1,
            "cache_control_capture_count": 1,
            "payload_digest_capture_count": 2,
            "not_modified_capture_count": 1,
            "validator_ready_rate": 0.3333,
            "payload_digest_coverage_rate": 0.6667,
            "status_bucket_counts": {"not_modified": 1, "success": 2},
            "readiness_counts": {
                "conditional_refetch_ready": 1,
                "not_modified_observed": 1,
                "payload_digest_only": 1,
            },
        },
        "capture_profile_limit": 100,
        "capture_profiles": [
            {
                "capture_kind": "get",
                "capture_id": 7,
                "captured_at": "2026-05-23T12:00:00+00:00",
                "http_status_bucket": "success",
                "content_type_code": 12,
                "etag_present": True,
                "last_modified_present": True,
                "cache_control_present": True,
                "payload_digest_present": True,
                "payload_digest_prefix": "sha256:" + ("a" * 16),
                "validator_readiness_status": "conditional_refetch_ready",
                "raw_url_persisted": False,
                "raw_header_values_returned": False,
                "payload_bytes_returned": False,
            },
            {
                "capture_kind": "get",
                "capture_id": 6,
                "captured_at": "2026-05-23T11:00:00+00:00",
                "http_status_bucket": "not_modified",
                "content_type_code": 12,
                "etag_present": False,
                "last_modified_present": False,
                "cache_control_present": False,
                "payload_digest_present": False,
                "payload_digest_prefix": None,
                "validator_readiness_status": "not_modified_observed",
                "raw_url_persisted": False,
                "raw_header_values_returned": False,
                "payload_bytes_returned": False,
            },
            {
                "capture_kind": "post",
                "capture_id": 3,
                "captured_at": "2026-05-23T09:00:00+00:00",
                "http_status_bucket": "success",
                "content_type_code": 13,
                "etag_present": False,
                "last_modified_present": False,
                "cache_control_present": False,
                "payload_digest_present": True,
                "payload_digest_prefix": "sha256:" + ("b" * 16),
                "validator_readiness_status": "payload_digest_only",
                "raw_url_persisted": False,
                "raw_header_values_returned": False,
                "payload_bytes_returned": False,
            },
        ],
        "validator_contract": {
            "entity_key": "capture_kind_plus_capture_id",
            "validator_sources": ["response_headers_json.etag", "response_headers_json.last-modified"],
            "future_conditional_request_headers": ["If-None-Match", "If-Modified-Since"],
            "content_change_signal": "payload_digest_or_http_304_not_modified",
            "raw_url_persisted": False,
            "raw_header_values_persisted": False,
            "payload_bytes_persisted": False,
        },
        "limitations": [
            "compact_profile_only",
            "bounded_recent_captures_only",
            "not_conditional_fetch_runtime",
            "not_http_validator_store",
            "not_adaptive_fetchschedule_runtime",
            "not_ready_queue_mutation",
            "not_frontier_claim",
            "not_content_change_detector",
            "raw_urls_not_returned",
            "raw_header_values_not_returned",
            "payload_bytes_not_read",
            "payload_bytes_not_returned",
        ],
    }
    dumped = json.dumps(result, sort_keys=True)
    assert "secret-etag-value" not in dumped
    assert "secret-header-value" not in dumped
    assert "https://private.example.com" not in dumped
    assert "/raw/" not in dumped
    assert "a" * 64 not in dumped
    assert "b" * 64 not in dumped


def test_capture_http_validator_coverage_profile_rejects_invalid_limit() -> None:
    with pytest.raises(ValueError):
        capture_http_validator_coverage_profile(MagicMock(), limit=False)


def test_capture_wacz_package_index_plan_sizes_multi_capture_components() -> None:
    result = capture_wacz_package_index_plan(
        expected_capture_count=100_000_000_000,
        average_cdxj_record_bytes=220,
        average_page_record_bytes=160,
        captures_per_warc_file=1_000_000,
        shard_count=1024,
    )

    assert result["profile"] == "wacz-multi-capture-package-index-plan-v1"
    assert result["source"] == "application.capture_manifest.capture_wacz_package_index_plan"
    assert result["package_model"] == "multi_capture_wacz_archive_plus_cdxj_pages_datapackage"
    assert result["expected_capture_count"] == 100_000_000_000
    assert result["archive_files"]["warc_file_count"] == 100_000
    assert result["archive_files"]["captures_per_warc_file"] == 1_000_000
    assert result["cdxj_index"]["path"] == "indexes/index.cdxj"
    assert result["cdxj_index"]["estimated_bytes"] == 22_000_000_000_000
    assert result["cdxj_index"]["estimated_tebibytes"] == 20.009
    assert result["cdxj_index"]["per_shard_capture_count"] == 97_656_250
    assert result["cdxj_index"]["per_shard_estimated_bytes"] == 21_484_375_000
    assert result["pages_manifest"]["path"] == "pages/pages.jsonl"
    assert result["pages_manifest"]["estimated_bytes"] == 16_000_000_000_000
    assert result["datapackage_manifest"]["path"] == "datapackage.json"
    assert result["datapackage_manifest"]["resource_count"] == 100_002
    assert result["datapackage_digest"]["path"] == "datapackage-digest.json"
    assert result["raw_payload_persisted"] is False
    assert result["limitations"] == [
        "capacity_plan_only",
        "not_multi_capture_wacz_builder",
        "not_global_cdx_server",
        "not_zip64_validation",
        "not_access_control_decision",
    ]


def test_capture_wacz_package_index_plan_rejects_invalid_capacity_inputs() -> None:
    invalid_cases = [
        {"expected_capture_count": 0, "average_cdxj_record_bytes": 220},
        {"expected_capture_count": True, "average_cdxj_record_bytes": 220},
        {"expected_capture_count": 1, "average_cdxj_record_bytes": 0},
        {"expected_capture_count": 1, "average_cdxj_record_bytes": True},
        {"expected_capture_count": 1, "average_cdxj_record_bytes": 220, "average_page_record_bytes": 0},
        {"expected_capture_count": 1, "average_cdxj_record_bytes": 220, "captures_per_warc_file": 0},
        {"expected_capture_count": 1, "average_cdxj_record_bytes": 220, "shard_count": 0},
    ]

    for params in invalid_cases:
        try:
            capture_wacz_package_index_plan(**params)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {params}")


def test_capture_wacz_cdxj_shard_index_plan_sizes_replay_lookup_metadata() -> None:
    result = capture_wacz_cdxj_shard_index_plan(
        expected_capture_count=100_000_000_000,
        average_cdxj_record_bytes=220,
        average_urlkey_bytes=64,
        shard_count=4096,
        latest_pointer_rate=0.2,
    )

    assert result == {
        "profile": "pywb-outbackcdx-inspired-wacz-cdxj-shard-index-plan-v1",
        "source": "application.capture_manifest.capture_wacz_cdxj_shard_index_plan",
        "index_model": "partitioned_cdxj_urlkey_time_lookup_plus_optional_latest_pointer",
        "expected_capture_count": 100_000_000_000,
        "average_cdxj_record_bytes": 220,
        "average_urlkey_bytes": 64,
        "shard_count": 4096,
        "latest_pointer_rate": 0.2,
        "estimated_cdxj_bytes": 22_000_000_000_000,
        "estimated_cdxj_tebibytes": 20.009,
        "estimated_latest_pointer_count": 20_000_000_000,
        "estimated_latest_pointer_bytes": 2_240_000_000_000,
        "estimated_latest_pointer_tebibytes": 2.037,
        "sharding": {
            "partition_key": "surt_urlkey_hash_prefix",
            "sort_key": "urlkey_plus_capture_timestamp_desc",
            "shard_count": 4096,
            "estimated_records_per_shard": 24_414_063,
            "estimated_cdxj_bytes_per_shard": 5_371_093_860,
            "estimated_cdxj_gibibytes_per_shard": 5.002,
            "estimated_latest_pointers_per_shard": 4_882_813,
        },
        "lookup_boundaries": {
            "timegate_lookup": "urlkey_exact_or_prefix_plus_nearest_timestamp",
            "timemap_lookup": "urlkey_exact_or_prefix_range_scan",
            "latest_pointer_lookup": "optional_urlkey_latest_capture_pointer",
            "record_locator_source": "wacz_cdxj_record_offsets_after_package_build",
            "query_fanout_policy": "single_urlkey_shard_for_exact_lookup_bounded_prefix_fanout_for_prefix_lookup",
        },
        "row_shape": {
            "keys": ["urlkey_hash_prefix", "urlkey", "capture_timestamp", "capture_kind", "capture_id"],
            "metadata": ["status", "mime", "payload_digest", "warc_filename", "warc_record_offset", "warc_record_length"],
            "raw_url_persisted": False,
            "payload_persisted": False,
            "artifact_path_persisted": False,
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_cdx_server",
            "not_outbackcdx_cluster",
            "not_wacz_builder",
            "not_warc_record_locator_source_of_truth",
            "not_access_control_decision",
            "raw_urls_not_returned",
            "payload_bytes_not_read",
            "artifact_paths_not_returned",
        ],
    }


def test_capture_wacz_cdxj_shard_index_plan_rejects_invalid_inputs() -> None:
    invalid_cases = [
        {"expected_capture_count": 0},
        {"average_cdxj_record_bytes": 0},
        {"average_urlkey_bytes": 0},
        {"shard_count": 0},
        {"latest_pointer_rate": -0.1},
        {"latest_pointer_rate": 1.1},
    ]

    for params in invalid_cases:
        try:
            capture_wacz_cdxj_shard_index_plan(**params)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {params}")


def test_capture_warc_segment_index_plan_sizes_record_locator_metadata() -> None:
    result = capture_warc_segment_index_plan(
        expected_capture_count=100_000_000_000,
        average_records_per_capture=2,
        captures_per_warc_segment=1_000_000,
        average_segment_locator_row_bytes=144,
        shard_count=4096,
    )

    assert result == {
        "profile": "warcio-outbackcdx-inspired-warc-segment-index-plan-v1",
        "source": "application.capture_manifest.capture_warc_segment_index_plan",
        "index_model": "warc_segment_file_plus_record_locator_index",
        "expected_capture_count": 100_000_000_000,
        "average_records_per_capture": 2,
        "estimated_warc_record_count": 200_000_000_000,
        "captures_per_warc_segment": 1_000_000,
        "estimated_warc_segment_count": 100_000,
        "average_segment_locator_row_bytes": 144,
        "estimated_locator_index_bytes": 28_800_000_000_000,
        "estimated_locator_index_tebibytes": 26.193,
        "sharding": {
            "shard_count": 4096,
            "partition_key": "warc_segment_id_hash_prefix",
            "estimated_records_per_shard": 48_828_125,
            "estimated_locator_bytes_per_shard": 7_031_250_000,
            "estimated_locator_gibibytes_per_shard": 6.548,
        },
        "segment_row_shape": {
            "keys": ["warc_segment_id", "record_ordinal"],
            "metadata": [
                "capture_kind",
                "capture_id",
                "warc_type",
                "warc_record_id",
                "warc_filename",
                "warc_record_offset",
                "warc_record_length",
                "payload_digest_prefix",
            ],
            "raw_url_persisted": False,
            "payload_persisted": False,
            "artifact_path_persisted": False,
        },
        "lookup_boundaries": {
            "record_locator_source": "warc_writer_emits_segment_record_offsets_after_write",
            "replay_lookup": "cdxj_urlkey_timestamp_points_to_warc_segment_locator",
            "timegate_dependency": "replay_urlkey_capture_index_or_cdxj_selects_capture_before_segment_lookup",
            "fixity_dependency": "WARC-Payload-Digest_recomputed_at_export_time",
        },
        "limitations": [
            "capacity_plan_only",
            "not_warc_writer",
            "not_wacz_builder",
            "not_runtime_cdx_server",
            "not_warc_record_locator_source_of_truth",
            "not_payload_byte_reader",
            "not_access_control_decision",
            "raw_urls_not_returned",
            "payload_bytes_not_returned",
            "artifact_paths_not_returned",
        ],
    }


def test_capture_warc_segment_index_plan_rejects_invalid_inputs() -> None:
    invalid_cases = [
        {"expected_capture_count": 0},
        {"average_records_per_capture": 0},
        {"captures_per_warc_segment": 0},
        {"average_segment_locator_row_bytes": 0},
        {"shard_count": 0},
    ]

    for params in invalid_cases:
        try:
            capture_warc_segment_index_plan(**params)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {params}")


def test_capture_wacz_multi_capture_build_manifest_plan_lists_bounded_capture_window_without_payloads() -> None:
    get_rows = [
        (
            SimpleNamespace(
                id=7,
                final_url="https://example.com/private/a",
                http_status=200,
                content_type_code=12,
                finished_at=datetime(2026, 5, 20, 12, 0, tzinfo=UTC),
                artifact_id=70,
                is_deleted=False,
            ),
            SimpleNamespace(
                id=70,
                storage_path="get-artifacts/private/a.html",
                content_hash="a" * 64,
                size_bytes=120,
                is_deleted=False,
            ),
        )
    ]
    post_rows = [
        (
            SimpleNamespace(
                id=8,
                final_url="https://example.com/private/form",
                http_status=200,
                content_type_code=12,
                finished_at=datetime(2026, 5, 20, 12, 5, tzinfo=UTC),
                response_artifact_id=80,
                is_deleted=False,
            ),
            SimpleNamespace(
                id=80,
                storage_path="post-artifacts/private/form-response.html",
                content_hash="b" * 64,
                size_bytes=240,
                is_deleted=False,
            ),
        )
    ]
    db = _ModelDb(
        {
            (GetCapture, GetArtifact): _ModelQuery(rows=get_rows),
            (PostCapture, GetArtifact): _ModelQuery(rows=post_rows),
        }
    )

    result = capture_wacz_multi_capture_build_manifest_plan(db, limit=10, captures_per_warc_file=1)

    assert result == {
        "profile": "bagit-wacz-inspired-multi-capture-build-manifest-plan-v1",
        "source": "capture_metadata_recent_window",
        "limit": 10,
        "capture_count": 2,
        "capture_truncated": False,
        "package_model": "multi_capture_wacz_archive_plus_cdxj_pages_datapackage",
        "archive_files": {
            "captures_per_warc_file": 1,
            "planned_warc_file_count": 2,
            "path_template": "archive/capture-window-{window_id}-part-{part_id}.warc.gz",
        },
        "component_manifest": {
            "profile": "bagit-inspired-wacz-component-manifest-v1",
            "manifest_algorithm": "sha256",
            "payload_manifest": "manifest-sha256.txt",
            "tag_manifest": "tagmanifest-sha256.txt",
            "resources": [
                "archive/*.warc.gz",
                "indexes/index.cdxj",
                "pages/pages.jsonl",
                "datapackage.json",
                "datapackage-digest.json",
            ],
            "payload_bytes_read": False,
        },
        "cdxj_index": {
            "path": "indexes/index.cdxj",
            "planned_record_count": 2,
            "urlkey_source": "capture_final_url",
            "warc_locator_policy": "assigned_after_warc_stream_write",
        },
        "pages_manifest": {
            "path": "pages/pages.jsonl",
            "planned_record_count": 2,
            "title_source": "capture_manifest_or_search_document_when_available",
        },
        "capture_item_limit": 10,
        "capture_item_count": 2,
        "capture_items_truncated": False,
        "capture_items": [
            {
                "capture_kind": "post",
                "capture_id": 8,
                "status": 200,
                "content_type_code": 12,
                "finished_at": "2026-05-20T12:05:00+00:00",
                "payload_digest_available": True,
                "payload_size_bytes": 240,
                "archive_part_id": 0,
            },
            {
                "capture_kind": "get",
                "capture_id": 7,
                "status": 200,
                "content_type_code": 12,
                "finished_at": "2026-05-20T12:00:00+00:00",
                "payload_digest_available": True,
                "payload_size_bytes": 120,
                "archive_part_id": 1,
            },
        ],
        "limitations": [
            "metadata_only",
            "payload_bytes_not_read",
            "not_multi_capture_wacz_builder",
            "not_zip64_validation",
            "not_replay_runtime_validation",
            "not_access_control_decision",
            "raw_urls_not_returned",
            "artifact_paths_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://example.com/private" not in dumped
    assert "get-artifacts/private" not in dumped


def test_capture_wacz_multi_capture_build_manifest_plan_can_partition_by_estimated_warc_bytes() -> None:
    get_rows = [
        (
            SimpleNamespace(
                id=7,
                final_url="https://example.com/private/a",
                http_status=200,
                content_type_code=12,
                finished_at=datetime(2026, 5, 20, 12, 0, tzinfo=UTC),
                artifact_id=70,
                is_deleted=False,
            ),
            SimpleNamespace(id=70, storage_path="get-artifacts/private/a.html", content_hash="a" * 64, size_bytes=700, is_deleted=False),
        ),
        (
            SimpleNamespace(
                id=6,
                final_url="https://example.com/private/b",
                http_status=200,
                content_type_code=12,
                finished_at=datetime(2026, 5, 20, 11, 0, tzinfo=UTC),
                artifact_id=60,
                is_deleted=False,
            ),
            SimpleNamespace(id=60, storage_path="get-artifacts/private/b.html", content_hash="b" * 64, size_bytes=500, is_deleted=False),
        ),
        (
            SimpleNamespace(
                id=5,
                final_url="https://example.com/private/c",
                http_status=200,
                content_type_code=12,
                finished_at=datetime(2026, 5, 20, 10, 0, tzinfo=UTC),
                artifact_id=50,
                is_deleted=False,
            ),
            SimpleNamespace(id=50, storage_path="get-artifacts/private/c.html", content_hash="c" * 64, size_bytes=400, is_deleted=False),
        ),
    ]
    db = _ModelDb(
        {
            (GetCapture, GetArtifact): _ModelQuery(rows=get_rows),
            (PostCapture, GetArtifact): _ModelQuery(rows=[]),
        }
    )

    result = capture_wacz_multi_capture_build_manifest_plan(
        db,
        limit=10,
        captures_per_warc_file=10,
        max_warc_file_payload_bytes=1_000,
    )

    assert result["archive_files"] == {
        "captures_per_warc_file": 10,
        "max_warc_file_payload_bytes": 1_000,
        "planned_warc_file_count": 2,
        "path_template": "archive/capture-window-{window_id}-part-{part_id}.warc.gz",
        "partition_policy": "capture_count_or_estimated_payload_bytes",
    }
    assert result["archive_part_profiles"] == [
        {"archive_part_id": 0, "capture_count": 1, "estimated_payload_bytes": 700},
        {"archive_part_id": 1, "capture_count": 2, "estimated_payload_bytes": 900},
    ]
    assert [item["archive_part_id"] for item in result["capture_items"]] == [0, 1, 1]
    assert "estimated_payload_bytes_only" in result["limitations"]
    dumped = json.dumps(result)
    assert "https://example.com/private" not in dumped
    assert "get-artifacts/private" not in dumped
    assert "post-artifacts/private" not in dumped


def test_capture_wacz_integrity_profile_validates_components_and_hashes_without_payloads() -> None:
    warc_payload = (
        b"WARC/1.1\r\n"
        b"WARC-Type: response\r\n"
        b"WARC-Payload-Digest: sha256:" + (b"a" * 64) + b"\r\n"
        b"Content-Length: 4\r\n\r\n"
        b"body\r\n\r\n"
    )
    cdxj_payload = b'com,example)/ 20260511093000 {"url":"https://example.com","offset":0,"length":104}\n'
    pages_payload = b'{"url":"https://example.com","ts":"2026-05-11T09:30:00Z"}\n'
    datapackage_payload = json.dumps(
        {
            "resources": [
                {
                    "name": "warc",
                    "path": "archive/capture-get-7.warc",
                    "hash": "sha256:" + hashlib.sha256(warc_payload).hexdigest(),
                    "bytes": len(warc_payload),
                },
                {
                    "name": "cdxj",
                    "path": "indexes/index.cdxj",
                    "hash": "sha256:" + hashlib.sha256(cdxj_payload).hexdigest(),
                    "bytes": len(cdxj_payload),
                },
                {
                    "name": "pages",
                    "path": "pages/pages.jsonl",
                    "hash": "sha256:" + hashlib.sha256(pages_payload).hexdigest(),
                    "bytes": len(pages_payload),
                },
            ]
        },
        sort_keys=True,
    ).encode("utf-8")
    datapackage_digest_payload = json.dumps(
        {
            "path": "datapackage.json",
            "hash": "sha256:" + hashlib.sha256(datapackage_payload).hexdigest(),
            "bytes": len(datapackage_payload),
        },
        sort_keys=True,
    ).encode("utf-8")
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr("archive/capture-get-7.warc", warc_payload)
        archive.writestr("indexes/index.cdxj", cdxj_payload)
        archive.writestr("pages/pages.jsonl", pages_payload)
        archive.writestr("datapackage.json", datapackage_payload)
        archive.writestr("datapackage-digest.json", datapackage_digest_payload)

    result = capture_wacz_integrity_profile(output.getvalue())

    assert result == {
        "profile": "py-wacz-inspired-wacz-integrity-profile-v1",
        "source": "wacz_zip_payload",
        "status": "passed",
        "component_count": 5,
        "required_components": {
            "archive_warc": True,
            "cdxj_index": True,
            "pages_manifest": True,
            "datapackage_manifest": True,
            "datapackage_digest": True,
        },
        "datapackage_resource_count": 3,
        "datapackage_resource_hash_checked_count": 3,
        "datapackage_resource_hash_failed_count": 0,
        "datapackage_digest_checked": True,
        "datapackage_digest_passed": True,
        "cdxj_record_count": 1,
        "pages_record_count": 1,
        "warc_record_locator_count": 1,
        "warc_payload_digest_count": 1,
        "failures": [],
        "limitations": [
            "compact_profile_only",
            "not_full_wacz_schema_validation",
            "not_replay_runtime_validation",
            "not_access_control_decision",
            "payload_bytes_not_returned",
        ],
    }
    assert "body" not in json.dumps(result)


class _ModelQuery:
    def __init__(self, *, one=None, rows=None) -> None:
        self._one = one
        self._rows = list(rows or [])

    def filter(self, *args, **kwargs) -> "_ModelQuery":
        return self

    def join(self, *args, **kwargs) -> "_ModelQuery":
        return self

    def order_by(self, *args, **kwargs) -> "_ModelQuery":
        return self

    def limit(self, *args, **kwargs) -> "_ModelQuery":
        return self

    def one_or_none(self):
        return self._one

    def all(self):
        return self._rows


class _ModelDb:
    def __init__(self, mapping: dict[type, _ModelQuery]) -> None:
        self.mapping = mapping

    def query(self, *models: type) -> _ModelQuery:
        key = models[0] if len(models) == 1 else models
        query = self.mapping.get(key)
        if query is None:
            return _ModelQuery()
        return query


def _create_revisit_profile_sqlite_tables(connection) -> None:
    connection.execute(
        text(
            """
            CREATE TABLE get_artifacts (
                id INTEGER PRIMARY KEY,
                storage_path TEXT,
                content_hash VARCHAR(64),
                size_bytes INTEGER NOT NULL,
                content_type_code INTEGER,
                payload_kind VARCHAR(64),
                payload_role VARCHAR(32),
                payload_storage_backend VARCHAR(64),
                payload_hash_algorithm VARCHAR(32),
                created_at DATETIME,
                deleted_at DATETIME,
                is_deleted BOOLEAN NOT NULL DEFAULT 0
            )
            """
        )
    )
    connection.execute(
        text(
            """
            CREATE TABLE get_captures (
                id INTEGER PRIMARY KEY,
                url_id INTEGER,
                script_id INTEGER,
                artifact_id INTEGER,
                trigger_type VARCHAR(32),
                status VARCHAR(32),
                http_status INTEGER,
                content_type_code INTEGER,
                response_headers_json TEXT,
                final_url TEXT,
                session_credential_id INTEGER,
                started_at DATETIME,
                finished_at DATETIME,
                created_at DATETIME,
                updated_at DATETIME,
                deleted_at DATETIME,
                is_deleted BOOLEAN NOT NULL DEFAULT 0
            )
            """
        )
    )
    connection.execute(
        text(
            """
            CREATE TABLE post_captures (
                id INTEGER PRIMARY KEY,
                url_id INTEGER,
                script_id INTEGER,
                request_artifact_id INTEGER,
                response_artifact_id INTEGER,
                trigger_type VARCHAR(32),
                status VARCHAR(32),
                http_status INTEGER,
                content_type_code INTEGER,
                response_headers_json TEXT,
                final_url TEXT,
                session_credential_id INTEGER,
                started_at DATETIME,
                finished_at DATETIME,
                created_at DATETIME,
                updated_at DATETIME,
                deleted_at DATETIME,
                is_deleted BOOLEAN NOT NULL DEFAULT 0
            )
            """
        )
    )


def test_capture_revisit_candidate_profile_summarizes_digest_match_without_payload_or_url() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    reference_finished_at = datetime(2026, 5, 10, 8, 0, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        artifact_id=99,
        http_status=200,
        content_type_code=12,
        finished_at=finished_at,
        final_url="https://example.com/current",
        is_deleted=False,
    )
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/current.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    reference_capture = SimpleNamespace(
        id=3,
        artifact_id=55,
        http_status=200,
        content_type_code=12,
        finished_at=reference_finished_at,
        final_url="https://example.com/reference",
        is_deleted=False,
    )
    reference_artifact = SimpleNamespace(
        id=55,
        storage_path="get-artifacts/reference.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            GetArtifact: _ModelQuery(one=artifact),
            (GetCapture, GetArtifact): _ModelQuery(rows=[(capture, artifact), (reference_capture, reference_artifact)]),
            (PostCapture, GetArtifact): _ModelQuery(rows=[]),
        }
    )

    result = capture_revisit_candidate_profile(db, capture_kind="get", capture_id=7, limit=5)

    assert result == {
        "profile": "warc-revisit-candidate-profile-v1",
        "source": "capture_response_artifact_digest",
        "status": "revisit_candidate",
        "capture": {
            "kind": "get",
            "id": 7,
            "artifact_id": 99,
            "payload_digest": "sha256:" + "a" * 64,
            "content_length": 1234,
            "content_type_code": 12,
            "finished_at": "2026-05-11T09:30:00+00:00",
        },
        "matching_payload_count": 1,
        "reference_captures": [
            {
                "kind": "get",
                "id": 3,
                "artifact_id": 55,
                "payload_digest": "sha256:" + "a" * 64,
                "content_length": 1234,
                "content_type_code": 12,
                "http_status": 200,
                "finished_at": "2026-05-10T08:00:00+00:00",
            }
        ],
        "warc_revisit_record": {
            "eligible": True,
            "warc_type": "revisit",
            "payload_persisted": False,
            "refers_to_capture": {"kind": "get", "id": 3},
            "reference_fields": ["WARC-Refers-To", "WARC-Refers-To-Target-URI", "WARC-Refers-To-Date"],
            "payload_digest_field": "WARC-Payload-Digest",
        },
        "limitations": [
            "digest_match_only",
            "not_payload_byte_compare",
            "not_runtime_deduplication_decision",
            "not_runtime_deduplication_store",
            "raw_url_not_returned",
            "payload_bytes_not_returned",
        ],
    }
    serialized = json.dumps(result)
    assert "https://example.com" not in serialized
    assert "storage_path" not in serialized


def test_capture_revisit_candidate_profile_ignores_later_digest_match() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    later_finished_at = datetime(2026, 5, 12, 8, 0, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        artifact_id=99,
        http_status=200,
        content_type_code=12,
        finished_at=finished_at,
        final_url="https://example.com/current",
        is_deleted=False,
    )
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/current.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    later_capture = SimpleNamespace(
        id=9,
        artifact_id=101,
        http_status=200,
        content_type_code=12,
        finished_at=later_finished_at,
        final_url="https://example.com/later",
        is_deleted=False,
    )
    later_artifact = SimpleNamespace(
        id=101,
        storage_path="get-artifacts/later.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            GetArtifact: _ModelQuery(one=artifact),
            (GetCapture, GetArtifact): _ModelQuery(rows=[(capture, artifact), (later_capture, later_artifact)]),
            (PostCapture, GetArtifact): _ModelQuery(rows=[]),
        }
    )

    result = capture_revisit_candidate_profile(db, capture_kind="get", capture_id=7, limit=5)

    assert result is not None
    assert result["status"] == "unique_payload"
    assert result["matching_payload_count"] == 0
    assert result["reference_captures"] == []
    assert result["warc_revisit_record"]["eligible"] is False


def test_capture_revisit_candidate_profile_requires_current_capture_time_for_reference() -> None:
    reference_finished_at = datetime(2026, 5, 10, 8, 0, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        artifact_id=99,
        http_status=200,
        content_type_code=12,
        started_at=None,
        finished_at=None,
        final_url="https://example.com/current",
        is_deleted=False,
    )
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/current.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    reference_capture = SimpleNamespace(
        id=3,
        artifact_id=55,
        http_status=200,
        content_type_code=12,
        finished_at=reference_finished_at,
        final_url="https://example.com/reference",
        is_deleted=False,
    )
    reference_artifact = SimpleNamespace(
        id=55,
        storage_path="get-artifacts/reference.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            GetArtifact: _ModelQuery(one=artifact),
            (GetCapture, GetArtifact): _ModelQuery(rows=[(capture, artifact), (reference_capture, reference_artifact)]),
            (PostCapture, GetArtifact): _ModelQuery(rows=[]),
        }
    )

    result = capture_revisit_candidate_profile(db, capture_kind="get", capture_id=7, limit=5)

    assert result is not None
    assert result["status"] == "unique_payload"
    assert result["matching_payload_count"] == 0
    assert result["warc_revisit_record"]["eligible"] is False


def test_capture_revisit_candidate_profile_rejects_boolean_limit() -> None:
    db = _ModelDb({})

    with pytest.raises(ValueError, match="limit must be >= 1"):
        capture_revisit_candidate_profile(db, capture_kind="get", capture_id=7, limit=False)


def test_capture_revisit_candidate_profile_uses_real_sqlalchemy_join_and_earlier_filter() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    digest = "a" * 64
    with engine.begin() as connection:
        _create_revisit_profile_sqlite_tables(connection)
        connection.execute(
            text(
                """
                INSERT INTO get_artifacts (id, storage_path, content_hash, size_bytes, content_type_code, is_deleted)
                VALUES
                    (55, 'get-artifacts/earlier.html', :digest, 1234, 12, 0),
                    (99, 'get-artifacts/current.html', :digest, 1234, 12, 0),
                    (101, 'get-artifacts/later.html', :digest, 1234, 12, 0)
                """
            ),
            {"digest": digest},
        )
        connection.execute(
            text(
                """
                INSERT INTO get_captures (
                    id, url_id, script_id, artifact_id, trigger_type, status, http_status, content_type_code,
                    final_url, finished_at, is_deleted
                )
                VALUES
                    (3, 4, 3, 55, 'seed', 'completed', 200, 12, 'https://example.com/earlier', :earlier_at, 0),
                    (7, 4, 3, 99, 'seed', 'completed', 200, 12, 'https://example.com/current', :current_at, 0),
                    (9, 4, 3, 101, 'seed', 'completed', 200, 12, 'https://example.com/later', :later_at, 0)
                """
            ),
            {
                "earlier_at": "2026-05-10 08:00:00",
                "current_at": "2026-05-11 09:30:00",
                "later_at": "2026-05-12 08:00:00",
            },
        )
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        result = capture_revisit_candidate_profile(db, capture_kind="get", capture_id=7, limit=5)
    finally:
        db.close()
        engine.dispose()

    assert result is not None
    assert result["status"] == "revisit_candidate"
    assert result["matching_payload_count"] == 1
    assert result["warc_revisit_record"]["eligible"] is True
    assert result["warc_revisit_record"]["refers_to_capture"] == {"kind": "get", "id": 3}
    assert [reference["id"] for reference in result["reference_captures"]] == [3]


def test_build_capture_manifest_returns_get_capture_evidence() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8", "X-Test": "ok"},
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html")
    db = MagicMock()
    db.query.side_effect = [
        _query_returning(capture),
        _query_returning(url),
        _query_returning(artifact),
        _query_returning(None),
        _query_returning(content_type),
        _query_returning(None),
    ]

    result = build_capture_manifest(db, capture_kind="get", capture_id=7)

    assert result == {
        "manifest_version": "2026-05-11.1",
        "capture": {
            "id": 7,
            "kind": "get",
            "url_id": 4,
            "original_url": "https://example.com/source",
            "final_url": "https://example.com/page",
            "script_id": 3,
            "trigger_type": "seed",
            "status": "completed",
            "http_status": 200,
            "content_type_code": 12,
            "response_headers_json": {"Content-Type": "text/html; charset=utf-8", "X-Test": "ok"},
            "started_at": None,
            "finished_at": "2026-05-11T09:30:00+00:00",
            "used_session_reuse": False,
        },
        "artifacts": [
            {
                "role": "response",
                "table": "get_artifacts",
                "id": 99,
                "storage_path": "get-artifacts/aa/page.html",
                "content_hash": "a" * 64,
                "size_bytes": 1234,
                "content_type_code": 12,
            }
        ],
        "replay": {
            "render_url": "/api/captures/get/7/render",
            "replay_ready": True,
            "missing_artifacts": [],
            "memento": {
                "status": "uri_m_headers_ready",
                "memento_url": "/api/replay/get/7/render",
                "timegate_url": "/api/replay/timegate?url=https%3A%2F%2Fexample.com%2Fpage",
                "timemap_url": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage",
                "timemap_urls": {
                    "json": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage",
                    "link": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=link",
                    "cdxj": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=cdxj",
                    "ndjson": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=ndjson",
                },
                "original_url": "https://example.com/page",
                "headers": {
                    "Memento-Datetime": "Mon, 11 May 2026 09:30:00 GMT",
                    "Link": (
                        '<https://example.com/page>; rel="original", '
                        '</api/replay/timegate?url=https%3A%2F%2Fexample.com%2Fpage>; rel="timegate", '
                        '</api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage>; rel="timemap"; type="application/json", '
                        '</api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=link>; rel="timemap"; '
                        'type="application/link-format", '
                        '</api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=cdxj>; rel="timemap"; '
                        'type="application/cdxj+plain", '
                        '</api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=ndjson>; rel="timemap"; '
                        'type="application/x-ndjson"'
                    ),
                },
                "missing": [],
            },
        },
        "replay_qa": {
            "qa_version": "2026-05-12.1",
            "status": "passed",
            "checks": {
                "response_artifact_present": True,
                "required_artifacts_present": True,
                "artifact_hashes_present": True,
                "artifact_sizes_present": True,
                "render_url_present": True,
                "capture_completed": True,
            },
            "failures": [],
        },
    }


def test_build_capture_manifest_includes_topic_relevance_metadata() -> None:
    from webarchiver.db.models import ContentTypeCode, GetArtifact, GetCapture, TopicFrontierState, Url

    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="frontier"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8", "X-Test": "ok"},
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html")
    frontier_state = SimpleNamespace(
        url_id=4,
        topic_score=82,
        uncertainty_score=18,
        priority_score=70,
        score_breakdown_json={
            "scorer_version": "topic-link-scorer-v2",
            "source": "topic_frontier_projection",
            "signals": {"anchor": 42},
        },
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            ContentTypeCode: _ModelQuery(one=content_type),
            TopicFrontierState: _ModelQuery(one=frontier_state),
        }
    )

    result = build_capture_manifest(db, capture_kind="get", capture_id=7)

    assert result is not None
    assert result["capture"]["topic_relevance"] == {
        "topic_score": 82,
        "uncertainty_score": 18,
        "priority_score": 70,
        "scorer_version": "topic-link-scorer-v2",
        "source": "topic_frontier_projection",
        "score_breakdown": {
            "scorer_version": "topic-link-scorer-v2",
            "source": "topic_frontier_projection",
            "signals": {"anchor": 42},
        },
    }


def test_build_capture_export_package_wraps_manifest_with_file_inventory() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8", "X-Test": "ok"},
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html")
    db = MagicMock()
    db.query.side_effect = [
        _query_returning(capture),
        _query_returning(url),
        _query_returning(artifact),
        _query_returning(None),
        _query_returning(content_type),
        _query_returning(None),
    ]

    result = build_capture_export_package(db, capture_kind="get", capture_id=7)

    assert result is not None
    assert result["package_kind"] == "capture_export"
    assert result["package_version"] == "2026-05-12.2"
    assert result["entrypoints"] == {
        "manifest_url": "/api/captures/get/7/manifest",
        "render_url": "/api/captures/get/7/render",
    }
    assert result["replay_ready"] is True
    assert result["replay_qa"] == result["manifest"]["replay_qa"]
    assert result["manifest"]["capture"]["id"] == 7
    assert result["files"] == [
        {
            "role": "response",
            "table": "get_artifacts",
            "artifact_id": 99,
            "storage_path": "get-artifacts/aa/page.html",
            "content_hash": "a" * 64,
            "size_bytes": 1234,
            "content_type_code": 12,
        }
    ]
    assert result["portable_formats"] == {
        "warc": {
            "status": "descriptor_ready",
            "profile": "warc-1.1-record-descriptor",
            "writer": {
                "profile": "webarchiver-built-in-stream-warc-writer",
                "record_stream": True,
                "digest_algorithm": "sha256",
                "payload_source": "artifact_storage",
                "endpoint": "/api/captures/get/7/export.warc",
                "warcinfo_record": {
                    "included": True,
                    "content_type": "application/warc-fields",
                    "fields": ["software", "format", "source-capture-kind", "source-capture-id", "record-count"],
                },
                "http_message_blocks": {
                    "request": "application/http; msgtype=request",
                    "response": "application/http; msgtype=response",
                },
                "archive_proxy_capture": {
                    "status": "not_configured",
                    "archive_proxy": "not_configured",
                    "captures_browser_network": False,
                    "source": "persisted_capture_artifacts",
                    "reason": "warcprox_not_configured",
                },
                "extension_headers": [
                    "WebArchiver-Replay-QA-Version",
                    "WebArchiver-Replay-QA-Status",
                    "WebArchiver-Replay-QA-Failures",
                    "WebArchiver-Dependency-QA-Status",
                    "WebArchiver-Dependency-QA-Checked",
                    "WebArchiver-Dependency-QA-Archived",
                    "WebArchiver-Dependency-QA-Missing",
                    "WebArchiver-Topic-Score",
                    "WebArchiver-Topic-Uncertainty",
                    "WebArchiver-Topic-Priority",
                    "WebArchiver-Topic-Scorer-Version",
                    "WebArchiver-Topic-Relevance-Source",
                ],
            },
            "records": [
                {
                    "warc_type": "response",
                    "target_uri": "https://example.com/page",
                    "artifact_role": "response",
                    "artifact_table": "get_artifacts",
                    "artifact_id": 99,
                    "storage_path": "get-artifacts/aa/page.html",
                    "content_hash": "a" * 64,
                    "size_bytes": 1234,
                    "content_type_code": 12,
                    "http_status": 200,
                    "response_headers_json": {"Content-Type": "text/html; charset=utf-8", "X-Test": "ok"},
                    "replay_qa_version": "2026-05-12.1",
                    "replay_qa_status": "passed",
                    "replay_qa_failures": [],
                }
            ],
            "missing": [],
        },
        "wacz": {
            "status": "package_endpoint_ready",
            "profile": "wacz-1.1.1-single-capture-package-descriptor",
            "endpoint": "/api/captures/get/7/export.wacz",
            "inputs": [
                "manifest",
                "files",
                "warc.records",
                "replay_interpretation.dependency_indexes",
                "replay_interpretation.dependency_qa",
            ],
            "component_descriptors": {
                "warc_records": {
                    "source": "portable_formats.warc.records",
                    "generated": True,
                    "record_count": 1,
                },
                "cdxj_index": {
                    "source": "portable_formats.warc.records",
                    "generated": True,
                    "profile": "minimal-cdxj-descriptor",
                    "path": "indexes/index.cdxj",
                    "record_count": 1,
                    "records": [
                        {
                            "line": (
                                'com,example)/page 20260511093000 '
                                '{"url":"https://example.com/page","mime":"text/html",'
                                '"status":"200","digest":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",'
                                '"length":1234,"filename":"archive/capture-get-7.warc",'
                                '"source_artifact_storage_path":"get-artifacts/aa/page.html",'
                                '"source":"warc.records","artifact_id":99}'
                            ),
                            "urlkey": "com,example)/page",
                            "timestamp": "20260511093000",
                            "url": "https://example.com/page",
                            "mime": "text/html",
                            "status": "200",
                            "digest": "a" * 64,
                            "length": 1234,
                            "filename": "archive/capture-get-7.warc",
                            "source_artifact_storage_path": "get-artifacts/aa/page.html",
                            "source": "warc.records",
                            "artifact_id": 99,
                        }
                    ],
                },
                "pages_manifest": {
                    "source": "manifest.capture + replay_interpretation.dependency_indexes",
                    "generated": True,
                    "profile": "minimal-wacz-pages-jsonl-descriptor",
                    "path": "pages/pages.jsonl",
                    "page_count": 1,
                    "pages": [
                        {
                            "line": (
                                '{"url":"https://example.com/page","ts":"2026-05-11T09:30:00Z",'
                                '"title":"","source":"manifest.capture","capture_kind":"get","capture_id":7,'
                                '"replay_url":"/api/captures/get/7/render"}'
                            ),
                            "url": "https://example.com/page",
                            "ts": "2026-05-11T09:30:00Z",
                            "title": "",
                            "source": "manifest.capture",
                            "capture_kind": "get",
                            "capture_id": 7,
                            "replay_url": "/api/captures/get/7/render",
                        }
                    ],
                },
                "datapackage_manifest": {
                    "source": "portable_formats + files + entrypoints",
                    "generated": True,
                    "profile": "minimal-wacz-datapackage-descriptor",
                    "wacz_version": "1.1.1",
                    "path": "datapackage.json",
                    "name": "webarchiver-capture-get-7",
                    "created": "2026-05-11T09:30:00Z",
                    "modified": "2026-05-11T09:30:00Z",
                    "software": "WebArchiver built-in WACZ exporter",
                    "mainPageUrl": "https://example.com/page",
                    "mainPageDate": "2026-05-11T09:30:00Z",
                    "resources": [
                        {
                            "name": "warc",
                            "path": "archive/capture-get-7.warc",
                            "mediatype": "application/warc",
                        },
                        {
                            "name": "cdxj",
                            "path": "indexes/index.cdxj",
                            "mediatype": "application/cdxj+plain",
                        },
                        {
                            "name": "pages",
                            "path": "pages/pages.jsonl",
                            "mediatype": "application/jsonl",
                        },
                    ],
                },
                "datapackage_digest": {
                    "source": "datapackage_manifest",
                    "generated": True,
                    "profile": "minimal-wacz-datapackage-digest-descriptor",
                    "path": "datapackage-digest.json",
                    "digest_algorithm": "sha256",
                },
            },
            "embedded_replay_adapter": {
                "status": "descriptor_ready",
                "profile": "replayweb-page-service-worker-adapter",
                "target_runtime": "browser_service_worker",
                "resource_loading": "on_demand",
                "internal_render_url": "/api/captures/get/7/render",
                "source_capture": {"kind": "get", "id": 7},
                "adapter_boundary": "external_wacz_package",
            },
            "generated_components": [
                "warc_records",
                "cdxj_index",
                "pages_manifest",
                "datapackage_manifest",
                "datapackage_digest",
            ],
            "missing_components": [],
        },
        "wat": {
            "status": "descriptor_ready",
            "profile": "wat-derived-metadata-descriptor",
            "inputs": ["manifest", "files", "replay_interpretation.dependency_indexes", "capture.topic_relevance"],
            "generated": False,
            "reason": "wat_file_not_generated",
        },
        "wet": {
            "status": "descriptor_ready",
            "profile": "wet-derived-text-descriptor",
            "inputs": ["manifest", "response_artifacts", "search.indexed_fields_json.response_body"],
                "readable_text_extraction": {
                    "extractor": "webarchiver-readable-html-text-fallback",
                    "version": "2026-05-20.1",
                    "input": "artifact_preview",
                    "template_noise_policy": "skip_script_style_title_nav_header_footer_and_common_boilerplate_attributes_record_basic_meta_language_hash_and_simhash_readable_text",
                },
            "generated": False,
            "reason": "wet_file_not_generated",
        },
    }


def test_build_capture_export_package_uses_search_document_title_for_wacz_pages_manifest() -> None:
    from webarchiver.db.models import CaptureSearchDocument, ContentTypeCode, GetArtifact, GetCapture, TopicFrontierState, Url

    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8"},
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html")
    search_document = SimpleNamespace(
        capture_kind="get",
        capture_id=7,
        indexed_fields_json={
            "readable_text_extraction": {
                "readability_signal": {
                    "derived_metadata": {
                        "document_title": "Readable archive title",
                        "leading_heading": "Fallback heading",
                    }
                }
            }
        },
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            ContentTypeCode: _ModelQuery(one=content_type),
            TopicFrontierState: _ModelQuery(),
            CaptureSearchDocument: _ModelQuery(one=search_document),
        }
    )

    result = build_capture_export_package(db, capture_kind="get", capture_id=7)

    assert result is not None
    pages = result["portable_formats"]["wacz"]["component_descriptors"]["pages_manifest"]["pages"]
    assert pages == [
        {
            "line": (
                '{"url":"https://example.com/page","ts":"2026-05-11T09:30:00Z",'
                '"title":"Readable archive title","source":"manifest.capture + search.readable_text_extraction",'
                '"capture_kind":"get","capture_id":7,"replay_url":"/api/captures/get/7/render"}'
            ),
            "url": "https://example.com/page",
            "ts": "2026-05-11T09:30:00Z",
            "title": "Readable archive title",
            "source": "manifest.capture + search.readable_text_extraction",
            "capture_kind": "get",
            "capture_id": 7,
            "replay_url": "/api/captures/get/7/render",
        }
    ]


def test_build_capture_export_package_describes_embedded_wacz_replay_adapter() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html")
    db = MagicMock()
    db.query.side_effect = [
        _query_returning(capture),
        _query_returning(url),
        _query_returning(artifact),
        _query_returning(None),
        _query_returning(content_type),
        _query_returning(None),
    ]

    result = build_capture_export_package(db, capture_kind="get", capture_id=7)

    assert result is not None
    assert "replay_interpretation.dependency_indexes" in result["portable_formats"]["wacz"]["inputs"]
    assert result["portable_formats"]["wacz"]["embedded_replay_adapter"] == {
        "status": "descriptor_ready",
        "profile": "replayweb-page-service-worker-adapter",
        "target_runtime": "browser_service_worker",
        "resource_loading": "on_demand",
        "internal_render_url": "/api/captures/get/7/render",
        "source_capture": {"kind": "get", "id": 7},
        "adapter_boundary": "external_wacz_package",
    }


def test_build_capture_export_package_describes_warc_archive_proxy_boundary() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html")
    db = MagicMock()
    db.query.side_effect = [
        _query_returning(capture),
        _query_returning(url),
        _query_returning(artifact),
        _query_returning(None),
        _query_returning(content_type),
        _query_returning(None),
    ]

    result = build_capture_export_package(db, capture_kind="get", capture_id=7)

    assert result is not None
    assert result["portable_formats"]["warc"]["writer"]["archive_proxy_capture"] == {
        "status": "not_configured",
        "archive_proxy": "not_configured",
        "captures_browser_network": False,
        "source": "persisted_capture_artifacts",
        "reason": "warcprox_not_configured",
    }


def test_build_capture_export_package_generates_cdxj_index_descriptor_for_wacz() -> None:
    from webarchiver.db.models import ContentTypeCode, GetArtifact, GetCapture, TopicFrontierState, Url

    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8"},
        final_url="https://www.example.com/path/page?b=2&a=1",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://www.example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html")
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            TopicFrontierState: _ModelQuery(),
            ContentTypeCode: _ModelQuery(one=content_type),
        }
    )

    result = build_capture_export_package(db, capture_kind="get", capture_id=7)

    assert result is not None
    cdxj = result["portable_formats"]["wacz"]["component_descriptors"]["cdxj_index"]
    assert cdxj == {
        "source": "portable_formats.warc.records",
        "generated": True,
        "profile": "minimal-cdxj-descriptor",
        "path": "indexes/index.cdxj",
        "record_count": 1,
        "records": [
            {
                "line": (
                    'com,example,www)/path/page?a=1&b=2 20260511093000 '
                    '{"url":"https://www.example.com/path/page?b=2&a=1","mime":"text/html",'
                    '"status":"200","digest":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",'
                    '"length":1234,"filename":"archive/capture-get-7.warc",'
                    '"source_artifact_storage_path":"get-artifacts/aa/page.html",'
                    '"source":"warc.records","artifact_id":99}'
                ),
                "urlkey": "com,example,www)/path/page?a=1&b=2",
                "timestamp": "20260511093000",
                "url": "https://www.example.com/path/page?b=2&a=1",
                "mime": "text/html",
                "status": "200",
                "digest": "a" * 64,
                "length": 1234,
                "filename": "archive/capture-get-7.warc",
                "source_artifact_storage_path": "get-artifacts/aa/page.html",
                "source": "warc.records",
                "artifact_id": 99,
            }
        ],
    }


def test_build_capture_export_package_cdxj_filename_points_to_wacz_warc_path() -> None:
    from webarchiver.db.models import ContentTypeCode, GetArtifact, GetCapture, TopicFrontierState, Url

    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8"},
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html")
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            TopicFrontierState: _ModelQuery(),
            ContentTypeCode: _ModelQuery(one=content_type),
        }
    )

    result = build_capture_export_package(db, capture_kind="get", capture_id=7)

    assert result is not None
    [record] = result["portable_formats"]["wacz"]["component_descriptors"]["cdxj_index"]["records"]
    assert record["filename"] == "archive/capture-get-7.warc"
    assert record["source_artifact_storage_path"] == "get-artifacts/aa/page.html"
    assert '"filename":"archive/capture-get-7.warc"' in record["line"]
    assert '"source_artifact_storage_path":"get-artifacts/aa/page.html"' in record["line"]


def test_build_capture_export_package_includes_response_dependency_index_for_html_artifact() -> None:
    from webarchiver.db.models import ContentTypeCode, GetArtifact, GetCapture, PostCapture, Url

    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        final_url="https://example.com/path/page.html",
        session_credential_id=None,
        started_at=None,
        finished_at=None,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html")
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture, rows=[capture]),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            PostCapture: _ModelQuery(rows=[]),
            ContentTypeCode: _ModelQuery(one=content_type),
        }
    )
    storage = MagicMock()
    storage.get_bytes.return_value = b'<html><head><link href="/app.css"></head><body><img src="img/logo.png"></body></html>'

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_export_package(db, capture_kind="get", capture_id=7)

    assert result is not None
    assert result["replay_interpretation"]["dependency_indexes"] == [
        {
            "artifact_role": "response",
            "artifact_table": "get_artifacts",
            "artifact_id": 99,
            "storage_path": "get-artifacts/aa/page.html",
            "index": {
                "dependency_index_version": "2026-05-16.1",
                "base_url": "https://example.com/path/page.html",
                "content_type": "text/html",
                "rewrite_decision": {
                    "mode": "html",
                    "should_rewrite": True,
                    "reason": "content_type_html",
                },
                "dependencies": [
                    {
                        "source": "html_attr:href",
                        "original": "/app.css",
                        "resolved_url": "https://example.com/app.css",
                    },
                    {
                        "source": "html_attr:src",
                        "original": "img/logo.png",
                        "resolved_url": "https://example.com/path/img/logo.png",
                    },
                ],
            },
        }
    ]
    storage.get_bytes.assert_called_once_with("get-artifacts/aa/page.html")


def test_build_capture_export_package_uses_content_type_code_before_storage_path_suffix() -> None:
    from webarchiver.db.models import ContentTypeCode, GetArtifact, GetCapture, PostCapture, Url

    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=None,
        final_url="https://example.com/path/page",
        session_credential_id=None,
        started_at=None,
        finished_at=None,
        is_deleted=False,
        response_headers_json=None,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/opaque.bin",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html; charset=utf-8")
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture, rows=[capture]),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            PostCapture: _ModelQuery(rows=[]),
            ContentTypeCode: _ModelQuery(one=content_type),
        }
    )
    storage = MagicMock()
    storage.get_bytes.return_value = b'<html><body><script src="/app.js"></script></body></html>'

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_export_package(db, capture_kind="get", capture_id=7)

    assert result is not None
    index = result["replay_interpretation"]["dependency_indexes"][0]["index"]
    assert index["content_type"] == "text/html"
    assert index["rewrite_decision"]["mode"] == "html"
    assert index["dependencies"] == [
        {
            "source": "html_attr:src",
            "original": "/app.js",
            "resolved_url": "https://example.com/app.js",
        }
    ]


def test_build_capture_export_package_reports_missing_dependency_qa() -> None:
    from webarchiver.db.models import ContentTypeCode, GetArtifact, GetCapture, PostCapture, Url

    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=None,
        final_url="https://example.com/path/page.html",
        session_credential_id=None,
        started_at=None,
        finished_at=None,
        is_deleted=False,
        response_headers_json=None,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html")
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(
                one=capture,
                rows=[
                    capture,
                    SimpleNamespace(final_url="https://example.com/app.css"),
                ],
            ),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            PostCapture: _ModelQuery(rows=[]),
            ContentTypeCode: _ModelQuery(one=content_type),
        }
    )
    storage = MagicMock()
    storage.get_bytes.return_value = b'<html><head><link href="/app.css"><script src="/missing.js"></script></head></html>'

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_export_package(db, capture_kind="get", capture_id=7)

    assert result is not None
    dependency_qa = result["replay_interpretation"]["dependency_qa"]
    assert dependency_qa == {
        "status": "failed",
        "checked_dependency_count": 2,
        "archived_dependency_count": 1,
        "missing_dependency_count": 1,
        "missing_dependencies": [
            {
                "resolved_url": "https://example.com/missing.js",
                "source": "html_attr:src",
                "artifact_id": 99,
            }
        ],
        "missing_by_host": [{"host": "example.com", "count": 1}],
        "missing_by_source": [{"source": "html_attr:src", "count": 1}],
    }


def test_build_capture_dependency_index_returns_replay_interpretation_only() -> None:
    from webarchiver.db.models import ContentTypeCode, GetArtifact, GetCapture, PostCapture, Url

    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        final_url="https://example.com/path/page.html",
        session_credential_id=None,
        started_at=None,
        finished_at=None,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html")
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture, rows=[capture]),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            PostCapture: _ModelQuery(rows=[]),
            ContentTypeCode: _ModelQuery(one=content_type),
        }
    )
    storage = MagicMock()
    storage.get_bytes.return_value = b'<html><body><img src="/logo.png"></body></html>'

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_dependency_index(db, capture_kind="get", capture_id=7)

    assert result is not None
    assert result["capture"] == {
        "kind": "get",
        "id": 7,
        "final_url": "https://example.com/path/page.html",
    }
    assert result["dependency_indexes"][0]["artifact_id"] == 99
    assert result["dependency_indexes"][0]["index"]["dependencies"] == [
        {
            "source": "html_attr:src",
            "original": "/logo.png",
            "resolved_url": "https://example.com/logo.png",
        }
    ]
    assert result["dependency_qa"]["missing_dependency_count"] == 1
    assert "manifest" not in result
    assert "portable_formats" not in result


def test_build_capture_manifest_returns_post_request_and_response_artifacts() -> None:
    capture = SimpleNamespace(
        id=8,
        url_id=5,
        script_id=4,
        request_artifact_id=11,
        response_artifact_id=12,
        trigger_type=SimpleNamespace(value="manual"),
        status=SimpleNamespace(value="completed"),
        http_status=201,
        content_type_code=13,
        final_url="https://example.com/post",
        session_credential_id=77,
        started_at=None,
        finished_at=None,
        is_deleted=False,
    )
    url = SimpleNamespace(id=5, original_url="https://example.com/form")
    request_artifact = SimpleNamespace(
        id=11,
        storage_path="post-artifacts/request.json",
        content_hash="b" * 64,
        size_bytes=200,
        content_type_code=None,
        is_deleted=False,
    )
    response_artifact = SimpleNamespace(
        id=12,
        storage_path="get-artifacts/response.html",
        content_hash="c" * 64,
        size_bytes=300,
        content_type_code=13,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=13, name="text/html")
    db = MagicMock()
    db.query.side_effect = [
        _query_returning(capture),
        _query_returning(url),
        _query_returning(request_artifact),
        _query_returning(response_artifact),
        _query_returning(None),
        _query_returning(content_type),
        _query_returning(None),
    ]

    result = build_capture_manifest(db, capture_kind="post", capture_id=8)

    assert result["capture"]["used_session_reuse"] is True
    assert result["artifacts"] == [
        {
            "role": "request",
            "table": "post_artifacts",
            "id": 11,
            "storage_path": "post-artifacts/request.json",
            "content_hash": "b" * 64,
            "size_bytes": 200,
            "content_type_code": None,
        },
        {
            "role": "response",
            "table": "get_artifacts",
            "id": 12,
            "storage_path": "get-artifacts/response.html",
            "content_hash": "c" * 64,
            "size_bytes": 300,
            "content_type_code": 13,
        },
    ]
    assert result["replay"] == {
        "render_url": "/api/captures/post/8/render",
        "replay_ready": True,
        "missing_artifacts": [],
        "memento": {
            "status": "uri_m_headers_not_available",
            "memento_url": "/api/replay/post/8/render",
            "timegate_url": "/api/replay/timegate?url=https%3A%2F%2Fexample.com%2Fpost",
            "timemap_url": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpost",
            "timemap_urls": {
                "json": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpost",
                "link": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpost&format=link",
                "cdxj": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpost&format=cdxj",
                "ndjson": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpost&format=ndjson",
            },
            "original_url": "https://example.com/post",
            "missing": ["capture_datetime"],
        },
    }
    assert result["replay_qa"] == {
        "qa_version": "2026-05-12.1",
        "status": "passed",
        "checks": {
            "response_artifact_present": True,
            "required_artifacts_present": True,
            "artifact_hashes_present": True,
            "artifact_sizes_present": True,
            "render_url_present": True,
            "capture_completed": True,
        },
        "failures": [],
    }


def test_build_capture_export_package_describes_post_request_and_response_warc_records() -> None:
    capture = SimpleNamespace(
        id=8,
        url_id=5,
        script_id=4,
        request_artifact_id=11,
        response_artifact_id=12,
        trigger_type=SimpleNamespace(value="manual"),
        status=SimpleNamespace(value="completed"),
        http_status=201,
        content_type_code=13,
        final_url="https://example.com/post",
        session_credential_id=77,
        started_at=None,
        finished_at=None,
        is_deleted=False,
    )
    url = SimpleNamespace(id=5, original_url="https://example.com/form")
    request_artifact = SimpleNamespace(
        id=11,
        storage_path="post-artifacts/request.json",
        content_hash="b" * 64,
        size_bytes=200,
        content_type_code=None,
        is_deleted=False,
    )
    response_artifact = SimpleNamespace(
        id=12,
        storage_path="get-artifacts/response.html",
        content_hash="c" * 64,
        size_bytes=300,
        content_type_code=13,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=13, name="text/html")
    db = MagicMock()
    db.query.side_effect = [
        _query_returning(capture),
        _query_returning(url),
        _query_returning(request_artifact),
        _query_returning(response_artifact),
        _query_returning(None),
        _query_returning(content_type),
        _query_returning(None),
    ]

    result = build_capture_export_package(db, capture_kind="post", capture_id=8)

    assert result is not None
    assert result["portable_formats"]["warc"]["records"] == [
        {
            "warc_type": "request",
            "target_uri": "https://example.com/form",
            "artifact_role": "request",
            "artifact_table": "post_artifacts",
            "artifact_id": 11,
            "storage_path": "post-artifacts/request.json",
            "content_hash": "b" * 64,
            "size_bytes": 200,
            "content_type_code": None,
            "http_method": "POST",
        },
        {
            "warc_type": "response",
            "target_uri": "https://example.com/post",
            "artifact_role": "response",
            "artifact_table": "get_artifacts",
            "artifact_id": 12,
            "storage_path": "get-artifacts/response.html",
            "content_hash": "c" * 64,
            "size_bytes": 300,
            "content_type_code": 13,
            "http_status": 201,
            "replay_qa_version": "2026-05-12.1",
            "replay_qa_status": "passed",
            "replay_qa_failures": [],
        },
    ]


def test_build_capture_export_package_warc_writer_describes_stream_record_shapes() -> None:
    from webarchiver.db.models import GetArtifact, PostArtifact, PostCapture, TopicFrontierState, Url

    capture = SimpleNamespace(
        id=8,
        url_id=5,
        script_id=4,
        request_artifact_id=11,
        response_artifact_id=12,
        trigger_type=SimpleNamespace(value="manual"),
        status=SimpleNamespace(value="completed"),
        http_status=201,
        content_type_code=13,
        final_url="https://example.com/post",
        session_credential_id=77,
        started_at=None,
        finished_at=None,
        is_deleted=False,
    )
    url = SimpleNamespace(id=5, original_url="https://example.com/form")
    request_artifact = SimpleNamespace(
        id=11,
        storage_path="post-artifacts/request.json",
        content_hash="b" * 64,
        size_bytes=200,
        content_type_code=None,
        is_deleted=False,
    )
    response_artifact = SimpleNamespace(
        id=12,
        storage_path="get-artifacts/response.bin",
        content_hash="c" * 64,
        size_bytes=300,
        content_type_code=None,
        is_deleted=False,
    )
    db = _ModelDb(
        {
            PostCapture: _ModelQuery(one=capture),
            Url: _ModelQuery(one=url),
            PostArtifact: _ModelQuery(one=request_artifact),
            GetArtifact: _ModelQuery(one=response_artifact),
            TopicFrontierState: _ModelQuery(),
        }
    )

    result = build_capture_export_package(db, capture_kind="post", capture_id=8)

    assert result is not None
    writer = result["portable_formats"]["warc"]["writer"]
    assert writer["warcinfo_record"] == {
        "included": True,
        "content_type": "application/warc-fields",
        "fields": ["software", "format", "source-capture-kind", "source-capture-id", "record-count"],
    }
    assert writer["http_message_blocks"] == {
        "request": "application/http; msgtype=request",
        "response": "application/http; msgtype=response",
    }


def test_build_capture_warc_serializes_stored_get_response_artifact() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    payload = b"<html><body>archived</body></html>"
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8", "X-Test": "ok"},
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=37,
        content_type_code=12,
        is_deleted=False,
    )
    db = MagicMock()
    db.query.side_effect = [_query_returning(capture), _query_returning(url), _query_returning(artifact), _query_returning(None)]
    storage = MagicMock()
    storage.get_bytes.return_value = payload

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_warc(db, capture_kind="get", capture_id=7)

    assert result is not None
    assert result.startswith(b"WARC/1.1\r\n")
    assert b"WARC-Type: response\r\n" in result
    assert b"WARC-Target-URI: https://example.com/page\r\n" in result
    assert b"WARC-Payload-Digest: sha256:" + hashlib.sha256(payload).hexdigest().encode("ascii") + b"\r\n" in result
    assert b"\r\n\r\nHTTP/1.1 200 OK\r\n" in result
    assert b"Content-Type: text/html; charset=utf-8\r\n" in result
    assert b"X-Test: ok\r\n" in result
    assert b"\r\n\r\n<html><body>archived</body></html>\r\n\r\n" in result
    storage.get_bytes.assert_called_once_with("get-artifacts/aa/page.html")


def test_build_capture_warc_payload_digest_is_derived_from_exported_payload() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    payload = b"<html><body>actual bytes</body></html>"
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8"},
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="0" * 64,
        size_bytes=len(payload),
        content_type_code=12,
        is_deleted=False,
    )
    db = MagicMock()
    db.query.side_effect = [_query_returning(capture), _query_returning(url), _query_returning(artifact), _query_returning(None)]
    storage = MagicMock()
    storage.get_bytes.return_value = payload

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_warc(db, capture_kind="get", capture_id=7)

    assert result is not None
    assert b"WARC-Payload-Digest: sha256:" + hashlib.sha256(payload).hexdigest().encode("ascii") + b"\r\n" in result
    assert b"WARC-Payload-Digest: sha256:" + b"0" * 64 + b"\r\n" not in result


def test_build_capture_warc_emits_revisit_record_for_duplicate_response_payload() -> None:
    from webarchiver.db.models import GetArtifact, GetCapture, PostCapture, TopicFrontierState, Url

    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    reference_finished_at = datetime(2026, 5, 10, 8, 0, tzinfo=UTC)
    payload = b"<html><body>duplicate body</body></html>"
    payload_digest = hashlib.sha256(payload).hexdigest()
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8"},
        final_url="https://example.com/current",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/current.html",
        content_hash=payload_digest,
        size_bytes=len(payload),
        content_type_code=12,
        is_deleted=False,
    )
    reference_capture = SimpleNamespace(
        id=3,
        artifact_id=55,
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8"},
        final_url="https://example.com/reference",
        started_at=None,
        finished_at=reference_finished_at,
        is_deleted=False,
    )
    reference_artifact = SimpleNamespace(
        id=55,
        storage_path="get-artifacts/reference.html",
        content_hash=payload_digest,
        size_bytes=len(payload),
        content_type_code=12,
        is_deleted=False,
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            TopicFrontierState: _ModelQuery(one=None),
            (GetCapture, GetArtifact): _ModelQuery(rows=[(capture, artifact), (reference_capture, reference_artifact)]),
            (PostCapture, GetArtifact): _ModelQuery(rows=[]),
        }
    )
    storage = MagicMock()
    storage.get_bytes.return_value = payload

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_warc(db, capture_kind="get", capture_id=7)

    assert result is not None
    assert b"WARC-Type: revisit\r\n" in result
    assert b"WARC-Type: response\r\n" not in result
    assert b"WARC-Profile: http://netpreserve.org/warc/1.1/revisit/identical-payload-digest\r\n" in result
    assert b"WARC-Refers-To: <urn:uuid:" in result
    assert b"WARC-Refers-To-Target-URI: https://example.com/reference\r\n" in result
    assert b"WARC-Refers-To-Date: 2026-05-10T08:00:00Z\r\n" in result
    assert b"WARC-Truncated: length\r\n" in result
    assert b"WARC-Payload-Digest: sha256:" + payload_digest.encode("ascii") + b"\r\n" in result
    assert b"Content-Type: application/http; msgtype=response\r\n" in result
    assert b"\r\n\r\nHTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n\r\n" in result
    assert payload not in result


def test_build_capture_warc_prefers_payload_digest_index_for_revisit_reference() -> None:
    from webarchiver.db.models import GetArtifact, GetCapture, TopicFrontierState, Url

    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    reference_finished_at = datetime(2026, 5, 10, 8, 0, tzinfo=UTC)
    payload = b"<html><body>indexed duplicate body</body></html>"
    payload_digest = hashlib.sha256(payload).hexdigest()
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8"},
        final_url="https://example.com/current",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/current-indexed.html",
        content_hash=payload_digest,
        size_bytes=len(payload),
        content_type_code=12,
        is_deleted=False,
    )
    reference_capture = SimpleNamespace(
        id=3,
        artifact_id=55,
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8"},
        final_url="https://example.com/reference-from-index",
        started_at=None,
        finished_at=reference_finished_at,
        is_deleted=False,
    )
    reference_artifact = SimpleNamespace(
        id=55,
        storage_path="get-artifacts/reference-indexed.html",
        content_hash=payload_digest,
        size_bytes=len(payload),
        content_type_code=12,
        is_deleted=False,
    )
    indexed_reference = SimpleNamespace(
        as_reference=lambda: {
            "kind": "get",
            "id": 3,
            "artifact_id": 55,
            "payload_digest": "sha256:" + payload_digest,
            "content_length": len(payload),
            "content_type_code": 12,
            "finished_at": reference_finished_at.isoformat(),
        }
    )
    db = _ModelDb(
        {
            Url: _ModelQuery(one=SimpleNamespace(id=4, original_url="https://example.com/source")),
            TopicFrontierState: _ModelQuery(one=None),
        }
    )
    storage = MagicMock()
    storage.get_bytes.return_value = payload

    def capture_row_side_effect(_db, model, capture_id):
        if model is GetCapture and capture_id == 7:
            return capture
        if model is GetCapture and capture_id == 3:
            return reference_capture
        return None

    def artifact_row_side_effect(_db, model, artifact_id):
        if model is GetArtifact and artifact_id == 99:
            return artifact
        if model is GetArtifact and artifact_id == 55:
            return reference_artifact
        return None

    with (
        patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage),
        patch("webarchiver.application.capture_manifest._capture_row", side_effect=capture_row_side_effect),
        patch("webarchiver.application.capture_manifest._artifact_row", side_effect=artifact_row_side_effect),
        patch(
            "webarchiver.application.capture_manifest.payload_digest_index_reference_matches",
            return_value=[indexed_reference],
        ) as mock_index,
        patch(
            "webarchiver.application.capture_manifest._capture_revisit_reference_match_rows",
            side_effect=AssertionError("artifact scan fallback should not run when digest index has a usable reference"),
        ),
    ):
        result = build_capture_warc(db, capture_kind="get", capture_id=7)

    mock_index.assert_called_once()
    assert result is not None
    assert b"WARC-Type: revisit\r\n" in result
    assert b"WARC-Type: response\r\n" not in result
    assert b"WARC-Refers-To-Target-URI: https://example.com/reference-from-index\r\n" in result
    assert b"WARC-Refers-To-Date: 2026-05-10T08:00:00Z\r\n" in result
    assert b"WARC-Payload-Digest: sha256:" + payload_digest.encode("ascii") + b"\r\n" in result
    assert payload not in result


def test_build_capture_warc_keeps_response_when_duplicate_payload_reference_is_later() -> None:
    from webarchiver.db.models import GetArtifact, GetCapture, PostCapture, TopicFrontierState, Url

    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    later_finished_at = datetime(2026, 5, 12, 8, 0, tzinfo=UTC)
    payload = b"<html><body>current first body</body></html>"
    payload_digest = hashlib.sha256(payload).hexdigest()
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8"},
        final_url="https://example.com/current",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/current.html",
        content_hash=payload_digest,
        size_bytes=len(payload),
        content_type_code=12,
        is_deleted=False,
    )
    later_capture = SimpleNamespace(
        id=9,
        artifact_id=101,
        http_status=200,
        content_type_code=12,
        final_url="https://example.com/later",
        started_at=None,
        finished_at=later_finished_at,
        is_deleted=False,
    )
    later_artifact = SimpleNamespace(
        id=101,
        storage_path="get-artifacts/later.html",
        content_hash=payload_digest,
        size_bytes=len(payload),
        content_type_code=12,
        is_deleted=False,
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            TopicFrontierState: _ModelQuery(one=None),
            (GetCapture, GetArtifact): _ModelQuery(rows=[(capture, artifact), (later_capture, later_artifact)]),
            (PostCapture, GetArtifact): _ModelQuery(rows=[]),
        }
    )
    storage = MagicMock()
    storage.get_bytes.return_value = payload

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_warc(db, capture_kind="get", capture_id=7)

    assert result is not None
    assert b"WARC-Type: response\r\n" in result
    assert b"WARC-Type: revisit\r\n" not in result
    assert payload in result


def test_build_capture_warc_prefixes_stream_with_warcinfo_record() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=37,
        content_type_code=12,
        is_deleted=False,
    )
    db = MagicMock()
    db.query.side_effect = [_query_returning(capture), _query_returning(url), _query_returning(artifact), _query_returning(None)]
    payload_bytes = b"<html><body>archived</body></html>"
    storage = MagicMock()
    storage.get_bytes.return_value = payload_bytes

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_warc(db, capture_kind="get", capture_id=7)

    assert result is not None
    first_record, rest = result.split(b"\r\n\r\n", 1)
    assert b"WARC-Type: warcinfo\r\n" in first_record
    assert b"Content-Type: application/warc-fields\r\n" in first_record
    assert b"software: webarchiver-built-in-stream-warc-writer\r\n" in rest
    assert b"source-capture-kind: get\r\n" in rest
    assert b"source-capture-id: 7\r\n" in rest
    assert b"record-count: 1\r\n" in rest
    assert b"WARC-Type: response\r\n" in rest


def test_build_capture_warc_links_records_to_warcinfo_record() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=37,
        content_type_code=12,
        is_deleted=False,
    )
    db = MagicMock()
    db.query.side_effect = [_query_returning(capture), _query_returning(url), _query_returning(artifact), _query_returning(None)]
    payload_bytes = b"<html><body>archived</body></html>"
    storage = MagicMock()
    storage.get_bytes.return_value = payload_bytes

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_warc(db, capture_kind="get", capture_id=7)

    assert result is not None
    first_header_block = result.split(b"\r\n\r\n", 1)[0]
    warcinfo_id_line = next(line for line in first_header_block.split(b"\r\n") if line.startswith(b"WARC-Record-ID: "))
    warcinfo_id = warcinfo_id_line.removeprefix(b"WARC-Record-ID: ")
    assert b"WARC-Warcinfo-ID: " + warcinfo_id + b"\r\n" in result.split(b"WARC-Type: response\r\n", 1)[1]


def test_build_capture_warc_serializes_stored_post_request_artifact_as_http_message() -> None:
    capture = SimpleNamespace(
        id=8,
        url_id=5,
        script_id=4,
        request_artifact_id=11,
        response_artifact_id=12,
        trigger_type=SimpleNamespace(value="manual"),
        status=SimpleNamespace(value="completed"),
        http_status=201,
        content_type_code=13,
        response_headers_json={"Content-Type": "text/html"},
        final_url="https://example.com/post-result",
        session_credential_id=77,
        started_at=None,
        finished_at=datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
        is_deleted=False,
    )
    url = SimpleNamespace(id=5, original_url="https://example.com/form?step=1")
    request_artifact = SimpleNamespace(
        id=11,
        storage_path="post-artifacts/request.bin",
        content_hash="b" * 64,
        size_bytes=15,
        content_type_code=None,
        is_deleted=False,
    )
    response_artifact = SimpleNamespace(
        id=12,
        storage_path="get-artifacts/response.html",
        content_hash="c" * 64,
        size_bytes=18,
        content_type_code=13,
        is_deleted=False,
    )
    db = MagicMock()
    db.query.side_effect = [
        _query_returning(capture),
        _query_returning(url),
        _query_returning(request_artifact),
        _query_returning(response_artifact),
        _query_returning(None),
    ]
    storage = MagicMock()
    storage.get_bytes.side_effect = [b"field=value&x=1", b"<html>saved</html>"]

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_warc(db, capture_kind="post", capture_id=8)

    assert result is not None
    assert b"WARC-Type: request\r\n" in result
    assert b"Content-Type: application/http; msgtype=request\r\n" in result
    assert b"\r\n\r\nPOST /form?step=1 HTTP/1.1\r\n" in result
    assert b"Host: example.com\r\n" in result
    assert b"Content-Length: 15\r\n" in result
    assert b"\r\n\r\nfield=value&x=1\r\n\r\n" in result
    storage.get_bytes.assert_any_call("post-artifacts/request.bin")


def test_build_capture_warc_serializes_topic_relevance_headers() -> None:
    from webarchiver.db.models import GetArtifact, GetCapture, TopicFrontierState, Url

    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="frontier"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=37,
        content_type_code=12,
        is_deleted=False,
    )
    frontier_state = SimpleNamespace(
        url_id=4,
        topic_score=82,
        uncertainty_score=18,
        priority_score=70,
        score_breakdown_json={
            "scorer_version": "topic-link-scorer-v2",
            "source": "topic_frontier_projection",
        },
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            TopicFrontierState: _ModelQuery(one=frontier_state),
        }
    )
    storage = MagicMock()
    storage.get_bytes.return_value = b"<html><body>archived</body></html>"

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_warc(db, capture_kind="get", capture_id=7)

    assert result is not None
    assert b"WebArchiver-Topic-Score: 82\r\n" in result
    assert b"WebArchiver-Topic-Uncertainty: 18\r\n" in result
    assert b"WebArchiver-Topic-Priority: 70\r\n" in result
    assert b"WebArchiver-Topic-Scorer-Version: topic-link-scorer-v2\r\n" in result
    assert b"WebArchiver-Topic-Relevance-Source: topic_frontier_projection\r\n" in result


def test_build_capture_warc_serializes_replay_qa_status_header_on_response_records() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=37,
        content_type_code=12,
        is_deleted=False,
    )
    db = MagicMock()
    db.query.side_effect = [_query_returning(capture), _query_returning(url), _query_returning(artifact), _query_returning(None)]
    storage = MagicMock()
    storage.get_bytes.return_value = b"<html><body>archived</body></html>"

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_warc(db, capture_kind="get", capture_id=7)

    assert result is not None
    response_headers = result.split(b"WARC-Type: response\r\n", 1)[1].split(b"\r\n\r\n", 1)[0]
    assert b"WebArchiver-Replay-QA-Version: 2026-05-12.1\r\n" in response_headers
    assert b"WebArchiver-Replay-QA-Status: passed\r\n" in response_headers


def test_build_capture_warc_serializes_replay_qa_failure_header_on_response_records() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="failed"),
        http_status=200,
        content_type_code=12,
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=37,
        content_type_code=12,
        is_deleted=False,
    )
    db = MagicMock()
    db.query.side_effect = [_query_returning(capture), _query_returning(url), _query_returning(artifact), _query_returning(None)]
    storage = MagicMock()
    storage.get_bytes.return_value = b"<html><body>archived</body></html>"

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_warc(db, capture_kind="get", capture_id=7)

    assert result is not None
    response_headers = result.split(b"WARC-Type: response\r\n", 1)[1].split(b"\r\n\r\n", 1)[0]
    assert b"WebArchiver-Replay-QA-Status: failed\r\n" in response_headers
    assert b"WebArchiver-Replay-QA-Failures: capture_not_completed\r\n" in response_headers


def test_build_capture_warc_serializes_dependency_qa_summary_headers_on_response_records() -> None:
    from webarchiver.db.models import ContentTypeCode, GetArtifact, GetCapture, TopicFrontierState, Url

    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8"},
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=37,
        content_type_code=12,
        is_deleted=False,
    )
    archived_capture = SimpleNamespace(final_url="https://example.com/app.css", is_deleted=False)
    content_type = SimpleNamespace(id=12, name="text/html; charset=utf-8")
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture, rows=[capture, archived_capture]),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            TopicFrontierState: _ModelQuery(one=None),
            ContentTypeCode: _ModelQuery(one=content_type),
        }
    )
    storage = MagicMock()
    storage.get_bytes.side_effect = [
        b'<html><head><link href="/app.css"><script src="/missing.js"></script></head></html>',
        b'<html><body>archived</body></html>',
    ]

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_warc(db, capture_kind="get", capture_id=7)

    assert result is not None
    response_headers = result.split(b"WARC-Type: response\r\n", 1)[1].split(b"\r\n\r\n", 1)[0]
    assert b"WebArchiver-Dependency-QA-Status: failed\r\n" in response_headers
    assert b"WebArchiver-Dependency-QA-Checked: 2\r\n" in response_headers
    assert b"WebArchiver-Dependency-QA-Archived: 1\r\n" in response_headers
    assert b"WebArchiver-Dependency-QA-Missing: 1\r\n" in response_headers


def test_build_capture_warc_dependency_qa_uses_html_like_payload_when_content_type_is_missing() -> None:
    from webarchiver.db.models import GetArtifact, GetCapture, TopicFrontierState, Url

    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=None,
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.bin",
        content_hash="a" * 64,
        size_bytes=37,
        content_type_code=None,
        is_deleted=False,
    )
    archived_capture = SimpleNamespace(final_url="https://example.com/app.css", is_deleted=False)
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture, rows=[capture, archived_capture]),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            TopicFrontierState: _ModelQuery(one=None),
        }
    )
    storage = MagicMock()
    storage.get_bytes.return_value = b'<html><head><link href="/app.css"></head></html>'

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_warc(db, capture_kind="get", capture_id=7)

    assert result is not None
    response_headers = result.split(b"WARC-Type: response\r\n", 1)[1].split(b"\r\n\r\n", 1)[0]
    assert b"WebArchiver-Dependency-QA-Status: passed\r\n" in response_headers
    assert b"WebArchiver-Dependency-QA-Checked: 1\r\n" in response_headers


def test_build_capture_wacz_packages_single_get_capture_components() -> None:
    from webarchiver.db.models import GetArtifact, GetCapture, TopicFrontierState, Url

    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8"},
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=37,
        content_type_code=12,
        is_deleted=False,
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            TopicFrontierState: _ModelQuery(),
        }
    )
    payload_bytes = b"<html><body>archived</body></html>"
    storage = MagicMock()
    storage.get_bytes.return_value = payload_bytes

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        payload = build_capture_wacz(db, capture_kind="get", capture_id=7)

    assert payload is not None
    with ZipFile(BytesIO(payload)) as archive:
        assert set(archive.namelist()) == {
            "archive/capture-get-7.warc",
            "indexes/index.cdxj",
            "pages/pages.jsonl",
            "datapackage.json",
            "datapackage-digest.json",
        }
        warc_bytes = archive.read("archive/capture-get-7.warc")
        cdxj_bytes = archive.read("indexes/index.cdxj")
        pages_bytes = archive.read("pages/pages.jsonl")
        datapackage = json.loads(archive.read("datapackage.json"))
        datapackage_digest = json.loads(archive.read("datapackage-digest.json"))

    assert warc_bytes.startswith(b"WARC/1.1\r\n")
    assert b"WARC-Type: response\r\n" in warc_bytes
    response_record = warc_bytes[warc_bytes.index(b"WARC-Type: response\r\n") - len(b"WARC/1.1\r\n") :]
    response_offset = warc_bytes.index(response_record)
    response_length = len(response_record)
    response_digest = hashlib.sha256(payload_bytes).hexdigest()
    expected_cdxj = (
        'com,example)/page 20260511093000 {"url":"https://example.com/page","mime":"text/html",'
        f'"status":"200","digest":"{response_digest}",'
        f'"length":{response_length},"offset":{response_offset},"filename":"archive/capture-get-7.warc",'
        '"source_artifact_storage_path":"get-artifacts/aa/page.html",'
        '"source":"warc.records","artifact_id":99}\n'
    ).encode("ascii")
    assert cdxj_bytes == expected_cdxj
    assert pages_bytes == (
        b'{"url":"https://example.com/page","ts":"2026-05-11T09:30:00Z","title":"",'
        b'"source":"manifest.capture","capture_kind":"get","capture_id":7,'
        b'"replay_url":"/api/captures/get/7/render"}\n'
    )
    assert datapackage["profile"] == "data-package"
    assert datapackage["wacz_version"] == "1.1.1"
    assert datapackage["name"] == "webarchiver-capture-get-7"
    assert datapackage["created"] == "2026-05-11T09:30:00Z"
    assert datapackage["modified"] == "2026-05-11T09:30:00Z"
    assert datapackage["software"] == "WebArchiver built-in WACZ exporter"
    assert datapackage["mainPageUrl"] == "https://example.com/page"
    assert datapackage["mainPageDate"] == "2026-05-11T09:30:00Z"
    assert datapackage["resources"] == [
        {
            "name": "warc",
            "path": "archive/capture-get-7.warc",
            "mediatype": "application/warc",
            "bytes": len(warc_bytes),
            "hash": f"sha256:{hashlib.sha256(warc_bytes).hexdigest()}",
        },
        {
            "name": "cdxj",
            "path": "indexes/index.cdxj",
            "mediatype": "application/cdxj+plain",
            "bytes": len(cdxj_bytes),
            "hash": f"sha256:{hashlib.sha256(cdxj_bytes).hexdigest()}",
        },
        {
            "name": "pages",
            "path": "pages/pages.jsonl",
            "mediatype": "application/jsonl",
            "bytes": len(pages_bytes),
            "hash": f"sha256:{hashlib.sha256(pages_bytes).hexdigest()}",
        },
    ]
    datapackage_bytes = json.dumps(datapackage, sort_keys=True, separators=(",", ":")).encode("utf-8")
    assert datapackage_digest == {
        "path": "datapackage.json",
        "hash": f"sha256:{hashlib.sha256(datapackage_bytes).hexdigest()}",
        "bytes": len(datapackage_bytes),
    }


def test_build_capture_wacz_cdxj_digest_is_derived_from_exported_payload() -> None:
    from webarchiver.db.models import GetArtifact, GetCapture, TopicFrontierState, Url

    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    payload = b"<html><body>actual package bytes</body></html>"
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8"},
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="0" * 64,
        size_bytes=len(payload),
        content_type_code=12,
        is_deleted=False,
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            TopicFrontierState: _ModelQuery(),
        }
    )
    storage = MagicMock()
    storage.get_bytes.return_value = payload

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        package = build_capture_wacz(db, capture_kind="get", capture_id=7)

    assert package is not None
    with ZipFile(BytesIO(package)) as archive:
        cdxj_line = archive.read("indexes/index.cdxj").decode("utf-8").strip()

    cdxj_metadata = json.loads(cdxj_line.split(" ", 2)[2])
    assert cdxj_metadata["digest"] == hashlib.sha256(payload).hexdigest()
    assert cdxj_metadata["digest"] != "0" * 64


def test_build_capture_wacz_indexes_duplicate_response_revisit_record() -> None:
    from webarchiver.db.models import (
        CaptureSearchDocument,
        GetArtifact,
        GetCapture,
        PostCapture,
        TopicFrontierState,
        Url,
    )

    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    reference_finished_at = datetime(2026, 5, 10, 8, 0, tzinfo=UTC)
    payload = b"<html><body>duplicate package body</body></html>"
    payload_digest = hashlib.sha256(payload).hexdigest()
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8"},
        final_url="https://example.com/current",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/current.html",
        content_hash=payload_digest,
        size_bytes=len(payload),
        content_type_code=12,
        is_deleted=False,
    )
    reference_capture = SimpleNamespace(
        id=3,
        artifact_id=55,
        http_status=200,
        content_type_code=12,
        final_url="https://example.com/reference",
        started_at=None,
        finished_at=reference_finished_at,
        is_deleted=False,
    )
    reference_artifact = SimpleNamespace(
        id=55,
        storage_path="get-artifacts/reference.html",
        content_hash=payload_digest,
        size_bytes=len(payload),
        content_type_code=12,
        is_deleted=False,
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            TopicFrontierState: _ModelQuery(one=None),
            CaptureSearchDocument: _ModelQuery(one=None),
            (GetCapture, GetArtifact): _ModelQuery(rows=[(capture, artifact), (reference_capture, reference_artifact)]),
            (PostCapture, GetArtifact): _ModelQuery(rows=[]),
        }
    )
    storage = MagicMock()
    storage.get_bytes.return_value = payload

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        package = build_capture_wacz(db, capture_kind="get", capture_id=7)

    assert package is not None
    with ZipFile(BytesIO(package)) as archive:
        warc_bytes = archive.read("archive/capture-get-7.warc")
        cdxj_line = archive.read("indexes/index.cdxj").decode("utf-8").strip()

    revisit_type_offset = warc_bytes.index(b"WARC-Type: revisit\r\n")
    revisit_offset = warc_bytes.rfind(b"WARC/1.1\r\n", 0, revisit_type_offset)
    revisit_record = warc_bytes[revisit_offset:]
    cdxj_metadata = json.loads(cdxj_line.split(" ", 2)[2])
    assert cdxj_metadata["url"] == "https://example.com/current"
    assert cdxj_metadata["digest"] == payload_digest
    assert cdxj_metadata["offset"] == revisit_offset
    assert cdxj_metadata["length"] == len(revisit_record)
    assert b"<html><body>duplicate package body</body></html>" not in revisit_record


def test_build_capture_wacz_indexes_post_response_revisit_after_request_record() -> None:
    from webarchiver.db.models import (
        CaptureSearchDocument,
        GetArtifact,
        GetCapture,
        PostArtifact,
        PostCapture,
        TopicFrontierState,
        Url,
    )

    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    reference_finished_at = datetime(2026, 5, 10, 8, 0, tzinfo=UTC)
    request_payload = b"field=value"
    response_payload = b"<html><body>duplicate post response</body></html>"
    response_digest = hashlib.sha256(response_payload).hexdigest()
    capture = SimpleNamespace(
        id=8,
        url_id=5,
        script_id=4,
        request_artifact_id=11,
        response_artifact_id=12,
        trigger_type=SimpleNamespace(value="manual"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8"},
        final_url="https://example.com/post-result",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=5, original_url="https://example.com/form")
    request_artifact = SimpleNamespace(
        id=11,
        storage_path="post-artifacts/request.bin",
        content_hash=hashlib.sha256(request_payload).hexdigest(),
        size_bytes=len(request_payload),
        content_type_code=None,
        is_deleted=False,
    )
    response_artifact = SimpleNamespace(
        id=12,
        storage_path="get-artifacts/post-response.html",
        content_hash=response_digest,
        size_bytes=len(response_payload),
        content_type_code=12,
        is_deleted=False,
    )
    reference_capture = SimpleNamespace(
        id=3,
        artifact_id=55,
        http_status=200,
        content_type_code=12,
        final_url="https://example.com/reference-response",
        started_at=None,
        finished_at=reference_finished_at,
        is_deleted=False,
    )
    reference_artifact = SimpleNamespace(
        id=55,
        storage_path="get-artifacts/reference-response.html",
        content_hash=response_digest,
        size_bytes=len(response_payload),
        content_type_code=12,
        is_deleted=False,
    )
    db = _ModelDb(
        {
            PostCapture: _ModelQuery(one=capture),
            Url: _ModelQuery(one=url),
            PostArtifact: _ModelQuery(one=request_artifact),
            GetArtifact: _ModelQuery(one=response_artifact),
            TopicFrontierState: _ModelQuery(one=None),
            CaptureSearchDocument: _ModelQuery(one=None),
            (GetCapture, GetArtifact): _ModelQuery(rows=[(reference_capture, reference_artifact)]),
            (PostCapture, GetArtifact): _ModelQuery(rows=[(capture, response_artifact)]),
        }
    )
    storage = MagicMock()
    storage.get_bytes.side_effect = [request_payload, response_payload]

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        package = build_capture_wacz(db, capture_kind="post", capture_id=8)

    assert package is not None
    with ZipFile(BytesIO(package)) as archive:
        warc_bytes = archive.read("archive/capture-post-8.warc")
        cdxj_line = archive.read("indexes/index.cdxj").decode("utf-8").strip()

    request_type_offset = warc_bytes.index(b"WARC-Type: request\r\n")
    request_offset = warc_bytes.rfind(b"WARC/1.1\r\n", 0, request_type_offset)
    revisit_type_offset = warc_bytes.index(b"WARC-Type: revisit\r\n")
    revisit_offset = warc_bytes.rfind(b"WARC/1.1\r\n", 0, revisit_type_offset)
    revisit_record = warc_bytes[revisit_offset:]
    cdxj_metadata = json.loads(cdxj_line.split(" ", 2)[2])
    assert cdxj_metadata["url"] == "https://example.com/post-result"
    assert cdxj_metadata["digest"] == response_digest
    assert cdxj_metadata["offset"] == revisit_offset
    assert cdxj_metadata["offset"] != request_offset
    assert cdxj_metadata["length"] == len(revisit_record)
    assert response_payload not in revisit_record


def test_build_capture_wacz_uses_started_at_for_package_timestamps_when_finished_at_missing() -> None:
    from webarchiver.db.models import GetArtifact, GetCapture, TopicFrontierState, Url

    started_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8"},
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=started_at,
        finished_at=None,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=37,
        content_type_code=12,
        is_deleted=False,
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            TopicFrontierState: _ModelQuery(),
        }
    )
    storage = MagicMock()
    storage.get_bytes.return_value = b"<html><body>archived</body></html>"

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        package = build_capture_wacz(db, capture_kind="get", capture_id=7)

    assert package is not None
    with ZipFile(BytesIO(package)) as archive:
        warc_bytes = archive.read("archive/capture-get-7.warc")
        cdxj_line = archive.read("indexes/index.cdxj").decode("utf-8").strip()
        pages_line = json.loads(archive.read("pages/pages.jsonl").decode("utf-8").strip())
        datapackage = json.loads(archive.read("datapackage.json"))

    assert b"WARC-Date: 2026-05-11T09:30:00Z\r\n" in warc_bytes
    assert cdxj_line.startswith("com,example)/page 20260511093000 ")
    assert pages_line["ts"] == "2026-05-11T09:30:00Z"
    assert datapackage["created"] == "2026-05-11T09:30:00Z"
    assert datapackage["modified"] == "2026-05-11T09:30:00Z"
    assert datapackage["mainPageDate"] == "2026-05-11T09:30:00Z"


def test_build_capture_wacz_uses_search_document_title_for_pages_jsonl() -> None:
    from webarchiver.db.models import CaptureSearchDocument, GetArtifact, GetCapture, TopicFrontierState, Url

    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8"},
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=37,
        content_type_code=12,
        is_deleted=False,
    )
    search_document = SimpleNamespace(
        indexed_fields_json={
            "readable_text_extraction": {
                "readability_signal": {
                    "derived_metadata": {
                        "leading_heading": "Zip title from heading",
                    }
                }
            }
        }
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            TopicFrontierState: _ModelQuery(),
            CaptureSearchDocument: _ModelQuery(one=search_document),
        }
    )
    storage = MagicMock()
    storage.get_bytes.return_value = b"<html><body>archived</body></html>"

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        payload = build_capture_wacz(db, capture_kind="get", capture_id=7)

    assert payload is not None
    with ZipFile(BytesIO(payload)) as archive:
        pages_bytes = archive.read("pages/pages.jsonl")

    assert pages_bytes == (
        b'{"url":"https://example.com/page","ts":"2026-05-11T09:30:00Z","title":"Zip title from heading",'
        b'"source":"manifest.capture + search.readable_text_extraction","capture_kind":"get","capture_id":7,'
        b'"replay_url":"/api/captures/get/7/render"}\n'
    )


def test_build_capture_export_package_describes_topic_relevance_warc_record_metadata() -> None:
    from webarchiver.db.models import GetArtifact, GetCapture, TopicFrontierState, Url

    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="frontier"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=37,
        content_type_code=12,
        is_deleted=False,
    )
    frontier_state = SimpleNamespace(
        url_id=4,
        topic_score=82,
        uncertainty_score=18,
        priority_score=70,
        score_breakdown_json={
            "scorer_version": "topic-link-scorer-v2",
            "source": "topic_frontier_projection",
        },
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            TopicFrontierState: _ModelQuery(one=frontier_state),
        }
    )

    result = build_capture_export_package(db, capture_kind="get", capture_id=7)

    assert result is not None
    [record] = result["portable_formats"]["warc"]["records"]
    assert record["topic_relevance"] == result["manifest"]["capture"]["topic_relevance"]


def test_build_capture_manifest_marks_replay_qa_failed_for_incomplete_evidence() -> None:
    capture = SimpleNamespace(
        id=10,
        url_id=6,
        script_id=5,
        artifact_id=13,
        trigger_type=SimpleNamespace(value="manual"),
        status=SimpleNamespace(value="failed"),
        http_status=500,
        content_type_code=12,
        final_url="https://example.com/broken",
        session_credential_id=None,
        started_at=None,
        finished_at=None,
        is_deleted=False,
    )
    url = SimpleNamespace(id=6, original_url="https://example.com/broken")
    artifact = SimpleNamespace(
        id=13,
        storage_path="get-artifacts/broken.html",
        content_hash=None,
        size_bytes=-1,
        content_type_code=12,
        is_deleted=False,
    )
    db = MagicMock()
    db.query.side_effect = [_query_returning(capture), _query_returning(url), _query_returning(artifact), _query_returning(None)]

    result = build_capture_manifest(db, capture_kind="get", capture_id=10)

    assert result["replay"]["replay_ready"] is False
    assert result["replay_qa"] == {
        "qa_version": "2026-05-12.1",
        "status": "failed",
        "checks": {
            "response_artifact_present": True,
            "required_artifacts_present": True,
            "artifact_hashes_present": False,
            "artifact_sizes_present": False,
            "render_url_present": True,
            "capture_completed": False,
        },
        "failures": [
            "artifact_hashes_missing",
            "artifact_sizes_missing",
            "capture_not_completed",
        ],
    }
