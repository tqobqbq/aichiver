from unittest.mock import ANY, MagicMock, patch

from fastapi.testclient import TestClient

from webarchiver.api.app import create_app
from webarchiver.api.routes_captures import (
    artifact_storage_backend_capability_profile,
    artifact_storage_billing_reconciliation_profile,
    artifact_storage_billing_reconciliation_record,
    artifact_storage_cost_allocation_profile,
    artifact_storage_cost_allocation_record,
    artifact_storage_invoice_line_summary_profile,
    artifact_storage_invoice_line_summary_record,
    artifact_storage_deletion_approval_status,
    artifact_storage_deletion_plan,
    artifact_storage_deletion_approval,
    artifact_storage_immutable_write_policy_audit,
    artifact_storage_inventory_audit_plan,
    artifact_storage_inventory_manifest_ledger_reconciliation_profile,
    artifact_storage_inventory_manifest_record,
    artifact_storage_cost_observation_profile,
    artifact_storage_price_table_profile,
    artifact_storage_price_version_record,
    artifact_storage_missing_reference_profile,
    artifact_storage_object_lock_readiness_profile,
    artifact_storage_object_lock_verification_profile,
    artifact_storage_ocfl_lifecycle_plan,
    artifact_payload_contract_profile,
    payload_fixity_sample_profile,
    payload_fixity_verifier_profile,
    artifact_storage_reference_profile,
    artifact_storage_wacz_fixity_inventory_plan,
    payload_fixity_sample_plan,
    preservation_event_log_capacity_plan,
    preservation_event_log_record,
    preservation_replica_quorum_plan,
    capture_manifest,
    capture_dependency_index,
    content_seen_observation_profile,
    execute_capture,
    export_capture_warc,
    export_capture_wacz,
    export_capture_wacz_integrity_profile,
    export_capture_package,
    export_capture_revisit_candidate_profile,
    warc_segment_index_plan,
    get_capture,
    pending_response_body_storage_plan,
    http_validator_coverage_profile,
    zstd_dictionary_training_plan,
    payload_chunk_dedupe_capacity_plan,
    tier_readiness_plan,
    system_storage_envelope_summary,
    retention_compliance_lifecycle_plan,
    derived_corpus_capacity_plan,
    payload_digest_index_observation_profile,
    payload_digest_index_key,
    payload_reuse_observation_profile,
    list_captures,
    payload_dedupe_plan,
    archive_proxy_capture_plan,
    warc_revisit_savings_plan,
    render_capture,
    wacz_cdxj_shard_index_plan,
    wacz_multi_capture_build_manifest_plan,
    wacz_package_index_plan,
)


def test_capture_routes_exist() -> None:
    assert callable(artifact_storage_backend_capability_profile)
    assert callable(artifact_storage_billing_reconciliation_profile)
    assert callable(artifact_storage_billing_reconciliation_record)
    assert callable(artifact_storage_cost_allocation_profile)
    assert callable(artifact_storage_cost_allocation_record)
    assert callable(artifact_storage_invoice_line_summary_profile)
    assert callable(artifact_storage_invoice_line_summary_record)
    assert callable(artifact_storage_deletion_plan)
    assert callable(artifact_storage_deletion_approval)
    assert callable(artifact_storage_deletion_approval_status)
    assert callable(artifact_storage_immutable_write_policy_audit)
    assert callable(artifact_storage_inventory_audit_plan)
    assert callable(artifact_storage_inventory_manifest_ledger_reconciliation_profile)
    assert callable(artifact_storage_inventory_manifest_record)
    assert callable(artifact_storage_cost_observation_profile)
    assert callable(artifact_storage_price_table_profile)
    assert callable(artifact_storage_price_version_record)
    assert callable(artifact_storage_ocfl_lifecycle_plan)
    assert callable(artifact_storage_object_lock_readiness_profile)
    assert callable(artifact_storage_object_lock_verification_profile)
    assert callable(artifact_storage_reference_profile)
    assert callable(artifact_storage_wacz_fixity_inventory_plan)
    assert callable(payload_fixity_sample_plan)
    assert callable(payload_fixity_sample_profile)
    assert callable(payload_fixity_verifier_profile)
    assert callable(preservation_event_log_capacity_plan)
    assert callable(preservation_event_log_record)
    assert callable(preservation_replica_quorum_plan)
    assert callable(list_captures)
    assert callable(get_capture)
    assert callable(capture_manifest)
    assert callable(capture_dependency_index)
    assert callable(content_seen_observation_profile)
    assert callable(http_validator_coverage_profile)
    assert callable(export_capture_package)
    assert callable(export_capture_warc)
    assert callable(export_capture_wacz)
    assert callable(export_capture_wacz_integrity_profile)
    assert callable(export_capture_revisit_candidate_profile)
    assert callable(pending_response_body_storage_plan)
    assert callable(zstd_dictionary_training_plan)
    assert callable(payload_chunk_dedupe_capacity_plan)
    assert callable(tier_readiness_plan)
    assert callable(derived_corpus_capacity_plan)
    assert callable(system_storage_envelope_summary)
    assert callable(retention_compliance_lifecycle_plan)
    assert callable(payload_digest_index_observation_profile)
    assert callable(payload_digest_index_key)
    assert callable(payload_reuse_observation_profile)
    assert callable(payload_dedupe_plan)
    assert callable(archive_proxy_capture_plan)
    assert callable(warc_revisit_savings_plan)
    assert callable(warc_segment_index_plan)
    assert callable(wacz_cdxj_shard_index_plan)
    assert callable(wacz_package_index_plan)
    assert callable(wacz_multi_capture_build_manifest_plan)
    assert callable(execute_capture)
    assert callable(render_capture)


def test_payload_dedupe_plan_route_returns_capacity_descriptor() -> None:
    expected = {"profile": "warc-revisit-content-addressed-payload-dedupe-plan-v1"}

    with patch("webarchiver.api.routes_captures.capture_payload_dedupe_plan", return_value=expected) as mock_plan:
        result = payload_dedupe_plan()

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_capture_count=100_000_000_000,
        average_payload_bytes=65_536,
        duplicate_payload_rate=0.6,
        shard_count=1024,
    )


def test_warc_revisit_savings_plan_route_returns_capacity_descriptor() -> None:
    expected = {"profile": "warcio-warc-revisit-storage-savings-plan-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_warc_revisit_savings_plan",
        return_value=expected,
    ) as mock_plan:
        result = warc_revisit_savings_plan(
            expected_capture_count=100_000_000_000,
            average_payload_bytes=65_536,
            duplicate_payload_rate=0.6,
            average_revisit_record_bytes=96,
            shard_count=4096,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_capture_count=100_000_000_000,
        average_payload_bytes=65_536,
        duplicate_payload_rate=0.6,
        average_revisit_record_bytes=96,
        shard_count=4096,
    )


def test_warc_revisit_savings_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_captures.capture_warc_revisit_savings_plan",
        side_effect=ValueError("duplicate_payload_rate must be >= 0 and < 1"),
    ):
        try:
            warc_revisit_savings_plan(duplicate_payload_rate=1)
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "duplicate_payload_rate must be >= 0 and < 1"
        else:
            raise AssertionError("expected HTTPException")


def test_archive_proxy_capture_plan_route_returns_capacity_descriptor() -> None:
    expected = {"profile": "warcprox-inspired-archive-proxy-capture-plan-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_archive_proxy_capture_plan",
        return_value=expected,
    ) as mock_plan:
        result = archive_proxy_capture_plan(
            expected_browser_capture_count=1_000_000_000,
            average_network_exchange_count=80,
            average_http_record_bytes=16_384,
            average_proxy_metadata_row_bytes=192,
            warc_segment_target_bytes=1_073_741_824,
            shard_count=4096,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_browser_capture_count=1_000_000_000,
        average_network_exchange_count=80,
        average_http_record_bytes=16_384,
        average_proxy_metadata_row_bytes=192,
        warc_segment_target_bytes=1_073_741_824,
        shard_count=4096,
    )


