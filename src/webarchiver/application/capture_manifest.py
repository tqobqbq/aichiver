from __future__ import annotations

from datetime import UTC, datetime
import hashlib
from io import BytesIO
import json
from types import SimpleNamespace
from typing import cast
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid4, uuid5
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from webarchiver.db.models import (
    CapturePayloadDigestIndex,
    CaptureSearchDocument,
    ContentTypeCode,
    GetArtifact,
    GetCapture,
    PostArtifact,
    PostCapture,
    TopicFrontierState,
    Url,
)
from webarchiver.application.payload_digest_index import payload_digest_index_reference_matches
from webarchiver.readable_text import READABLE_TEXT_EXTRACTION_DESCRIPTOR
from webarchiver.replay.export import build_dependency_index, decide_replay_rewrite
from webarchiver.replay.memento import memento_descriptor_for_capture
from webarchiver.scheduler.url_identity import surt_canonical_key
from webarchiver.storage.factory import build_artifact_storage

MANIFEST_VERSION = "2026-05-11.1"
EXPORT_PACKAGE_VERSION = "2026-05-12.2"
REPLAY_QA_VERSION = "2026-05-12.1"
WACZ_VERSION = "1.1.1"
WARC_REVISIT_IDENTICAL_PAYLOAD_DIGEST_PROFILE = "http://netpreserve.org/warc/1.1/revisit/identical-payload-digest"
PAYLOAD_REUSE_TOP_DUPLICATE_LIMIT = 10
PAYLOAD_DIGEST_INDEX_TOP_SHARD_LIMIT = 10


def capture_payload_digest_index_key(
    *,
    payload_digest: str,
    content_length: int,
    content_type: str | None = None,
    shard_count: int = 1024,
) -> dict[str, object]:
    digest = _normalize_sha256_payload_digest(payload_digest)
    if isinstance(content_length, bool) or content_length < 0:
        raise ValueError("content_length must be >= 0")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    digest_prefix = digest.removeprefix("sha256:")[:16]
    shard_id = int(digest_prefix, 16) % shard_count
    bucket_bytes = _power_of_two_bucket_bytes(content_length)
    bucket_label = _byte_bucket_label(bucket_bytes)
    content_type_bucket = _content_type_bucket(content_type)

    return {
        "profile": "warc-revisit-payload-digest-index-key-v1",
        "digest_algorithm": "sha256",
        "payload_digest": digest,
        "digest_prefix": digest_prefix,
        "shard_count": shard_count,
        "shard_id": shard_id,
        "content_length": content_length,
        "content_length_bucket_bytes": bucket_bytes,
        "content_length_bucket": bucket_label,
        "content_type_bucket": content_type_bucket,
        "index_key": f"shard={shard_id:04d}|digest={digest_prefix}|len={bucket_label}|type={content_type_bucket}",
        "raw_url_persisted": False,
        "payload_persisted": False,
        "limitations": [
            "diagnostic_index_key_only",
            "not_runtime_lookup",
            "not_payload_integrity_verification",
            "not_access_control_decision",
        ],
    }


_PRESERVATION_EVENT_OUTCOMES = {"success", "failure", "warning", "skipped", "manual_review_required"}


def record_capture_preservation_event(
    db: Session,
    *,
    event_type: str,
    object_identifier: str,
    event_outcome: str = "success",
    event_detail_bucket: str | None = None,
    event_id: str | None = None,
    event_time: datetime | None = None,
    object_digest: str | None = None,
    payload_digest: str | None = None,
    object_size_bytes: int | None = None,
    linking_agent_identifier: str | None = None,
    linking_object_identifier: str | None = None,
    related_capture_kind: str | None = None,
    related_capture_id: int | None = None,
    artifact_kind: str | None = None,
    artifact_id: int | None = None,
) -> dict[str, object]:
    normalized_event_type = _required_preservation_token(event_type, field_name="event_type", max_length=64)
    normalized_event_outcome = _required_preservation_token(
        event_outcome,
        field_name="event_outcome",
        max_length=32,
        allowed_values=_PRESERVATION_EVENT_OUTCOMES,
    )
    normalized_object_identifier = _required_preservation_object_identifier(object_identifier)
    normalized_event_id = _optional_preservation_token(event_id, max_length=96) or f"preservation-event:{uuid4().hex}"
    observed_at = event_time or datetime.now(UTC)
    event_day = observed_at.date().isoformat()
    object_identifier_hash = hashlib.sha256(normalized_object_identifier.encode("utf-8")).hexdigest()
    object_digest_prefix = _preservation_digest_prefix(object_digest)
    payload_digest_prefix = _preservation_digest_prefix(payload_digest)
    object_size_bucket = _preservation_object_size_bucket(object_size_bytes)
    normalized_event_detail_bucket = _optional_preservation_token(event_detail_bucket, max_length=64)
    normalized_related_capture_kind = _optional_preservation_kind(related_capture_kind)
    normalized_artifact_kind = _optional_preservation_kind(artifact_kind)
    normalized_related_capture_id = _optional_non_negative_int(related_capture_id, field_name="related_capture_id")
    normalized_artifact_id = _optional_non_negative_int(artifact_id, field_name="artifact_id")
    agent_hash_prefix = _optional_identifier_hash_prefix(linking_agent_identifier)
    linking_object_hash_prefix = _optional_identifier_hash_prefix(linking_object_identifier)
    event_key = _preservation_event_key(
        preservation_event_id=normalized_event_id,
        event_day=event_day,
        object_identifier_hash=object_identifier_hash,
    )
    event_json = {
        "profile": "premis-inspired-compact-preservation-event-row-v1",
        "event_type": normalized_event_type,
        "event_outcome": normalized_event_outcome,
        "event_detail_bucket": normalized_event_detail_bucket,
        "event_datetime": observed_at.isoformat(),
        "event_day": event_day,
        "object_identifier_hash_prefix": object_identifier_hash[:16],
        "object_digest_prefix": object_digest_prefix,
        "payload_digest_prefix": payload_digest_prefix,
        "object_size_bucket": object_size_bucket,
        "linking_agent_identifier_hash_prefix": agent_hash_prefix,
        "linking_object_identifier_hash_prefix": linking_object_hash_prefix,
        "related_capture_kind": normalized_related_capture_kind,
        "related_capture_id": normalized_related_capture_id,
        "artifact_kind": normalized_artifact_kind,
        "artifact_id": normalized_artifact_id,
        "raw_url_persisted": False,
        "raw_object_identifier_persisted": False,
        "raw_agent_identifier_persisted": False,
        "payload_bytes_persisted": False,
        "artifact_path_persisted": False,
        "raw_event_detail_persisted": False,
    }
    return {
        "profile": "premis-inspired-compact-preservation-event-log-removed-v1",
        "source": "removed_preservation_event_log",
        "event_log_id": None,
        "event_key": event_key,
        "preservation_event_id": normalized_event_id,
        "event_day": event_day,
        "event_type": normalized_event_type,
        "event_outcome": normalized_event_outcome,
        "event_detail_bucket": normalized_event_detail_bucket,
        "object_identifier_hash_prefix": object_identifier_hash[:16],
        "object_digest_prefix": object_digest_prefix,
        "payload_digest_prefix": payload_digest_prefix,
        "object_size_bucket": object_size_bucket,
        "linking_agent_identifier_hash_prefix": agent_hash_prefix,
        "linking_object_identifier_hash_prefix": linking_object_hash_prefix,
        "related_capture_kind": normalized_related_capture_kind,
        "related_capture_id": normalized_related_capture_id,
        "artifact_kind": normalized_artifact_kind,
        "artifact_id": normalized_artifact_id,
        "event_json": event_json,
        "removed_ledger_table_query": False,
        "event_log_write_skipped": True,
        "event_log_policy": {
            "append_only": False,
            "object_identifier_stored_as_hash": True,
            "agent_identifier_stored_as_hash": agent_hash_prefix is not None,
            "raw_url_persisted": False,
            "raw_object_identifier_persisted": False,
            "payload_bytes_persisted": False,
            "artifact_path_persisted": False,
            "raw_event_detail_persisted": False,
        },
        "limitations": [
            "preservation_event_log_removed_from_final_schema",
            "removed_ledger_table_query_false",
            "no_preservation_event_row_written",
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
        ],
    }


