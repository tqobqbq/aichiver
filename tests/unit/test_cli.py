from __future__ import annotations

from datetime import UTC, datetime
import json
import sys
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest

from webarchiver.main import (
    apply_search_index_worker_fleet_target_kubernetes_scale,
    apply_search_index_worker_fleet_target_kubernetes_scale_control_loop,
    build_parser,
    check_search_index_worker_fleet_target_kubernetes_scale_rbac,
    deliver_next_frontier_worker_lease_liveness_notification,
    deliver_next_frontier_ready_queue_lag_notification,
    deliver_next_generated_site_crawler_payload_quality_alert_notification,
    frontier_ready_queue_lag_notification_webhook_readiness_profile,
    frontier_worker_lease_liveness_notification_webhook_readiness_profile,
    generated_site_crawler_payload_quality_alert_notification_webhook_readiness_profile,
    main,
    run_artifact_storage_deletion_plan_page_daemon,
    run_artifact_storage_fixity_sample_daemon,
    run_artifact_storage_missing_reference_daemon,
    run_artifact_storage_object_lock_readiness_daemon,
    run_artifact_storage_payload_fixity_verifier_daemon,
    run_artifact_storage_payload_fixity_work_item_reclaim_daemon,
    run_artifact_storage_payload_fixity_work_item_verifier_daemon,
    run_background_maintenance_daemon,
    run_frontier_ready_queue_lag_notification_worker_daemon,
    run_frontier_worker_lease_liveness_notification_worker_daemon,
    run_frontier_worker_daemon,
    run_generated_site_crawler_frontier_payload_extraction_writer_daemon,
    run_generated_site_crawler_payload_quality_alert_notification_worker_daemon,
    run_generated_learning_snapshot_export_worker_daemon,
    run_generated_prompt_model_offline_replay_worker_daemon,
    run_generated_site_crawler_schedule_worker_daemon,
    run_generated_site_crawler_selector_drift_repair_planner_daemon,
    run_search_index_alert_notification_delivery_daemon,
    run_search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon,
    run_search_index_worker_fleet_target_applier_daemon,
    run_search_index_work_item_daemon,
    run_search_indexer_daemon,
    search_index_work_item_alert_notification_webhook_readiness_profile,
    search_index_worker_fleet_target_kubernetes_scale_control_loop_apply,
    search_index_worker_fleet_target_kubernetes_scale_control_loop_profile,
    search_index_worker_fleet_target_kubernetes_scale_current_profile,
    search_index_worker_fleet_target_kubernetes_scale_reconciliation_profile,
    search_index_worker_fleet_target_kubernetes_scale_readiness_profile,
)
from webarchiver.settings import Settings


def test_parser_includes_bootstrap_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["bootstrap"])

    assert args.command == "bootstrap"


def test_parser_includes_ai_provider_status_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["ai-provider-status"])

    assert args.command == "ai-provider-status"


def test_parser_includes_ai_provider_smoke_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["ai-provider-smoke"])

    assert args.command == "ai-provider-smoke"


def test_parser_includes_ai_response_cache_maintenance_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "ai-response-cache-maintenance",
            "--cache-dir",
            "/tmp/cache",
            "--ttl-seconds",
            "3600",
            "--max-entry-bytes",
            "262144",
            "--limit",
            "25",
            "--apply",
        ]
    )

    assert args.command == "ai-response-cache-maintenance"
    assert args.cache_dir == "/tmp/cache"
    assert args.ttl_seconds == 3600
    assert args.max_entry_bytes == 262144
    assert args.limit == 25
    assert args.apply is True


def test_parser_includes_generated_prompt_model_offline_replay_worker_daemon() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "generated-prompt-model-offline-replay-worker-daemon",
            "--worker-id",
            "offline-worker-a",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "120",
            "--min-pass-rate",
            "0.9",
            "--no-complete",
            "--max-ticks",
            "1",
        ]
    )

    assert args.command == "generated-prompt-model-offline-replay-worker-daemon"
    assert args.worker_id == "offline-worker-a"
    assert args.tick_interval_seconds == 0.5
    assert args.visibility_timeout_seconds == 120
    assert args.min_pass_rate == 0.9
    assert args.no_complete is True
    assert args.max_ticks == 1


def test_parser_includes_generated_learning_snapshot_export_worker_daemon() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "generated-learning-snapshot-export-worker-daemon",
            "--worker-id",
            "snapshot-worker-a",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "120",
            "--no-complete",
            "--max-ticks",
            "1",
        ]
    )

    assert args.command == "generated-learning-snapshot-export-worker-daemon"
    assert args.worker_id == "snapshot-worker-a"
    assert args.tick_interval_seconds == 0.5
    assert args.visibility_timeout_seconds == 120
    assert args.no_complete is True
    assert args.max_ticks == 1


def test_parser_includes_productization_gate_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["productization-gate"])

    assert args.command == "productization-gate"


def test_parser_includes_generate_secret_key_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["generate-secret-key"])

    assert args.command == "generate-secret-key"


def test_parser_includes_readiness_snapshot_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["readiness-snapshot"])

    assert args.command == "readiness-snapshot"


def test_parser_includes_background_maintenance_daemon_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["background-maintenance-daemon", "--max-run-seconds", "0.1"])

    assert args.command == "background-maintenance-daemon"
    assert args.max_run_seconds == 0.1
    assert args.respect_enabled_env is False


def test_parser_includes_storage_audit_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["storage-audit", "--prefix", "get-artifacts/", "--limit", "5"])

    assert args.command == "storage-audit"
    assert args.prefix == "get-artifacts/"
    assert args.limit == 5
    assert args.delete is False
    assert args.reference_profile is False


def test_parser_includes_storage_reference_profile_mode() -> None:
    parser = build_parser()

    args = parser.parse_args(["storage-audit", "--reference-profile", "--limit", "5"])

    assert args.command == "storage-audit"
    assert args.reference_profile is True
    assert args.delete is False
    assert args.limit == 5


def test_parser_includes_storage_payload_contract_profile_mode() -> None:
    parser = build_parser()

    args = parser.parse_args(["storage-audit", "--payload-contract-profile", "--limit", "5"])

    assert args.command == "storage-audit"
    assert args.payload_contract_profile is True
    assert args.delete is False
    assert args.limit == 5


def test_parser_includes_storage_cost_observation_profile_mode() -> None:
    parser = build_parser()

    args = parser.parse_args([
        "storage-audit",
        "--cost-observation-profile",
        "--limit",
        "5",
        "--storage-price-usd-per-gib-month",
        "0.023",
        "--request-price-usd-per-million-operations",
        "0.4",
        "--inventory-scan-price-usd-per-million-objects",
        "0.0025",
        "--fixity-read-price-usd-per-gib",
        "0.01",
    ])

    assert args.command == "storage-audit"
    assert args.cost_observation_profile is True
    assert args.delete is False
    assert args.limit == 5
    assert args.storage_price_usd_per_gib_month == 0.023
    assert args.request_price_usd_per_million_operations == 0.4
    assert args.inventory_scan_price_usd_per_million_objects == 0.0025
    assert args.fixity_read_price_usd_per_gib == 0.01


def test_parser_includes_storage_price_version_record_mode() -> None:
    parser = build_parser()

    args = parser.parse_args([
        "storage-audit",
        "--storage-price-version-record",
        "--storage-price-provider",
        "aws",
        "--storage-price-backend",
        "s3",
        "--storage-price-class",
        "standard",
        "--storage-price-region",
        "us-east-1",
        "--storage-price-version",
        "2026-05",
        "--storage-price-usd-per-gib-month",
        "0.023",
        "--request-price-usd-per-million-operations",
        "0.4",
        "--inventory-scan-price-usd-per-million-objects",
        "0.0025",
        "--fixity-read-price-usd-per-gib",
        "0.01",
    ])

    assert args.command == "storage-audit"
    assert args.storage_price_version_record is True
    assert args.storage_price_provider == "aws"
    assert args.storage_price_backend == "s3"
    assert args.storage_price_class == "standard"
    assert args.storage_price_version == "2026-05"


def test_parser_includes_storage_billing_reconciliation_record_mode() -> None:
    parser = build_parser()

    args = parser.parse_args([
        "storage-audit",
        "--storage-billing-reconciliation-record",
        "--storage-price-provider",
        "aws",
        "--storage-price-backend",
        "s3",
        "--storage-price-class",
        "standard",
        "--storage-billing-period-start",
        "2026-05-01T00:00:00Z",
        "--storage-billing-period-end",
        "2026-06-01T00:00:00Z",
        "--storage-provider-billed-cost",
        "1.23",
    ])

    assert args.command == "storage-audit"
    assert args.storage_billing_reconciliation_record is True
    assert args.storage_price_provider == "aws"
    assert args.storage_provider_billed_cost == 1.23
    assert args.storage_billing_use_invoice_line_summaries is False


def test_parser_includes_storage_billing_invoice_summary_reconciliation_mode() -> None:
    parser = build_parser()

    args = parser.parse_args([
        "storage-audit",
        "--storage-billing-reconciliation-record",
        "--storage-price-provider",
        "aws",
        "--storage-price-backend",
        "s3",
        "--storage-price-class",
        "standard",
        "--storage-billing-period-start",
        "2026-05-01T00:00:00Z",
        "--storage-billing-period-end",
        "2026-06-01T00:00:00Z",
        "--storage-billing-use-invoice-line-summaries",
    ])

    assert args.command == "storage-audit"
    assert args.storage_billing_reconciliation_record is True
    assert args.storage_provider_billed_cost is None
    assert args.storage_billing_use_invoice_line_summaries is True


def test_parser_includes_storage_invoice_line_summary_record_mode() -> None:
    parser = build_parser()

    args = parser.parse_args([
        "storage-audit",
        "--storage-invoice-line-summary-record",
        "--storage-price-provider",
        "aws",
        "--storage-price-backend",
        "s3",
        "--storage-price-class",
        "standard",
        "--storage-billing-period-start",
        "2026-05-01T00:00:00Z",
        "--storage-billing-period-end",
        "2026-06-01T00:00:00Z",
        "--storage-invoice-line-kind",
        "storage_gib_month",
        "--storage-invoice-usage-unit",
        "gib_month",
        "--storage-invoice-usage-quantity",
        "12.5",
        "--storage-invoice-billed-cost",
        "0.29",
        "--storage-invoice-line-identifier",
        "line-001",
    ])

    assert args.command == "storage-audit"
    assert args.storage_invoice_line_summary_record is True
    assert args.storage_price_provider == "aws"
    assert args.storage_invoice_line_kind == "storage_gib_month"
    assert args.storage_invoice_usage_quantity == 12.5
    assert args.storage_invoice_billed_cost == 0.29
    assert args.storage_invoice_line_identifier == "line-001"


def test_parser_includes_storage_cost_allocation_record_mode() -> None:
    parser = build_parser()

    args = parser.parse_args([
        "storage-audit",
        "--storage-cost-allocation-record",
        "--storage-cost-scope-kind",
        "project",
        "--storage-cost-scope-identifier",
        "project-alpha",
        "--storage-allocation-ratio",
        "0.25",
        "--storage-reconciliation-key-hash-prefix",
        "abc123",
        "--storage-allocation-basis",
        "operator_supplied_ratio",
    ])

    assert args.command == "storage-audit"
    assert args.storage_cost_allocation_record is True
    assert args.storage_cost_scope_kind == "project"
    assert args.storage_cost_scope_identifier == "project-alpha"
    assert args.storage_allocation_ratio == 0.25
    assert args.storage_reconciliation_key_hash_prefix == "abc123"
    assert args.storage_allocation_basis == "operator_supplied_ratio"


def test_parser_includes_storage_missing_reference_profile_mode() -> None:
    parser = build_parser()

    args = parser.parse_args(["storage-audit", "--missing-reference-profile", "--prefix", "get-artifacts/", "--limit", "5"])

    assert args.command == "storage-audit"
    assert args.missing_reference_profile is True
    assert args.prefix == "get-artifacts/"
    assert args.delete is False
    assert args.limit == 5


def test_parser_includes_storage_backend_capability_profile_mode() -> None:
    parser = build_parser()

    args = parser.parse_args(["storage-audit", "--backend-capability-profile"])

    assert args.command == "storage-audit"
    assert args.backend_capability_profile is True
    assert args.delete is False


def test_parser_includes_storage_object_lock_verification_profile_mode() -> None:
    parser = build_parser()

    args = parser.parse_args(
        ["storage-audit", "--object-lock-verification-profile", "--prefix", "get-artifacts/", "--limit", "5"]
    )

    assert args.command == "storage-audit"
    assert args.object_lock_verification_profile is True
    assert args.prefix == "get-artifacts/"
    assert args.limit == 5
    assert args.delete is False


def test_parser_includes_storage_ocfl_lifecycle_plan_mode() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "storage-audit",
            "--ocfl-lifecycle-plan",
            "--expected-payload-object-count",
            "1000000000",
            "--average-payload-bytes",
            "65536",
            "--inventory-segment-object-count",
            "1000000",
            "--average-inventory-entry-bytes",
            "192",
            "--shard-count",
            "1024",
        ]
    )

    assert args.command == "storage-audit"
    assert args.ocfl_lifecycle_plan is True
    assert args.expected_payload_object_count == 1_000_000_000
    assert args.average_payload_bytes == 65_536
    assert args.inventory_segment_object_count == 1_000_000
    assert args.average_inventory_entry_bytes == 192
    assert args.shard_count == 1024
    assert args.delete is False


def test_parser_includes_storage_deletion_plan_mode() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "storage-audit",
            "--deletion-plan",
            "--prefix",
            "get-artifacts/",
            "--limit",
            "5",
            "--min-age-seconds",
            "86400",
        ]
    )

    assert args.command == "storage-audit"
    assert args.deletion_plan is True
    assert args.reference_profile is False
    assert args.delete is False
    assert args.prefix == "get-artifacts/"
    assert args.limit == 5
    assert args.min_age_seconds == 86_400


def test_parser_includes_storage_deletion_plan_page_cursor() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "storage-audit",
            "--deletion-plan",
            "--page",
            "--cursor",
            "cursor-1",
            "--limit",
            "50",
        ]
    )

    assert args.command == "storage-audit"
    assert args.deletion_plan is True
    assert args.page is True
    assert args.cursor == "cursor-1"
    assert args.limit == 50


def test_parser_includes_storage_approve_plan_mode() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "storage-audit",
            "--approve-plan",
            "/tmp/deletion-plan.json",
            "--approved-by",
            "alice",
            "--approval-note",
            "ticket 42",
        ]
    )

    assert args.command == "storage-audit"
    assert args.approve_plan == "/tmp/deletion-plan.json"
    assert args.approved_by == "alice"
    assert args.approval_note == "ticket 42"


def test_parser_includes_storage_approval_status_mode() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "storage-audit",
            "--approval-status",
            "artifact-delete-plan:abc123",
        ]
    )

    assert args.command == "storage-audit"
    assert args.approval_status == "artifact-delete-plan:abc123"
    assert args.delete is False


def test_parser_includes_storage_approval_status_current_plan_file() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "storage-audit",
            "--approval-status",
            "artifact-delete-plan:abc123",
            "--approval-status-plan",
            "/tmp/deletion-plan.json",
        ]
    )

    assert args.command == "storage-audit"
    assert args.approval_status == "artifact-delete-plan:abc123"
    assert args.approval_status_plan == "/tmp/deletion-plan.json"


def test_parser_includes_storage_delete_approval_gate() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "storage-audit",
            "--delete",
            "--require-approved-plan-id",
            "artifact-delete-plan:abc123",
        ]
    )

    assert args.command == "storage-audit"
    assert args.delete is True
    assert args.require_approved_plan_id == "artifact-delete-plan:abc123"


def test_parser_includes_storage_approved_plan_page_delete() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "storage-audit",
            "--delete",
            "--approved-plan-page",
            "/tmp/page-plan.json",
        ]
    )

    assert args.command == "storage-audit"
    assert args.delete is True
    assert args.approved_plan_page == "/tmp/page-plan.json"


def test_parser_includes_search_reindex_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["search-reindex", "--limit", "25"])

    assert args.command == "search-reindex"
    assert args.limit == 25


def test_parser_includes_search_indexer_daemon_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "search-indexer-daemon",
            "--worker-id",
            "search-worker-a",
            "--batch-size",
            "25",
            "--tick-interval-seconds",
            "0.5",
            "--max-ticks",
            "2",
        ]
    )

    assert args.command == "search-indexer-daemon"
    assert args.worker_id == "search-worker-a"
    assert args.batch_size == 25
    assert args.tick_interval_seconds == 0.5
    assert args.max_ticks == 2


def test_parser_includes_search_index_work_queue_commands() -> None:
    parser = build_parser()

    enqueue_args = parser.parse_args(
        [
            "search-index-enqueue",
            "--capture-kind",
            "get",
            "--capture-id",
            "7",
            "--source",
            "capture_committed",
        ]
    )
    work_item_args = parser.parse_args(
        [
            "search-index-work-item",
            "--worker-id",
            "search-index-worker-a",
            "--visibility-timeout-seconds",
            "120",
            "--retry-delay-seconds",
            "60",
        ]
    )
    claim_next_args = parser.parse_args(
        [
            "search-index-work-item-claim-next",
            "--worker-id",
            "search-index-worker-a",
            "--visibility-timeout-seconds",
            "120",
        ]
    )
    heartbeat_args = parser.parse_args(
        [
            "search-index-work-item-heartbeat",
            "--work-item-id",
            "5",
            "--worker-id",
            "search-index-worker-a",
            "--claim-token",
            "search-claim-token-1",
            "--worker-stage",
            "reading_payload",
        ]
    )
    renew_args = parser.parse_args(
        [
            "search-index-work-item-renew",
            "--work-item-id",
            "5",
            "--worker-id",
            "search-index-worker-a",
            "--claim-token",
            "search-claim-token-1",
            "--visibility-timeout-seconds",
            "180",
        ]
    )
    process_claimed_args = parser.parse_args(
        [
            "search-index-work-item-process-claimed",
            "--work-item-id",
            "5",
            "--worker-id",
            "search-index-worker-a",
            "--claim-token",
            "search-claim-token-1",
            "--retry-delay-seconds",
            "60",
        ]
    )
    lag_profile_args = parser.parse_args(
        [
            "search-index-work-queue-lag-profile",
            "--limit",
            "25",
        ]
    )
    alert_profile_args = parser.parse_args(
        [
            "search-index-work-queue-alert-profile",
            "--limit",
            "25",
            "--pending-due-warning-threshold",
            "2",
            "--pending-due-critical-threshold",
            "10",
            "--oldest-due-age-warning-seconds",
            "60",
            "--oldest-due-age-critical-seconds",
            "600",
            "--retry-pending-warning-threshold",
            "3",
            "--retry-pending-critical-threshold",
            "30",
            "--claimed-expired-warning-threshold",
            "1",
            "--claimed-expired-critical-threshold",
            "5",
        ]
    )
    liveness_profile_args = parser.parse_args(
        [
            "search-index-work-item-liveness-profile",
            "--limit",
            "25",
            "--expiring-soon-seconds",
            "90",
            "--heartbeat-stale-after-seconds",
            "120",
        ]
    )
    worker_lease_acquire_args = parser.parse_args(
        [
            "search-index-worker-lease-acquire",
            "--worker-id",
            "search-index-worker-a",
            "--worker-group",
            "primary",
            "--lease-duration-seconds",
            "30",
            "--heartbeat-interval-seconds",
            "10",
        ]
    )
    worker_lease_renew_args = parser.parse_args(
        [
            "search-index-worker-lease-renew",
            "--worker-id",
            "search-index-worker-a",
            "--worker-group",
            "primary",
            "--lease-generation",
            "4",
        ]
    )
    worker_lease_release_args = parser.parse_args(
        [
            "search-index-worker-lease-release",
            "--worker-id",
            "search-index-worker-a",
            "--worker-group",
            "primary",
            "--lease-generation",
            "4",
        ]
    )
    worker_lease_expire_stale_args = parser.parse_args(
        [
            "search-index-worker-lease-expire-stale",
            "--limit",
            "25",
            "--worker-group",
            "primary",
        ]
    )
    worker_lease_liveness_args = parser.parse_args(
        [
            "search-index-worker-lease-liveness-profile",
            "--limit",
            "25",
            "--worker-group",
            "primary",
        ]
    )
    worker_fleet_profile_args = parser.parse_args(
        [
            "search-index-work-item-worker-fleet-profile",
            "--limit",
            "25",
            "--expiring-soon-seconds",
            "90",
            "--heartbeat-stale-after-seconds",
            "120",
            "--target-ready-backlog-per-worker",
            "10",
            "--max-recommended-worker-count",
            "200",
        ]
    )
    worker_fleet_recommendation_record_args = parser.parse_args(
        [
            "search-index-work-item-worker-fleet-recommendation-record",
            "--worker-group",
            "primary",
            "--limit",
            "25",
            "--expiring-soon-seconds",
            "90",
            "--heartbeat-stale-after-seconds",
            "120",
            "--target-ready-backlog-per-worker",
            "10",
            "--max-recommended-worker-count",
            "200",
            "--force-record",
        ]
    )
    worker_fleet_recommendation_profile_args = parser.parse_args(
        [
            "search-index-worker-fleet-recommendation-profile",
            "--limit",
            "25",
            "--worker-group",
            "primary",
        ]
    )
    worker_fleet_target_record_args = parser.parse_args(
        [
            "search-index-worker-fleet-target-record",
            "--worker-group",
            "primary",
            "--recommendation-limit",
            "25",
            "--current-worker-count",
            "2",
            "--min-worker-count",
            "1",
            "--max-worker-count",
            "10",
            "--force-record",
        ]
    )
    worker_fleet_target_profile_args = parser.parse_args(
        [
            "search-index-worker-fleet-target-profile",
            "--limit",
            "25",
            "--worker-group",
            "primary",
        ]
    )
    worker_fleet_target_claim_args = parser.parse_args(
        [
            "search-index-worker-fleet-target-claim-next",
            "--orchestrator-id",
            "orchestrator-a",
            "--worker-group",
            "primary",
            "--visibility-timeout-seconds",
            "120",
        ]
    )
    worker_fleet_target_complete_args = parser.parse_args(
        [
            "search-index-worker-fleet-target-complete",
            "--target-id",
            "41",
            "--orchestrator-id",
            "orchestrator-a",
            "--claim-token",
            "claim-token",
            "--completion-status",
            "applied",
            "--observed-worker-count",
            "6",
        ]
    )
    worker_fleet_target_reclaim_args = parser.parse_args(
        [
            "search-index-worker-fleet-target-reclaim",
            "--limit",
            "25",
            "--worker-group",
            "primary",
        ]
    )
    worker_fleet_target_applier_daemon_args = parser.parse_args(
        [
            "search-index-worker-fleet-target-applier-daemon",
            "--orchestrator-id",
            "applier-a",
            "--worker-group",
            "primary",
            "--visibility-timeout-seconds",
            "120",
            "--tick-interval-seconds",
            "0.5",
            "--max-targets-per-tick",
            "3",
            "--max-ticks",
            "2",
            "--complete-dry-run",
            "--observed-worker-count",
            "6",
            "--apply-kubernetes-scale",
            "--kubernetes-api-server-url",
            "https://kubernetes.example",
            "--kubernetes-namespace",
            "search",
            "--kubernetes-deployment-name",
            "search-index-worker",
            "--kubernetes-bearer-token-env",
            "KUBE_TOKEN",
            "--kubernetes-bearer-token-file",
            "/var/run/secrets/kubernetes.io/serviceaccount/token",
            "--kubernetes-insecure-skip-tls-verify",
            "--kubernetes-timeout-seconds",
            "7",
        ]
    )
    kubernetes_scale_readiness_args = parser.parse_args(
        [
            "search-index-worker-fleet-target-kubernetes-scale-readiness-profile",
            "--kubernetes-api-server-url",
            "https://kubernetes.example",
            "--kubernetes-namespace",
            "search",
            "--kubernetes-deployment-name",
            "search-index-worker",
            "--kubernetes-bearer-token-env",
            "KUBE_TOKEN",
            "--kubernetes-bearer-token-file",
            "/var/run/secrets/kubernetes.io/serviceaccount/token",
            "--require-bearer-token",
            "--kubernetes-insecure-skip-tls-verify",
            "--kubernetes-timeout-seconds",
            "7",
        ]
    )
    kubernetes_scale_rbac_check_args = parser.parse_args(
        [
            "search-index-worker-fleet-target-kubernetes-scale-rbac-check",
            "--kubernetes-api-server-url",
            "https://kubernetes.example",
            "--kubernetes-namespace",
            "search",
            "--kubernetes-deployment-name",
            "search-index-worker",
            "--kubernetes-bearer-token-env",
            "KUBE_TOKEN",
            "--kubernetes-bearer-token-file",
            "/var/run/secrets/kubernetes.io/serviceaccount/token",
            "--kubernetes-insecure-skip-tls-verify",
            "--kubernetes-timeout-seconds",
            "7",
        ]
    )
    kubernetes_scale_current_args = parser.parse_args(
        [
            "search-index-worker-fleet-target-kubernetes-scale-current-profile",
            "--kubernetes-api-server-url",
            "https://kubernetes.example",
            "--kubernetes-namespace",
            "search",
            "--kubernetes-deployment-name",
            "search-index-worker",
            "--kubernetes-bearer-token-file",
            "/var/run/secrets/kubernetes.io/serviceaccount/token",
            "--kubernetes-insecure-skip-tls-verify",
            "--kubernetes-timeout-seconds",
            "7",
        ]
    )
    kubernetes_scale_reconciliation_args = parser.parse_args(
        [
            "search-index-worker-fleet-target-kubernetes-scale-reconciliation-profile",
            "--desired-worker-count",
            "8",
            "--kubernetes-api-server-url",
            "https://kubernetes.example",
            "--kubernetes-namespace",
            "search",
            "--kubernetes-deployment-name",
            "search-index-worker",
            "--kubernetes-bearer-token-file",
            "/var/run/secrets/kubernetes.io/serviceaccount/token",
            "--kubernetes-insecure-skip-tls-verify",
            "--kubernetes-timeout-seconds",
            "7",
        ]
    )
    kubernetes_scale_control_loop_args = parser.parse_args(
        [
            "search-index-worker-fleet-target-kubernetes-scale-control-loop-profile",
            "--desired-worker-count",
            "8",
            "--kubernetes-api-server-url",
            "https://kubernetes.example",
            "--kubernetes-namespace",
            "search",
            "--kubernetes-deployment-name",
            "search-index-worker",
            "--kubernetes-bearer-token-file",
            "/var/run/secrets/kubernetes.io/serviceaccount/token",
            "--require-bearer-token",
            "--kubernetes-insecure-skip-tls-verify",
            "--kubernetes-timeout-seconds",
            "7",
        ]
    )
    kubernetes_scale_control_loop_apply_args = parser.parse_args(
        [
            "search-index-worker-fleet-target-kubernetes-scale-control-loop-apply",
            "--desired-worker-count",
            "8",
            "--apply",
            "--kubernetes-api-server-url",
            "https://kubernetes.example",
            "--kubernetes-namespace",
            "search",
            "--kubernetes-deployment-name",
            "search-index-worker",
            "--kubernetes-bearer-token-file",
            "/var/run/secrets/kubernetes.io/serviceaccount/token",
            "--require-bearer-token",
            "--kubernetes-insecure-skip-tls-verify",
            "--kubernetes-timeout-seconds",
            "7",
        ]
    )
    kubernetes_scale_control_loop_daemon_args = parser.parse_args(
        [
            "search-index-worker-fleet-target-kubernetes-scale-control-loop-daemon",
            "--desired-worker-count",
            "8",
            "--apply",
            "--tick-interval-seconds",
            "0.5",
            "--max-ticks",
            "2",
            "--kubernetes-api-server-url",
            "https://kubernetes.example",
            "--kubernetes-namespace",
            "search",
            "--kubernetes-deployment-name",
            "search-index-worker",
            "--kubernetes-bearer-token-file",
            "/var/run/secrets/kubernetes.io/serviceaccount/token",
            "--require-bearer-token",
            "--kubernetes-insecure-skip-tls-verify",
            "--kubernetes-timeout-seconds",
            "7",
        ]
    )
    liveness_alert_profile_args = parser.parse_args(
        [
            "search-index-work-item-liveness-alert-profile",
            "--limit",
            "25",
            "--expiring-soon-seconds",
            "90",
            "--heartbeat-stale-after-seconds",
            "120",
            "--expiring-soon-warning-threshold",
            "2",
            "--expiring-soon-critical-threshold",
            "20",
            "--expired-lease-warning-threshold",
            "1",
            "--expired-lease-critical-threshold",
            "5",
            "--missing-lease-warning-threshold",
            "1",
            "--missing-lease-critical-threshold",
            "3",
            "--stale-heartbeat-warning-threshold",
            "1",
            "--stale-heartbeat-critical-threshold",
            "7",
            "--missing-heartbeat-warning-threshold",
            "2",
            "--missing-heartbeat-critical-threshold",
            "8",
            "--oldest-expired-lease-age-warning-seconds",
            "120",
            "--oldest-expired-lease-age-critical-seconds",
            "600",
        ]
    )
    slo_profile_args = parser.parse_args(
        [
            "search-index-work-item-slo-profile",
            "--limit",
            "25",
            "--expiring-soon-seconds",
            "90",
            "--heartbeat-stale-after-seconds",
            "120",
        ]
    )
    prometheus_metrics_args = parser.parse_args(
        [
            "search-index-work-item-prometheus-metrics",
            "--limit",
            "25",
            "--expiring-soon-seconds",
            "90",
            "--heartbeat-stale-after-seconds",
            "120",
        ]
    )
    prometheus_alert_rules_args = parser.parse_args(["search-index-work-item-prometheus-alert-rules"])
    webhook_notify_args = parser.parse_args(
        [
            "search-index-work-item-alert-webhook-notify",
            "--webhook-url",
            "https://alerts.example.test/search",
            "--webhook-url-env",
            "SEARCH_ALERT_WEBHOOK_URL",
            "--webhook-url-file",
            "/run/secrets/search-alert-webhook-url",
            "--send",
            "--min-status",
            "critical",
            "--timeout-seconds",
            "7",
            "--limit",
            "25",
            "--expiring-soon-seconds",
            "90",
            "--heartbeat-stale-after-seconds",
            "120",
        ]
    )
    runbook_profile_args = parser.parse_args(
        [
            "search-index-work-item-runbook-profile",
            "--limit",
            "25",
            "--expiring-soon-seconds",
            "90",
            "--heartbeat-stale-after-seconds",
            "120",
        ]
    )
    coverage_repair_args = parser.parse_args(
        [
            "search-index-coverage-repair-enqueue-sweep",
            "--limit",
            "25",
            "--source",
            "coverage_repair_sweeper",
            "--max-attempts",
            "5",
        ]
    )
    reclaim_args = parser.parse_args(
        [
            "search-index-work-item-reclaim",
            "--limit",
            "25",
            "--retry-delay-seconds",
            "60",
        ]
    )
    work_item_daemon_args = parser.parse_args(
        [
            "search-index-work-item-daemon",
            "--worker-id",
            "search-index-worker-a",
            "--worker-group",
            "primary",
            "--worker-lease-duration-seconds",
            "45",
            "--worker-heartbeat-interval-seconds",
            "15",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "120",
            "--retry-delay-seconds",
            "60",
            "--max-work-items-per-tick",
            "3",
            "--max-ticks",
            "2",
        ]
    )

    assert enqueue_args.command == "search-index-enqueue"
    assert enqueue_args.capture_kind == "get"
    assert enqueue_args.capture_id == 7
    assert enqueue_args.source == "capture_committed"
    assert work_item_args.command == "search-index-work-item"
    assert work_item_args.worker_id == "search-index-worker-a"
    assert work_item_args.visibility_timeout_seconds == 120
    assert work_item_args.retry_delay_seconds == 60
    assert claim_next_args.command == "search-index-work-item-claim-next"
    assert claim_next_args.worker_id == "search-index-worker-a"
    assert claim_next_args.visibility_timeout_seconds == 120
    assert heartbeat_args.command == "search-index-work-item-heartbeat"
    assert heartbeat_args.work_item_id == 5
    assert heartbeat_args.worker_id == "search-index-worker-a"
    assert heartbeat_args.claim_token == "search-claim-token-1"
    assert heartbeat_args.worker_stage == "reading_payload"
    assert renew_args.command == "search-index-work-item-renew"
    assert renew_args.work_item_id == 5
    assert renew_args.worker_id == "search-index-worker-a"
    assert renew_args.claim_token == "search-claim-token-1"
    assert renew_args.visibility_timeout_seconds == 180
    assert process_claimed_args.command == "search-index-work-item-process-claimed"
    assert process_claimed_args.work_item_id == 5
    assert process_claimed_args.worker_id == "search-index-worker-a"
    assert process_claimed_args.claim_token == "search-claim-token-1"
    assert process_claimed_args.retry_delay_seconds == 60
    assert lag_profile_args.command == "search-index-work-queue-lag-profile"
    assert lag_profile_args.limit == 25
    assert alert_profile_args.command == "search-index-work-queue-alert-profile"
    assert alert_profile_args.limit == 25
    assert alert_profile_args.pending_due_warning_threshold == 2
    assert alert_profile_args.pending_due_critical_threshold == 10
    assert alert_profile_args.oldest_due_age_warning_seconds == 60
    assert alert_profile_args.oldest_due_age_critical_seconds == 600
    assert alert_profile_args.retry_pending_warning_threshold == 3
    assert alert_profile_args.retry_pending_critical_threshold == 30
    assert alert_profile_args.claimed_expired_warning_threshold == 1
    assert alert_profile_args.claimed_expired_critical_threshold == 5
    assert liveness_profile_args.command == "search-index-work-item-liveness-profile"
    assert liveness_profile_args.limit == 25
    assert liveness_profile_args.expiring_soon_seconds == 90
    assert liveness_profile_args.heartbeat_stale_after_seconds == 120
    assert worker_lease_acquire_args.command == "search-index-worker-lease-acquire"
    assert worker_lease_acquire_args.worker_id == "search-index-worker-a"
    assert worker_lease_acquire_args.worker_group == "primary"
    assert worker_lease_acquire_args.lease_duration_seconds == 30
    assert worker_lease_acquire_args.heartbeat_interval_seconds == 10
    assert worker_lease_renew_args.command == "search-index-worker-lease-renew"
    assert worker_lease_renew_args.worker_id == "search-index-worker-a"
    assert worker_lease_renew_args.worker_group == "primary"
    assert worker_lease_renew_args.lease_generation == 4
    assert worker_lease_release_args.command == "search-index-worker-lease-release"
    assert worker_lease_release_args.worker_id == "search-index-worker-a"
    assert worker_lease_release_args.worker_group == "primary"
    assert worker_lease_release_args.lease_generation == 4
    assert worker_lease_expire_stale_args.command == "search-index-worker-lease-expire-stale"
    assert worker_lease_expire_stale_args.limit == 25
    assert worker_lease_expire_stale_args.worker_group == "primary"
    assert worker_lease_liveness_args.command == "search-index-worker-lease-liveness-profile"
    assert worker_lease_liveness_args.limit == 25
    assert worker_lease_liveness_args.worker_group == "primary"
    assert worker_fleet_profile_args.command == "search-index-work-item-worker-fleet-profile"
    assert worker_fleet_profile_args.limit == 25
    assert worker_fleet_profile_args.expiring_soon_seconds == 90
    assert worker_fleet_profile_args.heartbeat_stale_after_seconds == 120
    assert worker_fleet_profile_args.target_ready_backlog_per_worker == 10
    assert worker_fleet_profile_args.max_recommended_worker_count == 200
    assert (
        worker_fleet_recommendation_record_args.command
        == "search-index-work-item-worker-fleet-recommendation-record"
    )
    assert worker_fleet_recommendation_record_args.worker_group == "primary"
    assert worker_fleet_recommendation_record_args.limit == 25
    assert worker_fleet_recommendation_record_args.expiring_soon_seconds == 90
    assert worker_fleet_recommendation_record_args.heartbeat_stale_after_seconds == 120
    assert worker_fleet_recommendation_record_args.target_ready_backlog_per_worker == 10
    assert worker_fleet_recommendation_record_args.max_recommended_worker_count == 200
    assert worker_fleet_recommendation_record_args.force_record is True
    assert worker_fleet_recommendation_profile_args.command == "search-index-worker-fleet-recommendation-profile"
    assert worker_fleet_recommendation_profile_args.limit == 25
    assert worker_fleet_recommendation_profile_args.worker_group == "primary"
    assert worker_fleet_target_record_args.command == "search-index-worker-fleet-target-record"
    assert worker_fleet_target_record_args.worker_group == "primary"
    assert worker_fleet_target_record_args.recommendation_limit == 25
    assert worker_fleet_target_record_args.current_worker_count == 2
    assert worker_fleet_target_record_args.min_worker_count == 1
    assert worker_fleet_target_record_args.max_worker_count == 10
    assert worker_fleet_target_record_args.force_record is True
    assert worker_fleet_target_profile_args.command == "search-index-worker-fleet-target-profile"
    assert worker_fleet_target_profile_args.limit == 25
    assert worker_fleet_target_profile_args.worker_group == "primary"
    assert worker_fleet_target_claim_args.command == "search-index-worker-fleet-target-claim-next"
    assert worker_fleet_target_claim_args.orchestrator_id == "orchestrator-a"
    assert worker_fleet_target_claim_args.worker_group == "primary"
    assert worker_fleet_target_claim_args.visibility_timeout_seconds == 120
    assert worker_fleet_target_complete_args.command == "search-index-worker-fleet-target-complete"
    assert worker_fleet_target_complete_args.target_id == 41
    assert worker_fleet_target_complete_args.orchestrator_id == "orchestrator-a"
    assert worker_fleet_target_complete_args.claim_token == "claim-token"
    assert worker_fleet_target_complete_args.completion_status == "applied"
    assert worker_fleet_target_complete_args.observed_worker_count == 6
    assert worker_fleet_target_reclaim_args.command == "search-index-worker-fleet-target-reclaim"
    assert worker_fleet_target_reclaim_args.limit == 25
    assert worker_fleet_target_reclaim_args.worker_group == "primary"
    assert worker_fleet_target_applier_daemon_args.command == "search-index-worker-fleet-target-applier-daemon"
    assert worker_fleet_target_applier_daemon_args.orchestrator_id == "applier-a"
    assert worker_fleet_target_applier_daemon_args.worker_group == "primary"
    assert worker_fleet_target_applier_daemon_args.visibility_timeout_seconds == 120
    assert worker_fleet_target_applier_daemon_args.tick_interval_seconds == 0.5
    assert worker_fleet_target_applier_daemon_args.max_targets_per_tick == 3
    assert worker_fleet_target_applier_daemon_args.max_ticks == 2
    assert worker_fleet_target_applier_daemon_args.complete_dry_run is True
    assert worker_fleet_target_applier_daemon_args.observed_worker_count == 6
    assert worker_fleet_target_applier_daemon_args.advisory_lock_key is None
    assert worker_fleet_target_applier_daemon_args.apply_kubernetes_scale is True
    assert worker_fleet_target_applier_daemon_args.apply_kubernetes_control_loop_scale is False
    assert worker_fleet_target_applier_daemon_args.kubernetes_api_server_url == "https://kubernetes.example"
    assert worker_fleet_target_applier_daemon_args.kubernetes_namespace == "search"
    assert worker_fleet_target_applier_daemon_args.kubernetes_deployment_name == "search-index-worker"
    assert worker_fleet_target_applier_daemon_args.kubernetes_bearer_token_env == "KUBE_TOKEN"
    assert (
        worker_fleet_target_applier_daemon_args.kubernetes_bearer_token_file
        == "/var/run/secrets/kubernetes.io/serviceaccount/token"
    )
    assert worker_fleet_target_applier_daemon_args.kubernetes_insecure_skip_tls_verify is True
    assert worker_fleet_target_applier_daemon_args.require_bearer_token is False
    assert worker_fleet_target_applier_daemon_args.kubernetes_timeout_seconds == 7
    assert kubernetes_scale_readiness_args.command == (
        "search-index-worker-fleet-target-kubernetes-scale-readiness-profile"
    )
    assert kubernetes_scale_readiness_args.kubernetes_api_server_url == "https://kubernetes.example"
    assert kubernetes_scale_readiness_args.kubernetes_namespace == "search"
    assert kubernetes_scale_readiness_args.kubernetes_deployment_name == "search-index-worker"
    assert kubernetes_scale_readiness_args.kubernetes_bearer_token_env == "KUBE_TOKEN"
    assert (
        kubernetes_scale_readiness_args.kubernetes_bearer_token_file
        == "/var/run/secrets/kubernetes.io/serviceaccount/token"
    )
    assert kubernetes_scale_readiness_args.require_bearer_token is True
    assert kubernetes_scale_readiness_args.kubernetes_insecure_skip_tls_verify is True
    assert kubernetes_scale_readiness_args.kubernetes_timeout_seconds == 7
    assert kubernetes_scale_rbac_check_args.command == "search-index-worker-fleet-target-kubernetes-scale-rbac-check"
    assert kubernetes_scale_rbac_check_args.kubernetes_api_server_url == "https://kubernetes.example"
    assert kubernetes_scale_rbac_check_args.kubernetes_namespace == "search"
    assert kubernetes_scale_rbac_check_args.kubernetes_deployment_name == "search-index-worker"
    assert kubernetes_scale_rbac_check_args.kubernetes_bearer_token_env == "KUBE_TOKEN"
    assert (
        kubernetes_scale_rbac_check_args.kubernetes_bearer_token_file
        == "/var/run/secrets/kubernetes.io/serviceaccount/token"
    )
    assert kubernetes_scale_rbac_check_args.kubernetes_insecure_skip_tls_verify is True
    assert kubernetes_scale_rbac_check_args.kubernetes_timeout_seconds == 7
    assert kubernetes_scale_current_args.command == (
        "search-index-worker-fleet-target-kubernetes-scale-current-profile"
    )
    assert kubernetes_scale_current_args.kubernetes_api_server_url == "https://kubernetes.example"
    assert kubernetes_scale_current_args.kubernetes_namespace == "search"
    assert kubernetes_scale_current_args.kubernetes_deployment_name == "search-index-worker"
    assert (
        kubernetes_scale_current_args.kubernetes_bearer_token_file
        == "/var/run/secrets/kubernetes.io/serviceaccount/token"
    )
    assert kubernetes_scale_current_args.kubernetes_insecure_skip_tls_verify is True
    assert kubernetes_scale_current_args.kubernetes_timeout_seconds == 7
    assert kubernetes_scale_reconciliation_args.command == (
        "search-index-worker-fleet-target-kubernetes-scale-reconciliation-profile"
    )
    assert kubernetes_scale_reconciliation_args.desired_worker_count == 8
    assert kubernetes_scale_reconciliation_args.kubernetes_api_server_url == "https://kubernetes.example"
    assert kubernetes_scale_reconciliation_args.kubernetes_namespace == "search"
    assert kubernetes_scale_reconciliation_args.kubernetes_deployment_name == "search-index-worker"
    assert (
        kubernetes_scale_reconciliation_args.kubernetes_bearer_token_file
        == "/var/run/secrets/kubernetes.io/serviceaccount/token"
    )
    assert kubernetes_scale_reconciliation_args.kubernetes_insecure_skip_tls_verify is True
    assert kubernetes_scale_reconciliation_args.kubernetes_timeout_seconds == 7
    assert kubernetes_scale_control_loop_args.command == (
        "search-index-worker-fleet-target-kubernetes-scale-control-loop-profile"
    )
    assert kubernetes_scale_control_loop_args.desired_worker_count == 8
    assert kubernetes_scale_control_loop_args.kubernetes_api_server_url == "https://kubernetes.example"
    assert kubernetes_scale_control_loop_args.kubernetes_namespace == "search"
    assert kubernetes_scale_control_loop_args.kubernetes_deployment_name == "search-index-worker"
    assert (
        kubernetes_scale_control_loop_args.kubernetes_bearer_token_file
        == "/var/run/secrets/kubernetes.io/serviceaccount/token"
    )
    assert kubernetes_scale_control_loop_args.require_bearer_token is True
    assert kubernetes_scale_control_loop_args.kubernetes_insecure_skip_tls_verify is True
    assert kubernetes_scale_control_loop_args.kubernetes_timeout_seconds == 7
    assert kubernetes_scale_control_loop_apply_args.command == (
        "search-index-worker-fleet-target-kubernetes-scale-control-loop-apply"
    )
    assert kubernetes_scale_control_loop_apply_args.desired_worker_count == 8
    assert kubernetes_scale_control_loop_apply_args.apply is True
    assert kubernetes_scale_control_loop_apply_args.kubernetes_api_server_url == "https://kubernetes.example"
    assert kubernetes_scale_control_loop_apply_args.kubernetes_namespace == "search"
    assert kubernetes_scale_control_loop_apply_args.kubernetes_deployment_name == "search-index-worker"
    assert (
        kubernetes_scale_control_loop_apply_args.kubernetes_bearer_token_file
        == "/var/run/secrets/kubernetes.io/serviceaccount/token"
    )
    assert kubernetes_scale_control_loop_apply_args.require_bearer_token is True
    assert kubernetes_scale_control_loop_apply_args.kubernetes_insecure_skip_tls_verify is True
    assert kubernetes_scale_control_loop_apply_args.kubernetes_timeout_seconds == 7
    assert kubernetes_scale_control_loop_daemon_args.command == (
        "search-index-worker-fleet-target-kubernetes-scale-control-loop-daemon"
    )
    assert kubernetes_scale_control_loop_daemon_args.desired_worker_count == 8
    assert kubernetes_scale_control_loop_daemon_args.apply is True
    assert kubernetes_scale_control_loop_daemon_args.tick_interval_seconds == 0.5
    assert kubernetes_scale_control_loop_daemon_args.max_ticks == 2
    assert kubernetes_scale_control_loop_daemon_args.kubernetes_api_server_url == "https://kubernetes.example"
    assert kubernetes_scale_control_loop_daemon_args.kubernetes_namespace == "search"
    assert kubernetes_scale_control_loop_daemon_args.kubernetes_deployment_name == "search-index-worker"
    assert (
        kubernetes_scale_control_loop_daemon_args.kubernetes_bearer_token_file
        == "/var/run/secrets/kubernetes.io/serviceaccount/token"
    )
    assert kubernetes_scale_control_loop_daemon_args.require_bearer_token is True
    assert kubernetes_scale_control_loop_daemon_args.kubernetes_insecure_skip_tls_verify is True
    assert kubernetes_scale_control_loop_daemon_args.kubernetes_timeout_seconds == 7
    assert liveness_alert_profile_args.command == "search-index-work-item-liveness-alert-profile"
    assert liveness_alert_profile_args.limit == 25
    assert liveness_alert_profile_args.expiring_soon_seconds == 90
    assert liveness_alert_profile_args.heartbeat_stale_after_seconds == 120
    assert liveness_alert_profile_args.expiring_soon_warning_threshold == 2
    assert liveness_alert_profile_args.expiring_soon_critical_threshold == 20
    assert liveness_alert_profile_args.expired_lease_warning_threshold == 1
    assert liveness_alert_profile_args.expired_lease_critical_threshold == 5
    assert liveness_alert_profile_args.missing_lease_warning_threshold == 1
    assert liveness_alert_profile_args.missing_lease_critical_threshold == 3
    assert liveness_alert_profile_args.stale_heartbeat_warning_threshold == 1
    assert liveness_alert_profile_args.stale_heartbeat_critical_threshold == 7
    assert liveness_alert_profile_args.missing_heartbeat_warning_threshold == 2
    assert liveness_alert_profile_args.missing_heartbeat_critical_threshold == 8
    assert liveness_alert_profile_args.oldest_expired_lease_age_warning_seconds == 120
    assert liveness_alert_profile_args.oldest_expired_lease_age_critical_seconds == 600
    assert slo_profile_args.command == "search-index-work-item-slo-profile"
    assert slo_profile_args.limit == 25
    assert slo_profile_args.expiring_soon_seconds == 90
    assert slo_profile_args.heartbeat_stale_after_seconds == 120
    assert prometheus_metrics_args.command == "search-index-work-item-prometheus-metrics"
    assert prometheus_metrics_args.limit == 25
    assert prometheus_metrics_args.expiring_soon_seconds == 90
    assert prometheus_metrics_args.heartbeat_stale_after_seconds == 120
    assert prometheus_alert_rules_args.command == "search-index-work-item-prometheus-alert-rules"
    assert webhook_notify_args.command == "search-index-work-item-alert-webhook-notify"
    assert webhook_notify_args.webhook_url == "https://alerts.example.test/search"
    assert webhook_notify_args.webhook_url_env == "SEARCH_ALERT_WEBHOOK_URL"
    assert webhook_notify_args.webhook_url_file == "/run/secrets/search-alert-webhook-url"
    assert webhook_notify_args.send is True
    assert webhook_notify_args.min_status == "critical"
    assert webhook_notify_args.timeout_seconds == 7
    assert webhook_notify_args.limit == 25
    assert webhook_notify_args.expiring_soon_seconds == 90
    assert webhook_notify_args.heartbeat_stale_after_seconds == 120
    assert runbook_profile_args.command == "search-index-work-item-runbook-profile"
    assert runbook_profile_args.limit == 25
    assert runbook_profile_args.expiring_soon_seconds == 90
    assert runbook_profile_args.heartbeat_stale_after_seconds == 120
    assert coverage_repair_args.command == "search-index-coverage-repair-enqueue-sweep"
    assert coverage_repair_args.limit == 25
    assert coverage_repair_args.source == "coverage_repair_sweeper"
    assert coverage_repair_args.max_attempts == 5
    assert reclaim_args.command == "search-index-work-item-reclaim"
    assert reclaim_args.limit == 25
    assert reclaim_args.retry_delay_seconds == 60
    assert work_item_daemon_args.command == "search-index-work-item-daemon"
    assert work_item_daemon_args.worker_id == "search-index-worker-a"
    assert work_item_daemon_args.worker_group == "primary"
    assert work_item_daemon_args.worker_lease_duration_seconds == 45
    assert work_item_daemon_args.worker_heartbeat_interval_seconds == 15
    assert work_item_daemon_args.disable_worker_lease is False
    assert work_item_daemon_args.tick_interval_seconds == 0.5
    assert work_item_daemon_args.visibility_timeout_seconds == 120
    assert work_item_daemon_args.retry_delay_seconds == 60
    assert work_item_daemon_args.max_work_items_per_tick == 3
    assert work_item_daemon_args.max_ticks == 2


def test_parser_includes_artifact_storage_fixity_sample_daemon_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "artifact-storage-fixity-sample-daemon",
            "--worker-id",
            "fixity-sample-worker-a",
            "--tick-interval-seconds",
            "0.5",
            "--daily-sample-rate",
            "0.25",
            "--rolling-rescan-interval-days",
            "30",
            "--sample-day",
            "2026-05-24",
            "--sample-seed",
            "sample-seed",
            "--digest-prefix-length",
            "24",
            "--limit",
            "10",
            "--max-ticks",
            "2",
        ]
    )

    assert args.command == "artifact-storage-fixity-sample-daemon"
    assert args.worker_id == "fixity-sample-worker-a"
    assert args.tick_interval_seconds == 0.5
    assert args.daily_sample_rate == 0.25
    assert args.rolling_rescan_interval_days == 30
    assert args.sample_day == "2026-05-24"
    assert args.sample_seed == "sample-seed"
    assert args.digest_prefix_length == 24
    assert args.limit == 10
    assert args.max_ticks == 2


def test_parser_includes_artifact_storage_payload_fixity_verifier_daemon_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "artifact-storage-payload-fixity-verifier-daemon",
            "--worker-id",
            "payload-fixity-verifier-worker-a",
            "--tick-interval-seconds",
            "0.5",
            "--daily-sample-rate",
            "0.25",
            "--rolling-rescan-interval-days",
            "30",
            "--sample-day",
            "2026-05-24",
            "--sample-seed",
            "verifier-seed",
            "--digest-prefix-length",
            "24",
            "--limit",
            "10",
            "--max-payload-bytes",
            "2048",
            "--max-ticks",
            "2",
        ]
    )

    assert args.command == "artifact-storage-payload-fixity-verifier-daemon"
    assert args.worker_id == "payload-fixity-verifier-worker-a"
    assert args.tick_interval_seconds == 0.5
    assert args.daily_sample_rate == 0.25
    assert args.rolling_rescan_interval_days == 30
    assert args.sample_day == "2026-05-24"
    assert args.sample_seed == "verifier-seed"
    assert args.digest_prefix_length == 24
    assert args.limit == 10
    assert args.max_payload_bytes == 2048
    assert args.max_ticks == 2


def test_parser_includes_artifact_storage_payload_fixity_work_item_verifier_daemon_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "artifact-storage-payload-fixity-work-item-verifier-daemon",
            "--worker-id",
            "payload-fixity-work-item-worker-a",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "120",
            "--digest-prefix-length",
            "24",
            "--max-payload-bytes",
            "2048",
            "--retry-delay-seconds",
            "60",
            "--max-ticks",
            "2",
        ]
    )

    assert args.command == "artifact-storage-payload-fixity-work-item-verifier-daemon"
    assert args.worker_id == "payload-fixity-work-item-worker-a"
    assert args.tick_interval_seconds == 0.5
    assert args.visibility_timeout_seconds == 120
    assert args.digest_prefix_length == 24
    assert args.max_payload_bytes == 2048
    assert args.retry_delay_seconds == 60
    assert args.max_ticks == 2


def test_parser_includes_artifact_storage_payload_fixity_work_item_reclaim_daemon_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "artifact-storage-payload-fixity-work-item-reclaim-daemon",
            "--worker-id",
            "payload-fixity-work-item-reclaim-worker-a",
            "--tick-interval-seconds",
            "0.5",
            "--limit",
            "25",
            "--retry-delay-seconds",
            "60",
            "--max-ticks",
            "2",
        ]
    )

    assert args.command == "artifact-storage-payload-fixity-work-item-reclaim-daemon"
    assert args.worker_id == "payload-fixity-work-item-reclaim-worker-a"
    assert args.tick_interval_seconds == 0.5
    assert args.limit == 25
    assert args.retry_delay_seconds == 60
    assert args.max_ticks == 2


def test_parser_includes_artifact_storage_payload_fixity_work_item_renew_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "artifact-storage-payload-fixity-work-item-renew",
            "--work-item-id",
            "11",
            "--worker-id",
            "payload-fixity-work-item-worker-a",
            "--claim-token",
            "claim-token-1",
            "--visibility-timeout-seconds",
            "600",
        ]
    )

    assert args.command == "artifact-storage-payload-fixity-work-item-renew"
    assert args.work_item_id == 11
    assert args.worker_id == "payload-fixity-work-item-worker-a"
    assert args.claim_token == "claim-token-1"
    assert args.visibility_timeout_seconds == 600


def test_parser_includes_artifact_storage_payload_fixity_work_item_heartbeat_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "artifact-storage-payload-fixity-work-item-heartbeat",
            "--work-item-id",
            "11",
            "--worker-id",
            "payload-fixity-work-item-worker-a",
            "--claim-token",
            "claim-token-1",
            "--worker-stage",
            "reading_payload",
        ]
    )

    assert args.command == "artifact-storage-payload-fixity-work-item-heartbeat"
    assert args.work_item_id == 11
    assert args.worker_id == "payload-fixity-work-item-worker-a"
    assert args.claim_token == "claim-token-1"
    assert args.worker_stage == "reading_payload"


def test_parser_includes_artifact_storage_payload_fixity_work_item_liveness_profile_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "artifact-storage-payload-fixity-work-item-liveness-profile",
            "--heartbeat-stale-after-seconds",
            "180",
            "--limit",
            "25",
        ]
    )

    assert args.command == "artifact-storage-payload-fixity-work-item-liveness-profile"
    assert args.heartbeat_stale_after_seconds == 180
    assert args.limit == 25


def test_parser_includes_artifact_storage_inventory_manifest_profile_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "artifact-storage-inventory-manifest-profile",
            "--manifest-key",
            "inventory/daily.jsonl",
            "--manifest-format",
            "jsonl",
            "--prefix",
            "get-artifacts/",
            "--limit",
            "25",
            "--max-manifest-bytes",
            "4096",
            "--max-inventory-rows",
            "500",
            "--complete-manifest",
        ]
    )

    assert args.command == "artifact-storage-inventory-manifest-profile"
    assert args.manifest_key == "inventory/daily.jsonl"
    assert args.manifest_format == "jsonl"
    assert args.prefix == "get-artifacts/"
    assert args.limit == 25
    assert args.max_manifest_bytes == 4096
    assert args.max_inventory_rows == 500
    assert args.complete_manifest is True


def test_parser_includes_artifact_storage_inventory_manifest_record_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "artifact-storage-inventory-manifest-record",
            "--manifest-key",
            "inventory/daily.jsonl",
            "--manifest-format",
            "jsonl",
            "--prefix",
            "get-artifacts/",
            "--limit",
            "5",
            "--worker-id",
            "inventory-worker-a",
            "--run-id",
            "inventory-run-1",
            "--complete-manifest",
        ]
    )

    assert args.command == "artifact-storage-inventory-manifest-record"
    assert args.manifest_key == "inventory/daily.jsonl"
    assert args.manifest_format == "jsonl"
    assert args.prefix == "get-artifacts/"
    assert args.limit == 5
    assert args.worker_id == "inventory-worker-a"
    assert args.run_id == "inventory-run-1"
    assert args.complete_manifest is True


def test_parser_includes_artifact_storage_inventory_manifest_ledger_reconciliation_profile_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "artifact-storage-inventory-manifest-ledger-reconciliation-profile",
            "--limit",
            "25",
        ]
    )

    assert args.command == "artifact-storage-inventory-manifest-ledger-reconciliation-profile"
    assert args.limit == 25


def test_parser_includes_artifact_storage_missing_reference_repair_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "artifact-storage-missing-reference-repair",
            "--prefix",
            "get-artifacts/",
            "--limit",
            "25",
            "--apply",
        ]
    )

    assert args.command == "artifact-storage-missing-reference-repair"
    assert args.prefix == "get-artifacts/"
    assert args.limit == 25
    assert args.apply is True


def test_parser_includes_artifact_storage_deletion_plan_page_daemon_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "artifact-storage-deletion-plan-page-daemon",
            "--worker-id",
            "deletion-plan-page-worker-a",
            "--prefix",
            "get-artifacts/",
            "--limit",
            "250",
            "--cursor",
            "cursor-1",
            "--min-age-seconds",
            "86400",
            "--tick-interval-seconds",
            "0.5",
            "--max-ticks",
            "2",
        ]
    )

    assert args.command == "artifact-storage-deletion-plan-page-daemon"
    assert args.worker_id == "deletion-plan-page-worker-a"
    assert args.prefix == "get-artifacts/"
    assert args.limit == 250
    assert args.cursor == "cursor-1"
    assert args.min_age_seconds == 86_400
    assert args.tick_interval_seconds == 0.5
    assert args.max_ticks == 2


def test_parser_includes_artifact_storage_missing_reference_daemon_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "artifact-storage-missing-reference-daemon",
            "--worker-id",
            "missing-reference-worker-a",
            "--prefix",
            "get-artifacts/",
            "--limit",
            "25",
            "--tick-interval-seconds",
            "0.5",
            "--max-ticks",
            "2",
        ]
    )

    assert args.command == "artifact-storage-missing-reference-daemon"
    assert args.worker_id == "missing-reference-worker-a"
    assert args.prefix == "get-artifacts/"
    assert args.limit == 25
    assert args.tick_interval_seconds == 0.5
    assert args.max_ticks == 2


def test_parser_includes_artifact_storage_object_lock_readiness_daemon_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "artifact-storage-object-lock-readiness-daemon",
            "--worker-id",
            "object-lock-readiness-worker-a",
            "--limit",
            "25",
            "--tick-interval-seconds",
            "0.5",
            "--max-ticks",
            "2",
        ]
    )

    assert args.command == "artifact-storage-object-lock-readiness-daemon"
    assert args.worker_id == "object-lock-readiness-worker-a"
    assert args.limit == 25
    assert args.tick_interval_seconds == 0.5
    assert args.max_ticks == 2


def test_parser_includes_frontier_expire_leases_command() -> None:
    parser = build_parser()

    args = parser.parse_args(["frontier-expire-leases", "--limit", "25"])

    assert args.command == "frontier-expire-leases"
    assert args.limit == 25


def test_parser_includes_frontier_worker_daemon_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "frontier-worker-daemon",
            "--worker-id",
            "worker-a",
            "--shard-id",
            "7",
            "--crawl-job-id",
            "30",
            "--tick-interval-seconds",
            "0.5",
            "--lease-duration-seconds",
            "60",
            "--heartbeat-interval-seconds",
            "15",
            "--max-ticks",
            "2",
        ]
    )

    assert args.command == "frontier-worker-daemon"
    assert args.worker_id == "worker-a"
    assert args.shard_id == 7
    assert args.crawl_job_id == 30
    assert args.tick_interval_seconds == 0.5
    assert args.lease_duration_seconds == 60
    assert args.heartbeat_interval_seconds == 15
    assert args.max_ticks == 2


def test_parser_includes_generated_site_crawler_schedule_worker_daemon_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "generated-site-crawler-schedule-worker-daemon",
            "--worker-id",
            "site-worker-a",
            "--tick-interval-seconds",
            "0.25",
            "--visibility-timeout-seconds",
            "120",
            "--max-ticks",
            "2",
            "--complete-blocked-plan",
            "--launch-ready-plan-crawl-job",
            "--enqueue-ready-plan-seeds",
            "--advance-terminal-cursor",
        ]
    )

    assert args.command == "generated-site-crawler-schedule-worker-daemon"
    assert args.worker_id == "site-worker-a"
    assert args.tick_interval_seconds == 0.25
    assert args.visibility_timeout_seconds == 120
    assert args.max_ticks == 2
    assert args.complete_blocked_plan is True
    assert args.launch_ready_plan_crawl_job is True
    assert args.enqueue_ready_plan_seeds is True
    assert args.advance_terminal_cursor is True


def test_parser_includes_generated_site_crawler_selector_drift_repair_planner_daemon_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "generated-site-crawler-selector-drift-repair-planner-daemon",
            "--worker-id",
            "repair-worker-a",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "180",
            "--max-ticks",
            "3",
        ]
    )

    assert args.command == "generated-site-crawler-selector-drift-repair-planner-daemon"
    assert args.worker_id == "repair-worker-a"
    assert args.tick_interval_seconds == 0.5
    assert args.visibility_timeout_seconds == 180
    assert args.max_ticks == 3


def test_parser_includes_generated_site_crawler_payload_quality_alert_notification_worker_daemon_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "generated-site-crawler-payload-quality-alert-notification-worker-daemon",
            "--worker-id",
            "payload-quality-notifier-a",
            "--target-key",
            "primary-alert-target",
            "--webhook-url",
            "https://alerts.example.test/payload-quality",
            "--webhook-url-env",
            "PAYLOAD_QUALITY_WEBHOOK_URL",
            "--webhook-url-file",
            "/run/secrets/payload-quality-webhook-url",
            "--send",
            "--allow-insecure-http",
            "--timeout-seconds",
            "9",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "180",
            "--retry-delay-seconds",
            "45",
            "--max-notifications-per-tick",
            "3",
            "--max-ticks",
            "2",
        ]
    )

    assert args.command == "generated-site-crawler-payload-quality-alert-notification-worker-daemon"
    assert args.worker_id == "payload-quality-notifier-a"
    assert args.target_key == "primary-alert-target"
    assert args.webhook_url == "https://alerts.example.test/payload-quality"
    assert args.webhook_url_env == "PAYLOAD_QUALITY_WEBHOOK_URL"
    assert args.webhook_url_file == "/run/secrets/payload-quality-webhook-url"
    assert args.send is True
    assert args.allow_insecure_http is True
    assert args.timeout_seconds == 9
    assert args.tick_interval_seconds == 0.5
    assert args.visibility_timeout_seconds == 180
    assert args.retry_delay_seconds == 45
    assert args.max_notifications_per_tick == 3
    assert args.max_ticks == 2


def test_parser_includes_generated_site_crawler_payload_quality_alert_notification_webhook_readiness_profile_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "generated-site-crawler-payload-quality-alert-notification-webhook-readiness-profile",
            "--webhook-url-env",
            "PAYLOAD_QUALITY_WEBHOOK_URL",
            "--allow-insecure-http",
            "--timeout-seconds",
            "9",
        ]
    )

    assert args.command == "generated-site-crawler-payload-quality-alert-notification-webhook-readiness-profile"
    assert args.webhook_url is None
    assert args.webhook_url_env == "PAYLOAD_QUALITY_WEBHOOK_URL"
    assert args.webhook_url_file is None
    assert args.allow_insecure_http is True
    assert args.timeout_seconds == 9


def test_parser_includes_frontier_ready_queue_lag_notification_worker_daemon_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "frontier-ready-queue-lag-notification-worker-daemon",
            "--worker-id",
            "frontier-lag-notifier-a",
            "--target-key",
            "ops-primary",
            "--webhook-url",
            "https://alerts.example.test/frontier-lag",
            "--webhook-url-env",
            "FRONTIER_LAG_WEBHOOK_URL",
            "--webhook-url-file",
            "/run/secrets/frontier-lag-webhook-url",
            "--send",
            "--allow-insecure-http",
            "--timeout-seconds",
            "9",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "180",
            "--retry-delay-seconds",
            "45",
            "--max-notifications-per-tick",
            "3",
            "--max-ticks",
            "2",
        ]
    )

    assert args.command == "frontier-ready-queue-lag-notification-worker-daemon"
    assert args.worker_id == "frontier-lag-notifier-a"
    assert args.target_key == "ops-primary"
    assert args.webhook_url == "https://alerts.example.test/frontier-lag"
    assert args.webhook_url_env == "FRONTIER_LAG_WEBHOOK_URL"
    assert args.webhook_url_file == "/run/secrets/frontier-lag-webhook-url"
    assert args.send is True
    assert args.allow_insecure_http is True
    assert args.timeout_seconds == 9
    assert args.tick_interval_seconds == 0.5
    assert args.visibility_timeout_seconds == 180
    assert args.retry_delay_seconds == 45
    assert args.max_notifications_per_tick == 3
    assert args.max_ticks == 2


def test_parser_includes_frontier_worker_lease_liveness_notification_worker_daemon_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "frontier-worker-lease-liveness-notification-worker-daemon",
            "--worker-id",
            "frontier-liveness-notifier-a",
            "--target-key",
            "ops-primary",
            "--webhook-url",
            "https://alerts.example.test/frontier-worker-liveness",
            "--webhook-url-env",
            "FRONTIER_LIVENESS_WEBHOOK_URL",
            "--webhook-url-file",
            "/run/secrets/frontier-liveness-webhook-url",
            "--send",
            "--allow-insecure-http",
            "--timeout-seconds",
            "9",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "180",
            "--retry-delay-seconds",
            "45",
            "--max-notifications-per-tick",
            "3",
            "--max-ticks",
            "2",
        ]
    )

    assert args.command == "frontier-worker-lease-liveness-notification-worker-daemon"
    assert args.worker_id == "frontier-liveness-notifier-a"
    assert args.target_key == "ops-primary"
    assert args.webhook_url == "https://alerts.example.test/frontier-worker-liveness"
    assert args.webhook_url_env == "FRONTIER_LIVENESS_WEBHOOK_URL"
    assert args.webhook_url_file == "/run/secrets/frontier-liveness-webhook-url"
    assert args.send is True
    assert args.allow_insecure_http is True
    assert args.timeout_seconds == 9
    assert args.tick_interval_seconds == 0.5
    assert args.visibility_timeout_seconds == 180
    assert args.retry_delay_seconds == 45
    assert args.max_notifications_per_tick == 3
    assert args.max_ticks == 2


def test_parser_includes_frontier_worker_lease_liveness_notification_webhook_readiness_profile_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "frontier-worker-lease-liveness-notification-webhook-readiness-profile",
            "--webhook-url-env",
            "FRONTIER_LIVENESS_WEBHOOK_URL",
            "--allow-insecure-http",
            "--timeout-seconds",
            "9",
        ]
    )

    assert args.command == "frontier-worker-lease-liveness-notification-webhook-readiness-profile"
    assert args.webhook_url is None
    assert args.webhook_url_env == "FRONTIER_LIVENESS_WEBHOOK_URL"
    assert args.webhook_url_file is None
    assert args.allow_insecure_http is True
    assert args.timeout_seconds == 9


def test_parser_includes_frontier_ready_queue_lag_notification_webhook_readiness_profile_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "frontier-ready-queue-lag-notification-webhook-readiness-profile",
            "--webhook-url-env",
            "FRONTIER_LAG_WEBHOOK_URL",
            "--allow-insecure-http",
            "--timeout-seconds",
            "9",
        ]
    )

    assert args.command == "frontier-ready-queue-lag-notification-webhook-readiness-profile"
    assert args.webhook_url is None
    assert args.webhook_url_env == "FRONTIER_LAG_WEBHOOK_URL"
    assert args.webhook_url_file is None
    assert args.allow_insecure_http is True
    assert args.timeout_seconds == 9


def test_parser_includes_generated_site_crawler_frontier_payload_extraction_writer_daemon_command() -> None:
    parser = build_parser()

    args = parser.parse_args(
        [
            "generated-site-crawler-frontier-payload-extraction-writer-daemon",
            "--crawler-id",
            "41",
            "--worker-id",
            "payload-worker-a",
            "--tick-interval-seconds",
            "0.25",
            "--limit",
            "25",
            "--max-source-bytes",
            "1024",
            "--max-text-chars",
            "500",
            "--apply",
            "--use-work-items",
            "--worker-group",
            "primary",
            "--worker-lease-duration-seconds",
            "60",
            "--worker-heartbeat-interval-seconds",
            "15",
            "--disable-worker-lease",
            "--visibility-timeout-seconds",
            "120",
            "--retry-delay-seconds",
            "30",
            "--max-ticks",
            "2",
        ]
    )

    assert args.command == "generated-site-crawler-frontier-payload-extraction-writer-daemon"
    assert args.crawler_id == 41
    assert args.worker_id == "payload-worker-a"
    assert args.tick_interval_seconds == 0.25
    assert args.limit == 25
    assert args.max_source_bytes == 1024
    assert args.max_text_chars == 500
    assert args.apply is True
    assert args.use_work_items is True
    assert args.worker_group == "primary"
    assert args.worker_lease_duration_seconds == 60
    assert args.worker_heartbeat_interval_seconds == 15
    assert args.disable_worker_lease is True
    assert args.visibility_timeout_seconds == 120
    assert args.retry_delay_seconds == 30
    assert args.max_ticks == 2


def test_parser_includes_generated_site_crawler_payload_extraction_work_item_commands() -> None:
    parser = build_parser()

    heartbeat_args = parser.parse_args(
        [
            "generated-site-crawler-payload-extraction-work-item-heartbeat",
            "--work-item-id",
            "801",
            "--worker-id",
            "payload-worker-a",
            "--claim-token",
            "claim-token-a",
            "--worker-stage",
            "reading_source",
        ]
    )
    renew_args = parser.parse_args(
        [
            "generated-site-crawler-payload-extraction-work-item-renew",
            "--work-item-id",
            "801",
            "--worker-id",
            "payload-worker-a",
            "--claim-token",
            "claim-token-a",
            "--visibility-timeout-seconds",
            "120",
        ]
    )
    liveness_args = parser.parse_args(
        [
            "generated-site-crawler-payload-extraction-work-item-liveness-profile",
            "--heartbeat-stale-after-seconds",
            "90",
            "--limit",
            "25",
        ]
    )

    assert heartbeat_args.command == "generated-site-crawler-payload-extraction-work-item-heartbeat"
    assert heartbeat_args.work_item_id == 801
    assert heartbeat_args.worker_id == "payload-worker-a"
    assert heartbeat_args.claim_token == "claim-token-a"
    assert heartbeat_args.worker_stage == "reading_source"
    assert renew_args.command == "generated-site-crawler-payload-extraction-work-item-renew"
    assert renew_args.work_item_id == 801
    assert renew_args.visibility_timeout_seconds == 120
    assert liveness_args.command == "generated-site-crawler-payload-extraction-work-item-liveness-profile"
    assert liveness_args.heartbeat_stale_after_seconds == 90
    assert liveness_args.limit == 25


def test_parser_includes_generated_site_crawler_payload_extraction_worker_lease_commands() -> None:
    parser = build_parser()

    acquire_args = parser.parse_args(
        [
            "generated-site-crawler-payload-extraction-worker-lease-acquire",
            "--worker-id",
            "payload-worker-a",
            "--worker-group",
            "primary",
            "--lease-duration-seconds",
            "60",
            "--heartbeat-interval-seconds",
            "15",
        ]
    )
    renew_args = parser.parse_args(
        [
            "generated-site-crawler-payload-extraction-worker-lease-renew",
            "--worker-id",
            "payload-worker-a",
            "--worker-group",
            "primary",
            "--lease-generation",
            "3",
        ]
    )
    release_args = parser.parse_args(
        [
            "generated-site-crawler-payload-extraction-worker-lease-release",
            "--worker-id",
            "payload-worker-a",
            "--worker-group",
            "primary",
            "--lease-generation",
            "3",
        ]
    )
    expire_args = parser.parse_args(
        [
            "generated-site-crawler-payload-extraction-worker-lease-expire-stale",
            "--worker-group",
            "primary",
            "--limit",
            "25",
        ]
    )
    liveness_args = parser.parse_args(
        [
            "generated-site-crawler-payload-extraction-worker-lease-liveness-profile",
            "--worker-group",
            "primary",
            "--limit",
            "25",
        ]
    )
    fleet_args = parser.parse_args(
        [
            "generated-site-crawler-payload-extraction-worker-fleet-profile",
            "--worker-group",
            "primary",
            "--limit",
            "25",
            "--heartbeat-stale-after-seconds",
            "90",
            "--target-ready-backlog-per-worker",
            "10",
            "--max-recommended-worker-count",
            "200",
        ]
    )

    assert acquire_args.command == "generated-site-crawler-payload-extraction-worker-lease-acquire"
    assert acquire_args.worker_id == "payload-worker-a"
    assert acquire_args.worker_group == "primary"
    assert acquire_args.lease_duration_seconds == 60
    assert acquire_args.heartbeat_interval_seconds == 15
    assert renew_args.command == "generated-site-crawler-payload-extraction-worker-lease-renew"
    assert renew_args.lease_generation == 3
    assert release_args.command == "generated-site-crawler-payload-extraction-worker-lease-release"
    assert release_args.lease_generation == 3
    assert expire_args.command == "generated-site-crawler-payload-extraction-worker-lease-expire-stale"
    assert expire_args.worker_group == "primary"
    assert expire_args.limit == 25
    assert liveness_args.command == "generated-site-crawler-payload-extraction-worker-lease-liveness-profile"
    assert liveness_args.worker_group == "primary"
    assert liveness_args.limit == 25
    assert fleet_args.command == "generated-site-crawler-payload-extraction-worker-fleet-profile"
    assert fleet_args.worker_group == "primary"
    assert fleet_args.limit == 25
    assert fleet_args.heartbeat_stale_after_seconds == 90
    assert fleet_args.target_ready_backlog_per_worker == 10
    assert fleet_args.max_recommended_worker_count == 200


def test_main_print_config_redacts_sensitive_values(capsys) -> None:
    settings = Settings(
        database_url="postgresql+psycopg://main:db-secret@localhost/db",
        trial_database_url="postgresql+psycopg://trial:trial-secret@localhost/db",
        secret_key="super-secret-key",
        s3_access_key_id="access-key-id",
        s3_secret_access_key="s3-secret",
    )

    with patch.object(sys, "argv", ["webarchiver", "print-config"]), patch(
        "webarchiver.main.get_settings",
        return_value=settings,
    ):
        main()

    output = capsys.readouterr().out
    payload = json.loads(output)
    assert payload["database_url"] == "[REDACTED]"
    assert payload["trial_database_url"] == "[REDACTED]"
    assert payload["secret_key"] == "[REDACTED]"
    assert payload["s3_access_key_id"] == "[REDACTED]"
    assert payload["s3_secret_access_key"] == "[REDACTED]"
    assert payload["host"] == "0.0.0.0"
    assert "db-secret" not in output
    assert "trial-secret" not in output
    assert "super-secret-key" not in output
    assert "access-key-id" not in output
    assert "s3-secret" not in output


def test_main_ai_provider_status_prints_sanitized_provider_status(capsys) -> None:
    provider_status = {
        "status": "configured",
        "model": "gpt-5.5",
        "provider_id": "codex_local",
        "provider_name": "codex-local",
        "base_url": "https://codex-compatible.example/v1",
        "wire_api": "responses",
        "config_path": "/tmp/config.toml",
        "api_key_configured": True,
        "api_key_source": "codex_auth_json",
    }

    with patch.object(sys, "argv", ["webarchiver", "ai-provider-status"]), patch(
        "webarchiver.main.build_ai_provider_status",
        return_value=provider_status,
    ) as build_status:
        main()

    build_status.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"status": "configured"' in output
    assert '"api_key_configured": true' in output
    assert '"api_key_source": "codex_auth_json"' in output
    sanitized_field_names = output.replace("api_key_configured", "").replace("api_key_source", "")
    assert "api_key" not in sanitized_field_names


def test_main_readiness_snapshot_prints_payload_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    payload = {
        "readiness_summary": {
            "status": "not_ready",
            "reasons": ["production secret key is not configured"],
            "checks": {"production_secret_configured": False},
        },
    }

    with patch.object(sys, "argv", ["webarchiver", "readiness-snapshot"]), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.build_readiness_snapshot", return_value=payload) as build_snapshot:
        main()

    session_factory.assert_called_once_with()
    build_snapshot.assert_called_once_with(db)
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == payload


def test_main_readiness_snapshot_prints_structured_error_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    leaked_key = "sk-" + ("a" * 24)

    with patch.object(sys, "argv", ["webarchiver", "readiness-snapshot"]), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch(
        "webarchiver.main.build_readiness_snapshot",
        side_effect=RuntimeError(f"database unavailable for {leaked_key}"),
    ) as build_snapshot:
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 1
        else:
            raise AssertionError("expected SystemExit")

    session_factory.assert_called_once_with()
    build_snapshot.assert_called_once_with(db)
    db.close.assert_called_once_with()
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "status": "error",
        "command": "readiness-snapshot",
        "error_kind": "RuntimeError",
        "message": "database unavailable for [REDACTED]",
    }
    assert leaked_key not in str(payload)


def test_main_ai_provider_smoke_prints_sanitized_smoke_result(capsys) -> None:
    smoke_result = {
        "status": "ok",
        "stage": "summarize_page",
        "provider": "claude",
        "model": "gpt-5.5",
        "summary_present": True,
    }

    with patch.object(sys, "argv", ["webarchiver", "ai-provider-smoke"]), patch(
        "webarchiver.main.build_ai_provider_smoke",
        return_value=smoke_result,
    ) as build_smoke:
        main()

    build_smoke.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"stage": "summarize_page"' in output
    assert "api_key" not in output


def test_main_ai_provider_smoke_exits_nonzero_on_error(capsys) -> None:
    smoke_result = {
        "status": "error",
        "stage": "summarize_page",
        "error_kind": "LLMProviderError",
        "message": "model request failed: PermissionDeniedError status_code=403 code=insufficient_quota",
    }

    with patch.object(sys, "argv", ["webarchiver", "ai-provider-smoke"]), patch(
        "webarchiver.main.build_ai_provider_smoke",
        return_value=smoke_result,
    ) as build_smoke:
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 1
        else:
            raise AssertionError("expected SystemExit")

    build_smoke.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"status": "error"' in output
    assert "insufficient_quota" in output


def test_main_productization_gate_prints_gate_and_exits_zero_when_ready(capsys) -> None:
    gate = {
        "status": "ready",
        "checks": {
            "ai_provider_configured": True,
            "ai_provider_live_smoke": True,
            "readiness_snapshot_ready": True,
        },
        "reasons": ["Productization gate checks are ready"],
    }

    with patch.object(sys, "argv", ["webarchiver", "productization-gate"]), patch(
        "webarchiver.main.build_productization_gate",
        return_value=gate,
    ) as build_gate:
        main()

    build_gate.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == gate


def test_main_ai_response_cache_maintenance_prints_profile(capsys) -> None:
    expected = {
        "profile": "webarchiver-ai-provider-local-json-response-cache-maintenance-v1",
        "deleted_entry_count": 2,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "ai-response-cache-maintenance",
            "--cache-dir",
            "/tmp/cache",
            "--ttl-seconds",
            "60",
            "--max-entry-bytes",
            "4096",
            "--limit",
            "5",
            "--apply",
        ],
    ), patch(
        "webarchiver.main.ai_response_cache_maintenance_profile",
        return_value=expected,
    ) as maintenance:
        main()

    maintenance.assert_called_once_with(
        cache_dir="/tmp/cache",
        ttl_seconds=60,
        max_entry_bytes=4096,
        limit=5,
        apply=True,
    )
    assert json.loads(capsys.readouterr().out) == expected


def test_main_productization_gate_exits_nonzero_when_gate_not_ready(capsys) -> None:
    gate = {
        "status": "not_ready",
        "checks": {
            "ai_provider_configured": True,
            "ai_provider_live_smoke": False,
            "readiness_snapshot_ready": True,
        },
        "reasons": ["AI provider live smoke failed"],
    }

    with patch.object(sys, "argv", ["webarchiver", "productization-gate"]), patch(
        "webarchiver.main.build_productization_gate",
        return_value=gate,
    ) as build_gate:
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 1
        else:
            raise AssertionError("expected SystemExit")

    build_gate.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == gate


def test_main_generate_secret_key_prints_secret_payload(capsys) -> None:
    with patch.object(sys, "argv", ["webarchiver", "generate-secret-key"]), patch(
        "webarchiver.main.generate_secret_key",
        return_value="generated-secret",
    ) as generate_secret:
        main()

    generate_secret.assert_called_once_with()
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "env": "WEBARCHIVER_SECRET_KEY",
        "value": "generated-secret",
    }


def test_generate_secret_key_returns_urlsafe_secret() -> None:
    from webarchiver.main import generate_secret_key

    secret = generate_secret_key()

    assert len(secret) >= 32
    assert "\n" not in secret
    assert " " not in secret
    assert secret not in {"change-me-in-production", "replace-with-at-least-32-random-characters"}


def test_build_productization_gate_requires_configured_provider_and_live_smoke() -> None:
    from webarchiver.main import build_productization_gate

    provider_status = {
        "status": "configured",
        "model": "gpt-5.5",
        "api_key_configured": True,
        "api_key_source": "codex_auth_json",
    }
    smoke = {
        "status": "summarized",
        "stage": "summarize_page",
        "summary_present": True,
        "provider_status": provider_status,
    }
    readiness = {
        "readiness_summary": {
            "status": "ready",
            "checks": {"production_secret_configured": True},
            "reasons": ["ready"],
        }
    }

    gate = build_productization_gate(
        provider_status_fn=MagicMock(return_value=provider_status),
        smoke_fn=MagicMock(return_value=smoke),
        readiness_snapshot_fn=MagicMock(return_value=readiness),
    )

    assert gate == {
        "status": "ready",
        "checks": {
            "ai_provider_configured": True,
            "ai_provider_live_smoke": True,
            "readiness_snapshot_ready": True,
        },
        "reasons": ["Productization gate checks are ready"],
        "ai_provider": provider_status,
        "ai_provider_smoke": smoke,
        "readiness": readiness,
    }


def test_build_productization_gate_reports_live_smoke_failure_without_leaking_secrets() -> None:
    from webarchiver.main import build_productization_gate

    provider_status = {
        "status": "configured",
        "model": "gpt-5.5",
        "api_key_configured": True,
        "api_key_source": "codex_auth_json",
    }
    smoke = {
        "status": "error",
        "stage": "summarize_page",
        "error_kind": "LLMProviderError",
        "message": "model request failed: PermissionDeniedError status_code=403 code=insufficient_quota",
        "api_key": "must-not-leak",
        "provider_status": provider_status,
    }
    readiness = {
        "readiness_summary": {
            "status": "ready",
            "checks": {"production_secret_configured": True},
            "reasons": ["ready"],
        }
    }

    gate = build_productization_gate(
        provider_status_fn=MagicMock(return_value=provider_status),
        smoke_fn=MagicMock(return_value=smoke),
        readiness_snapshot_fn=MagicMock(return_value=readiness),
    )

    assert gate["status"] == "not_ready"
    assert gate["checks"] == {
        "ai_provider_configured": True,
        "ai_provider_live_smoke": False,
        "readiness_snapshot_ready": True,
    }
    assert gate["reasons"] == ["AI provider live smoke failed"]
    assert "must-not-leak" not in str(gate)
    assert "api_key_configured" in str(gate)


def test_build_productization_gate_requires_ready_readiness_snapshot() -> None:
    from webarchiver.main import build_productization_gate

    provider_status = {"status": "configured", "api_key_configured": True}
    smoke = {"status": "summarized", "summary_present": True}
    readiness = {
        "readiness_summary": {
            "status": "not_ready",
            "checks": {"production_secret_configured": False},
            "reasons": ["production secret key is not configured"],
        }
    }

    gate = build_productization_gate(
        provider_status_fn=MagicMock(return_value=provider_status),
        smoke_fn=MagicMock(return_value=smoke),
        readiness_snapshot_fn=MagicMock(return_value=readiness),
    )

    assert gate["status"] == "not_ready"
    assert gate["checks"] == {
        "ai_provider_configured": True,
        "ai_provider_live_smoke": True,
        "readiness_snapshot_ready": False,
    }
    assert gate["reasons"] == ["Readiness snapshot is not ready"]
    assert gate["readiness"] == readiness


def test_build_productization_gate_returns_structured_readiness_error() -> None:
    from webarchiver.main import build_productization_gate

    gate = build_productization_gate(
        provider_status_fn=MagicMock(return_value={"status": "configured", "api_key_configured": True}),
        smoke_fn=MagicMock(return_value={"status": "summarized", "summary_present": True}),
        readiness_snapshot_fn=MagicMock(side_effect=RuntimeError("database unavailable for sk-" + ("a" * 24))),
    )

    assert gate["status"] == "not_ready"
    assert gate["checks"] == {
        "ai_provider_configured": True,
        "ai_provider_live_smoke": True,
        "readiness_snapshot_ready": False,
    }
    assert gate["reasons"] == ["Readiness snapshot failed"]
    assert gate["readiness"] == {
        "status": "error",
        "error_kind": "RuntimeError",
        "message": "database unavailable for [REDACTED]",
    }


def test_build_ai_provider_smoke_sanitizes_provider_result() -> None:
    from webarchiver.main import build_ai_provider_smoke

    provider = MagicMock()
    config = SimpleNamespace(
        api_key="secret-value",
        api_key_source="codex_auth_json",
        public_lineage=lambda: {
            "model": "gpt-5.5",
            "provider_id": "aixj_vip1",
            "provider_name": "aixj_vip",
            "base_url": "https://codex-compatible.example/v1",
            "wire_api": "responses",
            "config_path": "/tmp/config.toml",
        },
    )
    provider._config_resolver.return_value = config
    provider.summarize_page.return_value = {
        "provider": "claude",
        "stage": "summarize_page",
        "model": "gpt-5.5",
        "status": "summarized",
        "summary": "A static smoke snapshot.",
        "confidence": 0.8,
        "lineage": {
            "provider_id": "aixj_vip1",
            "provider_name": "aixj_vip",
            "api_key": "must-not-leak",
            "session_token": "must-not-leak",
        },
        "prompt": {
            "key": "webarchiver.page_summary",
            "version": "2026-05-11.1",
            "schema_name": "webarchiver_page_summary",
            "response_schema": {"type": "object"},
        },
    }

    result = build_ai_provider_smoke(provider=provider)

    provider.summarize_page.assert_called_once()
    assert result == {
        "status": "summarized",
        "stage": "summarize_page",
        "provider": "claude",
        "model": "gpt-5.5",
        "summary_present": True,
        "summary_length": 24,
        "confidence": 0.8,
        "lineage": {
            "provider_id": "aixj_vip1",
            "provider_name": "aixj_vip",
        },
        "prompt": {
            "key": "webarchiver.page_summary",
            "version": "2026-05-11.1",
            "schema_name": "webarchiver_page_summary",
        },
        "provider_status": {
            "status": "configured",
            "model": "gpt-5.5",
            "provider_id": "aixj_vip1",
            "provider_name": "aixj_vip",
            "base_url": "https://codex-compatible.example/v1",
            "wire_api": "responses",
            "config_path": "/tmp/config.toml",
            "api_key_configured": True,
            "api_key_source": "codex_auth_json",
        },
    }
    assert "secret-value" not in str(result)


def test_build_ai_provider_smoke_rejects_empty_summary_result() -> None:
    from webarchiver.main import build_ai_provider_smoke

    provider = MagicMock()
    config = SimpleNamespace(
        api_key="secret-value",
        api_key_source="codex_auth_json",
        public_lineage=lambda: {
            "model": "gpt-5.5",
            "provider_id": "aixj_vip1",
            "provider_name": "aixj_vip",
            "base_url": "https://codex-compatible.example/v1",
            "wire_api": "responses",
            "config_path": "/tmp/config.toml",
        },
    )
    provider._config_resolver.return_value = config
    provider.summarize_page.return_value = {
        "provider": "claude",
        "stage": "summarize_page",
        "model": "gpt-5.5",
        "status": "summarized",
        "summary": "   ",
        "lineage": {
            "provider_id": "aixj_vip1",
            "api_key": "must-not-leak",
        },
        "prompt": {
            "key": "webarchiver.page_summary",
            "version": "2026-05-11.1",
            "schema_name": "webarchiver_page_summary",
        },
    }

    result = build_ai_provider_smoke(provider=provider)

    assert result == {
        "status": "error",
        "stage": "summarize_page",
        "error_kind": "InvalidProviderOutput",
        "message": "AI provider smoke response did not include a non-empty summary",
        "provider": "claude",
        "model": "gpt-5.5",
        "summary_present": False,
        "summary_length": 0,
        "lineage": {
            "provider_id": "aixj_vip1",
        },
        "prompt": {
            "key": "webarchiver.page_summary",
            "version": "2026-05-11.1",
            "schema_name": "webarchiver_page_summary",
        },
        "provider_status": {
            "status": "configured",
            "model": "gpt-5.5",
            "provider_id": "aixj_vip1",
            "provider_name": "aixj_vip",
            "base_url": "https://codex-compatible.example/v1",
            "wire_api": "responses",
            "config_path": "/tmp/config.toml",
            "api_key_configured": True,
            "api_key_source": "codex_auth_json",
        },
    }
    assert "secret-value" not in str(result)
    assert "must-not-leak" not in str(result)


def test_build_ai_provider_smoke_returns_structured_failure_payload() -> None:
    from webarchiver.main import build_ai_provider_smoke

    provider = MagicMock()
    config = SimpleNamespace(
        api_key="secret-value",
        api_key_source="codex_auth_json",
        public_lineage=lambda: {
            "model": "gpt-5.5",
            "provider_id": "aixj_vip1",
            "provider_name": "aixj_vip",
            "base_url": "https://codex-compatible.example/v1",
            "wire_api": "responses",
            "config_path": "/tmp/config.toml",
        },
    )
    provider._config_resolver.return_value = config
    provider.summarize_page.side_effect = RuntimeError("Invalid API key")

    result = build_ai_provider_smoke(provider=provider)

    assert result == {
        "status": "error",
        "stage": "summarize_page",
        "error_kind": "RuntimeError",
        "message": "Invalid API key",
        "provider_status": {
            "status": "configured",
            "model": "gpt-5.5",
            "provider_id": "aixj_vip1",
            "provider_name": "aixj_vip",
            "base_url": "https://codex-compatible.example/v1",
            "wire_api": "responses",
            "config_path": "/tmp/config.toml",
            "api_key_configured": True,
            "api_key_source": "codex_auth_json",
        },
    }
    assert "secret-value" not in str(result)


def test_build_ai_provider_smoke_redacts_secret_shaped_failure_messages() -> None:
    from webarchiver.main import build_ai_provider_smoke

    leaked_key = "sk-" + ("a" * 24)
    provider = MagicMock()
    provider.summarize_page.side_effect = RuntimeError(f"Incorrect API key: {leaked_key}")

    result = build_ai_provider_smoke(provider=provider)

    assert result["message"] == "Incorrect API key: [REDACTED]"
    assert leaked_key not in str(result)


def test_main_bootstrap_runs_archive_service_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    archive_service = MagicMock()
    archive_service.bootstrap.return_value = {"seed_script_count": 4}

    with patch.object(sys, "argv", ["webarchiver", "bootstrap"]), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.archive_service", archive_service):
        main()

    session_factory.assert_called_once_with()
    archive_service.bootstrap.assert_called_once_with(db)
    db.close.assert_called_once_with()
    assert '"seed_script_count": 4' in capsys.readouterr().out


def test_main_storage_audit_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"mode": "audit", "orphan_count": 1, "orphan_keys": ["tmp/orphan.bin"]}

    with patch.object(sys, "argv", ["webarchiver", "storage-audit", "--prefix", "tmp/", "--limit", "5"]), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.audit_artifact_storage", return_value=report) as audit_storage:
        main()

    session_factory.assert_called_once_with()
    audit_storage.assert_called_once_with(db, prefix="tmp/", limit=5)
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"mode": "audit"' in output
    assert '"orphan_count": 1' in output


def test_main_storage_audit_delete_calls_cleanup(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"mode": "delete", "deleted_count": 1, "deleted_keys": ["tmp/orphan.bin"]}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--delete",
            "--limit",
            "2",
            "--min-age-seconds",
            "86400",
            "--require-approved-plan-id",
            "artifact-delete-plan:abc123",
        ],
    ), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.cleanup_orphan_artifacts", return_value=report) as cleanup_storage:
        main()

    session_factory.assert_called_once_with()
    cleanup_storage.assert_called_once_with(
        db,
        prefix=None,
        limit=2,
        min_age_seconds=86_400,
        required_approved_plan_id="artifact-delete-plan:abc123",
    )
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"mode": "delete"' in output
    assert '"deleted_count": 1' in output


def test_main_storage_audit_delete_approved_plan_page_reads_plan_and_uses_page_delete(tmp_path, capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    plan = {
        "profile": "content-addressed-artifact-deletion-plan-page-v1",
        "plan_id": "artifact-delete-plan:abc123",
        "plan_digest": "sha256:" + "a" * 64,
    }
    plan_path = tmp_path / "page-plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    report = {"profile": "content-addressed-artifact-deletion-plan-page-delete-v1", "deleted_count": 1}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--delete",
            "--approved-plan-page",
            str(plan_path),
        ],
    ), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch(
        "webarchiver.main.cleanup_orphan_artifacts_for_deletion_plan_page",
        return_value=report,
    ) as cleanup_page:
        main()

    cleanup_page.assert_called_once_with(db, plan)
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "content-addressed-artifact-deletion-plan-page-delete-v1"' in output
    assert '"deleted_count": 1' in output


def test_main_storage_audit_reference_profile_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "content-addressed-artifact-reference-profile-v1", "multi_reference_key_count": 1}

    with patch.object(sys, "argv", ["webarchiver", "storage-audit", "--reference-profile", "--limit", "5"]), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.artifact_storage_reference_profile", return_value=report) as reference_profile:
        main()

    session_factory.assert_called_once_with()
    reference_profile.assert_called_once_with(db, limit=5)
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "content-addressed-artifact-reference-profile-v1"' in output
    assert '"multi_reference_key_count": 1' in output


def test_main_storage_audit_payload_contract_profile_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "webarchiver-unified-payload-contract-profile-v1",
        "contract_status": "gaps_found",
    }

    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--payload-contract-profile", "--limit", "5"],
    ), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.artifact_payload_contract_profile", return_value=report) as contract_profile:
        main()

    session_factory.assert_called_once_with()
    contract_profile.assert_called_once_with(db, limit=5)
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "webarchiver-unified-payload-contract-profile-v1"' in output
    assert '"contract_status": "gaps_found"' in output


def test_main_storage_audit_cost_observation_profile_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "artifact-storage-cost-observation-profile-v1",
        "storage_observation_summary": {"observed_storage_bytes_total": 123},
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--cost-observation-profile",
            "--limit",
            "5",
            "--storage-price-usd-per-gib-month",
            "0.023",
            "--request-price-usd-per-million-operations",
            "0.4",
            "--inventory-scan-price-usd-per-million-objects",
            "0.0025",
            "--fixity-read-price-usd-per-gib",
            "0.01",
        ],
    ), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.artifact_storage_cost_observation_profile", return_value=report) as cost_profile:
        main()

    session_factory.assert_called_once_with()
    cost_profile.assert_called_once_with(
        db,
        limit=5,
        storage_price_usd_per_gib_month=0.023,
        request_price_usd_per_million_operations=0.4,
        inventory_scan_price_usd_per_million_objects=0.0025,
        fixity_read_price_usd_per_gib=0.01,
    )
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "artifact-storage-cost-observation-profile-v1"' in output
    assert '"observed_storage_bytes_total": 123' in output


def test_main_storage_audit_price_version_record_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "artifact-storage-price-version-record-v1",
        "record_status": "inserted",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--storage-price-version-record",
            "--storage-price-provider",
            "aws",
            "--storage-price-backend",
            "s3",
            "--storage-price-class",
            "standard",
            "--storage-price-region",
            "us-east-1",
            "--storage-price-version",
            "2026-05",
            "--storage-price-usd-per-gib-month",
            "0.023",
            "--request-price-usd-per-million-operations",
            "0.4",
            "--inventory-scan-price-usd-per-million-objects",
            "0.0025",
            "--fixity-read-price-usd-per-gib",
            "0.01",
            "--storage-price-effective-from",
            "2026-05-01T00:00:00Z",
            "--storage-price-source",
            "operator-price-card",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.record_artifact_storage_price_version",
        return_value=report,
    ) as record_price:
        main()

    record_price.assert_called_once_with(
        db,
        provider="aws",
        storage_backend="s3",
        storage_class="standard",
        region="us-east-1",
        price_version="2026-05",
        currency="USD",
        storage_price_usd_per_gib_month=0.023,
        request_price_usd_per_million_operations=0.4,
        inventory_scan_price_usd_per_million_objects=0.0025,
        fixity_read_price_usd_per_gib=0.01,
        effective_from="2026-05-01T00:00:00Z",
        effective_to=None,
        source="operator-price-card",
        status="active",
    )
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "artifact-storage-price-version-record-v1"' in output


def test_main_storage_audit_price_table_profile_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "artifact-storage-price-table-profile-v1", "price_version_count": 1}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--storage-price-table-profile",
            "--storage-price-provider",
            "aws",
            "--storage-price-backend",
            "s3",
            "--storage-price-class",
            "standard",
            "--limit",
            "5",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.artifact_storage_price_table_profile",
        return_value=report,
    ) as price_table:
        main()

    price_table.assert_called_once_with(
        db,
        limit=5,
        provider="aws",
        storage_backend="s3",
        storage_class="standard",
        region=None,
    )
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "artifact-storage-price-table-profile-v1"' in output


def test_main_storage_audit_billing_reconciliation_record_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "artifact-storage-billing-reconciliation-record-v1", "record_status": "inserted"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--storage-billing-reconciliation-record",
            "--storage-price-provider",
            "aws",
            "--storage-price-backend",
            "s3",
            "--storage-price-class",
            "standard",
            "--storage-price-region",
            "us-east-1",
            "--storage-billing-period-start",
            "2026-05-01T00:00:00Z",
            "--storage-billing-period-end",
            "2026-06-01T00:00:00Z",
            "--storage-provider-billed-cost",
            "1.23",
            "--storage-billing-source",
            "provider-summary",
            "--limit",
            "25",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.record_artifact_storage_billing_reconciliation",
        return_value=report,
    ) as record_billing:
        main()

    record_billing.assert_called_once_with(
        db,
        provider="aws",
        storage_backend="s3",
        storage_class="standard",
        region="us-east-1",
        billing_period_start="2026-05-01T00:00:00Z",
        billing_period_end="2026-06-01T00:00:00Z",
        provider_billed_cost=1.23,
        currency="USD",
        source="provider-summary",
        limit=25,
        use_invoice_line_summaries=False,
    )
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "artifact-storage-billing-reconciliation-record-v1"' in output


def test_main_storage_audit_billing_reconciliation_record_can_use_invoice_summaries(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "artifact-storage-billing-reconciliation-record-v1", "record_status": "inserted"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--storage-billing-reconciliation-record",
            "--storage-price-provider",
            "aws",
            "--storage-price-backend",
            "s3",
            "--storage-price-class",
            "standard",
            "--storage-billing-period-start",
            "2026-05-01T00:00:00Z",
            "--storage-billing-period-end",
            "2026-06-01T00:00:00Z",
            "--storage-billing-use-invoice-line-summaries",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.record_artifact_storage_billing_reconciliation",
        return_value=report,
    ) as record_billing:
        main()

    record_billing.assert_called_once_with(
        db,
        provider="aws",
        storage_backend="s3",
        storage_class="standard",
        region=None,
        billing_period_start="2026-05-01T00:00:00Z",
        billing_period_end="2026-06-01T00:00:00Z",
        provider_billed_cost=None,
        currency="USD",
        source=None,
        limit=100,
        use_invoice_line_summaries=True,
    )
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "artifact-storage-billing-reconciliation-record-v1"' in output


def test_main_storage_audit_billing_reconciliation_profile_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "artifact-storage-billing-reconciliation-profile-v1", "reconciliation_count": 1}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--storage-billing-reconciliation-profile",
            "--storage-price-provider",
            "aws",
            "--storage-reconciliation-status",
            "delta_observed",
            "--limit",
            "5",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.artifact_storage_billing_reconciliation_profile",
        return_value=report,
    ) as billing_profile:
        main()

    billing_profile.assert_called_once_with(db, limit=5, provider="aws", status="delta_observed")
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "artifact-storage-billing-reconciliation-profile-v1"' in output


def test_main_storage_audit_invoice_line_summary_record_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "artifact-storage-invoice-line-summary-record-v1", "record_status": "inserted"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--storage-invoice-line-summary-record",
            "--storage-price-provider",
            "aws",
            "--storage-price-backend",
            "s3",
            "--storage-price-class",
            "standard",
            "--storage-price-region",
            "us-east-1",
            "--storage-billing-period-start",
            "2026-05-01T00:00:00Z",
            "--storage-billing-period-end",
            "2026-06-01T00:00:00Z",
            "--storage-invoice-line-kind",
            "storage_gib_month",
            "--storage-invoice-usage-unit",
            "gib_month",
            "--storage-invoice-usage-quantity",
            "12.5",
            "--storage-invoice-billed-cost",
            "0.29",
            "--storage-invoice-source-identifier",
            "invoice-raw-2026-05",
            "--storage-invoice-line-identifier",
            "line-001",
            "--storage-invoice-source",
            "provider-invoice-export",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.record_artifact_storage_invoice_line_summary",
        return_value=report,
    ) as record_invoice:
        main()

    record_invoice.assert_called_once_with(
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
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "artifact-storage-invoice-line-summary-record-v1"' in output


def test_main_storage_audit_invoice_line_summary_profile_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "artifact-storage-invoice-line-summary-profile-v1", "invoice_line_summary_count": 1}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--storage-invoice-line-summary-profile",
            "--storage-price-provider",
            "aws",
            "--storage-invoice-line-kind",
            "storage_gib_month",
            "--limit",
            "5",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.artifact_storage_invoice_line_summary_profile",
        return_value=report,
    ) as invoice_profile:
        main()

    invoice_profile.assert_called_once_with(db, limit=5, provider="aws", invoice_line_kind="storage_gib_month")
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "artifact-storage-invoice-line-summary-profile-v1"' in output


def test_main_storage_audit_cost_allocation_record_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "artifact-storage-cost-allocation-record-v1", "record_status": "inserted"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--storage-cost-allocation-record",
            "--storage-cost-scope-kind",
            "project",
            "--storage-cost-scope-identifier",
            "project-alpha",
            "--storage-allocation-ratio",
            "0.25",
            "--storage-reconciliation-key-hash-prefix",
            "abc123",
            "--storage-allocation-basis",
            "operator_supplied_ratio",
            "--storage-allocation-source",
            "operator-cost-center-map",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.record_artifact_storage_cost_allocation",
        return_value=report,
    ) as record_allocation:
        main()

    record_allocation.assert_called_once_with(
        db,
        cost_scope_kind="project",
        cost_scope_identifier="project-alpha",
        allocation_ratio=0.25,
        allocation_basis="operator_supplied_ratio",
        reconciliation_key_hash_prefix="abc123",
        provider=None,
        billing_period_start=None,
        billing_period_end=None,
        source_cost=None,
        source="operator-cost-center-map",
    )
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "artifact-storage-cost-allocation-record-v1"' in output


def test_main_storage_audit_cost_allocation_profile_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "artifact-storage-cost-allocation-profile-v1", "allocation_count": 1}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--storage-cost-allocation-profile",
            "--storage-cost-scope-kind",
            "project",
            "--storage-price-provider",
            "aws",
            "--limit",
            "5",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.artifact_storage_cost_allocation_profile",
        return_value=report,
    ) as allocation_profile:
        main()

    allocation_profile.assert_called_once_with(db, limit=5, cost_scope_kind="project", provider="aws")
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "artifact-storage-cost-allocation-profile-v1"' in output


def test_main_storage_audit_missing_reference_profile_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "s3-inventory-ozone-inspired-artifact-missing-reference-profile-v1",
        "missing_storage_key_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--missing-reference-profile", "--prefix", "get-artifacts/", "--limit", "5"],
    ), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.artifact_storage_missing_reference_profile", return_value=report) as missing_profile:
        main()

    session_factory.assert_called_once_with()
    missing_profile.assert_called_once_with(db, prefix="get-artifacts/", limit=5)
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "s3-inventory-ozone-inspired-artifact-missing-reference-profile-v1"' in output
    assert '"missing_storage_key_count": 1' in output


def test_main_storage_audit_object_lock_verification_profile_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "s3-object-lock-inspired-artifact-retention-verification-profile-v1",
        "checked_storage_key_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--object-lock-verification-profile",
            "--prefix",
            "get-artifacts/",
            "--limit",
            "5",
        ],
    ), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch(
        "webarchiver.main.artifact_storage_object_lock_verification_profile",
        return_value=report,
    ) as verification_profile:
        main()

    session_factory.assert_called_once_with()
    verification_profile.assert_called_once_with(db, prefix="get-artifacts/", limit=5)
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "s3-object-lock-inspired-artifact-retention-verification-profile-v1"' in output
    assert '"checked_storage_key_count": 1' in output


def test_main_storage_audit_immutable_write_policy_audit_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "content-addressed-artifact-immutable-write-policy-audit-v1",
        "digest_path_mismatch_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--immutable-write-policy-audit", "--prefix", "get-artifacts/", "--limit", "5"],
    ), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch(
        "webarchiver.main.artifact_storage_immutable_write_policy_audit",
        return_value=report,
    ) as immutable_audit:
        main()

    session_factory.assert_called_once_with()
    immutable_audit.assert_called_once_with(db, prefix="get-artifacts/", limit=5)
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "content-addressed-artifact-immutable-write-policy-audit-v1"' in output
    assert '"digest_path_mismatch_count": 1' in output


def test_main_storage_audit_immutable_write_policy_audit_page_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "content-addressed-artifact-immutable-write-policy-audit-page-v1",
        "next_cursor": "cursor-2",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--immutable-write-policy-audit",
            "--page",
            "--prefix",
            "get-artifacts/",
            "--limit",
            "5",
            "--cursor",
            "cursor-1",
        ],
    ), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch(
        "webarchiver.main.artifact_storage_immutable_write_policy_audit_page",
        return_value=report,
    ) as immutable_audit_page:
        main()

    session_factory.assert_called_once_with()
    immutable_audit_page.assert_called_once_with(db, prefix="get-artifacts/", limit=5, cursor="cursor-1")
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "content-addressed-artifact-immutable-write-policy-audit-page-v1"' in output
    assert '"next_cursor": "cursor-2"' in output


def test_main_storage_audit_inventory_audit_plan_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "s3-inventory-inspired-artifact-storage-inventory-audit-plan-v1",
        "estimated_objects_per_shard": 976_563,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--inventory-audit-plan",
            "--expected-object-count",
            "1000000000",
            "--average-key-bytes",
            "96",
            "--inventory-frequency",
            "daily",
            "--shard-count",
            "1024",
        ],
    ), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.artifact_storage_inventory_audit_plan", return_value=report) as inventory_plan:
        main()

    session_factory.assert_called_once_with()
    inventory_plan.assert_called_once_with(
        expected_object_count=1_000_000_000,
        average_key_bytes=96,
        inventory_frequency="daily",
        shard_count=1024,
    )
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "s3-inventory-inspired-artifact-storage-inventory-audit-plan-v1"' in output
    assert '"estimated_objects_per_shard": 976563' in output


def test_main_storage_audit_ocfl_lifecycle_plan_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "ocfl-inspired-content-addressed-artifact-lifecycle-plan-v1",
        "estimated_inventory_segment_count": 1000,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--ocfl-lifecycle-plan",
            "--expected-payload-object-count",
            "1000000000",
            "--average-payload-bytes",
            "65536",
            "--inventory-segment-object-count",
            "1000000",
            "--average-inventory-entry-bytes",
            "192",
            "--shard-count",
            "1024",
        ],
    ), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.artifact_storage_ocfl_lifecycle_plan", return_value=report) as lifecycle_plan:
        main()

    session_factory.assert_called_once_with()
    lifecycle_plan.assert_called_once_with(
        expected_payload_object_count=1_000_000_000,
        average_payload_bytes=65_536,
        inventory_segment_object_count=1_000_000,
        average_inventory_entry_bytes=192,
        shard_count=1024,
    )
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "ocfl-inspired-content-addressed-artifact-lifecycle-plan-v1"' in output
    assert '"estimated_inventory_segment_count": 1000' in output


def test_main_storage_audit_backend_capability_profile_prints_report_without_db_session(capsys) -> None:
    report = {
        "profile": "artifact-storage-backend-capability-profile-v1",
        "backend": "s3-compatible",
    }

    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--backend-capability-profile"],
    ), patch("webarchiver.main.SessionLocal") as session_factory, patch(
        "webarchiver.main.artifact_storage_backend_capability_profile",
        return_value=report,
    ) as capability_profile:
        main()

    session_factory.assert_not_called()
    capability_profile.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "artifact-storage-backend-capability-profile-v1"' in output
    assert '"backend": "s3-compatible"' in output


def test_main_storage_audit_deletion_plan_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "content-addressed-artifact-deletion-plan-v1", "candidate_delete_count": 1}

    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--deletion-plan", "--limit", "5", "--min-age-seconds", "86400"],
    ), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.artifact_storage_deletion_plan", return_value=report) as deletion_plan:
        main()

    session_factory.assert_called_once_with()
    deletion_plan.assert_called_once_with(db, prefix=None, limit=5, min_age_seconds=86_400)
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "content-addressed-artifact-deletion-plan-v1"' in output
    assert '"candidate_delete_count": 1' in output


def test_main_storage_audit_deletion_plan_page_prints_report_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "content-addressed-artifact-deletion-plan-page-v1", "next_cursor": "cursor-2"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--deletion-plan",
            "--page",
            "--cursor",
            "cursor-1",
            "--limit",
            "5",
            "--min-age-seconds",
            "86400",
        ],
    ), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.artifact_storage_deletion_plan_page", return_value=report) as deletion_plan_page:
        main()

    session_factory.assert_called_once_with()
    deletion_plan_page.assert_called_once_with(
        db,
        prefix=None,
        limit=5,
        cursor="cursor-1",
        min_age_seconds=86_400,
    )
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "content-addressed-artifact-deletion-plan-page-v1"' in output
    assert '"next_cursor": "cursor-2"' in output


def test_main_storage_audit_approve_plan_reads_plan_file_and_records_approval(tmp_path, capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    plan = {
        "profile": "content-addressed-artifact-deletion-plan-v1",
        "plan_id": "artifact-delete-plan:abc123",
        "plan_digest": "sha256:" + "a" * 64,
        "plan_fingerprint": {"candidate_delete_count": 1},
        "candidate_delete_count": 1,
        "blocked_referenced_count": 0,
    }
    plan_path = tmp_path / "deletion-plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    report = {"profile": "content-addressed-artifact-deletion-approval-v1", "plan_id": plan["plan_id"]}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--approve-plan",
            str(plan_path),
            "--approved-by",
            "alice",
            "--approval-note",
            "ticket 42",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.approve_artifact_storage_deletion_plan",
        return_value=report,
    ) as approve_plan:
        main()

    session_factory.assert_called_once_with()
    approve_plan.assert_called_once_with(db, plan, approved_by="alice", approval_note="ticket 42")
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "content-addressed-artifact-deletion-approval-v1"' in output
    assert '"plan_id": "artifact-delete-plan:abc123"' in output


def test_main_storage_audit_approval_status_prints_latest_decision_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "content-addressed-artifact-deletion-approval-status-v1",
        "plan_id": "artifact-delete-plan:abc123",
        "latest_decision": "approved",
        "deletion_gate_open": True,
    }

    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--approval-status", "artifact-delete-plan:abc123"],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.artifact_storage_deletion_approval_status",
        return_value=report,
    ) as approval_status:
        main()

    session_factory.assert_called_once_with()
    approval_status.assert_called_once_with(db, plan_id="artifact-delete-plan:abc123")
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"profile": "content-addressed-artifact-deletion-approval-status-v1"' in output
    assert '"deletion_gate_open": true' in output


def test_main_storage_audit_approval_status_reads_current_plan_file(tmp_path, capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    plan = {
        "plan_id": "artifact-delete-plan:abc123",
        "plan_digest": "sha256:" + "a" * 64,
        "candidate_delete_keys": ["must-not-copy"],
    }
    plan_path = tmp_path / "deletion-plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    report = {
        "profile": "content-addressed-artifact-deletion-approval-status-v1",
        "current_plan_digest_matches_latest": True,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--approval-status",
            "artifact-delete-plan:abc123",
            "--approval-status-plan",
            str(plan_path),
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.artifact_storage_deletion_approval_status",
        return_value=report,
    ) as approval_status:
        main()

    approval_status.assert_called_once_with(db, plan_id="artifact-delete-plan:abc123", current_plan=plan)
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"current_plan_digest_matches_latest": true' in output


def test_main_storage_audit_reference_profile_rejects_delete_mode() -> None:
    with patch.object(sys, "argv", ["webarchiver", "storage-audit", "--reference-profile", "--delete"]):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_payload_contract_profile_rejects_delete_mode() -> None:
    with patch.object(sys, "argv", ["webarchiver", "storage-audit", "--payload-contract-profile", "--delete"]):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_cost_price_option_requires_cost_observation_profile() -> None:
    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--storage-price-usd-per-gib-month", "0.023"],
    ):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_immutable_write_policy_audit_rejects_delete_mode() -> None:
    with patch.object(sys, "argv", ["webarchiver", "storage-audit", "--immutable-write-policy-audit", "--delete"]):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_immutable_write_policy_audit_rejects_reference_profile_mode() -> None:
    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--immutable-write-policy-audit", "--reference-profile"],
    ):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_deletion_plan_rejects_delete_mode() -> None:
    with patch.object(sys, "argv", ["webarchiver", "storage-audit", "--deletion-plan", "--delete"]):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_ocfl_lifecycle_plan_rejects_delete_mode() -> None:
    with patch.object(sys, "argv", ["webarchiver", "storage-audit", "--ocfl-lifecycle-plan", "--delete"]):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_approve_plan_rejects_delete_mode() -> None:
    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--approve-plan", "/tmp/plan.json", "--approved-by", "alice", "--delete"],
    ):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_approval_status_rejects_delete_mode() -> None:
    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--approval-status", "artifact-delete-plan:abc123", "--delete"],
    ):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_approval_status_plan_requires_approval_status() -> None:
    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--approval-status-plan", "/tmp/deletion-plan.json"],
    ):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_require_approved_plan_rejects_non_delete_mode() -> None:
    with patch.object(
        sys,
        "argv",
        ["webarchiver", "storage-audit", "--require-approved-plan-id", "artifact-delete-plan:abc123"],
    ):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_approved_plan_page_requires_delete() -> None:
    with patch.object(sys, "argv", ["webarchiver", "storage-audit", "--approved-plan-page", "/tmp/page-plan.json"]):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_storage_audit_approved_plan_page_rejects_full_scan_approval_gate() -> None:
    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "storage-audit",
            "--delete",
            "--approved-plan-page",
            "/tmp/page-plan.json",
            "--require-approved-plan-id",
            "artifact-delete-plan:abc123",
        ],
    ):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("Expected argparse validation failure")


def test_main_search_reindex_runs_rebuild_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"indexed_count": 3, "limit": 25}

    with patch.object(sys, "argv", ["webarchiver", "search-reindex", "--limit", "25"]), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.rebuild_search_documents", return_value=report) as rebuild_index:
        main()

    session_factory.assert_called_once_with()
    rebuild_index.assert_called_once_with(db, limit=25)
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"indexed_count": 3' in output


def test_main_search_index_enqueue_writes_work_item_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-work-queue-enqueue-v1", "enqueue_result": "enqueued"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-enqueue",
            "--capture-kind",
            "get",
            "--capture-id",
            "7",
            "--source",
            "capture_committed",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.enqueue_capture_search_index_work_item",
        return_value=report,
    ) as enqueue:
        main()

    session_factory.assert_called_once_with()
    enqueue.assert_called_once_with(db, capture_kind="get", capture_id=7, source="capture_committed")
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_work_item_processes_one_item_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-work-item-consumer-run-v1", "queue_consumer_result": "completed"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-item",
            "--worker-id",
            "search-index-worker-a",
            "--visibility-timeout-seconds",
            "120",
            "--retry-delay-seconds",
            "60",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.process_next_search_index_work_item",
        return_value=report,
    ) as process:
        main()

    session_factory.assert_called_once_with()
    process.assert_called_once_with(
        db,
        worker_id="search-index-worker-a",
        visibility_timeout_seconds=120,
        retry_delay_seconds=60,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_work_item_claim_next_returns_token_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-work-item-claim-next-v1", "claim_next_result": "claimed"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-item-claim-next",
            "--worker-id",
            "search-index-worker-a",
            "--visibility-timeout-seconds",
            "120",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.claim_next_search_index_work_item",
        return_value=report,
    ) as claim_next:
        main()

    session_factory.assert_called_once_with()
    claim_next.assert_called_once_with(
        db,
        worker_id="search-index-worker-a",
        visibility_timeout_seconds=120,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_work_item_heartbeat_records_progress_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-work-item-heartbeat-v1", "heartbeat_result": "recorded"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-item-heartbeat",
            "--work-item-id",
            "5",
            "--worker-id",
            "search-index-worker-a",
            "--claim-token",
            "search-claim-token-1",
            "--worker-stage",
            "reading_payload",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.heartbeat_search_index_work_item",
        return_value=report,
    ) as heartbeat:
        main()

    session_factory.assert_called_once_with()
    heartbeat.assert_called_once_with(
        db,
        work_item_id=5,
        worker_id="search-index-worker-a",
        claim_token="search-claim-token-1",
        worker_stage="reading_payload",
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_work_item_renew_extends_lease_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-work-item-claim-renewal-v1", "renewal_result": "renewed"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-item-renew",
            "--work-item-id",
            "5",
            "--worker-id",
            "search-index-worker-a",
            "--claim-token",
            "search-claim-token-1",
            "--visibility-timeout-seconds",
            "180",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.renew_search_index_work_item_claim",
        return_value=report,
    ) as renew:
        main()

    session_factory.assert_called_once_with()
    renew.assert_called_once_with(
        db,
        work_item_id=5,
        worker_id="search-index-worker-a",
        claim_token="search-claim-token-1",
        visibility_timeout_seconds=180,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_work_item_process_claimed_consumes_item_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-work-item-process-claimed-v1", "process_result": "completed"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-item-process-claimed",
            "--work-item-id",
            "5",
            "--worker-id",
            "search-index-worker-a",
            "--claim-token",
            "search-claim-token-1",
            "--retry-delay-seconds",
            "60",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.process_claimed_search_index_work_item",
        return_value=report,
    ) as process_claimed:
        main()

    session_factory.assert_called_once_with()
    process_claimed.assert_called_once_with(
        db,
        work_item_id=5,
        worker_id="search-index-worker-a",
        claim_token="search-claim-token-1",
        retry_delay_seconds=60,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_work_queue_lag_profile_prints_summary_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-work-queue-lag-profile-v1", "sample_coverage": {"limit": 25}}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-queue-lag-profile",
            "--limit",
            "25",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.search_index_work_queue_lag_profile",
        return_value=report,
    ) as profile:
        main()

    session_factory.assert_called_once_with()
    profile.assert_called_once_with(db, limit=25)
    db.commit.assert_not_called()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_work_queue_alert_profile_prints_summary_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-work-queue-alert-profile-v1", "alert_status": "warning"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-queue-alert-profile",
            "--limit",
            "25",
            "--pending-due-warning-threshold",
            "2",
            "--pending-due-critical-threshold",
            "10",
            "--oldest-due-age-warning-seconds",
            "60",
            "--oldest-due-age-critical-seconds",
            "600",
            "--retry-pending-warning-threshold",
            "3",
            "--retry-pending-critical-threshold",
            "30",
            "--claimed-expired-warning-threshold",
            "1",
            "--claimed-expired-critical-threshold",
            "5",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.search_index_work_queue_alert_profile",
        return_value=report,
    ) as profile:
        main()

    session_factory.assert_called_once_with()
    profile.assert_called_once_with(
        db,
        limit=25,
        pending_due_warning_threshold=2,
        pending_due_critical_threshold=10,
        oldest_due_age_warning_seconds=60,
        oldest_due_age_critical_seconds=600,
        retry_pending_warning_threshold=3,
        retry_pending_critical_threshold=30,
        claimed_expired_warning_threshold=1,
        claimed_expired_critical_threshold=5,
    )
    db.commit.assert_not_called()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_work_item_liveness_profile_prints_summary_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-work-item-liveness-profile-v1", "liveness_summary": {"worker_count": 2}}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-item-liveness-profile",
            "--limit",
            "25",
            "--expiring-soon-seconds",
            "90",
            "--heartbeat-stale-after-seconds",
            "120",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.search_index_work_item_liveness_profile",
        return_value=report,
    ) as profile:
        main()

    session_factory.assert_called_once_with()
    profile.assert_called_once_with(db, limit=25, expiring_soon_seconds=90, heartbeat_stale_after_seconds=120)
    db.commit.assert_not_called()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_worker_lease_acquire_commits_hash_only_response(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-worker-lease-acquire-v1", "raw_worker_id_returned": False}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-lease-acquire",
            "--worker-id",
            "search-index-worker-a",
            "--worker-group",
            "primary",
            "--lease-duration-seconds",
            "30",
            "--heartbeat-interval-seconds",
            "10",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.acquire_search_index_worker_lease",
        return_value=report,
    ) as acquire:
        main()

    session_factory.assert_called_once_with()
    acquire.assert_called_once_with(
        db,
        worker_id="search-index-worker-a",
        worker_group="primary",
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_worker_lease_renew_commits_matching_generation(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-worker-lease-renewal-v1", "lease_result": "renewed"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-lease-renew",
            "--worker-id",
            "search-index-worker-a",
            "--worker-group",
            "primary",
            "--lease-generation",
            "4",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.renew_search_index_worker_lease",
        return_value=report,
    ) as renew:
        main()

    session_factory.assert_called_once_with()
    renew.assert_called_once_with(
        db,
        worker_id="search-index-worker-a",
        worker_group="primary",
        lease_generation=4,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_worker_lease_release_commits_matching_generation(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-worker-lease-release-v1", "lease_result": "released"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-lease-release",
            "--worker-id",
            "search-index-worker-a",
            "--worker-group",
            "primary",
            "--lease-generation",
            "4",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.release_search_index_worker_lease",
        return_value=report,
    ) as release:
        main()

    session_factory.assert_called_once_with()
    release.assert_called_once_with(
        db,
        worker_id="search-index-worker-a",
        worker_group="primary",
        lease_generation=4,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_worker_lease_expire_stale_commits_bounded_sweep(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-worker-lease-expire-stale-v1", "expired_worker_lease_count": 2}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-lease-expire-stale",
            "--limit",
            "25",
            "--worker-group",
            "primary",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.expire_stale_search_index_worker_leases",
        return_value=report,
    ) as expire:
        main()

    session_factory.assert_called_once_with()
    expire.assert_called_once_with(db, limit=25, worker_group="primary")
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_worker_lease_liveness_profile_prints_summary_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-worker-lease-liveness-profile-v1"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-lease-liveness-profile",
            "--limit",
            "25",
            "--worker-group",
            "primary",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.search_index_worker_lease_liveness_profile",
        return_value=report,
    ) as profile:
        main()

    session_factory.assert_called_once_with()
    profile.assert_called_once_with(db, limit=25, worker_group="primary")
    db.commit.assert_not_called()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_work_item_worker_fleet_profile_prints_summary_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-work-item-worker-fleet-profile-v1", "readiness_status": "warning"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-item-worker-fleet-profile",
            "--limit",
            "25",
            "--expiring-soon-seconds",
            "90",
            "--heartbeat-stale-after-seconds",
            "120",
            "--target-ready-backlog-per-worker",
            "10",
            "--max-recommended-worker-count",
            "200",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.search_index_work_item_worker_fleet_profile",
        return_value=report,
    ) as profile:
        main()

    session_factory.assert_called_once_with()
    profile.assert_called_once_with(
        db,
        limit=25,
        expiring_soon_seconds=90,
        heartbeat_stale_after_seconds=120,
        target_ready_backlog_per_worker=10,
        max_recommended_worker_count=200,
    )
    db.commit.assert_not_called()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_work_item_worker_fleet_recommendation_record_commits_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "search-index-work-item-worker-fleet-recommendation-record-v1",
        "recommendation_result": "recorded",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-item-worker-fleet-recommendation-record",
            "--worker-group",
            "primary",
            "--limit",
            "25",
            "--expiring-soon-seconds",
            "90",
            "--heartbeat-stale-after-seconds",
            "120",
            "--target-ready-backlog-per-worker",
            "10",
            "--max-recommended-worker-count",
            "200",
            "--force-record",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.record_search_index_work_item_worker_fleet_recommendation",
        return_value=report,
    ) as record:
        main()

    session_factory.assert_called_once_with()
    record.assert_called_once_with(
        db,
        worker_group="primary",
        limit=25,
        expiring_soon_seconds=90,
        heartbeat_stale_after_seconds=120,
        target_ready_backlog_per_worker=10,
        max_recommended_worker_count=200,
        force_record=True,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_worker_fleet_recommendation_profile_prints_summary_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-worker-fleet-recommendation-ledger-profile-v1"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-fleet-recommendation-profile",
            "--limit",
            "25",
            "--worker-group",
            "primary",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.search_index_worker_fleet_recommendation_profile",
        return_value=report,
    ) as profile:
        main()

    session_factory.assert_called_once_with()
    profile.assert_called_once_with(db, limit=25, worker_group="primary")
    db.commit.assert_not_called()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_worker_fleet_target_record_commits_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "search-index-worker-fleet-target-record-v1",
        "target_result": "recorded",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-fleet-target-record",
            "--worker-group",
            "primary",
            "--recommendation-limit",
            "25",
            "--current-worker-count",
            "2",
            "--min-worker-count",
            "1",
            "--max-worker-count",
            "10",
            "--force-record",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.record_search_index_worker_fleet_target",
        return_value=report,
    ) as record:
        main()

    session_factory.assert_called_once_with()
    record.assert_called_once_with(
        db,
        worker_group="primary",
        recommendation_limit=25,
        current_worker_count=2,
        min_worker_count=1,
        max_worker_count=10,
        force_record=True,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_worker_fleet_target_profile_prints_summary_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-worker-fleet-target-profile-v1"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-fleet-target-profile",
            "--limit",
            "25",
            "--worker-group",
            "primary",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.search_index_worker_fleet_target_profile",
        return_value=report,
    ) as profile:
        main()

    session_factory.assert_called_once_with()
    profile.assert_called_once_with(db, limit=25, worker_group="primary")
    db.commit.assert_not_called()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_worker_fleet_target_claim_next_commits_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "search-index-worker-fleet-target-claim-next-v1",
        "claim_result": "claimed",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-fleet-target-claim-next",
            "--orchestrator-id",
            "orchestrator-a",
            "--worker-group",
            "primary",
            "--visibility-timeout-seconds",
            "120",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.claim_next_search_index_worker_fleet_target",
        return_value=report,
    ) as claim:
        main()

    session_factory.assert_called_once_with()
    claim.assert_called_once_with(
        db,
        orchestrator_id="orchestrator-a",
        worker_group="primary",
        visibility_timeout_seconds=120,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_worker_fleet_target_complete_commits_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "search-index-worker-fleet-target-completion-v1",
        "completion_result": "completed",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-fleet-target-complete",
            "--target-id",
            "41",
            "--orchestrator-id",
            "orchestrator-a",
            "--claim-token",
            "claim-token",
            "--completion-status",
            "applied",
            "--observed-worker-count",
            "6",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.complete_search_index_worker_fleet_target",
        return_value=report,
    ) as complete:
        main()

    session_factory.assert_called_once_with()
    complete.assert_called_once_with(
        db,
        target_id=41,
        orchestrator_id="orchestrator-a",
        claim_token="claim-token",
        completion_status="applied",
        observed_worker_count=6,
        error_kind=None,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_worker_fleet_target_reclaim_commits_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "search-index-worker-fleet-target-expired-claim-reclaim-v1",
        "reclaim_result": "reclaimed",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-fleet-target-reclaim",
            "--limit",
            "25",
            "--worker-group",
            "primary",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.reclaim_expired_search_index_worker_fleet_targets",
        return_value=report,
    ) as reclaim:
        main()

    session_factory.assert_called_once_with()
    reclaim.assert_called_once_with(db, limit=25, worker_group="primary")
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_worker_fleet_target_applier_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "search-index-worker-fleet-target-applier-daemon-run-v1",
        "status": "stopped_after_max_ticks",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-fleet-target-applier-daemon",
            "--orchestrator-id",
            "applier-a",
            "--worker-group",
            "primary",
            "--visibility-timeout-seconds",
            "120",
            "--tick-interval-seconds",
            "0.5",
            "--max-targets-per-tick",
            "3",
            "--max-ticks",
            "2",
            "--complete-dry-run",
            "--observed-worker-count",
            "6",
        ],
    ), patch(
        "webarchiver.main.run_search_index_worker_fleet_target_applier_daemon",
        return_value=payload,
    ) as daemon:
        main()

    daemon.assert_called_once_with(
        orchestrator_id="applier-a",
        worker_group="primary",
        visibility_timeout_seconds=120,
        tick_interval_seconds=0.5,
        max_targets_per_tick=3,
        max_ticks=2,
        dry_run=True,
        complete_dry_run=True,
        observed_worker_count=6,
        advisory_lock_key=None,
        target_apply_fn=None,
        kubernetes_scale_apply_enabled=False,
        kubernetes_scale_control_loop_apply_enabled=False,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_search_index_worker_fleet_target_applier_daemon_passes_advisory_lock_key(capsys) -> None:
    payload = {
        "profile": "search-index-worker-fleet-target-applier-daemon-run-v1",
        "status": "skipped_advisory_lock_busy",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-fleet-target-applier-daemon",
            "--orchestrator-id",
            "applier-a",
            "--worker-group",
            "primary",
            "--max-ticks",
            "1",
            "--advisory-lock-key",
            "search-index-worker-fleet-target-applier:primary",
        ],
    ), patch(
        "webarchiver.main.run_search_index_worker_fleet_target_applier_daemon",
        return_value=payload,
    ) as daemon:
        main()

    daemon.assert_called_once_with(
        orchestrator_id="applier-a",
        worker_group="primary",
        visibility_timeout_seconds=300,
        tick_interval_seconds=5.0,
        max_targets_per_tick=1,
        max_ticks=1,
        dry_run=True,
        complete_dry_run=False,
        observed_worker_count=None,
        advisory_lock_key="search-index-worker-fleet-target-applier:primary",
        target_apply_fn=None,
        kubernetes_scale_apply_enabled=False,
        kubernetes_scale_control_loop_apply_enabled=False,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_search_index_worker_fleet_target_applier_daemon_wires_kubernetes_scale_apply(
    capsys,
    monkeypatch,
) -> None:
    payload = {
        "profile": "search-index-worker-fleet-target-applier-daemon-run-v1",
        "status": "stopped_after_max_ticks",
    }
    monkeypatch.setenv("KUBE_TOKEN", "secret-kubernetes-token")

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-fleet-target-applier-daemon",
            "--orchestrator-id",
            "applier-a",
            "--worker-group",
            "primary",
            "--max-ticks",
            "1",
            "--apply-kubernetes-scale",
            "--kubernetes-api-server-url",
            "https://kubernetes.example",
            "--kubernetes-namespace",
            "search",
            "--kubernetes-deployment-name",
            "search-index-worker",
            "--kubernetes-bearer-token-env",
            "KUBE_TOKEN",
            "--kubernetes-timeout-seconds",
            "7",
        ],
    ), patch(
        "webarchiver.main.run_search_index_worker_fleet_target_applier_daemon",
        return_value=payload,
    ) as daemon:
        main()

    daemon.assert_called_once_with(
        orchestrator_id="applier-a",
        worker_group="primary",
        visibility_timeout_seconds=300,
        tick_interval_seconds=5.0,
        max_targets_per_tick=1,
        max_ticks=1,
        dry_run=False,
        complete_dry_run=False,
        observed_worker_count=None,
        advisory_lock_key=None,
        target_apply_fn=ANY,
        kubernetes_scale_apply_enabled=True,
        kubernetes_scale_control_loop_apply_enabled=False,
    )
    target_apply_fn = daemon.call_args.kwargs["target_apply_fn"]
    assert callable(target_apply_fn)
    assert "secret-kubernetes-token" not in json.dumps(payload, sort_keys=True)
    assert json.loads(capsys.readouterr().out) == payload


def test_main_search_index_worker_fleet_target_applier_daemon_wires_kubernetes_control_loop_scale_apply(
    capsys,
    monkeypatch,
) -> None:
    payload = {
        "profile": "search-index-worker-fleet-target-applier-daemon-run-v1",
        "status": "stopped_after_max_ticks",
    }
    control_loop_payload = {
        "profile": "search-index-worker-fleet-target-kubernetes-scale-control-loop-target-apply-v1",
        "application_result": "applied",
        "completion_status": "applied",
    }
    monkeypatch.setenv("KUBE_TOKEN", "secret-kubernetes-token")

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-fleet-target-applier-daemon",
            "--orchestrator-id",
            "applier-a",
            "--worker-group",
            "primary",
            "--max-ticks",
            "1",
            "--apply-kubernetes-control-loop-scale",
            "--kubernetes-api-server-url",
            "https://kubernetes.example",
            "--kubernetes-namespace",
            "search",
            "--kubernetes-deployment-name",
            "search-index-worker",
            "--kubernetes-bearer-token-env",
            "KUBE_TOKEN",
            "--require-bearer-token",
            "--kubernetes-timeout-seconds",
            "7",
        ],
    ), patch(
        "webarchiver.main.run_search_index_worker_fleet_target_applier_daemon",
        return_value=payload,
    ) as daemon, patch(
        "webarchiver.main.apply_search_index_worker_fleet_target_kubernetes_scale_control_loop",
        return_value=control_loop_payload,
    ) as apply_control_loop:
        main()
        target_apply_fn = daemon.call_args.kwargs["target_apply_fn"]
        assert target_apply_fn(
            target={"desired_worker_count": 6, "target_key_hash_prefix": "target-key"},
            claim={"target_id": 41},
        ) == control_loop_payload

    daemon.assert_called_once_with(
        orchestrator_id="applier-a",
        worker_group="primary",
        visibility_timeout_seconds=300,
        tick_interval_seconds=5.0,
        max_targets_per_tick=1,
        max_ticks=1,
        dry_run=False,
        complete_dry_run=False,
        observed_worker_count=None,
        advisory_lock_key=None,
        target_apply_fn=ANY,
        kubernetes_scale_apply_enabled=True,
        kubernetes_scale_control_loop_apply_enabled=True,
    )
    apply_control_loop.assert_called_once_with(
        target={"desired_worker_count": 6, "target_key_hash_prefix": "target-key"},
        claim={"target_id": 41},
        apply=True,
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_env="KUBE_TOKEN",
        kubernetes_bearer_token_file=None,
        require_bearer_token=True,
        kubernetes_insecure_skip_tls_verify=False,
        kubernetes_timeout_seconds=7,
    )
    assert "secret-kubernetes-token" not in json.dumps(payload, sort_keys=True)
    assert json.loads(capsys.readouterr().out) == payload


def test_main_search_index_worker_fleet_target_kubernetes_scale_readiness_prints_summary(
    capsys,
    monkeypatch,
) -> None:
    monkeypatch.setenv("KUBE_TOKEN", "secret-kubernetes-token")

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-fleet-target-kubernetes-scale-readiness-profile",
            "--kubernetes-api-server-url",
            "https://kubernetes.example",
            "--kubernetes-namespace",
            "search",
            "--kubernetes-deployment-name",
            "search-index-worker",
            "--kubernetes-bearer-token-env",
            "KUBE_TOKEN",
            "--require-bearer-token",
            "--kubernetes-timeout-seconds",
            "7",
        ],
    ):
        main()

    result = json.loads(capsys.readouterr().out)
    assert result["profile"] == "search-index-worker-fleet-target-kubernetes-scale-readiness-profile-v1"
    assert result["readiness_status"] == "ready"
    assert result["can_apply_kubernetes_scale"] is True
    assert result["kubernetes_bearer_token_configured"] is True
    assert result["kubernetes_bearer_token_source"] == "env"
    assert result["kubernetes_timeout_seconds"] == 7
    assert "secret-kubernetes-token" not in json.dumps(result, sort_keys=True)
    assert "https://kubernetes.example" not in json.dumps(result, sort_keys=True)


def test_main_search_index_worker_fleet_target_kubernetes_scale_rbac_check_prints_summary(
    capsys,
) -> None:
    payload = {
        "profile": "search-index-worker-fleet-target-kubernetes-scale-rbac-check-v1",
        "check_result": "allowed",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-fleet-target-kubernetes-scale-rbac-check",
            "--kubernetes-api-server-url",
            "https://kubernetes.example",
            "--kubernetes-namespace",
            "search",
            "--kubernetes-deployment-name",
            "search-index-worker",
            "--kubernetes-bearer-token-file",
            "/var/run/secrets/kubernetes.io/serviceaccount/token",
            "--kubernetes-timeout-seconds",
            "7",
        ],
    ), patch(
        "webarchiver.main.check_search_index_worker_fleet_target_kubernetes_scale_rbac",
        return_value=payload,
    ) as rbac_check:
        main()

    rbac_check.assert_called_once_with(
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_env=None,
        kubernetes_bearer_token_file="/var/run/secrets/kubernetes.io/serviceaccount/token",
        kubernetes_insecure_skip_tls_verify=False,
        kubernetes_timeout_seconds=7,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_search_index_worker_fleet_target_kubernetes_scale_current_profile_prints_summary(
    capsys,
) -> None:
    payload = {
        "profile": "search-index-worker-fleet-target-kubernetes-scale-current-profile-v1",
        "observation_result": "observed",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-fleet-target-kubernetes-scale-current-profile",
            "--kubernetes-api-server-url",
            "https://kubernetes.example",
            "--kubernetes-namespace",
            "search",
            "--kubernetes-deployment-name",
            "search-index-worker",
            "--kubernetes-bearer-token-file",
            "/var/run/secrets/kubernetes.io/serviceaccount/token",
            "--kubernetes-timeout-seconds",
            "7",
        ],
    ), patch(
        "webarchiver.main.search_index_worker_fleet_target_kubernetes_scale_current_profile",
        return_value=payload,
    ) as current_profile:
        main()

    current_profile.assert_called_once_with(
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_env=None,
        kubernetes_bearer_token_file="/var/run/secrets/kubernetes.io/serviceaccount/token",
        kubernetes_insecure_skip_tls_verify=False,
        kubernetes_timeout_seconds=7,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_search_index_worker_fleet_target_kubernetes_scale_reconciliation_profile_prints_summary(
    capsys,
) -> None:
    payload = {
        "profile": "search-index-worker-fleet-target-kubernetes-scale-reconciliation-profile-v1",
        "reconciliation_result": "patch_required",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-fleet-target-kubernetes-scale-reconciliation-profile",
            "--desired-worker-count",
            "8",
            "--kubernetes-api-server-url",
            "https://kubernetes.example",
            "--kubernetes-namespace",
            "search",
            "--kubernetes-deployment-name",
            "search-index-worker",
            "--kubernetes-bearer-token-file",
            "/var/run/secrets/kubernetes.io/serviceaccount/token",
            "--kubernetes-timeout-seconds",
            "7",
        ],
    ), patch(
        "webarchiver.main.search_index_worker_fleet_target_kubernetes_scale_reconciliation_profile",
        return_value=payload,
    ) as reconciliation_profile:
        main()

    reconciliation_profile.assert_called_once_with(
        desired_worker_count=8,
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_env=None,
        kubernetes_bearer_token_file="/var/run/secrets/kubernetes.io/serviceaccount/token",
        kubernetes_insecure_skip_tls_verify=False,
        kubernetes_timeout_seconds=7,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_search_index_worker_fleet_target_kubernetes_scale_control_loop_profile_prints_summary(
    capsys,
) -> None:
    payload = {
        "profile": "search-index-worker-fleet-target-kubernetes-scale-control-loop-profile-v1",
        "control_loop_result": "patch_scale",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-fleet-target-kubernetes-scale-control-loop-profile",
            "--desired-worker-count",
            "8",
            "--kubernetes-api-server-url",
            "https://kubernetes.example",
            "--kubernetes-namespace",
            "search",
            "--kubernetes-deployment-name",
            "search-index-worker",
            "--kubernetes-bearer-token-file",
            "/var/run/secrets/kubernetes.io/serviceaccount/token",
            "--require-bearer-token",
            "--kubernetes-timeout-seconds",
            "7",
        ],
    ), patch(
        "webarchiver.main.search_index_worker_fleet_target_kubernetes_scale_control_loop_profile",
        return_value=payload,
    ) as control_loop_profile:
        main()

    control_loop_profile.assert_called_once_with(
        desired_worker_count=8,
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_env=None,
        kubernetes_bearer_token_file="/var/run/secrets/kubernetes.io/serviceaccount/token",
        require_bearer_token=True,
        kubernetes_insecure_skip_tls_verify=False,
        kubernetes_timeout_seconds=7,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_search_index_worker_fleet_target_kubernetes_scale_control_loop_apply_prints_summary(
    capsys,
) -> None:
    payload = {
        "profile": "search-index-worker-fleet-target-kubernetes-scale-control-loop-apply-v1",
        "apply_result": "applied",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-fleet-target-kubernetes-scale-control-loop-apply",
            "--desired-worker-count",
            "8",
            "--apply",
            "--kubernetes-api-server-url",
            "https://kubernetes.example",
            "--kubernetes-namespace",
            "search",
            "--kubernetes-deployment-name",
            "search-index-worker",
            "--kubernetes-bearer-token-file",
            "/var/run/secrets/kubernetes.io/serviceaccount/token",
            "--require-bearer-token",
            "--kubernetes-timeout-seconds",
            "7",
        ],
    ), patch(
        "webarchiver.main.search_index_worker_fleet_target_kubernetes_scale_control_loop_apply",
        return_value=payload,
    ) as control_loop_apply:
        main()

    control_loop_apply.assert_called_once_with(
        desired_worker_count=8,
        apply=True,
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_env=None,
        kubernetes_bearer_token_file="/var/run/secrets/kubernetes.io/serviceaccount/token",
        require_bearer_token=True,
        kubernetes_insecure_skip_tls_verify=False,
        kubernetes_timeout_seconds=7,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon_prints_summary(
    capsys,
) -> None:
    payload = {
        "profile": "search-index-worker-fleet-target-kubernetes-scale-control-loop-daemon-run-v1",
        "status": "stopped_after_max_ticks",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-worker-fleet-target-kubernetes-scale-control-loop-daemon",
            "--desired-worker-count",
            "8",
            "--apply",
            "--tick-interval-seconds",
            "0.5",
            "--max-ticks",
            "2",
            "--kubernetes-api-server-url",
            "https://kubernetes.example",
            "--kubernetes-namespace",
            "search",
            "--kubernetes-deployment-name",
            "search-index-worker",
            "--kubernetes-bearer-token-file",
            "/var/run/secrets/kubernetes.io/serviceaccount/token",
            "--require-bearer-token",
            "--kubernetes-timeout-seconds",
            "7",
        ],
    ), patch(
        "webarchiver.main.run_search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon",
        return_value=payload,
    ) as control_loop_daemon:
        main()

    control_loop_daemon.assert_called_once_with(
        desired_worker_count=8,
        apply=True,
        tick_interval_seconds=0.5,
        max_ticks=2,
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_env=None,
        kubernetes_bearer_token_file="/var/run/secrets/kubernetes.io/serviceaccount/token",
        require_bearer_token=True,
        kubernetes_insecure_skip_tls_verify=False,
        kubernetes_timeout_seconds=7,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_search_index_work_item_liveness_alert_profile_prints_summary_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-work-item-liveness-alert-profile-v1", "alert_status": "warning"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-item-liveness-alert-profile",
            "--limit",
            "25",
            "--expiring-soon-seconds",
            "90",
            "--heartbeat-stale-after-seconds",
            "120",
            "--expiring-soon-warning-threshold",
            "2",
            "--expiring-soon-critical-threshold",
            "20",
            "--expired-lease-warning-threshold",
            "1",
            "--expired-lease-critical-threshold",
            "5",
            "--missing-lease-warning-threshold",
            "1",
            "--missing-lease-critical-threshold",
            "3",
            "--stale-heartbeat-warning-threshold",
            "1",
            "--stale-heartbeat-critical-threshold",
            "7",
            "--missing-heartbeat-warning-threshold",
            "2",
            "--missing-heartbeat-critical-threshold",
            "8",
            "--oldest-expired-lease-age-warning-seconds",
            "120",
            "--oldest-expired-lease-age-critical-seconds",
            "600",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.search_index_work_item_liveness_alert_profile",
        return_value=report,
    ) as profile:
        main()

    session_factory.assert_called_once_with()
    profile.assert_called_once_with(
        db,
        limit=25,
        expiring_soon_seconds=90,
        heartbeat_stale_after_seconds=120,
        expiring_soon_warning_threshold=2,
        expiring_soon_critical_threshold=20,
        expired_lease_warning_threshold=1,
        expired_lease_critical_threshold=5,
        missing_lease_warning_threshold=1,
        missing_lease_critical_threshold=3,
        stale_heartbeat_warning_threshold=1,
        stale_heartbeat_critical_threshold=7,
        missing_heartbeat_warning_threshold=2,
        missing_heartbeat_critical_threshold=8,
        oldest_expired_lease_age_warning_seconds=120,
        oldest_expired_lease_age_critical_seconds=600,
    )
    db.commit.assert_not_called()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_work_item_slo_profile_prints_summary_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-work-item-slo-profile-v1", "slo_status": "warning"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-item-slo-profile",
            "--limit",
            "25",
            "--expiring-soon-seconds",
            "90",
            "--heartbeat-stale-after-seconds",
            "120",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.search_index_work_item_slo_profile",
        return_value=report,
    ) as profile:
        main()

    session_factory.assert_called_once_with()
    profile.assert_called_once_with(
        db,
        limit=25,
        expiring_soon_seconds=90,
        heartbeat_stale_after_seconds=120,
    )
    db.commit.assert_not_called()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_work_item_prometheus_metrics_prints_text_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = "webarchiver_search_work_item_slo_status 1\n"

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-item-prometheus-metrics",
            "--limit",
            "25",
            "--expiring-soon-seconds",
            "90",
            "--heartbeat-stale-after-seconds",
            "120",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.search_index_work_item_prometheus_metrics",
        return_value=report,
    ) as metrics:
        main()

    session_factory.assert_called_once_with()
    metrics.assert_called_once_with(
        db,
        limit=25,
        expiring_soon_seconds=90,
        heartbeat_stale_after_seconds=120,
    )
    db.commit.assert_not_called()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert capsys.readouterr().out == report


def test_main_search_index_work_item_prometheus_alert_rules_prints_yaml_without_session(capsys) -> None:
    session_factory = MagicMock()
    report = "groups:\n- name: webarchiver.search_work_item_slo\n"

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-item-prometheus-alert-rules",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.search_index_work_item_prometheus_alert_rules",
        return_value=report,
    ) as rules:
        main()

    rules.assert_called_once_with()
    session_factory.assert_not_called()
    assert capsys.readouterr().out == report


def test_main_search_index_work_item_alert_webhook_notify_prints_summary_and_closes_session(
    capsys,
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_ALERT_WEBHOOK_URL", "https://alerts.example.test/search")
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "search-index-work-item-alert-webhook-notification-v1",
        "delivery_result": "dry_run",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-item-alert-webhook-notify",
            "--webhook-url-env",
            "SEARCH_ALERT_WEBHOOK_URL",
            "--send",
            "--min-status",
            "critical",
            "--timeout-seconds",
            "7",
            "--limit",
            "25",
            "--expiring-soon-seconds",
            "90",
            "--heartbeat-stale-after-seconds",
            "120",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.deliver_search_index_work_item_alert_webhook",
        return_value=report,
    ) as notify:
        main()

    session_factory.assert_called_once_with()
    notify.assert_called_once_with(
        db,
        webhook_url="https://alerts.example.test/search",
        dry_run=False,
        min_status="critical",
        timeout_seconds=7,
        limit=25,
        expiring_soon_seconds=90,
        heartbeat_stale_after_seconds=120,
        allow_insecure_http=False,
    )
    db.commit.assert_not_called()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_work_item_alert_notification_enqueue_commits_and_prints_summary(
    capsys,
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_ALERT_WEBHOOK_URL", "https://alerts.example.test/search")
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "search-index-work-item-alert-notification-enqueue-v1",
        "enqueue_result": "enqueued",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-item-alert-notification-enqueue",
            "--webhook-url-env",
            "SEARCH_ALERT_WEBHOOK_URL",
            "--target-key",
            "primary-alert-target",
            "--min-status",
            "critical",
            "--max-attempts",
            "5",
            "--limit",
            "25",
            "--expiring-soon-seconds",
            "90",
            "--heartbeat-stale-after-seconds",
            "120",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.enqueue_search_index_work_item_alert_notification",
        return_value=report,
    ) as enqueue:
        main()

    session_factory.assert_called_once_with()
    enqueue.assert_called_once_with(
        db,
        webhook_url="https://alerts.example.test/search",
        target_key="primary-alert-target",
        min_status="critical",
        max_attempts=5,
        limit=25,
        expiring_soon_seconds=90,
        heartbeat_stale_after_seconds=120,
        allow_insecure_http=False,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_work_item_alert_notification_deliver_next_commits_and_prints_summary(
    capsys,
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_ALERT_WEBHOOK_URL", "https://alerts.example.test/search")
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "search-index-work-item-alert-notification-delivery-v1",
        "delivery_result": "sent",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-item-alert-notification-deliver-next",
            "--webhook-url-env",
            "SEARCH_ALERT_WEBHOOK_URL",
            "--target-key",
            "primary-alert-target",
            "--send",
            "--retry-delay-seconds",
            "45",
            "--timeout-seconds",
            "9",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.deliver_next_search_index_work_item_alert_notification",
        return_value=report,
    ) as deliver_next:
        main()

    session_factory.assert_called_once_with()
    deliver_next.assert_called_once_with(
        db,
        webhook_url="https://alerts.example.test/search",
        target_key="primary-alert-target",
        dry_run=False,
        retry_delay_seconds=45,
        timeout_seconds=9,
        allow_insecure_http=False,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_work_item_alert_notification_delivery_daemon_prints_summary(capsys) -> None:
    session_factory = MagicMock()
    report = {
        "profile": "search-index-work-item-alert-notification-delivery-daemon-run-v1",
        "status": "stopped_after_max_ticks",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-item-alert-notification-delivery-daemon",
            "--worker-id",
            "alert-worker-a",
            "--webhook-url-env",
            "SEARCH_ALERT_WEBHOOK_URL",
            "--target-key",
            "primary-alert-target",
            "--send",
            "--retry-delay-seconds",
            "45",
            "--timeout-seconds",
            "9",
            "--tick-interval-seconds",
            "0.5",
            "--max-notifications-per-tick",
            "3",
            "--max-ticks",
            "2",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.run_search_index_alert_notification_delivery_daemon",
        return_value=report,
    ) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="alert-worker-a",
        webhook_url=None,
        webhook_url_env="SEARCH_ALERT_WEBHOOK_URL",
        webhook_url_file=None,
        target_key="primary-alert-target",
        dry_run=False,
        retry_delay_seconds=45,
        timeout_seconds=9,
        tick_interval_seconds=0.5,
        max_notifications_per_tick=3,
        max_ticks=2,
        allow_insecure_http=False,
    )
    session_factory.assert_not_called()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_work_item_alert_notification_webhook_readiness_profile_prints_summary(capsys) -> None:
    report = {
        "profile": "search-index-work-item-alert-notification-webhook-readiness-profile-v1",
        "readiness_status": "ready",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-item-alert-notification-webhook-readiness-profile",
            "--webhook-url-env",
            "SEARCH_ALERT_WEBHOOK_URL",
            "--timeout-seconds",
            "9",
        ],
    ), patch(
        "webarchiver.main.search_index_work_item_alert_notification_webhook_readiness_profile",
        return_value=report,
    ) as readiness:
        main()

    readiness.assert_called_once_with(
        webhook_url=None,
        webhook_url_env="SEARCH_ALERT_WEBHOOK_URL",
        webhook_url_file=None,
        allow_insecure_http=False,
        timeout_seconds=9,
    )
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_work_item_alert_notification_queue_profile_prints_summary_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {
        "profile": "search-index-alert-notification-queue-profile-v1",
        "delivery_summary": {"pending_due_count": 1},
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-item-alert-notification-queue-profile",
            "--limit",
            "25",
            "--target-key",
            "primary-alert-target",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.search_index_alert_notification_queue_profile",
        return_value=report,
    ) as profile:
        main()

    session_factory.assert_called_once_with()
    profile.assert_called_once_with(db, limit=25, target_key="primary-alert-target")
    db.commit.assert_not_called()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_work_item_runbook_profile_prints_summary_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-work-item-runbook-profile-v1", "runbook_status": "warning"}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-item-runbook-profile",
            "--limit",
            "25",
            "--expiring-soon-seconds",
            "90",
            "--heartbeat-stale-after-seconds",
            "120",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.search_index_work_item_runbook_profile",
        return_value=report,
    ) as profile:
        main()

    session_factory.assert_called_once_with()
    profile.assert_called_once_with(
        db,
        limit=25,
        expiring_soon_seconds=90,
        heartbeat_stale_after_seconds=120,
    )
    db.commit.assert_not_called()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_coverage_repair_enqueue_sweep_commits_and_prints_summary(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-coverage-repair-enqueue-sweep-v1", "enqueued_work_item_count": 2}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-coverage-repair-enqueue-sweep",
            "--limit",
            "25",
            "--source",
            "coverage_repair_sweeper",
            "--max-attempts",
            "5",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.enqueue_missing_capture_search_index_work_items",
        return_value=report,
    ) as sweep:
        main()

    session_factory.assert_called_once_with()
    sweep.assert_called_once_with(db, limit=25, source="coverage_repair_sweeper", max_attempts=5)
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_main_search_index_work_item_reclaim_commits_and_prints_summary(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    report = {"profile": "search-index-work-item-expired-claim-reclaim-v1", "reclaimed_work_item_count": 1}

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-item-reclaim",
            "--limit",
            "25",
            "--retry-delay-seconds",
            "60",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.reclaim_expired_search_index_work_items",
        return_value=report,
    ) as reclaim:
        main()

    session_factory.assert_called_once_with()
    reclaim.assert_called_once_with(db, limit=25, retry_delay_seconds=60)
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()
    db.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == report


def test_run_search_index_worker_fleet_target_applier_daemon_completes_dry_run_as_rejected() -> None:
    claim = MagicMock(
        return_value={
            "profile": "search-index-worker-fleet-target-claim-next-v1",
            "claim_result": "claimed",
            "target_id": 41,
            "claim_token": "secret-claim-token",
            "target": {"desired_worker_count": 6, "current_worker_count": 2},
        }
    )
    complete = MagicMock(
        return_value={
            "profile": "search-index-worker-fleet-target-completion-v1",
            "completion_result": "completed",
            "completion_status": "rejected",
        }
    )
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)

    result = run_search_index_worker_fleet_target_applier_daemon(
        orchestrator_id=" applier-a ",
        worker_group=" primary ",
        visibility_timeout_seconds=120,
        tick_interval_seconds=0.5,
        max_targets_per_tick=1,
        max_ticks=1,
        complete_dry_run=True,
        observed_worker_count=2,
        claim_fn=claim,
        complete_fn=complete,
        session_factory=session_factory,
        sleep_fn=MagicMock(),
    )

    claim.assert_called_once_with(
        sessions[0],
        orchestrator_id="applier-a",
        worker_group="primary",
        visibility_timeout_seconds=120,
    )
    complete.assert_called_once_with(
        sessions[1],
        target_id=41,
        orchestrator_id="applier-a",
        claim_token="secret-claim-token",
        completion_status="rejected",
        observed_worker_count=2,
        error_kind="dry_run_not_applied",
    )
    for session in sessions:
        session.commit.assert_called_once_with()
        session.rollback.assert_not_called()
        session.close.assert_called_once_with()
    assert result["profile"] == "search-index-worker-fleet-target-applier-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["dry_run"] is True
    assert result["complete_dry_run"] is True
    assert result["claimed_target_count_total"] == 1
    assert result["completed_target_count_total"] == 1
    assert result["rejected_target_count_total"] == 1
    assert "secret-claim-token" not in json.dumps(result, sort_keys=True)
    assert "single_process_search_index_worker_fleet_target_applier_daemon" in result["limitations"]
    assert "not_kubernetes_api_call" in result["limitations"]


def test_run_search_index_worker_fleet_target_applier_daemon_supports_pluggable_apply_fn() -> None:
    claim = MagicMock(
        return_value={
            "profile": "search-index-worker-fleet-target-claim-next-v1",
            "claim_result": "claimed",
            "target_id": 41,
            "claim_token": "secret-claim-token",
            "target": {"desired_worker_count": 6, "current_worker_count": 2},
        }
    )
    complete = MagicMock(
        return_value={
            "profile": "search-index-worker-fleet-target-completion-v1",
            "completion_result": "completed",
            "completion_status": "applied",
        }
    )
    apply_target = MagicMock(
        return_value={
            "profile": "search-index-worker-fleet-target-applier-result-v1",
            "application_result": "applied",
            "completion_status": "applied",
            "observed_worker_count": 6,
        }
    )
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)

    result = run_search_index_worker_fleet_target_applier_daemon(
        orchestrator_id="applier-a",
        dry_run=False,
        max_ticks=1,
        claim_fn=claim,
        complete_fn=complete,
        target_apply_fn=apply_target,
        session_factory=session_factory,
        sleep_fn=MagicMock(),
    )

    apply_target.assert_called_once()
    complete.assert_called_once_with(
        sessions[1],
        target_id=41,
        orchestrator_id="applier-a",
        claim_token="secret-claim-token",
        completion_status="applied",
        observed_worker_count=6,
        error_kind=None,
    )
    assert result["dry_run"] is False
    assert result["applied_target_count_total"] == 1
    assert result["execution_policy"]["external_adapter_fn_configured"] is True


def test_run_search_index_worker_fleet_target_applier_daemon_dry_run_leaves_claim_for_reclaim() -> None:
    claim = MagicMock(
        return_value={
            "profile": "search-index-worker-fleet-target-claim-next-v1",
            "claim_result": "claimed",
            "target_id": 41,
            "claim_token": "secret-claim-token",
            "target": {"desired_worker_count": 6},
        }
    )
    complete = MagicMock()
    session = MagicMock()

    result = run_search_index_worker_fleet_target_applier_daemon(
        orchestrator_id="applier-a",
        max_targets_per_tick=3,
        max_ticks=1,
        claim_fn=claim,
        complete_fn=complete,
        session_factory=MagicMock(return_value=session),
        sleep_fn=MagicMock(),
    )

    claim.assert_called_once()
    complete.assert_not_called()
    assert result["effective_max_targets_per_tick"] == 1
    assert result["dry_run_uncompleted_target_count_total"] == 1
    assert result["execution_policy"]["dry_run_leaves_claim_for_reclaim_unless_complete_dry_run"] is True


def test_run_search_index_worker_fleet_target_applier_daemon_skips_when_advisory_lock_busy() -> None:
    lock_result = MagicMock()
    lock_result.scalar_one.return_value = False
    lock_session = MagicMock()
    lock_session.execute.return_value = lock_result
    session_factory = MagicMock(return_value=lock_session)
    claim = MagicMock()

    result = run_search_index_worker_fleet_target_applier_daemon(
        orchestrator_id="applier-a",
        max_ticks=1,
        advisory_lock_key="search-index-worker-fleet-target-applier:primary",
        claim_fn=claim,
        session_factory=session_factory,
        sleep_fn=MagicMock(),
    )

    session_factory.assert_called_once_with()
    lock_sql = str(lock_session.execute.call_args.args[0])
    assert "pg_try_advisory_xact_lock" in lock_sql
    claim.assert_not_called()
    lock_session.rollback.assert_called_once_with()
    lock_session.close.assert_called_once_with()
    assert result["status"] == "skipped_advisory_lock_busy"
    assert result["tick_count"] == 0
    assert result["advisory_lock"]["enabled"] is True
    assert result["advisory_lock"]["acquired"] is False
    assert result["advisory_lock"]["skipped_count"] == 1
    assert result["advisory_lock"]["key_hash_prefix"]
    assert "search-index-worker-fleet-target-applier:primary" not in json.dumps(result, sort_keys=True)
    assert "postgres_transaction_advisory_lock_guard" in result["limitations"]
    assert "advisory_lock_only" in result["limitations"]


def test_run_search_index_worker_fleet_target_applier_daemon_holds_acquired_advisory_lock() -> None:
    lock_result = MagicMock()
    lock_result.scalar_one.return_value = True
    lock_session = MagicMock()
    lock_session.execute.return_value = lock_result
    claim_session = MagicMock()
    complete_session = MagicMock()
    session_factory = MagicMock(side_effect=[lock_session, claim_session, complete_session])
    claim = MagicMock(
        return_value={
            "profile": "search-index-worker-fleet-target-claim-next-v1",
            "claim_result": "claimed",
            "target_id": 41,
            "claim_token": "secret-claim-token",
            "target": {"desired_worker_count": 6},
        }
    )
    complete = MagicMock(
        return_value={
            "profile": "search-index-worker-fleet-target-completion-v1",
            "completion_result": "completed",
            "completion_status": "rejected",
        }
    )

    result = run_search_index_worker_fleet_target_applier_daemon(
        orchestrator_id="applier-a",
        max_ticks=1,
        complete_dry_run=True,
        advisory_lock_key="search-index-worker-fleet-target-applier:primary",
        claim_fn=claim,
        complete_fn=complete,
        session_factory=session_factory,
        sleep_fn=MagicMock(),
    )

    assert session_factory.call_count == 3
    lock_sql = str(lock_session.execute.call_args.args[0])
    assert "pg_try_advisory_xact_lock" in lock_sql
    claim.assert_called_once_with(
        claim_session,
        orchestrator_id="applier-a",
        worker_group=None,
        visibility_timeout_seconds=300,
    )
    complete.assert_called_once()
    lock_session.rollback.assert_called_once_with()
    lock_session.close.assert_called_once_with()
    assert result["status"] == "stopped_after_max_ticks"
    assert result["advisory_lock"]["enabled"] is True
    assert result["advisory_lock"]["acquired"] is True
    assert result["advisory_lock"]["skipped_count"] == 0
    assert result["execution_policy"]["advisory_lock_enabled"] is True
    assert result["execution_policy"]["advisory_lock_required_before_claim"] is True
    assert "postgres_transaction_advisory_lock_guard" in result["limitations"]
    assert "advisory_lock_only" in result["limitations"]
    assert "secret-claim-token" not in json.dumps(result, sort_keys=True)


def test_run_search_index_worker_fleet_target_applier_daemon_rejects_mismatched_kubernetes_flag() -> None:
    with pytest.raises(ValueError, match="kubernetes_scale_apply_enabled"):
        run_search_index_worker_fleet_target_applier_daemon(
            orchestrator_id="applier-a",
            dry_run=True,
            kubernetes_scale_apply_enabled=True,
            max_ticks=1,
        )
    with pytest.raises(ValueError, match="kubernetes_scale_control_loop_apply_enabled"):
        run_search_index_worker_fleet_target_applier_daemon(
            orchestrator_id="applier-a",
            dry_run=False,
            target_apply_fn=MagicMock(),
            kubernetes_scale_control_loop_apply_enabled=True,
            max_ticks=1,
        )


def test_search_index_worker_fleet_target_kubernetes_scale_readiness_profile_ready(monkeypatch) -> None:
    monkeypatch.setenv("KUBE_TOKEN", "secret-kubernetes-token")

    result = search_index_worker_fleet_target_kubernetes_scale_readiness_profile(
        kubernetes_api_server_url="https://kubernetes.example/",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_env="KUBE_TOKEN",
        require_bearer_token=True,
        kubernetes_timeout_seconds=7,
    )

    assert result["profile"] == "search-index-worker-fleet-target-kubernetes-scale-readiness-profile-v1"
    assert result["readiness_status"] == "ready"
    assert result["can_apply_kubernetes_scale"] is True
    assert result["blockers"] == []
    assert result["warnings"] == []
    assert result["kubernetes_bearer_token_configured"] is True
    assert result["kubernetes_bearer_token_source"] == "env"
    assert result["kubernetes_bearer_token_file_hash_prefix"] is None
    assert result["kubernetes_tls_verified"] is True
    assert result["required_kubernetes_rbac"] == [
        {
            "api_group": "apps",
            "resource": "deployments/scale",
            "verbs": ["get", "patch"],
            "resource_name_hash_prefix": result["kubernetes_deployment_name_hash_prefix"],
        }
    ]
    assert result["execution_policy"]["does_not_call_kubernetes_api"] is True
    assert "secret-kubernetes-token" not in json.dumps(result, sort_keys=True)
    assert "https://kubernetes.example" not in json.dumps(result, sort_keys=True)


def test_search_index_worker_fleet_target_kubernetes_scale_readiness_profile_ready_with_token_file(
    tmp_path,
) -> None:
    token_file = tmp_path / "kubernetes-token"
    token_file.write_text("secret-kubernetes-file-token\n", encoding="utf-8")

    result = search_index_worker_fleet_target_kubernetes_scale_readiness_profile(
        kubernetes_api_server_url="https://kubernetes.example/",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_file=str(token_file),
        require_bearer_token=True,
        kubernetes_timeout_seconds=7,
    )

    result_json = json.dumps(result, sort_keys=True)
    assert result["readiness_status"] == "ready"
    assert result["can_apply_kubernetes_scale"] is True
    assert result["blockers"] == []
    assert result["kubernetes_bearer_token_file_configured"] is True
    assert result["kubernetes_bearer_token_configured"] is True
    assert result["kubernetes_bearer_token_source"] == "file"
    assert result["kubernetes_bearer_token_file_hash_prefix"] is not None
    assert result["execution_policy"]["mounted_token_file_supported"] is True
    assert result["execution_policy"]["raw_bearer_token_file_path_returned"] is False
    assert "mounted_bearer_token_file_supported" in result["limitations"]
    assert "secret-kubernetes-file-token" not in result_json
    assert str(token_file) not in result_json


def test_search_index_worker_fleet_target_kubernetes_scale_readiness_profile_reports_blockers() -> None:
    result = search_index_worker_fleet_target_kubernetes_scale_readiness_profile(
        kubernetes_api_server_url=None,
        kubernetes_namespace=" ",
        kubernetes_deployment_name=None,
        kubernetes_bearer_token_env="MISSING_KUBE_TOKEN",
        require_bearer_token=True,
        kubernetes_timeout_seconds=0,
    )

    assert result["readiness_status"] == "blocked"
    assert result["can_apply_kubernetes_scale"] is False
    assert "kubernetes_api_server_url_required" in result["blockers"]
    assert "kubernetes_namespace_required" in result["blockers"]
    assert "kubernetes_deployment_name_required" in result["blockers"]
    assert "kubernetes_bearer_token_env_not_set" in result["blockers"]
    assert "kubernetes_timeout_seconds_invalid" in result["blockers"]
    assert result["kubernetes_api_server_url_hash_prefix"] is None
    assert result["execution_policy"]["raw_bearer_token_returned"] is False


def test_search_index_worker_fleet_target_kubernetes_scale_readiness_profile_reports_token_file_blockers(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setenv("KUBE_TOKEN", "secret-kubernetes-token")
    token_file = tmp_path / "kubernetes-token"
    token_file.write_text("secret-kubernetes-file-token\n", encoding="utf-8")

    ambiguous = search_index_worker_fleet_target_kubernetes_scale_readiness_profile(
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_env="KUBE_TOKEN",
        kubernetes_bearer_token_file=str(token_file),
        require_bearer_token=True,
    )
    missing = search_index_worker_fleet_target_kubernetes_scale_readiness_profile(
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_file=str(tmp_path / "missing-token"),
        require_bearer_token=True,
    )
    empty_file = tmp_path / "empty-token"
    empty_file.write_text(" \n", encoding="utf-8")
    empty = search_index_worker_fleet_target_kubernetes_scale_readiness_profile(
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_file=str(empty_file),
        require_bearer_token=True,
    )

    assert ambiguous["readiness_status"] == "blocked"
    assert "kubernetes_bearer_token_source_ambiguous" in ambiguous["blockers"]
    assert ambiguous["kubernetes_bearer_token_source"] == "none"
    assert str(token_file) not in json.dumps(ambiguous, sort_keys=True)
    assert "kubernetes_bearer_token_file_unreadable" in missing["blockers"]
    assert str(tmp_path / "missing-token") not in json.dumps(missing, sort_keys=True)
    assert "kubernetes_bearer_token_file_empty" in empty["blockers"]


def test_search_index_worker_fleet_target_kubernetes_scale_readiness_profile_warns_for_ambient_auth() -> None:
    result = search_index_worker_fleet_target_kubernetes_scale_readiness_profile(
        kubernetes_api_server_url="http://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_insecure_skip_tls_verify=True,
    )

    assert result["readiness_status"] == "warning"
    assert result["can_apply_kubernetes_scale"] is True
    assert "kubernetes_bearer_token_not_configured" in result["warnings"]
    assert result["kubernetes_bearer_token_source"] == "none"
    assert "kubernetes_api_server_url_not_https" in result["warnings"]
    assert "kubernetes_tls_verification_disabled" in result["warnings"]
    assert "not_subject_access_review" in result["limitations"]


def test_check_search_index_worker_fleet_target_kubernetes_scale_rbac_allows_required_verbs(monkeypatch) -> None:
    monkeypatch.setenv("KUBE_TOKEN", "secret-kubernetes-token")
    requests: list[dict[str, object]] = []

    class FakeResponse:
        status_code = 201

        def json(self) -> dict[str, object]:
            return {"status": {"allowed": True, "reason": "sensitive reason phrase"}}

    class FakeClient:
        def __init__(self, *, timeout: int, verify: bool) -> None:
            self.timeout = timeout
            self.verify = verify

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
            return None

        def post(
            self,
            url: str,
            *,
            headers: dict[str, str],
            json: dict[str, object],
        ) -> FakeResponse:
            requests.append(
                {
                    "url": url,
                    "headers": headers,
                    "json": json,
                    "timeout": self.timeout,
                    "verify": self.verify,
                }
            )
            return FakeResponse()

    result = check_search_index_worker_fleet_target_kubernetes_scale_rbac(
        kubernetes_api_server_url="https://kubernetes.example/",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_env="KUBE_TOKEN",
        kubernetes_timeout_seconds=7,
        http_client_factory=FakeClient,
    )

    assert result["profile"] == "search-index-worker-fleet-target-kubernetes-scale-rbac-check-v1"
    assert result["check_result"] == "allowed"
    assert result["can_apply_kubernetes_scale"] is True
    assert result["kubernetes_api_called"] is True
    assert result["allowed_verbs"] == ["get", "patch"]
    assert result["denied_verbs"] == []
    assert result["failed_verbs"] == []
    assert result["kubernetes_bearer_token_configured"] is True
    assert result["kubernetes_bearer_token_source"] == "env"
    assert result["kubernetes_bearer_token_file_hash_prefix"] is None
    assert result["execution_policy"]["kubernetes_self_subject_access_review"] is True
    assert result["execution_policy"]["does_not_mutate_kubernetes_scale"] is True
    assert [request["json"]["spec"]["resourceAttributes"]["verb"] for request in requests] == ["get", "patch"]
    assert requests[0]["url"] == (
        "https://kubernetes.example/apis/authorization.k8s.io/v1/selfsubjectaccessreviews"
    )
    assert requests[0]["headers"]["Authorization"] == "Bearer secret-kubernetes-token"
    assert requests[0]["json"]["spec"]["resourceAttributes"] == {
        "namespace": "search",
        "verb": "get",
        "group": "apps",
        "resource": "deployments",
        "subresource": "scale",
        "name": "search-index-worker",
    }
    assert "secret-kubernetes-token" not in json.dumps(result, sort_keys=True)
    assert "https://kubernetes.example" not in json.dumps(result, sort_keys=True)
    assert "sensitive reason phrase" not in json.dumps(result, sort_keys=True)


def test_check_search_index_worker_fleet_target_kubernetes_scale_rbac_uses_token_file(tmp_path) -> None:
    token_file = tmp_path / "kubernetes-token"
    token_file.write_text("secret-kubernetes-file-token\n", encoding="utf-8")
    requests: list[dict[str, object]] = []

    class FakeResponse:
        status_code = 201

        def json(self) -> dict[str, object]:
            return {"status": {"allowed": True}}

    class FakeClient:
        def __init__(self, *, timeout: int, verify: bool) -> None:
            self.timeout = timeout
            self.verify = verify

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
            return None

        def post(
            self,
            url: str,
            *,
            headers: dict[str, str],
            json: dict[str, object],
        ) -> FakeResponse:
            requests.append({"headers": headers, "timeout": self.timeout, "verify": self.verify})
            return FakeResponse()

    result = check_search_index_worker_fleet_target_kubernetes_scale_rbac(
        kubernetes_api_server_url="https://kubernetes.example/",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_file=str(token_file),
        kubernetes_timeout_seconds=7,
        http_client_factory=FakeClient,
    )

    result_json = json.dumps(result, sort_keys=True)
    assert result["check_result"] == "allowed"
    assert result["kubernetes_bearer_token_configured"] is True
    assert result["kubernetes_bearer_token_source"] == "file"
    assert result["kubernetes_bearer_token_file_hash_prefix"] is not None
    assert result["execution_policy"]["mounted_token_file_supported"] is True
    assert requests[0]["headers"]["Authorization"] == "Bearer secret-kubernetes-file-token"
    assert "secret-kubernetes-file-token" not in result_json
    assert str(token_file) not in result_json


def test_check_search_index_worker_fleet_target_kubernetes_scale_rbac_reports_denied_verb() -> None:
    class FakeResponse:
        def __init__(self, *, allowed: bool, denied: bool) -> None:
            self.status_code = 200
            self.allowed = allowed
            self.denied = denied

        def json(self) -> dict[str, object]:
            return {"status": {"allowed": self.allowed, "denied": self.denied, "reason": "forbidden detail"}}

    class FakeClient:
        def __init__(self, *, timeout: int, verify: bool) -> None:
            self.calls = 0

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
            return None

        def post(
            self,
            url: str,
            *,
            headers: dict[str, str],
            json: dict[str, object],
        ) -> FakeResponse:
            self.calls += 1
            return FakeResponse(allowed=self.calls == 1, denied=self.calls == 2)

    result = check_search_index_worker_fleet_target_kubernetes_scale_rbac(
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        http_client_factory=FakeClient,
    )

    assert result["check_result"] == "denied"
    assert result["can_apply_kubernetes_scale"] is False
    assert result["allowed_verbs"] == ["get"]
    assert result["denied_verbs"] == ["patch"]
    assert result["verb_results"][1]["check_result"] == "denied"
    assert result["verb_results"][1]["reason_present"] is True
    assert "forbidden detail" not in json.dumps(result, sort_keys=True)


def test_check_search_index_worker_fleet_target_kubernetes_scale_rbac_maps_http_failure() -> None:
    class FakeResponse:
        status_code = 403

        def json(self) -> dict[str, object]:
            return {"status": {"allowed": False}}

    class FakeClient:
        def __init__(self, *, timeout: int, verify: bool) -> None:
            pass

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
            return None

        def post(
            self,
            url: str,
            *,
            headers: dict[str, str],
            json: dict[str, object],
        ) -> FakeResponse:
            return FakeResponse()

    result = check_search_index_worker_fleet_target_kubernetes_scale_rbac(
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        http_client_factory=FakeClient,
    )

    assert result["check_result"] == "failed"
    assert result["can_apply_kubernetes_scale"] is False
    assert result["failed_verbs"] == ["get", "patch"]
    assert result["verb_results"][0]["error_kind"] == "kubernetes_http_403"


def test_search_index_worker_fleet_target_kubernetes_scale_current_profile_observes_replicas(
    tmp_path,
) -> None:
    token_file = tmp_path / "kubernetes-token"
    token_file.write_text("secret-kubernetes-file-token\n", encoding="utf-8")
    requests: list[dict[str, object]] = []

    class FakeResponse:
        status_code = 200

        def json(self) -> dict[str, object]:
            return {
                "spec": {"replicas": 8},
                "status": {"replicas": 6, "selector": "app=search-index-worker"},
            }

    class FakeClient:
        def __init__(self, *, timeout: int, verify: bool) -> None:
            self.timeout = timeout
            self.verify = verify

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
            return None

        def get(
            self,
            url: str,
            *,
            headers: dict[str, str],
        ) -> FakeResponse:
            requests.append({"url": url, "headers": headers, "timeout": self.timeout, "verify": self.verify})
            return FakeResponse()

    result = search_index_worker_fleet_target_kubernetes_scale_current_profile(
        kubernetes_api_server_url="https://kubernetes.example/",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_file=str(token_file),
        kubernetes_timeout_seconds=7,
        http_client_factory=FakeClient,
    )

    result_json = json.dumps(result, sort_keys=True)
    assert result["profile"] == "search-index-worker-fleet-target-kubernetes-scale-current-profile-v1"
    assert result["observation_result"] == "observed"
    assert result["kubernetes_api_called"] is True
    assert result["kubernetes_scale_mutation"] is False
    assert result["scale_spec_replicas"] == 8
    assert result["scale_status_replicas"] == 6
    assert result["desired_worker_count"] == 8
    assert result["current_worker_count"] == 6
    assert result["scale_selector_present"] is True
    assert result["scale_selector_hash_prefix"] is not None
    assert result["kubernetes_bearer_token_source"] == "file"
    assert result["execution_policy"]["does_not_mutate_kubernetes_scale"] is True
    assert result["execution_policy"]["raw_scale_selector_returned"] is False
    assert "kubernetes_scale_subresource_get_only" in result["limitations"]
    assert requests == [
        {
            "url": "https://kubernetes.example/apis/apps/v1/namespaces/search/deployments/search-index-worker/scale",
            "headers": {
                "Accept": "application/json",
                "Authorization": "Bearer secret-kubernetes-file-token",
            },
            "timeout": 7,
            "verify": True,
        }
    ]
    assert "secret-kubernetes-file-token" not in result_json
    assert str(token_file) not in result_json
    assert "https://kubernetes.example" not in result_json
    assert "app=search-index-worker" not in result_json


def test_search_index_worker_fleet_target_kubernetes_scale_current_profile_maps_http_failure() -> None:
    class FakeResponse:
        status_code = 404

        def json(self) -> dict[str, object]:
            return {"status": "Failure"}

    class FakeClient:
        def __init__(self, *, timeout: int, verify: bool) -> None:
            pass

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
            return None

        def get(
            self,
            url: str,
            *,
            headers: dict[str, str],
        ) -> FakeResponse:
            return FakeResponse()

    result = search_index_worker_fleet_target_kubernetes_scale_current_profile(
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        http_client_factory=FakeClient,
    )

    assert result["observation_result"] == "failed"
    assert result["error_kind"] == "kubernetes_http_404"
    assert result["kubernetes_api_called"] is True
    assert result["kubernetes_scale_mutation"] is False
    assert result["current_worker_count"] is None


def test_search_index_worker_fleet_target_kubernetes_scale_reconciliation_profile_detects_patch_need(
    tmp_path,
) -> None:
    token_file = tmp_path / "kubernetes-token"
    token_file.write_text("secret-kubernetes-file-token\n", encoding="utf-8")

    class FakeResponse:
        status_code = 200

        def json(self) -> dict[str, object]:
            return {
                "spec": {"replicas": 4},
                "status": {"replicas": 3, "selector": "app=search-index-worker"},
            }

    class FakeClient:
        def __init__(self, *, timeout: int, verify: bool) -> None:
            pass

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
            return None

        def get(
            self,
            url: str,
            *,
            headers: dict[str, str],
        ) -> FakeResponse:
            assert headers["Authorization"] == "Bearer secret-kubernetes-file-token"
            return FakeResponse()

    result = search_index_worker_fleet_target_kubernetes_scale_reconciliation_profile(
        desired_worker_count=8,
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_file=str(token_file),
        http_client_factory=FakeClient,
    )

    result_json = json.dumps(result, sort_keys=True)
    assert result["profile"] == "search-index-worker-fleet-target-kubernetes-scale-reconciliation-profile-v1"
    assert result["reconciliation_result"] == "patch_required"
    assert result["desired_worker_count"] == 8
    assert result["observed_scale_spec_replicas"] == 4
    assert result["observed_scale_status_replicas"] == 3
    assert result["replica_delta_from_spec"] == 4
    assert result["replica_delta_from_status"] == 5
    assert result["can_determine_patch_required"] is True
    assert result["would_patch_kubernetes_scale"] is True
    assert result["kubernetes_api_called"] is True
    assert result["kubernetes_scale_mutation"] is False
    assert result["kubernetes_bearer_token_source"] == "file"
    assert result["execution_policy"]["reconciliation_profile_only"] is True
    assert result["execution_policy"]["does_not_mutate_kubernetes_scale"] is True
    assert "kubernetes_scale_reconciliation_profile" in result["limitations"]
    assert "hpa_control_loop_evidence_only" in result["limitations"]
    assert "secret-kubernetes-file-token" not in result_json
    assert str(token_file) not in result_json
    assert "https://kubernetes.example" not in result_json
    assert "app=search-index-worker" not in result_json


def test_search_index_worker_fleet_target_kubernetes_scale_reconciliation_profile_reports_converging() -> None:
    class FakeResponse:
        status_code = 200

        def json(self) -> dict[str, object]:
            return {"spec": {"replicas": 8}, "status": {"replicas": 6}}

    class FakeClient:
        def __init__(self, *, timeout: int, verify: bool) -> None:
            pass

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
            return None

        def get(
            self,
            url: str,
            *,
            headers: dict[str, str],
        ) -> FakeResponse:
            return FakeResponse()

    result = search_index_worker_fleet_target_kubernetes_scale_reconciliation_profile(
        desired_worker_count=8,
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        http_client_factory=FakeClient,
    )

    assert result["reconciliation_result"] == "status_converging"
    assert result["can_determine_patch_required"] is True
    assert result["would_patch_kubernetes_scale"] is False
    assert result["replica_delta_from_spec"] == 0
    assert result["replica_delta_from_status"] == 2


def test_search_index_worker_fleet_target_kubernetes_scale_reconciliation_profile_reports_observation_failure() -> None:
    class FakeResponse:
        status_code = 403

        def json(self) -> dict[str, object]:
            return {"status": "Failure"}

    class FakeClient:
        def __init__(self, *, timeout: int, verify: bool) -> None:
            pass

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
            return None

        def get(
            self,
            url: str,
            *,
            headers: dict[str, str],
        ) -> FakeResponse:
            return FakeResponse()

    result = search_index_worker_fleet_target_kubernetes_scale_reconciliation_profile(
        desired_worker_count=8,
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        http_client_factory=FakeClient,
    )

    assert result["reconciliation_result"] == "observation_failed"
    assert result["can_determine_patch_required"] is False
    assert result["would_patch_kubernetes_scale"] is None
    assert result["kubernetes_current_error_kind"] == "kubernetes_http_403"

    with pytest.raises(ValueError, match="desired_worker_count"):
        search_index_worker_fleet_target_kubernetes_scale_reconciliation_profile(
            desired_worker_count=True,
            kubernetes_api_server_url="https://kubernetes.example",
            kubernetes_namespace="search",
            kubernetes_deployment_name="search-index-worker",
            http_client_factory=FakeClient,
        )


def test_search_index_worker_fleet_target_kubernetes_scale_control_loop_profile_recommends_patch(
    tmp_path,
) -> None:
    token_file = tmp_path / "kubernetes-token"
    token_file.write_text("secret-kubernetes-file-token\n", encoding="utf-8")
    requests: list[tuple[str, str]] = []

    class FakeResponse:
        def __init__(self, payload: dict[str, object], status_code: int = 201) -> None:
            self._payload = payload
            self.status_code = status_code

        def json(self) -> dict[str, object]:
            return self._payload

    class FakeClient:
        def __init__(self, *, timeout: int, verify: bool) -> None:
            self.timeout = timeout
            self.verify = verify

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
            return None

        def post(
            self,
            url: str,
            *,
            headers: dict[str, str],
            json: dict[str, object],
        ) -> FakeResponse:
            assert headers["Authorization"] == "Bearer secret-kubernetes-file-token"
            requests.append(("post", json["spec"]["resourceAttributes"]["verb"]))
            return FakeResponse({"status": {"allowed": True, "reason": "sensitive reason"}})

        def get(
            self,
            url: str,
            *,
            headers: dict[str, str],
        ) -> FakeResponse:
            assert headers["Authorization"] == "Bearer secret-kubernetes-file-token"
            requests.append(("get", url))
            return FakeResponse(
                {"spec": {"replicas": 4}, "status": {"replicas": 3, "selector": "app=search-index-worker"}},
                status_code=200,
            )

    result = search_index_worker_fleet_target_kubernetes_scale_control_loop_profile(
        desired_worker_count=8,
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_file=str(token_file),
        require_bearer_token=True,
        kubernetes_timeout_seconds=7,
        http_client_factory=FakeClient,
    )

    result_json = json.dumps(result, sort_keys=True)
    assert result["profile"] == "search-index-worker-fleet-target-kubernetes-scale-control-loop-profile-v1"
    assert result["control_loop_result"] == "patch_scale"
    assert result["recommended_action"] == "patch_kubernetes_scale"
    assert result["readiness_status"] == "ready"
    assert result["rbac_check_result"] == "allowed"
    assert result["reconciliation_result"] == "patch_required"
    assert result["can_patch_kubernetes_scale"] is True
    assert result["would_patch_kubernetes_scale"] is True
    assert result["kubernetes_rbac_api_called"] is True
    assert result["kubernetes_scale_api_called"] is True
    assert result["kubernetes_scale_mutation"] is False
    assert result["worker_process_mutation"] is False
    assert result["observed_scale_spec_replicas"] == 4
    assert result["observed_scale_status_replicas"] == 3
    assert result["replica_delta_from_spec"] == 4
    assert result["replica_delta_from_status"] == 5
    assert requests[0:2] == [("post", "get"), ("post", "patch")]
    assert requests[2][0] == "get"
    assert "kubernetes_scale_control_loop_profile" in result["limitations"]
    assert "evidence_only_control_loop" in result["limitations"]
    assert "secret-kubernetes-file-token" not in result_json
    assert str(token_file) not in result_json
    assert "https://kubernetes.example" not in result_json
    assert "app=search-index-worker" not in result_json
    assert "sensitive reason" not in result_json


def test_search_index_worker_fleet_target_kubernetes_scale_control_loop_profile_blocks_on_rbac() -> None:
    requests: list[tuple[str, str]] = []

    class FakeResponse:
        status_code = 201

        def __init__(self, allowed: bool, denied: bool = False) -> None:
            self.allowed = allowed
            self.denied = denied

        def json(self) -> dict[str, object]:
            return {"status": {"allowed": self.allowed, "denied": self.denied}}

    class FakeClient:
        def __init__(self, *, timeout: int, verify: bool) -> None:
            pass

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
            return None

        def post(
            self,
            url: str,
            *,
            headers: dict[str, str],
            json: dict[str, object],
        ) -> FakeResponse:
            verb = json["spec"]["resourceAttributes"]["verb"]
            requests.append(("post", verb))
            return FakeResponse(allowed=verb == "get", denied=verb == "patch")

        def get(
            self,
            url: str,
            *,
            headers: dict[str, str],
        ) -> FakeResponse:
            raise AssertionError("scale GET should not run when RBAC denies patch")

    result = search_index_worker_fleet_target_kubernetes_scale_control_loop_profile(
        desired_worker_count=8,
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        http_client_factory=FakeClient,
    )

    assert result["control_loop_result"] == "blocked_by_rbac"
    assert result["recommended_action"] == "fix_kubernetes_rbac"
    assert result["readiness_status"] == "warning"
    assert result["rbac_check_result"] == "denied"
    assert result["rbac_allowed_verbs"] == ["get"]
    assert result["rbac_denied_verbs"] == ["patch"]
    assert result["reconciliation_result"] is None
    assert result["can_patch_kubernetes_scale"] is False
    assert result["kubernetes_rbac_api_called"] is True
    assert result["kubernetes_scale_api_called"] is False
    assert requests == [("post", "get"), ("post", "patch")]


def test_search_index_worker_fleet_target_kubernetes_scale_control_loop_profile_blocks_on_readiness() -> None:
    result = search_index_worker_fleet_target_kubernetes_scale_control_loop_profile(
        desired_worker_count=8,
        kubernetes_api_server_url=None,
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        require_bearer_token=True,
    )

    assert result["control_loop_result"] == "blocked_by_readiness"
    assert result["recommended_action"] == "fix_readiness_blockers"
    assert result["readiness_status"] == "blocked"
    assert "kubernetes_api_server_url_required" in result["readiness_blockers"]
    assert "kubernetes_bearer_token_required" in result["readiness_blockers"]
    assert result["rbac_check_result"] is None
    assert result["reconciliation_result"] is None
    assert result["kubernetes_rbac_api_called"] is False
    assert result["kubernetes_scale_api_called"] is False
    assert result["can_patch_kubernetes_scale"] is False


def test_search_index_worker_fleet_target_kubernetes_scale_control_loop_apply_dry_runs_patch(
    tmp_path,
) -> None:
    token_file = tmp_path / "kubernetes-token"
    token_file.write_text("secret-kubernetes-file-token\n", encoding="utf-8")
    requests: list[tuple[str, str]] = []

    class FakeResponse:
        def __init__(self, payload: dict[str, object], status_code: int = 201) -> None:
            self._payload = payload
            self.status_code = status_code

        def json(self) -> dict[str, object]:
            return self._payload

    class FakeClient:
        def __init__(self, *, timeout: int, verify: bool) -> None:
            pass

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
            return None

        def post(
            self,
            url: str,
            *,
            headers: dict[str, str],
            json: dict[str, object],
        ) -> FakeResponse:
            requests.append(("post", json["spec"]["resourceAttributes"]["verb"]))
            return FakeResponse({"status": {"allowed": True}})

        def get(
            self,
            url: str,
            *,
            headers: dict[str, str],
        ) -> FakeResponse:
            requests.append(("get", url))
            return FakeResponse({"spec": {"replicas": 4}, "status": {"replicas": 3}}, status_code=200)

        def patch(
            self,
            url: str,
            *,
            headers: dict[str, str],
            json: dict[str, object],
        ) -> FakeResponse:
            raise AssertionError("dry-run control-loop apply must not patch Kubernetes")

    result = search_index_worker_fleet_target_kubernetes_scale_control_loop_apply(
        desired_worker_count=8,
        apply=False,
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_file=str(token_file),
        require_bearer_token=True,
        http_client_factory=FakeClient,
    )

    assert result["profile"] == "search-index-worker-fleet-target-kubernetes-scale-control-loop-apply-v1"
    assert result["apply_result"] == "dry_run_patch_required"
    assert result["apply_requested"] is False
    assert result["kubernetes_patch_executed"] is False
    assert result["kubernetes_scale_mutation"] is False
    assert result["control_loop_result"] == "patch_scale"
    assert result["can_patch_kubernetes_scale"] is True
    assert result["would_patch_kubernetes_scale"] is True
    assert result["observed_scale_spec_replicas"] == 4
    assert result["observed_scale_status_replicas"] == 3
    assert requests[0:2] == [("post", "get"), ("post", "patch")]
    assert requests[2][0] == "get"


def test_search_index_worker_fleet_target_kubernetes_scale_control_loop_apply_patches_when_explicit(
    tmp_path,
) -> None:
    token_file = tmp_path / "kubernetes-token"
    token_file.write_text("secret-kubernetes-file-token\n", encoding="utf-8")
    requests: list[tuple[str, object]] = []

    class FakeResponse:
        def __init__(self, payload: dict[str, object], status_code: int = 201) -> None:
            self._payload = payload
            self.status_code = status_code

        def json(self) -> dict[str, object]:
            return self._payload

    class FakeClient:
        def __init__(self, *, timeout: int, verify: bool) -> None:
            self.timeout = timeout
            self.verify = verify

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
            return None

        def post(
            self,
            url: str,
            *,
            headers: dict[str, str],
            json: dict[str, object],
        ) -> FakeResponse:
            assert headers["Authorization"] == "Bearer secret-kubernetes-file-token"
            requests.append(("post", json["spec"]["resourceAttributes"]["verb"]))
            return FakeResponse({"status": {"allowed": True, "reason": "sensitive reason"}})

        def get(
            self,
            url: str,
            *,
            headers: dict[str, str],
        ) -> FakeResponse:
            assert headers["Authorization"] == "Bearer secret-kubernetes-file-token"
            requests.append(("get", url))
            return FakeResponse(
                {"spec": {"replicas": 4}, "status": {"replicas": 3, "selector": "app=search-index-worker"}},
                status_code=200,
            )

        def patch(
            self,
            url: str,
            *,
            headers: dict[str, str],
            json: dict[str, object],
        ) -> FakeResponse:
            assert headers["Authorization"] == "Bearer secret-kubernetes-file-token"
            requests.append(("patch", json))
            return FakeResponse({"spec": {"replicas": 8}}, status_code=200)

    result = search_index_worker_fleet_target_kubernetes_scale_control_loop_apply(
        desired_worker_count=8,
        apply=True,
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_file=str(token_file),
        require_bearer_token=True,
        kubernetes_timeout_seconds=7,
        http_client_factory=FakeClient,
    )

    result_json = json.dumps(result, sort_keys=True)
    assert result["apply_result"] == "applied"
    assert result["apply_requested"] is True
    assert result["kubernetes_patch_executed"] is True
    assert result["kubernetes_scale_mutation"] is True
    assert result["kubernetes_patch_http_status_code"] == 200
    assert result["observed_worker_count"] == 8
    assert result["control_loop_result"] == "patch_scale"
    assert result["execution_policy"]["explicit_apply_required"] is True
    assert "kubernetes_scale_control_loop_apply" in result["limitations"]
    assert "single_shot_kubernetes_scale_patch_executor" in result["limitations"]
    assert requests[0:2] == [("post", "get"), ("post", "patch")]
    assert requests[2][0] == "get"
    assert requests[3] == ("patch", {"spec": {"replicas": 8}})
    assert "secret-kubernetes-file-token" not in result_json
    assert str(token_file) not in result_json
    assert "https://kubernetes.example" not in result_json
    assert "app=search-index-worker" not in result_json
    assert "sensitive reason" not in result_json


def test_search_index_worker_fleet_target_kubernetes_scale_control_loop_apply_skips_when_not_required() -> None:
    class FakeResponse:
        def __init__(self, payload: dict[str, object], status_code: int = 201) -> None:
            self._payload = payload
            self.status_code = status_code

        def json(self) -> dict[str, object]:
            return self._payload

    class FakeClient:
        def __init__(self, *, timeout: int, verify: bool) -> None:
            pass

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
            return None

        def post(
            self,
            url: str,
            *,
            headers: dict[str, str],
            json: dict[str, object],
        ) -> FakeResponse:
            return FakeResponse({"status": {"allowed": True}})

        def get(
            self,
            url: str,
            *,
            headers: dict[str, str],
        ) -> FakeResponse:
            return FakeResponse({"spec": {"replicas": 8}, "status": {"replicas": 8}}, status_code=200)

        def patch(
            self,
            url: str,
            *,
            headers: dict[str, str],
            json: dict[str, object],
        ) -> FakeResponse:
            raise AssertionError("control-loop apply must not patch when scale is already desired")

    result = search_index_worker_fleet_target_kubernetes_scale_control_loop_apply(
        desired_worker_count=8,
        apply=True,
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        http_client_factory=FakeClient,
    )

    assert result["apply_result"] == "not_required"
    assert result["control_loop_result"] == "hold_at_desired"
    assert result["can_patch_kubernetes_scale"] is False
    assert result["kubernetes_patch_executed"] is False
    assert result["kubernetes_scale_mutation"] is False


def test_run_search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon_summarizes_ticks() -> None:
    apply_fn = MagicMock(
        side_effect=[
            {
                "profile": "search-index-worker-fleet-target-kubernetes-scale-control-loop-apply-v1",
                "apply_result": "dry_run_patch_required",
                "control_loop_result": "patch_scale",
                "kubernetes_patch_executed": False,
                "kubernetes_scale_mutation": False,
                "kubernetes_bearer_token": "secret-token-should-not-leak",
            },
            {
                "profile": "search-index-worker-fleet-target-kubernetes-scale-control-loop-apply-v1",
                "apply_result": "not_required",
                "control_loop_result": "hold_at_desired",
                "kubernetes_patch_executed": False,
                "kubernetes_scale_mutation": False,
            },
        ]
    )
    sleep = MagicMock()

    result = run_search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon(
        desired_worker_count=8,
        apply=False,
        tick_interval_seconds=0.5,
        max_ticks=2,
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_file="/var/run/secrets/kubernetes.io/serviceaccount/token",
        require_bearer_token=True,
        kubernetes_timeout_seconds=7,
        apply_fn=apply_fn,
        sleep_fn=sleep,
    )

    assert apply_fn.call_count == 2
    assert apply_fn.call_args_list[0].kwargs["desired_worker_count"] == 8
    assert apply_fn.call_args_list[0].kwargs["apply"] is False
    assert apply_fn.call_args_list[0].kwargs["kubernetes_api_server_url"] == "https://kubernetes.example"
    assert apply_fn.call_args_list[0].kwargs["kubernetes_namespace"] == "search"
    assert apply_fn.call_args_list[0].kwargs["kubernetes_deployment_name"] == "search-index-worker"
    assert (
        apply_fn.call_args_list[0].kwargs["kubernetes_bearer_token_file"]
        == "/var/run/secrets/kubernetes.io/serviceaccount/token"
    )
    sleep.assert_called_once_with(0.5)
    assert result["profile"] == "search-index-worker-fleet-target-kubernetes-scale-control-loop-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["apply_requested"] is False
    assert result["tick_count"] == 2
    assert result["apply_result_counts"] == {"dry_run_patch_required": 1, "not_required": 1}
    assert result["control_loop_result_counts"] == {"patch_scale": 1, "hold_at_desired": 1}
    assert result["patch_executed_count_total"] == 0
    assert result["scale_mutation_count_total"] == 0
    assert result["execution_policy"]["single_process_control_loop_daemon"] is True
    assert "single_process_kubernetes_scale_control_loop_daemon" in result["limitations"]
    assert "secret-token-should-not-leak" not in json.dumps(result, sort_keys=True)


def test_run_search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon_counts_patch() -> None:
    apply_fn = MagicMock(
        return_value={
            "profile": "search-index-worker-fleet-target-kubernetes-scale-control-loop-apply-v1",
            "apply_result": "applied",
            "control_loop_result": "patch_scale",
            "kubernetes_patch_executed": True,
            "kubernetes_scale_mutation": True,
        }
    )

    result = run_search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon(
        desired_worker_count=8,
        apply=True,
        tick_interval_seconds=0.5,
        max_ticks=1,
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        apply_fn=apply_fn,
        sleep_fn=MagicMock(),
    )

    apply_fn.assert_called_once()
    assert apply_fn.call_args.kwargs["apply"] is True
    assert result["apply_result_counts"] == {"applied": 1}
    assert result["control_loop_result_counts"] == {"patch_scale": 1}
    assert result["patch_executed_count_total"] == 1
    assert result["scale_mutation_count_total"] == 1


def test_run_search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon_rejects_bad_inputs() -> None:
    with pytest.raises(ValueError, match="desired_worker_count"):
        run_search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon(
            desired_worker_count=True,
            kubernetes_api_server_url="https://kubernetes.example",
            kubernetes_namespace="search",
            kubernetes_deployment_name="search-index-worker",
        )
    with pytest.raises(ValueError, match="tick_interval_seconds"):
        run_search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon(
            desired_worker_count=8,
            tick_interval_seconds=0,
            kubernetes_api_server_url="https://kubernetes.example",
            kubernetes_namespace="search",
            kubernetes_deployment_name="search-index-worker",
        )
    with pytest.raises(ValueError, match="max_ticks"):
        run_search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon(
            desired_worker_count=8,
            max_ticks=0,
            kubernetes_api_server_url="https://kubernetes.example",
            kubernetes_namespace="search",
            kubernetes_deployment_name="search-index-worker",
        )


def test_apply_search_index_worker_fleet_target_kubernetes_scale_control_loop_maps_applied_result() -> None:
    with patch(
        "webarchiver.main.search_index_worker_fleet_target_kubernetes_scale_control_loop_apply",
        return_value={
            "profile": "search-index-worker-fleet-target-kubernetes-scale-control-loop-apply-v1",
            "apply_result": "applied",
            "control_loop_result": "patch_scale",
            "recommended_action": "patch_scale",
            "observed_worker_count": 6,
            "kubernetes_rbac_api_called": True,
            "kubernetes_scale_api_called": True,
            "kubernetes_patch_executed": True,
            "kubernetes_scale_mutation": True,
            "kubernetes_bearer_token": "secret-token-should-not-leak",
        },
    ) as control_loop_apply:
        result = apply_search_index_worker_fleet_target_kubernetes_scale_control_loop(
            target={
                "worker_group": "primary",
                "orchestration_action": "scale_search_index_workers",
                "desired_worker_count": 6,
                "current_worker_count": 3,
                "target_key_hash_prefix": "target-key",
            },
            claim={"target_id": 41, "claim_token": "raw-claim-token"},
            kubernetes_api_server_url="https://kubernetes.example",
            kubernetes_namespace="search",
            kubernetes_deployment_name="search-index-worker",
            kubernetes_bearer_token_file="/var/run/secrets/kubernetes.io/serviceaccount/token",
            require_bearer_token=True,
        )

    control_loop_apply.assert_called_once()
    assert control_loop_apply.call_args.kwargs["desired_worker_count"] == 6
    assert control_loop_apply.call_args.kwargs["apply"] is True
    assert result["profile"] == "search-index-worker-fleet-target-kubernetes-scale-control-loop-target-apply-v1"
    assert result["application_backend"] == "kubernetes_deployment_scale_control_loop"
    assert result["application_result"] == "applied"
    assert result["completion_status"] == "applied"
    assert result["target_id"] == 41
    assert result["desired_worker_count"] == 6
    assert result["observed_worker_count"] == 6
    assert result["kubernetes_patch_executed"] is True
    assert result["kubernetes_scale_mutation"] is True
    result_json = json.dumps(result, sort_keys=True)
    assert "secret-token-should-not-leak" not in result_json
    assert "raw-claim-token" not in result_json


def test_apply_search_index_worker_fleet_target_kubernetes_scale_control_loop_maps_not_required_to_applied() -> None:
    with patch(
        "webarchiver.main.search_index_worker_fleet_target_kubernetes_scale_control_loop_apply",
        return_value={
            "profile": "search-index-worker-fleet-target-kubernetes-scale-control-loop-apply-v1",
            "apply_result": "not_required",
            "control_loop_result": "hold_at_desired",
            "observed_worker_count": 6,
            "kubernetes_patch_executed": False,
            "kubernetes_scale_mutation": False,
        },
    ):
        result = apply_search_index_worker_fleet_target_kubernetes_scale_control_loop(
            target={"desired_worker_count": 6},
            claim={"target_id": 41},
            kubernetes_api_server_url="https://kubernetes.example",
            kubernetes_namespace="search",
            kubernetes_deployment_name="search-index-worker",
        )

    assert result["application_result"] == "already_at_desired"
    assert result["completion_status"] == "applied"
    assert result["kubernetes_patch_executed"] is False


def test_apply_search_index_worker_fleet_target_kubernetes_scale_control_loop_rejects_invalid_target() -> None:
    result = apply_search_index_worker_fleet_target_kubernetes_scale_control_loop(
        target={"desired_worker_count": True},
        claim={"target_id": 41, "claim_token": "raw-claim-token"},
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
    )

    assert result["application_result"] == "failed"
    assert result["completion_status"] == "failed"
    assert result["error_kind"] == "desired_worker_count_invalid"
    assert "raw-claim-token" not in json.dumps(result, sort_keys=True)


def test_apply_search_index_worker_fleet_target_kubernetes_scale_patches_scale(monkeypatch) -> None:
    monkeypatch.setenv("KUBE_TOKEN", "secret-kubernetes-token")
    requests: list[dict[str, object]] = []

    class FakeResponse:
        status_code = 200

        def json(self) -> dict[str, object]:
            return {"spec": {"replicas": 6}}

    class FakeClient:
        def __init__(self, *, timeout: int, verify: bool) -> None:
            self.timeout = timeout
            self.verify = verify

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
            return None

        def patch(
            self,
            url: str,
            *,
            headers: dict[str, str],
            json: dict[str, object],
        ) -> FakeResponse:
            requests.append(
                {
                    "url": url,
                    "headers": headers,
                    "json": json,
                    "timeout": self.timeout,
                    "verify": self.verify,
                }
            )
            return FakeResponse()

    result = apply_search_index_worker_fleet_target_kubernetes_scale(
        target={
            "target_key_hash_prefix": "targethash",
            "worker_group": "primary",
            "orchestration_action": "scale_out",
            "desired_worker_count": 6,
            "current_worker_count": 2,
        },
        claim={"target_id": 41, "claim_token": "secret-claim-token"},
        kubernetes_api_server_url="https://kubernetes.example/",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_env="KUBE_TOKEN",
        kubernetes_timeout_seconds=7,
        http_client_factory=FakeClient,
    )

    assert result["profile"] == "search-index-worker-fleet-target-kubernetes-scale-apply-v1"
    assert result["application_result"] == "applied"
    assert result["completion_status"] == "applied"
    assert result["observed_worker_count"] == 6
    assert result["kubernetes_api_called"] is True
    assert result["kubernetes_scale_mutation"] is True
    assert result["kubernetes_bearer_token_configured"] is True
    assert result["kubernetes_bearer_token_source"] == "env"
    assert result["kubernetes_bearer_token_file_hash_prefix"] is None
    assert result["raw_bearer_token_returned"] is False
    assert requests == [
        {
            "url": "https://kubernetes.example/apis/apps/v1/namespaces/search/deployments/search-index-worker/scale",
            "headers": {
                "Content-Type": "application/merge-patch+json",
                "Authorization": "Bearer secret-kubernetes-token",
            },
            "json": {"spec": {"replicas": 6}},
            "timeout": 7,
            "verify": True,
        }
    ]
    assert "secret-kubernetes-token" not in json.dumps(result, sort_keys=True)
    assert "secret-claim-token" not in json.dumps(result, sort_keys=True)
    assert "https://kubernetes.example" not in json.dumps(result, sort_keys=True)


def test_apply_search_index_worker_fleet_target_kubernetes_scale_uses_token_file(tmp_path) -> None:
    token_file = tmp_path / "kubernetes-token"
    token_file.write_text("secret-kubernetes-file-token\n", encoding="utf-8")
    requests: list[dict[str, object]] = []

    class FakeResponse:
        status_code = 200

        def json(self) -> dict[str, object]:
            return {"spec": {"replicas": 6}}

    class FakeClient:
        def __init__(self, *, timeout: int, verify: bool) -> None:
            self.timeout = timeout
            self.verify = verify

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
            return None

        def patch(
            self,
            url: str,
            *,
            headers: dict[str, str],
            json: dict[str, object],
        ) -> FakeResponse:
            requests.append({"headers": headers, "timeout": self.timeout, "verify": self.verify})
            return FakeResponse()

    result = apply_search_index_worker_fleet_target_kubernetes_scale(
        target={"desired_worker_count": 6, "current_worker_count": 2},
        claim={"target_id": 41, "claim_token": "secret-claim-token"},
        kubernetes_api_server_url="https://kubernetes.example/",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        kubernetes_bearer_token_file=str(token_file),
        kubernetes_timeout_seconds=7,
        http_client_factory=FakeClient,
    )

    result_json = json.dumps(result, sort_keys=True)
    assert result["application_result"] == "applied"
    assert result["completion_status"] == "applied"
    assert result["kubernetes_bearer_token_configured"] is True
    assert result["kubernetes_bearer_token_source"] == "file"
    assert result["kubernetes_bearer_token_file_hash_prefix"] is not None
    assert result["raw_bearer_token_file_path_returned"] is False
    assert requests[0]["headers"]["Authorization"] == "Bearer secret-kubernetes-file-token"
    assert "secret-kubernetes-file-token" not in result_json
    assert "secret-claim-token" not in result_json
    assert str(token_file) not in result_json


def test_apply_search_index_worker_fleet_target_kubernetes_scale_maps_http_failure() -> None:
    class FakeResponse:
        status_code = 403

        def json(self) -> dict[str, object]:
            return {"status": "Failure"}

    class FakeClient:
        def __init__(self, *, timeout: int, verify: bool) -> None:
            self.timeout = timeout
            self.verify = verify

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
            return None

        def patch(
            self,
            url: str,
            *,
            headers: dict[str, str],
            json: dict[str, object],
        ) -> FakeResponse:
            return FakeResponse()

    result = apply_search_index_worker_fleet_target_kubernetes_scale(
        target={"desired_worker_count": 6, "current_worker_count": 2},
        claim={"target_id": 41},
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        http_client_factory=FakeClient,
    )

    assert result["application_result"] == "failed"
    assert result["completion_status"] == "failed"
    assert result["error_kind"] == "kubernetes_http_403"
    assert result["kubernetes_api_called"] is True
    assert result["kubernetes_scale_mutation"] is False


def test_apply_search_index_worker_fleet_target_kubernetes_scale_rejects_bad_inputs() -> None:
    result = apply_search_index_worker_fleet_target_kubernetes_scale(
        target={"desired_worker_count": True},
        claim={"target_id": 41},
        kubernetes_api_server_url="https://kubernetes.example",
        kubernetes_namespace="search",
        kubernetes_deployment_name="search-index-worker",
        http_client_factory=MagicMock(),
    )

    assert result["application_result"] == "failed"
    assert result["completion_status"] == "failed"
    assert result["error_kind"] == "desired_worker_count_invalid"
    assert result["kubernetes_api_called"] is False

    with pytest.raises(ValueError, match="kubernetes_bearer_token_env"):
        apply_search_index_worker_fleet_target_kubernetes_scale(
            target={"desired_worker_count": 6},
            kubernetes_api_server_url="https://kubernetes.example",
            kubernetes_namespace="search",
            kubernetes_deployment_name="search-index-worker",
            kubernetes_bearer_token_env="MISSING_KUBE_TOKEN",
            http_client_factory=MagicMock(),
        )

    with pytest.raises(ValueError, match="kubernetes_bearer_token_source_ambiguous"):
        apply_search_index_worker_fleet_target_kubernetes_scale(
            target={"desired_worker_count": 6},
            kubernetes_api_server_url="https://kubernetes.example",
            kubernetes_namespace="search",
            kubernetes_deployment_name="search-index-worker",
            kubernetes_bearer_token_env="KUBE_TOKEN",
            kubernetes_bearer_token_file="/var/run/secrets/kubernetes.io/serviceaccount/token",
            http_client_factory=MagicMock(),
        )

    with pytest.raises(ValueError, match="kubernetes_bearer_token_file_unreadable"):
        apply_search_index_worker_fleet_target_kubernetes_scale(
            target={"desired_worker_count": 6},
            kubernetes_api_server_url="https://kubernetes.example",
            kubernetes_namespace="search",
            kubernetes_deployment_name="search-index-worker",
            kubernetes_bearer_token_file="/var/run/secrets/kubernetes.io/serviceaccount/missing-token",
            http_client_factory=MagicMock(),
        )


def test_run_search_index_alert_notification_delivery_daemon_delivers_until_idle() -> None:
    delivery = MagicMock(
        side_effect=[
            {"delivery_result": "sent", "sent": True},
            {"delivery_result": "retry_scheduled", "sent": False},
            {"delivery_result": "idle", "sent": False},
        ]
    )
    sessions = [MagicMock(), MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_search_index_alert_notification_delivery_daemon(
        worker_id=" alert-worker-a ",
        webhook_url="https://alerts.example.test/search",
        target_key="primary-alert-target",
        dry_run=False,
        retry_delay_seconds=45,
        timeout_seconds=9,
        tick_interval_seconds=0.5,
        max_notifications_per_tick=2,
        max_ticks=2,
        delivery_fn=delivery,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert delivery.call_count == 3
    for session in sessions:
        delivery.assert_any_call(
            session,
            webhook_url="https://alerts.example.test/search",
            target_key="primary-alert-target",
            dry_run=False,
            retry_delay_seconds=45,
            timeout_seconds=9,
            allow_insecure_http=False,
        )
        session.commit.assert_called_once_with()
        session.rollback.assert_not_called()
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.5)
    assert result["profile"] == "search-index-work-item-alert-notification-delivery-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id"] == "alert-worker-a"
    assert result["tick_count"] == 2
    assert result["notification_delivery_call_count_total"] == 3
    assert result["sent_notification_count_total"] == 1
    assert result["retry_scheduled_notification_count_total"] == 1
    assert result["idle_tick_count_total"] == 1
    assert result["tick_result_counts"] == {"sent": 1, "retry_scheduled": 1, "idle": 1}
    assert result["execution_policy"]["queue"] == "search_index_alert_notifications"
    assert result["execution_policy"]["webhook_url_returned"] is False
    assert "single_process_search_index_alert_notification_delivery_daemon" in result["limitations"]
    assert "webhook_url_hash_only_persisted" in result["limitations"]
    assert "alerts.example.test" not in str(result)


def test_run_search_index_alert_notification_delivery_daemon_reads_webhook_url_from_env_without_leaking_source(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_ALERT_WEBHOOK_URL", "https://alerts.example.test/search")
    delivery = MagicMock(return_value={"delivery_result": "sent", "sent": True})
    session = MagicMock()

    result = run_search_index_alert_notification_delivery_daemon(
        worker_id="alert-worker-a",
        webhook_url_env="SEARCH_ALERT_WEBHOOK_URL",
        target_key="primary-alert-target",
        dry_run=False,
        max_ticks=1,
        delivery_fn=delivery,
        session_factory=MagicMock(return_value=session),
        sleep_fn=MagicMock(),
    )

    delivery.assert_called_once_with(
        session,
        webhook_url="https://alerts.example.test/search",
        target_key="primary-alert-target",
        dry_run=False,
        retry_delay_seconds=300,
        timeout_seconds=5,
        allow_insecure_http=False,
    )
    assert result["webhook_url_source"] == "environment"
    assert result["webhook_url_hash_prefix"]
    assert result["webhook_url_returned"] is False
    assert result["execution_policy"]["raw_webhook_url_source_returned"] is False
    assert "webhook_url_env_or_file_supported" in result["limitations"]
    dumped = json.dumps(result, sort_keys=True)
    assert "https://alerts.example.test" not in dumped
    assert "SEARCH_ALERT_WEBHOOK_URL" not in dumped


def test_search_index_work_item_alert_notification_webhook_readiness_profile_hashes_env_url_without_raw_source(
    monkeypatch,
) -> None:
    monkeypatch.setenv("SEARCH_ALERT_WEBHOOK_URL", "https://alerts.example.test/search")

    result = search_index_work_item_alert_notification_webhook_readiness_profile(
        webhook_url_env="SEARCH_ALERT_WEBHOOK_URL",
        timeout_seconds=9,
    )

    assert result["profile"] == "search-index-work-item-alert-notification-webhook-readiness-profile-v1"
    assert result["readiness_status"] == "ready"
    assert result["webhook_url_source"] == "environment"
    assert result["webhook_url_hash_prefix"]
    assert result["webhook_url_returned"] is False
    assert result["raw_webhook_url_source_returned"] is False
    assert result["required_sender_contract"]["command"] == (
        "search-index-work-item-alert-notification-delivery-daemon --send"
    )
    assert result["required_sender_contract"]["supported_sender_commands"] == [
        "search-index-work-item-alert-webhook-notify --send",
        "search-index-work-item-alert-notification-enqueue",
        "search-index-work-item-alert-notification-deliver-next --send",
        "search-index-work-item-alert-notification-delivery-daemon --send",
    ]
    dumped = json.dumps(result, sort_keys=True)
    assert "https://alerts.example.test" not in dumped
    assert "SEARCH_ALERT_WEBHOOK_URL" not in dumped


def test_run_search_index_alert_notification_delivery_daemon_dry_run_is_single_preview_per_tick() -> None:
    delivery = MagicMock(return_value={"delivery_result": "dry_run", "sent": False})
    session = MagicMock()
    session_factory = MagicMock(return_value=session)

    result = run_search_index_alert_notification_delivery_daemon(
        worker_id="alert-worker-a",
        webhook_url="https://alerts.example.test/search",
        dry_run=True,
        max_notifications_per_tick=10,
        max_ticks=1,
        delivery_fn=delivery,
        session_factory=session_factory,
        sleep_fn=MagicMock(),
    )

    delivery.assert_called_once()
    session.commit.assert_called_once_with()
    session.rollback.assert_not_called()
    session.close.assert_called_once_with()
    assert result["effective_max_notifications_per_tick"] == 1
    assert result["dry_run_notification_count_total"] == 1
    assert result["tick_result_counts"] == {"dry_run": 1}


def test_run_search_index_alert_notification_delivery_daemon_rolls_back_failed_tick() -> None:
    delivery = MagicMock(side_effect=RuntimeError("delivery failed"))
    session = MagicMock()
    session_factory = MagicMock(return_value=session)

    try:
        run_search_index_alert_notification_delivery_daemon(
            worker_id="alert-worker-a",
            webhook_url="https://alerts.example.test/search",
            max_ticks=1,
            delivery_fn=delivery,
            session_factory=session_factory,
            sleep_fn=MagicMock(),
        )
    except RuntimeError as exc:
        assert str(exc) == "delivery failed"
    else:
        raise AssertionError("expected RuntimeError")

    delivery.assert_called_once()
    session.commit.assert_not_called()
    session.rollback.assert_called_once_with()
    session.close.assert_called_once_with()


def test_run_search_index_work_item_daemon_consumes_until_max_ticks() -> None:
    work_item = MagicMock(
        side_effect=[
            {"queue_consumer_result": "completed", "indexed_count": 1},
            {"queue_consumer_result": "retry", "indexed_count": 0},
            {"queue_consumer_result": "idle", "indexed_count": 0},
        ]
    )
    sessions = [MagicMock(), MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_search_index_work_item_daemon(
        worker_id=" search-index-worker-a ",
        tick_interval_seconds=0.5,
        visibility_timeout_seconds=120,
        retry_delay_seconds=60,
        max_ticks=3,
        worker_lease_enabled=False,
        work_item_fn=work_item,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert work_item.call_count == 3
    for session in sessions:
        work_item.assert_any_call(
            session,
            worker_id="search-index-worker-a",
            visibility_timeout_seconds=120,
            retry_delay_seconds=60,
        )
        session.commit.assert_called_once_with()
        session.rollback.assert_not_called()
        session.close.assert_called_once_with()
    assert sleep_fn.call_count == 2
    sleep_fn.assert_any_call(0.5)
    assert result["profile"] == "search-index-work-item-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id"] == "search-index-worker-a"
    assert result["tick_count"] == 3
    assert result["indexed_count_total"] == 1
    assert result["completed_work_item_count_total"] == 1
    assert result["retried_work_item_count_total"] == 1
    assert result["failed_work_item_count_total"] == 0
    assert result["idle_tick_count_total"] == 1
    assert result["tick_result_counts"] == {"completed": 1, "retry": 1, "idle": 1}
    assert result["execution_policy"]["queue"] == "search_index_work_items"
    assert result["worker_lease_enabled"] is False
    assert result["worker_lease_acquire_count_total"] == 0
    assert result["worker_lease_renewal_count_total"] == 0
    assert "single_process_search_index_work_item_daemon" in result["limitations"]
    assert "durable_incremental_search_index_queue" in result["limitations"]


def test_run_search_index_work_item_daemon_acquires_and_renews_worker_lease() -> None:
    work_item = MagicMock(
        side_effect=[
            {"queue_consumer_result": "completed", "indexed_count": 1},
            {"queue_consumer_result": "idle", "indexed_count": 0},
        ]
    )
    acquire_lease = MagicMock(
        return_value={
            "profile": "search-index-worker-lease-acquire-v1",
            "lease_result": "acquired",
            "lease_generation": 7,
            "worker_id_hash_prefix": "workerhash",
        }
    )
    renew_lease = MagicMock(
        return_value={
            "profile": "search-index-worker-lease-renewal-v1",
            "lease_result": "renewed",
            "lease_generation": 7,
            "worker_id_hash_prefix": "workerhash",
        }
    )
    release_lease = MagicMock(
        return_value={
            "profile": "search-index-worker-lease-release-v1",
            "lease_result": "released",
            "lease_generation": 7,
            "worker_id_hash_prefix": "workerhash",
        }
    )
    sessions = [MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)

    result = run_search_index_work_item_daemon(
        worker_id=" search-index-worker-a ",
        worker_group=" primary ",
        worker_lease_duration_seconds=45,
        worker_heartbeat_interval_seconds=15,
        tick_interval_seconds=0.5,
        max_ticks=2,
        work_item_fn=work_item,
        worker_lease_acquire_fn=acquire_lease,
        worker_lease_renew_fn=renew_lease,
        worker_lease_release_fn=release_lease,
        session_factory=session_factory,
        sleep_fn=MagicMock(),
    )

    acquire_lease.assert_called_once_with(
        sessions[0],
        worker_id="search-index-worker-a",
        worker_group="primary",
        lease_duration_seconds=45,
        heartbeat_interval_seconds=15,
    )
    assert renew_lease.call_count == 2
    renew_lease.assert_any_call(
        sessions[1],
        worker_id="search-index-worker-a",
        worker_group="primary",
        lease_generation=7,
    )
    renew_lease.assert_any_call(
        sessions[3],
        worker_id="search-index-worker-a",
        worker_group="primary",
        lease_generation=7,
    )
    work_item.assert_any_call(
        sessions[2],
        worker_id="search-index-worker-a",
        visibility_timeout_seconds=300,
        retry_delay_seconds=300,
    )
    work_item.assert_any_call(
        sessions[4],
        worker_id="search-index-worker-a",
        visibility_timeout_seconds=300,
        retry_delay_seconds=300,
    )
    release_lease.assert_called_once_with(
        sessions[5],
        worker_id="search-index-worker-a",
        worker_group="primary",
        lease_generation=7,
    )
    for session in sessions:
        session.commit.assert_called_once_with()
        session.rollback.assert_not_called()
        session.close.assert_called_once_with()
    assert result["worker_group"] == "primary"
    assert result["worker_lease_enabled"] is True
    assert result["worker_lease_generation"] == 7
    assert result["worker_lease_acquire_count_total"] == 1
    assert result["worker_lease_renewal_count_total"] == 2
    assert result["worker_lease_renewal_not_active_count_total"] == 0
    assert result["worker_lease_release_count_total"] == 1
    assert result["worker_lease_release_not_active_count_total"] == 0
    assert result["worker_lease_release_error_count_total"] == 0
    assert result["execution_policy"]["worker_lease_renewal_before_tick"] is True
    assert result["execution_policy"]["worker_lease_release_on_shutdown"] is True
    assert result["execution_policy"]["worker_lease_does_not_replace_work_item_claim"] is True
    assert result["last_worker_lease_event"]["worker_id_hash_prefix"] == "workerhash"
    assert result["last_worker_lease_release_event"]["lease_result"] == "released"
    assert "search_index_worker_lease_liveness_only" in result["limitations"]
    assert "worker_lease_release_best_effort" in result["limitations"]
    assert "not_work_item_claim" in result["limitations"]


def test_run_search_index_work_item_daemon_reacquires_when_worker_lease_is_not_active() -> None:
    work_item = MagicMock(return_value={"queue_consumer_result": "idle", "indexed_count": 0})
    acquire_lease = MagicMock(
        side_effect=[
            {
                "profile": "search-index-worker-lease-acquire-v1",
                "lease_result": "acquired",
                "lease_generation": 1,
                "worker_id_hash_prefix": "workerhash1",
            },
            {
                "profile": "search-index-worker-lease-acquire-v1",
                "lease_result": "acquired",
                "lease_generation": 2,
                "worker_id_hash_prefix": "workerhash2",
            },
        ]
    )
    renew_lease = MagicMock(
        return_value={
            "profile": "search-index-worker-lease-renewal-v1",
            "renewal_result": "not_active",
            "lease_generation": 1,
            "worker_id_hash_prefix": "workerhash1",
        }
    )
    release_lease = MagicMock(
        return_value={
            "profile": "search-index-worker-lease-release-v1",
            "lease_result": "released",
            "lease_generation": 2,
            "worker_id_hash_prefix": "workerhash2",
        }
    )
    sessions = [MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)

    result = run_search_index_work_item_daemon(
        worker_id="search-index-worker-a",
        max_ticks=1,
        work_item_fn=work_item,
        worker_lease_acquire_fn=acquire_lease,
        worker_lease_renew_fn=renew_lease,
        worker_lease_release_fn=release_lease,
        session_factory=session_factory,
        sleep_fn=MagicMock(),
    )

    assert acquire_lease.call_count == 2
    renew_lease.assert_called_once_with(
        sessions[1],
        worker_id="search-index-worker-a",
        worker_group="default",
        lease_generation=1,
    )
    work_item.assert_called_once_with(
        sessions[3],
        worker_id="search-index-worker-a",
        visibility_timeout_seconds=300,
        retry_delay_seconds=300,
    )
    release_lease.assert_called_once_with(
        sessions[4],
        worker_id="search-index-worker-a",
        worker_group="default",
        lease_generation=2,
    )
    assert result["worker_lease_generation"] == 2
    assert result["worker_lease_acquire_count_total"] == 2
    assert result["worker_lease_renewal_count_total"] == 0
    assert result["worker_lease_renewal_not_active_count_total"] == 1
    assert result["worker_lease_release_count_total"] == 1
    assert result["last_worker_lease_event"]["lease_generation"] == 2
    assert result["last_worker_lease_release_event"]["lease_result"] == "released"


def test_run_search_index_work_item_daemon_consumes_bounded_batch_before_sleep() -> None:
    work_item = MagicMock(
        side_effect=[
            {"queue_consumer_result": "completed", "indexed_count": 1},
            {"queue_consumer_result": "completed", "indexed_count": 1},
            {"queue_consumer_result": "retry", "indexed_count": 0},
            {"queue_consumer_result": "idle", "indexed_count": 0},
        ]
    )
    sessions = [MagicMock(), MagicMock(), MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_search_index_work_item_daemon(
        worker_id="search-index-worker-a",
        tick_interval_seconds=0.5,
        max_work_items_per_tick=2,
        max_ticks=2,
        worker_lease_enabled=False,
        work_item_fn=work_item,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert work_item.call_count == 4
    assert session_factory.call_count == 4
    for session in sessions:
        session.commit.assert_called_once_with()
        session.rollback.assert_not_called()
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.5)
    assert result["tick_count"] == 2
    assert result["work_item_consumer_call_count_total"] == 4
    assert result["completed_work_item_count_total"] == 2
    assert result["retried_work_item_count_total"] == 1
    assert result["idle_tick_count_total"] == 0
    assert result["indexed_count_total"] == 2
    assert result["tick_result_counts"] == {"completed": 2, "retry": 1}
    assert result["execution_policy"]["single_work_item_per_tick"] is False
    assert result["execution_policy"]["bounded_work_items_per_tick"] is True
    assert result["execution_policy"]["max_work_items_per_tick"] == 2
    assert "bounded_search_index_work_items_per_tick" in result["limitations"]


def test_run_search_index_work_item_daemon_rolls_back_failed_tick() -> None:
    work_item = MagicMock(side_effect=RuntimeError("queue failed"))
    session = MagicMock()
    session_factory = MagicMock(return_value=session)

    try:
        run_search_index_work_item_daemon(
            worker_id="search-index-worker-a",
            max_ticks=1,
            worker_lease_enabled=False,
            work_item_fn=work_item,
            session_factory=session_factory,
            sleep_fn=MagicMock(),
        )
    except RuntimeError as exc:
        assert str(exc) == "queue failed"
    else:
        raise AssertionError("expected RuntimeError")

    work_item.assert_called_once_with(
        session,
        worker_id="search-index-worker-a",
        visibility_timeout_seconds=300,
        retry_delay_seconds=300,
    )
    session.commit.assert_not_called()
    session.rollback.assert_called_once_with()
    session.close.assert_called_once_with()


def test_main_search_index_work_item_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "search-index-work-item-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-index-work-item-daemon",
            "--worker-id",
            "search-index-worker-a",
            "--worker-group",
            "primary",
            "--worker-lease-duration-seconds",
            "45",
            "--worker-heartbeat-interval-seconds",
            "15",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "120",
            "--retry-delay-seconds",
            "60",
            "--max-work-items-per-tick",
            "3",
            "--max-ticks",
            "1",
        ],
    ), patch("webarchiver.main.run_search_index_work_item_daemon", return_value=payload) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="search-index-worker-a",
        worker_group="primary",
        worker_lease_duration_seconds=45,
        worker_heartbeat_interval_seconds=15,
        worker_lease_enabled=True,
        tick_interval_seconds=0.5,
        visibility_timeout_seconds=120,
        retry_delay_seconds=60,
        max_work_items_per_tick=3,
        max_ticks=1,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_run_search_indexer_daemon_indexes_until_max_ticks() -> None:
    indexer = MagicMock(
        side_effect=[
            {"indexed_count": 3, "limit": 25},
            {"indexed_count": 0, "limit": 25},
        ]
    )
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_search_indexer_daemon(
        worker_id=" search-worker-a ",
        batch_size=25,
        tick_interval_seconds=0.5,
        max_ticks=2,
        indexer_fn=indexer,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert indexer.call_count == 2
    indexer.assert_any_call(sessions[0], limit=25)
    indexer.assert_any_call(sessions[1], limit=25)
    for session in sessions:
        session.commit.assert_called_once_with()
        session.rollback.assert_not_called()
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.5)
    assert result["profile"] == "search-indexer-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id"] == "search-worker-a"
    assert result["batch_size"] == 25
    assert result["tick_count"] == 2
    assert result["indexed_count_total"] == 3
    assert result["tick_result_counts"] == {"indexed": 1, "idle": 1}
    assert result["execution_policy"]["indexer"] == "rebuild_search_documents"
    assert result["execution_policy"]["search_backend"] == "postgres_fts_capture_and_useful_payload_search_documents"
    assert result["execution_policy"]["indexed_document_kinds"] == ["get", "post", "site_payload"]
    assert "single_process_search_indexer_daemon" in result["limitations"]
    assert "not_incremental_index_queue" in result["limitations"]
    assert "not_distributed_search_backend" in result["limitations"]


def test_run_search_indexer_daemon_rolls_back_failed_tick() -> None:
    indexer = MagicMock(side_effect=RuntimeError("index failed"))
    session = MagicMock()
    session_factory = MagicMock(return_value=session)

    try:
        run_search_indexer_daemon(
            worker_id="search-worker-a",
            batch_size=25,
            max_ticks=1,
            indexer_fn=indexer,
            session_factory=session_factory,
            sleep_fn=MagicMock(),
        )
    except RuntimeError as exc:
        assert str(exc) == "index failed"
    else:
        raise AssertionError("expected RuntimeError")

    indexer.assert_called_once_with(session, limit=25)
    session.commit.assert_not_called()
    session.rollback.assert_called_once_with()
    session.close.assert_called_once_with()


def test_main_search_indexer_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "search-indexer-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "search-indexer-daemon",
            "--worker-id",
            "search-worker-a",
            "--batch-size",
            "25",
            "--tick-interval-seconds",
            "0.5",
            "--max-ticks",
            "1",
        ],
    ), patch("webarchiver.main.run_search_indexer_daemon", return_value=payload) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="search-worker-a",
        batch_size=25,
        tick_interval_seconds=0.5,
        max_ticks=1,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_run_artifact_storage_fixity_sample_daemon_selects_until_max_ticks() -> None:
    first_tick = {
        "profile": "bagit-warcio-inspired-payload-fixity-sample-profile-v1",
        "eligible_sample_count": 3,
        "sample_row_count": 2,
    }
    second_tick = {
        "profile": "bagit-warcio-inspired-payload-fixity-sample-profile-v1",
        "eligible_sample_count": 0,
        "sample_row_count": 0,
    }
    sample_profile = MagicMock(side_effect=[first_tick, second_tick])
    work_queue_writer = MagicMock(
        side_effect=[
            {
                "profile": "artifact-storage-payload-fixity-work-queue-enqueue-v1",
                "enqueued_work_item_count": 2,
                "skipped_existing_work_item_count": 0,
            },
            {
                "profile": "artifact-storage-payload-fixity-work-queue-enqueue-v1",
                "enqueued_work_item_count": 0,
                "skipped_existing_work_item_count": 0,
            },
        ]
    )
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_artifact_storage_fixity_sample_daemon(
        worker_id=" fixity-sample-worker-a ",
        tick_interval_seconds=0.5,
        daily_sample_rate=0.25,
        rolling_rescan_interval_days=30,
        sample_day="2026-05-24",
        sample_seed=" sample-seed ",
        digest_prefix_length=24,
        limit=10,
        max_ticks=2,
        sample_profile_fn=sample_profile,
        work_queue_writer_fn=work_queue_writer,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert sample_profile.call_count == 2
    assert work_queue_writer.call_count == 2
    for session in sessions:
        sample_profile.assert_any_call(
            session,
            daily_sample_rate=0.25,
            rolling_rescan_interval_days=30,
            sample_day="2026-05-24",
            sample_seed="sample-seed",
            digest_prefix_length=24,
            limit=10,
        )
        session.commit.assert_called_once_with()
        session.rollback.assert_not_called()
        session.close.assert_called_once_with()
    assert work_queue_writer.call_args_list[0].args == (sessions[0], first_tick)
    assert work_queue_writer.call_args_list[0].kwargs == {"worker_id": "fixity-sample-worker-a"}
    assert work_queue_writer.call_args_list[1].args == (sessions[1], second_tick)
    assert work_queue_writer.call_args_list[1].kwargs == {"worker_id": "fixity-sample-worker-a"}
    sleep_fn.assert_called_once_with(0.5)
    assert result["profile"] == "artifact-storage-fixity-sample-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id"] == "fixity-sample-worker-a"
    assert result["tick_count"] == 2
    assert result["eligible_sample_count_total"] == 3
    assert result["sample_row_count_total"] == 2
    assert result["enqueued_work_item_count_total"] == 2
    assert result["skipped_existing_work_item_count_total"] == 0
    assert result["tick_result_counts"] == {"selected": 1, "idle": 1}
    assert result["execution_policy"]["metadata_only"] is True
    assert result["execution_policy"]["durable_work_queue_write"] is True
    assert result["execution_policy"]["payload_bytes_read"] is False
    assert "single_process_artifact_storage_fixity_sample_daemon" in result["limitations"]
    assert "metadata_only_sample_selection" in result["limitations"]
    assert "durable_work_queue_enqueue_only" in result["limitations"]
    assert "payload_bytes_not_read" in result["limitations"]
    assert "not_runtime_fixity_verifier" in result["limitations"]
    assert "not_payload_fixity_queue_consumer" in result["limitations"]
    assert "not_storage_inventory_reader" in result["limitations"]
    assert "not_repair_executor" in result["limitations"]
    assert "not_object_lock_verification" in result["limitations"]


def test_run_artifact_storage_fixity_sample_daemon_rolls_back_failed_tick() -> None:
    sample_profile = MagicMock(side_effect=RuntimeError("sample failed"))
    work_queue_writer = MagicMock()
    session = MagicMock()
    session_factory = MagicMock(return_value=session)

    try:
        run_artifact_storage_fixity_sample_daemon(
            worker_id="fixity-sample-worker-a",
            tick_interval_seconds=0.5,
            max_ticks=1,
            sample_profile_fn=sample_profile,
            work_queue_writer_fn=work_queue_writer,
            session_factory=session_factory,
            sleep_fn=MagicMock(),
        )
    except RuntimeError as exc:
        assert str(exc) == "sample failed"
    else:
        raise AssertionError("expected RuntimeError")

    sample_profile.assert_called_once_with(
        session,
        daily_sample_rate=0.001,
        rolling_rescan_interval_days=365,
        sample_day=None,
        sample_seed="webarchiver-payload-fixity-sample-v1",
        digest_prefix_length=16,
        limit=100,
    )
    work_queue_writer.assert_not_called()
    session.commit.assert_not_called()
    session.rollback.assert_called_once_with()
    session.close.assert_called_once_with()


def test_main_artifact_storage_fixity_sample_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "artifact-storage-fixity-sample-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "artifact-storage-fixity-sample-daemon",
            "--worker-id",
            "fixity-sample-worker-a",
            "--tick-interval-seconds",
            "0.5",
            "--daily-sample-rate",
            "0.25",
            "--rolling-rescan-interval-days",
            "30",
            "--sample-day",
            "2026-05-24",
            "--sample-seed",
            "sample-seed",
            "--digest-prefix-length",
            "24",
            "--limit",
            "10",
            "--max-ticks",
            "1",
        ],
    ), patch("webarchiver.main.run_artifact_storage_fixity_sample_daemon", return_value=payload) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="fixity-sample-worker-a",
        tick_interval_seconds=0.5,
        daily_sample_rate=0.25,
        rolling_rescan_interval_days=30,
        sample_day="2026-05-24",
        sample_seed="sample-seed",
        digest_prefix_length=24,
        limit=10,
        max_ticks=1,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_run_artifact_storage_payload_fixity_verifier_daemon_verifies_until_max_ticks() -> None:
    first_tick = {
        "profile": "bagit-warcio-inspired-payload-fixity-verifier-profile-v1",
        "eligible_verification_count": 3,
        "selected_verification_count": 2,
        "payload_bytes_read_total": 128,
        "verification_status_counts": {
            "verified": 2,
            "digest_mismatch": 0,
            "size_mismatch": 0,
            "missing_object": 0,
            "read_error": 0,
            "skipped_too_large": 0,
        },
        "sample_rows": [
            {"artifact_kind": "get", "artifact_id": 1, "verification_status": "verified"},
            {"artifact_kind": "post", "artifact_id": 2, "verification_status": "verified"},
        ],
    }
    second_tick = {
        "profile": "bagit-warcio-inspired-payload-fixity-verifier-profile-v1",
        "eligible_verification_count": 2,
        "selected_verification_count": 2,
        "payload_bytes_read_total": 64,
        "verification_status_counts": {
            "verified": 1,
            "digest_mismatch": 1,
            "size_mismatch": 0,
            "missing_object": 0,
            "read_error": 0,
            "skipped_too_large": 0,
        },
        "sample_rows": [
            {"artifact_kind": "get", "artifact_id": 3, "verification_status": "verified"},
            {"artifact_kind": "post", "artifact_id": 4, "verification_status": "digest_mismatch"},
        ],
    }
    verifier_profile = MagicMock(side_effect=[first_tick, second_tick])
    result_ledger_writer = MagicMock(
        side_effect=[
            {"profile": "artifact-storage-payload-fixity-result-ledger-write-v1", "inserted_result_count": 2},
            {"profile": "artifact-storage-payload-fixity-result-ledger-write-v1", "inserted_result_count": 2},
        ]
    )
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_artifact_storage_payload_fixity_verifier_daemon(
        worker_id=" payload-fixity-verifier-worker-a ",
        tick_interval_seconds=0.5,
        daily_sample_rate=0.25,
        rolling_rescan_interval_days=30,
        sample_day="2026-05-24",
        sample_seed=" verifier-seed ",
        digest_prefix_length=24,
        limit=10,
        max_payload_bytes=2048,
        max_ticks=2,
        verifier_profile_fn=verifier_profile,
        result_ledger_writer_fn=result_ledger_writer,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert verifier_profile.call_count == 2
    assert result_ledger_writer.call_count == 2
    for session in sessions:
        verifier_profile.assert_any_call(
            session,
            daily_sample_rate=0.25,
            rolling_rescan_interval_days=30,
            sample_day="2026-05-24",
            sample_seed="verifier-seed",
            digest_prefix_length=24,
            limit=10,
            max_payload_bytes=2048,
        )
        session.commit.assert_called_once_with()
        session.rollback.assert_not_called()
        session.close.assert_called_once_with()
    result_ledger_writer.assert_any_call(sessions[0], first_tick, worker_id="payload-fixity-verifier-worker-a")
    result_ledger_writer.assert_any_call(sessions[1], second_tick, worker_id="payload-fixity-verifier-worker-a")
    sleep_fn.assert_called_once_with(0.5)
    assert result["profile"] == "artifact-storage-payload-fixity-verifier-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id"] == "payload-fixity-verifier-worker-a"
    assert result["tick_count"] == 2
    assert result["eligible_verification_count_total"] == 5
    assert result["selected_verification_count_total"] == 4
    assert result["payload_bytes_read_total"] == 192
    assert result["result_ledger_write_count_total"] == 4
    assert result["verification_status_counts"] == {
        "verified": 3,
        "digest_mismatch": 1,
        "size_mismatch": 0,
        "missing_object": 0,
        "read_error": 0,
        "skipped_too_large": 0,
    }
    assert result["tick_result_counts"] == {"verified": 1, "attention_required": 1}
    assert result["execution_policy"]["metadata_only"] is False
    assert result["execution_policy"]["payload_bytes_read"] is True
    assert result["execution_policy"]["result_ledger_write"] is True
    assert result["execution_policy"]["storage_inventory_read"] is False
    assert "single_process_artifact_storage_payload_fixity_verifier_daemon" in result["limitations"]
    assert "bounded_payload_byte_verification" in result["limitations"]
    assert "payload_bytes_read" in result["limitations"]
    assert "not_payload_fixity_queue_consumer" in result["limitations"]
    assert "not_repair_executor" in result["limitations"]


def test_run_artifact_storage_payload_fixity_verifier_daemon_rolls_back_failed_tick() -> None:
    verifier_profile = MagicMock(side_effect=RuntimeError("verifier failed"))
    result_ledger_writer = MagicMock()
    session = MagicMock()
    session_factory = MagicMock(return_value=session)

    try:
        run_artifact_storage_payload_fixity_verifier_daemon(
            worker_id="payload-fixity-verifier-worker-a",
            tick_interval_seconds=0.5,
            max_ticks=1,
            verifier_profile_fn=verifier_profile,
            result_ledger_writer_fn=result_ledger_writer,
            session_factory=session_factory,
            sleep_fn=MagicMock(),
        )
    except RuntimeError as exc:
        assert str(exc) == "verifier failed"
    else:
        raise AssertionError("expected RuntimeError")

    verifier_profile.assert_called_once_with(
        session,
        daily_sample_rate=0.001,
        rolling_rescan_interval_days=365,
        sample_day=None,
        sample_seed="webarchiver-payload-fixity-verifier-v1",
        digest_prefix_length=16,
        limit=100,
        max_payload_bytes=10 * 1024 * 1024,
    )
    result_ledger_writer.assert_not_called()
    session.commit.assert_not_called()
    session.rollback.assert_called_once_with()
    session.close.assert_called_once_with()


def test_run_artifact_storage_payload_fixity_work_item_verifier_daemon_consumes_until_max_ticks() -> None:
    first_tick = {
        "profile": "artifact-storage-payload-fixity-work-item-verifier-run-v1",
        "queue_consumer_result": "verified_work_item",
        "payload_bytes_read_total": 128,
        "result_ledger_write_count": 1,
        "verification_status_counts": {"verified": 1},
        "heartbeat": {"heartbeat_result": "recorded"},
        "completion": {"completion_result": "completed"},
    }
    second_tick = {
        "profile": "artifact-storage-payload-fixity-work-item-verifier-run-v1",
        "queue_consumer_result": "verified_work_item",
        "payload_bytes_read_total": 0,
        "result_ledger_write_count": 1,
        "verification_status_counts": {"read_error": 1},
        "heartbeat": {"heartbeat_result": "recorded"},
        "completion": {"completion_result": "pending"},
    }
    work_item_verifier = MagicMock(side_effect=[first_tick, second_tick])
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_artifact_storage_payload_fixity_work_item_verifier_daemon(
        worker_id=" payload-fixity-work-item-worker-a ",
        tick_interval_seconds=0.5,
        visibility_timeout_seconds=120,
        digest_prefix_length=24,
        max_payload_bytes=2048,
        retry_delay_seconds=60,
        max_ticks=2,
        work_item_verifier_fn=work_item_verifier,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert work_item_verifier.call_count == 2
    for session in sessions:
        work_item_verifier.assert_any_call(
            session,
            worker_id="payload-fixity-work-item-worker-a",
            visibility_timeout_seconds=120,
            digest_prefix_length=24,
            max_payload_bytes=2048,
            retry_delay_seconds=60,
        )
        session.commit.assert_called_once_with()
        session.rollback.assert_not_called()
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.5)
    assert result["profile"] == "artifact-storage-payload-fixity-work-item-verifier-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id"] == "payload-fixity-work-item-worker-a"
    assert result["tick_count"] == 2
    assert result["claimed_work_item_count_total"] == 2
    assert result["completed_work_item_count_total"] == 1
    assert result["retried_work_item_count_total"] == 1
    assert result["failed_work_item_count_total"] == 0
    assert result["heartbeat_write_count_total"] == 2
    assert result["payload_bytes_read_total"] == 128
    assert result["result_ledger_write_count_total"] == 2
    assert result["verification_status_counts"] == {"verified": 1, "read_error": 1}
    assert result["tick_result_counts"] == {"verified": 1, "retried": 1}
    assert result["execution_policy"]["queue_consumer"] is True
    assert result["execution_policy"]["worker_heartbeat_write"] is True
    assert result["execution_policy"]["payload_bytes_read"] is True
    assert "single_process_artifact_storage_payload_fixity_work_item_verifier_daemon" in result["limitations"]
    assert "single_work_item_queue_consumer" in result["limitations"]
    assert "not_repair_executor" in result["limitations"]


def test_run_artifact_storage_payload_fixity_work_item_verifier_daemon_rolls_back_failed_tick() -> None:
    work_item_verifier = MagicMock(side_effect=RuntimeError("work item failed"))
    session = MagicMock()
    session_factory = MagicMock(return_value=session)

    try:
        run_artifact_storage_payload_fixity_work_item_verifier_daemon(
            worker_id="payload-fixity-work-item-worker-a",
            tick_interval_seconds=0.5,
            max_ticks=1,
            work_item_verifier_fn=work_item_verifier,
            session_factory=session_factory,
            sleep_fn=MagicMock(),
        )
    except RuntimeError as exc:
        assert str(exc) == "work item failed"
    else:
        raise AssertionError("expected RuntimeError")

    work_item_verifier.assert_called_once_with(
        session,
        worker_id="payload-fixity-work-item-worker-a",
        visibility_timeout_seconds=300,
        digest_prefix_length=16,
        max_payload_bytes=10 * 1024 * 1024,
        retry_delay_seconds=300,
    )
    session.commit.assert_not_called()
    session.rollback.assert_called_once_with()
    session.close.assert_called_once_with()


def test_main_artifact_storage_payload_fixity_work_item_verifier_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "artifact-storage-payload-fixity-work-item-verifier-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "artifact-storage-payload-fixity-work-item-verifier-daemon",
            "--worker-id",
            "payload-fixity-work-item-worker-a",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "120",
            "--digest-prefix-length",
            "24",
            "--max-payload-bytes",
            "2048",
            "--retry-delay-seconds",
            "60",
            "--max-ticks",
            "1",
        ],
    ), patch("webarchiver.main.run_artifact_storage_payload_fixity_work_item_verifier_daemon", return_value=payload) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="payload-fixity-work-item-worker-a",
        tick_interval_seconds=0.5,
        visibility_timeout_seconds=120,
        digest_prefix_length=24,
        max_payload_bytes=2048,
        retry_delay_seconds=60,
        max_ticks=1,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_run_artifact_storage_payload_fixity_work_item_reclaim_daemon_reclaims_until_max_ticks() -> None:
    first_tick = {
        "profile": "artifact-storage-payload-fixity-work-item-expired-claim-reclaim-v1",
        "reclaimed_work_item_count": 2,
        "dead_lettered_work_item_count": 0,
        "skipped_active_lease_count": 1,
    }
    second_tick = {
        "profile": "artifact-storage-payload-fixity-work-item-expired-claim-reclaim-v1",
        "reclaimed_work_item_count": 0,
        "dead_lettered_work_item_count": 1,
        "skipped_active_lease_count": 0,
    }
    reclaim_fn = MagicMock(side_effect=[first_tick, second_tick])
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_artifact_storage_payload_fixity_work_item_reclaim_daemon(
        worker_id=" payload-fixity-work-item-reclaim-worker-a ",
        tick_interval_seconds=0.5,
        limit=25,
        retry_delay_seconds=60,
        max_ticks=2,
        reclaim_fn=reclaim_fn,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert reclaim_fn.call_count == 2
    for session in sessions:
        reclaim_fn.assert_any_call(
            session,
            worker_id="payload-fixity-work-item-reclaim-worker-a",
            limit=25,
            retry_delay_seconds=60,
        )
        session.commit.assert_called_once_with()
        session.rollback.assert_not_called()
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.5)
    assert result["profile"] == "artifact-storage-payload-fixity-work-item-reclaim-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id"] == "payload-fixity-work-item-reclaim-worker-a"
    assert result["tick_count"] == 2
    assert result["reclaimed_work_item_count_total"] == 2
    assert result["dead_lettered_work_item_count_total"] == 1
    assert result["skipped_active_lease_count_total"] == 1
    assert result["tick_result_counts"] == {"reclaimed": 1, "dead_lettered": 1}
    assert result["execution_policy"]["expired_claim_reclaim"] is True
    assert result["execution_policy"]["payload_bytes_read"] is False
    assert "single_process_artifact_storage_payload_fixity_work_item_reclaim_daemon" in result["limitations"]
    assert "bounded_expired_claim_reclaim" in result["limitations"]
    assert "not_claim_renewal" in result["limitations"]


def test_run_artifact_storage_payload_fixity_work_item_reclaim_daemon_rolls_back_failed_tick() -> None:
    reclaim_fn = MagicMock(side_effect=RuntimeError("reclaim failed"))
    session = MagicMock()
    session_factory = MagicMock(return_value=session)

    try:
        run_artifact_storage_payload_fixity_work_item_reclaim_daemon(
            worker_id="payload-fixity-work-item-reclaim-worker-a",
            tick_interval_seconds=0.5,
            max_ticks=1,
            reclaim_fn=reclaim_fn,
            session_factory=session_factory,
            sleep_fn=MagicMock(),
        )
    except RuntimeError as exc:
        assert str(exc) == "reclaim failed"
    else:
        raise AssertionError("expected RuntimeError")

    reclaim_fn.assert_called_once_with(
        session,
        worker_id="payload-fixity-work-item-reclaim-worker-a",
        limit=100,
        retry_delay_seconds=0,
    )
    session.commit.assert_not_called()
    session.rollback.assert_called_once_with()
    session.close.assert_called_once_with()


def test_main_artifact_storage_payload_fixity_work_item_reclaim_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "artifact-storage-payload-fixity-work-item-reclaim-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "artifact-storage-payload-fixity-work-item-reclaim-daemon",
            "--worker-id",
            "payload-fixity-work-item-reclaim-worker-a",
            "--tick-interval-seconds",
            "0.5",
            "--limit",
            "25",
            "--retry-delay-seconds",
            "60",
            "--max-ticks",
            "1",
        ],
    ), patch("webarchiver.main.run_artifact_storage_payload_fixity_work_item_reclaim_daemon", return_value=payload) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="payload-fixity-work-item-reclaim-worker-a",
        tick_interval_seconds=0.5,
        limit=25,
        retry_delay_seconds=60,
        max_ticks=1,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_artifact_storage_payload_fixity_work_item_renew_prints_summary(capsys) -> None:
    session = MagicMock()
    session_factory = MagicMock(return_value=session)
    payload = {
        "profile": "artifact-storage-payload-fixity-work-item-claim-renewal-v1",
        "renewal_result": "renewed",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "artifact-storage-payload-fixity-work-item-renew",
            "--work-item-id",
            "11",
            "--worker-id",
            "payload-fixity-work-item-worker-a",
            "--claim-token",
            "claim-token-1",
            "--visibility-timeout-seconds",
            "600",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.renew_artifact_storage_payload_fixity_work_item_claim",
        return_value=payload,
    ) as renew:
        main()

    session_factory.assert_called_once_with()
    renew.assert_called_once_with(
        session,
        work_item_id=11,
        worker_id="payload-fixity-work-item-worker-a",
        claim_token="claim-token-1",
        visibility_timeout_seconds=600,
    )
    session.commit.assert_called_once_with()
    session.rollback.assert_not_called()
    session.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == payload


def test_main_artifact_storage_payload_fixity_work_item_heartbeat_prints_summary(capsys) -> None:
    session = MagicMock()
    session_factory = MagicMock(return_value=session)
    payload = {
        "profile": "artifact-storage-payload-fixity-work-item-heartbeat-v1",
        "heartbeat_result": "recorded",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "artifact-storage-payload-fixity-work-item-heartbeat",
            "--work-item-id",
            "11",
            "--worker-id",
            "payload-fixity-work-item-worker-a",
            "--claim-token",
            "claim-token-1",
            "--worker-stage",
            "reading_payload",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.heartbeat_artifact_storage_payload_fixity_work_item",
        return_value=payload,
    ) as heartbeat:
        main()

    session_factory.assert_called_once_with()
    heartbeat.assert_called_once_with(
        session,
        work_item_id=11,
        worker_id="payload-fixity-work-item-worker-a",
        claim_token="claim-token-1",
        worker_stage="reading_payload",
    )
    session.commit.assert_called_once_with()
    session.rollback.assert_not_called()
    session.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == payload


def test_main_artifact_storage_payload_fixity_work_item_liveness_profile_prints_summary(capsys) -> None:
    session = MagicMock()
    session_factory = MagicMock(return_value=session)
    payload = {
        "profile": "artifact-storage-payload-fixity-work-item-liveness-profile-v1",
        "claimed_work_item_scan_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "artifact-storage-payload-fixity-work-item-liveness-profile",
            "--heartbeat-stale-after-seconds",
            "180",
            "--limit",
            "25",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.artifact_storage_payload_fixity_work_item_liveness_profile",
        return_value=payload,
    ) as liveness:
        main()

    session_factory.assert_called_once_with()
    liveness.assert_called_once_with(
        session,
        heartbeat_stale_after_seconds=180,
        limit=25,
    )
    session.commit.assert_not_called()
    session.rollback.assert_not_called()
    session.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == payload


def test_main_artifact_storage_inventory_manifest_profile_prints_summary(capsys) -> None:
    session = MagicMock()
    session_factory = MagicMock(return_value=session)
    payload = {
        "profile": "s3-inventory-inspired-artifact-storage-inventory-manifest-profile-v1",
        "inventory_object_count": 2,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "artifact-storage-inventory-manifest-profile",
            "--manifest-key",
            "inventory/daily.jsonl",
            "--manifest-format",
            "jsonl",
            "--prefix",
            "get-artifacts/",
            "--limit",
            "25",
            "--max-manifest-bytes",
            "4096",
            "--max-inventory-rows",
            "500",
            "--complete-manifest",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.artifact_storage_inventory_manifest_profile",
        return_value=payload,
    ) as profile:
        main()

    session_factory.assert_called_once_with()
    profile.assert_called_once_with(
        session,
        manifest_key="inventory/daily.jsonl",
        manifest_format="jsonl",
        prefix="get-artifacts/",
        limit=25,
        max_manifest_bytes=4096,
        max_inventory_rows=500,
        complete_manifest=True,
    )
    session.commit.assert_not_called()
    session.rollback.assert_not_called()
    session.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == payload


def test_main_artifact_storage_inventory_manifest_record_prints_summary(capsys) -> None:
    session = MagicMock()
    session_factory = MagicMock(return_value=session)
    payload = {
        "profile": "s3-inventory-inspired-artifact-storage-inventory-manifest-ledger-record-v1",
        "ingest_status": "recorded",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "artifact-storage-inventory-manifest-record",
            "--manifest-key",
            "inventory/daily.jsonl",
            "--manifest-format",
            "jsonl",
            "--prefix",
            "get-artifacts/",
            "--limit",
            "25",
            "--max-manifest-bytes",
            "4096",
            "--max-inventory-rows",
            "500",
            "--worker-id",
            "inventory-worker-a",
            "--run-id",
            "inventory-run-1",
            "--complete-manifest",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.record_artifact_storage_inventory_manifest_run",
        return_value=payload,
    ) as record:
        main()

    session_factory.assert_called_once_with()
    record.assert_called_once_with(
        session,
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
    session.commit.assert_not_called()
    session.rollback.assert_not_called()
    session.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == payload


def test_main_artifact_storage_inventory_manifest_ledger_reconciliation_profile_prints_summary(capsys) -> None:
    session = MagicMock()
    session_factory = MagicMock(return_value=session)
    payload = {
        "profile": "s3-inventory-inspired-artifact-storage-inventory-manifest-ledger-reconciliation-profile-v1",
        "run_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "artifact-storage-inventory-manifest-ledger-reconciliation-profile",
            "--limit",
            "25",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.artifact_storage_inventory_manifest_ledger_reconciliation_profile",
        return_value=payload,
    ) as profile:
        main()

    session_factory.assert_called_once_with()
    profile.assert_called_once_with(session, limit=25)
    session.commit.assert_not_called()
    session.rollback.assert_not_called()
    session.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == payload


def test_main_artifact_storage_missing_reference_repair_prints_summary(capsys) -> None:
    session = MagicMock()
    session_factory = MagicMock(return_value=session)
    payload = {
        "profile": "content-addressed-artifact-missing-reference-repair-executor-v1",
        "repaired_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "artifact-storage-missing-reference-repair",
            "--prefix",
            "get-artifacts/",
            "--limit",
            "25",
            "--apply",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.main.repair_missing_artifact_storage_references",
        return_value=payload,
    ) as repair:
        main()

    session_factory.assert_called_once_with()
    repair.assert_called_once_with(
        session,
        prefix="get-artifacts/",
        limit=25,
        apply_repairs=True,
    )
    session.commit.assert_called_once_with()
    session.rollback.assert_not_called()
    session.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == payload


def test_main_artifact_storage_payload_fixity_verifier_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "artifact-storage-payload-fixity-verifier-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "artifact-storage-payload-fixity-verifier-daemon",
            "--worker-id",
            "payload-fixity-verifier-worker-a",
            "--tick-interval-seconds",
            "0.5",
            "--daily-sample-rate",
            "0.25",
            "--rolling-rescan-interval-days",
            "30",
            "--sample-day",
            "2026-05-24",
            "--sample-seed",
            "verifier-seed",
            "--digest-prefix-length",
            "24",
            "--limit",
            "10",
            "--max-payload-bytes",
            "2048",
            "--max-ticks",
            "1",
        ],
    ), patch("webarchiver.main.run_artifact_storage_payload_fixity_verifier_daemon", return_value=payload) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="payload-fixity-verifier-worker-a",
        tick_interval_seconds=0.5,
        daily_sample_rate=0.25,
        rolling_rescan_interval_days=30,
        sample_day="2026-05-24",
        sample_seed="verifier-seed",
        digest_prefix_length=24,
        limit=10,
        max_payload_bytes=2048,
        max_ticks=1,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_run_artifact_storage_deletion_plan_page_daemon_pages_until_max_ticks() -> None:
    deletion_plan_page = MagicMock(
        side_effect=[
            {
                "profile": "content-addressed-artifact-deletion-plan-page-v1",
                "candidate_delete_count": 2,
                "orphan_count": 3,
                "stored_count": 250,
                "next_cursor": "cursor-2",
            },
            {
                "profile": "content-addressed-artifact-deletion-plan-page-v1",
                "candidate_delete_count": 0,
                "orphan_count": 0,
                "stored_count": 125,
                "next_cursor": None,
            },
        ]
    )
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_artifact_storage_deletion_plan_page_daemon(
        worker_id=" deletion-plan-page-worker-a ",
        prefix=" get-artifacts/ ",
        limit=250,
        cursor=" cursor-1 ",
        min_age_seconds=86_400,
        tick_interval_seconds=0.5,
        max_ticks=2,
        deletion_plan_page_fn=deletion_plan_page,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert deletion_plan_page.call_count == 2
    deletion_plan_page.assert_any_call(
        sessions[0],
        prefix="get-artifacts/",
        limit=250,
        cursor="cursor-1",
        min_age_seconds=86_400,
    )
    deletion_plan_page.assert_any_call(
        sessions[1],
        prefix="get-artifacts/",
        limit=250,
        cursor="cursor-2",
        min_age_seconds=86_400,
    )
    for session in sessions:
        session.commit.assert_called_once_with()
        session.rollback.assert_not_called()
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.5)
    assert result["profile"] == "artifact-storage-deletion-plan-page-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id"] == "deletion-plan-page-worker-a"
    assert result["prefix"] == "get-artifacts/"
    assert result["limit"] == 250
    assert result["initial_cursor"] == "cursor-1"
    assert result["next_cursor"] is None
    assert result["minimum_age_seconds"] == 86_400
    assert result["tick_count"] == 2
    assert result["candidate_delete_count_total"] == 2
    assert result["orphan_count_total"] == 3
    assert result["stored_count_total"] == 375
    assert result["tick_result_counts"] == {"candidate_delete_page": 1, "no_candidate_page": 1}
    assert result["execution_policy"]["dry_run_only"] is True
    assert result["execution_policy"]["delete_execution"] is False
    assert result["execution_policy"]["approval_write"] is False
    assert result["execution_policy"]["cursor_persisted"] is False
    assert "single_process_artifact_storage_deletion_plan_page_daemon" in result["limitations"]
    assert "dry_run_page_plan_only" in result["limitations"]
    assert "cursor_not_persisted" in result["limitations"]
    assert "not_delete_execution" in result["limitations"]
    assert "not_deletion_approval_writer" in result["limitations"]
    assert "not_cross_page_consistent_snapshot" in result["limitations"]
    assert "not_storage_inventory_manifest_reader" in result["limitations"]


def test_run_artifact_storage_deletion_plan_page_daemon_rolls_back_failed_tick() -> None:
    deletion_plan_page = MagicMock(side_effect=RuntimeError("page plan failed"))
    session = MagicMock()
    session_factory = MagicMock(return_value=session)

    try:
        run_artifact_storage_deletion_plan_page_daemon(
            worker_id="deletion-plan-page-worker-a",
            prefix="get-artifacts/",
            limit=250,
            cursor="cursor-1",
            min_age_seconds=86_400,
            tick_interval_seconds=0.5,
            max_ticks=1,
            deletion_plan_page_fn=deletion_plan_page,
            session_factory=session_factory,
            sleep_fn=MagicMock(),
        )
    except RuntimeError as exc:
        assert str(exc) == "page plan failed"
    else:
        raise AssertionError("expected RuntimeError")

    deletion_plan_page.assert_called_once_with(
        session,
        prefix="get-artifacts/",
        limit=250,
        cursor="cursor-1",
        min_age_seconds=86_400,
    )
    session.commit.assert_not_called()
    session.rollback.assert_called_once_with()
    session.close.assert_called_once_with()


def test_main_artifact_storage_deletion_plan_page_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "artifact-storage-deletion-plan-page-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "artifact-storage-deletion-plan-page-daemon",
            "--worker-id",
            "deletion-plan-page-worker-a",
            "--prefix",
            "get-artifacts/",
            "--limit",
            "250",
            "--cursor",
            "cursor-1",
            "--min-age-seconds",
            "86400",
            "--tick-interval-seconds",
            "0.5",
            "--max-ticks",
            "1",
        ],
    ), patch("webarchiver.main.run_artifact_storage_deletion_plan_page_daemon", return_value=payload) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="deletion-plan-page-worker-a",
        prefix="get-artifacts/",
        limit=250,
        cursor="cursor-1",
        min_age_seconds=86_400,
        tick_interval_seconds=0.5,
        max_ticks=1,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_run_artifact_storage_missing_reference_daemon_profiles_until_max_ticks() -> None:
    missing_reference_profile = MagicMock(
        side_effect=[
            {
                "profile": "s3-inventory-ozone-inspired-artifact-missing-reference-profile-v1",
                "missing_reference_count": 3,
                "missing_storage_key_count": 2,
                "active_reference_count": 5,
                "stored_key_count": 100,
            },
            {
                "profile": "s3-inventory-ozone-inspired-artifact-missing-reference-profile-v1",
                "missing_reference_count": 0,
                "missing_storage_key_count": 0,
                "active_reference_count": 4,
                "stored_key_count": 100,
            },
        ]
    )
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_artifact_storage_missing_reference_daemon(
        worker_id=" missing-reference-worker-a ",
        prefix=" get-artifacts/ ",
        limit=25,
        tick_interval_seconds=0.5,
        max_ticks=2,
        missing_reference_profile_fn=missing_reference_profile,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert missing_reference_profile.call_count == 2
    for session in sessions:
        missing_reference_profile.assert_any_call(session, prefix="get-artifacts/", limit=25)
        session.commit.assert_called_once_with()
        session.rollback.assert_not_called()
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.5)
    assert result["profile"] == "artifact-storage-missing-reference-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id"] == "missing-reference-worker-a"
    assert result["prefix"] == "get-artifacts/"
    assert result["limit"] == 25
    assert result["tick_count"] == 2
    assert result["missing_reference_count_total"] == 3
    assert result["missing_storage_key_count_total"] == 2
    assert result["active_reference_count_total"] == 9
    assert result["stored_key_count_total"] == 200
    assert result["tick_result_counts"] == {"missing_references_found": 1, "no_missing_references": 1}
    assert result["execution_policy"]["metadata_only"] is True
    assert result["execution_policy"]["payload_bytes_read"] is False
    assert result["execution_policy"]["storage_listing_read"] is True
    assert result["execution_policy"]["inventory_manifest_read"] is False
    assert result["execution_policy"]["delete_execution"] is False
    assert result["execution_policy"]["repair_execution"] is False
    assert "single_process_artifact_storage_missing_reference_daemon" in result["limitations"]
    assert "metadata_only_missing_reference_profile" in result["limitations"]
    assert "live_listing_required" in result["limitations"]
    assert "not_inventory_manifest_reader" in result["limitations"]
    assert "not_cross_page_consistent_snapshot" in result["limitations"]
    assert "payload_bytes_not_read" in result["limitations"]
    assert "not_repair_executor" in result["limitations"]
    assert "not_delete_execution" in result["limitations"]


def test_run_artifact_storage_missing_reference_daemon_rolls_back_failed_tick() -> None:
    missing_reference_profile = MagicMock(side_effect=RuntimeError("missing reference failed"))
    session = MagicMock()
    session_factory = MagicMock(return_value=session)

    try:
        run_artifact_storage_missing_reference_daemon(
            worker_id="missing-reference-worker-a",
            prefix="get-artifacts/",
            limit=25,
            tick_interval_seconds=0.5,
            max_ticks=1,
            missing_reference_profile_fn=missing_reference_profile,
            session_factory=session_factory,
            sleep_fn=MagicMock(),
        )
    except RuntimeError as exc:
        assert str(exc) == "missing reference failed"
    else:
        raise AssertionError("expected RuntimeError")

    missing_reference_profile.assert_called_once_with(session, prefix="get-artifacts/", limit=25)
    session.commit.assert_not_called()
    session.rollback.assert_called_once_with()
    session.close.assert_called_once_with()


def test_main_artifact_storage_missing_reference_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "artifact-storage-missing-reference-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "artifact-storage-missing-reference-daemon",
            "--worker-id",
            "missing-reference-worker-a",
            "--prefix",
            "get-artifacts/",
            "--limit",
            "25",
            "--tick-interval-seconds",
            "0.5",
            "--max-ticks",
            "1",
        ],
    ), patch("webarchiver.main.run_artifact_storage_missing_reference_daemon", return_value=payload) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="missing-reference-worker-a",
        prefix="get-artifacts/",
        limit=25,
        tick_interval_seconds=0.5,
        max_ticks=1,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_run_artifact_storage_object_lock_readiness_daemon_profiles_until_max_ticks() -> None:
    readiness_profile = MagicMock(
        side_effect=[
            {
                "profile": "s3-object-lock-inspired-artifact-retention-readiness-profile-v1",
                "reference_coverage": {
                    "active_reference_count": 4,
                    "distinct_storage_key_count": 3,
                },
                "readiness": {
                    "readiness_status": "backend_object_lock_available",
                    "backend_object_lock_status": "supported",
                },
            },
            {
                "profile": "s3-object-lock-inspired-artifact-retention-readiness-profile-v1",
                "reference_coverage": {
                    "active_reference_count": 2,
                    "distinct_storage_key_count": 2,
                },
                "readiness": {
                    "readiness_status": "application_gates_only",
                    "backend_object_lock_status": "unsupported",
                },
            },
        ]
    )
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_artifact_storage_object_lock_readiness_daemon(
        worker_id=" object-lock-readiness-worker-a ",
        limit=25,
        tick_interval_seconds=0.5,
        max_ticks=2,
        object_lock_readiness_profile_fn=readiness_profile,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert readiness_profile.call_count == 2
    for session in sessions:
        readiness_profile.assert_any_call(session, limit=25)
        session.commit.assert_called_once_with()
        session.rollback.assert_not_called()
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.5)
    assert result["profile"] == "artifact-storage-object-lock-readiness-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id"] == "object-lock-readiness-worker-a"
    assert result["limit"] == 25
    assert result["tick_count"] == 2
    assert result["active_reference_count_total"] == 6
    assert result["distinct_storage_key_count_total"] == 5
    assert result["readiness_status_counts"] == {
        "backend_object_lock_available": 1,
        "application_gates_only": 1,
    }
    assert result["backend_object_lock_status_counts"] == {"supported": 1, "unsupported": 1}
    assert result["execution_policy"]["metadata_only"] is True
    assert result["execution_policy"]["payload_bytes_read"] is False
    assert result["execution_policy"]["storage_listing_read"] is False
    assert result["execution_policy"]["object_lock_configured"] is False
    assert result["execution_policy"]["object_lock_verified"] is False
    assert result["execution_policy"]["legal_hold_written"] is False
    assert result["execution_policy"]["retention_policy_enforced"] is False
    assert result["execution_policy"]["delete_execution"] is False
    assert "single_process_artifact_storage_object_lock_readiness_daemon" in result["limitations"]
    assert "metadata_only_retention_readiness_profile" in result["limitations"]
    assert "reference_coverage_counts_only" in result["limitations"]
    assert "not_object_lock_configuration" in result["limitations"]
    assert "not_object_lock_verification" in result["limitations"]
    assert "not_legal_hold_writer" in result["limitations"]
    assert "not_retention_policy_enforcement" in result["limitations"]
    assert "not_delete_execution" in result["limitations"]
    assert "not_storage_inventory_reader" in result["limitations"]
    assert "not_payload_fixity_verification" in result["limitations"]


def test_run_artifact_storage_object_lock_readiness_daemon_rolls_back_failed_tick() -> None:
    readiness_profile = MagicMock(side_effect=RuntimeError("object lock readiness failed"))
    session = MagicMock()
    session_factory = MagicMock(return_value=session)

    try:
        run_artifact_storage_object_lock_readiness_daemon(
            worker_id="object-lock-readiness-worker-a",
            limit=25,
            tick_interval_seconds=0.5,
            max_ticks=1,
            object_lock_readiness_profile_fn=readiness_profile,
            session_factory=session_factory,
            sleep_fn=MagicMock(),
        )
    except RuntimeError as exc:
        assert str(exc) == "object lock readiness failed"
    else:
        raise AssertionError("expected RuntimeError")

    readiness_profile.assert_called_once_with(session, limit=25)
    session.commit.assert_not_called()
    session.rollback.assert_called_once_with()
    session.close.assert_called_once_with()


def test_main_artifact_storage_object_lock_readiness_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "artifact-storage-object-lock-readiness-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "artifact-storage-object-lock-readiness-daemon",
            "--worker-id",
            "object-lock-readiness-worker-a",
            "--limit",
            "25",
            "--tick-interval-seconds",
            "0.5",
            "--max-ticks",
            "1",
        ],
    ), patch("webarchiver.main.run_artifact_storage_object_lock_readiness_daemon", return_value=payload) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="object-lock-readiness-worker-a",
        limit=25,
        tick_interval_seconds=0.5,
        max_ticks=1,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_frontier_expire_leases_runs_runner_and_closes_session(capsys) -> None:
    db = MagicMock()
    session_factory = MagicMock(return_value=db)
    archive_service = MagicMock()
    archive_service.frontier_runner.expire_stale_leases.return_value = [
        SimpleNamespace(
            id=12,
            url_id=4,
            url="https://example.com/page",
            lease_token="expired-token",
            status="expired",
            expires_at=datetime(2026, 5, 12, 9, 50, tzinfo=UTC),
            finished_at=datetime(2026, 5, 12, 10, 0, tzinfo=UTC),
            result_json={"status": "expired", "reason": "lease_expired"},
            created_at=datetime(2026, 5, 12, 9, 40, tzinfo=UTC),
        )
    ]

    with patch.object(sys, "argv", ["webarchiver", "frontier-expire-leases", "--limit", "25"]), patch(
        "webarchiver.main.SessionLocal",
        session_factory,
    ), patch("webarchiver.main.archive_service", archive_service):
        main()

    session_factory.assert_called_once_with()
    archive_service.frontier_runner.expire_stale_leases.assert_called_once_with(db, limit=25)
    db.close.assert_called_once_with()
    output = capsys.readouterr().out
    assert '"expired_count": 1' in output
    assert '"reason": "lease_expired"' in output


def test_run_background_maintenance_daemon_force_enables_service_and_stops() -> None:
    service = MagicMock()
    service.config = SimpleNamespace(enabled=False)
    service.status_snapshot.side_effect = [
        {"enabled": True, "ready_queue_sync": {"status": "active"}},
        {"enabled": True, "ready_queue_sync": {"status": "active", "tick_count": 1}},
    ]
    service.start = AsyncMock()
    service.stop = AsyncMock()

    async def sleep_fn(seconds: float) -> None:
        assert seconds == 0

    result = run_background_maintenance_daemon(
        max_run_seconds=0,
        force_enabled=True,
        service=service,
        sleep_fn=sleep_fn,
    )

    assert service.config.enabled is True
    service.start.assert_awaited_once_with()
    service.stop.assert_awaited_once_with()
    assert result["profile"] == "background-maintenance-daemon-run-v1"
    assert result["status"] == "stopped_after_max_run_seconds"
    assert result["force_enabled"] is True
    assert result["max_run_seconds"] == 0
    assert result["initial_background_maintenance"]["ready_queue_sync"]["status"] == "active"
    assert result["final_background_maintenance"]["ready_queue_sync"]["tick_count"] == 1
    assert "single_process_background_maintenance_daemon" in result["limitations"]
    assert "not_distributed_worker_cluster" in result["limitations"]


def test_run_background_maintenance_daemon_can_respect_disabled_config() -> None:
    service = MagicMock()
    service.config = SimpleNamespace(enabled=False)
    service.status_snapshot.return_value = {"enabled": False}
    service.start = AsyncMock()
    service.stop = AsyncMock()

    async def sleep_fn(seconds: float) -> None:
        assert seconds == 0

    result = run_background_maintenance_daemon(
        max_run_seconds=0,
        force_enabled=False,
        service=service,
        sleep_fn=sleep_fn,
    )

    assert service.config.enabled is False
    service.start.assert_awaited_once_with()
    service.stop.assert_awaited_once_with()
    assert result["force_enabled"] is False
    assert result["final_background_maintenance"]["enabled"] is False


def test_main_background_maintenance_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "background-maintenance-daemon-run-v1",
        "status": "stopped_after_max_run_seconds",
    }

    with patch.object(
        sys,
        "argv",
        ["webarchiver", "background-maintenance-daemon", "--max-run-seconds", "0"],
    ), patch("webarchiver.main.run_background_maintenance_daemon", return_value=payload) as daemon:
        main()

    daemon.assert_called_once_with(max_run_seconds=0.0, force_enabled=True)
    assert json.loads(capsys.readouterr().out) == payload


def test_run_frontier_worker_daemon_acquires_lease_and_ticks_until_max_ticks() -> None:
    runner = MagicMock()
    acquired_at = datetime(2026, 5, 23, 10, 0, tzinfo=UTC)
    runner.acquire_frontier_worker_lease.return_value = SimpleNamespace(
        id=7,
        worker_id="worker-a",
        shard_id=3,
        host_partition_id=9,
        lease_generation=4,
        status="active",
        acquired_at=acquired_at,
        renewed_at=acquired_at,
        expires_at=acquired_at,
        lease_duration_seconds=60,
        heartbeat_interval_seconds=15,
        transition_count=1,
        worker_set_hash="workers-hash",
        lease_json={"profile": "kubernetes-inspired-frontier-worker-lease-v1"},
        created_at=acquired_at,
        updated_at=acquired_at,
    )
    runner.frontier_worker_tick.side_effect = [
        {"status": "ran", "lease_token": "secret-token"},
        {"status": "no_claimable_ready_queue_item"},
    ]
    sessions = [MagicMock(), MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_frontier_worker_daemon(
        worker_id=" worker-a ",
        shard_id=3,
        crawl_job_id=30,
        tick_interval_seconds=0.5,
        lease_duration_seconds=60,
        heartbeat_interval_seconds=15,
        host_partition_id=9,
        worker_set_hash="workers-hash",
        max_ticks=2,
        runner=runner,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    runner.acquire_frontier_worker_lease.assert_called_once_with(
        sessions[0],
        worker_id="worker-a",
        shard_id=3,
        host_partition_id=9,
        worker_set_hash="workers-hash",
        lease_duration_seconds=60,
        heartbeat_interval_seconds=15,
    )
    assert runner.frontier_worker_tick.call_count == 2
    runner.frontier_worker_tick.assert_any_call(
        sessions[1],
        worker_id="worker-a",
        shard_id=3,
        worker_lease_generation=4,
        crawl_job_id=30,
    )
    runner.frontier_worker_tick.assert_any_call(
        sessions[2],
        worker_id="worker-a",
        shard_id=3,
        worker_lease_generation=4,
        crawl_job_id=30,
    )
    for session in sessions:
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.5)
    assert result["profile"] == "frontier-worker-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id"] == "worker-a"
    assert result["worker_lease_generation"] == 4
    assert result["tick_count"] == 2
    assert result["tick_status_counts"] == {"ran": 1, "no_claimable_ready_queue_item": 1}
    assert result["acquired_worker_lease"]["lease_generation"] == 4
    assert "single_process_worker_daemon" in result["limitations"]
    assert "not_distributed_worker_cluster" in result["limitations"]


def test_run_frontier_worker_daemon_can_reuse_existing_generation_without_acquire() -> None:
    runner = MagicMock()
    runner.frontier_worker_tick.return_value = {"status": "no_claimable_ready_queue_item"}
    session = MagicMock()
    session_factory = MagicMock(return_value=session)

    result = run_frontier_worker_daemon(
        worker_id="worker-a",
        shard_id=3,
        worker_lease_generation=5,
        max_ticks=1,
        runner=runner,
        session_factory=session_factory,
        sleep_fn=MagicMock(),
    )

    runner.acquire_frontier_worker_lease.assert_not_called()
    runner.frontier_worker_tick.assert_called_once_with(
        session,
        worker_id="worker-a",
        shard_id=3,
        worker_lease_generation=5,
        crawl_job_id=None,
    )
    assert result["worker_lease_generation"] == 5
    assert result["acquired_worker_lease"] is None


def test_main_frontier_worker_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "frontier-worker-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "frontier-worker-daemon",
            "--worker-id",
            "worker-a",
            "--shard-id",
            "3",
            "--max-ticks",
            "1",
        ],
    ), patch("webarchiver.main.run_frontier_worker_daemon", return_value=payload) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="worker-a",
        shard_id=3,
        crawl_job_id=None,
        tick_interval_seconds=1.0,
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        worker_lease_generation=None,
        host_partition_id=None,
        worker_set_hash=None,
        max_ticks=1,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_run_generated_site_crawler_schedule_worker_daemon_ticks_until_max_ticks() -> None:
    service = MagicMock()
    service.schedule_worker_tick.side_effect = [
        {
            "profile": "generated-site-crawler-schedule-worker-tick-v1",
            "tick_result": "claimed",
            "plan_status": "ready",
            "claim_token": "secret-claim-token",
        },
        {
            "profile": "generated-site-crawler-schedule-worker-tick-v1",
            "tick_result": "no_pending_site_crawler_schedule_request",
            "plan_status": "idle",
        },
    ]
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_generated_site_crawler_schedule_worker_daemon(
        worker_id=" site-worker-a ",
        tick_interval_seconds=0.25,
        visibility_timeout_seconds=120,
        max_ticks=2,
        service=service,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert service.schedule_worker_tick.call_count == 2
    service.schedule_worker_tick.assert_any_call(
        sessions[0],
        worker_id="site-worker-a",
        visibility_timeout_seconds=120,
    )
    service.schedule_worker_tick.assert_any_call(
        sessions[1],
        worker_id="site-worker-a",
        visibility_timeout_seconds=120,
    )
    for session in sessions:
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.25)
    assert result["profile"] == "generated-site-crawler-schedule-worker-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id"] == "site-worker-a"
    assert result["tick_count"] == 2
    assert result["tick_result_counts"] == {
        "claimed": 1,
        "no_pending_site_crawler_schedule_request": 1,
    }
    assert result["plan_status_counts"] == {"ready": 1, "idle": 1}
    assert result["execution_policy"]["launch_crawler"] is False
    assert "single_process_generated_site_crawler_schedule_worker_daemon" in result["limitations"]
    assert "not_crawler_execution" in result["limitations"]
    assert "secret-claim-token" not in str(result)


def test_run_generated_site_crawler_selector_drift_repair_planner_daemon_completes_plan_only() -> None:
    claim_service = MagicMock()
    repair_service = MagicMock()
    claim_service.claim_next_generated_crawler_automation_request.side_effect = [
        {
            "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-v1",
            "claim_next_result": "claimed",
            "request_id": 801,
            "worker_id": "repair-worker-a",
            "automation_kind_filter": "repair",
            "automation_status_filter": "selector_drift_repair_candidate",
            "claim_token": "secret-repair-claim-token",
        },
        {
            "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-v1",
            "claim_next_result": "no_pending_request",
            "request_id": None,
            "automation_kind_filter": "repair",
            "automation_status_filter": "selector_drift_repair_candidate",
            "claim_token": None,
        },
    ]
    repair_service.process_claimed_selector_drift_repair_request.return_value = {
        "profile": "generated-site-crawler-selector-drift-repair-request-process-claimed-v1",
        "process_result": "completed_plan_only",
        "request_id": 801,
        "repair_plan": {"profile": "generated-site-crawler-selector-drift-repair-plan-v1"},
    }
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_generated_site_crawler_selector_drift_repair_planner_daemon(
        worker_id=" repair-worker-a ",
        tick_interval_seconds=0.25,
        visibility_timeout_seconds=120,
        max_ticks=2,
        claim_service=claim_service,
        repair_service=repair_service,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert claim_service.claim_next_generated_crawler_automation_request.call_count == 2
    claim_service.claim_next_generated_crawler_automation_request.assert_any_call(
        sessions[0],
        worker_id="repair-worker-a",
        automation_kind="repair",
        automation_status="selector_drift_repair_candidate",
        visibility_timeout_seconds=120,
    )
    repair_service.process_claimed_selector_drift_repair_request.assert_called_once_with(
        sessions[0],
        request_id=801,
        worker_id="repair-worker-a",
        claim_token="secret-repair-claim-token",
    )
    for session in sessions:
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.25)
    assert result["profile"] == "generated-site-crawler-selector-drift-repair-planner-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["tick_count"] == 2
    assert result["claim_result_counts"] == {"claimed": 1, "no_pending_request": 1}
    assert result["process_result_counts"] == {"completed_plan_only": 1}
    assert result["completed_plan_count_total"] == 1
    assert result["execution_policy"]["automation_status_filter"] == "selector_drift_repair_candidate"
    assert result["execution_policy"]["plan_only"] is True
    assert "secret-repair-claim-token" not in str(result)


def test_run_generated_prompt_model_offline_replay_worker_daemon_ticks_without_claim_token() -> None:
    service = MagicMock()
    service.prompt_model_offline_replay_worker_tick.side_effect = [
        {
            "profile": "temporal-sqs-inspired-generated-prompt-model-offline-replay-worker-tick-v1",
            "worker_tick_result": "metadata_replay_passed",
            "claim_result": {"claim_next_result": "claimed", "claim_token_hash_prefix": "abc123"},
            "process_result": {
                "process_result": "metadata_replay_passed",
                "execution_policy": {"result_ledger_write": True},
                "completion_record": {"completion_result": "completed"},
            },
            "claim_token_returned": False,
        },
        {
            "profile": "temporal-sqs-inspired-generated-prompt-model-offline-replay-worker-tick-v1",
            "worker_tick_result": "no_pending_work_item",
            "claim_result": {"claim_next_result": "no_pending_work_item"},
            "process_result": None,
            "claim_token_returned": False,
        },
    ]
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_generated_prompt_model_offline_replay_worker_daemon(
        worker_id=" offline-worker-a ",
        tick_interval_seconds=0.25,
        visibility_timeout_seconds=120,
        min_pass_rate=0.9,
        complete=True,
        max_ticks=2,
        service=service,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert service.prompt_model_offline_replay_worker_tick.call_count == 2
    service.prompt_model_offline_replay_worker_tick.assert_any_call(
        sessions[0],
        worker_id="offline-worker-a",
        visibility_timeout_seconds=120,
        complete=True,
        min_pass_rate=0.9,
    )
    service.prompt_model_offline_replay_worker_tick.assert_any_call(
        sessions[1],
        worker_id="offline-worker-a",
        visibility_timeout_seconds=120,
        complete=True,
        min_pass_rate=0.9,
    )
    for session in sessions:
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.25)
    assert result["profile"] == "generated-prompt-model-offline-replay-worker-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id_hash_prefix"]
    assert "worker_id" not in result
    assert result["tick_count"] == 2
    assert result["claimed_work_item_count_total"] == 1
    assert result["processed_work_item_count_total"] == 1
    assert result["result_ledger_write_count_total"] == 1
    assert result["completed_work_item_count_total"] == 1
    assert result["idle_tick_count_total"] == 1
    assert result["tick_result_counts"] == {
        "metadata_replay_passed": 1,
        "no_pending_work_item": 1,
    }
    assert result["execution_policy"]["raw_claim_token_returned"] is False
    assert "single_process_generated_prompt_model_offline_replay_worker_daemon" in result["limitations"]
    assert "not_true_holdout_replay_executor" in result["limitations"]
    assert "claim-token" not in str(result)


def test_run_generated_learning_snapshot_export_worker_daemon_ticks_without_claim_token() -> None:
    service = MagicMock()
    service.learning_snapshot_export_worker_tick.side_effect = [
        {
            "profile": "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-worker-tick-v1",
            "worker_tick_result": "metadata_export_completed",
            "claim_result": {"claim_next_result": "claimed", "claim_token_hash_prefix": "abc123"},
            "process_result": {
                "process_result": "metadata_export_completed",
                "result_record": {"record_result": "recorded"},
                "completion_record": {"completion_result": "completed"},
            },
            "claim_token_returned": False,
        },
        {
            "profile": "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-worker-tick-v1",
            "worker_tick_result": "no_pending_work_item",
            "claim_result": {"claim_next_result": "no_pending_work_item"},
            "process_result": None,
            "claim_token_returned": False,
        },
    ]
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_generated_learning_snapshot_export_worker_daemon(
        worker_id=" snapshot-worker-a ",
        tick_interval_seconds=0.25,
        visibility_timeout_seconds=120,
        complete=True,
        max_ticks=2,
        service=service,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert service.learning_snapshot_export_worker_tick.call_count == 2
    service.learning_snapshot_export_worker_tick.assert_any_call(
        sessions[0],
        worker_id="snapshot-worker-a",
        visibility_timeout_seconds=120,
        complete=True,
    )
    service.learning_snapshot_export_worker_tick.assert_any_call(
        sessions[1],
        worker_id="snapshot-worker-a",
        visibility_timeout_seconds=120,
        complete=True,
    )
    for session in sessions:
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.25)
    assert result["profile"] == "generated-learning-snapshot-export-worker-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id_hash_prefix"]
    assert "worker_id" not in result
    assert result["tick_count"] == 2
    assert result["claimed_work_item_count_total"] == 1
    assert result["processed_work_item_count_total"] == 1
    assert result["result_ledger_write_count_total"] == 1
    assert result["completed_work_item_count_total"] == 1
    assert result["idle_tick_count_total"] == 1
    assert result["tick_result_counts"] == {
        "metadata_export_completed": 1,
        "no_pending_work_item": 1,
    }
    assert result["execution_policy"]["raw_claim_token_returned"] is False
    assert "single_process_generated_learning_snapshot_export_worker_daemon" in result["limitations"]
    assert "not_snapshot_writer" in result["limitations"]
    assert "claim-token" not in str(result)


def test_run_generated_site_crawler_payload_quality_alert_notification_worker_daemon_ticks_without_raw_token() -> None:
    service = MagicMock()
    service.payload_quality_alert_notification_worker_tick.side_effect = [
        {
            "profile": "generated-site-crawler-payload-quality-alert-notification-worker-tick-v1",
            "worker_tick_result": "dry_run_retry_scheduled",
            "delivery_result": "retry_scheduled",
            "notification_claim": {
                "claim_next_result": "claimed",
                "claim_token": "claim-token-secret",
                "claim_token_hash_prefix": "abc123",
            },
        },
        {
            "profile": "generated-site-crawler-payload-quality-alert-notification-worker-tick-v1",
            "worker_tick_result": "no_pending_notification",
            "delivery_result": "idle",
            "notification_claim": {"claim_next_result": "no_pending_notification"},
        },
    ]
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_generated_site_crawler_payload_quality_alert_notification_worker_daemon(
        worker_id=" payload-quality-notifier-a ",
        target_key="primary-alert-target",
        tick_interval_seconds=0.25,
        visibility_timeout_seconds=120,
        retry_delay_seconds=45,
        max_notifications_per_tick=1,
        max_ticks=2,
        service=service,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert service.payload_quality_alert_notification_worker_tick.call_count == 2
    service.payload_quality_alert_notification_worker_tick.assert_any_call(
        sessions[0],
        worker_id="payload-quality-notifier-a",
        target_key="primary-alert-target",
        visibility_timeout_seconds=120,
        retry_delay_seconds=45,
        dry_run=True,
    )
    service.payload_quality_alert_notification_worker_tick.assert_any_call(
        sessions[1],
        worker_id="payload-quality-notifier-a",
        target_key="primary-alert-target",
        visibility_timeout_seconds=120,
        retry_delay_seconds=45,
        dry_run=True,
    )
    for session in sessions:
        session.commit.assert_called_once_with()
        session.rollback.assert_not_called()
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.25)
    assert result["profile"] == "generated-site-crawler-payload-quality-alert-notification-worker-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id_hash_prefix"]
    assert "worker_id" not in result
    assert result["tick_count"] == 2
    assert result["notification_worker_call_count_total"] == 2
    assert result["retry_scheduled_notification_count_total"] == 1
    assert result["idle_tick_count_total"] == 1
    assert result["tick_result_counts"] == {
        "dry_run_retry_scheduled": 1,
        "no_pending_notification": 1,
    }
    assert result["execution_policy"]["notification_delivery_performed"] is False
    assert result["execution_policy"]["raw_worker_identity_returned"] is False
    assert "single_process_generated_site_crawler_payload_quality_alert_notification_worker_daemon" in result["limitations"]
    assert "claim-token-secret" not in str(result)


def test_run_frontier_ready_queue_lag_notification_worker_daemon_ticks_without_raw_token() -> None:
    runner = MagicMock()
    runner.frontier_ready_queue_lag_notification_worker_tick.side_effect = [
        {
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-worker-tick-v1",
            "worker_tick_result": "dry_run_retry_scheduled",
            "delivery_result": "retry_scheduled",
            "notification_claim": {
                "claim_next_result": "claimed",
                "claim_token": "claim-token-secret",
                "claim_token_hash_prefix": "abc123",
            },
        },
        {
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-worker-tick-v1",
            "worker_tick_result": "no_pending_notification",
            "delivery_result": "idle",
            "notification_claim": {"claim_next_result": "no_pending_notification"},
        },
    ]
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_frontier_ready_queue_lag_notification_worker_daemon(
        worker_id=" frontier-lag-notifier-a ",
        target_key="ops-primary",
        tick_interval_seconds=0.25,
        visibility_timeout_seconds=120,
        retry_delay_seconds=45,
        max_notifications_per_tick=1,
        max_ticks=2,
        runner=runner,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert runner.frontier_ready_queue_lag_notification_worker_tick.call_count == 2
    runner.frontier_ready_queue_lag_notification_worker_tick.assert_any_call(
        sessions[0],
        worker_id="frontier-lag-notifier-a",
        target_key="ops-primary",
        visibility_timeout_seconds=120,
        retry_delay_seconds=45,
        dry_run=True,
    )
    runner.frontier_ready_queue_lag_notification_worker_tick.assert_any_call(
        sessions[1],
        worker_id="frontier-lag-notifier-a",
        target_key="ops-primary",
        visibility_timeout_seconds=120,
        retry_delay_seconds=45,
        dry_run=True,
    )
    for session in sessions:
        session.commit.assert_called_once_with()
        session.rollback.assert_not_called()
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.25)
    assert result["profile"] == "nats-jetstream-inspired-frontier-ready-queue-lag-notification-worker-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id_hash_prefix"]
    assert "worker_id" not in result
    assert result["tick_count"] == 2
    assert result["notification_worker_call_count_total"] == 2
    assert result["retry_scheduled_notification_count_total"] == 1
    assert result["idle_tick_count_total"] == 1
    assert result["tick_result_counts"] == {
        "dry_run_retry_scheduled": 1,
        "no_pending_notification": 1,
    }
    assert result["execution_policy"]["notification_delivery_performed"] is False
    assert result["execution_policy"]["raw_worker_identity_returned"] is False
    assert "single_process_frontier_ready_queue_lag_notification_worker_daemon" in result["limitations"]
    assert "claim-token-secret" not in str(result)


def test_run_frontier_worker_lease_liveness_notification_worker_daemon_ticks_without_raw_identity_or_token() -> None:
    runner = MagicMock()
    runner.frontier_worker_lease_liveness_notification_worker_tick.side_effect = [
        {
            "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-worker-tick-v1",
            "worker_tick_result": "dry_run_retry_scheduled",
            "delivery_result": "retry_scheduled",
            "notification_claim": {
                "claim_next_result": "claimed",
                "claim_token": "claim-token-secret",
                "payload": {"worker_id": "raw-worker-should-not-return"},
            },
        },
        {
            "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-worker-tick-v1",
            "worker_tick_result": "no_pending_notification",
            "delivery_result": "idle",
            "notification_claim": {"claim_next_result": "no_pending_notification"},
        },
    ]
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_frontier_worker_lease_liveness_notification_worker_daemon(
        worker_id=" frontier-liveness-notifier-a ",
        target_key="ops-primary",
        tick_interval_seconds=0.25,
        visibility_timeout_seconds=120,
        retry_delay_seconds=45,
        max_notifications_per_tick=1,
        max_ticks=2,
        runner=runner,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert runner.frontier_worker_lease_liveness_notification_worker_tick.call_count == 2
    runner.frontier_worker_lease_liveness_notification_worker_tick.assert_any_call(
        sessions[0],
        worker_id="frontier-liveness-notifier-a",
        target_key="ops-primary",
        visibility_timeout_seconds=120,
        retry_delay_seconds=45,
        dry_run=True,
    )
    runner.frontier_worker_lease_liveness_notification_worker_tick.assert_any_call(
        sessions[1],
        worker_id="frontier-liveness-notifier-a",
        target_key="ops-primary",
        visibility_timeout_seconds=120,
        retry_delay_seconds=45,
        dry_run=True,
    )
    for session in sessions:
        session.commit.assert_called_once_with()
        session.rollback.assert_not_called()
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.25)
    assert result["profile"] == "kubernetes-inspired-frontier-worker-lease-liveness-notification-worker-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id_hash_prefix"]
    assert "worker_id" not in result
    assert result["tick_count"] == 2
    assert result["notification_worker_call_count_total"] == 2
    assert result["retry_scheduled_notification_count_total"] == 1
    assert result["idle_tick_count_total"] == 1
    assert result["tick_result_counts"] == {
        "dry_run_retry_scheduled": 1,
        "no_pending_notification": 1,
    }
    assert result["execution_policy"]["notification_delivery_performed"] is False
    assert result["execution_policy"]["raw_worker_identity_returned"] is False
    assert "single_process_frontier_worker_lease_liveness_notification_worker_daemon" in result["limitations"]
    dumped = json.dumps(result, sort_keys=True)
    assert "claim-token-secret" not in dumped
    assert "raw-worker-should-not-return" not in dumped
    assert "frontier-liveness-notifier-a" not in dumped


def test_deliver_next_frontier_worker_lease_liveness_notification_sends_and_records_without_raw_url_or_identity() -> None:
    runner = MagicMock()
    runner.claim_next_frontier_worker_lease_liveness_notification.return_value = {
        "claim_next_result": "claimed",
        "claim_token": "claim-token-secret",
        "notification": {
            "notification_id": 883,
            "attempt_count": 0,
            "max_attempts": 3,
        },
        "payload": {
            "profile": "kubernetes-inspired-frontier-worker-lease-liveness-webhook-payload-v1",
            "alert_status": "critical",
        },
        "execution_policy": {"raw_claim_token_returned_once": True},
    }
    runner.record_frontier_worker_lease_liveness_notification_delivery_result.return_value = {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-delivery-record-v1",
        "delivery_result": "sent",
    }
    response = SimpleNamespace(status_code=202)
    client = MagicMock()
    client.__enter__.return_value = client
    client.__exit__.return_value = None
    client.post.return_value = response
    http_client_factory = MagicMock(return_value=client)
    db = MagicMock()

    result = deliver_next_frontier_worker_lease_liveness_notification(
        db,
        worker_id="frontier-liveness-notifier-a",
        webhook_url="https://alerts.example.test/frontier-worker-liveness",
        target_key="ops-primary",
        visibility_timeout_seconds=120,
        retry_delay_seconds=45,
        timeout_seconds=9,
        runner=runner,
        http_client_factory=http_client_factory,
    )

    runner.claim_next_frontier_worker_lease_liveness_notification.assert_called_once_with(
        db,
        worker_id="frontier-liveness-notifier-a",
        target_key="ops-primary",
        visibility_timeout_seconds=120,
        now=ANY,
    )
    http_client_factory.assert_called_once_with(timeout=9)
    client.post.assert_called_once()
    assert client.post.call_args.kwargs["json"]["profile"] == "kubernetes-inspired-frontier-worker-lease-liveness-webhook-payload-v1"
    assert client.post.call_args.kwargs["headers"]["User-Agent"] == "webarchiver-frontier-worker-lease-liveness-alert/1"
    runner.record_frontier_worker_lease_liveness_notification_delivery_result.assert_called_once_with(
        db,
        notification_id=883,
        delivery_result="sent",
        http_status=202,
        error_kind=None,
        retry_delay_seconds=45,
        worker_id="frontier-liveness-notifier-a",
        claim_token="claim-token-secret",
        now=ANY,
    )
    assert result["profile"] == "kubernetes-inspired-frontier-worker-lease-liveness-notification-delivery-worker-tick-v1"
    assert result["worker_tick_result"] == "sent"
    assert result["sent"] is True
    assert result["webhook_url_hash_prefix"]
    assert result["webhook_url_returned"] is False
    assert result["execution_policy"]["notification_delivery"] is True
    dumped = json.dumps(result, sort_keys=True)
    assert "https://alerts.example.test" not in dumped
    assert "claim-token-secret" not in dumped
    assert "frontier-liveness-notifier-a" not in dumped


def test_run_frontier_worker_lease_liveness_notification_worker_daemon_sends_when_explicit() -> None:
    runner = MagicMock()
    delivery_fn = MagicMock(
        side_effect=[
            {
                "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-delivery-worker-tick-v1",
                "worker_tick_result": "sent",
                "delivery_result": "sent",
                "webhook_url_hash_prefix": "abc123",
                "webhook_url_returned": False,
            },
            {
                "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-delivery-worker-tick-v1",
                "worker_tick_result": "no_pending_notification",
                "delivery_result": "idle",
            },
        ]
    )
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)

    result = run_frontier_worker_lease_liveness_notification_worker_daemon(
        worker_id="frontier-liveness-notifier-a",
        target_key="ops-primary",
        webhook_url="https://alerts.example.test/frontier-worker-liveness",
        dry_run=False,
        timeout_seconds=9,
        tick_interval_seconds=0.25,
        visibility_timeout_seconds=120,
        retry_delay_seconds=45,
        max_notifications_per_tick=1,
        max_ticks=2,
        runner=runner,
        delivery_fn=delivery_fn,
        session_factory=session_factory,
        sleep_fn=MagicMock(),
    )

    assert delivery_fn.call_count == 2
    delivery_fn.assert_any_call(
        sessions[0],
        worker_id="frontier-liveness-notifier-a",
        webhook_url="https://alerts.example.test/frontier-worker-liveness",
        target_key="ops-primary",
        visibility_timeout_seconds=120,
        retry_delay_seconds=45,
        timeout_seconds=9,
        allow_insecure_http=False,
        runner=runner,
        http_client_factory=ANY,
    )
    assert result["dry_run"] is False
    assert result["webhook_url_hash_prefix"]
    assert result["webhook_url_returned"] is False
    assert result["execution_policy"]["notification_delivery_performed"] is True
    assert result["tick_result_counts"] == {"no_pending_notification": 1, "sent": 1}
    dumped = json.dumps(result, sort_keys=True)
    assert "https://alerts.example.test" not in dumped
    assert "frontier-liveness-notifier-a" not in dumped


def test_run_frontier_worker_lease_liveness_notification_worker_daemon_reads_webhook_url_from_env_without_leaking_source(
    monkeypatch,
) -> None:
    monkeypatch.setenv("FRONTIER_LIVENESS_WEBHOOK_URL", "https://alerts.example.test/frontier-worker-liveness")
    runner = MagicMock()
    delivery_fn = MagicMock(
        return_value={
            "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-delivery-worker-tick-v1",
            "worker_tick_result": "sent",
            "delivery_result": "sent",
            "webhook_url_hash_prefix": "abc123",
            "webhook_url_returned": False,
        }
    )
    session = MagicMock()

    result = run_frontier_worker_lease_liveness_notification_worker_daemon(
        worker_id="frontier-liveness-notifier-a",
        target_key="ops-primary",
        webhook_url_env="FRONTIER_LIVENESS_WEBHOOK_URL",
        dry_run=False,
        max_ticks=1,
        runner=runner,
        delivery_fn=delivery_fn,
        session_factory=MagicMock(return_value=session),
        sleep_fn=MagicMock(),
    )

    delivery_fn.assert_called_once_with(
        session,
        worker_id="frontier-liveness-notifier-a",
        webhook_url="https://alerts.example.test/frontier-worker-liveness",
        target_key="ops-primary",
        visibility_timeout_seconds=300,
        retry_delay_seconds=300,
        timeout_seconds=5,
        allow_insecure_http=False,
        runner=runner,
        http_client_factory=ANY,
    )
    assert result["webhook_url_source"] == "environment"
    assert result["webhook_url_hash_prefix"]
    assert result["execution_policy"]["raw_webhook_url_source_returned"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert "https://alerts.example.test" not in dumped
    assert "FRONTIER_LIVENESS_WEBHOOK_URL" not in dumped
    assert "frontier-liveness-notifier-a" not in dumped


def test_frontier_worker_lease_liveness_notification_webhook_readiness_profile_hashes_env_url_without_raw_source(
    monkeypatch,
) -> None:
    monkeypatch.setenv("FRONTIER_LIVENESS_WEBHOOK_URL", "https://alerts.example.test/frontier-worker-liveness")

    result = frontier_worker_lease_liveness_notification_webhook_readiness_profile(
        webhook_url_env="FRONTIER_LIVENESS_WEBHOOK_URL",
        timeout_seconds=9,
    )

    assert result["profile"] == "kubernetes-inspired-frontier-worker-lease-liveness-notification-webhook-readiness-profile-v1"
    assert result["readiness_status"] == "ready"
    assert result["webhook_url_source"] == "environment"
    assert result["webhook_url_hash_prefix"]
    assert result["webhook_url_returned"] is False
    assert result["raw_webhook_url_source_returned"] is False
    assert result["required_sender_contract"]["command"] == "frontier-worker-lease-liveness-notification-worker-daemon --send"
    assert result["execution_policy"]["database_session_opened"] is False
    assert result["execution_policy"]["notification_delivery_performed"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert "https://alerts.example.test" not in dumped
    assert "FRONTIER_LIVENESS_WEBHOOK_URL" not in dumped


def test_frontier_worker_lease_liveness_notification_webhook_readiness_profile_blocks_missing_source() -> None:
    result = frontier_worker_lease_liveness_notification_webhook_readiness_profile()

    assert result["readiness_status"] == "blocked"
    assert result["blockers"] == ["webhook_url_source_missing"]


def test_deliver_next_frontier_ready_queue_lag_notification_sends_and_records_without_raw_url() -> None:
    runner = MagicMock()
    runner.claim_next_frontier_ready_queue_lag_notification.return_value = {
        "claim_next_result": "claimed",
        "claim_token": "claim-token-secret",
        "notification": {
            "notification_id": 882,
            "attempt_count": 0,
            "max_attempts": 3,
        },
        "payload": {
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-webhook-payload-v1",
            "alert_status": "critical",
        },
        "execution_policy": {"raw_claim_token_returned_once": True},
    }
    runner.record_frontier_ready_queue_lag_notification_delivery_result.return_value = {
        "record_result": "recorded",
        "delivery_result": "sent",
    }
    posted: dict[str, object] = {}

    class _Response:
        status_code = 204

    class _Client:
        def __init__(self, *, timeout: int) -> None:
            posted["timeout"] = timeout

        def __enter__(self) -> "_Client":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def post(self, url: str, *, json: dict[str, object], headers: dict[str, str]) -> _Response:
            posted["url"] = url
            posted["json"] = json
            posted["headers"] = headers
            return _Response()

    result = deliver_next_frontier_ready_queue_lag_notification(
        MagicMock(),
        worker_id=" frontier-lag-notifier-a ",
        webhook_url="https://alerts.example.test/frontier-lag",
        target_key="ops-primary",
        visibility_timeout_seconds=120,
        retry_delay_seconds=45,
        timeout_seconds=9,
        runner=runner,
        http_client_factory=_Client,
    )

    assert posted["url"] == "https://alerts.example.test/frontier-lag"
    assert posted["json"] == {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-webhook-payload-v1",
        "alert_status": "critical",
    }
    runner.claim_next_frontier_ready_queue_lag_notification.assert_called_once()
    runner.record_frontier_ready_queue_lag_notification_delivery_result.assert_called_once_with(
        ANY,
        notification_id=882,
        delivery_result="sent",
        http_status=204,
        error_kind=None,
        retry_delay_seconds=45,
        worker_id="frontier-lag-notifier-a",
        claim_token="claim-token-secret",
        now=ANY,
    )
    assert result["profile"] == "nats-jetstream-inspired-frontier-ready-queue-lag-notification-delivery-worker-tick-v1"
    assert result["worker_tick_result"] == "sent"
    assert result["sent"] is True
    assert result["webhook_url_hash_prefix"]
    assert result["webhook_url_returned"] is False
    assert result["execution_policy"]["notification_delivery"] is True
    assert "https://alerts.example.test/frontier-lag" not in str(result)
    assert "claim-token-secret" not in str(result)


def test_run_frontier_ready_queue_lag_notification_worker_daemon_sends_when_explicit() -> None:
    runner = MagicMock()
    delivery_fn = MagicMock(
        side_effect=[
            {
                "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-delivery-worker-tick-v1",
                "worker_tick_result": "sent",
                "delivery_result": "sent",
                "sent": True,
                "notification_claim": {
                    "claim_next_result": "claimed",
                    "claim_token": "claim-token-secret",
                },
            },
            {
                "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-delivery-worker-tick-v1",
                "worker_tick_result": "no_pending_notification",
                "delivery_result": "idle",
                "sent": False,
            },
        ]
    )
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_frontier_ready_queue_lag_notification_worker_daemon(
        worker_id="frontier-lag-notifier-a",
        target_key="ops-primary",
        webhook_url="https://alerts.example.test/frontier-lag",
        dry_run=False,
        timeout_seconds=9,
        tick_interval_seconds=0.25,
        visibility_timeout_seconds=120,
        retry_delay_seconds=45,
        max_notifications_per_tick=1,
        max_ticks=2,
        runner=runner,
        delivery_fn=delivery_fn,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert delivery_fn.call_count == 2
    delivery_fn.assert_any_call(
        sessions[0],
        worker_id="frontier-lag-notifier-a",
        webhook_url="https://alerts.example.test/frontier-lag",
        target_key="ops-primary",
        visibility_timeout_seconds=120,
        retry_delay_seconds=45,
        timeout_seconds=9,
        allow_insecure_http=False,
        runner=runner,
        http_client_factory=ANY,
    )
    assert result["dry_run"] is False
    assert result["sent_notification_count_total"] == 1
    assert result["idle_tick_count_total"] == 1
    assert result["webhook_url_hash_prefix"]
    assert result["webhook_url_returned"] is False
    assert result["execution_policy"]["notification_delivery_performed"] is True
    assert "explicit_send_required" in result["limitations"]
    assert "https://alerts.example.test/frontier-lag" not in str(result)
    assert "claim-token-secret" not in str(result)


def test_run_frontier_ready_queue_lag_notification_worker_daemon_reads_webhook_from_env() -> None:
    runner = MagicMock()
    delivery_fn = MagicMock(
        return_value={
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-delivery-worker-tick-v1",
            "worker_tick_result": "sent",
            "delivery_result": "sent",
            "sent": True,
        }
    )
    session = MagicMock()

    with patch.dict(
        "os.environ",
        {"FRONTIER_LAG_WEBHOOK_URL": "https://alerts.example.test/frontier-lag-env"},
    ):
        result = run_frontier_ready_queue_lag_notification_worker_daemon(
            worker_id="frontier-lag-notifier-a",
            target_key="ops-primary",
            webhook_url_env="FRONTIER_LAG_WEBHOOK_URL",
            dry_run=False,
            max_ticks=1,
            runner=runner,
            delivery_fn=delivery_fn,
            session_factory=MagicMock(return_value=session),
            sleep_fn=MagicMock(),
        )

    delivery_fn.assert_called_once_with(
        session,
        worker_id="frontier-lag-notifier-a",
        webhook_url="https://alerts.example.test/frontier-lag-env",
        target_key="ops-primary",
        visibility_timeout_seconds=300,
        retry_delay_seconds=300,
        timeout_seconds=5,
        allow_insecure_http=False,
        runner=runner,
        http_client_factory=ANY,
    )
    assert result["webhook_url_source"] == "environment"
    assert result["webhook_url_hash_prefix"]
    assert "FRONTIER_LAG_WEBHOOK_URL" not in str(result)
    assert "https://alerts.example.test/frontier-lag-env" not in str(result)


def test_run_frontier_ready_queue_lag_notification_worker_daemon_reads_webhook_from_file(tmp_path) -> None:
    secret_file = tmp_path / "frontier-lag-webhook-url"
    secret_file.write_text("https://alerts.example.test/frontier-lag-file\n", encoding="utf-8")
    runner = MagicMock()
    delivery_fn = MagicMock(
        return_value={
            "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-delivery-worker-tick-v1",
            "worker_tick_result": "sent",
            "delivery_result": "sent",
            "sent": True,
        }
    )

    result = run_frontier_ready_queue_lag_notification_worker_daemon(
        worker_id="frontier-lag-notifier-a",
        webhook_url_file=str(secret_file),
        dry_run=False,
        max_ticks=1,
        runner=runner,
        delivery_fn=delivery_fn,
        session_factory=MagicMock(return_value=MagicMock()),
        sleep_fn=MagicMock(),
    )

    assert delivery_fn.call_args.kwargs["webhook_url"] == "https://alerts.example.test/frontier-lag-file"
    assert result["webhook_url_source"] == "file"
    assert result["webhook_url_hash_prefix"]
    assert str(secret_file) not in str(result)
    assert "https://alerts.example.test/frontier-lag-file" not in str(result)


def test_run_frontier_ready_queue_lag_notification_worker_daemon_rejects_missing_env() -> None:
    with patch.dict("os.environ", {}, clear=True), pytest.raises(ValueError, match="unset or empty"):
        run_frontier_ready_queue_lag_notification_worker_daemon(
            worker_id="frontier-lag-notifier-a",
            webhook_url_env="FRONTIER_LAG_WEBHOOK_URL",
            dry_run=False,
            max_ticks=1,
            runner=MagicMock(),
            session_factory=MagicMock(),
            sleep_fn=MagicMock(),
        )


def test_run_frontier_ready_queue_lag_notification_worker_daemon_rejects_multiple_webhook_sources() -> None:
    with pytest.raises(ValueError, match="provide only one"):
        run_frontier_ready_queue_lag_notification_worker_daemon(
            worker_id="frontier-lag-notifier-a",
            webhook_url="https://alerts.example.test/frontier-lag",
            webhook_url_env="FRONTIER_LAG_WEBHOOK_URL",
            dry_run=False,
            max_ticks=1,
            runner=MagicMock(),
            session_factory=MagicMock(),
            sleep_fn=MagicMock(),
        )


def test_frontier_ready_queue_lag_notification_webhook_readiness_profile_accepts_env_without_leaking() -> None:
    with patch.dict(
        "os.environ",
        {"FRONTIER_LAG_WEBHOOK_URL": "https://alerts.example.test/frontier-lag-env"},
    ):
        result = frontier_ready_queue_lag_notification_webhook_readiness_profile(
            webhook_url_env="FRONTIER_LAG_WEBHOOK_URL",
            timeout_seconds=9,
        )

    assert result["profile"] == (
        "nats-jetstream-inspired-frontier-ready-queue-lag-notification-webhook-readiness-profile-v1"
    )
    assert result["readiness_status"] == "ready"
    assert result["webhook_url_source"] == "environment"
    assert result["webhook_url_hash_prefix"]
    assert result["webhook_scheme"] == "https"
    assert result["webhook_url_returned"] is False
    assert result["raw_webhook_url_source_returned"] is False
    assert result["execution_policy"]["notification_delivery_performed"] is False
    assert result["execution_policy"]["database_session_opened"] is False
    assert result["execution_policy"]["notification_claim_performed"] is False
    assert "FRONTIER_LAG_WEBHOOK_URL" not in str(result)
    assert "https://alerts.example.test/frontier-lag-env" not in str(result)


def test_frontier_ready_queue_lag_notification_webhook_readiness_profile_blocks_missing_env_without_leaking() -> None:
    with patch.dict("os.environ", {}, clear=True):
        result = frontier_ready_queue_lag_notification_webhook_readiness_profile(
            webhook_url_env="FRONTIER_LAG_WEBHOOK_URL",
        )

    assert result["readiness_status"] == "blocked"
    assert result["webhook_url_source"] == "environment"
    assert result["webhook_url_hash_prefix"] is None
    assert "webhook_url_env_unset_or_empty" in result["blockers"]
    assert "FRONTIER_LAG_WEBHOOK_URL" not in str(result)


def test_frontier_ready_queue_lag_notification_webhook_readiness_profile_blocks_unreadable_file_without_path() -> None:
    result = frontier_ready_queue_lag_notification_webhook_readiness_profile(
        webhook_url_file="/tmp/webarchiver-missing-frontier-lag-webhook-url",
    )

    assert result["readiness_status"] == "blocked"
    assert result["webhook_url_source"] == "file"
    assert "webhook_url_file_unreadable" in result["blockers"]
    assert "/tmp/webarchiver-missing-frontier-lag-webhook-url" not in str(result)


def test_frontier_ready_queue_lag_notification_webhook_readiness_profile_blocks_http_without_allow() -> None:
    result = frontier_ready_queue_lag_notification_webhook_readiness_profile(
        webhook_url="http://alerts.example.test/frontier-lag",
    )

    assert result["readiness_status"] == "blocked"
    assert result["webhook_url_source"] == "argument"
    assert result["webhook_url_hash_prefix"] is None
    assert "webhook_url_insecure_http_blocked" in result["blockers"]
    assert "http://alerts.example.test/frontier-lag" not in str(result)


def test_deliver_next_generated_site_crawler_payload_quality_alert_notification_sends_and_records_without_raw_url() -> None:
    service = MagicMock()
    service.claim_next_payload_quality_alert_notification.return_value = {
        "claim_next_result": "claimed",
        "claim_token": "claim-token-secret",
        "notification": {
            "notification_id": 781,
            "target_endpoint_hash_prefix": None,
            "attempt_count": 0,
            "max_attempts": 3,
        },
        "payload": {"profile": "generated-site-crawler-payload-quality-webhook-payload-v1", "alert_status": "critical"},
        "execution_policy": {"raw_claim_token_returned_once": True},
    }
    service.record_payload_quality_alert_notification_delivery_result.return_value = {
        "record_result": "recorded",
        "delivery_result": "sent",
    }
    posted: dict[str, object] = {}

    class FakeResponse:
        status_code = 202

    class FakeClient:
        def __init__(self, **kwargs):
            posted["client_kwargs"] = kwargs

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def post(self, url, **kwargs):
            posted["url"] = url
            posted["kwargs"] = kwargs
            return FakeResponse()

    db = MagicMock()

    result = deliver_next_generated_site_crawler_payload_quality_alert_notification(
        db,
        worker_id="payload-quality-notifier-a",
        webhook_url="https://alerts.example.test/payload-quality",
        target_key="primary-alert-target",
        visibility_timeout_seconds=120,
        retry_delay_seconds=45,
        timeout_seconds=9,
        service=service,
        http_client_factory=FakeClient,
        now=datetime(2026, 5, 26, 12, 0, tzinfo=UTC),
    )

    service.claim_next_payload_quality_alert_notification.assert_called_once_with(
        db,
        worker_id="payload-quality-notifier-a",
        target_key="primary-alert-target",
        visibility_timeout_seconds=120,
        now=datetime(2026, 5, 26, 12, 0, tzinfo=UTC),
    )
    service.record_payload_quality_alert_notification_delivery_result.assert_called_once_with(
        db,
        notification_id=781,
        delivery_result="sent",
        http_status=202,
        error_kind=None,
        retry_delay_seconds=45,
        worker_id="payload-quality-notifier-a",
        claim_token="claim-token-secret",
        now=datetime(2026, 5, 26, 12, 0, tzinfo=UTC),
    )
    assert posted["url"] == "https://alerts.example.test/payload-quality"
    assert posted["client_kwargs"] == {"timeout": 9}
    assert result["profile"] == "generated-site-crawler-payload-quality-alert-notification-delivery-worker-tick-v1"
    assert result["worker_tick_result"] == "sent"
    assert result["sent"] is True
    assert result["webhook_url_hash_prefix"]
    assert result["webhook_url_returned"] is False
    assert result["notification_claim"]["claim_token_returned_once"] is False
    assert result["notification_claim"]["execution_policy"]["raw_claim_token_returned_once"] is False
    assert "claim-token-secret" not in str(result)
    assert "alerts.example.test" not in str(result)


def test_deliver_next_generated_site_crawler_payload_quality_alert_notification_records_hash_mismatch_retry() -> None:
    service = MagicMock()
    service.claim_next_payload_quality_alert_notification.return_value = {
        "claim_next_result": "claimed",
        "claim_token": "claim-token-secret",
        "notification": {
            "notification_id": 782,
            "target_endpoint_hash_prefix": "0" * 16,
            "attempt_count": 0,
            "max_attempts": 3,
        },
        "payload": {"profile": "generated-site-crawler-payload-quality-webhook-payload-v1"},
    }
    service.record_payload_quality_alert_notification_delivery_result.return_value = {
        "record_result": "recorded",
        "delivery_result": "retry_scheduled",
    }
    http_client_factory = MagicMock()

    result = deliver_next_generated_site_crawler_payload_quality_alert_notification(
        MagicMock(),
        worker_id="payload-quality-notifier-a",
        webhook_url="https://alerts.example.test/payload-quality",
        retry_delay_seconds=45,
        service=service,
        http_client_factory=http_client_factory,
    )

    assert result["worker_tick_result"] == "target_endpoint_hash_mismatch"
    assert result["sent"] is False
    service.record_payload_quality_alert_notification_delivery_result.assert_called_once()
    assert service.record_payload_quality_alert_notification_delivery_result.call_args.kwargs["error_kind"] == (
        "target_endpoint_hash_mismatch"
    )
    http_client_factory.assert_not_called()
    assert "claim-token-secret" not in str(result)


def test_run_generated_site_crawler_payload_quality_alert_notification_worker_daemon_sends_when_explicit() -> None:
    delivery = MagicMock(
        side_effect=[
            {"worker_tick_result": "sent", "delivery_result": "sent", "sent": True},
            {"worker_tick_result": "no_pending_notification", "delivery_result": "idle", "sent": False},
        ]
    )
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)

    result = run_generated_site_crawler_payload_quality_alert_notification_worker_daemon(
        worker_id="payload-quality-notifier-a",
        target_key="primary-alert-target",
        webhook_url="https://alerts.example.test/payload-quality",
        dry_run=False,
        tick_interval_seconds=0.25,
        visibility_timeout_seconds=120,
        retry_delay_seconds=45,
        timeout_seconds=9,
        max_notifications_per_tick=1,
        max_ticks=2,
        service=MagicMock(),
        delivery_fn=delivery,
        session_factory=session_factory,
        sleep_fn=MagicMock(),
    )

    assert delivery.call_count == 2
    delivery.assert_any_call(
        sessions[0],
        worker_id="payload-quality-notifier-a",
        webhook_url="https://alerts.example.test/payload-quality",
        target_key="primary-alert-target",
        visibility_timeout_seconds=120,
        retry_delay_seconds=45,
        timeout_seconds=9,
        allow_insecure_http=False,
        service=ANY,
        http_client_factory=ANY,
    )
    assert result["dry_run"] is False
    assert result["sent_notification_count_total"] == 1
    assert result["idle_tick_count_total"] == 1
    assert result["execution_policy"]["notification_delivery_performed"] is True
    assert result["execution_policy"]["webhook_url_returned"] is False
    assert "alerts.example.test" not in str(result)


def test_run_generated_site_crawler_payload_quality_alert_notification_worker_daemon_reads_webhook_url_from_env_without_leaking_source(
    monkeypatch,
) -> None:
    monkeypatch.setenv("PAYLOAD_QUALITY_WEBHOOK_URL", "https://alerts.example.test/payload-quality")
    delivery = MagicMock(return_value={"worker_tick_result": "sent", "delivery_result": "sent", "sent": True})
    session = MagicMock()
    service = MagicMock()

    result = run_generated_site_crawler_payload_quality_alert_notification_worker_daemon(
        worker_id="payload-quality-notifier-a",
        target_key="primary-alert-target",
        webhook_url_env="PAYLOAD_QUALITY_WEBHOOK_URL",
        dry_run=False,
        max_ticks=1,
        service=service,
        delivery_fn=delivery,
        session_factory=MagicMock(return_value=session),
        sleep_fn=MagicMock(),
    )

    delivery.assert_called_once_with(
        session,
        worker_id="payload-quality-notifier-a",
        webhook_url="https://alerts.example.test/payload-quality",
        target_key="primary-alert-target",
        visibility_timeout_seconds=300,
        retry_delay_seconds=300,
        timeout_seconds=5,
        allow_insecure_http=False,
        service=service,
        http_client_factory=ANY,
    )
    assert result["webhook_url_source"] == "environment"
    assert result["webhook_url_hash_prefix"]
    assert result["execution_policy"]["raw_webhook_url_source_returned"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert "https://alerts.example.test" not in dumped
    assert "PAYLOAD_QUALITY_WEBHOOK_URL" not in dumped
    assert "payload-quality-notifier-a" not in dumped


def test_generated_site_crawler_payload_quality_alert_notification_webhook_readiness_profile_hashes_env_url_without_raw_source(
    monkeypatch,
) -> None:
    monkeypatch.setenv("PAYLOAD_QUALITY_WEBHOOK_URL", "https://alerts.example.test/payload-quality")

    result = generated_site_crawler_payload_quality_alert_notification_webhook_readiness_profile(
        webhook_url_env="PAYLOAD_QUALITY_WEBHOOK_URL",
        timeout_seconds=9,
    )

    assert result["profile"] == "generated-site-crawler-payload-quality-alert-notification-webhook-readiness-profile-v1"
    assert result["readiness_status"] == "ready"
    assert result["webhook_url_source"] == "environment"
    assert result["webhook_url_hash_prefix"]
    assert result["webhook_url_returned"] is False
    assert result["raw_webhook_url_source_returned"] is False
    assert result["required_sender_contract"]["command"] == (
        "generated-site-crawler-payload-quality-alert-notification-worker-daemon --send"
    )
    assert result["execution_policy"]["database_session_opened"] is False
    assert result["execution_policy"]["notification_delivery_performed"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert "https://alerts.example.test" not in dumped
    assert "PAYLOAD_QUALITY_WEBHOOK_URL" not in dumped


def test_generated_site_crawler_payload_quality_alert_notification_webhook_readiness_profile_blocks_missing_source() -> None:
    result = generated_site_crawler_payload_quality_alert_notification_webhook_readiness_profile()

    assert result["readiness_status"] == "blocked"
    assert result["blockers"] == ["webhook_url_source_missing"]


def test_run_generated_site_crawler_frontier_payload_extraction_writer_daemon_ticks() -> None:
    service = MagicMock()
    service.write_next_frontier_payload_candidate.side_effect = [
        {
            "profile": "generated-site-crawler-frontier-payload-extraction-write-next-v1",
            "execution_status": "payload_writer_called",
            "payload_written": True,
            "payload_bytes_read": True,
            "payload_writer_result": {"storage_decision": "stored"},
            "idempotency_key": "secret-idempotency-key",
        },
        {
            "profile": "generated-site-crawler-frontier-payload-extraction-write-next-v1",
            "execution_status": "idle_no_ready_candidate",
            "payload_written": False,
            "payload_bytes_read": False,
        },
    ]
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_generated_site_crawler_frontier_payload_extraction_writer_daemon(
        crawler_id=41,
        worker_id=" payload-worker-a ",
        tick_interval_seconds=0.25,
        limit=25,
        max_source_bytes=1024,
        max_text_chars=500,
        apply=True,
        worker_lease_enabled=False,
        max_ticks=2,
        service=service,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert service.write_next_frontier_payload_candidate.call_count == 2
    service.write_next_frontier_payload_candidate.assert_any_call(
        sessions[0],
        crawler_id=41,
        limit=25,
        max_source_bytes=1024,
        max_text_chars=500,
        apply=True,
    )
    service.write_next_frontier_payload_candidate.assert_any_call(
        sessions[1],
        crawler_id=41,
        limit=25,
        max_source_bytes=1024,
        max_text_chars=500,
        apply=True,
    )
    for session in sessions:
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.25)
    assert result["profile"] == "generated-site-crawler-frontier-payload-extraction-writer-daemon-run-v1"
    assert result["status"] == "stopped_after_max_ticks"
    assert result["worker_id"] == "payload-worker-a"
    assert result["site_crawler_id"] == 41
    assert result["tick_count"] == 2
    assert result["execution_status_counts"] == {
        "idle_no_ready_candidate": 1,
        "payload_writer_called": 1,
    }
    assert result["writer_storage_decision_counts"] == {"stored": 1}
    assert result["payload_written_count_total"] == 1
    assert result["payload_bytes_read_count_total"] == 1
    assert result["execution_policy"]["writes_payload"] is True
    assert "single_process_generated_site_crawler_frontier_payload_extraction_writer_daemon" in result["limitations"]
    assert "not_candidate_claim" in result["limitations"]
    assert "secret-idempotency-key" not in str(result)


def test_run_generated_site_crawler_frontier_payload_extraction_writer_daemon_uses_work_items() -> None:
    service = MagicMock()
    service.claim_next_payload_extraction_work_item.side_effect = [
        {
            "profile": "generated-site-crawler-payload-extraction-work-item-claim-next-v1",
            "claim_next_result": "claimed",
            "claim_token": "secret-claim-token",
            "work_item": {"work_item_id": 801, "site_crawler_id": 41},
        },
        {
            "profile": "generated-site-crawler-payload-extraction-work-item-claim-next-v1",
            "claim_next_result": "no_ready_work_item",
        },
    ]
    service.process_claimed_payload_extraction_work_item.return_value = {
        "profile": "generated-site-crawler-payload-extraction-work-item-process-claimed-v1",
        "process_result": "completed",
        "payload_written": True,
        "payload_bytes_read": True,
        "extraction_result": {
            "execution_status": "payload_writer_called",
            "payload_written": True,
            "payload_bytes_read": True,
            "payload_writer_result": {"storage_decision": "stored"},
        },
        "completion": {"completion_result": "completed"},
    }
    sessions = [MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)
    sleep_fn = MagicMock()

    result = run_generated_site_crawler_frontier_payload_extraction_writer_daemon(
        crawler_id=41,
        worker_id=" payload-worker-a ",
        tick_interval_seconds=0.25,
        limit=25,
        max_source_bytes=1024,
        max_text_chars=500,
        apply=True,
        use_work_items=True,
        worker_lease_enabled=False,
        visibility_timeout_seconds=120,
        retry_delay_seconds=30,
        max_ticks=2,
        service=service,
        session_factory=session_factory,
        sleep_fn=sleep_fn,
    )

    assert service.claim_next_payload_extraction_work_item.call_count == 2
    service.claim_next_payload_extraction_work_item.assert_any_call(
        sessions[0],
        worker_id="payload-worker-a",
        crawler_id=41,
        visibility_timeout_seconds=120,
    )
    service.claim_next_payload_extraction_work_item.assert_any_call(
        sessions[1],
        worker_id="payload-worker-a",
        crawler_id=41,
        visibility_timeout_seconds=120,
    )
    service.process_claimed_payload_extraction_work_item.assert_called_once_with(
        sessions[0],
        work_item_id=801,
        worker_id="payload-worker-a",
        claim_token="secret-claim-token",
        max_source_bytes=1024,
        max_text_chars=500,
        apply=True,
        retry_delay_seconds=30,
    )
    service.write_next_frontier_payload_candidate.assert_not_called()
    for session in sessions:
        session.close.assert_called_once_with()
    sleep_fn.assert_called_once_with(0.25)
    assert result["profile"] == "generated-site-crawler-frontier-payload-extraction-writer-daemon-run-v1"
    assert result["use_work_items"] is True
    assert result["visibility_timeout_seconds"] == 120
    assert result["retry_delay_seconds"] == 30
    assert result["execution_status_counts"] == {
        "completed": 1,
        "no_ready_work_item": 1,
    }
    assert result["writer_storage_decision_counts"] == {"stored": 1}
    assert result["payload_written_count_total"] == 1
    assert result["payload_bytes_read_count_total"] == 1
    assert result["work_item_claimed_count_total"] == 1
    assert result["work_item_completed_count_total"] == 1
    assert result["work_item_retried_count_total"] == 0
    assert result["execution_policy"]["consumes_payload_extraction_work_items"] is True
    assert "uses_payload_extraction_work_item_claim" in result["limitations"]
    assert "secret-claim-token" not in str(result)


def test_run_generated_site_crawler_frontier_payload_extraction_writer_daemon_manages_worker_lease() -> None:
    service = MagicMock()
    service.acquire_payload_extraction_worker_lease.return_value = {
        "profile": "generated-site-crawler-payload-extraction-worker-lease-acquire-v1",
        "lease_result": "acquired",
        "lease_generation": 7,
        "worker_id_hash_prefix": "worker-hash-a",
        "raw_worker_identity_returned": False,
    }
    service.renew_payload_extraction_worker_lease.return_value = {
        "profile": "generated-site-crawler-payload-extraction-worker-lease-renewal-v1",
        "renewal_result": "renewed",
        "lease_generation": 7,
        "worker_id_hash_prefix": "worker-hash-a",
        "raw_worker_identity_returned": False,
    }
    service.release_payload_extraction_worker_lease.return_value = {
        "profile": "generated-site-crawler-payload-extraction-worker-lease-release-v1",
        "release_result": "released",
        "lease_generation": 7,
        "worker_id_hash_prefix": "worker-hash-a",
        "raw_worker_identity_returned": False,
    }
    service.write_next_frontier_payload_candidate.return_value = {
        "profile": "generated-site-crawler-frontier-payload-extraction-write-next-v1",
        "execution_status": "idle_no_ready_candidate",
        "payload_written": False,
        "payload_bytes_read": False,
    }
    sessions = [MagicMock(), MagicMock(), MagicMock(), MagicMock()]
    session_factory = MagicMock(side_effect=sessions)

    result = run_generated_site_crawler_frontier_payload_extraction_writer_daemon(
        crawler_id=41,
        worker_id=" payload-worker-a ",
        worker_group=" primary ",
        worker_lease_duration_seconds=60,
        worker_heartbeat_interval_seconds=15,
        tick_interval_seconds=0.25,
        max_ticks=1,
        service=service,
        session_factory=session_factory,
        sleep_fn=MagicMock(),
    )

    service.acquire_payload_extraction_worker_lease.assert_called_once_with(
        sessions[0],
        worker_id="payload-worker-a",
        worker_group="primary",
        lease_duration_seconds=60,
        heartbeat_interval_seconds=15,
    )
    service.renew_payload_extraction_worker_lease.assert_called_once_with(
        sessions[1],
        worker_id="payload-worker-a",
        worker_group="primary",
        lease_generation=7,
    )
    service.write_next_frontier_payload_candidate.assert_called_once_with(
        sessions[2],
        crawler_id=41,
        limit=100,
        max_source_bytes=262_144,
        max_text_chars=20_000,
        apply=False,
    )
    service.release_payload_extraction_worker_lease.assert_called_once_with(
        sessions[3],
        worker_id="payload-worker-a",
        worker_group="primary",
        lease_generation=7,
    )
    assert result["worker_group"] == "primary"
    assert result["worker_lease_enabled"] is True
    assert result["worker_lease_generation"] == 7
    assert result["worker_lease_acquire_count_total"] == 1
    assert result["worker_lease_renewal_count_total"] == 1
    assert result["worker_lease_release_count_total"] == 1
    assert result["execution_policy"]["worker_lease_renewal_before_tick"] is True
    assert result["execution_policy"]["worker_lease_does_not_replace_work_item_claim"] is True
    assert "generated_site_crawler_payload_extraction_worker_lease_liveness_only" in result["limitations"]
    assert "payload-worker-a" not in str(result["last_worker_lease_event"])


def test_main_generated_site_crawler_payload_extraction_work_item_heartbeat_prints_summary(capsys) -> None:
    session = MagicMock()
    session_factory = MagicMock(return_value=session)
    service = MagicMock()
    service.heartbeat_payload_extraction_work_item.return_value = {
        "profile": "generated-site-crawler-payload-extraction-work-item-heartbeat-v1",
        "heartbeat_result": "recorded",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "generated-site-crawler-payload-extraction-work-item-heartbeat",
            "--work-item-id",
            "801",
            "--worker-id",
            "payload-worker-a",
            "--claim-token",
            "claim-token-a",
            "--worker-stage",
            "reading_source",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.application.generated_site_crawlers.GeneratedSiteCrawlerService",
        return_value=service,
    ):
        main()

    session_factory.assert_called_once_with()
    service.heartbeat_payload_extraction_work_item.assert_called_once_with(
        session,
        work_item_id=801,
        worker_id="payload-worker-a",
        claim_token="claim-token-a",
        worker_stage="reading_source",
    )
    session.commit.assert_called_once_with()
    session.rollback.assert_not_called()
    session.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == service.heartbeat_payload_extraction_work_item.return_value


def test_main_generated_site_crawler_payload_extraction_work_item_renew_prints_summary(capsys) -> None:
    session = MagicMock()
    session_factory = MagicMock(return_value=session)
    service = MagicMock()
    service.renew_payload_extraction_work_item_claim.return_value = {
        "profile": "generated-site-crawler-payload-extraction-work-item-claim-renewal-v1",
        "renewal_result": "renewed",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "generated-site-crawler-payload-extraction-work-item-renew",
            "--work-item-id",
            "801",
            "--worker-id",
            "payload-worker-a",
            "--claim-token",
            "claim-token-a",
            "--visibility-timeout-seconds",
            "120",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.application.generated_site_crawlers.GeneratedSiteCrawlerService",
        return_value=service,
    ):
        main()

    session_factory.assert_called_once_with()
    service.renew_payload_extraction_work_item_claim.assert_called_once_with(
        session,
        work_item_id=801,
        worker_id="payload-worker-a",
        claim_token="claim-token-a",
        visibility_timeout_seconds=120,
    )
    session.commit.assert_called_once_with()
    session.rollback.assert_not_called()
    session.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == service.renew_payload_extraction_work_item_claim.return_value


def test_main_generated_site_crawler_payload_extraction_work_item_liveness_profile_prints_summary(capsys) -> None:
    session = MagicMock()
    session_factory = MagicMock(return_value=session)
    service = MagicMock()
    service.payload_extraction_work_item_liveness_profile.return_value = {
        "profile": "generated-site-crawler-payload-extraction-work-item-liveness-profile-v1",
        "claimed_work_item_scan_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "generated-site-crawler-payload-extraction-work-item-liveness-profile",
            "--heartbeat-stale-after-seconds",
            "90",
            "--limit",
            "25",
        ],
    ), patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.application.generated_site_crawlers.GeneratedSiteCrawlerService",
        return_value=service,
    ):
        main()

    session_factory.assert_called_once_with()
    service.payload_extraction_work_item_liveness_profile.assert_called_once_with(
        session,
        heartbeat_stale_after_seconds=90,
        limit=25,
    )
    session.commit.assert_not_called()
    session.rollback.assert_not_called()
    session.close.assert_called_once_with()
    assert json.loads(capsys.readouterr().out) == service.payload_extraction_work_item_liveness_profile.return_value


def test_main_generated_site_crawler_payload_extraction_worker_lease_commands_print_summary(capsys) -> None:
    session = MagicMock()
    session_factory = MagicMock(return_value=session)
    service = MagicMock()
    service.acquire_payload_extraction_worker_lease.return_value = {
        "profile": "generated-site-crawler-payload-extraction-worker-lease-acquire-v1",
        "lease_result": "acquired",
    }
    service.renew_payload_extraction_worker_lease.return_value = {
        "profile": "generated-site-crawler-payload-extraction-worker-lease-renewal-v1",
        "renewal_result": "renewed",
    }
    service.release_payload_extraction_worker_lease.return_value = {
        "profile": "generated-site-crawler-payload-extraction-worker-lease-release-v1",
        "release_result": "released",
    }
    service.expire_stale_payload_extraction_worker_leases.return_value = {
        "profile": "generated-site-crawler-payload-extraction-worker-lease-expire-stale-v1",
        "expired_worker_lease_count": 1,
    }
    service.payload_extraction_worker_lease_liveness_profile.return_value = {
        "profile": "generated-site-crawler-payload-extraction-worker-lease-liveness-profile-v1",
        "sample_coverage": {"sampled_worker_lease_count": 1},
    }
    service.payload_extraction_worker_fleet_profile.return_value = {
        "profile": "generated-site-crawler-payload-extraction-worker-fleet-profile-v1",
        "readiness_status": "warning",
    }

    commands = [
        [
            "generated-site-crawler-payload-extraction-worker-lease-acquire",
            "--worker-id",
            "payload-worker-a",
            "--worker-group",
            "primary",
            "--lease-duration-seconds",
            "60",
            "--heartbeat-interval-seconds",
            "15",
        ],
        [
            "generated-site-crawler-payload-extraction-worker-lease-renew",
            "--worker-id",
            "payload-worker-a",
            "--worker-group",
            "primary",
            "--lease-generation",
            "3",
        ],
        [
            "generated-site-crawler-payload-extraction-worker-lease-release",
            "--worker-id",
            "payload-worker-a",
            "--worker-group",
            "primary",
            "--lease-generation",
            "3",
        ],
        [
            "generated-site-crawler-payload-extraction-worker-lease-expire-stale",
            "--worker-group",
            "primary",
            "--limit",
            "25",
        ],
        [
            "generated-site-crawler-payload-extraction-worker-lease-liveness-profile",
            "--worker-group",
            "primary",
            "--limit",
            "25",
        ],
        [
            "generated-site-crawler-payload-extraction-worker-fleet-profile",
            "--worker-group",
            "primary",
            "--limit",
            "25",
            "--heartbeat-stale-after-seconds",
            "90",
            "--target-ready-backlog-per-worker",
            "10",
            "--max-recommended-worker-count",
            "200",
        ],
    ]

    with patch("webarchiver.main.SessionLocal", session_factory), patch(
        "webarchiver.application.generated_site_crawlers.GeneratedSiteCrawlerService",
        return_value=service,
    ):
        for command in commands:
            with patch.object(sys, "argv", ["webarchiver", *command]):
                main()

    service.acquire_payload_extraction_worker_lease.assert_called_once_with(
        session,
        worker_id="payload-worker-a",
        worker_group="primary",
        lease_duration_seconds=60,
        heartbeat_interval_seconds=15,
    )
    service.renew_payload_extraction_worker_lease.assert_called_once_with(
        session,
        worker_id="payload-worker-a",
        worker_group="primary",
        lease_generation=3,
    )
    service.release_payload_extraction_worker_lease.assert_called_once_with(
        session,
        worker_id="payload-worker-a",
        worker_group="primary",
        lease_generation=3,
    )
    service.expire_stale_payload_extraction_worker_leases.assert_called_once_with(
        session,
        limit=25,
        worker_group="primary",
    )
    service.payload_extraction_worker_lease_liveness_profile.assert_called_once_with(
        session,
        limit=25,
        worker_group="primary",
    )
    service.payload_extraction_worker_fleet_profile.assert_called_once_with(
        session,
        limit=25,
        worker_group="primary",
        heartbeat_stale_after_seconds=90,
        target_ready_backlog_per_worker=10,
        max_recommended_worker_count=200,
    )
    assert session_factory.call_count == 6
    assert session.commit.call_count == 4
    session.rollback.assert_not_called()
    assert session.close.call_count == 6
    output_lines = capsys.readouterr().out.strip().splitlines()
    assert len([line for line in output_lines if line.strip().startswith('"profile"')]) == 6


def test_run_generated_site_crawler_schedule_worker_daemon_completes_blocked_plan() -> None:
    service = MagicMock()
    service.schedule_worker_tick.return_value = {
        "profile": "generated-site-crawler-schedule-worker-tick-v1",
        "tick_result": "claimed",
        "plan_status": "blocked",
        "claim_token": "secret-claim-token",
        "request": {"id": 77},
        "blockers": ["missing_single_payload_contract"],
    }
    completion_service = MagicMock()
    completion_service.complete_generated_crawler_automation_request.return_value = {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-v1",
        "completion_result": "failed",
        "completion_status": "failed",
        "claim_token_hash_prefix": "abc123",
    }
    session = MagicMock()

    result = run_generated_site_crawler_schedule_worker_daemon(
        worker_id="site-worker-a",
        max_ticks=1,
        complete_blocked_plan=True,
        service=service,
        completion_service=completion_service,
        session_factory=MagicMock(return_value=session),
        sleep_fn=MagicMock(),
    )

    completion_service.complete_generated_crawler_automation_request.assert_called_once_with(
        session,
        request_id=77,
        worker_id="site-worker-a",
        claim_token="secret-claim-token",
        completion_status="failed",
        completion_summary={
            "profile": "generated-site-crawler-schedule-blocked-plan-completion-summary-v1",
            "completion_reason": "blocked_execution_plan",
            "blockers": ["missing_single_payload_contract"],
            "launch_crawler": False,
            "writes_payload": False,
            "advances_cursor": False,
        },
    )
    assert result["blocked_plan_completion_count_total"] == 1
    assert result["completion_result_counts"] == {"failed": 1}
    assert result["execution_policy"]["completes_request"] is True
    assert result["execution_policy"]["complete_blocked_plan_only"] is True
    service.advance_schedule_cursor_from_request.assert_not_called()
    assert "claim_plan_and_limited_completion_only" in result["limitations"]
    assert "blocked_plan_completion_only" in result["limitations"]
    assert "secret-claim-token" not in json.dumps(result, sort_keys=True)


def test_run_generated_site_crawler_schedule_worker_daemon_launches_ready_plan_crawl_job() -> None:
    service = MagicMock()
    service.schedule_worker_tick.return_value = {
        "profile": "generated-site-crawler-schedule-worker-tick-v1",
        "tick_result": "claimed",
        "plan_status": "ready",
        "claim_token": "secret-claim-token",
        "request": {"id": 77},
        "execution_plan": {
            "site_crawler_id": 12,
            "topic_objective": {"topic": "climate", "objective": "find climate pages"},
            "schedule": {"interval_hours": 24},
        },
    }
    completion_service = MagicMock()
    completion_service.complete_generated_crawler_automation_request.return_value = {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-v1",
        "completion_result": "completed",
        "completion_status": "completed",
        "claim_token_hash_prefix": "abc123",
    }
    frontier_runner = MagicMock()
    crawl_job = MagicMock()
    crawl_job.id = 55
    crawl_job.name = "generated-site-crawler-12-request-77"
    frontier_runner.create_crawl_job.return_value = crawl_job
    crawler = MagicMock()
    crawler.seed_urls_json = ["https://example.test/start", "https://example.test/updates"]
    session = MagicMock()
    session.query.return_value.filter.return_value.one_or_none.return_value = crawler

    result = run_generated_site_crawler_schedule_worker_daemon(
        worker_id="site-worker-a",
        max_ticks=1,
        launch_ready_plan_crawl_job=True,
        service=service,
        completion_service=completion_service,
        frontier_runner=frontier_runner,
        session_factory=MagicMock(return_value=session),
        sleep_fn=MagicMock(),
    )

    frontier_runner.create_crawl_job.assert_called_once_with(
        session,
        name="generated-site-crawler-12-request-77",
        topic="climate",
        objective="find climate pages",
        seed_urls=["https://example.test/start", "https://example.test/updates"],
        policy_snapshot={
            "profile": "generated-site-crawler-frontier-crawl-job-policy-snapshot-v1",
            "source": "generated_site_crawler_schedule_worker_daemon",
            "site_crawler_id": 12,
            "schedule_request_id": 77,
            "schedule": {"interval_hours": 24},
            "raw_seed_urls_returned": False,
        },
    )
    completion_service.complete_generated_crawler_automation_request.assert_called_once_with(
        session,
        request_id=77,
        worker_id="site-worker-a",
        claim_token="secret-claim-token",
        completion_status="completed",
        completion_summary={
            "profile": "generated-site-crawler-schedule-ready-plan-completion-summary-v1",
            "completion_reason": "frontier_crawl_job_created",
            "site_crawler_id": 12,
            "crawl_job_id": 55,
            "seed_url_count": 2,
            "launch_crawler": False,
            "frontier_job_created": True,
            "frontier_seed_urls_enqueued": False,
            "writes_payload": False,
            "advances_cursor": False,
            "raw_seed_urls_returned": False,
        },
    )
    assert result["ready_plan_crawl_job_count_total"] == 1
    assert result["completion_result_counts"] == {"completed": 1}
    assert result["ready_plan_seed_enqueue_count_total"] == 0
    assert result["execution_policy"]["launch_ready_plan_crawl_job"] is True
    assert result["execution_policy"]["enqueue_ready_plan_seeds"] is False
    assert result["execution_policy"]["ready_plan_completion_after_frontier_job_created"] is True
    assert "frontier_crawl_job_launch_only" in result["limitations"]
    assert "not_frontier_worker_execution" in result["limitations"]
    result_json = json.dumps(result, sort_keys=True)
    assert "secret-claim-token" not in result_json
    assert "https://example.test/start" not in result_json


def test_run_generated_site_crawler_schedule_worker_daemon_enqueues_ready_plan_seeds() -> None:
    service = MagicMock()
    service.schedule_worker_tick.return_value = {
        "profile": "generated-site-crawler-schedule-worker-tick-v1",
        "tick_result": "claimed",
        "plan_status": "ready",
        "claim_token": "secret-claim-token",
        "request": {"id": 77},
        "execution_plan": {
            "site_crawler_id": 12,
            "topic_objective": {"topic": "climate", "objective": "find climate pages"},
            "schedule": {"interval_hours": 24},
        },
    }
    completion_service = MagicMock()
    completion_service.complete_generated_crawler_automation_request.return_value = {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-v1",
        "completion_result": "completed",
        "completion_status": "completed",
        "claim_token_hash_prefix": "abc123",
    }
    frontier_runner = MagicMock()
    crawl_job = MagicMock()
    crawl_job.id = 55
    crawl_job.name = "generated-site-crawler-12-request-77"
    frontier_runner.create_crawl_job.return_value = crawl_job
    frontier_runner.enqueue_crawl_job_seed_urls.return_value = {
        "profile": "generated-site-crawler-crawl-job-seed-ready-queue-enqueue-v1",
        "crawl_job_id": 55,
        "enqueued_seed_url_count": 2,
        "raw_seed_urls_returned": False,
    }
    crawler = MagicMock()
    crawler.seed_urls_json = ["https://example.test/start", "https://example.test/updates"]
    session = MagicMock()
    session.query.return_value.filter.return_value.one_or_none.return_value = crawler

    result = run_generated_site_crawler_schedule_worker_daemon(
        worker_id="site-worker-a",
        max_ticks=1,
        launch_ready_plan_crawl_job=True,
        enqueue_ready_plan_seeds=True,
        service=service,
        completion_service=completion_service,
        frontier_runner=frontier_runner,
        session_factory=MagicMock(return_value=session),
        sleep_fn=MagicMock(),
    )

    frontier_runner.enqueue_crawl_job_seed_urls.assert_called_once_with(
        session,
        crawl_job_id=55,
        seed_urls=["https://example.test/start", "https://example.test/updates"],
    )
    completion_service.complete_generated_crawler_automation_request.assert_called_once()
    completion_summary = completion_service.complete_generated_crawler_automation_request.call_args.kwargs[
        "completion_summary"
    ]
    assert completion_summary["frontier_seed_urls_enqueued"] is True
    assert result["ready_plan_seed_enqueue_count_total"] == 2
    assert result["seed_enqueue_result_counts"] == {
        "generated-site-crawler-crawl-job-seed-ready-queue-enqueue-v1": 1,
    }
    assert result["execution_policy"]["enqueue_ready_plan_seeds"] is True
    assert "frontier_seed_url_enqueue_only" in result["limitations"]
    assert "ready_queue_materialization_only" in result["limitations"]
    result_json = json.dumps(result, sort_keys=True)
    assert "secret-claim-token" not in result_json
    assert "https://example.test/start" not in result_json


def test_run_generated_site_crawler_schedule_worker_daemon_advances_cursor_after_terminal_completion() -> None:
    service = MagicMock()
    service.schedule_worker_tick.return_value = {
        "profile": "generated-site-crawler-schedule-worker-tick-v1",
        "tick_result": "claimed",
        "plan_status": "blocked",
        "claim_token": "secret-claim-token",
        "request": {"id": 77},
        "blockers": ["missing_single_payload_contract"],
    }
    service.advance_schedule_cursor_from_request.return_value = {
        "profile": "generated-site-crawler-schedule-cursor-advancement-v1",
        "request_id": 77,
        "advancement_status": "advanced",
        "next_due_at": "2026-05-24T10:00:00+00:00",
        "raw_urls_returned": False,
    }
    completion_service = MagicMock()
    completion_service.complete_generated_crawler_automation_request.return_value = {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-v1",
        "completion_result": "failed",
        "completion_status": "failed",
        "claim_token_hash_prefix": "abc123",
    }
    session = MagicMock()

    result = run_generated_site_crawler_schedule_worker_daemon(
        worker_id="site-worker-a",
        max_ticks=1,
        complete_blocked_plan=True,
        advance_terminal_cursor=True,
        service=service,
        completion_service=completion_service,
        session_factory=MagicMock(return_value=session),
        sleep_fn=MagicMock(),
    )

    service.advance_schedule_cursor_from_request.assert_called_once_with(
        session,
        request_id=77,
    )
    assert result["schedule_cursor_advancement_count_total"] == 1
    assert result["schedule_cursor_advancement_status_counts"] == {"advanced": 1}
    assert result["execution_policy"]["advance_terminal_cursor"] is True
    assert result["execution_policy"]["advances_cursor"] is True
    assert "cursor_advancement_gate_only" in result["limitations"]
    assert "secret-claim-token" not in json.dumps(result, sort_keys=True)


def test_main_generated_site_crawler_schedule_worker_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "generated-site-crawler-schedule-worker-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "generated-site-crawler-schedule-worker-daemon",
            "--worker-id",
            "site-worker-a",
            "--tick-interval-seconds",
            "0.25",
            "--visibility-timeout-seconds",
            "120",
            "--max-ticks",
            "1",
            "--complete-blocked-plan",
            "--launch-ready-plan-crawl-job",
            "--enqueue-ready-plan-seeds",
            "--advance-terminal-cursor",
        ],
    ), patch(
        "webarchiver.main.run_generated_site_crawler_schedule_worker_daemon",
        return_value=payload,
    ) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="site-worker-a",
        tick_interval_seconds=0.25,
        visibility_timeout_seconds=120,
        max_ticks=1,
        complete_blocked_plan=True,
        launch_ready_plan_crawl_job=True,
        enqueue_ready_plan_seeds=True,
        advance_terminal_cursor=True,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_generated_site_crawler_selector_drift_repair_planner_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "generated-site-crawler-selector-drift-repair-planner-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "generated-site-crawler-selector-drift-repair-planner-daemon",
            "--worker-id",
            "repair-worker-a",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "180",
            "--max-ticks",
            "1",
        ],
    ), patch(
        "webarchiver.main.run_generated_site_crawler_selector_drift_repair_planner_daemon",
        return_value=payload,
    ) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="repair-worker-a",
        tick_interval_seconds=0.5,
        visibility_timeout_seconds=180,
        max_ticks=1,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_generated_prompt_model_offline_replay_worker_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "generated-prompt-model-offline-replay-worker-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "generated-prompt-model-offline-replay-worker-daemon",
            "--worker-id",
            "offline-worker-a",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "180",
            "--min-pass-rate",
            "0.9",
            "--no-complete",
            "--max-ticks",
            "1",
        ],
    ), patch(
        "webarchiver.main.run_generated_prompt_model_offline_replay_worker_daemon",
        return_value=payload,
    ) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="offline-worker-a",
        tick_interval_seconds=0.5,
        visibility_timeout_seconds=180,
        min_pass_rate=0.9,
        complete=False,
        max_ticks=1,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_generated_learning_snapshot_export_worker_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "generated-learning-snapshot-export-worker-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "generated-learning-snapshot-export-worker-daemon",
            "--worker-id",
            "snapshot-worker-a",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "180",
            "--no-complete",
            "--max-ticks",
            "1",
        ],
    ), patch(
        "webarchiver.main.run_generated_learning_snapshot_export_worker_daemon",
        return_value=payload,
    ) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="snapshot-worker-a",
        tick_interval_seconds=0.5,
        visibility_timeout_seconds=180,
        complete=False,
        max_ticks=1,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_generated_site_crawler_payload_quality_alert_notification_worker_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "generated-site-crawler-payload-quality-alert-notification-worker-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "generated-site-crawler-payload-quality-alert-notification-worker-daemon",
            "--worker-id",
            "payload-quality-notifier-a",
            "--target-key",
            "primary-alert-target",
            "--webhook-url",
            "https://alerts.example.test/payload-quality",
            "--webhook-url-env",
            "PAYLOAD_QUALITY_WEBHOOK_URL",
            "--webhook-url-file",
            "/run/secrets/payload-quality-webhook-url",
            "--send",
            "--timeout-seconds",
            "9",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "180",
            "--retry-delay-seconds",
            "45",
            "--max-notifications-per-tick",
            "3",
            "--max-ticks",
            "1",
        ],
    ), patch(
        "webarchiver.main.run_generated_site_crawler_payload_quality_alert_notification_worker_daemon",
        return_value=payload,
    ) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="payload-quality-notifier-a",
        target_key="primary-alert-target",
        webhook_url="https://alerts.example.test/payload-quality",
        webhook_url_env="PAYLOAD_QUALITY_WEBHOOK_URL",
        webhook_url_file="/run/secrets/payload-quality-webhook-url",
        dry_run=False,
        allow_insecure_http=False,
        timeout_seconds=9,
        tick_interval_seconds=0.5,
        visibility_timeout_seconds=180,
        retry_delay_seconds=45,
        max_notifications_per_tick=3,
        max_ticks=1,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_generated_site_crawler_payload_quality_alert_notification_webhook_readiness_profile_prints_summary(
    capsys,
) -> None:
    payload = {
        "profile": "generated-site-crawler-payload-quality-alert-notification-webhook-readiness-profile-v1",
        "readiness_status": "ready",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "generated-site-crawler-payload-quality-alert-notification-webhook-readiness-profile",
            "--webhook-url-env",
            "PAYLOAD_QUALITY_WEBHOOK_URL",
            "--timeout-seconds",
            "9",
        ],
    ), patch(
        "webarchiver.main.generated_site_crawler_payload_quality_alert_notification_webhook_readiness_profile",
        return_value=payload,
    ) as readiness:
        main()

    readiness.assert_called_once_with(
        webhook_url=None,
        webhook_url_env="PAYLOAD_QUALITY_WEBHOOK_URL",
        webhook_url_file=None,
        allow_insecure_http=False,
        timeout_seconds=9,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_frontier_ready_queue_lag_notification_worker_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-worker-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "frontier-ready-queue-lag-notification-worker-daemon",
            "--worker-id",
            "frontier-lag-notifier-a",
            "--target-key",
            "ops-primary",
            "--webhook-url",
            "https://alerts.example.test/frontier-lag",
            "--send",
            "--timeout-seconds",
            "9",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "180",
            "--retry-delay-seconds",
            "45",
            "--max-notifications-per-tick",
            "3",
            "--max-ticks",
            "1",
        ],
    ), patch(
        "webarchiver.main.run_frontier_ready_queue_lag_notification_worker_daemon",
        return_value=payload,
    ) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="frontier-lag-notifier-a",
        target_key="ops-primary",
        webhook_url="https://alerts.example.test/frontier-lag",
        webhook_url_env=None,
        webhook_url_file=None,
        dry_run=False,
        allow_insecure_http=False,
        timeout_seconds=9,
        tick_interval_seconds=0.5,
        visibility_timeout_seconds=180,
        retry_delay_seconds=45,
        max_notifications_per_tick=3,
        max_ticks=1,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_frontier_worker_lease_liveness_notification_worker_daemon_prints_summary(capsys) -> None:
    payload = {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-worker-daemon-run-v1",
        "status": "stopped_after_max_ticks",
        "tick_count": 1,
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "frontier-worker-lease-liveness-notification-worker-daemon",
            "--worker-id",
            "frontier-liveness-notifier-a",
            "--target-key",
            "ops-primary",
            "--webhook-url",
            "https://alerts.example.test/frontier-worker-liveness",
            "--webhook-url-env",
            "FRONTIER_LIVENESS_WEBHOOK_URL",
            "--webhook-url-file",
            "/run/secrets/frontier-liveness-webhook-url",
            "--send",
            "--timeout-seconds",
            "9",
            "--tick-interval-seconds",
            "0.5",
            "--visibility-timeout-seconds",
            "180",
            "--retry-delay-seconds",
            "45",
            "--max-notifications-per-tick",
            "3",
            "--max-ticks",
            "1",
        ],
    ), patch(
        "webarchiver.main.run_frontier_worker_lease_liveness_notification_worker_daemon",
        return_value=payload,
    ) as daemon:
        main()

    daemon.assert_called_once_with(
        worker_id="frontier-liveness-notifier-a",
        target_key="ops-primary",
        webhook_url="https://alerts.example.test/frontier-worker-liveness",
        webhook_url_env="FRONTIER_LIVENESS_WEBHOOK_URL",
        webhook_url_file="/run/secrets/frontier-liveness-webhook-url",
        dry_run=False,
        allow_insecure_http=False,
        timeout_seconds=9,
        tick_interval_seconds=0.5,
        visibility_timeout_seconds=180,
        retry_delay_seconds=45,
        max_notifications_per_tick=3,
        max_ticks=1,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_frontier_worker_lease_liveness_notification_webhook_readiness_profile_prints_summary(capsys) -> None:
    payload = {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-webhook-readiness-profile-v1",
        "readiness_status": "ready",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "frontier-worker-lease-liveness-notification-webhook-readiness-profile",
            "--webhook-url-env",
            "FRONTIER_LIVENESS_WEBHOOK_URL",
            "--timeout-seconds",
            "9",
        ],
    ), patch(
        "webarchiver.main.frontier_worker_lease_liveness_notification_webhook_readiness_profile",
        return_value=payload,
    ) as readiness:
        main()

    readiness.assert_called_once_with(
        webhook_url=None,
        webhook_url_env="FRONTIER_LIVENESS_WEBHOOK_URL",
        webhook_url_file=None,
        allow_insecure_http=False,
        timeout_seconds=9,
    )
    assert json.loads(capsys.readouterr().out) == payload


def test_main_frontier_ready_queue_lag_notification_webhook_readiness_profile_prints_summary(capsys) -> None:
    payload = {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-webhook-readiness-profile-v1",
        "readiness_status": "ready",
    }

    with patch.object(
        sys,
        "argv",
        [
            "webarchiver",
            "frontier-ready-queue-lag-notification-webhook-readiness-profile",
            "--webhook-url-env",
            "FRONTIER_LAG_WEBHOOK_URL",
            "--timeout-seconds",
            "9",
        ],
    ), patch(
        "webarchiver.main.frontier_ready_queue_lag_notification_webhook_readiness_profile",
        return_value=payload,
    ) as readiness:
        main()

    readiness.assert_called_once_with(
        webhook_url=None,
        webhook_url_env="FRONTIER_LAG_WEBHOOK_URL",
        webhook_url_file=None,
        allow_insecure_http=False,
        timeout_seconds=9,
    )
    assert json.loads(capsys.readouterr().out) == payload