def test_archive_proxy_capture_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_captures.capture_archive_proxy_capture_plan",
        side_effect=ValueError("expected_browser_capture_count must be >= 1"),
    ):
        try:
            archive_proxy_capture_plan(expected_browser_capture_count=0)
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "expected_browser_capture_count must be >= 1"
        else:
            raise AssertionError("expected HTTPException")


def test_pending_response_body_storage_plan_route_returns_capacity_descriptor() -> None:
    expected = {"profile": "pending-network-response-compressed-body-storage-plan-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_pending_response_body_storage_plan",
        return_value=expected,
    ) as mock_plan:
        result = pending_response_body_storage_plan(
            expected_pending_response_count=10_000_000_000,
            average_body_bytes=131_072,
            text_body_rate=0.75,
            text_compression_ratio=0.25,
            binary_compression_ratio=0.95,
            shard_count=2048,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_pending_response_count=10_000_000_000,
        average_body_bytes=131_072,
        text_body_rate=0.75,
        text_compression_ratio=0.25,
        binary_compression_ratio=0.95,
        shard_count=2048,
    )


def test_zstd_dictionary_training_plan_route_returns_capacity_descriptor() -> None:
    expected = {"profile": "zstd-dictionary-training-capacity-plan-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_zstd_dictionary_training_plan",
        return_value=expected,
    ) as mock_plan:
        result = zstd_dictionary_training_plan(
            expected_compressed_object_count=10_000_000_000,
            average_compressed_body_bytes=32_768,
            dictionary_segment_count=4096,
            samples_per_dictionary=10_000,
            average_sample_bytes=8192,
            target_dictionary_bytes=131_072,
            dictionary_rotation_days=30,
            mapping_row_bytes=96,
            expected_dictionary_compression_savings_rate=0.12,
            shard_count=2048,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_compressed_object_count=10_000_000_000,
        average_compressed_body_bytes=32_768,
        dictionary_segment_count=4096,
        samples_per_dictionary=10_000,
        average_sample_bytes=8192,
        target_dictionary_bytes=131_072,
        dictionary_rotation_days=30,
        mapping_row_bytes=96,
        expected_dictionary_compression_savings_rate=0.12,
        shard_count=2048,
    )


def test_zstd_dictionary_training_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_captures.capture_zstd_dictionary_training_plan",
        side_effect=ValueError("dictionary_segment_count must be >= 1"),
    ):
        try:
            zstd_dictionary_training_plan(dictionary_segment_count=0)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert getattr(exc, "detail", None) == "dictionary_segment_count must be >= 1"
            return
    raise AssertionError("expected HTTPException")


def test_payload_chunk_dedupe_capacity_plan_route_returns_capacity_descriptor() -> None:
    expected = {"profile": "restic-inspired-payload-chunk-dedupe-capacity-plan-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_payload_chunk_dedupe_capacity_plan",
        return_value=expected,
    ) as mock_plan:
        result = payload_chunk_dedupe_capacity_plan(
            expected_payload_object_count=100_000_000_000,
            average_payload_bytes=65_536,
            revisit_skip_rate=0.7,
            average_chunk_bytes=524_288,
            chunk_dedup_ratio=0.3,
            pack_file_bytes=16_777_216,
            pack_header_bytes=4_096,
            chunk_index_row_bytes=96,
            shard_count=2048,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_payload_object_count=100_000_000_000,
        average_payload_bytes=65_536,
        revisit_skip_rate=0.7,
        average_chunk_bytes=524_288,
        chunk_dedup_ratio=0.3,
        pack_file_bytes=16_777_216,
        pack_header_bytes=4_096,
        chunk_index_row_bytes=96,
        shard_count=2048,
    )


def test_payload_chunk_dedupe_capacity_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_captures.capture_payload_chunk_dedupe_capacity_plan",
        side_effect=ValueError("average_chunk_bytes must be >= 1"),
    ):
        try:
            payload_chunk_dedupe_capacity_plan(average_chunk_bytes=0)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert getattr(exc, "detail", None) == "average_chunk_bytes must be >= 1"
            return
    raise AssertionError("expected HTTPException")


def test_tier_readiness_plan_route_returns_capacity_descriptor() -> None:
    expected = {"profile": "clueweb22-inspired-capture-tier-readiness-plan-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_tier_readiness_plan",
        return_value=expected,
    ) as mock_plan:
        result = tier_readiness_plan(
            expected_capture_count=100_000_000_000,
            tier_b_bytes_per_capture=8_192,
            tier_a_bytes_per_capture_addition=32_768,
            tier_l_bytes_per_capture_addition=524_288,
            tier_a_promotion_rate=0.02,
            tier_l_promotion_rate=0.001,
            shard_count=2048,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_capture_count=100_000_000_000,
        tier_b_bytes_per_capture=8_192,
        tier_a_bytes_per_capture_addition=32_768,
        tier_l_bytes_per_capture_addition=524_288,
        tier_a_promotion_rate=0.02,
        tier_l_promotion_rate=0.001,
        shard_count=2048,
    )


def test_tier_readiness_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_captures.capture_tier_readiness_plan",
        side_effect=ValueError("tier_b_bytes_per_capture must be >= 1"),
    ):
        try:
            tier_readiness_plan(tier_b_bytes_per_capture=0)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert getattr(exc, "detail", None) == "tier_b_bytes_per_capture must be >= 1"
            return
    raise AssertionError("expected HTTPException")


def test_derived_corpus_capacity_plan_route_returns_capacity_descriptor() -> None:
    expected = {"profile": "common-crawl-inspired-capture-derived-corpus-capacity-plan-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_derived_corpus_capacity_plan",
        return_value=expected,
    ) as mock_plan:
        result = derived_corpus_capacity_plan(
            expected_capture_count=100_000_000_000,
            wat_bytes_per_capture=8_192,
            wet_bytes_per_capture=4_096,
            derived_corpus_coverage_rate=0.05,
            derived_corpus_index_row_bytes=64,
            regeneration_compute_bytes_per_capture=65_536,
            expected_on_demand_regeneration_rate=0.01,
            shard_count=2048,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_capture_count=100_000_000_000,
        wat_bytes_per_capture=8_192,
        wet_bytes_per_capture=4_096,
        derived_corpus_coverage_rate=0.05,
        derived_corpus_index_row_bytes=64,
        regeneration_compute_bytes_per_capture=65_536,
        expected_on_demand_regeneration_rate=0.01,
        shard_count=2048,
    )


def test_derived_corpus_capacity_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_captures.capture_derived_corpus_capacity_plan",
        side_effect=ValueError("derived_corpus_coverage_rate must be >= 0 and <= 1"),
    ):
        try:
            derived_corpus_capacity_plan(derived_corpus_coverage_rate=1.5)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert getattr(exc, "detail", None) == "derived_corpus_coverage_rate must be >= 0 and <= 1"
            return
    raise AssertionError("expected HTTPException")


def test_system_storage_envelope_summary_route_returns_aggregate_descriptor() -> None:
    expected = {"profile": "webarchiver-system-storage-envelope-summary-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_system_storage_envelope_summary",
        return_value=expected,
    ) as mock_plan:
        result = system_storage_envelope_summary(
            expected_capture_count=100_000_000_000,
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

    assert result == expected
    mock_plan.assert_called_once()


def test_system_storage_envelope_summary_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_captures.capture_system_storage_envelope_summary",
        side_effect=ValueError("expected_capture_count must be >= 1"),
    ):
        try:
            system_storage_envelope_summary(expected_capture_count=0)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert getattr(exc, "detail", None) == "expected_capture_count must be >= 1"
            return
    raise AssertionError("expected HTTPException")


