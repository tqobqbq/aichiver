import ast
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import Base, FrontierDecisionAudit, FrontierLease


def test_core_tables_are_registered() -> None:
    table_names = set(Base.metadata.tables)
    assert "users" not in table_names
    assert "workspaces" not in table_names
    assert "workspace_members" not in table_names
    assert "plan_limits" not in table_names
    assert "access_tokens" not in table_names
    assert "audit_logs" not in table_names
    assert "apex_domains" in table_names
    assert "full_domains" in table_names
    assert "crawler_scripts" in table_names
    assert "script_trials" in table_names
    assert "script_routes" not in table_names
    assert "scheme_codes" in table_names
    assert "request_method_codes" in table_names
    assert "content_type_codes" in table_names
    assert "get_artifacts" in table_names
    assert "post_artifacts" in table_names
    assert "urls" in table_names
    assert "get_captures" in table_names
    assert "post_captures" in table_names
    assert "browser_sessions" not in table_names
    assert "browser_session_events" not in table_names
    assert "session_credentials" not in table_names
    assert "generated_script_runs" not in table_names
    assert "generated_script_run_benchmarks" not in table_names
    assert "generated_script_run_prompts" not in table_names
    assert "generated_learning_sample_labels" not in table_names
    assert "generated_learning_snapshot_manifests" not in table_names
    assert "generated_learning_snapshot_export_work_items" not in table_names
    assert "generated_learning_snapshot_export_results" not in table_names
    assert "generated_ai_call_quota_ledger" not in table_names
    assert "generated_prompt_model_rollout_decisions" not in table_names
    assert "generated_prompt_model_offline_replay_work_items" not in table_names
    assert "generated_prompt_model_offline_replay_results" not in table_names
    assert "generated_crawler_automation_requests" in table_names
    assert "generated_site_crawlers" in table_names
    assert "generated_site_crawler_payloads" in table_names
    assert "generated_site_crawler_payload_extraction_work_items" in table_names
    assert "generated_site_crawler_payload_quality_alert_notifications" not in table_names
    assert "generated_site_crawler_selector_repair_trials" not in table_names
    assert "generated_site_crawler_selector_repair_approvals" not in table_names
    assert "generated_site_crawler_selector_update_proposals" not in table_names
    assert "generated_site_crawler_selector_materialization_requests" not in table_names
    assert "generated_site_crawler_selector_patch_artifacts" not in table_names
    assert "capture_search_documents" in table_names
    assert "search_index_alert_notifications" not in table_names
    assert "search_index_worker_fleet_recommendations" not in table_names
    assert "search_index_worker_fleet_targets" not in table_names
    assert "replay_urlkey_capture_index" in table_names
    assert "capture_payload_digest_index" in table_names
    assert "artifact_storage_deletion_approvals" not in table_names
    assert "artifact_storage_fixity_results" not in table_names
    assert "artifact_storage_fixity_work_items" not in table_names
    assert "artifact_storage_inventory_manifest_runs" not in table_names
    assert "frontier_decision_audits" not in table_names
    assert "frontier_leases" not in table_names
    assert "frontier_result_commits" in table_names
    assert "frontier_worker_leases" in table_names
    assert "frontier_ready_queue_lag_notifications" not in table_names
    assert "frontier_worker_lease_liveness_notifications" not in table_names
    assert "crawl_jobs" in table_names
    assert "frontier_attempts" in table_names
    assert "host_budget_states" in table_names
    assert "frontier_learning_events" in table_names
    assert "topic_link_edges" in table_names
    assert "crawl_frontier" not in table_names


def test_non_core_tables_are_removed_from_final_schema() -> None:
    removed_tables = {
        "browser_sessions",
        "browser_session_events",
        "session_credentials",
        "generated_script_runs",
        "generated_script_run_benchmarks",
        "generated_script_run_prompts",
        "generated_learning_sample_labels",
        "generated_learning_snapshot_manifests",
        "generated_learning_snapshot_export_work_items",
        "generated_learning_snapshot_export_results",
        "generated_ai_call_quota_ledger",
        "generated_ai_provider_price_versions",
        "generated_ai_provider_billing_reconciliations",
        "generated_ai_budget_approvals",
        "generated_prompt_model_rollout_decisions",
        "generated_prompt_model_offline_replay_work_items",
        "generated_prompt_model_offline_replay_results",
        "generated_script_benchmark_datasets",
        "generated_script_benchmark_urls",
        "generated_site_crawler_payload_lsh_bands",
        "generated_site_crawler_payload_similarity_verifications",
        "generated_site_crawler_payload_quality_alert_notifications",
        "generated_site_crawler_selector_repair_trials",
        "generated_site_crawler_selector_repair_approvals",
        "generated_site_crawler_selector_update_proposals",
        "generated_site_crawler_selector_materialization_requests",
        "generated_site_crawler_selector_patch_artifacts",
        "artifact_storage_deletion_approvals",
        "artifact_storage_price_versions",
        "artifact_storage_billing_reconciliations",
        "artifact_storage_invoice_line_summaries",
        "artifact_storage_cost_allocations",
        "artifact_storage_cost_allocation_rules",
        "artifact_storage_fixity_results",
        "artifact_storage_fixity_work_items",
        "artifact_storage_inventory_manifest_runs",
        "preservation_event_log",
        "search_index_alert_notifications",
        "frontier_ready_queue_lag_notifications",
        "frontier_worker_lease_liveness_notifications",
        "search_index_worker_fleet_recommendations",
        "search_index_worker_fleet_targets",
        "frontier_decision_audits",
        "frontier_leases",
        "frontier_attempt_cold_export_manifests",
    }

    assert removed_tables.isdisjoint(Base.metadata.tables)


def test_deleted_frontier_table_compat_rows_are_dynamic_non_dataclasses() -> None:
    assert "__dataclass_fields__" not in FrontierDecisionAudit.__dict__
    assert "__dataclass_fields__" not in FrontierLease.__dict__
    assert (FrontierLease.expires_at <= object()).operator.__name__ == "le"
    assert FrontierDecisionAudit().missing_runtime_field is None


