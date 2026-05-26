from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import archive_service
from webarchiver.application.storage_lifecycle import (
    approve_artifact_storage_deletion_plan,
    artifact_storage_backend_capability_profile as build_artifact_storage_backend_capability_profile,
    artifact_storage_billing_reconciliation_profile as build_artifact_storage_billing_reconciliation_profile,
    artifact_storage_cost_allocation_rule_profile as build_artifact_storage_cost_allocation_rule_profile,
    artifact_storage_cost_allocation_profile as build_artifact_storage_cost_allocation_profile,
    artifact_storage_cost_observation_profile as build_artifact_storage_cost_observation_profile,
    artifact_storage_deletion_approval_status as build_artifact_storage_deletion_approval_status,
    artifact_storage_deletion_plan as build_artifact_storage_deletion_plan,
    artifact_storage_deletion_plan_page as build_artifact_storage_deletion_plan_page,
    artifact_storage_immutable_write_policy_audit as build_artifact_storage_immutable_write_policy_audit,
    artifact_storage_immutable_write_policy_audit_page as build_artifact_storage_immutable_write_policy_audit_page,
    artifact_storage_inventory_audit_plan as build_artifact_storage_inventory_audit_plan,
    artifact_storage_inventory_manifest_ledger_reconciliation_profile as build_artifact_storage_inventory_manifest_ledger_reconciliation_profile,
    artifact_storage_invoice_line_summary_profile as build_artifact_storage_invoice_line_summary_profile,
    artifact_storage_missing_reference_profile as build_artifact_storage_missing_reference_profile,
    artifact_storage_object_lock_readiness_profile as build_artifact_storage_object_lock_readiness_profile,
    artifact_storage_object_lock_verification_profile as build_artifact_storage_object_lock_verification_profile,
    artifact_storage_ocfl_lifecycle_plan as build_artifact_storage_ocfl_lifecycle_plan,
    artifact_payload_contract_profile as build_artifact_payload_contract_profile,
    artifact_storage_payload_fixity_sample_profile as build_artifact_storage_payload_fixity_sample_profile,
    artifact_storage_payload_fixity_verifier_profile as build_artifact_storage_payload_fixity_verifier_profile,
    artifact_storage_price_table_profile as build_artifact_storage_price_table_profile,
    artifact_storage_reference_profile as build_artifact_storage_reference_profile,
    artifact_storage_wacz_fixity_inventory_plan as build_artifact_storage_wacz_fixity_inventory_plan,
    apply_artifact_storage_cost_allocation_rules as apply_artifact_storage_cost_allocation_rules_ledger,
    record_artifact_storage_price_version as record_artifact_storage_price_version_ledger,
    record_artifact_storage_billing_reconciliation as record_artifact_storage_billing_reconciliation_ledger,
    record_artifact_storage_cost_allocation as record_artifact_storage_cost_allocation_ledger,
    record_artifact_storage_cost_allocation_rule as record_artifact_storage_cost_allocation_rule_ledger,
    record_artifact_storage_invoice_line_summary as record_artifact_storage_invoice_line_summary_ledger,
    record_artifact_storage_inventory_manifest_run as record_artifact_storage_inventory_manifest_run_ledger,
)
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
    capture_payload_digest_index_key,
    capture_payload_dedupe_plan,
    capture_payload_chunk_dedupe_capacity_plan,
    capture_tier_readiness_plan,
    capture_system_storage_envelope_summary,
    capture_retention_compliance_lifecycle_plan,
    capture_archive_proxy_capture_plan,
    capture_preservation_event_log_capacity_plan,
    capture_payload_fixity_sample_plan,
    capture_preservation_replica_quorum_plan,
    record_capture_preservation_event,
    capture_warc_segment_index_plan,
    capture_warc_revisit_savings_plan,
    capture_pending_response_body_storage_plan,
    capture_zstd_dictionary_training_plan,
    capture_payload_reuse_observation_profile,
    capture_revisit_candidate_profile,
    capture_wacz_cdxj_shard_index_plan,
    capture_wacz_multi_capture_build_manifest_plan,
    capture_wacz_package_index_plan,
)
from webarchiver.db.models import CrawlerScript, GetCapture, PostCapture

router = APIRouter(prefix="/api/captures", tags=["captures"])
service = archive_service


@router.get("")
def list_captures(db: Session = Depends(db_session)) -> dict[str, list]:
    get_items = (
        db.query(GetCapture)
        .filter(GetCapture.is_deleted.is_(False))
        .order_by(GetCapture.finished_at.desc().nullslast())
        .limit(100)
        .all()
    )
    post_items = (
        db.query(PostCapture)
        .filter(PostCapture.is_deleted.is_(False))
        .order_by(PostCapture.finished_at.desc().nullslast())
        .limit(100)
        .all()
    )
    items = [
        {
            "id": item.id,
            "kind": "get",
            "final_url": item.final_url,
            "http_status": item.http_status,
            "captured_at": item.finished_at.isoformat() if item.finished_at else None,
            "script_id": item.script_id,
            "artifact_id": item.artifact_id,
            "content_type_code": item.content_type_code,
        }
        for item in get_items
    ] + [
        {
            "id": item.id,
            "kind": "post",
            "final_url": item.final_url,
            "http_status": item.http_status,
            "captured_at": item.finished_at.isoformat() if item.finished_at else None,
            "script_id": item.script_id,
            "request_artifact_id": item.request_artifact_id,
            "response_artifact_id": item.response_artifact_id,
            "content_type_code": item.content_type_code,
        }
        for item in post_items
    ]
    return {"items": items}