def test_retention_compliance_lifecycle_plan_route_returns_descriptor() -> None:
    expected = {"profile": "premis-gdpr-dmca-inspired-capture-retention-compliance-lifecycle-plan-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_retention_compliance_lifecycle_plan",
        return_value=expected,
    ) as mock_plan:
        result = retention_compliance_lifecycle_plan(
            expected_capture_count=100_000_000_000,
            baseline_retention_years=10,
            expected_legal_hold_rate=0.001,
            expected_user_redaction_request_rate=0.001,
            expected_dmca_takedown_rate=0.0005,
            redaction_index_row_bytes=192,
            legal_hold_row_bytes=160,
            retention_decision_log_row_bytes=128,
            shard_count=1024,
        )

    assert result == expected
    mock_plan.assert_called_once()


def test_retention_compliance_lifecycle_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_captures.capture_retention_compliance_lifecycle_plan",
        side_effect=ValueError("expected_legal_hold_rate must be >= 0 and <= 1"),
    ):
        try:
            retention_compliance_lifecycle_plan(expected_legal_hold_rate=1.5)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert getattr(exc, "detail", None) == "expected_legal_hold_rate must be >= 0 and <= 1"
            return
    raise AssertionError("expected HTTPException")


def test_payload_fixity_sample_plan_route_returns_capacity_descriptor() -> None:
    expected = {"profile": "bagit-warcio-inspired-payload-fixity-sample-plan-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_payload_fixity_sample_plan",
        return_value=expected,
    ) as mock_plan:
        result = payload_fixity_sample_plan(
            expected_payload_object_count=1_000_000_000,
            daily_sample_rate=0.001,
            rolling_rescan_interval_days=365,
            average_payload_bytes=65_536,
            average_manifest_row_bytes=160,
            shard_count=1024,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_payload_object_count=1_000_000_000,
        daily_sample_rate=0.001,
        rolling_rescan_interval_days=365,
        average_payload_bytes=65_536,
        average_manifest_row_bytes=160,
        shard_count=1024,
    )


def test_payload_fixity_sample_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_captures.capture_payload_fixity_sample_plan",
        side_effect=ValueError("daily_sample_rate must be between 0 and 1"),
    ):
        try:
            payload_fixity_sample_plan(daily_sample_rate=1.1)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert getattr(exc, "detail", None) == "daily_sample_rate must be between 0 and 1"
            return
    raise AssertionError("expected HTTPException")


def test_payload_fixity_sample_profile_route_delegates_to_lifecycle_service() -> None:
    expected = {"profile": "bagit-warcio-inspired-payload-fixity-sample-profile-v1"}
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_payload_fixity_sample_profile",
        return_value=expected,
    ) as profile:
        result = payload_fixity_sample_profile(
            daily_sample_rate=0.25,
            rolling_rescan_interval_days=30,
            sample_day="2026-05-23",
            sample_seed="route-seed",
            digest_prefix_length=12,
            limit=25,
            db=db,
        )

    assert result == expected
    profile.assert_called_once_with(
        db,
        daily_sample_rate=0.25,
        rolling_rescan_interval_days=30,
        sample_day="2026-05-23",
        sample_seed="route-seed",
        digest_prefix_length=12,
        limit=25,
    )


def test_payload_fixity_sample_profile_route_rejects_invalid_inputs() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_payload_fixity_sample_profile",
        side_effect=ValueError("limit must be non-negative"),
    ):
        try:
            payload_fixity_sample_profile(limit=-1, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert getattr(exc, "detail", None) == "limit must be non-negative"
            return
    raise AssertionError("expected HTTPException")


def test_payload_fixity_verifier_profile_route_delegates_to_lifecycle_service() -> None:
    expected = {"profile": "bagit-warcio-inspired-payload-fixity-verifier-profile-v1"}
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_payload_fixity_verifier_profile",
        return_value=expected,
    ) as profile:
        result = payload_fixity_verifier_profile(
            daily_sample_rate=0.25,
            rolling_rescan_interval_days=30,
            sample_day="2026-05-23",
            sample_seed="route-verifier-seed",
            digest_prefix_length=12,
            limit=25,
            max_payload_bytes=2048,
            db=db,
        )

    assert result == expected
    profile.assert_called_once_with(
        db,
        daily_sample_rate=0.25,
        rolling_rescan_interval_days=30,
        sample_day="2026-05-23",
        sample_seed="route-verifier-seed",
        digest_prefix_length=12,
        limit=25,
        max_payload_bytes=2048,
    )


def test_payload_fixity_verifier_profile_route_rejects_invalid_inputs() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_payload_fixity_verifier_profile",
        side_effect=ValueError("max_payload_bytes must be positive"),
    ):
        try:
            payload_fixity_verifier_profile(max_payload_bytes=0, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert getattr(exc, "detail", None) == "max_payload_bytes must be positive"
            return
    raise AssertionError("expected HTTPException")


def test_preservation_replica_quorum_plan_route_returns_capacity_descriptor() -> None:
    expected = {"profile": "lockss-inspired-payload-preservation-replica-quorum-plan-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_preservation_replica_quorum_plan",
        return_value=expected,
    ) as mock_plan:
        result = preservation_replica_quorum_plan(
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

    assert result == expected
    mock_plan.assert_called_once_with(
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


def test_preservation_replica_quorum_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_captures.capture_preservation_replica_quorum_plan",
        side_effect=ValueError("replica_count must be >= 2"),
    ):
        try:
            preservation_replica_quorum_plan(replica_count=1)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert getattr(exc, "detail", None) == "replica_count must be >= 2"
            return
    raise AssertionError("expected HTTPException")


def test_preservation_event_log_capacity_plan_route_returns_capacity_descriptor() -> None:
    expected = {"profile": "premis-archivematica-inspired-preservation-event-log-capacity-plan-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_preservation_event_log_capacity_plan",
        return_value=expected,
    ) as mock_plan:
        result = preservation_event_log_capacity_plan(
            expected_preserved_object_count=1_000_000_000,
            average_events_per_object_per_year=12.0,
            retention_years=10,
            average_event_row_bytes=192,
            agent_count=128,
            average_agent_row_bytes=160,
            event_type_count=16,
            average_event_type_row_bytes=96,
            hot_partition_days=30,
            shard_count=1024,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_preserved_object_count=1_000_000_000,
        average_events_per_object_per_year=12.0,
        retention_years=10,
        average_event_row_bytes=192,
        agent_count=128,
        average_agent_row_bytes=160,
        event_type_count=16,
        average_event_type_row_bytes=96,
        hot_partition_days=30,
        shard_count=1024,
    )


def test_preservation_event_log_capacity_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_captures.capture_preservation_event_log_capacity_plan",
        side_effect=ValueError("retention_years must be >= 1"),
    ):
        try:
            preservation_event_log_capacity_plan(retention_years=0)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert getattr(exc, "detail", None) == "retention_years must be >= 1"
            return
    raise AssertionError("expected HTTPException")


def test_preservation_event_log_record_route_writes_compact_event() -> None:
    db = MagicMock()
    expected = {"profile": "premis-inspired-compact-preservation-event-log-write-v1"}

    with patch(
        "webarchiver.api.routes_captures.record_capture_preservation_event",
        return_value=expected,
    ) as record:
        result = preservation_event_log_record(
            event_type="fixity_check",
            event_outcome="success",
            object_identifier="object-a",
            event_detail_bucket="verified",
            event_id="preservation-event:test-1",
            object_digest="a" * 64,
            payload_digest="a" * 64,
            object_size_bytes=128,
            linking_agent_identifier="agent-a",
            linking_object_identifier="capture:get:7",
            related_capture_kind="get",
            related_capture_id=7,
            artifact_kind="get",
            artifact_id=11,
            db=db,
        )

    assert result == expected
    record.assert_called_once_with(
        db,
        event_type="fixity_check",
        object_identifier="object-a",
        event_outcome="success",
        event_detail_bucket="verified",
        event_id="preservation-event:test-1",
        object_digest="a" * 64,
        payload_digest="a" * 64,
        object_size_bytes=128,
        linking_agent_identifier="agent-a",
        linking_object_identifier="capture:get:7",
        related_capture_kind="get",
        related_capture_id=7,
        artifact_kind="get",
        artifact_id=11,
    )


def test_preservation_event_log_record_route_rejects_invalid_inputs() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_captures.record_capture_preservation_event",
        side_effect=ValueError("object_identifier is required"),
    ):
        try:
            preservation_event_log_record(event_type="fixity_check", object_identifier="", db=db)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert getattr(exc, "detail", None) == "object_identifier is required"
            return
    raise AssertionError("expected HTTPException")