def test_removed_compat_table_query_sites_are_explicitly_allowlisted() -> None:
    removed_model_names = {
        "ArtifactStorageBillingReconciliation",
        "ArtifactStorageCostAllocation",
        "ArtifactStorageCostAllocationRule",
        "ArtifactStorageDeletionApproval",
        "ArtifactStorageFixityResult",
        "ArtifactStorageInventoryManifestRun",
        "ArtifactStorageInvoiceLineSummary",
        "ArtifactStoragePriceVersion",
        "GeneratedAiBudgetApproval",
        "GeneratedAiCallQuotaLedger",
        "GeneratedAiProviderBillingReconciliation",
        "GeneratedAiProviderPriceVersion",
        "GeneratedLearningSampleLabel",
        "GeneratedLearningSnapshotExportResult",
        "GeneratedLearningSnapshotExportWorkItem",
        "GeneratedLearningSnapshotManifest",
        "GeneratedScriptBenchmarkUrl",
        "GeneratedSiteCrawlerSelectorMaterializationRequest",
        "GeneratedSiteCrawlerSelectorPatchArtifact",
        "GeneratedSiteCrawlerSelectorRepairApproval",
        "GeneratedSiteCrawlerSelectorRepairTrial",
        "GeneratedSiteCrawlerSelectorUpdateProposal",
    }
    expected_sites = {
        ("src/webarchiver/application/generated_site_crawlers.py", "approve_selector_drift_candidate_selector_trial", "GeneratedSiteCrawlerSelectorRepairApproval"),
        ("src/webarchiver/application/generated_site_crawlers.py", "approve_selector_drift_candidate_selector_trial", "GeneratedSiteCrawlerSelectorRepairTrial"),
        ("src/webarchiver/application/generated_site_crawlers.py", "apply_selector_drift_selector_patch_artifact", "GeneratedSiteCrawlerSelectorPatchArtifact"),
        ("src/webarchiver/application/generated_site_crawlers.py", "materialize_selector_drift_deterministic_patch_artifact", "GeneratedSiteCrawlerSelectorMaterializationRequest"),
        ("src/webarchiver/application/generated_site_crawlers.py", "materialize_selector_drift_deterministic_patch_artifact", "GeneratedSiteCrawlerSelectorPatchArtifact"),
        ("src/webarchiver/application/generated_site_crawlers.py", "post_apply_live_payload_trial_selector_drift_selector_patch_artifact", "GeneratedSiteCrawlerSelectorPatchArtifact"),
        ("src/webarchiver/application/generated_site_crawlers.py", "post_apply_source_trial_selector_drift_selector_patch_artifact", "GeneratedSiteCrawlerSelectorPatchArtifact"),
        ("src/webarchiver/application/generated_site_crawlers.py", "post_apply_trial_selector_drift_selector_patch_artifact", "GeneratedSiteCrawlerSelectorPatchArtifact"),
        ("src/webarchiver/application/generated_site_crawlers.py", "process_selector_drift_selector_materialization_request", "GeneratedSiteCrawlerSelectorMaterializationRequest"),
        ("src/webarchiver/application/generated_site_crawlers.py", "record_selector_drift_candidate_selector_trials", "GeneratedSiteCrawlerSelectorRepairTrial"),
        ("src/webarchiver/application/generated_site_crawlers.py", "record_selector_drift_selector_materialization_request", "GeneratedSiteCrawlerSelectorMaterializationRequest"),
        ("src/webarchiver/application/generated_site_crawlers.py", "record_selector_drift_selector_materialization_request", "GeneratedSiteCrawlerSelectorUpdateProposal"),
        ("src/webarchiver/application/generated_site_crawlers.py", "record_selector_drift_selector_patch_artifact", "GeneratedSiteCrawlerSelectorMaterializationRequest"),
        ("src/webarchiver/application/generated_site_crawlers.py", "record_selector_drift_selector_patch_artifact", "GeneratedSiteCrawlerSelectorPatchArtifact"),
        ("src/webarchiver/application/generated_site_crawlers.py", "record_selector_drift_selector_update_proposal", "GeneratedSiteCrawlerSelectorRepairApproval"),
        ("src/webarchiver/application/generated_site_crawlers.py", "record_selector_drift_selector_update_proposal", "GeneratedSiteCrawlerSelectorUpdateProposal"),
        ("src/webarchiver/application/generated_site_crawlers.py", "review_selector_drift_selector_patch_promotion", "GeneratedSiteCrawlerSelectorPatchArtifact"),
        ("src/webarchiver/application/generated_site_crawlers.py", "rollback_selector_drift_selector_patch_artifact", "GeneratedSiteCrawlerSelectorPatchArtifact"),
        ("src/webarchiver/application/generated_site_crawlers.py", "selector_patch_auto_promotion_controller", "GeneratedSiteCrawlerSelectorPatchArtifact"),
        ("src/webarchiver/application/generated_site_crawlers.py", "selector_patch_deployment_rollout_controller", "GeneratedSiteCrawlerSelectorPatchArtifact"),
        ("src/webarchiver/application/generated_site_crawlers.py", "selector_patch_health_rollback_controller", "GeneratedSiteCrawlerSelectorPatchArtifact"),
        ("src/webarchiver/application/generated_site_crawlers.py", "selector_patch_holdout_profile", "GeneratedSiteCrawlerSelectorPatchArtifact"),
        ("src/webarchiver/application/generated_site_crawlers.py", "selector_patch_registry_promotion_controller", "GeneratedSiteCrawlerSelectorPatchArtifact"),
        ("src/webarchiver/application/generated_site_crawlers.py", "selector_patch_schedule_activation_controller", "GeneratedSiteCrawlerSelectorPatchArtifact"),
        ("src/webarchiver/application/generated_site_crawlers.py", "selector_patch_schedule_request_enqueue_controller", "GeneratedSiteCrawlerSelectorPatchArtifact"),
        ("src/webarchiver/application/generated_site_crawlers.py", "selector_patch_script_registry_activation_controller", "GeneratedSiteCrawlerSelectorPatchArtifact"),
        ("src/webarchiver/application/generated_site_crawlers.py", "verify_selector_drift_selector_patch_artifact", "GeneratedSiteCrawlerSelectorPatchArtifact"),
        ("src/webarchiver/application/storage_lifecycle.py", "_artifact_storage_cost_allocation_rules_for_reconciliation", "ArtifactStorageCostAllocationRule"),
        ("src/webarchiver/application/storage_lifecycle.py", "_artifact_storage_deletion_plan_decisions", "ArtifactStorageDeletionApproval"),
        ("src/webarchiver/application/storage_lifecycle.py", "_artifact_storage_invoice_line_summary_totals", "ArtifactStorageInvoiceLineSummary"),
        ("src/webarchiver/application/storage_lifecycle.py", "_artifact_storage_price_rows_for_reconciliation", "ArtifactStoragePriceVersion"),
        ("src/webarchiver/application/storage_lifecycle.py", "_select_artifact_storage_reconciliation_for_allocation", "ArtifactStorageBillingReconciliation"),
        ("src/webarchiver/application/storage_lifecycle.py", "apply_artifact_storage_cost_allocation_rules", "ArtifactStorageCostAllocation"),
        ("src/webarchiver/application/storage_lifecycle.py", "artifact_storage_billing_reconciliation_profile", "ArtifactStorageBillingReconciliation"),
        ("src/webarchiver/application/storage_lifecycle.py", "artifact_storage_cost_allocation_profile", "ArtifactStorageCostAllocation"),
        ("src/webarchiver/application/storage_lifecycle.py", "artifact_storage_cost_allocation_rule_profile", "ArtifactStorageCostAllocationRule"),
        ("src/webarchiver/application/storage_lifecycle.py", "artifact_storage_cost_observation_profile", "ArtifactStorageFixityResult"),
        ("src/webarchiver/application/storage_lifecycle.py", "artifact_storage_cost_observation_profile", "ArtifactStorageInventoryManifestRun"),
        ("src/webarchiver/application/storage_lifecycle.py", "artifact_storage_inventory_manifest_ledger_reconciliation_profile", "ArtifactStorageInventoryManifestRun"),
        ("src/webarchiver/application/storage_lifecycle.py", "artifact_storage_invoice_line_summary_profile", "ArtifactStorageInvoiceLineSummary"),
        ("src/webarchiver/application/storage_lifecycle.py", "artifact_storage_price_table_profile", "ArtifactStoragePriceVersion"),
        ("src/webarchiver/application/storage_lifecycle.py", "record_artifact_storage_billing_reconciliation", "ArtifactStorageBillingReconciliation"),
        ("src/webarchiver/application/storage_lifecycle.py", "record_artifact_storage_cost_allocation", "ArtifactStorageCostAllocation"),
        ("src/webarchiver/application/storage_lifecycle.py", "record_artifact_storage_cost_allocation_rule", "ArtifactStorageCostAllocationRule"),
        ("src/webarchiver/application/storage_lifecycle.py", "record_artifact_storage_invoice_line_summary", "ArtifactStorageInvoiceLineSummary"),
        ("src/webarchiver/application/storage_lifecycle.py", "record_artifact_storage_price_version", "ArtifactStoragePriceVersion"),
        ("src/webarchiver/application/generated_runs.py", "_ai_budget_approval_profile", "GeneratedAiBudgetApproval"),
        ("src/webarchiver/application/generated_runs.py", "_ai_provider_price_table_profile", "GeneratedAiProviderPriceVersion"),
        ("src/webarchiver/application/generated_runs.py", "_enforce_ai_budget_approval", "GeneratedAiBudgetApproval"),
        ("src/webarchiver/application/generated_runs.py", "_record_ai_budget_approval", "GeneratedAiBudgetApproval"),
        ("src/webarchiver/application/generated_runs.py", "_record_ai_call_quota_ledger", "GeneratedAiCallQuotaLedger"),
        ("src/webarchiver/application/generated_runs.py", "_record_ai_provider_billing_reconciliation", "GeneratedAiCallQuotaLedger"),
        ("src/webarchiver/application/generated_runs.py", "_record_ai_provider_billing_reconciliation", "GeneratedAiProviderBillingReconciliation"),
        ("src/webarchiver/application/generated_runs.py", "_record_ai_provider_billing_reconciliation", "GeneratedAiProviderPriceVersion"),
        ("src/webarchiver/application/generated_runs.py", "_record_ai_provider_price_version", "GeneratedAiProviderPriceVersion"),
        ("src/webarchiver/application/generated_runs.py", "_learning_holdout_dataset_package_profile", "GeneratedLearningSampleLabel"),
        ("src/webarchiver/application/generated_runs.py", "_learning_holdout_label_readiness_profile", "GeneratedLearningSampleLabel"),
        ("src/webarchiver/application/generated_runs.py", "_learning_label_studio_task_export_profile", "GeneratedLearningSampleLabel"),
        ("src/webarchiver/application/generated_runs.py", "_learning_sample_label_profile", "GeneratedLearningSampleLabel"),
        ("src/webarchiver/application/generated_runs.py", "_enqueue_learning_snapshot_export_work_items", "GeneratedLearningSnapshotExportWorkItem"),
        ("src/webarchiver/application/generated_runs.py", "_enqueue_learning_snapshot_export_work_items", "GeneratedLearningSnapshotManifest"),
        ("src/webarchiver/application/generated_runs.py", "_claim_next_learning_snapshot_export_work_item", "GeneratedLearningSnapshotExportWorkItem"),
        ("src/webarchiver/application/generated_runs.py", "_learning_snapshot_export_artifact_fixity_profile", "GeneratedLearningSnapshotExportResult"),
        ("src/webarchiver/application/generated_runs.py", "_learning_snapshot_export_result_profile", "GeneratedLearningSnapshotExportResult"),
        ("src/webarchiver/application/generated_runs.py", "_learning_snapshot_export_work_item_by_id", "GeneratedLearningSnapshotExportWorkItem"),
        ("src/webarchiver/application/generated_runs.py", "_learning_snapshot_export_work_item_profile", "GeneratedLearningSnapshotExportWorkItem"),
        ("src/webarchiver/application/generated_runs.py", "_learning_snapshot_manifest_profile", "GeneratedLearningSnapshotManifest"),
        ("src/webarchiver/application/generated_runs.py", "_reclaim_expired_learning_snapshot_export_work_items", "GeneratedLearningSnapshotExportWorkItem"),
        ("src/webarchiver/application/generated_runs.py", "_record_learning_snapshot_export_artifact_fixity", "GeneratedLearningSnapshotExportResult"),
        ("src/webarchiver/application/generated_runs.py", "_record_learning_snapshot_export_result", "GeneratedLearningSnapshotExportResult"),
        ("src/webarchiver/application/generated_runs.py", "_record_learning_sample_label", "GeneratedLearningSampleLabel"),
        ("src/webarchiver/application/generated_runs.py", "_record_learning_snapshot_manifest", "GeneratedLearningSnapshotManifest"),
        ("src/webarchiver/application/generated_benchmarks.py", "_dataset_url_rows", "GeneratedScriptBenchmarkUrl"),
    }
    actual_sites = _removed_compat_table_query_sites(removed_model_names)

    assert actual_sites == expected_sites