def capture_system_storage_envelope_summary(
    *,
    expected_capture_count: int = 100_000_000_000,
    average_payload_bytes: int = 65_536,
    revisit_skip_rate: float = 0.70,
    chunk_dedup_ratio: float = 0.30,
    tier_b_bytes_per_capture: int = 8_192,
    tier_a_bytes_per_capture_addition: int = 32_768,
    tier_l_bytes_per_capture_addition: int = 524_288,
    tier_a_promotion_rate: float = 0.02,
    tier_l_promotion_rate: float = 0.001,
    wat_bytes_per_capture: int = 8_192,
    wet_bytes_per_capture: int = 4_096,
    derived_corpus_coverage_rate: float = 0.05,
    baseline_extracted_bytes_per_capture: int = 3_072,
    ai_extracted_bytes_per_capture: int = 512,
    ai_script_coverage_rate: float = 0.6,
) -> dict[str, object]:
    """Aggregate operator view of expected system storage at billion-scale.

    Surfaces the four independent storage layers covered by this
    project's capacity plans, computed against a single
    expected_capture_count:

      A. raw payload (after WARC-revisit per-response dedupe; chunk
         dedupe is applied above that as a further layer of saving).
      B. tier evidence (additive tier B + tier A + tier L per
         capture_tier_readiness_plan).
      C. derived corpus (selective WAT/WET coverage per
         capture_derived_corpus_capacity_plan).
      D. AI extraction (selective AI typed-fields + fallback
         readable_text per generated saved_information_yield_plan).

    Each layer reports its baseline (naive worst case), current target
    (with all configured savings), and savings_rate vs that baseline.
    The aggregate is the sum of layer totals; it is NOT a single
    "saved vs single global baseline" number, because the layers do
    not share a common naive baseline.

    This is a metadata-only operator view. It does not run any
    underlying plan helper; it only reports the sums an operator would
    compute by reading each plan endpoint individually.
    """
    if isinstance(expected_capture_count, bool) or expected_capture_count < 1:
        raise ValueError("expected_capture_count must be >= 1")
    if isinstance(average_payload_bytes, bool) or average_payload_bytes < 1:
        raise ValueError("average_payload_bytes must be >= 1")
    if isinstance(revisit_skip_rate, bool) or not 0 <= revisit_skip_rate < 1:
        raise ValueError("revisit_skip_rate must be >= 0 and < 1")
    if isinstance(chunk_dedup_ratio, bool) or not 0 <= chunk_dedup_ratio < 1:
        raise ValueError("chunk_dedup_ratio must be >= 0 and < 1")
    if isinstance(tier_b_bytes_per_capture, bool) or tier_b_bytes_per_capture < 1:
        raise ValueError("tier_b_bytes_per_capture must be >= 1")
    if isinstance(tier_a_bytes_per_capture_addition, bool) or tier_a_bytes_per_capture_addition < 1:
        raise ValueError("tier_a_bytes_per_capture_addition must be >= 1")
    if isinstance(tier_l_bytes_per_capture_addition, bool) or tier_l_bytes_per_capture_addition < 1:
        raise ValueError("tier_l_bytes_per_capture_addition must be >= 1")
    if isinstance(tier_a_promotion_rate, bool) or not 0 <= tier_a_promotion_rate <= 1:
        raise ValueError("tier_a_promotion_rate must be >= 0 and <= 1")
    if isinstance(tier_l_promotion_rate, bool) or not 0 <= tier_l_promotion_rate <= 1:
        raise ValueError("tier_l_promotion_rate must be >= 0 and <= 1")
    if tier_l_promotion_rate > tier_a_promotion_rate:
        raise ValueError("tier_l_promotion_rate must be <= tier_a_promotion_rate")
    if isinstance(wat_bytes_per_capture, bool) or wat_bytes_per_capture < 1:
        raise ValueError("wat_bytes_per_capture must be >= 1")
    if isinstance(wet_bytes_per_capture, bool) or wet_bytes_per_capture < 1:
        raise ValueError("wet_bytes_per_capture must be >= 1")
    if isinstance(derived_corpus_coverage_rate, bool) or not 0 <= derived_corpus_coverage_rate <= 1:
        raise ValueError("derived_corpus_coverage_rate must be >= 0 and <= 1")
    if isinstance(baseline_extracted_bytes_per_capture, bool) or baseline_extracted_bytes_per_capture < 1:
        raise ValueError("baseline_extracted_bytes_per_capture must be >= 1")
    if isinstance(ai_extracted_bytes_per_capture, bool) or ai_extracted_bytes_per_capture < 1:
        raise ValueError("ai_extracted_bytes_per_capture must be >= 1")
    if ai_extracted_bytes_per_capture >= baseline_extracted_bytes_per_capture:
        raise ValueError(
            "ai_extracted_bytes_per_capture must be < baseline_extracted_bytes_per_capture"
        )
    if isinstance(ai_script_coverage_rate, bool) or not 0 <= ai_script_coverage_rate <= 1:
        raise ValueError("ai_script_coverage_rate must be >= 0 and <= 1")

    # ---- layer A: raw payload ----
    a_baseline_bytes = expected_capture_count * average_payload_bytes
    a_after_revisit_bytes = int(a_baseline_bytes * (1 - revisit_skip_rate))
    a_after_chunk_dedupe_bytes = int(a_after_revisit_bytes * (1 - chunk_dedup_ratio))
    a_savings_bytes = a_baseline_bytes - a_after_chunk_dedupe_bytes
    a_savings_rate = round(a_savings_bytes / a_baseline_bytes, 3) if a_baseline_bytes else 0.0

    # ---- layer B: tier evidence ----
    b_baseline_bytes_per_capture = (
        tier_b_bytes_per_capture
        + tier_a_bytes_per_capture_addition
        + tier_l_bytes_per_capture_addition
    )
    b_baseline_bytes = expected_capture_count * b_baseline_bytes_per_capture
    b_after_bytes = (
        expected_capture_count * tier_b_bytes_per_capture
        + int(expected_capture_count * tier_a_promotion_rate) * tier_a_bytes_per_capture_addition
        + int(expected_capture_count * tier_l_promotion_rate) * tier_l_bytes_per_capture_addition
    )
    b_savings_bytes = b_baseline_bytes - b_after_bytes
    b_savings_rate = round(b_savings_bytes / b_baseline_bytes, 3) if b_baseline_bytes else 0.0

    # ---- layer C: derived corpus ----
    c_baseline_bytes = expected_capture_count * (wat_bytes_per_capture + wet_bytes_per_capture)
    c_after_bytes = int(
        expected_capture_count
        * derived_corpus_coverage_rate
        * (wat_bytes_per_capture + wet_bytes_per_capture)
    )
    c_savings_bytes = c_baseline_bytes - c_after_bytes
    c_savings_rate = round(c_savings_bytes / c_baseline_bytes, 3) if c_baseline_bytes else 0.0

    # ---- layer D: AI extraction ----
    d_baseline_bytes = expected_capture_count * baseline_extracted_bytes_per_capture
    d_ai_covered = int(expected_capture_count * ai_script_coverage_rate)
    d_fallback = expected_capture_count - d_ai_covered
    d_after_bytes = (
        d_ai_covered * ai_extracted_bytes_per_capture
        + d_fallback * baseline_extracted_bytes_per_capture
    )
    d_savings_bytes = d_baseline_bytes - d_after_bytes
    d_savings_rate = round(d_savings_bytes / d_baseline_bytes, 3) if d_baseline_bytes else 0.0

    aggregate_baseline_bytes = a_baseline_bytes + b_baseline_bytes + c_baseline_bytes + d_baseline_bytes
    aggregate_after_bytes = a_after_chunk_dedupe_bytes + b_after_bytes + c_after_bytes + d_after_bytes
    aggregate_savings_bytes = aggregate_baseline_bytes - aggregate_after_bytes
    aggregate_savings_rate = (
        round(aggregate_savings_bytes / aggregate_baseline_bytes, 3) if aggregate_baseline_bytes else 0.0
    )

    return {
        "profile": "webarchiver-system-storage-envelope-summary-v1",
        "source": "application.capture_manifest.capture_system_storage_envelope_summary",
        "summary_model": (
            "four_independent_layers_raw_payload_tier_evidence_derived_corpus_ai_extraction_each_with_own_baseline"
        ),
        "expected_capture_count": expected_capture_count,
        "layers": [
            {
                "layer": "a_raw_payload",
                "underlying_plan_profiles": [
                    "warc-revisit-records",
                    "restic-inspired-payload-chunk-dedupe-capacity-plan-v1",
                ],
                "baseline_kind": "naive_full_response_per_capture_no_dedupe",
                "baseline_bytes": a_baseline_bytes,
                "baseline_pebibytes": round(a_baseline_bytes / (1024**5), 3),
                "after_savings_bytes": a_after_chunk_dedupe_bytes,
                "after_savings_pebibytes": round(a_after_chunk_dedupe_bytes / (1024**5), 3),
                "savings_bytes": a_savings_bytes,
                "savings_pebibytes": round(a_savings_bytes / (1024**5), 3),
                "savings_rate_vs_baseline": a_savings_rate,
                "savings_layers_applied": ["warc_revisit_per_response_dedupe", "cdc_chunk_dedupe"],
            },
            {
                "layer": "b_tier_evidence",
                "underlying_plan_profiles": [
                    "clueweb22-inspired-capture-tier-readiness-plan-v1",
                ],
                "baseline_kind": "every_capture_promoted_to_tier_l_uniform_full_evidence",
                "baseline_bytes": b_baseline_bytes,
                "baseline_pebibytes": round(b_baseline_bytes / (1024**5), 3),
                "after_savings_bytes": b_after_bytes,
                "after_savings_pebibytes": round(b_after_bytes / (1024**5), 3),
                "savings_bytes": b_savings_bytes,
                "savings_pebibytes": round(b_savings_bytes / (1024**5), 3),
                "savings_rate_vs_baseline": b_savings_rate,
                "savings_layers_applied": [
                    "tier_a_promotion_rate_only_at_top_topic_hit",
                    "tier_l_promotion_rate_only_at_high_topic_hit_and_render_budget",
                ],
            },
            {
                "layer": "c_derived_corpus",
                "underlying_plan_profiles": [
                    "common-crawl-inspired-capture-derived-corpus-capacity-plan-v1",
                ],
                "baseline_kind": "wat_plus_wet_for_every_capture_uniform_full_coverage",
                "baseline_bytes": c_baseline_bytes,
                "baseline_pebibytes": round(c_baseline_bytes / (1024**5), 3),
                "after_savings_bytes": c_after_bytes,
                "after_savings_pebibytes": round(c_after_bytes / (1024**5), 3),
                "savings_bytes": c_savings_bytes,
                "savings_pebibytes": round(c_savings_bytes / (1024**5), 3),
                "savings_rate_vs_baseline": c_savings_rate,
                "savings_layers_applied": ["selective_wat_wet_coverage_above_raw_warc"],
            },
            {
                "layer": "d_ai_extraction",
                "underlying_plan_profiles": [
                    "extruct-trafilatura-inspired-generated-saved-information-yield-plan-v1",
                ],
                "baseline_kind": "every_capture_persists_full_readable_text_baseline_extraction",
                "baseline_bytes": d_baseline_bytes,
                "baseline_pebibytes": round(d_baseline_bytes / (1024**5), 3),
                "after_savings_bytes": d_after_bytes,
                "after_savings_pebibytes": round(d_after_bytes / (1024**5), 3),
                "savings_bytes": d_savings_bytes,
                "savings_pebibytes": round(d_savings_bytes / (1024**5), 3),
                "savings_rate_vs_baseline": d_savings_rate,
                "savings_layers_applied": [
                    "ai_typed_field_extraction_for_covered_captures",
                    "readable_text_fallback_for_uncovered_captures",
                ],
            },
        ],
        "aggregate": {
            "baseline_bytes": aggregate_baseline_bytes,
            "baseline_pebibytes": round(aggregate_baseline_bytes / (1024**5), 3),
            "after_savings_bytes": aggregate_after_bytes,
            "after_savings_pebibytes": round(aggregate_after_bytes / (1024**5), 3),
            "savings_bytes": aggregate_savings_bytes,
            "savings_pebibytes": round(aggregate_savings_bytes / (1024**5), 3),
            "savings_rate_vs_baseline": aggregate_savings_rate,
            "aggregation_kind": "sum_of_layer_totals_each_with_own_baseline",
        },
        "envelope_contract": {
            "raw_warc_remains_primary_anchor_evidence": True,
            "no_layer_replaces_raw_warc": True,
            "layer_baselines_are_not_a_shared_single_global_baseline": True,
            "layer_savings_do_not_compose_arithmetically_into_one_savings_rate": True,
            "operator_should_review_each_underlying_plan_for_full_contract": True,
            "no_runtime_storage_decision_taken_by_this_summary": True,
        },
        "complement_with": {
            "warc_revisit_savings_plan": "live_warc_revisit_observation_for_layer_a",
            "payload_chunk_dedupe_capacity_plan": "chunk_layer_for_layer_a",
            "tier_readiness_plan": "layer_b_per_tier_breakdown",
            "derived_corpus_capacity_plan": "layer_c_wat_wet_promotion_gates_and_regeneration_contract",
            "saved_information_yield_plan": (
                "layer_d_with_template_signature_and_saved_record_index_detail"
            ),
            "topic_link_graph_compression_capacity_plan": (
                "link_graph_storage_is_an_independent_subsystem_not_included_in_capture_storage_envelope"
            ),
        },
        "limitations": [
            "summary_only",
            "no_runtime_storage_decision",
            "independent_layers_treated_additively_not_overlap_modeled",
            "layer_baselines_are_per_layer_not_shared",
            "not_replacement_for_individual_capacity_plans",
            "not_replacement_for_capture_manifest",
            "not_warc_writer",
            "not_wacz_builder",
            "raw_urls_not_returned",
            "payload_bytes_not_read",
            "artifact_paths_not_returned",
            "raw_field_values_not_returned",
        ],
    }