def test_payload_digest_index_key_route_returns_compact_key_descriptor() -> None:
    expected = {"profile": "warc-revisit-payload-digest-index-key-v1"}

    with patch("webarchiver.api.routes_captures.capture_payload_digest_index_key", return_value=expected) as mock_key:
        result = payload_digest_index_key(
            payload_digest="sha256:" + "a" * 64,
            content_length=65_537,
            content_type="text/html",
            shard_count=1024,
        )

    assert result == expected
    mock_key.assert_called_once_with(
        payload_digest="sha256:" + "a" * 64,
        content_length=65_537,
        content_type="text/html",
        shard_count=1024,
    )


def test_payload_digest_index_observation_profile_route_returns_compact_profile() -> None:
    db = MagicMock()
    expected = {"profile": "warc-revisit-payload-digest-index-observation-profile-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_payload_digest_index_observation_profile",
        return_value=expected,
    ) as mock_profile:
        result = payload_digest_index_observation_profile(limit=250, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=250)


def test_content_seen_observation_profile_route_returns_compact_profile() -> None:
    db = MagicMock()
    expected = {"profile": "mercator-warc-revisit-inspired-content-seen-observation-profile-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_content_seen_observation_profile",
        return_value=expected,
    ) as mock_profile:
        result = content_seen_observation_profile(limit=250, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=250)


def test_http_validator_coverage_profile_route_returns_compact_profile() -> None:
    db = MagicMock()
    expected = {"profile": "norconex-nutch-inspired-capture-http-validator-coverage-profile-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_http_validator_coverage_profile",
        return_value=expected,
    ) as mock_profile:
        result = http_validator_coverage_profile(limit=250, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=250)


def test_payload_reuse_observation_profile_route_returns_compact_profile() -> None:
    db = MagicMock()
    expected = {"profile": "warc-revisit-payload-reuse-observation-profile-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_payload_reuse_observation_profile",
        return_value=expected,
    ) as mock_profile:
        result = payload_reuse_observation_profile(limit=250, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=250)


def test_artifact_storage_reference_profile_route_returns_compact_profile() -> None:
    db = MagicMock()
    expected = {"profile": "content-addressed-artifact-reference-profile-v1"}

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_reference_profile",
        return_value=expected,
    ) as mock_profile:
        result = artifact_storage_reference_profile(limit=50, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=50)


def test_artifact_payload_contract_profile_route_returns_compact_profile() -> None:
    db = MagicMock()
    expected = {"profile": "webarchiver-unified-payload-contract-profile-v1"}

    with patch(
        "webarchiver.api.routes_captures.build_artifact_payload_contract_profile",
        return_value=expected,
    ) as mock_profile:
        result = artifact_payload_contract_profile(limit=50, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=50)


def test_artifact_storage_cost_observation_profile_route_returns_compact_profile() -> None:
    db = MagicMock()
    expected = {"profile": "artifact-storage-cost-observation-profile-v1"}

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_cost_observation_profile",
        return_value=expected,
    ) as mock_profile:
        result = artifact_storage_cost_observation_profile(
            limit=50,
            storage_price_usd_per_gib_month=0.023,
            request_price_usd_per_million_operations=0.4,
            inventory_scan_price_usd_per_million_objects=0.0025,
            fixity_read_price_usd_per_gib=0.01,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=50,
        storage_price_usd_per_gib_month=0.023,
        request_price_usd_per_million_operations=0.4,
        inventory_scan_price_usd_per_million_objects=0.0025,
        fixity_read_price_usd_per_gib=0.01,
    )


def test_artifact_storage_price_version_record_route_delegates_payload() -> None:
    db = MagicMock()
    expected = {"profile": "artifact-storage-price-version-record-v1"}

    with patch(
        "webarchiver.api.routes_captures.record_artifact_storage_price_version_ledger",
        return_value=expected,
    ) as mock_record:
        result = artifact_storage_price_version_record(
            {
                "provider": "aws",
                "storage_backend": "s3",
                "storage_class": "standard",
                "region": "us-east-1",
                "price_version": "2026-05",
                "storage_price_usd_per_gib_month": 0.023,
                "request_price_usd_per_million_operations": 0.4,
                "inventory_scan_price_usd_per_million_objects": 0.0025,
                "fixity_read_price_usd_per_gib": 0.01,
                "effective_from": "2026-05-01T00:00:00Z",
                "source": "operator-price-card",
            },
            db=db,
        )

    assert result == expected
    mock_record.assert_called_once_with(
        db,
        provider="aws",
        storage_backend="s3",
        storage_class="standard",
        price_version="2026-05",
        storage_price_usd_per_gib_month=0.023,
        request_price_usd_per_million_operations=0.4,
        inventory_scan_price_usd_per_million_objects=0.0025,
        fixity_read_price_usd_per_gib=0.01,
        currency="USD",
        region="us-east-1",
        effective_from="2026-05-01T00:00:00Z",
        effective_to=None,
        source="operator-price-card",
        status="active",
    )


def test_artifact_storage_price_table_profile_route_returns_bounded_profile() -> None:
    db = MagicMock()
    expected = {"profile": "artifact-storage-price-table-profile-v1"}

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_price_table_profile",
        return_value=expected,
    ) as mock_profile:
        result = artifact_storage_price_table_profile(
            limit=25,
            provider="aws",
            storage_backend="s3",
            storage_class="standard",
            region="us-east-1",
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        provider="aws",
        storage_backend="s3",
        storage_class="standard",
        region="us-east-1",
    )


def test_artifact_storage_billing_reconciliation_record_route_delegates_payload() -> None:
    db = MagicMock()
    expected = {"profile": "artifact-storage-billing-reconciliation-record-v1"}

    with patch(
        "webarchiver.api.routes_captures.record_artifact_storage_billing_reconciliation_ledger",
        return_value=expected,
    ) as mock_record:
        result = artifact_storage_billing_reconciliation_record(
            {
                "provider": "aws",
                "storage_backend": "s3",
                "storage_class": "standard",
                "region": "us-east-1",
                "billing_period_start": "2026-05-01T00:00:00Z",
                "billing_period_end": "2026-06-01T00:00:00Z",
                "provider_billed_cost": 1.23,
                "source": "provider-summary",
                "limit": 25,
            },
            db=db,
        )

    assert result == expected
    mock_record.assert_called_once_with(
        db,
        provider="aws",
        storage_backend="s3",
        storage_class="standard",
        billing_period_start="2026-05-01T00:00:00Z",
        billing_period_end="2026-06-01T00:00:00Z",
        provider_billed_cost=1.23,
        currency="USD",
        region="us-east-1",
        source="provider-summary",
        limit=25,
        use_invoice_line_summaries=False,
    )