def _removed_compat_table_query_sites(removed_model_names: set[str]) -> set[tuple[str, str, str]]:
    root = Path(__file__).resolve().parents[2]
    relative_paths = [
        Path("src/webarchiver/application/generated_site_crawlers.py"),
        Path("src/webarchiver/application/generated_benchmarks.py"),
        Path("src/webarchiver/application/generated_runs.py"),
        Path("src/webarchiver/application/storage_lifecycle.py"),
    ]
    actual_sites: set[tuple[str, str, str]] = set()
    for relative_path in relative_paths:
        tree = ast.parse((root / relative_path).read_text(encoding="utf-8"))
        parents: dict[ast.AST, ast.AST] = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if not isinstance(node.func, ast.Attribute) or node.func.attr != "query" or not node.args:
                continue
            model = node.args[0]
            if not isinstance(model, ast.Name) or model.id not in removed_model_names:
                continue
            owner = node
            while owner is not None and not isinstance(owner, ast.FunctionDef):
                owner = parents.get(owner)
            function_name = owner.name if owner is not None else "<module>"
            actual_sites.add((str(relative_path), function_name, model.id))
    return actual_sites


def test_topic_learning_loop_tables_are_registered() -> None:
    table_names = set(Base.metadata.tables)
    assert "topic_scorer_versions" in table_names
    assert "topic_learning_runs" in table_names
    assert "branch_yield_metrics" in table_names