def capture_payload_reuse_observation_profile(db: Session, *, limit: int = 1000) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be >= 1")
    bounded_limit = min(limit, 10_000)
    artifacts: list[tuple[str, object]] = []
    get_rows = (
        db.query(GetArtifact)
        .filter(GetArtifact.is_deleted.is_(False))
        .order_by(GetArtifact.id.desc())
        .limit(bounded_limit)
        .all()
    )
    post_rows = (
        db.query(PostArtifact)
        .filter(PostArtifact.is_deleted.is_(False))
        .order_by(PostArtifact.id.desc())
        .limit(bounded_limit)
        .all()
    )
    artifacts.extend(("get", row) for row in get_rows)
    artifacts.extend(("post", row) for row in post_rows)

    clusters: dict[tuple[str, int, object], dict[str, object]] = {}
    observed_payload_bytes = 0
    for _kind, artifact in artifacts:
        digest = _artifact_payload_digest(artifact)
        size_bytes = int(getattr(artifact, "size_bytes", 0) or 0)
        if digest is None or size_bytes < 0:
            continue
        observed_payload_bytes += size_bytes
        content_type_code = getattr(artifact, "content_type_code", None)
        key = (digest, size_bytes, content_type_code)
        cluster = clusters.setdefault(
            key,
            {
                "payload_digest": digest,
                "content_length": size_bytes,
                "content_type_code": content_type_code,
                "artifact_count": 0,
            },
        )
        cluster["artifact_count"] = int(cluster["artifact_count"]) + 1

    duplicate_clusters = [cluster for cluster in clusters.values() if int(cluster["artifact_count"]) > 1]
    duplicate_artifact_count = sum(int(cluster["artifact_count"]) - 1 for cluster in duplicate_clusters)
    dedupe_candidate_bytes = sum(
        (int(cluster["artifact_count"]) - 1) * int(cluster["content_length"]) for cluster in duplicate_clusters
    )
    duplicate_clusters.sort(
        key=lambda cluster: (
            -((int(cluster["artifact_count"]) - 1) * int(cluster["content_length"])),
            str(cluster["payload_digest"]),
        )
    )
    top_duplicate_payloads = [
        {
            "payload_digest_prefix": str(cluster["payload_digest"])[:23],
            "artifact_count": int(cluster["artifact_count"]),
            "content_length": int(cluster["content_length"]),
            "content_type_code": cluster["content_type_code"],
            "dedupe_candidate_bytes": (int(cluster["artifact_count"]) - 1) * int(cluster["content_length"]),
        }
        for cluster in duplicate_clusters[:PAYLOAD_REUSE_TOP_DUPLICATE_LIMIT]
    ]
    input_artifact_count = len(artifacts)
    return {
        "profile": "warc-revisit-payload-reuse-observation-profile-v1",
        "source": "get_artifacts_post_artifacts_content_hash_sample",
        "input_artifact_count": input_artifact_count,
        "distinct_payload_digest_count": len(clusters),
        "duplicate_payload_digest_count": len(duplicate_clusters),
        "duplicate_artifact_count": duplicate_artifact_count,
        "observed_payload_bytes": observed_payload_bytes,
        "dedupe_candidate_bytes": dedupe_candidate_bytes,
        "observed_duplicate_artifact_rate": round(duplicate_artifact_count / input_artifact_count, 2)
        if input_artifact_count
        else 0.0,
        "observed_dedupe_candidate_byte_rate": round(dedupe_candidate_bytes / observed_payload_bytes, 2)
        if observed_payload_bytes
        else 0.0,
        "top_duplicate_payload_limit": PAYLOAD_REUSE_TOP_DUPLICATE_LIMIT,
        "top_duplicate_payload_count": len(top_duplicate_payloads),
        "top_duplicate_payload_truncated": len(duplicate_clusters) > PAYLOAD_REUSE_TOP_DUPLICATE_LIMIT,
        "top_duplicate_payloads": top_duplicate_payloads,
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


def capture_payload_digest_index_observation_profile(db: Session, *, limit: int = 1000) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be >= 1")
    bounded_limit = min(limit, 10_000)
    rows = (
        db.query(CapturePayloadDigestIndex)
        .order_by(CapturePayloadDigestIndex.captured_at.desc(), CapturePayloadDigestIndex.id.desc())
        .limit(bounded_limit)
        .all()
    )

    clusters: dict[tuple[str, int, object], dict[str, object]] = {}
    shard_counts: dict[int, int] = {}
    length_bucket_counts: dict[int, int] = {}
    malformed_row_count = 0
    for row in rows:
        payload_digest = str(getattr(row, "payload_digest", "") or "")
        digest_prefix = str(getattr(row, "digest_prefix", "") or "")
        content_length = int(getattr(row, "content_length", 0) or 0)
        content_type_code = getattr(row, "content_type_code", None)
        shard_id = int(getattr(row, "shard_id", -1) or 0)
        bucket_bytes = int(getattr(row, "content_length_bucket_bytes", 0) or 0)

        normalized_digest = _normalize_optional_sha256_payload_digest(payload_digest)
        if (
            normalized_digest is None
            or digest_prefix != normalized_digest.removeprefix("sha256:")[:16]
            or content_length < 0
            or shard_id < 0
            or bucket_bytes < 0
        ):
            malformed_row_count += 1
            continue

        shard_counts[shard_id] = shard_counts.get(shard_id, 0) + 1
        length_bucket_counts[bucket_bytes] = length_bucket_counts.get(bucket_bytes, 0) + 1
        key = (normalized_digest, content_length, content_type_code)
        cluster = clusters.setdefault(
            key,
            {
                "payload_digest": normalized_digest,
                "content_length": content_length,
                "content_type_code": content_type_code,
                "index_row_count": 0,
            },
        )
        cluster["index_row_count"] = int(cluster["index_row_count"]) + 1

    duplicate_clusters = [cluster for cluster in clusters.values() if int(cluster["index_row_count"]) > 1]
    duplicate_index_row_count = sum(int(cluster["index_row_count"]) - 1 for cluster in duplicate_clusters)
    duplicate_clusters.sort(
        key=lambda cluster: (
            -((int(cluster["index_row_count"]) - 1) * int(cluster["content_length"])),
            str(cluster["payload_digest"]),
        )
    )
    top_duplicate_payloads = [
        {
            "payload_digest_prefix": str(cluster["payload_digest"])[:23],
            "index_row_count": int(cluster["index_row_count"]),
            "content_length": int(cluster["content_length"]),
            "content_type_code": cluster["content_type_code"],
            "dedupe_candidate_bytes": (int(cluster["index_row_count"]) - 1) * int(cluster["content_length"]),
        }
        for cluster in duplicate_clusters[:PAYLOAD_REUSE_TOP_DUPLICATE_LIMIT]
    ]
    top_shards = [
        {"shard_id": shard_id, "index_row_count": row_count}
        for shard_id, row_count in sorted(shard_counts.items(), key=lambda item: (-item[1], item[0]))[
            :PAYLOAD_DIGEST_INDEX_TOP_SHARD_LIMIT
        ]
    ]
    content_length_buckets = [
        {
            "content_length_bucket_bytes": bucket_bytes,
            "content_length_bucket": _byte_bucket_label(bucket_bytes),
            "index_row_count": row_count,
        }
        for bucket_bytes, row_count in sorted(length_bucket_counts.items(), key=lambda item: item[0])
    ]
    observed_index_row_count = len(rows)
    usable_index_row_count = observed_index_row_count - malformed_row_count
    return {
        "profile": "warc-revisit-payload-digest-index-observation-profile-v1",
        "source": "capture_payload_digest_index_recent_sample",
        "input_index_row_count": observed_index_row_count,
        "usable_index_row_count": usable_index_row_count,
        "malformed_index_row_count": malformed_row_count,
        "distinct_payload_digest_count": len(clusters),
        "duplicate_payload_digest_count": len(duplicate_clusters),
        "duplicate_index_row_count": duplicate_index_row_count,
        "observed_duplicate_index_row_rate": round(duplicate_index_row_count / usable_index_row_count, 2)
        if usable_index_row_count
        else 0.0,
        "top_duplicate_payload_limit": PAYLOAD_REUSE_TOP_DUPLICATE_LIMIT,
        "top_duplicate_payload_count": len(top_duplicate_payloads),
        "top_duplicate_payload_truncated": len(duplicate_clusters) > PAYLOAD_REUSE_TOP_DUPLICATE_LIMIT,
        "top_duplicate_payloads": top_duplicate_payloads,
        "top_shard_limit": PAYLOAD_DIGEST_INDEX_TOP_SHARD_LIMIT,
        "top_shards": top_shards,
        "content_length_buckets": content_length_buckets,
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


def capture_content_seen_observation_profile(db: Session, *, limit: int = 1000) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be >= 1")
    bounded_limit = min(limit, 10_000)
    rows = (
        db.query(CapturePayloadDigestIndex)
        .order_by(CapturePayloadDigestIndex.captured_at.desc(), CapturePayloadDigestIndex.id.desc())
        .limit(bounded_limit)
        .all()
    )

    digest_profiles: dict[str, dict[str, object]] = {}
    shard_counts: dict[int, int] = {}
    content_type_counts: dict[object, int] = {}
    malformed_row_count = 0
    observed_payload_bytes = 0
    for row in rows:
        payload_digest = str(getattr(row, "payload_digest", "") or "")
        digest_prefix = str(getattr(row, "digest_prefix", "") or "")
        content_length = int(getattr(row, "content_length", 0) or 0)
        content_type_code = getattr(row, "content_type_code", None)
        shard_id = int(getattr(row, "shard_id", -1) or 0)
        normalized_digest = _normalize_optional_sha256_payload_digest(payload_digest)
        if normalized_digest is None or digest_prefix != normalized_digest.removeprefix("sha256:")[:16] or content_length < 0:
            malformed_row_count += 1
            continue

        observed_payload_bytes += content_length
        shard_counts[shard_id] = shard_counts.get(shard_id, 0) + 1
        content_type_counts[content_type_code] = content_type_counts.get(content_type_code, 0) + 1
        profile = digest_profiles.setdefault(
            normalized_digest,
            {
                "payload_digest": normalized_digest,
                "content_seen_count": 0,
                "capture_kind_counts": {},
                "content_length_min": content_length,
                "content_length_max": content_length,
                "content_type_codes": set(),
                "shard_ids": set(),
            },
        )
        profile["content_seen_count"] = int(profile["content_seen_count"]) + 1
        capture_kind = str(getattr(row, "capture_kind", "unknown") or "unknown")
        capture_kind_counts = profile["capture_kind_counts"]
        if isinstance(capture_kind_counts, dict):
            capture_kind_counts[capture_kind] = int(capture_kind_counts.get(capture_kind, 0)) + 1
        profile["content_length_min"] = min(int(profile["content_length_min"]), content_length)
        profile["content_length_max"] = max(int(profile["content_length_max"]), content_length)
        content_type_codes = profile["content_type_codes"]
        if isinstance(content_type_codes, set):
            content_type_codes.add(content_type_code)
        shard_ids = profile["shard_ids"]
        if isinstance(shard_ids, set):
            shard_ids.add(shard_id)

    reusable_profiles = [profile for profile in digest_profiles.values() if int(profile["content_seen_count"]) > 1]
    reusable_profiles.sort(
        key=lambda profile: (
            -int(profile["content_seen_count"]),
            -int(profile["content_length_max"]),
            str(profile["payload_digest"]),
        )
    )
    top_content_seen_digests = []
    for profile in reusable_profiles[:PAYLOAD_REUSE_TOP_DUPLICATE_LIMIT]:
        content_type_codes = sorted(
            str(value) if value is not None else "none"
            for value in profile["content_type_codes"]
            if isinstance(profile["content_type_codes"], set)
        )
        shard_ids = sorted(int(value) for value in profile["shard_ids"] if isinstance(profile["shard_ids"], set))
        top_content_seen_digests.append(
            {
                "payload_digest_prefix": str(profile["payload_digest"])[:23],
                "content_seen_count": int(profile["content_seen_count"]),
                "capture_kind_counts": dict(sorted(cast(dict[str, int], profile["capture_kind_counts"]).items())),
                "content_length_min": int(profile["content_length_min"]),
                "content_length_max": int(profile["content_length_max"]),
                "content_type_codes": content_type_codes,
                "shard_ids": shard_ids[:5],
                "content_seen_status": "reusable_payload_digest",
            }
        )

    usable_row_count = len(rows) - malformed_row_count
    top_shards = [
        {"shard_id": shard_id, "content_seen_row_count": row_count}
        for shard_id, row_count in sorted(shard_counts.items(), key=lambda item: (-item[1], item[0]))[
            :PAYLOAD_DIGEST_INDEX_TOP_SHARD_LIMIT
        ]
    ]
    content_type_code_counts = [
        {"content_type_code": content_type_code, "content_seen_row_count": row_count}
        for content_type_code, row_count in sorted(content_type_counts.items(), key=lambda item: str(item[0]))
    ]
    return {
        "profile": "mercator-warc-revisit-inspired-content-seen-observation-profile-v1",
        "source": "capture_payload_digest_index_recent_sample",
        "input_index_row_count": len(rows),
        "usable_index_row_count": usable_row_count,
        "malformed_index_row_count": malformed_row_count,
        "distinct_content_digest_count": len(digest_profiles),
        "reusable_content_digest_count": len(reusable_profiles),
        "reusable_content_seen_row_count": sum(int(profile["content_seen_count"]) for profile in reusable_profiles),
        "observed_payload_bytes": observed_payload_bytes,
        "content_seen_reuse_rate": round(len(reusable_profiles) / len(digest_profiles), 4) if digest_profiles else 0.0,
        "top_content_seen_digest_limit": PAYLOAD_REUSE_TOP_DUPLICATE_LIMIT,
        "top_content_seen_digest_count": len(top_content_seen_digests),
        "top_content_seen_digest_truncated": len(reusable_profiles) > PAYLOAD_REUSE_TOP_DUPLICATE_LIMIT,
        "top_content_seen_digests": top_content_seen_digests,
        "top_shard_limit": PAYLOAD_DIGEST_INDEX_TOP_SHARD_LIMIT,
        "top_shards": top_shards,
        "content_type_code_counts": content_type_code_counts,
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


def capture_http_validator_coverage_profile(db: Session, *, limit: int = 1000) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be >= 1")
    bounded_limit = min(limit, 5_000)

    get_captures = (
        db.query(GetCapture)
        .filter(GetCapture.is_deleted.is_(False))
        .order_by(GetCapture.finished_at.desc().nullslast(), GetCapture.id.desc())
        .limit(bounded_limit)
        .all()
    )
    post_captures = (
        db.query(PostCapture)
        .filter(PostCapture.is_deleted.is_(False))
        .order_by(PostCapture.finished_at.desc().nullslast(), PostCapture.id.desc())
        .limit(bounded_limit)
        .all()
    )

    get_artifact_ids = sorted(
        {
            int(getattr(capture, "artifact_id", 0) or 0)
            for capture in get_captures
            if isinstance(getattr(capture, "artifact_id", None), int)
            and not isinstance(getattr(capture, "artifact_id", None), bool)
        }
    )
    post_artifact_ids = sorted(
        {
            int(getattr(capture, "response_artifact_id", 0) or 0)
            for capture in post_captures
            if isinstance(getattr(capture, "response_artifact_id", None), int)
            and not isinstance(getattr(capture, "response_artifact_id", None), bool)
        }
    )
    get_artifacts = (
        db.query(GetArtifact)
        .filter(GetArtifact.id.in_(get_artifact_ids), GetArtifact.is_deleted.is_(False))
        .all()
        if get_artifact_ids
        else []
    )
    post_artifacts = (
        db.query(PostArtifact)
        .filter(PostArtifact.id.in_(post_artifact_ids), PostArtifact.is_deleted.is_(False))
        .all()
        if post_artifact_ids
        else []
    )
    artifact_by_key: dict[tuple[str, int], object] = {
        **{("get", int(getattr(artifact, "id", 0) or 0)): artifact for artifact in get_artifacts},
        **{("post", int(getattr(artifact, "id", 0) or 0)): artifact for artifact in post_artifacts},
    }

    capture_rows = [("get", capture) for capture in get_captures] + [("post", capture) for capture in post_captures]
    capture_rows.sort(
        key=lambda item: (
            _datetime_or_none(getattr(item[1], "finished_at", None)) or datetime.min.replace(tzinfo=UTC),
            int(getattr(item[1], "id", 0) or 0),
        ),
        reverse=True,
    )
    capture_rows = capture_rows[:bounded_limit]

    status_bucket_counts: dict[str, int] = {}
    readiness_counts: dict[str, int] = {}
    capture_profiles: list[dict[str, object]] = []
    etag_count = 0
    last_modified_count = 0
    both_validator_count = 0
    cache_control_count = 0
    payload_digest_count = 0
    not_modified_count = 0

    for capture_kind, capture in capture_rows:
        headers = getattr(capture, "response_headers_json", None)
        etag_present = _header_present(headers, "etag")
        last_modified_present = _header_present(headers, "last-modified")
        cache_control_present = _header_present(headers, "cache-control")
        artifact_id = _artifact_id_for_revisit_capture(capture_kind, capture)
        artifact = artifact_by_key.get((capture_kind, artifact_id)) if artifact_id is not None else None
        payload_digest = _artifact_payload_digest(artifact)
        payload_digest_present = payload_digest is not None
        http_status = getattr(capture, "http_status", None)
        status_bucket = _http_status_bucket(http_status)
        readiness_status = _http_validator_readiness_status(
            http_status=http_status,
            etag_present=etag_present,
            last_modified_present=last_modified_present,
            payload_digest_present=payload_digest_present,
        )

        etag_count += int(etag_present)
        last_modified_count += int(last_modified_present)
        both_validator_count += int(etag_present and last_modified_present)
        cache_control_count += int(cache_control_present)
        payload_digest_count += int(payload_digest_present)
        not_modified_count += int(http_status == 304)
        status_bucket_counts[status_bucket] = status_bucket_counts.get(status_bucket, 0) + 1
        readiness_counts[readiness_status] = readiness_counts.get(readiness_status, 0) + 1
        capture_profiles.append(
            {
                "capture_kind": capture_kind,
                "capture_id": int(getattr(capture, "id", 0) or 0),
                "captured_at": _isoformat_or_none(getattr(capture, "finished_at", None)),
                "http_status_bucket": status_bucket,
                "content_type_code": getattr(capture, "content_type_code", None),
                "etag_present": etag_present,
                "last_modified_present": last_modified_present,
                "cache_control_present": cache_control_present,
                "payload_digest_present": payload_digest_present,
                "payload_digest_prefix": payload_digest[:23] if payload_digest is not None else None,
                "validator_readiness_status": readiness_status,
                "raw_url_persisted": False,
                "raw_header_values_returned": False,
                "payload_bytes_returned": False,
            }
        )

    capture_count = len(capture_rows)
    validator_ready_count = etag_count + last_modified_count - both_validator_count
    return {
        "profile": "norconex-nutch-inspired-capture-http-validator-coverage-profile-v1",
        "source": "recent_get_post_capture_response_header_metadata",
        "sample": {
            "requested_limit": limit,
            "bounded_limit": bounded_limit,
            "capture_count": capture_count,
            "get_capture_count": sum(1 for kind, _capture in capture_rows if kind == "get"),
            "post_capture_count": sum(1 for kind, _capture in capture_rows if kind == "post"),
            "capture_profile_count": len(capture_profiles),
            "capture_profile_truncated": len(get_captures) + len(post_captures) > len(capture_rows),
        },
        "validator_coverage": {
            "status": "validator_ready" if validator_ready_count else "validator_missing",
            "validator_ready_capture_count": validator_ready_count,
            "etag_capture_count": etag_count,
            "last_modified_capture_count": last_modified_count,
            "both_validator_capture_count": both_validator_count,
            "cache_control_capture_count": cache_control_count,
            "payload_digest_capture_count": payload_digest_count,
            "not_modified_capture_count": not_modified_count,
            "validator_ready_rate": round(validator_ready_count / capture_count, 4) if capture_count else 0.0,
            "payload_digest_coverage_rate": round(payload_digest_count / capture_count, 4) if capture_count else 0.0,
            "status_bucket_counts": dict(sorted(status_bucket_counts.items())),
            "readiness_counts": dict(sorted(readiness_counts.items())),
        },
        "capture_profile_limit": bounded_limit,
        "capture_profiles": capture_profiles,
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


def capture_revisit_candidate_profile(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
    limit: int = 5,
) -> dict[str, object] | None:
    if isinstance(limit, bool):
        raise ValueError("limit must be >= 1")
    try:
        parsed_limit = int(limit)
    except (TypeError, ValueError) as exc:
        raise ValueError("limit must be >= 1") from exc
    if parsed_limit < 1:
        raise ValueError("limit must be >= 1")
    bounded_limit = min(parsed_limit, 25)
    capture, artifact = _capture_response_artifact(db, capture_kind=capture_kind, capture_id=capture_id)
    if capture is None:
        return None
    if artifact is None:
        return _capture_revisit_profile_payload(
            status="insufficient_evidence",
            capture=_capture_revisit_subject(capture_kind, capture, None),
            references=[],
            limitations=_capture_revisit_limitations(),
        )

    current_capture_time = _datetime_or_none(getattr(capture, "finished_at", None) or getattr(capture, "started_at", None))
    source = "capture_response_artifact_digest"
    limitations = _capture_revisit_limitations()
    references: list[dict[str, object]] = []
    if current_capture_time is not None:
        indexed_references = None
        payload_digest = _artifact_payload_digest(artifact)
        content_length = int(getattr(artifact, "size_bytes", 0) or 0)
        if payload_digest is not None and content_length >= 0:
            try:
                indexed_references = [
                    match.as_reference()
                    for match in payload_digest_index_reference_matches(
                        db,
                        payload_digest=payload_digest,
                        content_length=content_length,
                        capture_kind=capture_kind,
                        capture_id=capture_id,
                        require_earlier_than=current_capture_time,
                        limit=bounded_limit,
                    )
                ]
            except SQLAlchemyError:
                db.rollback()
                limitations.extend(["payload_digest_index_unavailable", "artifact_table_scan_fallback"])
        if indexed_references:
            references = indexed_references
            source = "capture_payload_digest_index"
            limitations = ["persisted_payload_digest_index_metadata_only", *_capture_revisit_limitations()]
        else:
            references = _capture_revisit_reference_matches(
                db,
                capture_kind=capture_kind,
                capture_id=capture_id,
                artifact=artifact,
                limit=bounded_limit,
                require_earlier_than=current_capture_time,
            )
    status = "revisit_candidate" if references else "unique_payload"
    return _capture_revisit_profile_payload(
        status=status,
        source=source,
        capture=_capture_revisit_subject(capture_kind, capture, artifact),
        references=references,
        limitations=limitations,
    )


def capture_wacz_integrity_profile(wacz_payload: bytes) -> dict[str, object]:
    failures: list[str] = []
    try:
        with ZipFile(BytesIO(wacz_payload), "r") as archive:
            names = archive.namelist()
            name_set = set(names)
            archive_warc_names = sorted(
                name for name in names if name.startswith("archive/") and name.endswith((".warc", ".warc.gz"))
            )
            required_components = {
                "archive_warc": bool(archive_warc_names),
                "cdxj_index": "indexes/index.cdxj" in name_set,
                "pages_manifest": "pages/pages.jsonl" in name_set,
                "datapackage_manifest": "datapackage.json" in name_set,
                "datapackage_digest": "datapackage-digest.json" in name_set,
            }
            for component, present in required_components.items():
                if not present:
                    failures.append(f"missing_{component}")
            datapackage_payload = _zip_read_optional(archive, "datapackage.json")
            datapackage_digest_payload = _zip_read_optional(archive, "datapackage-digest.json")
            datapackage = _json_object_from_bytes(datapackage_payload)
            datapackage_digest = _json_object_from_bytes(datapackage_digest_payload)
            if datapackage_payload is not None and datapackage is None:
                failures.append("invalid_datapackage_json")
            if datapackage_digest_payload is not None and datapackage_digest is None:
                failures.append("invalid_datapackage_digest_json")
            resource_count, resource_hash_checked_count, resource_hash_failed_count = _wacz_resource_hash_profile(
                archive,
                datapackage,
                failures,
            )
            datapackage_digest_checked = datapackage_payload is not None and isinstance(datapackage_digest, dict)
            datapackage_digest_passed = False
            if datapackage_digest_checked:
                expected_hash = _optional_str(datapackage_digest.get("hash"))
                actual_hash = f"sha256:{hashlib.sha256(datapackage_payload).hexdigest()}"
                datapackage_digest_passed = expected_hash == actual_hash
                if not datapackage_digest_passed:
                    failures.append("datapackage_digest_hash_mismatch")
            cdxj_payload = _zip_read_optional(archive, "indexes/index.cdxj")
            pages_payload = _zip_read_optional(archive, "pages/pages.jsonl")
            warc_payloads = [_zip_read_optional(archive, name) for name in archive_warc_names]
    except BadZipFile:
        return _wacz_integrity_profile_payload(
            status="failed",
            component_count=0,
            required_components={
                "archive_warc": False,
                "cdxj_index": False,
                "pages_manifest": False,
                "datapackage_manifest": False,
                "datapackage_digest": False,
            },
            datapackage_resource_count=0,
            datapackage_resource_hash_checked_count=0,
            datapackage_resource_hash_failed_count=0,
            datapackage_digest_checked=False,
            datapackage_digest_passed=False,
            cdxj_record_count=0,
            pages_record_count=0,
            warc_record_locator_count=0,
            warc_payload_digest_count=0,
            failures=["invalid_zip"],
        )

    warc_locators = [
        locator
        for payload in warc_payloads
        if payload is not None
        for locator in _warc_record_locators(payload)
    ]
    return _wacz_integrity_profile_payload(
        status="failed" if failures else "passed",
        component_count=len(names),
        required_components=required_components,
        datapackage_resource_count=resource_count,
        datapackage_resource_hash_checked_count=resource_hash_checked_count,
        datapackage_resource_hash_failed_count=resource_hash_failed_count,
        datapackage_digest_checked=datapackage_digest_checked,
        datapackage_digest_passed=datapackage_digest_passed,
        cdxj_record_count=_jsonl_non_empty_line_count(cdxj_payload),
        pages_record_count=_jsonl_non_empty_line_count(pages_payload),
        warc_record_locator_count=len(warc_locators),
        warc_payload_digest_count=sum(1 for locator in warc_locators if locator.get("payload_digest")),
        failures=failures,
    )


def _wacz_integrity_profile_payload(
    *,
    status: str,
    component_count: int,
    required_components: dict[str, bool],
    datapackage_resource_count: int,
    datapackage_resource_hash_checked_count: int,
    datapackage_resource_hash_failed_count: int,
    datapackage_digest_checked: bool,
    datapackage_digest_passed: bool,
    cdxj_record_count: int,
    pages_record_count: int,
    warc_record_locator_count: int,
    warc_payload_digest_count: int,
    failures: list[str],
) -> dict[str, object]:
    return {
        "profile": "py-wacz-inspired-wacz-integrity-profile-v1",
        "source": "wacz_zip_payload",
        "status": status,
        "component_count": component_count,
        "required_components": required_components,
        "datapackage_resource_count": datapackage_resource_count,
        "datapackage_resource_hash_checked_count": datapackage_resource_hash_checked_count,
        "datapackage_resource_hash_failed_count": datapackage_resource_hash_failed_count,
        "datapackage_digest_checked": datapackage_digest_checked,
        "datapackage_digest_passed": datapackage_digest_passed,
        "cdxj_record_count": cdxj_record_count,
        "pages_record_count": pages_record_count,
        "warc_record_locator_count": warc_record_locator_count,
        "warc_payload_digest_count": warc_payload_digest_count,
        "failures": failures,
        "limitations": [
            "compact_profile_only",
            "not_full_wacz_schema_validation",
            "not_replay_runtime_validation",
            "not_access_control_decision",
            "payload_bytes_not_returned",
        ],
    }


def _zip_read_optional(archive: ZipFile, path: str) -> bytes | None:
    try:
        return archive.read(path)
    except KeyError:
        return None


def _json_object_from_bytes(payload: bytes | None) -> dict[str, object] | None:
    if payload is None:
        return None
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _wacz_resource_hash_profile(
    archive: ZipFile,
    datapackage: dict[str, object] | None,
    failures: list[str],
) -> tuple[int, int, int]:
    if not isinstance(datapackage, dict):
        return (0, 0, 0)
    resources = datapackage.get("resources")
    if not isinstance(resources, list):
        failures.append("datapackage_resources_missing")
        return (0, 0, 0)
    checked_count = 0
    failed_count = 0
    for resource in resources:
        if not isinstance(resource, dict):
            continue
        path = _optional_str(resource.get("path"))
        expected_hash = _optional_str(resource.get("hash"))
        if path is None or expected_hash is None:
            continue
        payload = _zip_read_optional(archive, path)
        if payload is None:
            failures.append("datapackage_resource_missing")
            failed_count += 1
            continue
        checked_count += 1
        actual_hash = f"sha256:{hashlib.sha256(payload).hexdigest()}"
        if expected_hash != actual_hash:
            failures.append("datapackage_resource_hash_mismatch")
            failed_count += 1
    return (len([resource for resource in resources if isinstance(resource, dict)]), checked_count, failed_count)


def _jsonl_non_empty_line_count(payload: bytes | None) -> int:
    if payload is None:
        return 0
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError:
        return 0
    return sum(1 for line in text.splitlines() if line.strip())


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _required_preservation_token(
    value: object,
    *,
    field_name: str,
    max_length: int,
    allowed_values: set[str] | None = None,
) -> str:
    text = _optional_preservation_token(value, max_length=max_length)
    if text is None:
        raise ValueError(f"{field_name} is required")
    if allowed_values is not None and text not in allowed_values:
        raise ValueError(f"{field_name} must be one of {', '.join(sorted(allowed_values))}")
    return text


def _optional_preservation_token(value: object, *, max_length: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    return text[:max_length]


def _required_preservation_object_identifier(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("object_identifier is required")
    return value.strip()[:2048]


def _optional_preservation_kind(value: object) -> str | None:
    return _optional_preservation_token(value, max_length=16)


def _optional_non_negative_int(value: object, *, field_name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field_name} must be non-negative when provided")
    return value


def _optional_identifier_hash_prefix(value: object) -> str | None:
    text = _optional_preservation_token(value, max_length=2048)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16] if text is not None else None


def _preservation_digest_prefix(value: object) -> str | None:
    if value is None:
        return None
    digest = _normalize_optional_sha256_payload_digest(value)
    return digest.removeprefix("sha256:")[:16] if digest is not None else None


def _preservation_object_size_bucket(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("object_size_bytes must be non-negative when provided")
    return _byte_bucket_label(_power_of_two_bucket_bytes(value))


def _preservation_event_key(
    *,
    preservation_event_id: str,
    event_day: str,
    object_identifier_hash: str,
) -> str:
    source = {
        "preservation_event_id": preservation_event_id,
        "event_day": event_day,
        "object_identifier_hash": object_identifier_hash,
    }
    digest = hashlib.sha256(json.dumps(source, sort_keys=True).encode("utf-8")).hexdigest()[:32]
    return f"preservation-event:{digest}"


def _normalize_sha256_payload_digest(payload_digest: str) -> str:
    if not isinstance(payload_digest, str):
        raise ValueError("payload_digest must be a sha256 digest")
    digest = payload_digest.strip().lower()
    if digest.startswith("sha256:"):
        digest_hex = digest.removeprefix("sha256:")
    else:
        digest_hex = digest
        digest = f"sha256:{digest_hex}"
    if len(digest_hex) != 64 or any(char not in "0123456789abcdef" for char in digest_hex):
        raise ValueError("payload_digest must be a sha256 digest")
    return digest


def _normalize_optional_sha256_payload_digest(payload_digest: object) -> str | None:
    try:
        return _normalize_sha256_payload_digest(str(payload_digest))
    except ValueError:
        return None


def _power_of_two_bucket_bytes(byte_count: int) -> int:
    if byte_count == 0:
        return 0
    return 1 << (byte_count - 1).bit_length()


def _byte_bucket_label(byte_count: int) -> str:
    if byte_count == 0:
        return "0B"
    if byte_count % (1024**2) == 0:
        return f"{byte_count // (1024**2)}MiB"
    if byte_count % 1024 == 0:
        return f"{byte_count // 1024}KiB"
    return f"{byte_count}B"


def _content_type_bucket(content_type: str | None) -> str:
    if not content_type:
        return "unknown"
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type or "unknown"


def _capture_response_artifact(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
) -> tuple[object | None, object | None]:
    if capture_kind == "get":
        capture = _capture_row(db, GetCapture, capture_id)
        if capture is None:
            return (None, None)
        return (capture, _artifact_row(db, GetArtifact, getattr(capture, "artifact_id", None)))
    if capture_kind == "post":
        capture = _capture_row(db, PostCapture, capture_id)
        if capture is None:
            return (None, None)
        return (capture, _artifact_row(db, GetArtifact, getattr(capture, "response_artifact_id", None)))
    return (None, None)


def _capture_revisit_reference_matches(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
    artifact: object,
    limit: int,
    require_earlier_than: object | None = None,
) -> list[dict[str, object]]:
    return [
        _capture_revisit_reference(kind, capture, matched_artifact)
        for kind, capture, matched_artifact in _capture_revisit_reference_match_rows(
            db,
            capture_kind=capture_kind,
            capture_id=capture_id,
            artifact=artifact,
            limit=limit,
            require_earlier_than=require_earlier_than,
        )
    ]


def _capture_revisit_reference_match_rows(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
    artifact: object,
    limit: int,
    require_earlier_than: object | None = None,
) -> list[tuple[str, object, object]]:
    content_hash = str(getattr(artifact, "content_hash", "") or "").lower()
    size_bytes = int(getattr(artifact, "size_bytes", 0) or 0)
    if not content_hash or size_bytes < 0:
        return []
    current_time = _datetime_or_none(require_earlier_than)
    if require_earlier_than is not None and current_time is None:
        return []
    matches: list[tuple[str, object, object]] = []
    get_rows = (
        db.query(GetCapture, GetArtifact)
        .join(GetArtifact, GetArtifact.id == GetCapture.artifact_id)
        .filter(
            GetArtifact.content_hash == content_hash,
            GetArtifact.size_bytes == size_bytes,
            GetArtifact.is_deleted.is_(False),
            GetCapture.is_deleted.is_(False),
        )
        .order_by(GetCapture.finished_at.asc().nullslast(), GetCapture.id.asc())
        .limit(limit + 1)
        .all()
    )
    post_rows = (
        db.query(PostCapture, GetArtifact)
        .join(GetArtifact, GetArtifact.id == PostCapture.response_artifact_id)
        .filter(
            GetArtifact.content_hash == content_hash,
            GetArtifact.size_bytes == size_bytes,
            GetArtifact.is_deleted.is_(False),
            PostCapture.is_deleted.is_(False),
        )
        .order_by(PostCapture.finished_at.asc().nullslast(), PostCapture.id.asc())
        .limit(limit + 1)
        .all()
    )
    for kind, rows in (("get", get_rows), ("post", post_rows)):
        for capture, matched_artifact in rows:
            if kind == capture_kind and int(getattr(capture, "id", 0) or 0) == capture_id:
                continue
            reference_time = _datetime_or_none(
                getattr(capture, "finished_at", None) or getattr(capture, "started_at", None)
            )
            if current_time is not None and (reference_time is None or reference_time >= current_time):
                continue
            matches.append((kind, capture, matched_artifact))
    matches.sort(
        key=lambda item: (
            str(_isoformat_or_none(getattr(item[1], "finished_at", None)) or ""),
            item[0],
            int(getattr(item[1], "id", 0) or 0),
        )
    )
    return matches[:limit]


def _capture_revisit_profile_payload(
    *,
    status: str,
    source: str = "capture_response_artifact_digest",
    capture: dict[str, object],
    references: list[dict[str, object]],
    limitations: list[str],
) -> dict[str, object]:
    first_reference = references[0] if references else None
    return {
        "profile": "warc-revisit-candidate-profile-v1",
        "source": source,
        "status": status,
        "capture": capture,
        "matching_payload_count": len(references),
        "reference_captures": references,
        "warc_revisit_record": {
            "eligible": bool(first_reference),
            "warc_type": "revisit",
            "payload_persisted": False,
            "refers_to_capture": (
                {"kind": first_reference["kind"], "id": first_reference["id"]} if first_reference else None
            ),
            "reference_fields": ["WARC-Refers-To", "WARC-Refers-To-Target-URI", "WARC-Refers-To-Date"],
            "payload_digest_field": "WARC-Payload-Digest",
        },
        "limitations": limitations,
    }


def _capture_revisit_subject(capture_kind: str, capture: object, artifact: object | None) -> dict[str, object]:
    payload = {
        "kind": capture_kind,
        "id": int(getattr(capture, "id", 0) or 0),
        "artifact_id": _artifact_id_for_revisit_capture(capture_kind, capture),
        "payload_digest": _artifact_payload_digest(artifact),
        "content_length": int(getattr(artifact, "size_bytes", 0) or 0) if artifact is not None else None,
        "content_type_code": getattr(artifact, "content_type_code", None)
        if artifact is not None
        else getattr(capture, "content_type_code", None),
        "finished_at": _isoformat_or_none(getattr(capture, "finished_at", None)),
    }
    return payload


def _capture_revisit_reference(capture_kind: str, capture: object, artifact: object) -> dict[str, object]:
    return {
        **_capture_revisit_subject(capture_kind, capture, artifact),
        "http_status": getattr(capture, "http_status", None),
    }


def _artifact_id_for_revisit_capture(capture_kind: str, capture: object) -> int | None:
    if capture_kind == "post":
        artifact_id = getattr(capture, "response_artifact_id", None)
    else:
        artifact_id = getattr(capture, "artifact_id", None)
    return int(artifact_id) if isinstance(artifact_id, int) and not isinstance(artifact_id, bool) else None


def _artifact_payload_digest(artifact: object | None) -> str | None:
    if artifact is None:
        return None
    content_hash = str(getattr(artifact, "content_hash", "") or "").strip().lower()
    if len(content_hash) != 64 or any(char not in "0123456789abcdef" for char in content_hash):
        return None
    return f"sha256:{content_hash}"


def _header_present(headers: object, header_name: str) -> bool:
    if not isinstance(headers, dict):
        return False
    wanted = header_name.lower()
    for key, value in headers.items():
        if str(key).lower() != wanted:
            continue
        if isinstance(value, list):
            return any(str(item).strip() for item in value)
        return bool(str(value).strip())
    return False


def _http_status_bucket(http_status: object) -> str:
    if not isinstance(http_status, int) or isinstance(http_status, bool):
        return "status_missing"
    if http_status == 304:
        return "not_modified"
    if 200 <= http_status <= 299:
        return "success"
    if 300 <= http_status <= 399:
        return "redirect"
    if 400 <= http_status <= 499:
        return "client_error"
    if 500 <= http_status <= 599:
        return "server_error"
    return "other_status"


def _http_validator_readiness_status(
    *,
    http_status: object,
    etag_present: bool,
    last_modified_present: bool,
    payload_digest_present: bool,
) -> str:
    if http_status == 304:
        return "not_modified_observed"
    if etag_present or last_modified_present:
        return "conditional_refetch_ready"
    if payload_digest_present:
        return "payload_digest_only"
    return "validator_missing"


def _record_sha256_content_hash(record: dict[str, object]) -> str | None:
    content_hash = str(record.get("content_hash") or "").strip().lower()
    if len(content_hash) != 64 or any(char not in "0123456789abcdef" for char in content_hash):
        return None
    return content_hash


def _stable_warc_record_id(
    *,
    capture_kind: object,
    capture_id: object,
    artifact_role: object,
    artifact_id: object,
    content_hash: object,
) -> str:
    identity = "|".join(
        [
            "webarchiver-warc-record-v1",
            str(capture_kind or ""),
            str(capture_id or ""),
            str(artifact_role or ""),
            str(artifact_id or ""),
            str(content_hash or ""),
        ]
    )
    return f"<urn:uuid:{uuid5(NAMESPACE_URL, identity)}>"


def _capture_revisit_limitations() -> list[str]:
    return [
        "digest_match_only",
        "not_payload_byte_compare",
        "not_runtime_deduplication_decision",
        "not_runtime_deduplication_store",
        "raw_url_not_returned",
        "payload_bytes_not_returned",
    ]


def _isoformat_or_none(value: object) -> str | None:
    return value.isoformat() if hasattr(value, "isoformat") else None


def build_capture_manifest(db: Session, *, capture_kind: str, capture_id: int) -> dict[str, object] | None:
    if capture_kind == "get":
        capture = _capture_row(db, GetCapture, capture_id)
        if capture is None:
            return None
        url = _url_row(db, capture.url_id)
        artifacts = [
            _artifact_manifest(
                db,
                role="response",
                table="get_artifacts",
                model=GetArtifact,
                artifact_id=capture.artifact_id,
            )
        ]
    elif capture_kind == "post":
        capture = _capture_row(db, PostCapture, capture_id)
        if capture is None:
            return None
        url = _url_row(db, capture.url_id)
        artifacts = [
            _artifact_manifest(
                db,
                role="request",
                table="post_artifacts",
                model=PostArtifact,
                artifact_id=capture.request_artifact_id,
            ),
            _artifact_manifest(
                db,
                role="response",
                table="get_artifacts",
                model=GetArtifact,
                artifact_id=capture.response_artifact_id,
            ),
        ]
    else:
        return None

    present_artifacts = [artifact for artifact in artifacts if artifact is not None]
    missing_artifacts = _missing_artifact_roles(artifacts)
    capture_payload = _capture_manifest(capture, capture_kind=capture_kind, url=url)
    topic_relevance = _topic_relevance_metadata(db, capture.url_id)
    if topic_relevance is not None:
        capture_payload["topic_relevance"] = topic_relevance
    render_url = f"/api/captures/{capture_kind}/{capture.id}/render"
    replay_qa = _replay_qa(
        capture=capture_payload,
        artifacts=present_artifacts,
        missing_artifacts=missing_artifacts,
        render_url=render_url,
    )
    return {
        "manifest_version": MANIFEST_VERSION,
        "capture": capture_payload,
        "artifacts": present_artifacts,
        "replay": {
            "render_url": render_url,
            "replay_ready": replay_qa["status"] == "passed",
            "missing_artifacts": missing_artifacts,
            "memento": memento_descriptor_for_capture(capture, capture_kind=capture_kind, capture_id=int(capture.id)),
        },
        "replay_qa": replay_qa,
    }


def build_capture_export_package(db: Session, *, capture_kind: str, capture_id: int) -> dict[str, object] | None:
    manifest = build_capture_manifest(db, capture_kind=capture_kind, capture_id=capture_id)
    if manifest is None:
        return None
    replay_interpretation = _replay_interpretation(db, manifest)
    page_metadata = _wacz_page_metadata_from_search_document(db, manifest)
    return {
        "package_kind": "capture_export",
        "package_version": EXPORT_PACKAGE_VERSION,
        "manifest": manifest,
        "files": [_export_file_entry(artifact) for artifact in manifest["artifacts"]],
        "entrypoints": {
            "manifest_url": f"/api/captures/{capture_kind}/{capture_id}/manifest",
            "render_url": manifest["replay"]["render_url"],
        },
        "replay_ready": bool(manifest["replay"]["replay_ready"]),
        "replay_qa": manifest["replay_qa"],
        "replay_interpretation": replay_interpretation,
        "portable_formats": _portable_formats(manifest, page_metadata=page_metadata),
    }


def build_capture_dependency_index(db: Session, *, capture_kind: str, capture_id: int) -> dict[str, object] | None:
    manifest = build_capture_manifest(db, capture_kind=capture_kind, capture_id=capture_id)
    if manifest is None:
        return None
    capture = cast(dict[str, object], manifest["capture"])
    replay_interpretation = _replay_interpretation(db, manifest)
    return {
        "capture": {
            "kind": capture["kind"],
            "id": capture["id"],
            "final_url": capture.get("final_url"),
        },
        "dependency_indexes": replay_interpretation["dependency_indexes"],
        "dependency_index_failures": replay_interpretation["dependency_index_failures"],
        "dependency_qa": replay_interpretation["dependency_qa"],
    }


def build_capture_warc(db: Session, *, capture_kind: str, capture_id: int) -> bytes | None:
    manifest = build_capture_manifest(db, capture_kind=capture_kind, capture_id=capture_id)
    if manifest is None:
        return None
    records = _warc_record_descriptors(manifest)
    if not records:
        return None
    return _build_warc_from_manifest(db, manifest, records=records)


def build_capture_wacz(db: Session, *, capture_kind: str, capture_id: int) -> bytes | None:
    manifest = build_capture_manifest(db, capture_kind=capture_kind, capture_id=capture_id)
    if manifest is None:
        return None
    records = _warc_record_descriptors(manifest)
    if not records:
        return None
    warc_payload = _build_warc_from_manifest(db, manifest, records=records)
    page_metadata = _wacz_page_metadata_from_search_document(db, manifest)
    record_locators = _warc_record_locators(warc_payload)
    components = _wacz_component_descriptors(
        records,
        manifest=manifest,
        page_metadata=page_metadata,
        record_locators=record_locators,
    )
    cdxj_payload = _jsonl_descriptor_payload(cast(dict[str, object], components["cdxj_index"]), item_key="records")
    pages_payload = _jsonl_descriptor_payload(cast(dict[str, object], components["pages_manifest"]), item_key="pages")
    if cdxj_payload is None or pages_payload is None:
        return None

    capture = cast(dict[str, object], manifest["capture"])
    warc_path = _wacz_warc_path(capture)
    resources = [
        _datapackage_resource(
            name="warc",
            path=warc_path,
            mediatype="application/warc",
            payload=warc_payload,
        ),
        _datapackage_resource(
            name="cdxj",
            path="indexes/index.cdxj",
            mediatype="application/cdxj+plain",
            payload=cdxj_payload,
        ),
        _datapackage_resource(
            name="pages",
            path="pages/pages.jsonl",
            mediatype="application/jsonl",
            payload=pages_payload,
        ),
    ]
    datapackage = {
        "profile": "data-package",
        "wacz_version": WACZ_VERSION,
        "name": f"webarchiver-capture-{capture['kind']}-{capture['id']}",
        **_wacz_datapackage_context_metadata(capture),
        "resources": resources,
    }
    datapackage_payload = _canonical_json_bytes(datapackage)
    datapackage_digest_payload = _canonical_json_bytes(
        {
            "path": "datapackage.json",
            "hash": f"sha256:{hashlib.sha256(datapackage_payload).hexdigest()}",
            "bytes": len(datapackage_payload),
        }
    )

    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr(warc_path, warc_payload)
        archive.writestr("indexes/index.cdxj", cdxj_payload)
        archive.writestr("pages/pages.jsonl", pages_payload)
        archive.writestr("datapackage.json", datapackage_payload)
        archive.writestr("datapackage-digest.json", datapackage_digest_payload)
    return output.getvalue()


def _build_warc_from_manifest(db: Session, manifest: dict[str, object], *, records: list[dict[str, object]]) -> bytes:
    storage = build_artifact_storage()
    capture = cast(dict[str, object], manifest["capture"])
    warc_date = _warc_date(_capture_timestamp_value(capture))
    warcinfo_id = f"<urn:uuid:{uuid4()}>"
    chunks = [_serialize_warcinfo_record(manifest=manifest, record_count=len(records), warc_date=warc_date, warcinfo_id=warcinfo_id)]
    for record in records:
        payload = storage.get_bytes(str(record["storage_path"]))
        record_for_export = dict(record)
        record_for_export["source_capture_kind"] = capture.get("kind")
        record_for_export["source_capture_id"] = capture.get("id")
        dependency_qa = _warc_dependency_qa(db, manifest, record=record, payload=payload)
        if dependency_qa is not None:
            record_for_export["dependency_qa"] = dependency_qa
        revisit_reference = _warc_revisit_reference_for_export(db, manifest, record=record, payload=payload)
        if revisit_reference is not None:
            record_for_export.update(revisit_reference)
            record_for_export["warc_type"] = "revisit"
        chunks.append(
            _serialize_warc_record(record=record_for_export, payload=payload, warc_date=warc_date, warcinfo_id=warcinfo_id)
        )
    return b"".join(chunks)


def _warc_revisit_reference_for_export(
    db: Session,
    manifest: dict[str, object],
    *,
    record: dict[str, object],
    payload: bytes,
) -> dict[str, object] | None:
    if record.get("warc_type") != "response":
        return None
    payload_digest = hashlib.sha256(payload).hexdigest()
    if _record_sha256_content_hash(record) != payload_digest:
        return None
    size_bytes = record.get("size_bytes")
    if type(size_bytes) is int and size_bytes != len(payload):
        return None

    capture = cast(dict[str, object], manifest["capture"])
    capture_kind = str(capture.get("kind") or "")
    current_capture_time = _datetime_or_none(_capture_timestamp_value(capture))
    if current_capture_time is None:
        return None
    try:
        capture_id = int(capture.get("id") or 0)
    except (TypeError, ValueError):
        return None
    evidence_artifact = SimpleNamespace(
        content_hash=payload_digest,
        size_bytes=len(payload),
        content_type_code=record.get("content_type_code"),
    )
    indexed_reference = _warc_revisit_reference_from_digest_index(
        db,
        payload_digest=payload_digest,
        content_length=len(payload),
        capture_kind=capture_kind,
        capture_id=capture_id,
        current_capture_time=current_capture_time,
    )
    if indexed_reference is not None:
        return indexed_reference

    matches = _capture_revisit_reference_match_rows(
        db,
        capture_kind=capture_kind,
        capture_id=capture_id,
        artifact=evidence_artifact,
        limit=5,
        require_earlier_than=current_capture_time,
    )
    for reference_kind, reference_capture, reference_artifact in matches:
        if _artifact_payload_digest(reference_artifact) != f"sha256:{payload_digest}":
            continue
        if int(getattr(reference_artifact, "size_bytes", -1) or -1) != len(payload):
            continue
        reference_time = _datetime_or_none(
            getattr(reference_capture, "finished_at", None) or getattr(reference_capture, "started_at", None)
        )
        if current_capture_time is not None and (
            reference_time is None or reference_time >= current_capture_time
        ):
            continue
        reference = _warc_revisit_reference_headers(
            reference_kind=reference_kind,
            reference_capture=reference_capture,
            reference_artifact=reference_artifact,
            payload_digest=payload_digest,
            reference_time=reference_time,
        )
        if reference is not None:
            return reference
    return None


def _warc_revisit_reference_from_digest_index(
    db: Session,
    *,
    payload_digest: str,
    content_length: int,
    capture_kind: str,
    capture_id: int,
    current_capture_time: datetime,
) -> dict[str, object] | None:
    try:
        matches = payload_digest_index_reference_matches(
            db,
            payload_digest=f"sha256:{payload_digest}",
            content_length=content_length,
            capture_kind=capture_kind,
            capture_id=capture_id,
            require_earlier_than=current_capture_time,
            limit=5,
        )
    except SQLAlchemyError:
        db.rollback()
        return None

    for match in matches:
        reference = match.as_reference()
        reference_kind = str(reference.get("kind") or "")
        reference_capture_id = _positive_int_or_none(reference.get("id"))
        reference_artifact_id = _positive_int_or_none(reference.get("artifact_id"))
        if reference_capture_id is None or reference_artifact_id is None:
            continue
        reference_capture_model = _capture_model_for_kind(reference_kind)
        if reference_capture_model is None:
            continue
        reference_capture = _capture_row(db, reference_capture_model, reference_capture_id)
        reference_artifact = _artifact_row(db, GetArtifact, reference_artifact_id)
        if reference_capture is None or reference_artifact is None:
            continue
        if _artifact_payload_digest(reference_artifact) != f"sha256:{payload_digest}":
            continue
        if int(getattr(reference_artifact, "size_bytes", -1) or -1) != content_length:
            continue
        reference_time = _datetime_or_none(
            getattr(reference_capture, "finished_at", None) or getattr(reference_capture, "started_at", None)
        )
        if reference_time is None or reference_time >= current_capture_time:
            continue
        reference_headers = _warc_revisit_reference_headers(
            reference_kind=reference_kind,
            reference_capture=reference_capture,
            reference_artifact=reference_artifact,
            payload_digest=payload_digest,
            reference_time=reference_time,
        )
        if reference_headers is not None:
            return reference_headers
    return None


def _capture_model_for_kind(capture_kind: str) -> type | None:
    if capture_kind == "get":
        return GetCapture
    if capture_kind == "post":
        return PostCapture
    return None


def _positive_int_or_none(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _warc_revisit_reference_headers(
    *,
    reference_kind: str,
    reference_capture: object,
    reference_artifact: object,
    payload_digest: str,
    reference_time: datetime,
) -> dict[str, object] | None:
    target_uri = getattr(reference_capture, "final_url", None)
    if not isinstance(target_uri, str) or not target_uri:
        return None
    return {
        "warc_payload_digest": payload_digest,
        "revisit_profile": WARC_REVISIT_IDENTICAL_PAYLOAD_DIGEST_PROFILE,
        "revisit_refers_to": _stable_warc_record_id(
            capture_kind=reference_kind,
            capture_id=getattr(reference_capture, "id", None),
            artifact_role="response",
            artifact_id=_artifact_id_for_revisit_capture(reference_kind, reference_capture),
            content_hash=payload_digest,
        ),
        "revisit_refers_to_target_uri": target_uri,
        "revisit_refers_to_date": _warc_date(reference_time),
    }


def _capture_row(db: Session, model: type, capture_id: int) -> object | None:
    return db.query(model).filter(model.id == capture_id, model.is_deleted.is_(False)).one_or_none()


def _artifact_row(db: Session, model: type, artifact_id: int | None) -> object | None:
    if artifact_id is None:
        return None
    return db.query(model).filter(model.id == artifact_id, model.is_deleted.is_(False)).one_or_none()


def _url_row(db: Session, url_id: int) -> object | None:
    return db.query(Url).filter(Url.id == url_id, Url.is_deleted.is_(False)).one_or_none()


def _topic_frontier_state_row(db: Session, url_id: int) -> object | None:
    return db.query(TopicFrontierState).filter(TopicFrontierState.url_id == url_id).one_or_none()


def _topic_relevance_metadata(db: Session, url_id: int) -> dict[str, object] | None:
    frontier_state = _topic_frontier_state_row(db, url_id)
    if frontier_state is None:
        return None
    if not hasattr(frontier_state, "topic_score"):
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
        "score_breakdown": score_breakdown,
    }


def _artifact_manifest(
    db: Session,
    *,
    role: str,
    table: str,
    model: type,
    artifact_id: int | None,
) -> dict[str, object] | None:
    artifact = _artifact_row(db, model, artifact_id)
    if artifact is None:
        return None
    return {
        "role": role,
        "table": table,
        "id": artifact.id,
        "storage_path": artifact.storage_path,
        "content_hash": artifact.content_hash,
        "size_bytes": artifact.size_bytes,
        "content_type_code": artifact.content_type_code,
    }


def _export_file_entry(artifact: dict[str, object]) -> dict[str, object]:
    return {
        "role": artifact["role"],
        "table": artifact["table"],
        "artifact_id": artifact["id"],
        "storage_path": artifact["storage_path"],
        "content_hash": artifact["content_hash"],
        "size_bytes": artifact["size_bytes"],
        "content_type_code": artifact["content_type_code"],
    }


def _portable_formats(
    manifest: dict[str, object],
    *,
    page_metadata: dict[str, str] | None = None,
) -> dict[str, object]:
    records = _warc_record_descriptors(manifest)
    return {
        "warc": {
            "status": "descriptor_ready" if records else "blocked",
            "profile": "warc-1.1-record-descriptor",
            "writer": _warc_writer_descriptor(manifest),
            "records": records,
            "missing": [] if records else ["warc_records"],
        },
        "wacz": _wacz_package_descriptor(records, manifest=manifest, page_metadata=page_metadata),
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
            "readable_text_extraction": dict(READABLE_TEXT_EXTRACTION_DESCRIPTOR),
            "generated": False,
            "reason": "wet_file_not_generated",
        },
    }


def _wacz_package_descriptor(
    records: list[dict[str, object]],
    *,
    manifest: dict[str, object],
    page_metadata: dict[str, str] | None = None,
) -> dict[str, object]:
    capture = cast(dict[str, object], manifest["capture"])
    components = _wacz_component_descriptors(records, manifest=manifest, page_metadata=page_metadata)
    generated_components = [
        name for name, descriptor in components.items() if isinstance(descriptor, dict) and descriptor.get("generated") is True
    ]
    missing_components = [
        name for name, descriptor in components.items() if isinstance(descriptor, dict) and descriptor.get("generated") is not True
    ]
    package_ready = not missing_components
    descriptor = {
        "status": "package_endpoint_ready" if package_ready else "not_packaged",
        "profile": "wacz-1.1.1-single-capture-package-descriptor",
        "endpoint": f"/api/captures/{capture['kind']}/{capture['id']}/export.wacz",
        "inputs": [
            "manifest",
            "files",
            "warc.records",
            "replay_interpretation.dependency_indexes",
            "replay_interpretation.dependency_qa",
        ],
        "component_descriptors": components,
        "embedded_replay_adapter": _embedded_wacz_replay_adapter(manifest),
        "generated_components": generated_components,
        "missing_components": missing_components,
    }
    if not package_ready:
        descriptor["reason"] = "wacz_components_missing"
    return descriptor


def _wacz_component_descriptors(
    records: list[dict[str, object]],
    *,
    manifest: dict[str, object],
    page_metadata: dict[str, str] | None = None,
    record_locators: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    return {
        "warc_records": {
            "source": "portable_formats.warc.records",
            "generated": bool(records),
            "record_count": len(records),
        },
        "cdxj_index": _cdxj_index_descriptor(records, manifest=manifest, record_locators=record_locators),
        "pages_manifest": _pages_manifest_descriptor(manifest, page_metadata=page_metadata),
        "datapackage_manifest": _datapackage_manifest_descriptor(
            records,
            manifest=manifest,
            record_locators=record_locators,
        ),
        "datapackage_digest": _datapackage_digest_descriptor(records, manifest=manifest),
    }


def _datapackage_manifest_descriptor(
    records: list[dict[str, object]],
    *,
    manifest: dict[str, object],
    record_locators: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    capture = cast(dict[str, object], manifest["capture"])
    cdxj_payload = _jsonl_descriptor_payload(
        _cdxj_index_descriptor(records, manifest=manifest, record_locators=record_locators),
        item_key="records",
    )
    pages_payload = _jsonl_descriptor_payload(_pages_manifest_descriptor(manifest), item_key="pages")
    if not records or cdxj_payload is None or pages_payload is None:
        return {
            "source": "portable_formats + files + entrypoints",
            "generated": False,
            "reason": "datapackage_json_not_generated",
        }
    warc_path = _wacz_warc_path(capture)
    return {
        "source": "portable_formats + files + entrypoints",
        "generated": True,
        "profile": "minimal-wacz-datapackage-descriptor",
        "wacz_version": WACZ_VERSION,
        "path": "datapackage.json",
        "name": f"webarchiver-capture-{capture['kind']}-{capture['id']}",
        **_wacz_datapackage_context_metadata(capture),
        "resources": [
            {"name": "warc", "path": warc_path, "mediatype": "application/warc"},
            {"name": "cdxj", "path": "indexes/index.cdxj", "mediatype": "application/cdxj+plain"},
            {"name": "pages", "path": "pages/pages.jsonl", "mediatype": "application/jsonl"},
        ],
    }


def _wacz_datapackage_context_metadata(capture: dict[str, object]) -> dict[str, object]:
    timestamp = _wacz_page_timestamp(_capture_timestamp_value(capture))
    metadata: dict[str, object] = {
        "created": timestamp,
        "modified": timestamp,
        "software": "WebArchiver built-in WACZ exporter",
    }
    url = capture.get("final_url") or capture.get("original_url")
    if isinstance(url, str) and url:
        metadata["mainPageUrl"] = url
        metadata["mainPageDate"] = timestamp
    return metadata


def _datapackage_digest_descriptor(records: list[dict[str, object]], *, manifest: dict[str, object]) -> dict[str, object]:
    datapackage = _datapackage_manifest_descriptor(records, manifest=manifest)
    if datapackage.get("generated") is not True:
        return {
            "source": "datapackage_manifest",
            "generated": False,
            "reason": "datapackage_digest_not_generated",
        }
    return {
        "source": "datapackage_manifest",
        "generated": True,
        "profile": "minimal-wacz-datapackage-digest-descriptor",
        "path": "datapackage-digest.json",
        "digest_algorithm": "sha256",
    }


def _jsonl_descriptor_payload(descriptor: dict[str, object], *, item_key: str) -> bytes | None:
    if descriptor.get("generated") is not True:
        return None
    items = descriptor.get(item_key)
    if not isinstance(items, list):
        return None
    lines = [str(item.get("line")) for item in items if isinstance(item, dict) and isinstance(item.get("line"), str)]
    if not lines:
        return None
    return ("\n".join(lines) + "\n").encode("utf-8")


def _datapackage_resource(*, name: str, path: str, mediatype: str, payload: bytes) -> dict[str, object]:
    return {
        "name": name,
        "path": path,
        "mediatype": mediatype,
        "bytes": len(payload),
        "hash": f"sha256:{hashlib.sha256(payload).hexdigest()}",
    }


def _canonical_json_bytes(payload: dict[str, object]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def _warc_record_locators(payload: bytes) -> list[dict[str, object]]:
    locators = []
    offset = 0
    while offset < len(payload):
        header_end = payload.find(b"\r\n\r\n", offset)
        if header_end == -1:
            break
        header_block = payload[offset:header_end].decode("ascii", errors="replace")
        content_length = _warc_content_length(header_block)
        if content_length is None:
            break
        block_start = header_end + len(b"\r\n\r\n")
        block_end = block_start + content_length
        if block_end > len(payload):
            break
        next_offset = block_end
        if payload[next_offset : next_offset + 2] == b"\r\n":
            next_offset += 2
        if payload[next_offset : next_offset + 2] == b"\r\n":
            next_offset += 2
        if "WARC-Type: warcinfo" not in header_block:
            locator: dict[str, object] = {"offset": offset, "length": next_offset - offset}
            payload_digest = _warc_payload_digest(header_block)
            if payload_digest is not None:
                locator["payload_digest"] = payload_digest
            locators.append(locator)
        offset = next_offset
    return locators


def _warc_content_length(header_block: str) -> int | None:
    for line in header_block.split("\r\n"):
        name, separator, value = line.partition(":")
        if separator and name.lower() == "content-length":
            try:
                return int(value.strip())
            except ValueError:
                return None
    return None


def _warc_payload_digest(header_block: str) -> str | None:
    for line in header_block.split("\r\n"):
        name, separator, value = line.partition(":")
        if separator and name.lower() == "warc-payload-digest":
            digest = value.strip()
            if digest.lower().startswith("sha256:"):
                digest = digest.split(":", 1)[1]
            return digest or None
    return None


def _wacz_warc_path(capture: dict[str, object]) -> str:
    return f"archive/capture-{capture['kind']}-{capture['id']}.warc"


def _pages_manifest_descriptor(
    manifest: dict[str, object],
    *,
    page_metadata: dict[str, str] | None = None,
) -> dict[str, object]:
    capture = cast(dict[str, object], manifest["capture"])
    replay = cast(dict[str, object], manifest["replay"])
    page = _wacz_page_descriptor(capture, replay, page_metadata=page_metadata)
    if page is None:
        return {
            "source": "manifest.capture + replay_interpretation.dependency_indexes",
            "generated": False,
            "reason": "pages_jsonl_not_generated",
        }
    return {
        "source": "manifest.capture + replay_interpretation.dependency_indexes",
        "generated": True,
        "profile": "minimal-wacz-pages-jsonl-descriptor",
        "path": "pages/pages.jsonl",
        "page_count": 1,
        "pages": [page],
    }


def _wacz_page_descriptor(
    capture: dict[str, object],
    replay: dict[str, object],
    *,
    page_metadata: dict[str, str] | None = None,
) -> dict[str, object] | None:
    url = capture.get("final_url") or capture.get("original_url")
    if not isinstance(url, str) or not url:
        return None
    title = page_metadata.get("title", "") if page_metadata else ""
    source = page_metadata.get("source", "manifest.capture") if page_metadata else "manifest.capture"
    page = {
        "url": url,
        "ts": _wacz_page_timestamp(_capture_timestamp_value(capture)),
        "title": title,
        "source": source,
        "capture_kind": str(capture.get("kind") or ""),
        "capture_id": int(capture.get("id") or 0),
        "replay_url": str(replay.get("render_url") or ""),
    }
    return {
        "line": json.dumps(page, separators=(",", ":"), ensure_ascii=True),
        **page,
    }


def _wacz_page_metadata_from_search_document(
    db: Session,
    manifest: dict[str, object],
) -> dict[str, str] | None:
    capture = cast(dict[str, object], manifest["capture"])
    row = (
        db.query(CaptureSearchDocument)
        .filter(
            CaptureSearchDocument.capture_kind == capture["kind"],
            CaptureSearchDocument.capture_id == capture["id"],
        )
        .one_or_none()
    )
    if row is None:
        return None
    title = _wacz_page_title_from_indexed_fields(getattr(row, "indexed_fields_json", None))
    if title is None:
        return None
    return {
        "title": title,
        "source": "manifest.capture + search.readable_text_extraction",
    }


def _wacz_page_title_from_indexed_fields(indexed_fields: object) -> str | None:
    if not isinstance(indexed_fields, dict):
        return None
    extraction = indexed_fields.get("readable_text_extraction")
    if not isinstance(extraction, dict):
        return None
    signal = extraction.get("readability_signal")
    if not isinstance(signal, dict):
        return None
    derived_metadata = signal.get("derived_metadata")
    if not isinstance(derived_metadata, dict):
        return None
    for key in ("document_title", "leading_heading"):
        value = derived_metadata.get(key)
        if isinstance(value, str):
            title = " ".join(value.split())
            if title:
                return title
    return None


def _wacz_page_timestamp(value: object) -> str:
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            pass
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _capture_timestamp_value(capture: dict[str, object]) -> object:
    return capture.get("finished_at") or capture.get("started_at")


def _cdxj_index_descriptor(
    records: list[dict[str, object]],
    *,
    manifest: dict[str, object],
    record_locators: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    cdxj_records = []
    for index, record in enumerate(records):
        if record.get("warc_type") != "response":
            continue
        locator = record_locators[index] if record_locators is not None and index < len(record_locators) else None
        entry = _cdxj_record_descriptor(record, manifest=manifest, locator=locator)
        if entry is not None:
            cdxj_records.append(entry)
    if not cdxj_records:
        return {
            "source": "portable_formats.warc.records",
            "generated": False,
            "reason": "cdxj_index_not_generated",
        }
    return {
        "source": "portable_formats.warc.records",
        "generated": True,
        "profile": "minimal-cdxj-descriptor",
        "path": "indexes/index.cdxj",
        "record_count": len(cdxj_records),
        "records": cdxj_records,
    }


def _cdxj_record_descriptor(
    record: dict[str, object],
    *,
    manifest: dict[str, object],
    locator: dict[str, object] | None = None,
) -> dict[str, object] | None:
    target_uri = record.get("target_uri")
    if not isinstance(target_uri, str) or not target_uri:
        return None
    capture = cast(dict[str, object], manifest["capture"])
    timestamp = _cdxj_timestamp(_capture_timestamp_value(capture))
    urlkey = _cdxj_urlkey(target_uri)
    metadata = {
        "url": target_uri,
        "mime": _cdxj_mime(record),
        "status": _cdxj_status(record),
        "digest": (
            str(locator.get("payload_digest"))
            if locator is not None and locator.get("payload_digest")
            else str(record.get("content_hash") or "")
        ),
        "length": int(locator["length"]) if locator is not None else int(record.get("size_bytes") or 0),
    }
    if locator is not None:
        metadata["offset"] = int(locator["offset"])
    metadata.update(
        {
        "filename": _wacz_warc_path(capture),
        "source_artifact_storage_path": str(record.get("storage_path") or ""),
        "source": "warc.records",
        "artifact_id": int(record.get("artifact_id") or 0),
        }
    )
    line = f"{urlkey} {timestamp} {json.dumps(metadata, separators=(',', ':'), ensure_ascii=True)}"
    return {
        "line": line,
        "urlkey": urlkey,
        "timestamp": timestamp,
        **metadata,
    }


def _cdxj_timestamp(value: object) -> str:
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return parsed.astimezone(UTC).strftime("%Y%m%d%H%M%S")
        except ValueError:
            pass
    return datetime.now(UTC).strftime("%Y%m%d%H%M%S")


def _cdxj_urlkey(url: str) -> str:
    return surt_canonical_key(url)


def _cdxj_mime(record: dict[str, object]) -> str:
    mime = _normalize_content_type_from_headers(record.get("response_headers_json"))
    return mime or "application/octet-stream"


def _cdxj_status(record: dict[str, object]) -> str:
    status = record.get("http_status")
    try:
        return str(int(status))
    except (TypeError, ValueError):
        return "0"


def _warc_writer_descriptor(manifest: dict[str, object]) -> dict[str, object]:
    capture = cast(dict[str, object], manifest["capture"])
    return {
        "profile": "webarchiver-built-in-stream-warc-writer",
        "record_stream": True,
        "digest_algorithm": "sha256",
        "payload_source": "artifact_storage",
        "endpoint": f"/api/captures/{capture['kind']}/{capture['id']}/export.warc",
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
    }


def _embedded_wacz_replay_adapter(manifest: dict[str, object]) -> dict[str, object]:
    capture = cast(dict[str, object], manifest["capture"])
    replay = cast(dict[str, object], manifest["replay"])
    return {
        "status": "descriptor_ready",
        "profile": "replayweb-page-service-worker-adapter",
        "target_runtime": "browser_service_worker",
        "resource_loading": "on_demand",
        "internal_render_url": replay["render_url"],
        "source_capture": {
            "kind": capture["kind"],
            "id": capture["id"],
        },
        "adapter_boundary": "external_wacz_package",
    }


def _replay_interpretation(db: Session, manifest: dict[str, object]) -> dict[str, object]:
    dependency_indexes: list[dict[str, object]] = []
    failures: list[dict[str, object]] = []
    storage = None
    capture = cast(dict[str, object], manifest["capture"])
    base_url = capture.get("final_url") or capture.get("original_url")
    for artifact in cast(list[dict[str, object]], manifest["artifacts"]):
        if artifact.get("role") != "response":
            continue
        content_type = _resolve_export_content_type(
            db,
            artifact=artifact,
            capture=capture,
        )
        if content_type is None:
            continue
        if storage is None:
            storage = build_artifact_storage()
        try:
            payload = storage.get_bytes(str(artifact["storage_path"]))
        except Exception as exc:  # pragma: no cover - exact storage backend exceptions vary.
            failures.append(
                {
                    "artifact_role": artifact["role"],
                    "artifact_table": artifact["table"],
                    "artifact_id": artifact["id"],
                    "storage_path": artifact["storage_path"],
                    "reason": "artifact_read_failed",
                    "error": type(exc).__name__,
                }
            )
            continue
        dependency_indexes.append(
            {
                "artifact_role": artifact["role"],
                "artifact_table": artifact["table"],
                "artifact_id": artifact["id"],
                "storage_path": artifact["storage_path"],
                "index": build_dependency_index(
                    payload.decode("utf-8", errors="ignore"),
                    content_type=content_type,
                    base_url=str(base_url) if base_url else None,
                ),
            }
        )
    return {
        "dependency_indexes": dependency_indexes,
        "dependency_index_failures": failures,
        "dependency_qa": _dependency_qa(db, dependency_indexes),
    }


def _warc_dependency_qa(
    db: Session,
    manifest: dict[str, object],
    *,
    record: dict[str, object],
    payload: bytes,
) -> dict[str, object] | None:
    if record.get("warc_type") != "response":
        return None
    content_type = _normalize_content_type_from_headers(record.get("response_headers_json"))
    if content_type is None:
        content_type = _content_type_from_storage_path(str(record.get("storage_path", "")))
    decoded_text = payload.decode("utf-8", errors="ignore")
    rewrite_decision = decide_replay_rewrite(content_type, decoded_text=decoded_text)
    if not rewrite_decision.should_rewrite:
        return None

    capture = cast(dict[str, object], manifest["capture"])
    base_url = capture.get("final_url") or capture.get("original_url")
    dependency_index = build_dependency_index(
        decoded_text,
        content_type=content_type,
        base_url=str(base_url) if base_url else None,
    )
    return _dependency_qa(
        db,
        [
            {
                "artifact_id": record.get("artifact_id"),
                "index": dependency_index,
            }
        ],
    )


def _dependency_qa(db: Session, dependency_indexes: list[dict[str, object]]) -> dict[str, object]:
    dependencies: list[dict[str, object]] = []
    for entry in dependency_indexes:
        index = entry.get("index")
        if not isinstance(index, dict):
            continue
        artifact_id = entry.get("artifact_id")
        for dependency in index.get("dependencies", []):
            if not isinstance(dependency, dict):
                continue
            resolved_url = dependency.get("resolved_url")
            if not isinstance(resolved_url, str) or not resolved_url:
                continue
            dependencies.append(
                {
                    "resolved_url": resolved_url,
                    "source": dependency.get("source"),
                    "artifact_id": artifact_id,
                }
            )

    archived_urls = _archived_final_urls(db) if dependencies else set()
    missing_dependencies = [
        dependency for dependency in dependencies if dependency["resolved_url"] not in archived_urls
    ]
    archived_dependency_count = len(dependencies) - len(missing_dependencies)
    return {
        "status": "passed" if not missing_dependencies else "failed",
        "checked_dependency_count": len(dependencies),
        "archived_dependency_count": archived_dependency_count,
        "missing_dependency_count": len(missing_dependencies),
        "missing_dependencies": missing_dependencies,
        "missing_by_host": _missing_dependencies_by_host(missing_dependencies),
        "missing_by_source": _missing_dependencies_by_source(missing_dependencies),
    }


def _missing_dependencies_by_host(missing_dependencies: list[dict[str, object]]) -> list[dict[str, object]]:
    counts: dict[str, int] = {}
    for dependency in missing_dependencies:
        resolved_url = dependency.get("resolved_url")
        if not isinstance(resolved_url, str):
            continue
        host = urlsplit(resolved_url).netloc
        if not host:
            continue
        counts[host] = counts.get(host, 0) + 1
    return [
        {"host": host, "count": count}
        for host, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]


def _missing_dependencies_by_source(missing_dependencies: list[dict[str, object]]) -> list[dict[str, object]]:
    counts: dict[str, int] = {}
    for dependency in missing_dependencies:
        source = dependency.get("source")
        if not isinstance(source, str) or not source:
            source = "unknown"
        counts[source] = counts.get(source, 0) + 1
    return [
        {"source": source, "count": count}
        for source, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]


def _archived_final_urls(db: Session) -> set[str]:
    urls: set[str] = set()
    for model in (GetCapture, PostCapture):
        for row in db.query(model).filter(model.is_deleted.is_(False)).all():
            final_url = getattr(row, "final_url", None)
            if isinstance(final_url, str) and final_url:
                urls.add(final_url)
    return urls


def _content_type_from_storage_path(storage_path: str) -> str | None:
    normalized = storage_path.split("?", 1)[0].split("#", 1)[0].lower()
    if normalized.endswith((".html", ".htm")):
        return "text/html"
    if normalized.endswith(".css"):
        return "text/css"
    return None


def _resolve_export_content_type(
    db: Session,
    *,
    artifact: dict[str, object],
    capture: dict[str, object],
) -> str | None:
    for code_id in (artifact.get("content_type_code"), capture.get("content_type_code")):
        content_type = _lookup_content_type_name(db, code_id)
        if content_type is not None:
            return content_type
    content_type = _normalize_content_type_from_headers(capture.get("response_headers_json"))
    if content_type is not None:
        return content_type
    return _content_type_from_storage_path(str(artifact.get("storage_path", "")))


def _lookup_content_type_name(db: Session, code_id: object) -> str | None:
    if not isinstance(code_id, int):
        return None
    row = db.query(ContentTypeCode).filter(ContentTypeCode.id == code_id).one_or_none()
    if row is None:
        return None
    return _normalize_content_type_name(getattr(row, "name", None))


def _normalize_content_type_from_headers(response_headers_json: object) -> str | None:
    if not isinstance(response_headers_json, dict):
        return None
    for key, value in response_headers_json.items():
        if isinstance(key, str) and key.lower() == "content-type":
            return _normalize_content_type_name(value)
    return None


def _normalize_content_type_name(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.split(";", 1)[0].strip().lower()
    return normalized or None


def _warc_record_descriptors(manifest: dict[str, object]) -> list[dict[str, object]]:
    capture = cast(dict[str, object], manifest["capture"])
    replay_qa = manifest.get("replay_qa")
    original_url = capture.get("original_url")
    final_url = capture.get("final_url") or original_url
    records = []
    for artifact in cast(list[dict[str, object]], manifest["artifacts"]):
        role = artifact["role"]
        warc_type = "request" if role == "request" else "response"
        target_uri = original_url if warc_type == "request" else final_url
        topic_relevance = capture.get("topic_relevance") if warc_type == "response" else None
        record = {
            "warc_type": warc_type,
            "target_uri": target_uri,
            "artifact_role": role,
            "artifact_table": artifact["table"],
            "artifact_id": artifact["id"],
            "storage_path": artifact["storage_path"],
            "content_hash": artifact["content_hash"],
            "size_bytes": artifact["size_bytes"],
            "content_type_code": artifact["content_type_code"],
        }
        if warc_type == "request":
            record["http_method"] = "POST"
        if warc_type == "response":
            record["http_status"] = capture.get("http_status")
            response_headers = capture.get("response_headers_json")
            if isinstance(response_headers, dict):
                record["response_headers_json"] = response_headers
            if isinstance(replay_qa, dict):
                record["replay_qa_version"] = replay_qa.get("qa_version")
                record["replay_qa_status"] = replay_qa.get("status")
                record["replay_qa_failures"] = replay_qa.get("failures")
        if isinstance(topic_relevance, dict):
            record["topic_relevance"] = topic_relevance
        records.append(
            record
        )
    return records


def _capture_manifest(capture: object, *, capture_kind: str, url: object | None) -> dict[str, object]:
    payload = {
        "id": capture.id,
        "kind": capture_kind,
        "url_id": capture.url_id,
        "original_url": url.original_url if url else None,
        "final_url": capture.final_url,
        "script_id": capture.script_id,
        "trigger_type": _public_value(capture.trigger_type),
        "status": _public_value(capture.status),
        "http_status": capture.http_status,
        "content_type_code": capture.content_type_code,
        "started_at": capture.started_at.isoformat() if capture.started_at else None,
        "finished_at": capture.finished_at.isoformat() if capture.finished_at else None,
        "used_session_reuse": capture_kind == "post" and getattr(capture, "request_artifact_id", None) is not None,
    }
    response_headers = getattr(capture, "response_headers_json", None)
    if response_headers is not None:
        payload["response_headers_json"] = response_headers
    return payload


def _missing_artifact_roles(artifacts: list[dict[str, object] | None]) -> list[str]:
    roles = ["response"] if len(artifacts) == 1 else ["request", "response"]
    return [role for role, artifact in zip(roles, artifacts) if artifact is None]


def _replay_qa(
    *,
    capture: dict[str, object],
    artifacts: list[dict[str, object]],
    missing_artifacts: list[str],
    render_url: str,
) -> dict[str, object]:
    checks = {
        "response_artifact_present": "response" not in missing_artifacts,
        "required_artifacts_present": not missing_artifacts,
        "artifact_hashes_present": _artifacts_have_hashes(artifacts),
        "artifact_sizes_present": _artifacts_have_sizes(artifacts),
        "render_url_present": bool(render_url),
        "capture_completed": capture["status"] == "completed",
    }
    failures = []
    if not checks["response_artifact_present"]:
        failures.append("response_artifact_missing")
    if not checks["required_artifacts_present"]:
        failures.append("required_artifacts_missing")
    if not checks["artifact_hashes_present"]:
        failures.append("artifact_hashes_missing")
    if not checks["artifact_sizes_present"]:
        failures.append("artifact_sizes_missing")
    if not checks["render_url_present"]:
        failures.append("render_url_missing")
    if not checks["capture_completed"]:
        failures.append("capture_not_completed")
    return {
        "qa_version": REPLAY_QA_VERSION,
        "status": "passed" if not failures else "failed",
        "checks": checks,
        "failures": failures,
    }


def _artifacts_have_hashes(artifacts: list[dict[str, object]]) -> bool:
    return bool(artifacts) and all(
        isinstance(artifact.get("content_hash"), str) and bool(artifact["content_hash"]) for artifact in artifacts
    )


def _artifacts_have_sizes(artifacts: list[dict[str, object]]) -> bool:
    return bool(artifacts) and all(
        type(artifact.get("size_bytes")) is int and artifact["size_bytes"] >= 0 for artifact in artifacts
    )


def _public_value(value: object) -> object:
    return getattr(value, "value", value)


def _serialize_warc_record(*, record: dict[str, object], payload: bytes, warc_date: str, warcinfo_id: str) -> bytes:
    block = _warc_record_block(record, payload)
    payload_digest = _warc_record_payload_digest(record, payload)
    block_digest = hashlib.sha256(block).hexdigest()
    headers = [
        "WARC/1.1",
        f"WARC-Type: {record['warc_type']}",
        f"WARC-Record-ID: {_warc_record_id(record)}",
        f"WARC-Warcinfo-ID: {warcinfo_id}",
        f"WARC-Date: {warc_date}",
        f"WARC-Target-URI: {record['target_uri']}",
        f"WARC-Payload-Digest: sha256:{payload_digest}",
        f"WARC-Block-Digest: sha256:{block_digest}",
    ]
    headers.extend(_warc_revisit_headers(record))
    headers.extend(_warc_topic_relevance_headers(record.get("topic_relevance")))
    headers.extend(
        _warc_replay_qa_headers(
            record.get("replay_qa_version"),
            record.get("replay_qa_status"),
            record.get("replay_qa_failures"),
        )
    )
    headers.extend(_warc_dependency_qa_headers(record.get("dependency_qa")))
    headers.extend(
        [
            f"Content-Type: {_warc_block_content_type(record)}",
            f"Content-Length: {len(block)}",
            "",
            "",
        ]
    )
    return "\r\n".join(headers).encode("ascii") + block + b"\r\n\r\n"


def _serialize_warcinfo_record(
    *, manifest: dict[str, object], record_count: int, warc_date: str, warcinfo_id: str
) -> bytes:
    capture = cast(dict[str, object], manifest["capture"])
    block = "\r\n".join(
        [
            "software: webarchiver-built-in-stream-warc-writer",
            "format: WARC File Format 1.1",
            f"source-capture-kind: {capture['kind']}",
            f"source-capture-id: {capture['id']}",
            f"record-count: {record_count}",
            "",
        ]
    ).encode("ascii")
    block_digest = hashlib.sha256(block).hexdigest()
    headers = [
        "WARC/1.1",
        "WARC-Type: warcinfo",
        f"WARC-Record-ID: {warcinfo_id}",
        f"WARC-Date: {warc_date}",
        f"WARC-Block-Digest: sha256:{block_digest}",
        "Content-Type: application/warc-fields",
        f"Content-Length: {len(block)}",
        "",
        "",
    ]
    return "\r\n".join(headers).encode("ascii") + block + b"\r\n"


def _warc_record_payload_digest(record: dict[str, object], payload: bytes) -> str:
    digest = record.get("warc_payload_digest")
    if isinstance(digest, str):
        normalized = digest.removeprefix("sha256:").strip().lower()
        if len(normalized) == 64 and all(char in "0123456789abcdef" for char in normalized):
            return normalized
    return hashlib.sha256(payload).hexdigest()


def _warc_record_id(record: dict[str, object]) -> str:
    if record.get("source_capture_kind") is not None and record.get("source_capture_id") is not None:
        return _stable_warc_record_id(
            capture_kind=record.get("source_capture_kind"),
            capture_id=record.get("source_capture_id"),
            artifact_role=record.get("artifact_role"),
            artifact_id=record.get("artifact_id"),
            content_hash=record.get("content_hash"),
        )
    return f"<urn:uuid:{uuid4()}>"


def _warc_revisit_headers(record: dict[str, object]) -> list[str]:
    if record.get("warc_type") != "revisit":
        return []
    headers: list[str] = []
    profile = _warc_header_value(record.get("revisit_profile") or WARC_REVISIT_IDENTICAL_PAYLOAD_DIGEST_PROFILE)
    if profile:
        headers.append(f"WARC-Profile: {profile}")
    refers_to = _warc_header_value(record.get("revisit_refers_to"))
    if refers_to:
        headers.append(f"WARC-Refers-To: {refers_to}")
    target_uri = _warc_header_value(record.get("revisit_refers_to_target_uri"))
    if target_uri:
        headers.append(f"WARC-Refers-To-Target-URI: {target_uri}")
    refers_to_date = _warc_header_value(record.get("revisit_refers_to_date"))
    if refers_to_date:
        headers.append(f"WARC-Refers-To-Date: {refers_to_date}")
    headers.append("WARC-Truncated: length")
    return headers


def _warc_record_block(record: dict[str, object], payload: bytes) -> bytes:
    if record.get("warc_type") == "request":
        headers = [_http_request_line(record)]
        headers.extend(_http_request_headers(record, payload))
        return "\r\n".join(headers).encode("iso-8859-1", errors="replace") + b"\r\n\r\n" + payload
    if record.get("warc_type") == "revisit":
        return _http_response_block(record, b"")
    if record.get("warc_type") != "response":
        return payload
    return _http_response_block(record, payload)


def _http_response_block(record: dict[str, object], payload: bytes) -> bytes:
    status = record.get("http_status")
    try:
        status_code = int(status)
    except (TypeError, ValueError):
        status_code = 0
    status_line = f"HTTP/1.1 {status_code} {_http_reason_phrase(status_code)}".rstrip()
    headers = [status_line]
    for key, value in _http_response_headers(record.get("response_headers_json")):
        headers.append(f"{key}: {value}")
    return "\r\n".join(headers).encode("iso-8859-1", errors="replace") + b"\r\n\r\n" + payload


def _warc_block_content_type(record: dict[str, object]) -> str:
    if record.get("warc_type") == "request":
        return "application/http; msgtype=request"
    if record.get("warc_type") in {"response", "revisit"}:
        return "application/http; msgtype=response"
    return "application/octet-stream"


def _http_request_line(record: dict[str, object]) -> str:
    method = _http_request_method(record.get("http_method"))
    target = _http_request_target(record.get("target_uri"))
    return f"{method} {target} HTTP/1.1"


def _http_request_method(value: object) -> str:
    method = str(value or "GET").upper().replace("\r", "").replace("\n", "").strip()
    return method or "GET"


def _http_request_target(value: object) -> str:
    target_uri = str(value or "")
    parts = urlsplit(target_uri)
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    return path.replace("\r", "%0D").replace("\n", "%0A")


def _http_request_headers(record: dict[str, object], payload: bytes) -> list[str]:
    headers = []
    target_uri = str(record.get("target_uri") or "")
    host = urlsplit(target_uri).netloc.replace("\r", " ").replace("\n", " ").strip()
    if host:
        headers.append(f"Host: {host}")
    headers.append(f"Content-Length: {len(payload)}")
    return headers


def _http_response_headers(value: object) -> list[tuple[str, str]]:
    if not isinstance(value, dict):
        return []
    headers = []
    for key, raw in value.items():
        if not isinstance(key, str) or raw is None:
            continue
        header_name = key.replace("\r", " ").replace("\n", " ").strip()
        header_value = str(raw).replace("\r", " ").replace("\n", " ").strip()
        if header_name and header_value:
            headers.append((header_name, header_value))
    return headers


def _http_reason_phrase(status_code: int) -> str:
    return {
        200: "OK",
        201: "Created",
        204: "No Content",
        301: "Moved Permanently",
        302: "Found",
        304: "Not Modified",
        400: "Bad Request",
        401: "Unauthorized",
        403: "Forbidden",
        404: "Not Found",
        429: "Too Many Requests",
        500: "Internal Server Error",
        502: "Bad Gateway",
        503: "Service Unavailable",
    }.get(status_code, "")


def _warc_topic_relevance_headers(value: object) -> list[str]:
    if not isinstance(value, dict):
        return []
    headers: list[str] = []
    field_map = (
        ("topic_score", "WebArchiver-Topic-Score"),
        ("uncertainty_score", "WebArchiver-Topic-Uncertainty"),
        ("priority_score", "WebArchiver-Topic-Priority"),
        ("scorer_version", "WebArchiver-Topic-Scorer-Version"),
        ("source", "WebArchiver-Topic-Relevance-Source"),
    )
    for key, header_name in field_map:
        raw = value.get(key)
        if raw is None:
            continue
        headers.append(f"{header_name}: {_warc_header_value(raw)}")
    return headers


def _warc_replay_qa_headers(version: object, status: object, failures: object) -> list[str]:
    headers: list[str] = []
    if isinstance(version, str) and version:
        headers.append(f"WebArchiver-Replay-QA-Version: {_warc_header_value(version)}")
    if isinstance(status, str) and status:
        headers.append(f"WebArchiver-Replay-QA-Status: {_warc_header_value(status)}")
    if isinstance(failures, list):
        failure_text = ",".join(str(failure) for failure in failures if failure)
        if failure_text:
            headers.append(f"WebArchiver-Replay-QA-Failures: {_warc_header_value(failure_text)}")
    return headers


def _warc_dependency_qa_headers(value: object) -> list[str]:
    if not isinstance(value, dict):
        return []
    field_map = (
        ("status", "WebArchiver-Dependency-QA-Status"),
        ("checked_dependency_count", "WebArchiver-Dependency-QA-Checked"),
        ("archived_dependency_count", "WebArchiver-Dependency-QA-Archived"),
        ("missing_dependency_count", "WebArchiver-Dependency-QA-Missing"),
    )
    headers: list[str] = []
    for key, header_name in field_map:
        raw = value.get(key)
        if raw is None:
            continue
        headers.append(f"{header_name}: {_warc_header_value(raw)}")
    return headers


def _warc_header_value(value: object) -> str:
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    return text.encode("ascii", errors="ignore").decode("ascii")


def _datetime_or_none(value: object) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _warc_date(value: object) -> str:
    parsed = _datetime_or_none(value)
    if parsed is not None:
        return parsed.isoformat().replace("+00:00", "Z")
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")