def test_artifact_storage_billing_reconciliation_record_route_can_use_invoice_summaries() -> None:
    db = MagicMock()
    expected = {"profile": "artifact-storage-billing-reconciliation-record-v1"}

    with patch(
        "webarchiver.api.routes_captures.record_artifact_storage_billing_reconciliation_ledger",
        return_value=expected,
    ) as mock_record:
        result = artifact_storage_billing_reconciliation_record(
            {
                "provider": "aws",
                "storage_backend": "s3",
                "storage_class": "standard",
                "billing_period_start": "2026-05-01T00:00:00Z",
                "billing_period_end": "2026-06-01T00:00:00Z",
                "use_invoice_line_summaries": True,
            },
            db=db,
        )

    assert result == expected
    mock_record.assert_called_once_with(
        db,
        provider="aws",
        storage_backend="s3",
        storage_class="standard",
        billing_period_start="2026-05-01T00:00:00Z",
        billing_period_end="2026-06-01T00:00:00Z",
        provider_billed_cost=None,
        currency="USD",
        region=None,
        source=None,
        limit=100,
        use_invoice_line_summaries=True,
    )


def test_artifact_storage_billing_reconciliation_profile_route_returns_bounded_profile() -> None:
    db = MagicMock()
    expected = {"profile": "artifact-storage-billing-reconciliation-profile-v1"}

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_billing_reconciliation_profile",
        return_value=expected,
    ) as mock_profile:
        result = artifact_storage_billing_reconciliation_profile(
            limit=25,
            provider="aws",
            status="delta_observed",
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25, provider="aws", status="delta_observed")


def test_artifact_storage_invoice_line_summary_record_route_delegates_payload() -> None:
    db = MagicMock()
    expected = {"profile": "artifact-storage-invoice-line-summary-record-v1"}

    with patch(
        "webarchiver.api.routes_captures.record_artifact_storage_invoice_line_summary_ledger",
        return_value=expected,
    ) as mock_record:
        result = artifact_storage_invoice_line_summary_record(
            {
                "provider": "aws",
                "storage_backend": "s3",
                "storage_class": "standard",
                "region": "us-east-1",
                "billing_period_start": "2026-05-01T00:00:00Z",
                "billing_period_end": "2026-06-01T00:00:00Z",
                "invoice_line_kind": "storage_gib_month",
                "usage_unit": "gib_month",
                "usage_quantity": 12.5,
                "billed_cost": 0.29,
                "invoice_source_identifier": "invoice-raw-2026-05",
                "invoice_line_identifier": "line-001",
                "source": "provider-invoice-export",
            },
            db=db,
        )

    assert result == expected
    mock_record.assert_called_once_with(
        db,
        provider="aws",
        storage_backend="s3",
        storage_class="standard",
        region="us-east-1",
        billing_period_start="2026-05-01T00:00:00Z",
        billing_period_end="2026-06-01T00:00:00Z",
        invoice_line_kind="storage_gib_month",
        usage_unit="gib_month",
        usage_quantity=12.5,
        billed_cost=0.29,
        currency="USD",
        invoice_source_identifier="invoice-raw-2026-05",
        invoice_line_identifier="line-001",
        source="provider-invoice-export",
        line_status="recorded",
    )


def test_artifact_storage_invoice_line_summary_profile_route_returns_bounded_profile() -> None:
    db = MagicMock()
    expected = {"profile": "artifact-storage-invoice-line-summary-profile-v1"}

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_invoice_line_summary_profile",
        return_value=expected,
    ) as mock_profile:
        result = artifact_storage_invoice_line_summary_profile(
            limit=25,
            provider="aws",
            invoice_line_kind="storage_gib_month",
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25, provider="aws", invoice_line_kind="storage_gib_month")


def test_artifact_storage_cost_allocation_record_route_delegates_payload() -> None:
    db = MagicMock()
    expected = {"profile": "artifact-storage-cost-allocation-record-v1"}

    with patch(
        "webarchiver.api.routes_captures.record_artifact_storage_cost_allocation_ledger",
        return_value=expected,
    ) as mock_record:
        result = artifact_storage_cost_allocation_record(
            {
                "cost_scope_kind": "project",
                "cost_scope_identifier": "project-a",
                "allocation_ratio": 0.25,
                "provider": "aws",
                "source": "operator-allocation",
            },
            db=db,
        )

    assert result == expected
    mock_record.assert_called_once_with(
        db,
        cost_scope_kind="project",
        cost_scope_identifier="project-a",
        allocation_ratio=0.25,
        allocation_basis="operator_supplied_ratio",
        reconciliation_key_hash_prefix=None,
        provider="aws",
        billing_period_start=None,
        billing_period_end=None,
        source_cost=None,
        source="operator-allocation",
    )


def test_artifact_storage_cost_allocation_profile_route_returns_bounded_profile() -> None:
    db = MagicMock()
    expected = {"profile": "artifact-storage-cost-allocation-profile-v1"}

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_cost_allocation_profile",
        return_value=expected,
    ) as mock_profile:
        result = artifact_storage_cost_allocation_profile(limit=25, cost_scope_kind="project", provider="aws", db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25, cost_scope_kind="project", provider="aws")


def test_artifact_storage_missing_reference_profile_route_returns_compact_profile() -> None:
    db = MagicMock()
    expected = {"profile": "s3-inventory-ozone-inspired-artifact-missing-reference-profile-v1"}

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_missing_reference_profile",
        return_value=expected,
    ) as mock_profile:
        result = artifact_storage_missing_reference_profile(prefix="get-artifacts/", limit=50, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, prefix="get-artifacts/", limit=50)


def test_artifact_storage_immutable_write_policy_audit_route_returns_metadata_only_audit() -> None:
    db = MagicMock()
    expected = {"profile": "content-addressed-artifact-immutable-write-policy-audit-v1"}

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_immutable_write_policy_audit",
        return_value=expected,
    ) as mock_audit:
        result = artifact_storage_immutable_write_policy_audit(prefix="get-artifacts/", limit=50, db=db)

    assert result == expected
    mock_audit.assert_called_once_with(db, prefix="get-artifacts/", limit=50)


def test_artifact_storage_immutable_write_policy_audit_route_forwards_page_cursor() -> None:
    db = MagicMock()
    expected = {"profile": "content-addressed-artifact-immutable-write-policy-audit-page-v1"}

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_immutable_write_policy_audit_page",
        return_value=expected,
    ) as mock_audit:
        result = artifact_storage_immutable_write_policy_audit(
            prefix="get-artifacts/",
            limit=50,
            cursor="cursor-1",
            paged=True,
            db=db,
        )

    assert result == expected
    mock_audit.assert_called_once_with(db, prefix="get-artifacts/", limit=50, cursor="cursor-1")


def test_artifact_storage_backend_capability_profile_route_returns_profile() -> None:
    expected = {"profile": "artifact-storage-backend-capability-profile-v1"}

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_backend_capability_profile",
        return_value=expected,
    ) as mock_profile:
        result = artifact_storage_backend_capability_profile()

    assert result == expected
    mock_profile.assert_called_once_with()