def test_frontier_strategy_version_table_is_registered() -> None:
    table_names = set(Base.metadata.tables)
    assert "frontier_strategy_versions" in table_names


def test_frontier_strategy_version_table_columns() -> None:
    table = Base.metadata.tables["frontier_strategy_versions"]
    assert {
        "name",
        "version",
        "status",
        "descriptor_json",
        "activated_at",
        "created_by_event_id",
        "metadata_json",
    }.issubset({column.name for column in table.c})
    assert table.c.version.nullable is False
    assert table.c.descriptor_json.nullable is False



def test_artifact_payload_contract_metadata_columns() -> None:
    for table_name in ("get_artifacts", "post_artifacts"):
        table = Base.metadata.tables[table_name]
        assert {
            "payload_kind",
            "payload_role",
            "payload_storage_backend",
            "payload_hash_algorithm",
        }.issubset({column.name for column in table.c})
        assert table.c.payload_kind.nullable is True
        assert table.c.payload_role.nullable is True
        assert table.c.payload_storage_backend.nullable is True
        assert table.c.payload_hash_algorithm.nullable is True


def test_pending_network_response_external_body_metadata_columns_and_indexes() -> None:
    table = Base.metadata.tables["pending_network_responses"]

    assert {
        "body_storage_backend",
        "body_storage_path",
        "body_digest",
        "body_compression_codec",
        "body_uncompressed_size",
        "body_compressed_size",
        "body_storage_json",
    }.issubset({column.name for column in table.c})
    assert table.c.body_bytes.nullable is False
    assert table.c.body_storage_backend.nullable is True
    assert table.c.body_storage_path.nullable is True
    assert table.c.body_digest.nullable is True
    assert table.c.body_uncompressed_size.nullable is True
    assert table.c.body_compressed_size.nullable is True
    assert any(
        index.name == "ix_pending_network_responses_body_digest"
        and [column.name for column in index.columns] == ["body_digest"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_pending_network_responses_body_storage_path"
        and [column.name for column in index.columns] == ["body_storage_backend", "body_storage_path"]
        for index in table.indexes
    )


def test_frontier_worker_lease_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["frontier_worker_leases"]

    assert {
        "worker_id",
        "shard_id",
        "host_partition_id",
        "lease_generation",
        "status",
        "acquired_at",
        "renewed_at",
        "expires_at",
        "lease_duration_seconds",
        "heartbeat_interval_seconds",
        "transition_count",
        "worker_set_hash",
        "lease_json",
    }.issubset({column.name for column in table.c})
    assert table.c.worker_id.nullable is False
    assert table.c.shard_id.nullable is False
    assert table.c.lease_generation.nullable is False
    assert table.c.expires_at.nullable is False
    assert any(index.name == "ix_frontier_worker_leases_status_expires" for index in table.indexes)
    assert any(
        index.name == "ix_frontier_worker_leases_worker_generation_status_expires"
        and [column.name for column in index.columns]
        == ["worker_id", "lease_generation", "status", "expires_at"]
        for index in table.indexes
    )
    assert any(
        constraint.name == "uq_frontier_worker_leases_shard"
        and {column.name for column in constraint.columns} == {"shard_id"}
        for constraint in table.constraints
    )


def test_frontier_result_commit_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["frontier_result_commits"]

    assert {
        "commit_key",
        "frontier_lease_id",
        "frontier_attempt_id",
        "url_id",
        "attempt_status",
        "commit_status",
        "lease_token_hash_prefix",
        "committed_at",
        "commit_json",
    }.issubset({column.name for column in table.c})
    assert table.c.commit_key.nullable is False
    assert table.c.frontier_lease_id.nullable is False
    assert table.c.frontier_attempt_id.nullable is False
    assert table.c.url_id.nullable is False
    assert table.c.attempt_status.nullable is False
    assert table.c.commit_status.nullable is False
    assert table.c.committed_at.nullable is False
    assert table.c.commit_json.nullable is False
    assert any(
        constraint.name == "uq_frontier_result_commits_commit_key"
        and {column.name for column in constraint.columns} == {"commit_key"}
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_frontier_result_commits_lease_attempt_url_status"
        and [column.name for column in index.columns]
        == ["frontier_lease_id", "frontier_attempt_id", "url_id", "commit_status"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_frontier_result_commits_status_created"
        and [column.name for column in index.columns] == ["commit_status", "created_at"]
        for index in table.indexes
    )


def test_generated_crawler_automation_request_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["generated_crawler_automation_requests"]

    assert {
        "run_key",
        "script_id",
        "latest_run_id",
        "automation_kind",
        "automation_status",
        "deployment_status",
        "trigger",
        "request_status",
        "requested_at",
        "request_json",
        "claimed_by_worker",
        "claimed_at",
        "claim_expires_at",
        "claim_token_hash",
        "claim_token_hash_prefix",
        "claim_count",
        "claim_json",
        "completed_at",
        "completion_status",
        "completion_json",
        "schedule_cursor_processed_at",
    }.issubset({column.name for column in table.c})
    assert table.c.run_key.nullable is False
    assert table.c.script_id.nullable is False
    assert table.c.automation_kind.nullable is False
    assert table.c.automation_status.nullable is False
    assert table.c.deployment_status.nullable is False
    assert table.c.trigger.nullable is False
    assert table.c.request_status.nullable is False
    assert table.c.requested_at.nullable is False
    assert table.c.request_json.nullable is False
    assert table.c.claimed_by_worker.nullable is True
    assert table.c.claimed_at.nullable is True
    assert table.c.claim_expires_at.nullable is True
    assert table.c.claim_token_hash.nullable is True
    assert table.c.claim_token_hash_prefix.nullable is True
    assert table.c.claim_count.nullable is False
    assert table.c.claim_json.nullable is True
    assert table.c.completed_at.nullable is True
    assert table.c.completion_status.nullable is True
    assert table.c.completion_json.nullable is True
    assert table.c.schedule_cursor_processed_at.nullable is True
    assert any(
        constraint.name == "uq_generated_crawler_automation_requests_run_key"
        and {column.name for column in constraint.columns} == {"run_key"}
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_generated_crawler_automation_requests_kind_status"
        and [column.name for column in index.columns] == ["automation_kind", "request_status", "requested_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_crawler_automation_requests_kind_auto_req"
        and [column.name for column in index.columns]
        == ["automation_kind", "automation_status", "request_status", "requested_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_crawler_automation_requests_status_requested"
        and [column.name for column in index.columns] == ["request_status", "requested_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_crawler_automation_requests_status_claim_expires"
        and [column.name for column in index.columns] == ["request_status", "claim_expires_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_crawler_automation_requests_worker_status_expires"
        and [column.name for column in index.columns] == ["claimed_by_worker", "request_status", "claim_expires_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_crawler_automation_requests_status_completed"
        and [column.name for column in index.columns] == ["request_status", "completed_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_crawler_automation_requests_site_schedule_cursor"
        and [column.name for column in index.columns]
        == [
            "automation_kind",
            "automation_status",
            "request_status",
            "schedule_cursor_processed_at",
            "completed_at",
        ]
        for index in table.indexes
    )






def test_generated_site_crawler_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["generated_site_crawlers"]

    assert {
        "crawler_key",
        "apex_domain_id",
        "script_id",
        "latest_run_id",
        "route_package_id",
        "site_name",
        "owner",
        "status",
        "deployment_status",
        "schedule_status",
        "review_status",
        "scope_json",
        "seed_urls_json",
        "topic_objective_json",
        "schedule_json",
        "field_schema_json",
        "quality_slo_json",
        "storage_policy_json",
        "reviewed_at",
        "reviewer",
        "review_note",
        "last_scheduled_at",
        "next_due_at",
        "last_success_at",
        "last_failure_at",
        "metadata_json",
        "created_at",
        "updated_at",
    }.issubset({column.name for column in table.c})
    assert table.c.crawler_key.nullable is False
    assert table.c.script_id.nullable is False
    assert table.c.status.nullable is False
    assert table.c.deployment_status.nullable is False
    assert table.c.schedule_status.nullable is False
    assert table.c.review_status.nullable is False
    assert table.c.scope_json.nullable is False
    assert table.c.topic_objective_json.nullable is False
    assert table.c.schedule_json.nullable is False
    assert table.c.quality_slo_json.nullable is False
    assert table.c.storage_policy_json.nullable is False
    assert any(
        constraint.name == "uq_generated_site_crawlers_crawler_key"
        and {column.name for column in constraint.columns} == {"crawler_key"}
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_generated_site_crawlers_status_next_due"
        and [column.name for column in index.columns] == ["status", "next_due_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_site_crawlers_schedule_due"
        and [column.name for column in index.columns] == ["status", "schedule_status", "review_status", "next_due_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_site_crawlers_script_status"
        and [column.name for column in index.columns] == ["script_id", "status"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_site_crawlers_apex_status"
        and [column.name for column in index.columns] == ["apex_domain_id", "status"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_site_crawlers_review_status"
        and [column.name for column in index.columns] == ["review_status", "updated_at"]
        for index in table.indexes
    )


def test_generated_site_crawler_payload_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["generated_site_crawler_payloads"]

    assert {
        "site_crawler_id",
        "generated_run_id",
        "script_id",
        "source_capture_kind",
        "source_capture_id",
        "idempotency_key",
        "payload_storage_key",
        "payload_digest",
        "payload_size_bytes",
        "payload_content_type",
        "payload_kind",
        "payload_role",
        "payload_storage_backend",
        "payload_hash_algorithm",
        "content_signature_algorithm",
        "content_signature",
        "duplicate_of_payload_id",
        "near_duplicate_decision",
        "storage_decision",
        "decision_reason",
        "template_noise_ratio",
        "source_response_digest",
        "schema_version",
        "selector_version",
        "storage_policy_json",
        "provenance_json",
        "created_at",
    }.issubset({column.name for column in table.c})
    assert table.c.site_crawler_id.nullable is False
    assert table.c.generated_run_id.nullable is False
    assert table.c.script_id.nullable is False
    assert table.c.idempotency_key.nullable is False
    assert table.c.payload_storage_key.nullable is True
    assert table.c.payload_digest.nullable is True
    assert table.c.payload_kind.nullable is False
    assert table.c.payload_role.nullable is False
    assert table.c.payload_storage_backend.nullable is False
    assert table.c.payload_hash_algorithm.nullable is False
    assert table.c.content_signature_algorithm.nullable is True
    assert table.c.content_signature.nullable is True
    assert table.c.duplicate_of_payload_id.nullable is True
    assert table.c.near_duplicate_decision.nullable is True
    assert table.c.storage_decision.nullable is False
    assert table.c.decision_reason.nullable is False
    assert table.c.storage_policy_json.nullable is False
    assert any(
        constraint.name == "uq_generated_site_crawler_payloads_idempotency_key"
        and {column.name for column in constraint.columns} == {"idempotency_key"}
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_generated_site_crawler_payloads_crawler_created"
        and [column.name for column in index.columns] == ["site_crawler_id", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_site_crawler_payloads_run_decision"
        and [column.name for column in index.columns] == ["generated_run_id", "storage_decision"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_site_crawler_payloads_digest"
        and [column.name for column in index.columns] == ["payload_digest", "payload_size_bytes"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_site_crawler_payloads_signature"
        and [column.name for column in index.columns] == ["site_crawler_id", "content_signature", "storage_decision"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_site_crawler_payloads_global_signature"
        and [column.name for column in index.columns] == ["content_signature", "storage_decision", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_site_crawler_payloads_duplicate_of"
        and [column.name for column in index.columns] == ["duplicate_of_payload_id"]
        for index in table.indexes
    )









def test_replay_urlkey_capture_index_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["replay_urlkey_capture_index"]

    assert {
        "urlkey_hash_prefix",
        "urlkey",
        "timestamp",
        "capture_datetime",
        "capture_kind",
        "capture_id",
        "url_id",
        "http_status",
        "mime",
        "digest",
        "created_at",
        "updated_at",
    }.issubset({column.name for column in table.c})
    assert table.c.urlkey_hash_prefix.nullable is False
    assert table.c.urlkey.nullable is False
    assert table.c.timestamp.nullable is False
    assert table.c.capture_datetime.nullable is False
    assert table.c.capture_kind.nullable is False
    assert table.c.capture_id.nullable is False
    assert any(
        constraint.name == "uq_replay_urlkey_capture_index_capture"
        and {column.name for column in constraint.columns} == {"capture_kind", "capture_id"}
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_replay_urlkey_capture_index_lookup"
        and [column.name for column in index.columns]
        == ["urlkey_hash_prefix", "urlkey", "timestamp", "capture_kind", "capture_id"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_replay_urlkey_capture_index_capture_datetime"
        and [column.name for column in index.columns] == ["capture_datetime"]
        for index in table.indexes
    )


def test_capture_payload_digest_index_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["capture_payload_digest_index"]

    assert {
        "payload_digest",
        "digest_prefix",
        "shard_id",
        "content_length",
        "content_length_bucket_bytes",
        "content_type_code",
        "capture_kind",
        "capture_id",
        "artifact_id",
        "captured_at",
        "created_at",
        "updated_at",
    }.issubset({column.name for column in table.c})
    assert table.c.payload_digest.nullable is False
    assert table.c.digest_prefix.nullable is False
    assert table.c.shard_id.nullable is False
    assert table.c.content_length.nullable is False
    assert table.c.content_length_bucket_bytes.nullable is False
    assert table.c.capture_kind.nullable is False
    assert table.c.capture_id.nullable is False
    assert table.c.artifact_id.nullable is False
    assert table.c.captured_at.nullable is False
    assert any(
        constraint.name == "uq_capture_payload_digest_index_capture"
        and {column.name for column in constraint.columns} == {"capture_kind", "capture_id"}
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_capture_payload_digest_index_lookup"
        and [column.name for column in index.columns]
        == ["digest_prefix", "payload_digest", "content_length", "captured_at", "capture_kind", "capture_id"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_capture_payload_digest_index_shard"
        and [column.name for column in index.columns] == ["shard_id", "digest_prefix", "captured_at"]
        for index in table.indexes
    )



def test_topic_learning_loop_table_columns() -> None:
    scorer = Base.metadata.tables["topic_scorer_versions"]
    assert {
        "version",
        "status",
        "base_version",
        "scorer_kind",
        "weights_json",
        "thresholds_json",
        "evaluation_report_json",
        "created_by_event_id",
        "activated_at",
        "metadata_json",
    }.issubset(set(scorer.columns.keys()))

    run = Base.metadata.tables["topic_learning_runs"]
    assert {
        "status",
        "base_scorer_version",
        "candidate_scorer_version",
        "training_snapshot_json",
        "evaluation_report_json",
        "auto_activation_decision_json",
        "created_event_id",
        "finished_at",
        "error_json",
    }.issubset(set(run.columns.keys()))

    metric = Base.metadata.tables["branch_yield_metrics"]
    assert {
        "scope_type",
        "scope_key",
        "source_url_id",
        "host_key",
        "path_signature",
        "selected_count",
        "success_count",
        "failure_count",
        "strong_label_count",
        "weak_label_count",
        "irrelevant_label_count",
        "average_topic_score",
        "yield_score",
        "last_observed_at",
        "scorer_version",
        "metadata_json",
    }.issubset(set(metric.columns.keys()))


def test_topic_learning_loop_branch_yield_metric_version_contract() -> None:
    metric = Base.metadata.tables["branch_yield_metrics"]

    assert metric.c.scorer_version.nullable is False
    assert any(
        constraint.name == "uq_branch_yield_metrics_scope_version"
        and {column.name for column in constraint.columns} == {"scope_type", "scope_key", "scorer_version"}
        for constraint in metric.constraints
    )


def test_topic_learning_loop_indexes_are_registered() -> None:
    metric = Base.metadata.tables["branch_yield_metrics"]
    scorer = Base.metadata.tables["topic_scorer_versions"]

    assert "ix_branch_yield_metrics_yield" in {index.name for index in metric.indexes}
    assert "ix_topic_scorer_versions_kind_status" in {index.name for index in scorer.indexes}


def test_script_status_enum_uses_validated_name() -> None:
    assert [status.value for status in ScriptStatus] == ["draft", "trial", "validated", "active", "disabled"]
    assert not hasattr(ScriptStatus, "REVIEWED")


def test_sqlalchemy_enum_columns_store_public_values() -> None:
    expected_values = {
        ("crawler_scripts", "status"): ["draft", "trial", "validated", "active", "disabled"],
        ("script_trials", "ddl_mode"): ["simulate", "enabled"],
        ("get_captures", "trigger_type"): ["seed", "recrawl", "plugin", "manual"],
        ("get_captures", "status"): ["pending", "running", "completed", "failed"],
        ("post_captures", "trigger_type"): ["seed", "recrawl", "plugin", "manual"],
        ("post_captures", "status"): ["pending", "running", "completed", "failed"],
        ("route_package_trial_runs", "status"): ["running", "promoted", "rejected"],
        ("route_package_blocked_urls", "status"): ["blocked_trial_quota", "released", "fallback"],
    }

    for (table_name, column_name), values in expected_values.items():
        assert Base.metadata.tables[table_name].columns[column_name].type.enums == values


def test_url_table_exposes_latest_execution_state_columns() -> None:
    url_columns = set(Base.metadata.tables["urls"].columns.keys())

    assert "last_attempted_at" in url_columns
    assert "last_success_at" in url_columns
    assert "last_capture_id" in url_columns
    assert "last_http_status" in url_columns
    assert "last_error_kind" in url_columns
    assert "consecutive_failures" in url_columns
    assert "last_result_kind" not in url_columns


def test_domain_route_packages_table_registered() -> None:
    assert "domain_route_packages" in Base.metadata.tables




















def test_topic_frontier_tables_registered() -> None:
    table_names = set(Base.metadata.tables)
    assert "topic_frontier_states" in table_names
    assert "topic_page_labels" in table_names
    assert "topic_link_observations" in table_names
    assert "topic_link_edges" in table_names
    assert "topic_term_candidates" in table_names
    assert "topic_term_approvals" in table_names
    assert "topic_training_examples" in table_names


def test_topic_link_edge_table_exposes_compact_graph_columns() -> None:
    table = Base.metadata.tables["topic_link_edges"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "source_url_id",
        "target_url_id",
        "observation_count",
        "first_observed_at",
        "last_observed_at",
        "last_topic_score",
        "max_topic_score",
        "last_scorer_version",
        "created_at",
        "updated_at",
    }.issubset(columns)
    assert table.c.source_url_id.nullable is False
    assert table.c.target_url_id.nullable is False
    assert table.c.observation_count.nullable is False
    assert any(
        constraint.name == "uq_topic_link_edges_source_target"
        and {column.name for column in constraint.columns} == {"source_url_id", "target_url_id"}
        for constraint in table.constraints
    )


def test_topic_link_edge_indexes_support_source_target_and_score_lookup() -> None:
    table = Base.metadata.tables["topic_link_edges"]

    assert {
        "ix_topic_link_edges_source",
        "ix_topic_link_edges_target",
        "ix_topic_link_edges_target_score",
    }.issubset({index.name for index in table.indexes})


def test_topic_frontier_state_table_exposes_scheduler_state_columns() -> None:
    table = Base.metadata.tables["topic_frontier_states"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "url_id",
        "discovered_at",
        "discovery_depth",
        "discovery_source_url_id",
        "discovery_source_capture_kind",
        "discovery_source_capture_id",
        "crawl_status",
        "priority_score",
        "topic_score",
        "uncertainty_score",
        "score_breakdown_json",
        "suppression_reason",
        "retry_after",
        "revisit_after",
        "next_eligible_at",
        "last_selected_at",
        "selected_count",
        "success_count",
        "failure_count",
        "last_render_mode",
        "last_content_signature",
        "duplicate_cluster_key",
        "metadata_json",
        "created_at",
        "updated_at",
    }.issubset(columns)


def test_topic_frontier_state_indexes_duplicate_cluster_key_for_compact_dedupe_lookup() -> None:
    table = Base.metadata.tables["topic_frontier_states"]

    assert "ix_topic_frontier_states_duplicate_cluster" in {index.name for index in table.indexes}


def test_topic_frontier_state_indexes_next_eligible_at_for_compact_ready_scan() -> None:
    table = Base.metadata.tables["topic_frontier_states"]

    assert "ix_topic_frontier_states_status_next_eligible_priority" in {index.name for index in table.indexes}


def test_alembic_revision_graph_is_squashed_to_final_schema_head() -> None:
    versions_dir = Path(__file__).resolve().parents[2] / "migrations" / "versions"
    migration_files = sorted(
        path.name for path in versions_dir.glob("*.py") if path.name != "__init__.py"
    )
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    config.set_main_option("path_separator", "os")
    script = ScriptDirectory.from_config(config)
    heads = script.get_heads()
    final_revision = script.get_revision("0099_add_capture_search_document_search_vector")

    assert migration_files == ["0099_add_capture_search_document_search_vector.py"]
    assert heads == ["0099_add_capture_search_document_search_vector"]
    assert final_revision is not None
    assert final_revision.down_revision is None


def test_frontier_ready_queue_table_exposes_hot_queue_key_columns() -> None:
    table = Base.metadata.tables["frontier_ready_queue"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "url_id",
        "topic_frontier_state_id",
        "apex_domain_id",
        "full_domain_id",
        "shard_id",
        "ready_bucket",
        "ready_at",
        "priority_desc",
        "priority_score",
        "crawl_status",
        "eligible_by_domain",
        "suppression_hint",
        "should_render",
        "canonical_hash_prefix",
        "host_hash_prefix",
        "row_key_json",
        "created_at",
        "updated_at",
    }.issubset(columns)
    assert table.c.url_id.nullable is False
    assert table.c.shard_id.nullable is False
    assert table.c.ready_bucket.nullable is False
    assert table.c.ready_at.nullable is False
    assert table.c.priority_desc.nullable is False


def test_frontier_ready_queue_indexes_support_shard_ready_claims_and_url_sync() -> None:
    table = Base.metadata.tables["frontier_ready_queue"]

    assert {
        "uq_frontier_ready_queue_url",
        "ix_frontier_ready_queue_ready_claim",
        "ix_frontier_ready_queue_topic_claim_ordering",
        "ix_frontier_ready_queue_global_topic_claim_ordering",
        "ix_frontier_ready_queue_state",
        "ix_frontier_ready_queue_apex",
    }.issubset({item.name for item in (*table.indexes, *table.constraints)})


def test_capture_search_documents_table_exposes_index_columns() -> None:
    table = Base.metadata.tables["capture_search_documents"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "capture_kind",
        "capture_id",
        "url_id",
        "final_url",
        "original_url",
        "http_status",
        "captured_at",
        "document",
        "indexed_fields_json",
        "content_hash",
        "search_vector",
        "created_at",
        "updated_at",
    }.issubset(columns)


def test_search_index_work_item_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["search_index_work_items"]

    assert {
        "queue_key",
        "capture_kind",
        "capture_id",
        "source",
        "status",
        "attempt_count",
        "max_attempts",
        "next_attempt_at",
        "claimed_by",
        "lease_expires_at",
        "last_result_status",
        "last_error_kind",
        "work_item_json",
        "created_at",
        "updated_at",
    }.issubset({column.name for column in table.c})
    assert table.c.queue_key.nullable is False
    assert table.c.capture_kind.nullable is False
    assert table.c.capture_id.nullable is False
    assert table.c.work_item_json.nullable is False
    assert any(constraint.name == "uq_search_index_work_items_queue_key" for constraint in table.constraints)
    assert any(
        index.name == "ix_search_index_work_items_ready"
        and [column.name for column in index.columns] == ["status", "next_attempt_at", "id"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_search_index_work_items_capture"
        and [column.name for column in index.columns] == ["capture_kind", "capture_id", "status"]
        for index in table.indexes
    )


def test_generated_site_crawler_payload_extraction_work_item_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["generated_site_crawler_payload_extraction_work_items"]

    assert {
        "queue_key",
        "site_crawler_id",
        "generated_run_id",
        "attempt_id",
        "crawl_job_id",
        "url_id",
        "source_capture_kind",
        "source_capture_id",
        "status",
        "attempt_count",
        "max_attempts",
        "next_attempt_at",
        "claimed_by",
        "claim_token_hash",
        "lease_expires_at",
        "last_result_status",
        "last_error_kind",
        "work_item_json",
        "created_at",
        "updated_at",
    }.issubset({column.name for column in table.c})
    assert table.c.queue_key.nullable is False
    assert table.c.site_crawler_id.nullable is False
    assert table.c.generated_run_id.nullable is False
    assert table.c.source_capture_kind.nullable is False
    assert table.c.source_capture_id.nullable is False
    assert table.c.work_item_json.nullable is False
    assert any(
        constraint.name == "uq_generated_site_crawler_payload_extraction_work_items_key"
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_generated_site_crawler_payload_extraction_work_items_ready"
        and [column.name for column in index.columns] == ["status", "next_attempt_at", "id"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_site_crawler_payload_extraction_work_items_crawler"
        and [column.name for column in index.columns] == ["site_crawler_id", "status", "next_attempt_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_site_crawler_payload_extraction_work_items_claim"
        and [column.name for column in index.columns] == ["claim_token_hash", "lease_expires_at"]
        for index in table.indexes
    )


def test_generated_site_crawler_payload_extraction_worker_lease_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["generated_site_crawler_payload_extraction_worker_leases"]

    assert {
        "worker_id",
        "worker_id_hash_prefix",
        "worker_group",
        "lease_generation",
        "status",
        "acquired_at",
        "renewed_at",
        "expires_at",
        "lease_duration_seconds",
        "heartbeat_interval_seconds",
        "transition_count",
        "worker_json",
        "created_at",
        "updated_at",
    }.issubset({column.name for column in table.c})
    assert table.c.worker_id.nullable is False
    assert table.c.worker_id_hash_prefix.nullable is False
    assert table.c.worker_group.nullable is False
    assert table.c.worker_json.nullable is False
    assert any(
        constraint.name == "uq_gscpewl_worker"
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_gscpewl_status_expires"
        and [column.name for column in index.columns] == ["status", "expires_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_gscpewl_generation_status_expires"
        and [column.name for column in index.columns] == ["worker_id", "lease_generation", "status", "expires_at"]
        for index in table.indexes
    )





def test_search_index_worker_lease_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["search_index_worker_leases"]

    assert {
        "worker_id",
        "worker_id_hash_prefix",
        "worker_group",
        "lease_generation",
        "status",
        "acquired_at",
        "renewed_at",
        "expires_at",
        "lease_duration_seconds",
        "heartbeat_interval_seconds",
        "transition_count",
        "worker_json",
        "created_at",
        "updated_at",
    }.issubset({column.name for column in table.c})
    assert table.c.worker_id.nullable is False
    assert table.c.worker_id_hash_prefix.nullable is False
    assert table.c.worker_group.nullable is False
    assert table.c.worker_json.nullable is False
    assert any(constraint.name == "uq_search_index_worker_leases_worker" for constraint in table.constraints)
    assert any(
        index.name == "ix_search_index_worker_leases_status_expires"
        and [column.name for column in index.columns] == ["status", "expires_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_search_index_worker_leases_group_status_expires"
        and [column.name for column in index.columns] == ["worker_group", "status", "expires_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_search_index_worker_leases_worker_generation_status_expires"
        and [column.name for column in index.columns] == ["worker_id", "lease_generation", "status", "expires_at"]
        for index in table.indexes
    )






def test_crawl_jobs_table_exposes_frontier_run_control_columns() -> None:
    table = Base.metadata.tables["crawl_jobs"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "name",
        "status",
        "topic",
        "objective",
        "frontier_strategy",
        "scorer_version",
        "policy_snapshot_json",
        "seed_urls_json",
        "started_at",
        "paused_at",
        "finished_at",
        "stop_reason",
        "created_at",
        "updated_at",
    }.issubset(columns)


def test_frontier_attempts_table_exposes_selected_url_execution_fact_columns() -> None:
    table = Base.metadata.tables["frontier_attempts"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "crawl_job_id",
        "url_id",
        "topic_frontier_state_id",
        "frontier_lease_id",
        "status",
        "selected_priority",
        "selected_topic_score",
        "selected_uncertainty_score",
        "selected_frontier_status",
        "decision_reason",
        "host_budget_snapshot_json",
        "result_json",
        "error_kind",
        "error_message",
        "started_at",
        "finished_at",
        "created_at",
        "updated_at",
    }.issubset(columns)


def test_host_budget_states_table_exposes_scheduler_budget_columns() -> None:
    table = Base.metadata.tables["host_budget_states"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "apex_domain_id",
        "host_key",
        "status",
        "cooldown_until",
        "recent_success_count",
        "recent_failure_count",
        "crawl_count",
        "in_flight_count",
        "allowed_concurrency",
        "rolling_latency_ms",
        "rolling_yield_score",
        "last_success_at",
        "last_failure_at",
        "last_policy_update_source",
        "metadata_json",
        "created_at",
        "updated_at",
    }.issubset(columns)


def test_frontier_learning_events_table_exposes_append_only_review_columns() -> None:
    table = Base.metadata.tables["frontier_learning_events"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "event_type",
        "source",
        "reviewed",
        "reviewed_at",
        "reviewer",
        "review_status",
        "review_note",
        "url_id",
        "topic_frontier_state_id",
        "frontier_attempt_id",
        "crawl_job_id",
        "host_budget_state_id",
        "scorer_version",
        "policy_version",
        "effective_at",
        "supersedes_event_id",
        "relates_to_event_id",
        "before_json",
        "after_json",
        "evidence_json",
        "created_at",
    }.issubset(columns)
