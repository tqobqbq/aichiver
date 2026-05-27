from __future__ import annotations

from datetime import UTC, datetime
import hashlib
from io import BytesIO
import json
import math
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
    PreservationEventLog,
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


def capture_payload_dedupe_plan(
    *,
    expected_capture_count: int = 100_000_000_000,
    average_payload_bytes: int = 65_536,
    duplicate_payload_rate: float = 0.6,
    shard_count: int = 1024,
) -> dict[str, object]:
    if isinstance(expected_capture_count, bool) or expected_capture_count < 1:
        raise ValueError("expected_capture_count must be >= 1")
    if isinstance(average_payload_bytes, bool) or average_payload_bytes < 1:
        raise ValueError("average_payload_bytes must be >= 1")
    if isinstance(duplicate_payload_rate, bool) or not 0 <= duplicate_payload_rate < 1:
        raise ValueError("duplicate_payload_rate must be >= 0 and < 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    raw_payload_bytes = expected_capture_count * average_payload_bytes
    deduplicated_payload_bytes = int(raw_payload_bytes * duplicate_payload_rate)
    unique_payload_bytes = raw_payload_bytes - deduplicated_payload_bytes
    digest_index_row_bytes = 48
    total_index_bytes = expected_capture_count * digest_index_row_bytes
    per_shard_capture_count = math.ceil(expected_capture_count / shard_count)
    per_shard_index_bytes = per_shard_capture_count * digest_index_row_bytes

    return {
        "profile": "warc-revisit-content-addressed-payload-dedupe-plan-v1",
        "source": "application.capture_manifest.capture_payload_dedupe_plan",
        "dedupe_model": "payload_digest_index_plus_warc_revisit_records",
        "expected_capture_count": expected_capture_count,
        "average_payload_bytes": average_payload_bytes,
        "duplicate_payload_rate": duplicate_payload_rate,
        "raw_payload_bytes": raw_payload_bytes,
        "raw_payload_pebibytes": round(raw_payload_bytes / (1024**5), 3),
        "deduplicated_payload_bytes": deduplicated_payload_bytes,
        "deduplicated_payload_pebibytes": round(deduplicated_payload_bytes / (1024**5), 3),
        "unique_payload_bytes": unique_payload_bytes,
        "unique_payload_pebibytes": round(unique_payload_bytes / (1024**5), 3),
        "digest_index": {
            "digest_algorithm": "sha256",
            "row_bytes": digest_index_row_bytes,
            "total_index_bytes": total_index_bytes,
            "total_index_tebibytes": round(total_index_bytes / (1024**4), 3),
            "shard_count": shard_count,
            "per_shard_capture_count": per_shard_capture_count,
            "per_shard_index_bytes": per_shard_index_bytes,
            "per_shard_index_gibibytes": round(per_shard_index_bytes / (1024**3), 3),
            "key_fields": ["payload_digest", "content_length_bucket", "content_type_bucket"],
        },
        "revisit_record_plan": {
            "warc_type": "revisit",
            "payload_persisted": False,
            "reference_fields": ["WARC-Refers-To", "WARC-Refers-To-Target-URI", "WARC-Refers-To-Date"],
            "payload_digest_field": "WARC-Payload-Digest",
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_deduplication_store",
            "not_payload_byte_compare",
            "not_access_control_decision",
            "not_payload_integrity_verification",
        ],
    }


def capture_warc_revisit_savings_plan(
    *,
    expected_capture_count: int = 100_000_000_000,
    average_payload_bytes: int = 65_536,
    duplicate_payload_rate: float = 0.6,
    average_revisit_record_bytes: int = 96,
    shard_count: int = 4096,
) -> dict[str, object]:
    if isinstance(expected_capture_count, bool) or expected_capture_count < 1:
        raise ValueError("expected_capture_count must be >= 1")
    if isinstance(average_payload_bytes, bool) or average_payload_bytes < 1:
        raise ValueError("average_payload_bytes must be >= 1")
    if isinstance(duplicate_payload_rate, bool) or not 0 <= duplicate_payload_rate < 1:
        raise ValueError("duplicate_payload_rate must be >= 0 and < 1")
    if isinstance(average_revisit_record_bytes, bool) or average_revisit_record_bytes < 1:
        raise ValueError("average_revisit_record_bytes must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    revisit_record_count = int(expected_capture_count * duplicate_payload_rate)
    unique_payload_record_count = expected_capture_count - revisit_record_count
    raw_payload_bytes = expected_capture_count * average_payload_bytes
    gross_payload_bytes_saved = revisit_record_count * average_payload_bytes
    revisit_record_bytes = revisit_record_count * average_revisit_record_bytes
    net_payload_bytes_saved = gross_payload_bytes_saved - revisit_record_bytes
    revisit_records_per_shard = math.ceil(revisit_record_count / shard_count)
    revisit_record_bytes_per_shard = revisit_records_per_shard * average_revisit_record_bytes

    return {
        "profile": "warcio-warc-revisit-storage-savings-plan-v1",
        "source": "application.capture_manifest.capture_warc_revisit_savings_plan",
        "savings_model": "identical_payload_digest_revisit_records_replace_duplicate_payload_bytes",
        "expected_capture_count": expected_capture_count,
        "average_payload_bytes": average_payload_bytes,
        "duplicate_payload_rate": duplicate_payload_rate,
        "estimated_revisit_record_count": revisit_record_count,
        "estimated_unique_payload_record_count": unique_payload_record_count,
        "raw_payload_bytes": raw_payload_bytes,
        "raw_payload_pebibytes": round(raw_payload_bytes / (1024**5), 3),
        "gross_payload_bytes_saved": gross_payload_bytes_saved,
        "gross_payload_pebibytes_saved": round(gross_payload_bytes_saved / (1024**5), 3),
        "average_revisit_record_bytes": average_revisit_record_bytes,
        "estimated_revisit_record_bytes": revisit_record_bytes,
        "estimated_revisit_record_tebibytes": round(revisit_record_bytes / (1024**4), 3),
        "net_payload_bytes_saved": net_payload_bytes_saved,
        "net_payload_pebibytes_saved": round(net_payload_bytes_saved / (1024**5), 3),
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "payload_digest_prefix_plus_capture_day",
            "estimated_revisit_records_per_shard": revisit_records_per_shard,
            "estimated_revisit_record_bytes_per_shard": revisit_record_bytes_per_shard,
            "estimated_revisit_record_mibibytes_per_shard": round(revisit_record_bytes_per_shard / (1024**2), 3),
        },
        "revisit_record_shape": {
            "keys": ["payload_digest_prefix", "payload_digest", "capture_timestamp", "capture_kind", "capture_id"],
            "values": ["refers_to_record_id", "refers_to_target_uri_hash", "refers_to_date", "content_length_bucket"],
            "warc_type": "revisit",
            "revisit_profile": WARC_REVISIT_IDENTICAL_PAYLOAD_DIGEST_PROFILE,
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


def capture_archive_proxy_capture_plan(
    *,
    expected_browser_capture_count: int = 1_000_000_000,
    average_network_exchange_count: int = 80,
    average_http_record_bytes: int = 16_384,
    average_proxy_metadata_row_bytes: int = 192,
    warc_segment_target_bytes: int = 1_073_741_824,
    shard_count: int = 4096,
) -> dict[str, object]:
    if isinstance(expected_browser_capture_count, bool) or expected_browser_capture_count < 1:
        raise ValueError("expected_browser_capture_count must be >= 1")
    if isinstance(average_network_exchange_count, bool) or average_network_exchange_count < 1:
        raise ValueError("average_network_exchange_count must be >= 1")
    if isinstance(average_http_record_bytes, bool) or average_http_record_bytes < 1:
        raise ValueError("average_http_record_bytes must be >= 1")
    if isinstance(average_proxy_metadata_row_bytes, bool) or average_proxy_metadata_row_bytes < 1:
        raise ValueError("average_proxy_metadata_row_bytes must be >= 1")
    if isinstance(warc_segment_target_bytes, bool) or warc_segment_target_bytes < 1:
        raise ValueError("warc_segment_target_bytes must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    estimated_proxy_exchange_count = expected_browser_capture_count * average_network_exchange_count
    estimated_warc_payload_bytes = estimated_proxy_exchange_count * average_http_record_bytes
    estimated_proxy_metadata_bytes = estimated_proxy_exchange_count * average_proxy_metadata_row_bytes
    estimated_warc_segment_count = math.ceil(estimated_warc_payload_bytes / warc_segment_target_bytes)
    estimated_exchange_count_per_shard = math.ceil(estimated_proxy_exchange_count / shard_count)
    estimated_metadata_bytes_per_shard = estimated_exchange_count_per_shard * average_proxy_metadata_row_bytes
    estimated_warc_segments_per_shard = math.ceil(estimated_warc_segment_count / shard_count)

    return {
        "profile": "warcprox-inspired-archive-proxy-capture-plan-v1",
        "source": "application.capture_manifest.capture_archive_proxy_capture_plan",
        "capture_model": "browser_driver_network_via_archive_proxy_warc_writer",
        "expected_browser_capture_count": expected_browser_capture_count,
        "average_network_exchange_count": average_network_exchange_count,
        "average_http_record_bytes": average_http_record_bytes,
        "estimated_proxy_exchange_count": estimated_proxy_exchange_count,
        "estimated_warc_payload_bytes": estimated_warc_payload_bytes,
        "estimated_warc_payload_pebibytes": round(estimated_warc_payload_bytes / (1024**5), 3),
        "average_proxy_metadata_row_bytes": average_proxy_metadata_row_bytes,
        "estimated_proxy_metadata_bytes": estimated_proxy_metadata_bytes,
        "estimated_proxy_metadata_tebibytes": round(estimated_proxy_metadata_bytes / (1024**4), 3),
        "warc_segment_target_bytes": warc_segment_target_bytes,
        "estimated_warc_segment_count": estimated_warc_segment_count,
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "capture_day_plus_browser_capture_id_hash",
            "estimated_exchange_count_per_shard": estimated_exchange_count_per_shard,
            "estimated_proxy_metadata_bytes_per_shard": estimated_metadata_bytes_per_shard,
            "estimated_proxy_metadata_gibibytes_per_shard": round(estimated_metadata_bytes_per_shard / (1024**3), 3),
            "estimated_warc_segments_per_shard": estimated_warc_segments_per_shard,
        },
        "archive_proxy_capture_contract": {
            "reference_model": "warcprox_browser_traffic_proxy_warc_writer",
            "browser_driver_boundary": "browser_actions_generate_network_traffic_but_do_not_serialize_warc",
            "proxy_writer_boundary": "archive_proxy_writes_warcinfo_request_response_revisit_records",
            "warc_record_policy": ["warcinfo", "request", "response", "revisit"],
            "digest_policy": "proxy_or_export_recomputes_payload_digest_before_revisit_or_index_commit",
            "resource_graph_policy": "proxy_resource_graph_summary_feeds_replay_dependency_qa",
            "strategy_field": "FrontierStrategyDescriptor.rendering_policy.archive_proxy",
        },
        "proxy_metadata_row_shape": {
            "keys": ["capture_day", "browser_capture_id_hash", "exchange_sequence", "record_type"],
            "values": [
                "warc_segment_locator",
                "payload_digest_prefix",
                "content_length_bucket",
                "content_type_bucket",
                "http_status_bucket",
                "dependency_role_bucket",
            ],
            "raw_url_persisted": False,
            "payload_bytes_persisted_in_metadata": False,
        },
        "migration_requirements": [
            "manual_archive_proxy_capability_flag",
            "attempt_result_archive_proxy_capture_evidence",
            "proxy_writer_profile_and_warc_segment_locator",
            "proxy_resource_graph_summary_for_replay_dependency_qa",
            "payload_digest_index_feed_from_proxy_records",
            "manual_rollout_after_artifact_export_parity_is_verified",
        ],
        "current_runtime_mapping": {
            "archive_proxy": "not_configured",
            "current_warc_source": "persisted_capture_artifacts",
            "current_export_boundary": "export_warc_recomputes_payload_digest_from_artifact_bytes",
            "current_dependency_qa": "manifest_artifact_dependency_index",
        },
        "limitations": [
            "capacity_plan_only",
            "contract_plan_only",
            "not_warcprox_runtime",
            "not_proxy_daemon",
            "not_browser_capture_runtime",
            "not_network_request",
            "not_warc_writer",
            "not_wacz_builder",
            "not_runtime_deduplication_store",
            "not_payload_byte_compare",
            "not_access_control_decision",
            "raw_urls_not_returned",
            "payload_bytes_not_read",
            "artifact_paths_not_returned",
        ],
    }


def capture_payload_fixity_sample_plan(
    *,
    expected_payload_object_count: int = 1_000_000_000,
    daily_sample_rate: float = 0.001,
    rolling_rescan_interval_days: int = 365,
    average_payload_bytes: int = 65_536,
    average_manifest_row_bytes: int = 160,
    shard_count: int = 1024,
) -> dict[str, object]:
    if isinstance(expected_payload_object_count, bool) or expected_payload_object_count < 1:
        raise ValueError("expected_payload_object_count must be >= 1")
    if isinstance(daily_sample_rate, bool) or not 0 <= daily_sample_rate <= 1:
        raise ValueError("daily_sample_rate must be between 0 and 1")
    if isinstance(rolling_rescan_interval_days, bool) or rolling_rescan_interval_days < 1:
        raise ValueError("rolling_rescan_interval_days must be >= 1")
    if isinstance(average_payload_bytes, bool) or average_payload_bytes < 1:
        raise ValueError("average_payload_bytes must be >= 1")
    if isinstance(average_manifest_row_bytes, bool) or average_manifest_row_bytes < 1:
        raise ValueError("average_manifest_row_bytes must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    daily_sample_object_count = int(expected_payload_object_count * daily_sample_rate)
    daily_sample_payload_bytes = daily_sample_object_count * average_payload_bytes
    daily_rolling_rescan_object_count = math.ceil(expected_payload_object_count / rolling_rescan_interval_days)
    daily_rolling_rescan_payload_bytes = daily_rolling_rescan_object_count * average_payload_bytes
    daily_fixity_object_count = daily_sample_object_count + daily_rolling_rescan_object_count
    daily_manifest_bytes = daily_fixity_object_count * average_manifest_row_bytes
    daily_rows_per_shard = math.ceil(daily_fixity_object_count / shard_count)
    daily_manifest_bytes_per_shard = daily_rows_per_shard * average_manifest_row_bytes

    return {
        "profile": "bagit-warcio-inspired-payload-fixity-sample-plan-v1",
        "source": "application.capture_manifest.capture_payload_fixity_sample_plan",
        "fixity_model": "bounded_sampled_payload_reads_plus_compact_digest_manifest",
        "expected_payload_object_count": expected_payload_object_count,
        "daily_sample_rate": daily_sample_rate,
        "rolling_rescan_interval_days": rolling_rescan_interval_days,
        "average_payload_bytes": average_payload_bytes,
        "average_manifest_row_bytes": average_manifest_row_bytes,
        "estimated_daily_sample_object_count": daily_sample_object_count,
        "estimated_daily_sample_payload_bytes": daily_sample_payload_bytes,
        "estimated_daily_sample_payload_tebibytes": round(daily_sample_payload_bytes / (1024**4), 3),
        "estimated_daily_rolling_rescan_object_count": daily_rolling_rescan_object_count,
        "estimated_daily_rolling_rescan_payload_bytes": daily_rolling_rescan_payload_bytes,
        "estimated_daily_rolling_rescan_payload_tebibytes": round(daily_rolling_rescan_payload_bytes / (1024**4), 3),
        "estimated_daily_fixity_object_count": daily_fixity_object_count,
        "estimated_daily_manifest_bytes": daily_manifest_bytes,
        "estimated_daily_manifest_gibibytes": round(daily_manifest_bytes / (1024**3), 3),
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "payload_digest_prefix_plus_capture_day",
            "estimated_daily_rows_per_shard": daily_rows_per_shard,
            "estimated_daily_manifest_bytes_per_shard": daily_manifest_bytes_per_shard,
            "estimated_daily_manifest_mibibytes_per_shard": round(daily_manifest_bytes_per_shard / (1024**2), 3),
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


def capture_preservation_replica_quorum_plan(
    *,
    expected_payload_object_count: int = 1_000_000_000,
    average_payload_bytes: int = 65_536,
    replica_count: int = 4,
    tolerated_unavailable_replicas: int = 1,
    quorum_audit_interval_days: int = 180,
    average_audit_row_bytes: int = 160,
    expected_repair_candidate_rate: float = 0.0001,
    average_repair_queue_row_bytes: int = 128,
    shard_count: int = 1024,
) -> dict[str, object]:
    if isinstance(expected_payload_object_count, bool) or expected_payload_object_count < 1:
        raise ValueError("expected_payload_object_count must be >= 1")
    if isinstance(average_payload_bytes, bool) or average_payload_bytes < 1:
        raise ValueError("average_payload_bytes must be >= 1")
    if isinstance(replica_count, bool) or replica_count < 2:
        raise ValueError("replica_count must be >= 2")
    if (
        isinstance(tolerated_unavailable_replicas, bool)
        or tolerated_unavailable_replicas < 0
        or tolerated_unavailable_replicas >= replica_count
    ):
        raise ValueError("tolerated_unavailable_replicas must be >= 0 and < replica_count")
    if isinstance(quorum_audit_interval_days, bool) or quorum_audit_interval_days < 1:
        raise ValueError("quorum_audit_interval_days must be >= 1")
    if isinstance(average_audit_row_bytes, bool) or average_audit_row_bytes < 1:
        raise ValueError("average_audit_row_bytes must be >= 1")
    if isinstance(expected_repair_candidate_rate, bool) or not 0 <= expected_repair_candidate_rate <= 1:
        raise ValueError("expected_repair_candidate_rate must be between 0 and 1")
    if isinstance(average_repair_queue_row_bytes, bool) or average_repair_queue_row_bytes < 1:
        raise ValueError("average_repair_queue_row_bytes must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    single_replica_payload_bytes = expected_payload_object_count * average_payload_bytes
    replicated_payload_bytes = single_replica_payload_bytes * replica_count
    available_replica_count = replica_count - tolerated_unavailable_replicas
    quorum_replica_count = available_replica_count // 2 + 1
    quorum_margin_replicas = available_replica_count - quorum_replica_count
    daily_audited_object_count = math.ceil(expected_payload_object_count / quorum_audit_interval_days)
    daily_quorum_digest_reads = daily_audited_object_count * available_replica_count
    daily_quorum_payload_read_bytes = daily_quorum_digest_reads * average_payload_bytes
    daily_audit_manifest_bytes = daily_quorum_digest_reads * average_audit_row_bytes
    daily_rows_per_shard = math.ceil(daily_quorum_digest_reads / shard_count)
    expected_daily_repair_candidate_count = math.ceil(daily_quorum_digest_reads * expected_repair_candidate_rate)
    estimated_daily_repair_queue_bytes = expected_daily_repair_candidate_count * average_repair_queue_row_bytes

    return {
        "profile": "lockss-inspired-payload-preservation-replica-quorum-plan-v1",
        "source": "application.capture_manifest.capture_preservation_replica_quorum_plan",
        "preservation_model": "multi_replica_payload_fixity_quorum_with_bounded_repair_queue",
        "expected_payload_object_count": expected_payload_object_count,
        "average_payload_bytes": average_payload_bytes,
        "replica_count": replica_count,
        "tolerated_unavailable_replicas": tolerated_unavailable_replicas,
        "single_replica_payload_bytes": single_replica_payload_bytes,
        "single_replica_payload_pebibytes": round(single_replica_payload_bytes / (1024**5), 3),
        "replicated_payload_bytes": replicated_payload_bytes,
        "replicated_payload_pebibytes": round(replicated_payload_bytes / (1024**5), 3),
        "quorum_policy": {
            "available_replica_count_after_tolerated_unavailable": available_replica_count,
            "quorum_replica_count": quorum_replica_count,
            "quorum_margin_replicas": quorum_margin_replicas,
            "vote_source": "payload_digest_and_size_metadata",
            "minority_mismatch_action": "enqueue_repair_candidate_for_operator_review",
        },
        "quorum_audit": {
            "audit_interval_days": quorum_audit_interval_days,
            "daily_audited_object_count": daily_audited_object_count,
            "daily_quorum_digest_reads": daily_quorum_digest_reads,
            "daily_quorum_payload_read_bytes": daily_quorum_payload_read_bytes,
            "daily_quorum_payload_read_tebibytes": round(daily_quorum_payload_read_bytes / (1024**4), 3),
            "average_audit_row_bytes": average_audit_row_bytes,
            "estimated_daily_audit_manifest_bytes": daily_audit_manifest_bytes,
            "estimated_daily_audit_manifest_gibibytes": round(daily_audit_manifest_bytes / (1024**3), 3),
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
            "expected_repair_candidate_rate": expected_repair_candidate_rate,
            "estimated_daily_repair_candidate_count": expected_daily_repair_candidate_count,
            "average_repair_queue_row_bytes": average_repair_queue_row_bytes,
            "estimated_daily_repair_queue_bytes": estimated_daily_repair_queue_bytes,
            "estimated_daily_repair_queue_mibibytes": round(estimated_daily_repair_queue_bytes / (1024**2), 3),
            "row_shape": {
                "keys": ["repair_day", "payload_digest_prefix", "replica_set_id"],
                "values": ["missing_or_mismatched_replica_count", "source_replica_hint", "repair_status"],
                "raw_url_persisted": False,
                "payload_persisted": False,
            },
        },
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "audit_day_plus_payload_digest_prefix",
            "estimated_daily_audit_rows_per_shard": daily_rows_per_shard,
            "estimated_daily_audit_manifest_bytes_per_shard": daily_rows_per_shard * average_audit_row_bytes,
            "estimated_daily_audit_manifest_mibibytes_per_shard": round(
                (daily_rows_per_shard * average_audit_row_bytes) / (1024**2),
                3,
            ),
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


def capture_preservation_event_log_capacity_plan(
    *,
    expected_preserved_object_count: int = 1_000_000_000,
    average_events_per_object_per_year: float = 12.0,
    retention_years: int = 10,
    average_event_row_bytes: int = 192,
    agent_count: int = 128,
    average_agent_row_bytes: int = 160,
    event_type_count: int = 16,
    average_event_type_row_bytes: int = 96,
    hot_partition_days: int = 30,
    shard_count: int = 1024,
) -> dict[str, object]:
    if isinstance(expected_preserved_object_count, bool) or expected_preserved_object_count < 1:
        raise ValueError("expected_preserved_object_count must be >= 1")
    if (
        isinstance(average_events_per_object_per_year, bool)
        or average_events_per_object_per_year <= 0
        or not math.isfinite(float(average_events_per_object_per_year))
    ):
        raise ValueError("average_events_per_object_per_year must be > 0")
    if isinstance(retention_years, bool) or retention_years < 1:
        raise ValueError("retention_years must be >= 1")
    if isinstance(average_event_row_bytes, bool) or average_event_row_bytes < 1:
        raise ValueError("average_event_row_bytes must be >= 1")
    if isinstance(agent_count, bool) or agent_count < 1:
        raise ValueError("agent_count must be >= 1")
    if isinstance(average_agent_row_bytes, bool) or average_agent_row_bytes < 1:
        raise ValueError("average_agent_row_bytes must be >= 1")
    if isinstance(event_type_count, bool) or event_type_count < 1:
        raise ValueError("event_type_count must be >= 1")
    if isinstance(average_event_type_row_bytes, bool) or average_event_type_row_bytes < 1:
        raise ValueError("average_event_type_row_bytes must be >= 1")
    if isinstance(hot_partition_days, bool) or hot_partition_days < 1:
        raise ValueError("hot_partition_days must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    annual_event_count = math.ceil(expected_preserved_object_count * average_events_per_object_per_year)
    retained_event_count = annual_event_count * retention_years
    annual_event_log_bytes = annual_event_count * average_event_row_bytes
    retained_event_log_bytes = retained_event_count * average_event_row_bytes
    daily_event_count = math.ceil(annual_event_count / 365)
    daily_event_log_bytes = daily_event_count * average_event_row_bytes
    hot_partition_event_count = daily_event_count * hot_partition_days
    hot_partition_bytes = hot_partition_event_count * average_event_row_bytes
    per_shard_retained_event_count = math.ceil(retained_event_count / shard_count)
    per_shard_event_log_bytes = per_shard_retained_event_count * average_event_row_bytes
    agent_registry_bytes = agent_count * average_agent_row_bytes
    event_type_registry_bytes = event_type_count * average_event_type_row_bytes

    return {
        "profile": "premis-archivematica-inspired-preservation-event-log-capacity-plan-v1",
        "source": "application.capture_manifest.capture_preservation_event_log_capacity_plan",
        "event_log_model": "append_only_compact_preservation_event_ledger",
        "expected_preserved_object_count": expected_preserved_object_count,
        "average_events_per_object_per_year": average_events_per_object_per_year,
        "retention_years": retention_years,
        "average_event_row_bytes": average_event_row_bytes,
        "estimated_annual_event_count": annual_event_count,
        "estimated_retained_event_count": retained_event_count,
        "estimated_annual_event_log_bytes": annual_event_log_bytes,
        "estimated_annual_event_log_gibibytes": round(annual_event_log_bytes / (1024**3), 3),
        "estimated_retained_event_log_bytes": retained_event_log_bytes,
        "estimated_retained_event_log_tebibytes": round(retained_event_log_bytes / (1024**4), 3),
        "daily_event_window": {
            "estimated_daily_event_count": daily_event_count,
            "estimated_daily_event_log_bytes": daily_event_log_bytes,
            "estimated_daily_event_log_mibibytes": round(daily_event_log_bytes / (1024**2), 3),
            "hot_partition_days": hot_partition_days,
            "estimated_hot_partition_event_count": hot_partition_event_count,
            "estimated_hot_partition_bytes": hot_partition_bytes,
            "estimated_hot_partition_mibibytes": round(hot_partition_bytes / (1024**2), 3),
        },
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "event_day_plus_object_digest_prefix",
            "sort_key": "event_time_plus_preservation_event_id",
            "estimated_retained_events_per_shard": per_shard_retained_event_count,
            "estimated_event_log_bytes_per_shard": per_shard_event_log_bytes,
            "estimated_event_log_mibibytes_per_shard": round(per_shard_event_log_bytes / (1024**2), 3),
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
            "event_type_count": event_type_count,
            "average_event_type_row_bytes": average_event_type_row_bytes,
            "estimated_event_type_registry_bytes": event_type_registry_bytes,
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
            "agent_count": agent_count,
            "average_agent_row_bytes": average_agent_row_bytes,
            "estimated_agent_registry_bytes": agent_registry_bytes,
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
    row = PreservationEventLog(
        event_key=event_key,
        preservation_event_id=normalized_event_id,
        event_day=event_day,
        event_type=normalized_event_type,
        event_outcome=normalized_event_outcome,
        event_detail_bucket=normalized_event_detail_bucket,
        object_identifier_hash=object_identifier_hash,
        object_identifier_hash_prefix=object_identifier_hash[:16],
        object_digest_prefix=object_digest_prefix,
        payload_digest_prefix=payload_digest_prefix,
        object_size_bucket=object_size_bucket,
        linking_agent_identifier_hash_prefix=agent_hash_prefix,
        linking_object_identifier_hash_prefix=linking_object_hash_prefix,
        related_capture_kind=normalized_related_capture_kind,
        related_capture_id=normalized_related_capture_id,
        artifact_kind=normalized_artifact_kind,
        artifact_id=normalized_artifact_id,
        event_json=event_json,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {
        "profile": "premis-inspired-compact-preservation-event-log-write-v1",
        "source": "preservation_event_log",
        "event_log_id": getattr(row, "id", None),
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
        "event_log_policy": {
            "append_only": True,
            "object_identifier_stored_as_hash": True,
            "agent_identifier_stored_as_hash": agent_hash_prefix is not None,
            "raw_url_persisted": False,
            "raw_object_identifier_persisted": False,
            "payload_bytes_persisted": False,
            "artifact_path_persisted": False,
            "raw_event_detail_persisted": False,
        },
        "limitations": [
            "compact_preservation_event_writer",
            "single_event_append_only",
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


def capture_pending_response_body_storage_plan(
    *,
    expected_pending_response_count: int = 10_000_000_000,
    average_body_bytes: int = 131_072,
    text_body_rate: float = 0.75,
    text_compression_ratio: float = 0.25,
    binary_compression_ratio: float = 0.95,
    shard_count: int = 1024,
) -> dict[str, object]:
    if isinstance(expected_pending_response_count, bool) or expected_pending_response_count < 1:
        raise ValueError("expected_pending_response_count must be >= 1")
    if isinstance(average_body_bytes, bool) or average_body_bytes < 1:
        raise ValueError("average_body_bytes must be >= 1")
    if isinstance(text_body_rate, bool) or not 0 <= text_body_rate <= 1:
        raise ValueError("text_body_rate must be between 0 and 1")
    if isinstance(text_compression_ratio, bool) or not 0 < text_compression_ratio <= 1:
        raise ValueError("text_compression_ratio must be > 0 and <= 1")
    if isinstance(binary_compression_ratio, bool) or not 0 < binary_compression_ratio <= 1:
        raise ValueError("binary_compression_ratio must be > 0 and <= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    raw_body_bytes = expected_pending_response_count * average_body_bytes
    text_body_bytes = int(raw_body_bytes * text_body_rate)
    binary_body_bytes = raw_body_bytes - text_body_bytes
    compressed_text_body_bytes = int(text_body_bytes * text_compression_ratio)
    compressed_binary_body_bytes = int(binary_body_bytes * binary_compression_ratio)
    estimated_compressed_body_bytes = compressed_text_body_bytes + compressed_binary_body_bytes
    estimated_body_storage_bytes_saved = raw_body_bytes - estimated_compressed_body_bytes
    per_shard_pending_response_count = math.ceil(expected_pending_response_count / shard_count)
    per_shard_compressed_body_bytes = math.ceil(estimated_compressed_body_bytes / shard_count)

    return {
        "profile": "pending-network-response-compressed-body-storage-plan-v1",
        "source": "application.capture_manifest.capture_pending_response_body_storage_plan",
        "storage_model": "metadata_row_plus_compressed_external_body_object",
        "expected_pending_response_count": expected_pending_response_count,
        "average_body_bytes": average_body_bytes,
        "raw_body_bytes": raw_body_bytes,
        "raw_body_pebibytes": round(raw_body_bytes / (1024**5), 3),
        "text_body_rate": text_body_rate,
        "text_body_bytes": text_body_bytes,
        "binary_body_bytes": binary_body_bytes,
        "estimated_compressed_body_bytes": estimated_compressed_body_bytes,
        "estimated_compressed_body_pebibytes": round(estimated_compressed_body_bytes / (1024**5), 3),
        "estimated_body_storage_bytes_saved": estimated_body_storage_bytes_saved,
        "estimated_body_storage_pebibytes_saved": round(estimated_body_storage_bytes_saved / (1024**5), 3),
        "estimated_postgres_wal_bytes_avoided": raw_body_bytes,
        "compression_policy": {
            "text_algorithm_candidates": ["brotli", "zstd", "gzip"],
            "binary_algorithm_candidates": ["zstd", "gzip"],
            "text_compression_ratio": text_compression_ratio,
            "binary_compression_ratio": binary_compression_ratio,
            "content_type_routing": [
                "text/html",
                "text/css",
                "application/javascript",
                "application/json",
                "application/xml",
            ],
        },
        "metadata_row": {
            "body_bytes_in_postgres": False,
            "stores_body_storage_key": True,
            "stores_body_digest": True,
            "stores_compression_codec": True,
            "stores_uncompressed_size": True,
            "stores_compressed_size": True,
        },
        "sharding": {
            "shard_count": shard_count,
            "per_shard_pending_response_count": per_shard_pending_response_count,
            "per_shard_compressed_body_bytes": per_shard_compressed_body_bytes,
            "object_key_shape": "pending-network-responses/{shard_id}/{sha256_prefix}/{sha256}.{codec}",
        },
        "limitations": [
            "capacity_plan_only",
            "external_brotli_zstd_gzip_body_object_runtime",
            "gzip_fallback_when_optional_codecs_unavailable",
            "inline_gzip_envelope_backward_compatible",
            "external_body_metadata_columns_prepared",
            "not_payload_integrity_verification",
        ],
    }


def capture_zstd_dictionary_training_plan(
    *,
    expected_compressed_object_count: int = 10_000_000_000,
    average_compressed_body_bytes: int = 32_768,
    dictionary_segment_count: int = 4096,
    samples_per_dictionary: int = 10_000,
    average_sample_bytes: int = 8_192,
    target_dictionary_bytes: int = 131_072,
    dictionary_rotation_days: int = 30,
    mapping_row_bytes: int = 96,
    expected_dictionary_compression_savings_rate: float = 0.12,
    shard_count: int = 1024,
) -> dict[str, object]:
    if isinstance(expected_compressed_object_count, bool) or expected_compressed_object_count < 1:
        raise ValueError("expected_compressed_object_count must be >= 1")
    if isinstance(average_compressed_body_bytes, bool) or average_compressed_body_bytes < 1:
        raise ValueError("average_compressed_body_bytes must be >= 1")
    if isinstance(dictionary_segment_count, bool) or dictionary_segment_count < 1:
        raise ValueError("dictionary_segment_count must be >= 1")
    if isinstance(samples_per_dictionary, bool) or samples_per_dictionary < 1:
        raise ValueError("samples_per_dictionary must be >= 1")
    if isinstance(average_sample_bytes, bool) or average_sample_bytes < 1:
        raise ValueError("average_sample_bytes must be >= 1")
    if isinstance(target_dictionary_bytes, bool) or target_dictionary_bytes < 1:
        raise ValueError("target_dictionary_bytes must be >= 1")
    if isinstance(dictionary_rotation_days, bool) or dictionary_rotation_days < 1:
        raise ValueError("dictionary_rotation_days must be >= 1")
    if isinstance(mapping_row_bytes, bool) or mapping_row_bytes < 1:
        raise ValueError("mapping_row_bytes must be >= 1")
    if (
        isinstance(expected_dictionary_compression_savings_rate, bool)
        or not 0 <= expected_dictionary_compression_savings_rate < 1
    ):
        raise ValueError("expected_dictionary_compression_savings_rate must be >= 0 and < 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    baseline_compressed_body_bytes = expected_compressed_object_count * average_compressed_body_bytes
    dictionary_compressed_body_bytes = int(
        baseline_compressed_body_bytes * (1 - expected_dictionary_compression_savings_rate)
    )
    incremental_body_bytes_saved = baseline_compressed_body_bytes - dictionary_compressed_body_bytes
    training_sample_bytes_per_dictionary = samples_per_dictionary * average_sample_bytes
    estimated_training_sample_bytes = dictionary_segment_count * training_sample_bytes_per_dictionary
    estimated_dictionary_artifact_bytes = dictionary_segment_count * target_dictionary_bytes
    estimated_mapping_index_bytes = expected_compressed_object_count * mapping_row_bytes
    estimated_net_storage_bytes_saved = (
        incremental_body_bytes_saved - estimated_dictionary_artifact_bytes - estimated_mapping_index_bytes
    )
    objects_per_dictionary = math.ceil(expected_compressed_object_count / dictionary_segment_count)
    dictionaries_per_shard = math.ceil(dictionary_segment_count / shard_count)
    mapping_rows_per_shard = math.ceil(expected_compressed_object_count / shard_count)
    mapping_index_bytes_per_shard = mapping_rows_per_shard * mapping_row_bytes

    return {
        "profile": "zstd-dictionary-training-capacity-plan-v1",
        "source": "application.capture_manifest.capture_zstd_dictionary_training_plan",
        "compression_model": "zstd_external_body_object_plus_segment_dictionary_registry",
        "expected_compressed_object_count": expected_compressed_object_count,
        "average_compressed_body_bytes": average_compressed_body_bytes,
        "baseline_compressed_body_bytes": baseline_compressed_body_bytes,
        "baseline_compressed_body_pebibytes": round(baseline_compressed_body_bytes / (1024**5), 3),
        "expected_dictionary_compression_savings_rate": expected_dictionary_compression_savings_rate,
        "estimated_dictionary_compressed_body_bytes": dictionary_compressed_body_bytes,
        "estimated_dictionary_compressed_body_pebibytes": round(dictionary_compressed_body_bytes / (1024**5), 3),
        "estimated_incremental_body_bytes_saved": incremental_body_bytes_saved,
        "estimated_incremental_body_pebibytes_saved": round(incremental_body_bytes_saved / (1024**5), 3),
        "estimated_net_storage_bytes_saved": estimated_net_storage_bytes_saved,
        "estimated_net_storage_pebibytes_saved": round(estimated_net_storage_bytes_saved / (1024**5), 3),
        "dictionary_training": {
            "trainer": "zstd_train_from_representative_samples",
            "dictionary_segment_count": dictionary_segment_count,
            "segment_key_fields": [
                "content_type_bucket",
                "site_or_host_hash_prefix",
                "topic_or_crawl_profile",
                "capture_month",
            ],
            "samples_per_dictionary": samples_per_dictionary,
            "average_sample_bytes": average_sample_bytes,
            "training_sample_bytes_per_dictionary": training_sample_bytes_per_dictionary,
            "estimated_training_sample_bytes": estimated_training_sample_bytes,
            "estimated_training_sample_tebibytes": round(estimated_training_sample_bytes / (1024**4), 3),
            "sample_selection": "bounded_digest_index_or_pending_body_metadata_sample_before_payload_read_job",
        },
        "dictionary_artifacts": {
            "artifact_count": dictionary_segment_count,
            "target_dictionary_bytes": target_dictionary_bytes,
            "estimated_dictionary_artifact_bytes": estimated_dictionary_artifact_bytes,
            "estimated_dictionary_artifact_gibibytes": round(estimated_dictionary_artifact_bytes / (1024**3), 3),
            "artifact_key_shape": "zstd-dictionaries/{segment_id}/{rotation_epoch}/{dictionary_digest}.dict",
            "stores_dictionary_digest": True,
            "stores_training_corpus_digest": True,
        },
        "dictionary_mapping_index": {
            "row_count": expected_compressed_object_count,
            "row_bytes": mapping_row_bytes,
            "estimated_mapping_index_bytes": estimated_mapping_index_bytes,
            "estimated_mapping_index_tebibytes": round(estimated_mapping_index_bytes / (1024**4), 3),
            "objects_per_dictionary": objects_per_dictionary,
            "row_shape": [
                "body_digest_prefix",
                "content_type_bucket",
                "segment_id",
                "dictionary_digest",
                "dictionary_version",
                "rotation_epoch",
                "codec_level",
            ],
            "raw_url_persisted": False,
            "payload_persisted": False,
            "artifact_path_persisted": False,
        },
        "rotation_policy": {
            "dictionary_rotation_days": dictionary_rotation_days,
            "activation_gate": "operator_reviewed_benchmark_before_runtime_use",
            "fallback": "compress_without_dictionary_or_existing_zstd_body_object_policy",
            "reader_requirement": "dictionary_digest_must_match_body_metadata_before_decompression",
        },
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "dictionary_segment_hash_prefix",
            "dictionaries_per_shard": dictionaries_per_shard,
            "mapping_rows_per_shard": mapping_rows_per_shard,
            "mapping_index_bytes_per_shard": mapping_index_bytes_per_shard,
            "mapping_index_mibibytes_per_shard": round(mapping_index_bytes_per_shard / (1024**2), 3),
        },
        "limitations": [
            "capacity_plan_only",
            "not_dictionary_trainer",
            "not_runtime_compressor",
            "not_warc_writer",
            "not_wacz_builder",
            "not_payload_recompression_job",
            "not_access_control_decision",
            "raw_urls_not_returned",
            "payload_bytes_not_read",
            "artifact_paths_not_returned",
        ],
    }


def capture_payload_chunk_dedupe_capacity_plan(
    *,
    expected_payload_object_count: int = 100_000_000_000,
    average_payload_bytes: int = 65_536,
    revisit_skip_rate: float = 0.70,
    average_chunk_bytes: int = 524_288,
    chunk_dedup_ratio: float = 0.30,
    pack_file_bytes: int = 16_777_216,
    pack_header_bytes: int = 4_096,
    chunk_index_row_bytes: int = 96,
    shard_count: int = 1024,
) -> dict[str, object]:
    """Restic-inspired content-defined chunk dedupe capacity plan.

    Estimates the additional payload byte savings that would be possible if
    response bodies surviving WARC-revisit (per-response) deduplication were
    further chunked with content-defined chunking (CDC, Rabin fingerprint),
    deduplicated at chunk granularity, and packed into ~16 MiB pack files
    before writing to an object store.

    This is a metadata-only capacity profile. It does not chunk anything,
    does not run Rabin fingerprinting, does not write pack files, does not
    replace WARC writing, and does not modify any artifact storage path.
    """
    if isinstance(expected_payload_object_count, bool) or expected_payload_object_count < 1:
        raise ValueError("expected_payload_object_count must be >= 1")
    if isinstance(average_payload_bytes, bool) or average_payload_bytes < 1:
        raise ValueError("average_payload_bytes must be >= 1")
    if isinstance(revisit_skip_rate, bool) or not 0 <= revisit_skip_rate < 1:
        raise ValueError("revisit_skip_rate must be >= 0 and < 1")
    if isinstance(average_chunk_bytes, bool) or average_chunk_bytes < 1:
        raise ValueError("average_chunk_bytes must be >= 1")
    if isinstance(chunk_dedup_ratio, bool) or not 0 <= chunk_dedup_ratio < 1:
        raise ValueError("chunk_dedup_ratio must be >= 0 and < 1")
    if isinstance(pack_file_bytes, bool) or pack_file_bytes < 1:
        raise ValueError("pack_file_bytes must be >= 1")
    if isinstance(pack_header_bytes, bool) or pack_header_bytes < 0:
        raise ValueError("pack_header_bytes must be >= 0")
    if isinstance(chunk_index_row_bytes, bool) or chunk_index_row_bytes < 1:
        raise ValueError("chunk_index_row_bytes must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    baseline_payload_bytes = expected_payload_object_count * average_payload_bytes
    revisit_skipped_bytes = int(baseline_payload_bytes * revisit_skip_rate)
    post_revisit_payload_bytes = baseline_payload_bytes - revisit_skipped_bytes
    post_revisit_object_count = int(expected_payload_object_count * (1 - revisit_skip_rate))

    chunk_count = math.ceil(post_revisit_payload_bytes / average_chunk_bytes)
    distinct_chunk_count = math.ceil(chunk_count * (1 - chunk_dedup_ratio))
    chunk_dedupe_bytes_saved = int(post_revisit_payload_bytes * chunk_dedup_ratio)
    stored_chunk_bytes = post_revisit_payload_bytes - chunk_dedupe_bytes_saved

    chunk_index_bytes = distinct_chunk_count * chunk_index_row_bytes

    pack_file_count = math.ceil(stored_chunk_bytes / pack_file_bytes) if stored_chunk_bytes > 0 else 0
    pack_header_overhead_bytes = pack_file_count * pack_header_bytes

    estimated_net_storage_bytes_saved = (
        chunk_dedupe_bytes_saved - chunk_index_bytes - pack_header_overhead_bytes
    )

    chunks_per_shard = math.ceil(distinct_chunk_count / shard_count)
    chunk_index_bytes_per_shard = chunks_per_shard * chunk_index_row_bytes
    pack_files_per_shard = math.ceil(pack_file_count / shard_count) if pack_file_count > 0 else 0

    return {
        "profile": "restic-inspired-payload-chunk-dedupe-capacity-plan-v1",
        "source": "application.capture_manifest.capture_payload_chunk_dedupe_capacity_plan",
        "dedup_model": "content_defined_chunking_above_per_response_revisit_dedupe",
        "expected_payload_object_count": expected_payload_object_count,
        "average_payload_bytes": average_payload_bytes,
        "revisit_skip_rate": revisit_skip_rate,
        "baseline_payload_bytes": baseline_payload_bytes,
        "baseline_payload_pebibytes": round(baseline_payload_bytes / (1024**5), 3),
        "revisit_skipped_bytes": revisit_skipped_bytes,
        "revisit_skipped_pebibytes": round(revisit_skipped_bytes / (1024**5), 3),
        "post_revisit_payload_bytes": post_revisit_payload_bytes,
        "post_revisit_payload_pebibytes": round(post_revisit_payload_bytes / (1024**5), 3),
        "post_revisit_object_count": post_revisit_object_count,
        "chunk_layer": {
            "chunker": "content_defined_chunking_rabin_fingerprint",
            "average_chunk_bytes": average_chunk_bytes,
            "chunk_count": chunk_count,
            "chunk_dedup_ratio": chunk_dedup_ratio,
            "distinct_chunk_count": distinct_chunk_count,
            "estimated_chunk_dedupe_bytes_saved": chunk_dedupe_bytes_saved,
            "estimated_chunk_dedupe_pebibytes_saved": round(chunk_dedupe_bytes_saved / (1024**5), 3),
            "stored_chunk_bytes": stored_chunk_bytes,
            "stored_chunk_pebibytes": round(stored_chunk_bytes / (1024**5), 3),
            "chunk_id_algorithm": "sha256_content_addressed",
        },
        "chunk_index": {
            "row_count": distinct_chunk_count,
            "row_bytes": chunk_index_row_bytes,
            "estimated_chunk_index_bytes": chunk_index_bytes,
            "estimated_chunk_index_tebibytes": round(chunk_index_bytes / (1024**4), 3),
            "row_shape": [
                "chunk_digest_prefix",
                "content_length",
                "pack_file_id",
                "pack_offset",
                "pack_length",
                "codec_level",
            ],
            "raw_url_persisted": False,
            "payload_persisted": False,
            "artifact_path_persisted": False,
        },
        "pack_files": {
            "pack_file_bytes": pack_file_bytes,
            "pack_header_bytes": pack_header_bytes,
            "pack_file_count": pack_file_count,
            "estimated_pack_header_overhead_bytes": pack_header_overhead_bytes,
            "estimated_pack_header_overhead_gibibytes": round(pack_header_overhead_bytes / (1024**3), 3),
            "object_store_put_unit": "pack_file_not_individual_chunk",
        },
        "estimated_net_storage_bytes_saved": estimated_net_storage_bytes_saved,
        "estimated_net_storage_pebibytes_saved": round(estimated_net_storage_bytes_saved / (1024**5), 3),
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "chunk_digest_hash_prefix",
            "chunks_per_shard": chunks_per_shard,
            "chunk_index_bytes_per_shard": chunk_index_bytes_per_shard,
            "chunk_index_mibibytes_per_shard": round(chunk_index_bytes_per_shard / (1024**2), 3),
            "pack_files_per_shard": pack_files_per_shard,
        },
        "complement_with": {
            "warc_revisit_records": "per_response_payload_digest_dedupe_runs_first",
            "zstd_dictionary": "applied_per_chunk_or_per_pack_after_chunk_dedupe",
            "object_store_backend": "pack_file_is_the_actual_put_unit_for_s3_seaweedfs_ozone",
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_chunker",
            "not_rabin_fingerprint_runtime",
            "not_warc_writer",
            "not_wacz_builder",
            "not_payload_recompression_job",
            "not_pack_file_writer",
            "not_chunk_index_writer",
            "not_access_control_decision",
            "raw_urls_not_returned",
            "payload_bytes_not_read",
            "artifact_paths_not_returned",
            "not_replacement_for_warc_revisit_records",
            "not_replacement_for_payload_digest_index",
        ],
    }


def capture_tier_readiness_plan(
    *,
    expected_capture_count: int = 100_000_000_000,
    tier_b_bytes_per_capture: int = 8_192,
    tier_a_bytes_per_capture_addition: int = 32_768,
    tier_l_bytes_per_capture_addition: int = 524_288,
    tier_a_promotion_rate: float = 0.02,
    tier_l_promotion_rate: float = 0.001,
    shard_count: int = 1024,
) -> dict[str, object]:
    """ClueWeb22-inspired additive tier readiness capacity plan.

    Estimates the per-tier storage cost of an additive B/A/L tier model
    (default tier-B metadata + readable text + link summary; tier-A adds
    DOM + structured fields + link graph row; tier-L adds screenshot +
    render visual feature) at a given expected_capture_count, and the
    storage that is saved by NOT promoting every capture to tier-L.

    This is a metadata-only capacity profile. It does not promote any
    capture to a higher tier, does not render any screenshot, does not
    extract any DOM, does not build any link graph, does not modify any
    capture manifest or artifact storage path.
    """
    if isinstance(expected_capture_count, bool) or expected_capture_count < 1:
        raise ValueError("expected_capture_count must be >= 1")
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
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    tier_b_count = expected_capture_count
    tier_a_count = int(expected_capture_count * tier_a_promotion_rate)
    tier_l_count = int(expected_capture_count * tier_l_promotion_rate)

    tier_b_total_bytes = tier_b_count * tier_b_bytes_per_capture
    tier_a_total_bytes = tier_a_count * tier_a_bytes_per_capture_addition
    tier_l_total_bytes = tier_l_count * tier_l_bytes_per_capture_addition
    total_storage_bytes = tier_b_total_bytes + tier_a_total_bytes + tier_l_total_bytes

    baseline_uniform_tier_l_bytes_per_capture = (
        tier_b_bytes_per_capture + tier_a_bytes_per_capture_addition + tier_l_bytes_per_capture_addition
    )
    baseline_uniform_tier_l_total_bytes = expected_capture_count * baseline_uniform_tier_l_bytes_per_capture
    estimated_storage_bytes_saved = baseline_uniform_tier_l_total_bytes - total_storage_bytes

    tier_b_bytes_per_shard = math.ceil(tier_b_total_bytes / shard_count)
    tier_a_bytes_per_shard = math.ceil(tier_a_total_bytes / shard_count)
    tier_l_bytes_per_shard = math.ceil(tier_l_total_bytes / shard_count)

    return {
        "profile": "clueweb22-inspired-capture-tier-readiness-plan-v1",
        "source": "application.capture_manifest.capture_tier_readiness_plan",
        "tier_model": "additive_tier_b_a_l_evidence_per_capture",
        "expected_capture_count": expected_capture_count,
        "tier_b": {
            "tier_label": "metadata_plus_readable_text_plus_link_summary",
            "default_on": True,
            "bytes_per_capture": tier_b_bytes_per_capture,
            "expected_count": tier_b_count,
            "total_bytes": tier_b_total_bytes,
            "total_pebibytes": round(tier_b_total_bytes / (1024**5), 3),
            "evidence_kinds": [
                "capture_row_metadata",
                "readable_text_extraction_preview",
                "structured_link_summary",
                "topic_link_observations_row_count",
            ],
        },
        "tier_a": {
            "tier_label": "additive_dom_plus_structured_fields_plus_link_graph_row",
            "promotion_rate": tier_a_promotion_rate,
            "bytes_per_capture_addition": tier_a_bytes_per_capture_addition,
            "expected_count": tier_a_count,
            "total_bytes": tier_a_total_bytes,
            "total_pebibytes": round(tier_a_total_bytes / (1024**5), 3),
            "evidence_kinds": [
                "structured_field_extraction_row",
                "dom_region_or_render_interpretation_summary",
                "topic_link_edges_row",
            ],
            "promotion_gate": "frontier_topic_hit_or_route_package_request_or_generated_script_request",
        },
        "tier_l": {
            "tier_label": "additive_screenshot_plus_render_visual_feature",
            "promotion_rate": tier_l_promotion_rate,
            "bytes_per_capture_addition": tier_l_bytes_per_capture_addition,
            "expected_count": tier_l_count,
            "total_bytes": tier_l_total_bytes,
            "total_pebibytes": round(tier_l_total_bytes / (1024**5), 3),
            "evidence_kinds": [
                "page_screenshot_artifact",
                "render_visual_feature_or_dense_embedding",
                "model_annotated_capture_summary",
            ],
            "promotion_gate": "high_topic_hit_and_host_budget_allows_and_runtime_capability_grants_render",
        },
        "total_storage_bytes": total_storage_bytes,
        "total_storage_pebibytes": round(total_storage_bytes / (1024**5), 3),
        "baseline_uniform_tier_l_total_bytes": baseline_uniform_tier_l_total_bytes,
        "baseline_uniform_tier_l_total_pebibytes": round(baseline_uniform_tier_l_total_bytes / (1024**5), 3),
        "estimated_storage_bytes_saved": estimated_storage_bytes_saved,
        "estimated_storage_pebibytes_saved": round(estimated_storage_bytes_saved / (1024**5), 3),
        "tier_promotion_policy": {
            "additive": "higher_tier_never_replaces_lower_tier_evidence",
            "warc_raw_response_anchor": "tier_b_does_not_remove_warc_raw_response_evidence",
            "dynamic_promotion_signals": [
                "frontier_topic_hit_score_bucket",
                "host_budget_allows_additional_render",
                "route_package_or_generated_script_requests_dom_or_screenshot",
                "runtime_capability_policy_grants_browser_render",
            ],
            "demotion_policy": "no_runtime_tier_demotion_without_capture_manifest_governance",
        },
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "capture_day_plus_capture_id_hash",
            "tier_b_bytes_per_shard": tier_b_bytes_per_shard,
            "tier_a_bytes_per_shard": tier_a_bytes_per_shard,
            "tier_l_bytes_per_shard": tier_l_bytes_per_shard,
            "tier_l_gibibytes_per_shard": round(tier_l_bytes_per_shard / (1024**3), 3),
        },
        "complement_with": {
            "warc_revisit_records": "tier_b_count_falls_when_revisit_dedupe_marks_revisit_records",
            "payload_chunk_dedupe": "applied_to_response_bodies_before_tier_evidence_promotion",
            "extraction_schema": "tier_a_structured_field_rows_carry_typed_extraction_schema_lineage",
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_tier_promotion",
            "not_screenshot_renderer",
            "not_dom_extractor",
            "not_link_graph_builder",
            "not_capture_manifest_writer",
            "not_replacement_for_capture_manifest",
            "not_warc_writer",
            "not_wacz_builder",
            "not_access_control_decision",
            "raw_urls_not_returned",
            "payload_bytes_not_read",
            "artifact_paths_not_returned",
        ],
    }


def capture_derived_corpus_capacity_plan(
    *,
    expected_capture_count: int = 100_000_000_000,
    wat_bytes_per_capture: int = 8_192,
    wet_bytes_per_capture: int = 4_096,
    derived_corpus_coverage_rate: float = 0.05,
    derived_corpus_index_row_bytes: int = 64,
    regeneration_compute_bytes_per_capture: int = 65_536,
    expected_on_demand_regeneration_rate: float = 0.01,
    shard_count: int = 1024,
) -> dict[str, object]:
    """Common Crawl-inspired WAT/WET-style derived corpus capacity plan.

    Estimates the storage cost of two Common-Crawl-style derived corpus
    layers (WAT = HTTP metadata + outlinks per capture, WET = clean
    text per capture) when generated selectively for a fraction of
    captures, plus the on-demand regeneration compute when an external
    consumer asks for WAT/WET on a capture that was not pre-derived.

    This is a metadata-only capacity profile. It does not generate WAT
    or WET, does not read WARC bytes, does not modify the capture
    manifest or artifact storage path. Raw WARC remains the anchor
    evidence; WAT/WET are always regeneratable derivatives.
    """
    if isinstance(expected_capture_count, bool) or expected_capture_count < 1:
        raise ValueError("expected_capture_count must be >= 1")
    if isinstance(wat_bytes_per_capture, bool) or wat_bytes_per_capture < 1:
        raise ValueError("wat_bytes_per_capture must be >= 1")
    if isinstance(wet_bytes_per_capture, bool) or wet_bytes_per_capture < 1:
        raise ValueError("wet_bytes_per_capture must be >= 1")
    if isinstance(derived_corpus_coverage_rate, bool) or not 0 <= derived_corpus_coverage_rate <= 1:
        raise ValueError("derived_corpus_coverage_rate must be >= 0 and <= 1")
    if isinstance(derived_corpus_index_row_bytes, bool) or derived_corpus_index_row_bytes < 1:
        raise ValueError("derived_corpus_index_row_bytes must be >= 1")
    if isinstance(regeneration_compute_bytes_per_capture, bool) or regeneration_compute_bytes_per_capture < 1:
        raise ValueError("regeneration_compute_bytes_per_capture must be >= 1")
    if isinstance(expected_on_demand_regeneration_rate, bool) or not 0 <= expected_on_demand_regeneration_rate <= 1:
        raise ValueError("expected_on_demand_regeneration_rate must be >= 0 and <= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    baseline_wat_total_bytes = expected_capture_count * wat_bytes_per_capture
    baseline_wet_total_bytes = expected_capture_count * wet_bytes_per_capture
    baseline_total_bytes = baseline_wat_total_bytes + baseline_wet_total_bytes

    selective_capture_count = int(expected_capture_count * derived_corpus_coverage_rate)
    selective_wat_total_bytes = selective_capture_count * wat_bytes_per_capture
    selective_wet_total_bytes = selective_capture_count * wet_bytes_per_capture
    derived_corpus_index_total_bytes = selective_capture_count * derived_corpus_index_row_bytes
    selective_total_bytes = selective_wat_total_bytes + selective_wet_total_bytes + derived_corpus_index_total_bytes

    estimated_storage_bytes_saved = baseline_total_bytes - selective_total_bytes
    savings_rate = round(estimated_storage_bytes_saved / baseline_total_bytes, 3) if baseline_total_bytes else 0.0

    on_demand_regen_capture_count = int(expected_capture_count * expected_on_demand_regeneration_rate)
    on_demand_regen_compute_bytes = on_demand_regen_capture_count * regeneration_compute_bytes_per_capture

    selective_bytes_per_shard = math.ceil(selective_total_bytes / shard_count)
    derived_corpus_index_bytes_per_shard = math.ceil(derived_corpus_index_total_bytes / shard_count)

    return {
        "profile": "common-crawl-inspired-capture-derived-corpus-capacity-plan-v1",
        "source": "application.capture_manifest.capture_derived_corpus_capacity_plan",
        "derived_corpus_model": (
            "selective_wat_wet_derived_layer_above_raw_warc_with_on_demand_regeneration"
        ),
        "external_references": [
            "common_crawl_warc_wat_wet_layered_corpus",
            "warcio_warc_record_iteration",
            "trafilatura_main_text_extraction",
        ],
        "expected_capture_count": expected_capture_count,
        "baseline_uniform_full_coverage": {
            "wat_bytes_per_capture": wat_bytes_per_capture,
            "wet_bytes_per_capture": wet_bytes_per_capture,
            "wat_total_bytes": baseline_wat_total_bytes,
            "wet_total_bytes": baseline_wet_total_bytes,
            "total_bytes": baseline_total_bytes,
            "total_pebibytes": round(baseline_total_bytes / (1024**5), 3),
        },
        "selective_coverage": {
            "coverage_rate": derived_corpus_coverage_rate,
            "covered_capture_count": selective_capture_count,
            "wat_total_bytes": selective_wat_total_bytes,
            "wet_total_bytes": selective_wet_total_bytes,
            "wat_total_pebibytes": round(selective_wat_total_bytes / (1024**5), 3),
            "wet_total_pebibytes": round(selective_wet_total_bytes / (1024**5), 3),
            "promotion_gate": "tier_a_or_tier_l_capture_or_topic_review_or_search_corpus_request",
        },
        "derived_corpus_index": {
            "row_count": selective_capture_count,
            "row_bytes": derived_corpus_index_row_bytes,
            "total_bytes": derived_corpus_index_total_bytes,
            "total_tebibytes": round(derived_corpus_index_total_bytes / (1024**4), 3),
            "row_shape": [
                "capture_id",
                "wat_artifact_key_prefix",
                "wet_artifact_key_prefix",
                "wat_digest_prefix",
                "wet_digest_prefix",
                "generated_at_day",
                "generator_version",
            ],
            "raw_url_persisted": False,
            "raw_text_persisted": False,
            "artifact_path_persisted": False,
        },
        "on_demand_regeneration": {
            "regeneration_rate": expected_on_demand_regeneration_rate,
            "regeneration_capture_count": on_demand_regen_capture_count,
            "regeneration_compute_bytes_per_capture": regeneration_compute_bytes_per_capture,
            "estimated_compute_bytes": on_demand_regen_compute_bytes,
            "estimated_compute_pebibytes": round(on_demand_regen_compute_bytes / (1024**5), 3),
            "source_evidence": "raw_warc_response_record",
            "trigger": "external_corpus_consumer_request_or_replay_qa_request",
            "no_runtime_regeneration_on_search_request": True,
        },
        "selective_total_bytes": selective_total_bytes,
        "selective_total_pebibytes": round(selective_total_bytes / (1024**5), 3),
        "estimated_storage_bytes_saved": estimated_storage_bytes_saved,
        "estimated_storage_pebibytes_saved": round(estimated_storage_bytes_saved / (1024**5), 3),
        "estimated_savings_rate_vs_baseline": savings_rate,
        "derived_corpus_contract": {
            "raw_warc_remains_primary_anchor_evidence": True,
            "wat_wet_are_regeneratable_derivatives": True,
            "wat_wet_never_replace_raw_warc": True,
            "deleting_wat_wet_is_not_a_capture_lifecycle_event": True,
            "selective_coverage_governed_by_tier_readiness_or_corpus_request": True,
        },
        "complement_with": {
            "tier_readiness_plan": (
                "selective_wat_wet_coverage_aligns_with_tier_a_or_tier_l_promotion_gates"
            ),
            "warc_revisit_records": (
                "revisit_records_avoid_recomputing_wat_wet_for_identical_payload_revisits"
            ),
            "payload_chunk_dedupe_capacity_plan": (
                "chunk_dedupe_applies_to_raw_warc_payload_not_to_wat_wet_text_layer"
            ),
            "saved_information_yield_plan": (
                "ai_extracted_typed_fields_are_a_separate_layer_from_wat_wet_generic_corpus"
            ),
        },
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "capture_day_plus_capture_id_hash",
            "selective_bytes_per_shard": selective_bytes_per_shard,
            "selective_gibibytes_per_shard": round(selective_bytes_per_shard / (1024**3), 3),
            "derived_corpus_index_bytes_per_shard": derived_corpus_index_bytes_per_shard,
        },
        "limitations": [
            "capacity_plan_only",
            "contract_plan_only",
            "not_runtime_wat_generator",
            "not_runtime_wet_generator",
            "not_runtime_warc_reader",
            "not_replacement_for_raw_warc",
            "not_replacement_for_readable_text_extraction",
            "not_replacement_for_capture_manifest",
            "not_search_index_writer",
            "not_corpus_export_writer",
            "raw_urls_not_returned",
            "raw_text_not_returned",
            "raw_field_values_not_returned",
            "artifact_paths_not_returned",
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


def capture_retention_compliance_lifecycle_plan(
    *,
    expected_capture_count: int = 100_000_000_000,
    baseline_retention_years: int = 10,
    expected_legal_hold_rate: float = 0.001,
    expected_user_redaction_request_rate: float = 0.001,
    expected_dmca_takedown_rate: float = 0.0005,
    redaction_index_row_bytes: int = 192,
    legal_hold_row_bytes: int = 160,
    retention_decision_log_row_bytes: int = 128,
    shard_count: int = 1024,
) -> dict[str, object]:
    """Capture retention and legal-compliance lifecycle capacity plan.

    Sizes the four compliance subsets that overlap with the
    project's archival commitment at 10^11 captures:

      - baseline_retention: captures preserved for
        baseline_retention_years before any reduction decision.
      - legal_hold: subset of captures placed under legal hold;
        deletion suspended regardless of retention timer.
      - user_redaction: subset under user-initiated redaction
        request (GDPR-style); FIELD-LEVEL redaction in extraction
        layer, not full WARC delete.
      - dmca_takedown: subset under reviewer-approved DMCA notice;
        access blocked; raw WARC retained as evidence under sealed
        access policy.

    This is a metadata-only capacity profile. It does not delete,
    redact, hold, or modify any capture; it does not run any
    reviewer workflow; it does not interact with retention timers
    or legal hold ledgers at runtime.
    """
    if isinstance(expected_capture_count, bool) or expected_capture_count < 1:
        raise ValueError("expected_capture_count must be >= 1")
    if isinstance(baseline_retention_years, bool) or baseline_retention_years < 1:
        raise ValueError("baseline_retention_years must be >= 1")
    for name, value in (
        ("expected_legal_hold_rate", expected_legal_hold_rate),
        ("expected_user_redaction_request_rate", expected_user_redaction_request_rate),
        ("expected_dmca_takedown_rate", expected_dmca_takedown_rate),
    ):
        if isinstance(value, bool) or not 0 <= value <= 1:
            raise ValueError(f"{name} must be >= 0 and <= 1")
    if (
        expected_legal_hold_rate
        + expected_user_redaction_request_rate
        + expected_dmca_takedown_rate
        > 1
    ):
        raise ValueError(
            "expected_legal_hold_rate + expected_user_redaction_request_rate + "
            "expected_dmca_takedown_rate must be <= 1"
        )
    if isinstance(redaction_index_row_bytes, bool) or redaction_index_row_bytes < 1:
        raise ValueError("redaction_index_row_bytes must be >= 1")
    if isinstance(legal_hold_row_bytes, bool) or legal_hold_row_bytes < 1:
        raise ValueError("legal_hold_row_bytes must be >= 1")
    if isinstance(retention_decision_log_row_bytes, bool) or retention_decision_log_row_bytes < 1:
        raise ValueError("retention_decision_log_row_bytes must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    legal_hold_count = int(expected_capture_count * expected_legal_hold_rate)
    user_redaction_count = int(expected_capture_count * expected_user_redaction_request_rate)
    dmca_takedown_count = int(expected_capture_count * expected_dmca_takedown_rate)
    compliance_subset_count = legal_hold_count + user_redaction_count + dmca_takedown_count
    baseline_subset_count = expected_capture_count - compliance_subset_count

    redaction_index_total_bytes = user_redaction_count * redaction_index_row_bytes
    legal_hold_total_bytes = legal_hold_count * legal_hold_row_bytes
    # one decision log row per capture under any compliance action plus periodic baseline review
    retention_decision_log_row_count = compliance_subset_count + (
        expected_capture_count // 100  # ~1% baseline-retention review rate
    )
    retention_decision_log_total_bytes = (
        retention_decision_log_row_count * retention_decision_log_row_bytes
    )

    total_compliance_bytes = (
        redaction_index_total_bytes
        + legal_hold_total_bytes
        + retention_decision_log_total_bytes
    )

    return {
        "profile": "premis-gdpr-dmca-inspired-capture-retention-compliance-lifecycle-plan-v1",
        "source": "application.capture_manifest.capture_retention_compliance_lifecycle_plan",
        "lifecycle_model": (
            "baseline_retention_plus_legal_hold_plus_user_redaction_plus_dmca_takedown_layers"
        ),
        "external_references": [
            "archivematica_premis_rights_metadata",
            "lockss_legal_safekeeping_quorum",
            "s3_object_lock_legal_hold_governance_mode",
            "gdpr_article_17_right_to_erasure",
            "dmca_section_512_takedown_notice",
        ],
        "expected_capture_count": expected_capture_count,
        "baseline_retention_years": baseline_retention_years,
        "subsets": {
            "baseline": {
                "subset_label": "default_archival_retention",
                "count": baseline_subset_count,
                "retention_years": baseline_retention_years,
                "deletion_gate": "automatic_after_retention_years_only_if_no_compliance_subset_membership",
            },
            "legal_hold": {
                "subset_label": "indefinite_legal_hold_overrides_retention_timer",
                "rate": expected_legal_hold_rate,
                "count": legal_hold_count,
                "row_bytes": legal_hold_row_bytes,
                "total_bytes": legal_hold_total_bytes,
                "deletion_gate": "blocked_until_reviewer_releases_legal_hold",
                "row_shape": [
                    "capture_id",
                    "hold_ticket_id",
                    "hold_reason_bucket",
                    "hold_started_day",
                    "hold_review_due_day",
                    "reviewer_id",
                    "policy_version",
                ],
            },
            "user_redaction": {
                "subset_label": "field_level_redaction_per_user_request",
                "rate": expected_user_redaction_request_rate,
                "count": user_redaction_count,
                "row_bytes": redaction_index_row_bytes,
                "total_bytes": redaction_index_total_bytes,
                "redaction_kind": (
                    "field_level_redaction_in_extraction_layer_warc_raw_preserved_under_sealed_access"
                ),
                "row_shape": [
                    "capture_id",
                    "redaction_request_id",
                    "redacted_field_set_digest",
                    "request_reason_bucket",
                    "request_received_day",
                    "fulfilled_day",
                    "reviewer_id",
                    "policy_version",
                ],
            },
            "dmca_takedown": {
                "subset_label": "access_blocked_raw_warc_sealed",
                "rate": expected_dmca_takedown_rate,
                "count": dmca_takedown_count,
                "deletion_gate": "access_blocked_no_destructive_deletion_warc_sealed_for_audit_evidence",
                "row_shape_inherited_from": "legal_hold",
            },
        },
        "retention_decision_log": {
            "row_count": retention_decision_log_row_count,
            "row_bytes": retention_decision_log_row_bytes,
            "total_bytes": retention_decision_log_total_bytes,
            "total_mibibytes": round(retention_decision_log_total_bytes / (1024**2), 3),
            "row_shape": [
                "capture_id",
                "decision_kind",
                "from_subset",
                "to_subset",
                "decision_day",
                "reviewer_id",
                "decision_reason_bucket",
                "policy_version",
            ],
            "raw_url_persisted": False,
            "raw_redacted_field_value_persisted": False,
            "raw_legal_text_persisted": False,
        },
        "compliance_contract": {
            "warc_raw_response_preserved_unless_explicit_legal_destruction_order": True,
            "user_redaction_is_field_level_in_extraction_layer_not_warc_delete": True,
            "dmca_takedown_blocks_access_does_not_destroy_evidence": True,
            "legal_hold_overrides_retention_timer_until_reviewer_release": True,
            "reviewer_required_for_every_compliance_subset_transition": True,
            "every_decision_appended_to_retention_decision_log": True,
            "deletion_of_retention_decision_log_row_is_NOT_supported": True,
            "compliance_subset_membership_is_versioned_via_policy_version": True,
        },
        "complement_with": {
            "preservation_event_log_capacity_plan": (
                "every_compliance_transition_emits_a_premis_event_in_preservation_event_log"
            ),
            "provenance_audit_ledger_plan": (
                "user_redaction_of_ai_extracted_fields_links_back_to_provenance_run_id"
            ),
            "system_storage_envelope_summary": (
                "compliance_subsets_do_not_change_capture_envelope_storage_baseline"
            ),
            "artifact_storage_object_lock_readiness_profile": (
                "legal_hold_subset_should_use_backend_object_lock_when_available"
            ),
        },
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "capture_day_plus_capture_id_hash",
            "compliance_subset_count": compliance_subset_count,
            "baseline_subset_count": baseline_subset_count,
        },
        "total_compliance_bytes": total_compliance_bytes,
        "total_compliance_gibibytes": round(total_compliance_bytes / (1024**3), 3),
        "limitations": [
            "capacity_plan_only",
            "contract_plan_only",
            "not_runtime_retention_executor",
            "not_runtime_legal_hold_writer",
            "not_runtime_redaction_executor",
            "not_runtime_dmca_takedown_executor",
            "not_reviewer_workflow_executor",
            "not_replacement_for_legal_review_process",
            "not_replacement_for_preservation_event_log",
            "not_replacement_for_provenance_audit_ledger",
            "raw_urls_not_returned",
            "raw_redacted_field_values_not_returned",
            "raw_legal_text_not_returned",
            "raw_user_identity_not_returned",
            "artifact_paths_not_returned",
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


def capture_wacz_package_index_plan(
    *,
    expected_capture_count: int = 100_000_000_000,
    average_cdxj_record_bytes: int = 220,
    average_page_record_bytes: int = 160,
    captures_per_warc_file: int = 1_000_000,
    shard_count: int = 1024,
) -> dict[str, object]:
    if isinstance(expected_capture_count, bool) or expected_capture_count < 1:
        raise ValueError("expected_capture_count must be >= 1")
    if isinstance(average_cdxj_record_bytes, bool) or average_cdxj_record_bytes < 1:
        raise ValueError("average_cdxj_record_bytes must be >= 1")
    if isinstance(average_page_record_bytes, bool) or average_page_record_bytes < 1:
        raise ValueError("average_page_record_bytes must be >= 1")
    if isinstance(captures_per_warc_file, bool) or captures_per_warc_file < 1:
        raise ValueError("captures_per_warc_file must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    warc_file_count = math.ceil(expected_capture_count / captures_per_warc_file)
    cdxj_bytes = expected_capture_count * average_cdxj_record_bytes
    pages_bytes = expected_capture_count * average_page_record_bytes
    per_shard_capture_count = math.ceil(expected_capture_count / shard_count)
    per_shard_cdxj_bytes = per_shard_capture_count * average_cdxj_record_bytes

    return {
        "profile": "wacz-multi-capture-package-index-plan-v1",
        "source": "application.capture_manifest.capture_wacz_package_index_plan",
        "package_model": "multi_capture_wacz_archive_plus_cdxj_pages_datapackage",
        "expected_capture_count": expected_capture_count,
        "archive_files": {
            "directory": "archive/",
            "warc_file_count": warc_file_count,
            "captures_per_warc_file": captures_per_warc_file,
            "path_template": "archive/capture-shard-{shard_id}.warc.gz",
        },
        "cdxj_index": {
            "path": "indexes/index.cdxj",
            "average_record_bytes": average_cdxj_record_bytes,
            "estimated_bytes": cdxj_bytes,
            "estimated_tebibytes": round(cdxj_bytes / (1024**4), 3),
            "shard_count": shard_count,
            "per_shard_capture_count": per_shard_capture_count,
            "per_shard_estimated_bytes": per_shard_cdxj_bytes,
            "per_shard_estimated_gibibytes": round(per_shard_cdxj_bytes / (1024**3), 3),
        },
        "pages_manifest": {
            "path": "pages/pages.jsonl",
            "average_record_bytes": average_page_record_bytes,
            "estimated_bytes": pages_bytes,
            "estimated_tebibytes": round(pages_bytes / (1024**4), 3),
        },
        "datapackage_manifest": {
            "path": "datapackage.json",
            "resource_count": warc_file_count + 2,
            "resources": ["archive/*.warc.gz", "indexes/index.cdxj", "pages/pages.jsonl"],
        },
        "datapackage_digest": {
            "path": "datapackage-digest.json",
            "digest_algorithm": "sha256",
        },
        "raw_payload_persisted": False,
        "limitations": [
            "capacity_plan_only",
            "not_multi_capture_wacz_builder",
            "not_global_cdx_server",
            "not_zip64_validation",
            "not_access_control_decision",
        ],
    }


def capture_wacz_cdxj_shard_index_plan(
    *,
    expected_capture_count: int = 100_000_000_000,
    average_cdxj_record_bytes: int = 220,
    average_urlkey_bytes: int = 64,
    shard_count: int = 4096,
    latest_pointer_rate: float = 0.2,
) -> dict[str, object]:
    if isinstance(expected_capture_count, bool) or expected_capture_count < 1:
        raise ValueError("expected_capture_count must be >= 1")
    if isinstance(average_cdxj_record_bytes, bool) or average_cdxj_record_bytes < 1:
        raise ValueError("average_cdxj_record_bytes must be >= 1")
    if isinstance(average_urlkey_bytes, bool) or average_urlkey_bytes < 1:
        raise ValueError("average_urlkey_bytes must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")
    if isinstance(latest_pointer_rate, bool) or latest_pointer_rate < 0 or latest_pointer_rate > 1:
        raise ValueError("latest_pointer_rate must be >= 0 and <= 1")

    cdxj_bytes = expected_capture_count * average_cdxj_record_bytes
    latest_pointer_count = int(expected_capture_count * latest_pointer_rate)
    latest_pointer_row_bytes = average_urlkey_bytes + 48
    latest_pointer_bytes = latest_pointer_count * latest_pointer_row_bytes
    records_per_shard = math.ceil(expected_capture_count / shard_count)
    cdxj_bytes_per_shard = records_per_shard * average_cdxj_record_bytes
    latest_pointers_per_shard = math.ceil(latest_pointer_count / shard_count) if latest_pointer_count else 0

    return {
        "profile": "pywb-outbackcdx-inspired-wacz-cdxj-shard-index-plan-v1",
        "source": "application.capture_manifest.capture_wacz_cdxj_shard_index_plan",
        "index_model": "partitioned_cdxj_urlkey_time_lookup_plus_optional_latest_pointer",
        "expected_capture_count": expected_capture_count,
        "average_cdxj_record_bytes": average_cdxj_record_bytes,
        "average_urlkey_bytes": average_urlkey_bytes,
        "shard_count": shard_count,
        "latest_pointer_rate": latest_pointer_rate,
        "estimated_cdxj_bytes": cdxj_bytes,
        "estimated_cdxj_tebibytes": round(cdxj_bytes / (1024**4), 3),
        "estimated_latest_pointer_count": latest_pointer_count,
        "estimated_latest_pointer_bytes": latest_pointer_bytes,
        "estimated_latest_pointer_tebibytes": round(latest_pointer_bytes / (1024**4), 3),
        "sharding": {
            "partition_key": "surt_urlkey_hash_prefix",
            "sort_key": "urlkey_plus_capture_timestamp_desc",
            "shard_count": shard_count,
            "estimated_records_per_shard": records_per_shard,
            "estimated_cdxj_bytes_per_shard": cdxj_bytes_per_shard,
            "estimated_cdxj_gibibytes_per_shard": round(cdxj_bytes_per_shard / (1024**3), 3),
            "estimated_latest_pointers_per_shard": latest_pointers_per_shard,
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


def capture_warc_segment_index_plan(
    *,
    expected_capture_count: int = 100_000_000_000,
    average_records_per_capture: int = 2,
    captures_per_warc_segment: int = 1_000_000,
    average_segment_locator_row_bytes: int = 144,
    shard_count: int = 4096,
) -> dict[str, object]:
    if isinstance(expected_capture_count, bool) or expected_capture_count < 1:
        raise ValueError("expected_capture_count must be >= 1")
    if isinstance(average_records_per_capture, bool) or average_records_per_capture < 1:
        raise ValueError("average_records_per_capture must be >= 1")
    if isinstance(captures_per_warc_segment, bool) or captures_per_warc_segment < 1:
        raise ValueError("captures_per_warc_segment must be >= 1")
    if isinstance(average_segment_locator_row_bytes, bool) or average_segment_locator_row_bytes < 1:
        raise ValueError("average_segment_locator_row_bytes must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    warc_record_count = expected_capture_count * average_records_per_capture
    warc_segment_count = math.ceil(expected_capture_count / captures_per_warc_segment)
    locator_index_bytes = warc_record_count * average_segment_locator_row_bytes
    records_per_shard = math.ceil(warc_record_count / shard_count)
    locator_bytes_per_shard = records_per_shard * average_segment_locator_row_bytes

    return {
        "profile": "warcio-outbackcdx-inspired-warc-segment-index-plan-v1",
        "source": "application.capture_manifest.capture_warc_segment_index_plan",
        "index_model": "warc_segment_file_plus_record_locator_index",
        "expected_capture_count": expected_capture_count,
        "average_records_per_capture": average_records_per_capture,
        "estimated_warc_record_count": warc_record_count,
        "captures_per_warc_segment": captures_per_warc_segment,
        "estimated_warc_segment_count": warc_segment_count,
        "average_segment_locator_row_bytes": average_segment_locator_row_bytes,
        "estimated_locator_index_bytes": locator_index_bytes,
        "estimated_locator_index_tebibytes": round(locator_index_bytes / (1024**4), 3),
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "warc_segment_id_hash_prefix",
            "estimated_records_per_shard": records_per_shard,
            "estimated_locator_bytes_per_shard": locator_bytes_per_shard,
            "estimated_locator_gibibytes_per_shard": round(locator_bytes_per_shard / (1024**3), 3),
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


def capture_wacz_multi_capture_build_manifest_plan(
    db: Session,
    *,
    limit: int = 100,
    captures_per_warc_file: int = 100_000,
    max_warc_file_payload_bytes: int | None = None,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be >= 1")
    if isinstance(captures_per_warc_file, bool) or captures_per_warc_file < 1:
        raise ValueError("captures_per_warc_file must be >= 1")
    if max_warc_file_payload_bytes is not None and (
        isinstance(max_warc_file_payload_bytes, bool) or max_warc_file_payload_bytes < 1
    ):
        raise ValueError("max_warc_file_payload_bytes must be >= 1")
    bounded_limit = min(limit, 10_000)
    get_rows = (
        db.query(GetCapture, GetArtifact)
        .join(GetArtifact, GetArtifact.id == GetCapture.artifact_id)
        .filter(GetCapture.is_deleted.is_(False), GetArtifact.is_deleted.is_(False))
        .order_by(GetCapture.finished_at.desc().nullslast(), GetCapture.id.desc())
        .limit(bounded_limit + 1)
        .all()
    )
    post_rows = (
        db.query(PostCapture, GetArtifact)
        .join(GetArtifact, GetArtifact.id == PostCapture.response_artifact_id)
        .filter(PostCapture.is_deleted.is_(False), GetArtifact.is_deleted.is_(False))
        .order_by(PostCapture.finished_at.desc().nullslast(), PostCapture.id.desc())
        .limit(bounded_limit + 1)
        .all()
    )
    capture_items = [
        _wacz_multi_capture_plan_item("get", capture, artifact)
        for capture, artifact in get_rows
    ] + [
        _wacz_multi_capture_plan_item("post", capture, artifact)
        for capture, artifact in post_rows
    ]
    capture_items.sort(
        key=lambda item: (
            str(item.get("finished_at") or ""),
            str(item["capture_kind"]),
            int(item["capture_id"]),
        ),
        reverse=True,
    )
    capture_truncated = len(capture_items) > bounded_limit
    capture_items = capture_items[:bounded_limit]

    archive_part_profiles: list[dict[str, object]] = []
    if max_warc_file_payload_bytes is None:
        for index, item in enumerate(capture_items):
            item["archive_part_id"] = index // captures_per_warc_file
        planned_warc_file_count = math.ceil(len(capture_items) / captures_per_warc_file) if capture_items else 0
    else:
        part_id = 0
        part_count = 0
        part_bytes = 0
        for item in capture_items:
            payload_size = max(0, int(item.get("payload_size_bytes") or 0))
            if part_count and (
                part_count >= captures_per_warc_file
                or part_bytes + payload_size > max_warc_file_payload_bytes
            ):
                archive_part_profiles.append(
                    {
                        "archive_part_id": part_id,
                        "capture_count": part_count,
                        "estimated_payload_bytes": part_bytes,
                    }
                )
                part_id += 1
                part_count = 0
                part_bytes = 0
            item["archive_part_id"] = part_id
            part_count += 1
            part_bytes += payload_size
        if part_count:
            archive_part_profiles.append(
                {
                    "archive_part_id": part_id,
                    "capture_count": part_count,
                    "estimated_payload_bytes": part_bytes,
                }
            )
        planned_warc_file_count = len(archive_part_profiles)

    archive_files: dict[str, object] = {
        "captures_per_warc_file": captures_per_warc_file,
        "planned_warc_file_count": planned_warc_file_count,
        "path_template": "archive/capture-window-{window_id}-part-{part_id}.warc.gz",
    }
    limitations = [
        "metadata_only",
        "payload_bytes_not_read",
        "not_multi_capture_wacz_builder",
        "not_zip64_validation",
        "not_replay_runtime_validation",
        "not_access_control_decision",
        "raw_urls_not_returned",
        "artifact_paths_not_returned",
    ]
    if max_warc_file_payload_bytes is not None:
        archive_files["max_warc_file_payload_bytes"] = max_warc_file_payload_bytes
        archive_files["partition_policy"] = "capture_count_or_estimated_payload_bytes"
        limitations.append("estimated_payload_bytes_only")

    result: dict[str, object] = {
        "profile": "bagit-wacz-inspired-multi-capture-build-manifest-plan-v1",
        "source": "capture_metadata_recent_window",
        "limit": bounded_limit,
        "capture_count": len(capture_items),
        "capture_truncated": capture_truncated,
        "package_model": "multi_capture_wacz_archive_plus_cdxj_pages_datapackage",
        "archive_files": archive_files,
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
            "planned_record_count": len(capture_items),
            "urlkey_source": "capture_final_url",
            "warc_locator_policy": "assigned_after_warc_stream_write",
        },
        "pages_manifest": {
            "path": "pages/pages.jsonl",
            "planned_record_count": len(capture_items),
            "title_source": "capture_manifest_or_search_document_when_available",
        },
        "capture_item_limit": bounded_limit,
        "capture_item_count": len(capture_items),
        "capture_items_truncated": capture_truncated,
        "capture_items": capture_items,
        "limitations": limitations,
    }
    if max_warc_file_payload_bytes is not None:
        result["archive_part_profiles"] = archive_part_profiles
    return result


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


def _wacz_multi_capture_plan_item(capture_kind: str, capture: object, artifact: object) -> dict[str, object]:
    timestamp = _datetime_or_none(getattr(capture, "finished_at", None) or getattr(capture, "started_at", None))
    return {
        "capture_kind": capture_kind,
        "capture_id": int(getattr(capture, "id", 0) or 0),
        "status": getattr(capture, "http_status", None),
        "content_type_code": getattr(capture, "content_type_code", None),
        "finished_at": _isoformat_or_none(timestamp),
        "payload_digest_available": _artifact_payload_digest(artifact) is not None,
        "payload_size_bytes": int(getattr(artifact, "size_bytes", 0) or 0),
    }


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