def test_artifact_storage_object_lock_readiness_profile_route_delegates_to_lifecycle_service() -> None:
    db = MagicMock()
    expected = {"profile": "s3-object-lock-inspired-artifact-retention-readiness-profile-v1"}

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_object_lock_readiness_profile",
        return_value=expected,
    ) as mock_profile:
        result = artifact_storage_object_lock_readiness_profile(limit=25, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25)


def test_artifact_storage_object_lock_readiness_profile_route_maps_invalid_input_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_object_lock_readiness_profile",
        side_effect=ValueError("limit must be non-negative"),
    ):
        try:
            artifact_storage_object_lock_readiness_profile(limit=-1, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert getattr(exc, "detail", None) == "limit must be non-negative"
        else:
            raise AssertionError("expected HTTPException")


def test_artifact_storage_object_lock_verification_profile_route_delegates_to_lifecycle_service() -> None:
    db = MagicMock()
    expected = {"profile": "s3-object-lock-inspired-artifact-retention-verification-profile-v1"}

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_object_lock_verification_profile",
        return_value=expected,
    ) as mock_profile:
        result = artifact_storage_object_lock_verification_profile(prefix="get-artifacts/", limit=25, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, prefix="get-artifacts/", limit=25)


def test_artifact_storage_object_lock_verification_profile_route_maps_invalid_input_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_object_lock_verification_profile",
        side_effect=ValueError("limit must be non-negative"),
    ):
        try:
            artifact_storage_object_lock_verification_profile(limit=-1, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert getattr(exc, "detail", None) == "limit must be non-negative"
        else:
            raise AssertionError("expected HTTPException")


def test_artifact_storage_inventory_audit_plan_route_returns_capacity_plan() -> None:
    expected = {"profile": "s3-inventory-inspired-artifact-storage-inventory-audit-plan-v1"}

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_inventory_audit_plan",
        return_value=expected,
    ) as mock_plan:
        result = artifact_storage_inventory_audit_plan(
            expected_object_count=1_000_000_000,
            average_key_bytes=96,
            inventory_frequency="daily",
            shard_count=1024,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_object_count=1_000_000_000,
        average_key_bytes=96,
        inventory_frequency="daily",
        shard_count=1024,
    )


def test_artifact_storage_inventory_manifest_record_route_writes_compact_ledger() -> None:
    db = MagicMock()
    expected = {"profile": "s3-inventory-inspired-artifact-storage-inventory-manifest-ledger-record-v1"}

    with patch(
        "webarchiver.api.routes_captures.record_artifact_storage_inventory_manifest_run_ledger",
        return_value=expected,
    ) as record:
        result = artifact_storage_inventory_manifest_record(
            manifest_key="inventory/daily.jsonl",
            manifest_format="jsonl",
            prefix="get-artifacts/",
            limit=25,
            max_manifest_bytes=4096,
            max_inventory_rows=500,
            complete_manifest=True,
            worker_id="inventory-worker-a",
            run_id="inventory-run-1",
            db=db,
        )

    assert result == expected
    record.assert_called_once_with(
        db,
        manifest_key="inventory/daily.jsonl",
        manifest_format="jsonl",
        prefix="get-artifacts/",
        limit=25,
        max_manifest_bytes=4096,
        max_inventory_rows=500,
        complete_manifest=True,
        worker_id="inventory-worker-a",
        run_id="inventory-run-1",
    )


def test_artifact_storage_inventory_manifest_record_route_maps_invalid_input_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_captures.record_artifact_storage_inventory_manifest_run_ledger",
        side_effect=ValueError("manifest_key is required"),
    ):
        try:
            artifact_storage_inventory_manifest_record(manifest_key="", db=db)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert getattr(exc, "detail", None) == "manifest_key is required"
        else:
            raise AssertionError("expected HTTPException")


def test_artifact_storage_inventory_manifest_ledger_reconciliation_profile_route_reads_compact_ledger() -> None:
    db = MagicMock()
    expected = {
        "profile": "s3-inventory-inspired-artifact-storage-inventory-manifest-ledger-reconciliation-profile-v1"
    }

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_inventory_manifest_ledger_reconciliation_profile",
        return_value=expected,
    ) as profile:
        result = artifact_storage_inventory_manifest_ledger_reconciliation_profile(limit=25, db=db)

    assert result == expected
    profile.assert_called_once_with(db, limit=25)


def test_artifact_storage_inventory_manifest_ledger_reconciliation_profile_route_maps_invalid_input_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_inventory_manifest_ledger_reconciliation_profile",
        side_effect=ValueError("limit must be between 0 and 10000"),
    ):
        try:
            artifact_storage_inventory_manifest_ledger_reconciliation_profile(limit=-1, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert getattr(exc, "detail", None) == "limit must be between 0 and 10000"
        else:
            raise AssertionError("expected HTTPException")


def test_artifact_storage_ocfl_lifecycle_plan_route_returns_capacity_plan() -> None:
    expected = {"profile": "ocfl-inspired-content-addressed-artifact-lifecycle-plan-v1"}

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_ocfl_lifecycle_plan",
        return_value=expected,
    ) as mock_plan:
        result = artifact_storage_ocfl_lifecycle_plan(
            expected_payload_object_count=1_000_000_000,
            average_payload_bytes=65_536,
            inventory_segment_object_count=1_000_000,
            average_inventory_entry_bytes=192,
            shard_count=1024,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_payload_object_count=1_000_000_000,
        average_payload_bytes=65_536,
        inventory_segment_object_count=1_000_000,
        average_inventory_entry_bytes=192,
        shard_count=1024,
    )


def test_artifact_storage_wacz_fixity_inventory_plan_route_returns_capacity_plan() -> None:
    expected = {"profile": "bagit-wacz-inspired-fixity-inventory-plan-v1"}

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_wacz_fixity_inventory_plan",
        return_value=expected,
    ) as mock_plan:
        result = artifact_storage_wacz_fixity_inventory_plan(
            expected_capture_count=1_000_000_000,
            average_archive_part_payload_bytes=4_294_967_296,
            captures_per_archive_part=10_000,
            average_manifest_path_bytes=96,
            shard_count=1024,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_capture_count=1_000_000_000,
        average_archive_part_payload_bytes=4_294_967_296,
        captures_per_archive_part=10_000,
        average_manifest_path_bytes=96,
        shard_count=1024,
    )


def test_artifact_storage_deletion_plan_route_returns_compact_dry_run_plan() -> None:
    db = MagicMock()
    expected = {"profile": "content-addressed-artifact-deletion-plan-v1"}

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_deletion_plan",
        return_value=expected,
    ) as mock_plan:
        result = artifact_storage_deletion_plan(prefix="get-artifacts/", limit=50, min_age_seconds=86_400, db=db)

    assert result == expected
    mock_plan.assert_called_once_with(db, prefix="get-artifacts/", limit=50, min_age_seconds=86_400)


def test_artifact_storage_deletion_plan_route_forwards_page_cursor() -> None:
    db = MagicMock()
    expected = {"profile": "content-addressed-artifact-deletion-plan-page-v1"}

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_deletion_plan_page",
        return_value=expected,
    ) as mock_plan:
        result = artifact_storage_deletion_plan(
            prefix="get-artifacts/",
            limit=50,
            cursor="cursor-1",
            paged=True,
            min_age_seconds=86_400,
            db=db,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        db,
        prefix="get-artifacts/",
        limit=50,
        cursor="cursor-1",
        min_age_seconds=86_400,
    )