@router.get("/payload-dedupe-plan")
def payload_dedupe_plan(
    expected_capture_count: int = 100_000_000_000,
    average_payload_bytes: int = 65_536,
    duplicate_payload_rate: float = 0.6,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return capture_payload_dedupe_plan(
            expected_capture_count=expected_capture_count,
            average_payload_bytes=average_payload_bytes,
            duplicate_payload_rate=duplicate_payload_rate,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/warc-revisit-savings-plan")
def warc_revisit_savings_plan(
    expected_capture_count: int = 100_000_000_000,
    average_payload_bytes: int = 65_536,
    duplicate_payload_rate: float = 0.6,
    average_revisit_record_bytes: int = 96,
    shard_count: int = 4096,
) -> dict[str, object]:
    try:
        return capture_warc_revisit_savings_plan(
            expected_capture_count=expected_capture_count,
            average_payload_bytes=average_payload_bytes,
            duplicate_payload_rate=duplicate_payload_rate,
            average_revisit_record_bytes=average_revisit_record_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/archive-proxy-capture-plan")
def archive_proxy_capture_plan(
    expected_browser_capture_count: int = 1_000_000_000,
    average_network_exchange_count: int = 80,
    average_http_record_bytes: int = 16_384,
    average_proxy_metadata_row_bytes: int = 192,
    warc_segment_target_bytes: int = 1_073_741_824,
    shard_count: int = 4096,
) -> dict[str, object]:
    try:
        return capture_archive_proxy_capture_plan(
            expected_browser_capture_count=expected_browser_capture_count,
            average_network_exchange_count=average_network_exchange_count,
            average_http_record_bytes=average_http_record_bytes,
            average_proxy_metadata_row_bytes=average_proxy_metadata_row_bytes,
            warc_segment_target_bytes=warc_segment_target_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/warc-segment-index-plan")
def warc_segment_index_plan(
    expected_capture_count: int = 100_000_000_000,
    average_records_per_capture: int = 2,
    captures_per_warc_segment: int = 1_000_000,
    average_segment_locator_row_bytes: int = 144,
    shard_count: int = 4096,
) -> dict[str, object]:
    try:
        return capture_warc_segment_index_plan(
            expected_capture_count=expected_capture_count,
            average_records_per_capture=average_records_per_capture,
            captures_per_warc_segment=captures_per_warc_segment,
            average_segment_locator_row_bytes=average_segment_locator_row_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/payload-fixity-sample-plan")
def payload_fixity_sample_plan(
    expected_payload_object_count: int = 1_000_000_000,
    daily_sample_rate: float = 0.001,
    rolling_rescan_interval_days: int = 365,
    average_payload_bytes: int = 65_536,
    average_manifest_row_bytes: int = 160,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return capture_payload_fixity_sample_plan(
            expected_payload_object_count=expected_payload_object_count,
            daily_sample_rate=daily_sample_rate,
            rolling_rescan_interval_days=rolling_rescan_interval_days,
            average_payload_bytes=average_payload_bytes,
            average_manifest_row_bytes=average_manifest_row_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/payload-fixity-sample-profile")
def payload_fixity_sample_profile(
    daily_sample_rate: float = 0.001,
    rolling_rescan_interval_days: int = 365,
    sample_day: str | None = None,
    sample_seed: str = "webarchiver-payload-fixity-sample-v1",
    digest_prefix_length: int = 16,
    limit: int = 100,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return build_artifact_storage_payload_fixity_sample_profile(
            db,
            daily_sample_rate=daily_sample_rate,
            rolling_rescan_interval_days=rolling_rescan_interval_days,
            sample_day=sample_day,
            sample_seed=sample_seed,
            digest_prefix_length=digest_prefix_length,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/payload-fixity-verifier-profile")
def payload_fixity_verifier_profile(
    daily_sample_rate: float = 0.001,
    rolling_rescan_interval_days: int = 365,
    sample_day: str | None = None,
    sample_seed: str = "webarchiver-payload-fixity-verifier-v1",
    digest_prefix_length: int = 16,
    limit: int = 100,
    max_payload_bytes: int = 10 * 1024 * 1024,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return build_artifact_storage_payload_fixity_verifier_profile(
            db,
            daily_sample_rate=daily_sample_rate,
            rolling_rescan_interval_days=rolling_rescan_interval_days,
            sample_day=sample_day,
            sample_seed=sample_seed,
            digest_prefix_length=digest_prefix_length,
            limit=limit,
            max_payload_bytes=max_payload_bytes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/preservation-replica-quorum-plan")
def preservation_replica_quorum_plan(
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
    try:
        return capture_preservation_replica_quorum_plan(
            expected_payload_object_count=expected_payload_object_count,
            average_payload_bytes=average_payload_bytes,
            replica_count=replica_count,
            tolerated_unavailable_replicas=tolerated_unavailable_replicas,
            quorum_audit_interval_days=quorum_audit_interval_days,
            average_audit_row_bytes=average_audit_row_bytes,
            expected_repair_candidate_rate=expected_repair_candidate_rate,
            average_repair_queue_row_bytes=average_repair_queue_row_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/preservation-event-log-capacity-plan")
def preservation_event_log_capacity_plan(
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
    try:
        return capture_preservation_event_log_capacity_plan(
            expected_preserved_object_count=expected_preserved_object_count,
            average_events_per_object_per_year=average_events_per_object_per_year,
            retention_years=retention_years,
            average_event_row_bytes=average_event_row_bytes,
            agent_count=agent_count,
            average_agent_row_bytes=average_agent_row_bytes,
            event_type_count=event_type_count,
            average_event_type_row_bytes=average_event_type_row_bytes,
            hot_partition_days=hot_partition_days,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/preservation-event-log")
def preservation_event_log_record(
    event_type: str,
    object_identifier: str,
    event_outcome: str = "success",
    event_detail_bucket: str | None = None,
    event_id: str | None = None,
    object_digest: str | None = None,
    payload_digest: str | None = None,
    object_size_bytes: int | None = None,
    linking_agent_identifier: str | None = None,
    linking_object_identifier: str | None = None,
    related_capture_kind: str | None = None,
    related_capture_id: int | None = None,
    artifact_kind: str | None = None,
    artifact_id: int | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return record_capture_preservation_event(
            db,
            event_type=event_type,
            object_identifier=object_identifier,
            event_outcome=event_outcome,
            event_detail_bucket=event_detail_bucket,
            event_id=event_id,
            object_digest=object_digest,
            payload_digest=payload_digest,
            object_size_bytes=object_size_bytes,
            linking_agent_identifier=linking_agent_identifier,
            linking_object_identifier=linking_object_identifier,
            related_capture_kind=related_capture_kind,
            related_capture_id=related_capture_id,
            artifact_kind=artifact_kind,
            artifact_id=artifact_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/pending-response-body-storage-plan")
def pending_response_body_storage_plan(
    expected_pending_response_count: int = 10_000_000_000,
    average_body_bytes: int = 131_072,
    text_body_rate: float = 0.75,
    text_compression_ratio: float = 0.25,
    binary_compression_ratio: float = 0.95,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return capture_pending_response_body_storage_plan(
            expected_pending_response_count=expected_pending_response_count,
            average_body_bytes=average_body_bytes,
            text_body_rate=text_body_rate,
            text_compression_ratio=text_compression_ratio,
            binary_compression_ratio=binary_compression_ratio,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/zstd-dictionary-training-plan")
def zstd_dictionary_training_plan(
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
    try:
        return capture_zstd_dictionary_training_plan(
            expected_compressed_object_count=expected_compressed_object_count,
            average_compressed_body_bytes=average_compressed_body_bytes,
            dictionary_segment_count=dictionary_segment_count,
            samples_per_dictionary=samples_per_dictionary,
            average_sample_bytes=average_sample_bytes,
            target_dictionary_bytes=target_dictionary_bytes,
            dictionary_rotation_days=dictionary_rotation_days,
            mapping_row_bytes=mapping_row_bytes,
            expected_dictionary_compression_savings_rate=expected_dictionary_compression_savings_rate,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/payload-chunk-dedupe-capacity-plan")
def payload_chunk_dedupe_capacity_plan(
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
    try:
        return capture_payload_chunk_dedupe_capacity_plan(
            expected_payload_object_count=expected_payload_object_count,
            average_payload_bytes=average_payload_bytes,
            revisit_skip_rate=revisit_skip_rate,
            average_chunk_bytes=average_chunk_bytes,
            chunk_dedup_ratio=chunk_dedup_ratio,
            pack_file_bytes=pack_file_bytes,
            pack_header_bytes=pack_header_bytes,
            chunk_index_row_bytes=chunk_index_row_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/tier-readiness-plan")
def tier_readiness_plan(
    expected_capture_count: int = 100_000_000_000,
    tier_b_bytes_per_capture: int = 8_192,
    tier_a_bytes_per_capture_addition: int = 32_768,
    tier_l_bytes_per_capture_addition: int = 524_288,
    tier_a_promotion_rate: float = 0.02,
    tier_l_promotion_rate: float = 0.001,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return capture_tier_readiness_plan(
            expected_capture_count=expected_capture_count,
            tier_b_bytes_per_capture=tier_b_bytes_per_capture,
            tier_a_bytes_per_capture_addition=tier_a_bytes_per_capture_addition,
            tier_l_bytes_per_capture_addition=tier_l_bytes_per_capture_addition,
            tier_a_promotion_rate=tier_a_promotion_rate,
            tier_l_promotion_rate=tier_l_promotion_rate,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/derived-corpus-capacity-plan")
def derived_corpus_capacity_plan(
    expected_capture_count: int = 100_000_000_000,
    wat_bytes_per_capture: int = 8_192,
    wet_bytes_per_capture: int = 4_096,
    derived_corpus_coverage_rate: float = 0.05,
    derived_corpus_index_row_bytes: int = 64,
    regeneration_compute_bytes_per_capture: int = 65_536,
    expected_on_demand_regeneration_rate: float = 0.01,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return capture_derived_corpus_capacity_plan(
            expected_capture_count=expected_capture_count,
            wat_bytes_per_capture=wat_bytes_per_capture,
            wet_bytes_per_capture=wet_bytes_per_capture,
            derived_corpus_coverage_rate=derived_corpus_coverage_rate,
            derived_corpus_index_row_bytes=derived_corpus_index_row_bytes,
            regeneration_compute_bytes_per_capture=regeneration_compute_bytes_per_capture,
            expected_on_demand_regeneration_rate=expected_on_demand_regeneration_rate,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/system-storage-envelope-summary")
def system_storage_envelope_summary(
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
    try:
        return capture_system_storage_envelope_summary(
            expected_capture_count=expected_capture_count,
            average_payload_bytes=average_payload_bytes,
            revisit_skip_rate=revisit_skip_rate,
            chunk_dedup_ratio=chunk_dedup_ratio,
            tier_b_bytes_per_capture=tier_b_bytes_per_capture,
            tier_a_bytes_per_capture_addition=tier_a_bytes_per_capture_addition,
            tier_l_bytes_per_capture_addition=tier_l_bytes_per_capture_addition,
            tier_a_promotion_rate=tier_a_promotion_rate,
            tier_l_promotion_rate=tier_l_promotion_rate,
            wat_bytes_per_capture=wat_bytes_per_capture,
            wet_bytes_per_capture=wet_bytes_per_capture,
            derived_corpus_coverage_rate=derived_corpus_coverage_rate,
            baseline_extracted_bytes_per_capture=baseline_extracted_bytes_per_capture,
            ai_extracted_bytes_per_capture=ai_extracted_bytes_per_capture,
            ai_script_coverage_rate=ai_script_coverage_rate,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/retention-compliance-lifecycle-plan")
def retention_compliance_lifecycle_plan(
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
    try:
        return capture_retention_compliance_lifecycle_plan(
            expected_capture_count=expected_capture_count,
            baseline_retention_years=baseline_retention_years,
            expected_legal_hold_rate=expected_legal_hold_rate,
            expected_user_redaction_request_rate=expected_user_redaction_request_rate,
            expected_dmca_takedown_rate=expected_dmca_takedown_rate,
            redaction_index_row_bytes=redaction_index_row_bytes,
            legal_hold_row_bytes=legal_hold_row_bytes,
            retention_decision_log_row_bytes=retention_decision_log_row_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/payload-digest-index-key")
def payload_digest_index_key(
    payload_digest: str,
    content_length: int,
    content_type: str | None = None,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return capture_payload_digest_index_key(
            payload_digest=payload_digest,
            content_length=content_length,
            content_type=content_type,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/payload-digest-index-observation-profile")
def payload_digest_index_observation_profile(limit: int = 1000, db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        return capture_payload_digest_index_observation_profile(db, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/content-seen-observation-profile")
def content_seen_observation_profile(limit: int = 1000, db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        return capture_content_seen_observation_profile(db, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/http-validator-coverage-profile")
def http_validator_coverage_profile(limit: int = 1000, db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        return capture_http_validator_coverage_profile(db, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/payload-reuse-observation-profile")
def payload_reuse_observation_profile(limit: int = 1000, db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        return capture_payload_reuse_observation_profile(db, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/artifact-storage-reference-profile")
def artifact_storage_reference_profile(limit: int = 100, db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        return build_artifact_storage_reference_profile(db, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/artifact-payload-contract-profile")
def artifact_payload_contract_profile(limit: int = 100, db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        return build_artifact_payload_contract_profile(db, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/artifact-storage-cost-observation-profile")
def artifact_storage_cost_observation_profile(
    limit: int = 100,
    storage_price_usd_per_gib_month: float | None = None,
    request_price_usd_per_million_operations: float | None = None,
    inventory_scan_price_usd_per_million_objects: float | None = None,
    fixity_read_price_usd_per_gib: float | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return build_artifact_storage_cost_observation_profile(
            db,
            limit=limit,
            storage_price_usd_per_gib_month=storage_price_usd_per_gib_month,
            request_price_usd_per_million_operations=request_price_usd_per_million_operations,
            inventory_scan_price_usd_per_million_objects=inventory_scan_price_usd_per_million_objects,
            fixity_read_price_usd_per_gib=fixity_read_price_usd_per_gib,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/artifact-storage-price-version-record")
def artifact_storage_price_version_record(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        return record_artifact_storage_price_version_ledger(
            db,
            provider=str(payload.get("provider") or ""),
            storage_backend=str(payload.get("storage_backend") or ""),
            storage_class=str(payload.get("storage_class") or ""),
            price_version=str(payload.get("price_version") or ""),
            storage_price_usd_per_gib_month=payload.get("storage_price_usd_per_gib_month"),
            request_price_usd_per_million_operations=payload.get("request_price_usd_per_million_operations"),
            inventory_scan_price_usd_per_million_objects=payload.get(
                "inventory_scan_price_usd_per_million_objects"
            ),
            fixity_read_price_usd_per_gib=payload.get("fixity_read_price_usd_per_gib"),
            currency=str(payload.get("currency") or "USD"),
            region=payload.get("region") if isinstance(payload.get("region"), str) else None,
            effective_from=payload.get("effective_from") if isinstance(payload.get("effective_from"), str) else None,
            effective_to=payload.get("effective_to") if isinstance(payload.get("effective_to"), str) else None,
            source=payload.get("source") if isinstance(payload.get("source"), str) else None,
            status=str(payload.get("status") or "active"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/artifact-storage-price-table-profile")
def artifact_storage_price_table_profile(
    limit: int = 100,
    provider: str | None = None,
    storage_backend: str | None = None,
    storage_class: str | None = None,
    region: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return build_artifact_storage_price_table_profile(
            db,
            limit=limit,
            provider=provider,
            storage_backend=storage_backend,
            storage_class=storage_class,
            region=region,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/artifact-storage-billing-reconciliation-record")
def artifact_storage_billing_reconciliation_record(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return record_artifact_storage_billing_reconciliation_ledger(
            db,
            provider=str(payload.get("provider") or ""),
            storage_backend=str(payload.get("storage_backend") or ""),
            storage_class=str(payload.get("storage_class") or ""),
            billing_period_start=payload.get("billing_period_start"),
            billing_period_end=payload.get("billing_period_end"),
            provider_billed_cost=payload.get("provider_billed_cost"),
            currency=str(payload.get("currency") or "USD"),
            region=payload.get("region") if isinstance(payload.get("region"), str) else None,
            source=payload.get("source") if isinstance(payload.get("source"), str) else None,
            limit=int(payload.get("limit") or 100),
            use_invoice_line_summaries=bool(payload.get("use_invoice_line_summaries")),
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/artifact-storage-billing-reconciliation-profile")
def artifact_storage_billing_reconciliation_profile(
    limit: int = 100,
    provider: str | None = None,
    status: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return build_artifact_storage_billing_reconciliation_profile(
            db,
            limit=limit,
            provider=provider,
            status=status,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/artifact-storage-invoice-line-summary-record")
def artifact_storage_invoice_line_summary_record(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return record_artifact_storage_invoice_line_summary_ledger(
            db,
            provider=str(payload.get("provider") or ""),
            storage_backend=str(payload.get("storage_backend") or ""),
            storage_class=str(payload.get("storage_class") or ""),
            region=payload.get("region") if isinstance(payload.get("region"), str) else None,
            billing_period_start=str(payload.get("billing_period_start") or ""),
            billing_period_end=str(payload.get("billing_period_end") or ""),
            invoice_line_kind=str(payload.get("invoice_line_kind") or ""),
            usage_unit=str(payload.get("usage_unit") or ""),
            usage_quantity=payload.get("usage_quantity"),
            billed_cost=payload.get("billed_cost"),
            currency=str(payload.get("currency") or "USD"),
            invoice_source_identifier=(
                payload.get("invoice_source_identifier")
                if isinstance(payload.get("invoice_source_identifier"), str)
                else None
            ),
            invoice_line_identifier=(
                payload.get("invoice_line_identifier")
                if isinstance(payload.get("invoice_line_identifier"), str)
                else None
            ),
            source=payload.get("source") if isinstance(payload.get("source"), str) else None,
            line_status=str(payload.get("line_status") or "recorded"),
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/artifact-storage-invoice-line-summary-profile")
def artifact_storage_invoice_line_summary_profile(
    limit: int = 100,
    provider: str | None = None,
    invoice_line_kind: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return build_artifact_storage_invoice_line_summary_profile(
            db,
            limit=limit,
            provider=provider,
            invoice_line_kind=invoice_line_kind,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/artifact-storage-cost-allocation-record")
def artifact_storage_cost_allocation_record(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return record_artifact_storage_cost_allocation_ledger(
            db,
            cost_scope_kind=str(payload.get("cost_scope_kind") or ""),
            cost_scope_identifier=str(payload.get("cost_scope_identifier") or ""),
            allocation_ratio=payload.get("allocation_ratio"),
            allocation_basis=str(payload.get("allocation_basis") or "operator_supplied_ratio"),
            reconciliation_key_hash_prefix=(
                payload.get("reconciliation_key_hash_prefix")
                if isinstance(payload.get("reconciliation_key_hash_prefix"), str)
                else None
            ),
            provider=payload.get("provider") if isinstance(payload.get("provider"), str) else None,
            billing_period_start=(
                payload.get("billing_period_start") if isinstance(payload.get("billing_period_start"), str) else None
            ),
            billing_period_end=(
                payload.get("billing_period_end") if isinstance(payload.get("billing_period_end"), str) else None
            ),
            source_cost=payload.get("source_cost"),
            source=payload.get("source") if isinstance(payload.get("source"), str) else None,
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/artifact-storage-cost-allocation-profile")
def artifact_storage_cost_allocation_profile(
    limit: int = 100,
    cost_scope_kind: str | None = None,
    provider: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return build_artifact_storage_cost_allocation_profile(
            db,
            limit=limit,
            cost_scope_kind=cost_scope_kind,
            provider=provider,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/artifact-storage-cost-allocation-rule-record")
def artifact_storage_cost_allocation_rule_record(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return record_artifact_storage_cost_allocation_rule_ledger(
            db,
            cost_scope_kind=str(payload.get("cost_scope_kind") or ""),
            cost_scope_identifier=str(payload.get("cost_scope_identifier") or ""),
            allocation_ratio=payload.get("allocation_ratio"),
            allocation_basis=str(payload.get("allocation_basis") or "operator_supplied_ratio"),
            provider=payload.get("provider") if isinstance(payload.get("provider"), str) else None,
            effective_from=payload.get("effective_from") if isinstance(payload.get("effective_from"), str) else None,
            effective_to=payload.get("effective_to") if isinstance(payload.get("effective_to"), str) else None,
            source=payload.get("source") if isinstance(payload.get("source"), str) else None,
            rule_status=str(payload.get("rule_status") or "active"),
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/artifact-storage-cost-allocation-rule-profile")
def artifact_storage_cost_allocation_rule_profile(
    limit: int = 100,
    cost_scope_kind: str | None = None,
    provider: str | None = None,
    status: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return build_artifact_storage_cost_allocation_rule_profile(
            db,
            limit=limit,
            cost_scope_kind=cost_scope_kind,
            provider=provider,
            status=status,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/artifact-storage-cost-allocation-rules-apply")
def artifact_storage_cost_allocation_rules_apply(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return apply_artifact_storage_cost_allocation_rules_ledger(
            db,
            reconciliation_key_hash_prefix=(
                payload.get("reconciliation_key_hash_prefix")
                if isinstance(payload.get("reconciliation_key_hash_prefix"), str)
                else None
            ),
            provider=payload.get("provider") if isinstance(payload.get("provider"), str) else None,
            limit=int(payload.get("limit") or 100),
            source=payload.get("source") if isinstance(payload.get("source"), str) else None,
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/artifact-storage-missing-reference-profile")
def artifact_storage_missing_reference_profile(
    prefix: str | None = None,
    limit: int = 100,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return build_artifact_storage_missing_reference_profile(db, prefix=prefix, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/artifact-storage-immutable-write-policy-audit")
def artifact_storage_immutable_write_policy_audit(
    prefix: str | None = None,
    limit: int = 100,
    cursor: str | None = None,
    paged: bool = False,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        if paged or cursor is not None:
            return build_artifact_storage_immutable_write_policy_audit_page(
                db,
                prefix=prefix,
                limit=limit,
                cursor=cursor,
            )
        return build_artifact_storage_immutable_write_policy_audit(db, prefix=prefix, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/artifact-storage-backend-capability-profile")
def artifact_storage_backend_capability_profile() -> dict[str, object]:
    try:
        return build_artifact_storage_backend_capability_profile()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/artifact-storage-object-lock-readiness-profile")
def artifact_storage_object_lock_readiness_profile(
    limit: int = 100,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return build_artifact_storage_object_lock_readiness_profile(db, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/artifact-storage-object-lock-verification-profile")
def artifact_storage_object_lock_verification_profile(
    prefix: str | None = None,
    limit: int = 100,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return build_artifact_storage_object_lock_verification_profile(db, prefix=prefix, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/artifact-storage-inventory-audit-plan")
def artifact_storage_inventory_audit_plan(
    expected_object_count: int = 1_000_000_000,
    average_key_bytes: int = 96,
    inventory_frequency: str = "daily",
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return build_artifact_storage_inventory_audit_plan(
            expected_object_count=expected_object_count,
            average_key_bytes=average_key_bytes,
            inventory_frequency=inventory_frequency,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/artifact-storage-inventory-manifest-record")
def artifact_storage_inventory_manifest_record(
    manifest_key: str,
    manifest_format: str = "jsonl",
    prefix: str | None = None,
    limit: int = 100,
    max_manifest_bytes: int = 10 * 1024 * 1024,
    max_inventory_rows: int = 100_000,
    complete_manifest: bool = False,
    worker_id: str | None = None,
    run_id: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return record_artifact_storage_inventory_manifest_run_ledger(
            db,
            manifest_key=manifest_key,
            manifest_format=manifest_format,
            prefix=prefix,
            limit=limit,
            max_manifest_bytes=max_manifest_bytes,
            max_inventory_rows=max_inventory_rows,
            complete_manifest=complete_manifest,
            worker_id=worker_id,
            run_id=run_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/artifact-storage-inventory-manifest-ledger-reconciliation-profile")
def artifact_storage_inventory_manifest_ledger_reconciliation_profile(
    limit: int = 100,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return build_artifact_storage_inventory_manifest_ledger_reconciliation_profile(db, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/artifact-storage-ocfl-lifecycle-plan")
def artifact_storage_ocfl_lifecycle_plan(
    expected_payload_object_count: int = 1_000_000_000,
    average_payload_bytes: int = 65_536,
    inventory_segment_object_count: int = 1_000_000,
    average_inventory_entry_bytes: int = 192,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return build_artifact_storage_ocfl_lifecycle_plan(
            expected_payload_object_count=expected_payload_object_count,
            average_payload_bytes=average_payload_bytes,
            inventory_segment_object_count=inventory_segment_object_count,
            average_inventory_entry_bytes=average_inventory_entry_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/artifact-storage-wacz-fixity-inventory-plan")
def artifact_storage_wacz_fixity_inventory_plan(
    expected_capture_count: int = 1_000_000_000,
    average_archive_part_payload_bytes: int = 4_294_967_296,
    captures_per_archive_part: int = 10_000,
    average_manifest_path_bytes: int = 96,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return build_artifact_storage_wacz_fixity_inventory_plan(
            expected_capture_count=expected_capture_count,
            average_archive_part_payload_bytes=average_archive_part_payload_bytes,
            captures_per_archive_part=captures_per_archive_part,
            average_manifest_path_bytes=average_manifest_path_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/artifact-storage-deletion-plan")
def artifact_storage_deletion_plan(
    prefix: str | None = None,
    limit: int = 100,
    cursor: str | None = None,
    paged: bool = False,
    min_age_seconds: int = 0,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        if paged or cursor is not None:
            return build_artifact_storage_deletion_plan_page(
                db,
                prefix=prefix,
                limit=limit,
                cursor=cursor,
                min_age_seconds=min_age_seconds,
            )
        return build_artifact_storage_deletion_plan(db, prefix=prefix, limit=limit, min_age_seconds=min_age_seconds)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/artifact-storage-deletion-approval")
def artifact_storage_deletion_approval(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    plan = payload.get("plan")
    if not isinstance(plan, dict):
        raise HTTPException(status_code=400, detail="plan is required")
    approved_by = payload.get("approved_by")
    if not isinstance(approved_by, str):
        raise HTTPException(status_code=400, detail="approved_by is required")
    approval_note = payload.get("approval_note")
    if approval_note is not None and not isinstance(approval_note, str):
        raise HTTPException(status_code=400, detail="approval_note must be a string")
    decision = payload.get("decision", "approved")
    if not isinstance(decision, str):
        raise HTTPException(status_code=400, detail="decision must be approved or rejected")
    try:
        return approve_artifact_storage_deletion_plan(
            db,
            plan,
            approved_by=approved_by,
            approval_note=approval_note,
            decision=decision,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/artifact-storage-deletion-approval-status")
def artifact_storage_deletion_approval_status(
    plan_id: str,
    current_plan_id: str | None = None,
    current_plan_digest: str | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    if (current_plan_id is None) != (current_plan_digest is None):
        raise HTTPException(status_code=400, detail="current_plan_id and current_plan_digest must be provided together")
    current_plan = None
    if current_plan_id is not None and current_plan_digest is not None:
        current_plan = {"plan_id": current_plan_id, "plan_digest": current_plan_digest}
    try:
        if current_plan is None:
            return build_artifact_storage_deletion_approval_status(db, plan_id=plan_id)
        return build_artifact_storage_deletion_approval_status(db, plan_id=plan_id, current_plan=current_plan)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/wacz-package-index-plan")
def wacz_package_index_plan(
    expected_capture_count: int = 100_000_000_000,
    average_cdxj_record_bytes: int = 220,
    average_page_record_bytes: int = 160,
    captures_per_warc_file: int = 1_000_000,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return capture_wacz_package_index_plan(
            expected_capture_count=expected_capture_count,
            average_cdxj_record_bytes=average_cdxj_record_bytes,
            average_page_record_bytes=average_page_record_bytes,
            captures_per_warc_file=captures_per_warc_file,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/wacz-cdxj-shard-index-plan")
def wacz_cdxj_shard_index_plan(
    expected_capture_count: int = 100_000_000_000,
    average_cdxj_record_bytes: int = 220,
    average_urlkey_bytes: int = 64,
    shard_count: int = 4096,
    latest_pointer_rate: float = 0.2,
) -> dict[str, object]:
    try:
        return capture_wacz_cdxj_shard_index_plan(
            expected_capture_count=expected_capture_count,
            average_cdxj_record_bytes=average_cdxj_record_bytes,
            average_urlkey_bytes=average_urlkey_bytes,
            shard_count=shard_count,
            latest_pointer_rate=latest_pointer_rate,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/wacz-multi-capture-build-manifest-plan")
def wacz_multi_capture_build_manifest_plan(
    limit: int = 100,
    captures_per_warc_file: int = 100_000,
    max_warc_file_payload_bytes: int | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return capture_wacz_multi_capture_build_manifest_plan(
            db,
            limit=limit,
            captures_per_warc_file=captures_per_warc_file,
            max_warc_file_payload_bytes=max_warc_file_payload_bytes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/execute")
def execute_capture(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    url = (payload.get("url") or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail="url is required")
    proxy_id = payload.get("proxy_id")
    try:
        parsed_proxy_id = int(proxy_id) if proxy_id not in (None, "", "none") else None
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="proxy_id must be an integer") from exc
    try:
        if parsed_proxy_id is None:
            return service.capture_url(db, url=url)
        return service.capture_url(db, url=url, proxy_id=parsed_proxy_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{capture_kind}/{capture_id}")
def get_capture(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    if capture_kind == "get":
        capture = db.query(GetCapture).filter(GetCapture.id == capture_id, GetCapture.is_deleted.is_(False)).one_or_none()
    else:
        capture = db.query(PostCapture).filter(PostCapture.id == capture_id, PostCapture.is_deleted.is_(False)).one_or_none()
    if capture is None:
        raise HTTPException(status_code=404, detail="capture not found")
    script = db.query(CrawlerScript).filter(CrawlerScript.id == capture.script_id).one_or_none()
    payload = {
        "id": capture.id,
        "kind": capture_kind,
        "final_url": capture.final_url,
        "http_status": capture.http_status,
        "captured_at": capture.finished_at.isoformat() if capture.finished_at else None,
        "script_id": capture.script_id,
        "script_path": script.script_path if script else None,
        "used_session_reuse": capture.session_credential_id is not None,
        "content_type_code": capture.content_type_code,
    }
    if capture_kind == "get":
        payload["artifact_id"] = capture.artifact_id
    else:
        payload["request_artifact_id"] = capture.request_artifact_id
        payload["response_artifact_id"] = capture.response_artifact_id
    return payload


@router.get("/{capture_kind}/{capture_id}/manifest")
def capture_manifest(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    manifest = build_capture_manifest(db, capture_kind=capture_kind, capture_id=capture_id)
    if manifest is None:
        raise HTTPException(status_code=404, detail="capture not found")
    return manifest


@router.get("/{capture_kind}/{capture_id}/dependency-index")
def capture_dependency_index(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    dependency_index = build_capture_dependency_index(db, capture_kind=capture_kind, capture_id=capture_id)
    if dependency_index is None:
        raise HTTPException(status_code=404, detail="capture not found")
    return dependency_index


@router.get("/{capture_kind}/{capture_id}/export-package")
def export_capture_package(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    package = build_capture_export_package(db, capture_kind=capture_kind, capture_id=capture_id)
    if package is None:
        raise HTTPException(status_code=404, detail="capture not found")
    return package


@router.get("/{capture_kind}/{capture_id}/export.warc")
def export_capture_warc(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> Response:
    payload = build_capture_warc(db, capture_kind=capture_kind, capture_id=capture_id)
    if payload is None:
        raise HTTPException(status_code=404, detail="capture not found")
    return Response(
        content=payload,
        media_type="application/warc",
        headers={"Content-Disposition": f'attachment; filename="capture-{capture_kind}-{capture_id}.warc"'},
    )


@router.get("/{capture_kind}/{capture_id}/export.wacz")
def export_capture_wacz(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> Response:
    payload = build_capture_wacz(db, capture_kind=capture_kind, capture_id=capture_id)
    if payload is None:
        raise HTTPException(status_code=404, detail="capture not found")
    return Response(
        content=payload,
        media_type="application/wacz",
        headers={"Content-Disposition": f'attachment; filename="capture-{capture_kind}-{capture_id}.wacz"'},
    )


@router.get("/{capture_kind}/{capture_id}/wacz-integrity-profile")
def export_capture_wacz_integrity_profile(
    capture_kind: str,
    capture_id: int,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    payload = build_capture_wacz(db, capture_kind=capture_kind, capture_id=capture_id)
    if payload is None:
        raise HTTPException(status_code=404, detail="capture not found")
    return capture_wacz_integrity_profile(payload)


@router.get("/{capture_kind}/{capture_id}/revisit-candidate-profile")
def export_capture_revisit_candidate_profile(
    capture_kind: str,
    capture_id: int,
    limit: int = 5,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        profile = capture_revisit_candidate_profile(db, capture_kind=capture_kind, capture_id=capture_id, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if profile is None:
        raise HTTPException(status_code=404, detail="capture not found")
    return profile


@router.get("/{capture_kind}/{capture_id}/render", response_class=HTMLResponse)
def render_capture(capture_kind: str, capture_id: int, db: Session = Depends(db_session)) -> str:
    return service.render_capture(db, capture_kind=capture_kind, capture_id=capture_id)