def test_artifact_storage_deletion_approval_route_records_approval_metadata() -> None:
    db = MagicMock()
    plan = {"profile": "content-addressed-artifact-deletion-plan-v1", "plan_id": "artifact-delete-plan:abc123"}
    expected = {"profile": "content-addressed-artifact-deletion-approval-v1"}

    with patch(
        "webarchiver.api.routes_captures.approve_artifact_storage_deletion_plan",
        return_value=expected,
    ) as mock_approve:
        result = artifact_storage_deletion_approval(
            {
                "plan": plan,
                "approved_by": "alice",
                "approval_note": "ticket 42",
                "decision": "approved",
            },
            db=db,
        )

    assert result == expected
    mock_approve.assert_called_once_with(
        db,
        plan,
        approved_by="alice",
        approval_note="ticket 42",
        decision="approved",
    )


def test_artifact_storage_deletion_approval_status_route_returns_latest_decision_profile() -> None:
    db = MagicMock()
    expected = {"profile": "content-addressed-artifact-deletion-approval-status-v1"}

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_deletion_approval_status",
        return_value=expected,
    ) as mock_status:
        result = artifact_storage_deletion_approval_status(plan_id="artifact-delete-plan:abc123", db=db)

    assert result == expected
    mock_status.assert_called_once_with(db, plan_id="artifact-delete-plan:abc123")


def test_artifact_storage_deletion_approval_status_route_forwards_current_plan_digest_precheck() -> None:
    db = MagicMock()
    expected = {
        "profile": "content-addressed-artifact-deletion-approval-status-v1",
        "current_plan_ready_for_delete_gate": True,
    }

    with patch(
        "webarchiver.api.routes_captures.build_artifact_storage_deletion_approval_status",
        return_value=expected,
    ) as mock_status:
        result = artifact_storage_deletion_approval_status(
            plan_id="artifact-delete-plan:abc123",
            current_plan_id="artifact-delete-plan:abc123",
            current_plan_digest="sha256:" + "a" * 64,
            db=db,
        )

    assert result == expected
    mock_status.assert_called_once_with(
        db,
        plan_id="artifact-delete-plan:abc123",
        current_plan={
            "plan_id": "artifact-delete-plan:abc123",
            "plan_digest": "sha256:" + "a" * 64,
        },
    )


def test_artifact_storage_deletion_approval_status_route_rejects_partial_current_plan_precheck() -> None:
    db = MagicMock()

    for current_plan_id, current_plan_digest in (
        ("artifact-delete-plan:abc123", None),
        (None, "sha256:" + "a" * 64),
    ):
        try:
            artifact_storage_deletion_approval_status(
                plan_id="artifact-delete-plan:abc123",
                current_plan_id=current_plan_id,
                current_plan_digest=current_plan_digest,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "current_plan_id and current_plan_digest must be provided together"
        else:
            raise AssertionError("expected 400")


def test_artifact_storage_deletion_approval_route_returns_400_for_invalid_payload() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_captures.approve_artifact_storage_deletion_plan",
        side_effect=ValueError("approved_by is required"),
    ):
        try:
            artifact_storage_deletion_approval({"plan": {}, "approved_by": ""}, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "approved_by is required"
        else:
            raise AssertionError("expected 400")


def test_wacz_package_index_plan_route_returns_capacity_descriptor() -> None:
    expected = {"profile": "wacz-multi-capture-package-index-plan-v1"}

    with patch("webarchiver.api.routes_captures.capture_wacz_package_index_plan", return_value=expected) as mock_plan:
        result = wacz_package_index_plan(
            expected_capture_count=100_000_000_000,
            average_cdxj_record_bytes=220,
            average_page_record_bytes=160,
            captures_per_warc_file=1_000_000,
            shard_count=1024,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_capture_count=100_000_000_000,
        average_cdxj_record_bytes=220,
        average_page_record_bytes=160,
        captures_per_warc_file=1_000_000,
        shard_count=1024,
    )


def test_wacz_cdxj_shard_index_plan_route_returns_capacity_descriptor() -> None:
    expected = {"profile": "pywb-outbackcdx-inspired-wacz-cdxj-shard-index-plan-v1"}

    with patch("webarchiver.api.routes_captures.capture_wacz_cdxj_shard_index_plan", return_value=expected) as mock_plan:
        result = wacz_cdxj_shard_index_plan(
            expected_capture_count=100_000_000_000,
            average_cdxj_record_bytes=220,
            average_urlkey_bytes=64,
            shard_count=4096,
            latest_pointer_rate=0.2,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_capture_count=100_000_000_000,
        average_cdxj_record_bytes=220,
        average_urlkey_bytes=64,
        shard_count=4096,
        latest_pointer_rate=0.2,
    )


def test_warc_segment_index_plan_route_returns_capacity_descriptor() -> None:
    expected = {"profile": "warcio-outbackcdx-inspired-warc-segment-index-plan-v1"}

    with patch("webarchiver.api.routes_captures.capture_warc_segment_index_plan", return_value=expected) as mock_plan:
        result = warc_segment_index_plan(
            expected_capture_count=100_000_000_000,
            average_records_per_capture=2,
            captures_per_warc_segment=1_000_000,
            average_segment_locator_row_bytes=144,
            shard_count=4096,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_capture_count=100_000_000_000,
        average_records_per_capture=2,
        captures_per_warc_segment=1_000_000,
        average_segment_locator_row_bytes=144,
        shard_count=4096,
    )


def test_warc_segment_index_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_captures.capture_warc_segment_index_plan",
        side_effect=ValueError("captures_per_warc_segment must be >= 1"),
    ):
        try:
            warc_segment_index_plan(captures_per_warc_segment=0)
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "captures_per_warc_segment must be >= 1"
        else:
            raise AssertionError("expected HTTPException")


def test_wacz_multi_capture_build_manifest_plan_route_returns_metadata_only_plan() -> None:
    db = MagicMock()
    expected = {"profile": "bagit-wacz-inspired-multi-capture-build-manifest-plan-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_wacz_multi_capture_build_manifest_plan",
        return_value=expected,
    ) as mock_plan:
        result = wacz_multi_capture_build_manifest_plan(
            limit=50,
            captures_per_warc_file=10_000,
            max_warc_file_payload_bytes=5_000_000_000,
            db=db,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        db,
        limit=50,
        captures_per_warc_file=10_000,
        max_warc_file_payload_bytes=5_000_000_000,
    )


def test_wacz_multi_capture_build_manifest_plan_route_rejects_invalid_byte_limit() -> None:
    client = TestClient(create_app())

    response = client.get("/api/captures/wacz-multi-capture-build-manifest-plan?max_warc_file_payload_bytes=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "max_warc_file_payload_bytes must be >= 1"}


def test_wacz_integrity_profile_route_validates_exported_wacz_payload() -> None:
    db = MagicMock()
    expected = {"profile": "py-wacz-inspired-wacz-integrity-profile-v1"}

    with (
        patch("webarchiver.api.routes_captures.build_capture_wacz", return_value=b"wacz-bytes") as mock_build,
        patch("webarchiver.api.routes_captures.capture_wacz_integrity_profile", return_value=expected) as mock_profile,
    ):
        result = export_capture_wacz_integrity_profile("get", 7, db=db)

    assert result == expected
    mock_build.assert_called_once_with(db, capture_kind="get", capture_id=7)
    mock_profile.assert_called_once_with(b"wacz-bytes")


def test_revisit_candidate_profile_route_returns_compact_capture_profile() -> None:
    db = MagicMock()
    expected = {"profile": "warc-revisit-candidate-profile-v1"}

    with patch("webarchiver.api.routes_captures.capture_revisit_candidate_profile", return_value=expected) as mock_profile:
        result = export_capture_revisit_candidate_profile("get", 7, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, capture_kind="get", capture_id=7, limit=5)


def test_revisit_candidate_profile_route_forwards_limit() -> None:
    db = MagicMock()
    expected = {"profile": "warc-revisit-candidate-profile-v1"}

    with patch("webarchiver.api.routes_captures.capture_revisit_candidate_profile", return_value=expected) as mock_profile:
        result = export_capture_revisit_candidate_profile("get", 7, limit=11, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, capture_kind="get", capture_id=7, limit=11)


def test_revisit_candidate_profile_route_returns_400_for_invalid_limit() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_captures.capture_revisit_candidate_profile",
        side_effect=ValueError("limit must be >= 1"),
    ):
        try:
            export_capture_revisit_candidate_profile("get", 7, limit=0, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "limit must be >= 1"
        else:
            raise AssertionError("expected 400")


def test_revisit_candidate_profile_route_returns_404_when_capture_is_missing() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_captures.capture_revisit_candidate_profile", return_value=None):
        try:
            export_capture_revisit_candidate_profile("get", 404, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
        else:
            raise AssertionError("expected 404")


def test_list_captures_returns_items_without_workspace_id() -> None:
    get_item = type(
        "GetCaptureRow",
        (),
        {
            "id": 1,
            "final_url": "https://example.com/get",
            "http_status": 200,
            "finished_at": None,
            "script_id": 7,
            "artifact_id": 5,
            "content_type_code": 10,
        },
    )()
    post_item = type(
        "PostCaptureRow",
        (),
        {
            "id": 2,
            "final_url": "https://example.com/post",
            "http_status": 201,
            "finished_at": None,
            "script_id": 8,
            "request_artifact_id": 6,
            "response_artifact_id": 9,
            "content_type_code": 11,
        },
    )()
    db = MagicMock()
    db.query.return_value.filter.return_value.order_by.return_value.limit.return_value.all.side_effect = [[get_item], [post_item]]

    result = list_captures(db=db)

    assert result["items"] == [
        {
            "id": 1,
            "kind": "get",
            "final_url": "https://example.com/get",
            "http_status": 200,
            "captured_at": None,
            "script_id": 7,
            "artifact_id": 5,
            "content_type_code": 10,
        },
        {
            "id": 2,
            "kind": "post",
            "final_url": "https://example.com/post",
            "http_status": 201,
            "captured_at": None,
            "script_id": 8,
            "request_artifact_id": 6,
            "response_artifact_id": 9,
            "content_type_code": 11,
        },
    ]


def test_execute_capture_calls_service_without_workspace_id() -> None:
    db = MagicMock()
    expected = {"capture_id": 9}

    with patch("webarchiver.api.routes_captures.service.capture_url", return_value=expected) as mock_capture:
        result = execute_capture({"url": "https://example.com"}, db=db)

    assert result == expected
    mock_capture.assert_called_once_with(db, url="https://example.com")


def test_execute_capture_passes_selected_proxy_id() -> None:
    db = MagicMock()
    expected = {"capture_id": 9}

    with patch("webarchiver.api.routes_captures.service.capture_url", return_value=expected) as mock_capture:
        result = execute_capture({"url": "https://example.com", "proxy_id": 4}, db=db)

    assert result == expected
    mock_capture.assert_called_once_with(db, url="https://example.com", proxy_id=4)


def test_execute_capture_accepts_null_proxy_id_from_ui() -> None:
    client = TestClient(create_app())
    expected = {"capture_id": 9}

    with patch("webarchiver.api.routes_captures.service.capture_url", return_value=expected) as mock_capture:
        response = client.post("/api/captures/execute", json={"url": "https://example.com", "proxy_id": None})

    assert response.status_code == 200
    assert response.json() == expected
    mock_capture.assert_called_once_with(ANY, url="https://example.com")


def test_get_capture_returns_payload_without_workspace_id() -> None:
    capture = type(
        "GetCaptureRow",
        (),
        {
            "id": 7,
            "final_url": "https://example.com/get",
            "http_status": 200,
            "finished_at": None,
            "script_id": 3,
            "session_credential_id": None,
            "content_type_code": 12,
            "artifact_id": 99,
        },
    )()
    script = type("Script", (), {"script_path": "scripts/example.py"})()
    capture_query = MagicMock()
    capture_query.filter.return_value.one_or_none.return_value = capture
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    db = MagicMock()
    db.query.side_effect = [capture_query, script_query]

    result = get_capture("get", 7, db=db)

    assert result == {
        "id": 7,
        "kind": "get",
        "final_url": "https://example.com/get",
        "http_status": 200,
        "captured_at": None,
        "script_id": 3,
        "script_path": "scripts/example.py",
        "used_session_reuse": False,
        "content_type_code": 12,
        "artifact_id": 99,
    }


def test_render_capture_calls_service_without_workspace_id() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_captures.service.render_capture", return_value="<html>ok</html>") as mock_render:
        result = render_capture("get", 7, db=db)

    assert result == "<html>ok</html>"
    mock_render.assert_called_once_with(db, capture_kind="get", capture_id=7)


def test_capture_manifest_returns_page_manifest_without_workspace_id() -> None:
    db = MagicMock()
    expected = {"capture": {"id": 7}, "artifacts": [], "replay": {"replay_ready": False}}

    with patch("webarchiver.api.routes_captures.build_capture_manifest", return_value=expected) as mock_manifest:
        result = capture_manifest("get", 7, db=db)

    assert result == expected
    mock_manifest.assert_called_once_with(db, capture_kind="get", capture_id=7)


def test_capture_dependency_index_returns_replay_interpretation_without_full_export_package() -> None:
    db = MagicMock()
    expected = {
        "capture": {"kind": "get", "id": 7},
        "dependency_indexes": [{"artifact_id": 99, "index": {"dependencies": []}}],
        "dependency_qa": {"status": "passed"},
    }

    with patch("webarchiver.api.routes_captures.build_capture_dependency_index", return_value=expected) as mock_index:
        result = capture_dependency_index("get", 7, db=db)

    assert result == expected
    mock_index.assert_called_once_with(db, capture_kind="get", capture_id=7)


def test_export_capture_package_returns_manifest_package_without_workspace_id() -> None:
    db = MagicMock()
    expected = {"package_kind": "capture_export", "manifest": {"capture": {"id": 7}}}

    with patch("webarchiver.api.routes_captures.build_capture_export_package", return_value=expected) as mock_export:
        result = export_capture_package("get", 7, db=db)

    assert result == expected
    mock_export.assert_called_once_with(db, capture_kind="get", capture_id=7)


def test_export_capture_warc_returns_warc_response() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_captures.build_capture_warc", return_value=b"WARC/1.1\r\n") as mock_export:
        result = export_capture_warc("get", 7, db=db)

    assert result.body == b"WARC/1.1\r\n"
    assert result.media_type == "application/warc"
    assert result.headers["content-disposition"] == 'attachment; filename="capture-get-7.warc"'
    mock_export.assert_called_once_with(db, capture_kind="get", capture_id=7)


def test_export_capture_wacz_returns_wacz_response() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_captures.build_capture_wacz", return_value=b"PK\x03\x04") as mock_export:
        result = export_capture_wacz("get", 7, db=db)

    assert result.body == b"PK\x03\x04"
    assert result.media_type == "application/wacz"
    assert result.headers["content-disposition"] == 'attachment; filename="capture-get-7.wacz"'
    mock_export.assert_called_once_with(db, capture_kind="get", capture_id=7)


def test_capture_manifest_returns_404_for_missing_capture() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_captures.build_capture_manifest", return_value=None):
        try:
            capture_manifest("get", 404, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "capture not found"
        else:
            raise AssertionError("expected 404")


def test_capture_dependency_index_returns_404_for_missing_capture() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_captures.build_capture_dependency_index", return_value=None):
        try:
            capture_dependency_index("get", 404, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "capture not found"
        else:
            raise AssertionError("expected 404")
