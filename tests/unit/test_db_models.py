from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import Base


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
    assert "generated_script_runs" in table_names
    assert "generated_script_run_benchmarks" in table_names
    assert "generated_script_run_prompts" in table_names
    assert "generated_learning_sample_labels" in table_names
    assert "generated_learning_snapshot_manifests" in table_names
    assert "generated_learning_snapshot_export_work_items" in table_names
    assert "generated_learning_snapshot_export_results" in table_names
    assert "generated_ai_call_quota_ledger" in table_names
    assert "generated_prompt_model_rollout_decisions" in table_names
    assert "generated_prompt_model_offline_replay_work_items" in table_names
    assert "generated_prompt_model_offline_replay_results" in table_names
    assert "generated_crawler_automation_requests" in table_names
    assert "generated_site_crawlers" in table_names
    assert "generated_site_crawler_payloads" in table_names
    assert "generated_site_crawler_payload_extraction_work_items" in table_names
    assert "generated_site_crawler_payload_quality_alert_notifications" in table_names
    assert "generated_site_crawler_selector_repair_trials" in table_names
    assert "generated_site_crawler_selector_repair_approvals" in table_names
    assert "generated_site_crawler_selector_update_proposals" in table_names
    assert "generated_site_crawler_selector_materialization_requests" in table_names
    assert "generated_site_crawler_selector_patch_artifacts" in table_names
    assert "capture_search_documents" in table_names
    assert "search_index_alert_notifications" in table_names
    assert "search_index_worker_fleet_recommendations" in table_names
    assert "search_index_worker_fleet_targets" in table_names
    assert "replay_urlkey_capture_index" in table_names
    assert "capture_payload_digest_index" in table_names
    assert "artifact_storage_deletion_approvals" in table_names
    assert "artifact_storage_fixity_results" in table_names
    assert "artifact_storage_fixity_work_items" in table_names
    assert "artifact_storage_inventory_manifest_runs" in table_names
    assert "frontier_decision_audits" in table_names
    assert "frontier_leases" in table_names
    assert "frontier_result_commits" in table_names
    assert "frontier_worker_leases" in table_names
    assert "frontier_ready_queue_lag_notifications" in table_names
    assert "frontier_worker_lease_liveness_notifications" in table_names
    assert "crawl_jobs" in table_names
    assert "frontier_attempts" in table_names
    assert "host_budget_states" in table_names
    assert "frontier_learning_events" in table_names
    assert "topic_link_edges" in table_names
    assert "crawl_frontier" not in table_names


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


def test_artifact_storage_deletion_approval_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["artifact_storage_deletion_approvals"]

    assert {
        "plan_id",
        "plan_digest",
        "decision",
        "approved_by",
        "approval_note",
        "candidate_delete_count",
        "blocked_referenced_count",
        "blocked_retention_count",
        "minimum_age_seconds",
        "plan_fingerprint_json",
        "created_at",
    }.issubset({column.name for column in table.c})
    assert table.c.plan_id.nullable is False
    assert table.c.plan_digest.nullable is False
    assert table.c.decision.nullable is False
    assert any(index.name == "ix_artifact_storage_deletion_approvals_plan" for index in table.indexes)
    assert any(index.name == "ix_artifact_storage_deletion_approvals_decision_created" for index in table.indexes)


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


def test_artifact_storage_fixity_result_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["artifact_storage_fixity_results"]

    assert {
        "run_id",
        "worker_id",
        "sample_day",
        "artifact_kind",
        "artifact_id",
        "expected_digest_prefix",
        "actual_digest_prefix",
        "expected_content_length_bucket",
        "actual_content_length_bucket",
        "content_type_bucket",
        "verification_status",
        "error_kind",
        "bytes_read",
        "result_json",
        "created_at",
    }.issubset({column.name for column in table.c})
    assert table.c.run_id.nullable is False
    assert table.c.artifact_kind.nullable is False
    assert table.c.artifact_id.nullable is False
    assert table.c.verification_status.nullable is False
    assert table.c.result_json.nullable is False
    assert any(
        index.name == "ix_artifact_storage_fixity_results_run"
        and [column.name for column in index.columns] == ["run_id", "id"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_artifact_storage_fixity_results_status_created"
        and [column.name for column in index.columns] == ["verification_status", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_artifact_storage_fixity_results_artifact"
        and [column.name for column in index.columns] == ["artifact_kind", "artifact_id", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_artifact_storage_fixity_results_digest"
        and [column.name for column in index.columns] == ["expected_digest_prefix", "created_at"]
        for index in table.indexes
    )


def test_artifact_storage_fixity_work_item_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["artifact_storage_fixity_work_items"]

    assert {
        "queue_key",
        "enqueue_run_id",
        "enqueue_worker_id",
        "source_profile",
        "sample_day",
        "artifact_kind",
        "artifact_id",
        "expected_digest_prefix",
        "expected_content_length_bucket",
        "content_type_bucket",
        "sample_score_bucket",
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
    assert table.c.enqueue_run_id.nullable is False
    assert table.c.artifact_kind.nullable is False
    assert table.c.artifact_id.nullable is False
    assert table.c.status.nullable is False
    assert table.c.work_item_json.nullable is False
    assert any(
        constraint.name == "uq_artifact_storage_fixity_work_items_queue_key"
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_artifact_storage_fixity_work_items_ready"
        and [column.name for column in index.columns] == ["status", "next_attempt_at", "id"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_artifact_storage_fixity_work_items_artifact"
        and [column.name for column in index.columns] == ["artifact_kind", "artifact_id", "status"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_artifact_storage_fixity_work_items_digest"
        and [column.name for column in index.columns] == ["expected_digest_prefix", "sample_day"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_artifact_storage_fixity_work_items_claim"
        and [column.name for column in index.columns] == ["claim_token_hash", "lease_expires_at"]
        for index in table.indexes
    )


def test_artifact_storage_inventory_manifest_run_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["artifact_storage_inventory_manifest_runs"]

    assert {
        "manifest_run_key",
        "run_id",
        "worker_id",
        "inventory_cursor",
        "manifest_key_hash",
        "manifest_key_hash_prefix",
        "manifest_format",
        "prefix_hash_prefix",
        "complete_manifest",
        "ingest_status",
        "manifest_bytes_read",
        "manifest_row_scan_count",
        "inventory_object_count",
        "active_reference_count",
        "referenced_inventory_key_count",
        "orphan_candidate_key_count",
        "missing_reference_key_count",
        "manifest_summary_json",
        "created_at",
    }.issubset({column.name for column in table.c})
    assert table.c.manifest_run_key.nullable is False
    assert table.c.run_id.nullable is False
    assert table.c.inventory_cursor.nullable is False
    assert table.c.manifest_key_hash.nullable is False
    assert table.c.manifest_key_hash_prefix.nullable is False
    assert table.c.manifest_summary_json.nullable is False
    assert any(
        constraint.name == "uq_artifact_storage_inventory_manifest_runs_key"
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_artifact_storage_inventory_manifest_runs_run"
        and [column.name for column in index.columns] == ["run_id", "id"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_artifact_storage_inventory_manifest_runs_manifest"
        and [column.name for column in index.columns] == ["manifest_key_hash", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_artifact_storage_inventory_manifest_runs_cursor"
        and [column.name for column in index.columns] == ["inventory_cursor", "created_at"]
        for index in table.indexes
    )


def test_preservation_event_log_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["preservation_event_log"]

    assert {
        "event_key",
        "preservation_event_id",
        "event_day",
        "event_type",
        "event_outcome",
        "event_detail_bucket",
        "object_identifier_hash",
        "object_identifier_hash_prefix",
        "object_digest_prefix",
        "payload_digest_prefix",
        "object_size_bucket",
        "linking_agent_identifier_hash_prefix",
        "linking_object_identifier_hash_prefix",
        "related_capture_kind",
        "related_capture_id",
        "artifact_kind",
        "artifact_id",
        "event_json",
        "created_at",
    }.issubset({column.name for column in table.c})
    assert table.c.event_key.nullable is False
    assert table.c.preservation_event_id.nullable is False
    assert table.c.object_identifier_hash.nullable is False
    assert table.c.event_json.nullable is False
    assert any(constraint.name == "uq_preservation_event_log_event_key" for constraint in table.constraints)
    assert any(
        index.name == "ix_preservation_event_log_day_type"
        and [column.name for column in index.columns] == ["event_day", "event_type", "id"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_preservation_event_log_object"
        and [column.name for column in index.columns] == ["object_identifier_hash", "created_at"]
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


def test_generated_site_crawler_payload_lsh_band_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["generated_site_crawler_payload_lsh_bands"]

    assert {
        "payload_id",
        "site_crawler_id",
        "generated_run_id",
        "content_signature",
        "band_index",
        "band_hash",
        "shingle_count",
        "minhash_permutation_count",
        "lsh_band_count",
        "signature_digest_prefix",
        "band_json",
        "created_at",
    }.issubset({column.name for column in table.c})
    assert table.c.payload_id.nullable is False
    assert table.c.site_crawler_id.nullable is False
    assert table.c.generated_run_id.nullable is False
    assert table.c.content_signature.nullable is False
    assert table.c.band_index.nullable is False
    assert table.c.band_hash.nullable is False
    assert table.c.band_json.nullable is False
    assert any(
        constraint.name == "uq_generated_site_crawler_payload_lsh_bands_payload_band"
        and {column.name for column in constraint.columns} == {"payload_id", "band_index"}
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_generated_site_crawler_payload_lsh_bands_band"
        and [column.name for column in index.columns] == ["band_index", "band_hash", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_site_crawler_payload_lsh_bands_crawler_band"
        and [column.name for column in index.columns] == ["site_crawler_id", "band_index", "band_hash"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_site_crawler_payload_lsh_bands_payload"
        and [column.name for column in index.columns] == ["payload_id"]
        for index in table.indexes
    )


def test_generated_site_crawler_payload_similarity_verification_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["generated_site_crawler_payload_similarity_verifications"]

    assert {
        "verification_key",
        "payload_id",
        "candidate_payload_id",
        "site_crawler_id",
        "candidate_site_crawler_id",
        "source_profile",
        "verification_status",
        "similarity_score",
        "similarity_bucket",
        "shared_lsh_band_count",
        "lsh_band_overlap_ratio",
        "max_payload_bytes",
        "payload_read_bytes",
        "evidence_json",
        "created_at",
    }.issubset({column.name for column in table.c})
    assert table.c.verification_key.nullable is False
    assert table.c.payload_id.nullable is False
    assert table.c.candidate_payload_id.nullable is False
    assert table.c.source_profile.nullable is False
    assert table.c.verification_status.nullable is False
    assert table.c.evidence_json.nullable is False
    assert any(
        constraint.name == "uq_gscpsv_key"
        and {column.name for column in constraint.columns} == {"verification_key"}
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_gscpsv_payload"
        and [column.name for column in index.columns] == ["payload_id", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_gscpsv_candidate"
        and [column.name for column in index.columns] == ["candidate_payload_id", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_gscpsv_status"
        and [column.name for column in index.columns] == ["verification_status", "similarity_bucket", "created_at"]
        for index in table.indexes
    )


def test_generated_site_crawler_selector_repair_trial_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["generated_site_crawler_selector_repair_trials"]

    assert {
        "trial_key",
        "request_id",
        "site_crawler_id",
        "generated_run_id",
        "script_id",
        "source_profile",
        "trial_status",
        "field_name_hash_prefix",
        "selector_hash_prefix",
        "candidate_strategy",
        "candidate_success_rate",
        "sampled_source_count",
        "source_artifact_read_count",
        "source_bytes_read",
        "max_source_bytes",
        "max_candidate_selectors",
        "min_candidate_success_rate",
        "evidence_json",
        "created_at",
    }.issubset({column.name for column in table.c})
    assert table.c.trial_key.nullable is False
    assert table.c.request_id.nullable is False
    assert table.c.source_profile.nullable is False
    assert table.c.trial_status.nullable is False
    assert table.c.evidence_json.nullable is False
    assert any(
        constraint.name == "uq_generated_site_crawler_selector_repair_trials_key"
        and {column.name for column in constraint.columns} == {"trial_key"}
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_generated_site_crawler_selector_repair_trials_request"
        and [column.name for column in index.columns] == ["request_id", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_site_crawler_selector_repair_trials_crawler_status"
        and [column.name for column in index.columns] == ["site_crawler_id", "trial_status", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_generated_site_crawler_selector_repair_trials_field_selector"
        and [column.name for column in index.columns] == ["field_name_hash_prefix", "selector_hash_prefix"]
        for index in table.indexes
    )


def test_generated_site_crawler_selector_repair_approval_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["generated_site_crawler_selector_repair_approvals"]

    assert {
        "approval_key",
        "trial_id",
        "request_id",
        "site_crawler_id",
        "generated_run_id",
        "script_id",
        "reviewer_id_hash_prefix",
        "decision",
        "approval_status",
        "field_name_hash_prefix",
        "selector_hash_prefix",
        "candidate_success_rate",
        "min_candidate_success_rate",
        "evidence_json",
        "created_at",
    }.issubset({column.name for column in table.c})
    assert table.c.approval_key.nullable is False
    assert table.c.trial_id.nullable is False
    assert table.c.request_id.nullable is False
    assert table.c.reviewer_id_hash_prefix.nullable is False
    assert table.c.decision.nullable is False
    assert table.c.approval_status.nullable is False
    assert table.c.evidence_json.nullable is False
    assert any(
        constraint.name == "uq_gscsra_key"
        and {column.name for column in constraint.columns} == {"approval_key"}
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_gscsra_trial"
        and [column.name for column in index.columns] == ["trial_id", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_gscsra_crawler_status"
        and [column.name for column in index.columns] == ["site_crawler_id", "approval_status", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_gscsra_field_selector"
        and [column.name for column in index.columns] == ["field_name_hash_prefix", "selector_hash_prefix"]
        for index in table.indexes
    )


def test_generated_site_crawler_selector_update_proposal_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["generated_site_crawler_selector_update_proposals"]

    assert {
        "proposal_key",
        "approval_id",
        "trial_id",
        "request_id",
        "site_crawler_id",
        "generated_run_id",
        "script_id",
        "proposal_status",
        "field_name_hash_prefix",
        "selector_hash_prefix",
        "candidate_strategy",
        "candidate_success_rate",
        "min_candidate_success_rate",
        "proposal_json",
        "created_at",
    }.issubset({column.name for column in table.c})
    assert table.c.proposal_key.nullable is False
    assert table.c.approval_id.nullable is False
    assert table.c.trial_id.nullable is False
    assert table.c.request_id.nullable is False
    assert table.c.proposal_status.nullable is False
    assert table.c.proposal_json.nullable is False
    assert any(
        constraint.name == "uq_gscsup_key"
        and {column.name for column in constraint.columns} == {"proposal_key"}
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_gscsup_approval"
        and [column.name for column in index.columns] == ["approval_id", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_gscsup_crawler_status"
        and [column.name for column in index.columns] == ["site_crawler_id", "proposal_status", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_gscsup_field_selector"
        and [column.name for column in index.columns] == ["field_name_hash_prefix", "selector_hash_prefix"]
        for index in table.indexes
    )


def test_generated_site_crawler_selector_materialization_request_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["generated_site_crawler_selector_materialization_requests"]

    assert {
        "request_key",
        "proposal_id",
        "approval_id",
        "trial_id",
        "request_id",
        "site_crawler_id",
        "generated_run_id",
        "script_id",
        "materialization_kind",
        "materialization_status",
        "attempt_count",
        "max_attempts",
        "next_attempt_at",
        "field_name_hash_prefix",
        "selector_hash_prefix",
        "request_json",
        "created_at",
    }.issubset({column.name for column in table.c})
    assert table.c.request_key.nullable is False
    assert table.c.proposal_id.nullable is False
    assert table.c.approval_id.nullable is False
    assert table.c.materialization_kind.nullable is False
    assert table.c.materialization_status.nullable is False
    assert table.c.request_json.nullable is False
    assert any(
        constraint.name == "uq_gscsmr_key"
        and {column.name for column in constraint.columns} == {"request_key"}
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_gscsmr_proposal"
        and [column.name for column in index.columns] == ["proposal_id", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_gscsmr_ready"
        and [column.name for column in index.columns] == ["materialization_status", "next_attempt_at", "id"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_gscsmr_crawler_status"
        and [column.name for column in index.columns] == ["site_crawler_id", "materialization_status", "created_at"]
        for index in table.indexes
    )


def test_generated_site_crawler_selector_patch_artifact_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["generated_site_crawler_selector_patch_artifacts"]

    assert {
        "patch_artifact_key",
        "materialization_request_id",
        "proposal_id",
        "approval_id",
        "trial_id",
        "request_id",
        "site_crawler_id",
        "generated_run_id",
        "script_id",
        "patch_status",
        "materialization_kind",
        "patch_storage_key",
        "patch_digest",
        "patch_size_bytes",
        "patch_content_type",
        "patch_schema_version",
        "field_name_hash_prefix",
        "selector_hash_prefix",
        "patch_json",
        "verification_status",
        "verified_at",
        "verification_json",
        "application_status",
        "applied_at",
        "application_json",
        "post_apply_trial_status",
        "post_apply_trialed_at",
        "post_apply_trial_json",
        "post_apply_source_trial_status",
        "post_apply_source_trialed_at",
        "post_apply_source_trial_json",
        "post_apply_live_trial_status",
        "post_apply_live_trialed_at",
        "post_apply_live_trial_json",
        "promotion_status",
        "promotion_reviewed_at",
        "promotion_json",
        "rollback_status",
        "rolled_back_at",
        "rollback_json",
        "created_at",
    }.issubset({column.name for column in table.c})
    assert table.c.patch_artifact_key.nullable is False
    assert table.c.materialization_request_id.nullable is False
    assert table.c.patch_status.nullable is False
    assert table.c.patch_storage_key.nullable is False
    assert table.c.patch_digest.nullable is False
    assert table.c.patch_json.nullable is False
    assert table.c.verification_status.nullable is False
    assert table.c.application_status.nullable is False
    assert table.c.post_apply_trial_status.nullable is False
    assert table.c.post_apply_source_trial_status.nullable is False
    assert table.c.post_apply_live_trial_status.nullable is False
    assert table.c.promotion_status.nullable is False
    assert table.c.rollback_status.nullable is False
    assert any(
        constraint.name == "uq_gscspa_key"
        and {column.name for column in constraint.columns} == {"patch_artifact_key"}
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_gscspa_request"
        and [column.name for column in index.columns] == ["materialization_request_id", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_gscspa_crawler_status"
        and [column.name for column in index.columns] == ["site_crawler_id", "patch_status", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_gscspa_field_selector"
        and [column.name for column in index.columns] == ["field_name_hash_prefix", "selector_hash_prefix"]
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


def test_frontier_attempt_cold_export_manifest_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["frontier_attempt_cold_export_manifests"]

    assert {
        "export_key",
        "partition_key",
        "status",
        "attempt_count",
        "min_attempt_id",
        "max_attempt_id",
        "min_finished_at",
        "max_finished_at",
        "cutoff_before",
        "source_watermark_finished_at",
        "manifest_digest_prefix",
        "manifest_json",
        "created_at",
        "updated_at",
    }.issubset({column.name for column in table.c})
    assert table.c.export_key.nullable is False
    assert table.c.partition_key.nullable is False
    assert table.c.attempt_count.nullable is False
    assert table.c.cutoff_before.nullable is False
    assert table.c.manifest_digest_prefix.nullable is False
    assert table.c.manifest_json.nullable is False
    assert any(
        constraint.name == "uq_frontier_attempt_cold_export_manifests_export_key"
        and {column.name for column in constraint.columns} == {"export_key"}
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_frontier_attempt_cold_export_manifests_status_created"
        and [column.name for column in index.columns] == ["status", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_frontier_attempt_cold_export_manifests_partition_watermark"
        and [column.name for column in index.columns] == ["partition_key", "source_watermark_finished_at"]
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
        ("browser_sessions", "status"): ["active", "completed", "failed"],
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


def test_generated_script_runs_table_exposes_auditable_lineage_columns() -> None:
    table = Base.metadata.tables["generated_script_runs"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "script_id",
        "provider",
        "pipeline_stage",
        "status",
        "model",
        "provider_id",
        "provider_name",
        "base_url",
        "wire_api",
        "acceptance_status",
        "acceptance_reason",
        "samples_json",
        "sample_summaries_json",
        "profile_json",
        "generation_json",
        "evaluation_json",
        "lineage_json",
        "created_at",
    }.issubset(columns)


def test_generated_script_run_benchmarks_table_exposes_trial_evidence_columns() -> None:
    table = Base.metadata.tables["generated_script_run_benchmarks"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "run_id",
        "trial_index",
        "url",
        "success",
        "capture_kind",
        "capture_id",
        "error_kind",
        "error",
        "result_json",
        "created_at",
    }.issubset(columns)


def test_generated_script_run_prompts_table_exposes_prompt_version_columns() -> None:
    table = Base.metadata.tables["generated_script_run_prompts"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "run_id",
        "stage",
        "prompt_key",
        "prompt_version",
        "schema_name",
        "instructions",
        "response_schema_json",
        "created_at",
    }.issubset(columns)


def test_generated_ai_call_quota_ledger_table_exposes_compact_quota_columns() -> None:
    table = Base.metadata.tables["generated_ai_call_quota_ledger"]
    columns = set(table.columns.keys())
    indexes = {index.name for index in table.indexes}

    assert {
        "id",
        "quota_entry_key",
        "run_id",
        "stage",
        "provider",
        "model",
        "prompt_key",
        "prompt_version",
        "prompt_schema_name",
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "attempt_count",
        "duration_ms",
        "cache_hit",
        "provider_call_skipped",
        "ledger_json",
        "created_at",
    }.issubset(columns)
    assert "ix_generated_ai_call_quota_ledger_created" in indexes


def test_generated_ai_provider_price_versions_table_exposes_compact_price_columns() -> None:
    table = Base.metadata.tables["generated_ai_provider_price_versions"]
    columns = set(table.columns.keys())
    indexes = {index.name for index in table.indexes}

    assert {
        "id",
        "price_version_key",
        "provider",
        "model",
        "price_version",
        "currency",
        "input_token_price_per_million",
        "output_token_price_per_million",
        "effective_from",
        "effective_to",
        "status",
        "source",
        "price_json",
        "created_at",
    }.issubset(columns)
    assert "ix_generated_ai_provider_price_versions_provider_model" in indexes


def test_artifact_storage_price_versions_table_exposes_compact_price_columns() -> None:
    table = Base.metadata.tables["artifact_storage_price_versions"]
    columns = set(table.columns.keys())
    indexes = {index.name for index in table.indexes}

    assert {
        "id",
        "price_version_key",
        "provider",
        "storage_backend",
        "storage_class",
        "region",
        "price_version",
        "currency",
        "storage_price_usd_per_gib_month",
        "request_price_usd_per_million_operations",
        "inventory_scan_price_usd_per_million_objects",
        "fixity_read_price_usd_per_gib",
        "effective_from",
        "effective_to",
        "status",
        "source",
        "price_json",
        "created_at",
    }.issubset(columns)
    assert "ix_artifact_storage_price_versions_provider_backend" in indexes


def test_artifact_storage_billing_reconciliations_table_exposes_compact_columns() -> None:
    table = Base.metadata.tables["artifact_storage_billing_reconciliations"]
    columns = set(table.columns.keys())
    indexes = {index.name for index in table.indexes}

    assert {
        "id",
        "reconciliation_key",
        "provider",
        "storage_backend",
        "storage_class",
        "region",
        "currency",
        "billing_period_start",
        "billing_period_end",
        "provider_billed_cost",
        "ledger_estimated_cost",
        "cost_delta",
        "cost_delta_ratio",
        "price_version_count",
        "missing_price_count",
        "observed_storage_bytes_total",
        "observed_request_operation_count",
        "observed_inventory_scan_object_count",
        "observed_fixity_read_bytes_total",
        "reconciliation_status",
        "source",
        "reconciliation_json",
        "created_at",
    }.issubset(columns)
    assert "ix_artifact_storage_billing_reconciliations_provider_period" in indexes


def test_artifact_storage_cost_allocations_table_exposes_compact_columns() -> None:
    table = Base.metadata.tables["artifact_storage_cost_allocations"]
    columns = set(table.columns.keys())
    indexes = {index.name for index in table.indexes}

    assert {
        "id",
        "allocation_key",
        "reconciliation_key_hash_prefix",
        "provider",
        "storage_backend",
        "storage_class",
        "region",
        "currency",
        "billing_period_start",
        "billing_period_end",
        "cost_scope_kind",
        "cost_scope_hash_prefix",
        "allocation_basis",
        "allocation_ratio",
        "allocated_cost",
        "source_cost",
        "allocation_status",
        "source",
        "allocation_json",
        "created_at",
    }.issubset(columns)
    assert "ix_artifact_storage_cost_allocations_scope_period" in indexes
    assert "ix_artifact_storage_cost_allocations_reconciliation" in indexes


def test_artifact_storage_invoice_line_summaries_table_exposes_compact_columns() -> None:
    table = Base.metadata.tables["artifact_storage_invoice_line_summaries"]
    columns = set(table.columns.keys())
    indexes = {index.name for index in table.indexes}

    assert {
        "id",
        "invoice_line_key",
        "invoice_source_hash_prefix",
        "invoice_line_identifier_hash_prefix",
        "provider",
        "storage_backend",
        "storage_class",
        "region",
        "currency",
        "billing_period_start",
        "billing_period_end",
        "invoice_line_kind",
        "usage_unit",
        "usage_quantity",
        "billed_cost",
        "line_status",
        "source",
        "invoice_line_json",
        "created_at",
    }.issubset(columns)
    assert "ix_artifact_storage_invoice_line_summaries_provider_period" in indexes
    assert "ix_artifact_storage_invoice_line_summaries_source" in indexes


def test_generated_ai_provider_billing_reconciliations_table_exposes_compact_columns() -> None:
    table = Base.metadata.tables["generated_ai_provider_billing_reconciliations"]
    columns = set(table.columns.keys())
    indexes = {index.name for index in table.indexes}

    assert {
        "id",
        "reconciliation_key",
        "provider",
        "currency",
        "billing_period_start",
        "billing_period_end",
        "provider_billed_cost",
        "ledger_estimated_cost",
        "cost_delta",
        "cost_delta_ratio",
        "ledger_entry_count",
        "priced_ledger_entry_count",
        "missing_price_entry_count",
        "ledger_truncated",
        "reconciliation_status",
        "source",
        "reconciliation_json",
        "created_at",
    }.issubset(columns)
    assert "ix_gapbrec_provider_period" in indexes


def test_generated_ai_budget_approvals_table_exposes_compact_columns() -> None:
    table = Base.metadata.tables["generated_ai_budget_approvals"]
    columns = set(table.columns.keys())
    indexes = {index.name for index in table.indexes}

    assert {
        "id",
        "approval_key",
        "budget_scope",
        "provider",
        "model",
        "currency",
        "budget_period_start",
        "budget_period_end",
        "token_budget",
        "cost_budget",
        "approval_status",
        "requested_by_hash_prefix",
        "approved_by_hash_prefix",
        "source",
        "approval_json",
        "created_at",
    }.issubset(columns)
    assert "ix_generated_ai_budget_approvals_scope_status_period" in indexes


def test_generated_prompt_model_rollout_decisions_table_exposes_compact_columns() -> None:
    table = Base.metadata.tables["generated_prompt_model_rollout_decisions"]
    columns = set(table.columns.keys())
    indexes = {index.name for index in table.indexes}

    assert {
        "id",
        "decision_key",
        "prompt_key",
        "prompt_version",
        "prompt_schema_name",
        "model",
        "provider",
        "decision",
        "decision_status",
        "target_prompt_version",
        "evidence_source",
        "evidence_window_run_count",
        "benchmark_pass_rate",
        "accepted_run_count",
        "needs_review_run_count",
        "rejected_run_count",
        "total_repair_attempt_count",
        "decision_reason",
        "decided_by_hash_prefix",
        "source",
        "decision_json",
        "created_at",
    }.issubset(columns)
    assert "ix_generated_prompt_model_rollout_decisions_prompt_status" in indexes
    assert "ix_generated_prompt_model_rollout_decisions_decision_created" in indexes


def test_generated_prompt_model_offline_replay_work_items_table_exposes_compact_columns() -> None:
    table = Base.metadata.tables["generated_prompt_model_offline_replay_work_items"]
    columns = set(table.columns.keys())
    indexes = {index.name for index in table.indexes}

    assert {
        "id",
        "work_item_key",
        "prompt_key",
        "prompt_version",
        "prompt_schema_name",
        "model",
        "provider",
        "replay_kind",
        "replay_status",
        "priority_score",
        "target_prompt_version",
        "evidence_source",
        "trigger_reason_count",
        "holdout_sample_count",
        "candidate_run_count",
        "worker_id",
        "claim_token_hash",
        "claim_token_hash_prefix",
        "claimed_at",
        "claim_expires_at",
        "last_heartbeat_at",
        "completed_at",
        "attempt_count",
        "work_item_json",
        "created_at",
    }.issubset(columns)
    assert "ix_gpmorwi_status_priority" in indexes
    assert "ix_gpmorwi_prompt_status" in indexes
    assert "ix_gpmorwi_claims" in indexes


def test_generated_prompt_model_offline_replay_results_table_exposes_compact_columns() -> None:
    table = Base.metadata.tables["generated_prompt_model_offline_replay_results"]
    columns = set(table.columns.keys())
    indexes = {index.name for index in table.indexes}

    assert {
        "id",
        "result_key",
        "work_item_id",
        "work_item_key_hash_prefix",
        "prompt_key",
        "prompt_version",
        "prompt_schema_name",
        "model",
        "provider",
        "replay_kind",
        "result_status",
        "replayed_sample_count",
        "passed_sample_count",
        "failed_sample_count",
        "error_count",
        "score_pass_rate",
        "evidence_source",
        "artifact_digest_prefix",
        "worker_id_hash_prefix",
        "claim_token_hash_prefix",
        "result_json",
        "created_at",
    }.issubset(columns)
    assert "ix_generated_prompt_model_offline_replay_results_prompt_created" in indexes
    assert "ix_generated_prompt_model_offline_replay_results_status_created" in indexes


def test_generated_learning_sample_labels_table_exposes_compact_columns() -> None:
    table = Base.metadata.tables["generated_learning_sample_labels"]
    columns = set(table.columns.keys())
    indexes = {index.name for index in table.indexes}

    assert {
        "id",
        "label_key",
        "sample_key_hash_prefix",
        "script_id",
        "run_id",
        "evidence_schema_version",
        "split",
        "label_kind",
        "label_value",
        "label_status",
        "confidence_bucket",
        "source",
        "reviewer_hash_prefix",
        "label_json",
        "created_at",
    }.issubset(columns)
    assert "ix_generated_learning_sample_labels_sample_created" in indexes
    assert "ix_generated_learning_sample_labels_kind_value_created" in indexes
    assert "ix_generated_learning_sample_labels_split_status_created" in indexes


def test_generated_learning_snapshot_manifests_table_exposes_compact_columns() -> None:
    table = Base.metadata.tables["generated_learning_snapshot_manifests"]
    columns = set(table.columns.keys())
    indexes = {index.name for index in table.indexes}

    assert {
        "id",
        "manifest_run_key",
        "snapshot_id",
        "export_window",
        "shard_id",
        "evidence_schema_version",
        "producer_version",
        "manifest_status",
        "source_run_watermark",
        "source_label_watermark",
        "row_count",
        "training_row_count",
        "holdout_row_count",
        "labeled_holdout_row_count",
        "byte_count",
        "manifest_digest_prefix",
        "content_digest_prefix",
        "input_profile_digest_prefix",
        "manifest_json",
        "created_at",
    }.issubset(columns)
    assert "ix_generated_learning_snapshot_manifests_snapshot_window" in indexes
    assert "ix_generated_learning_snapshot_manifests_status_created" in indexes
    assert "ix_generated_learning_snapshot_manifests_digest_created" in indexes


def test_generated_learning_snapshot_export_work_items_table_exposes_compact_columns() -> None:
    table = Base.metadata.tables["generated_learning_snapshot_export_work_items"]
    columns = set(table.columns.keys())
    indexes = {index.name for index in table.indexes}

    assert {
        "id",
        "work_item_key",
        "manifest_id",
        "snapshot_id",
        "export_window",
        "shard_id",
        "export_kind",
        "export_status",
        "priority_score",
        "evidence_schema_version",
        "producer_version",
        "manifest_run_key_hash_prefix",
        "manifest_digest_prefix",
        "content_digest_prefix",
        "source_run_watermark",
        "source_label_watermark",
        "row_count",
        "training_row_count",
        "holdout_row_count",
        "labeled_holdout_row_count",
        "byte_count",
        "worker_id",
        "claim_token_hash",
        "claim_token_hash_prefix",
        "claimed_at",
        "claim_expires_at",
        "last_heartbeat_at",
        "completed_at",
        "attempt_count",
        "work_item_json",
        "created_at",
    }.issubset(columns)
    assert "ix_glsewi_status_priority" in indexes
    assert "ix_glsewi_snapshot_status" in indexes
    assert "ix_glsewi_manifest_digest" in indexes
    assert "ix_glsewi_claim_expiry" in indexes


def test_generated_learning_snapshot_export_results_table_exposes_compact_columns() -> None:
    table = Base.metadata.tables["generated_learning_snapshot_export_results"]
    columns = set(table.columns.keys())
    indexes = {index.name for index in table.indexes}

    assert {
        "id",
        "result_key",
        "work_item_id",
        "work_item_key_hash_prefix",
        "snapshot_id",
        "export_window",
        "shard_id",
        "export_kind",
        "result_status",
        "row_count",
        "training_row_count",
        "holdout_row_count",
        "labeled_holdout_row_count",
        "byte_count",
        "evidence_source",
        "artifact_digest_prefix",
        "artifact_storage_key",
        "artifact_storage_key_hash_prefix",
        "artifact_size_bytes",
        "artifact_content_type",
        "manifest_digest_prefix",
        "worker_id_hash_prefix",
        "claim_token_hash_prefix",
        "result_json",
        "created_at",
    }.issubset(columns)
    assert "ix_generated_learning_snapshot_export_results_snapshot_created" in indexes
    assert "ix_generated_learning_snapshot_export_results_status_created" in indexes
    assert "ix_generated_learning_snapshot_export_results_digest_created" in indexes
    assert "ix_generated_learning_snapshot_export_results_storage_key_hash" in indexes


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


def test_search_index_alert_notification_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["search_index_alert_notifications"]

    assert {
        "notification_key",
        "target_key",
        "target_url_hash_prefix",
        "notification_kind",
        "status",
        "min_status",
        "alert_status",
        "attempt_count",
        "max_attempts",
        "next_attempt_at",
        "last_attempt_at",
        "delivered_at",
        "last_http_status",
        "last_error_kind",
        "payload_json",
        "delivery_json",
        "created_at",
        "updated_at",
    }.issubset({column.name for column in table.c})
    assert table.c.notification_key.nullable is False
    assert table.c.target_key.nullable is False
    assert table.c.target_url_hash_prefix.nullable is False
    assert table.c.payload_json.nullable is False
    assert "webhook_url" not in table.c
    assert any(constraint.name == "uq_search_index_alert_notifications_key" for constraint in table.constraints)
    assert any(
        index.name == "ix_search_index_alert_notifications_ready"
        and [column.name for column in index.columns] == ["status", "next_attempt_at", "id"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_search_index_alert_notifications_target"
        and [column.name for column in index.columns] == ["target_key", "status", "next_attempt_at"]
        for index in table.indexes
    )


def test_generated_site_crawler_payload_quality_alert_notification_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["generated_site_crawler_payload_quality_alert_notifications"]

    assert {
        "notification_key",
        "target_key",
        "target_endpoint_hash_prefix",
        "notification_kind",
        "status",
        "min_status",
        "alert_status",
        "attempt_count",
        "max_attempts",
        "next_attempt_at",
        "claimed_by",
        "claimed_by_hash_prefix",
        "claim_token_hash",
        "claim_token_hash_prefix",
        "claimed_at",
        "lease_expires_at",
        "last_attempt_at",
        "delivered_at",
        "last_http_status",
        "last_error_kind",
        "payload_json",
        "delivery_json",
        "created_at",
        "updated_at",
    }.issubset({column.name for column in table.c})
    assert table.c.notification_key.nullable is False
    assert table.c.target_key.nullable is False
    assert table.c.payload_json.nullable is False
    assert "webhook_url" not in table.c
    assert any(
        constraint.name == "uq_gscpqan_key"
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_gscpqan_ready"
        and [column.name for column in index.columns] == ["status", "next_attempt_at", "id"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_gscpqan_claim"
        and [column.name for column in index.columns] == ["claimed_by_hash_prefix", "lease_expires_at"]
        for index in table.indexes
    )


def test_frontier_worker_lease_liveness_notification_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["frontier_worker_lease_liveness_notifications"]

    assert {
        "notification_key",
        "target_key",
        "notification_kind",
        "status",
        "min_status",
        "alert_status",
        "attempt_count",
        "max_attempts",
        "next_attempt_at",
        "claimed_by",
        "claimed_by_hash_prefix",
        "claim_token_hash",
        "claim_token_hash_prefix",
        "claimed_at",
        "lease_expires_at",
        "last_attempt_at",
        "delivered_at",
        "last_http_status",
        "last_error_kind",
        "payload_json",
        "delivery_json",
        "created_at",
        "updated_at",
    }.issubset({column.name for column in table.c})
    assert table.c.notification_key.nullable is False
    assert table.c.target_key.nullable is False
    assert table.c.payload_json.nullable is False
    assert "webhook_url" not in table.c
    assert "worker_id" not in table.c
    assert any(
        constraint.name == "uq_frontier_worker_lease_liveness_notifications_key"
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_frontier_worker_lease_liveness_notifications_ready"
        and [column.name for column in index.columns] == ["status", "next_attempt_at", "id"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_frontier_worker_lease_liveness_notifications_claim"
        and [column.name for column in index.columns] == ["claimed_by_hash_prefix", "lease_expires_at"]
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


def test_search_index_worker_fleet_recommendation_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["search_index_worker_fleet_recommendations"]

    assert {
        "recommendation_key",
        "worker_group",
        "status",
        "readiness_status",
        "recommended_action",
        "recommended_worker_count",
        "healthy_worker_count",
        "worker_gap_count",
        "ready_backlog_count",
        "observed_workload_count",
        "target_ready_backlog_per_worker",
        "max_recommended_worker_count",
        "recommendation_json",
        "created_at",
        "updated_at",
    }.issubset({column.name for column in table.c})
    assert table.c.recommendation_key.nullable is False
    assert table.c.worker_group.nullable is False
    assert table.c.recommendation_json.nullable is False
    assert any(
        constraint.name == "uq_search_index_worker_fleet_recommendations_key"
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_search_index_worker_fleet_recommendations_group_created"
        and [column.name for column in index.columns] == ["worker_group", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_search_index_worker_fleet_recommendations_status_created"
        and [column.name for column in index.columns] == ["status", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_search_index_worker_fleet_recommendations_action_created"
        and [column.name for column in index.columns] == ["recommended_action", "created_at"]
        for index in table.indexes
    )


def test_search_index_worker_fleet_target_table_columns_and_indexes() -> None:
    table = Base.metadata.tables["search_index_worker_fleet_targets"]

    assert {
        "target_key",
        "worker_group",
        "status",
        "orchestration_action",
        "desired_worker_count",
        "current_worker_count",
        "min_worker_count",
        "max_worker_count",
        "source_recommendation_id",
        "source_recommendation_key_hash_prefix",
        "recommended_action",
        "recommended_worker_count",
        "healthy_worker_count",
        "worker_gap_count",
        "ready_backlog_count",
        "orchestrator_id_hash",
        "orchestrator_id_hash_prefix",
        "claim_token_hash",
        "claimed_at",
        "claim_expires_at",
        "completed_at",
        "applied_at",
        "result_status",
        "last_error_kind",
        "attempt_count",
        "max_attempts",
        "target_json",
        "created_at",
        "updated_at",
    }.issubset({column.name for column in table.c})
    assert table.c.target_key.nullable is False
    assert table.c.worker_group.nullable is False
    assert table.c.target_json.nullable is False
    assert any(
        constraint.name == "uq_search_index_worker_fleet_targets_key"
        for constraint in table.constraints
    )
    assert any(
        index.name == "ix_search_index_worker_fleet_targets_group_created"
        and [column.name for column in index.columns] == ["worker_group", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_search_index_worker_fleet_targets_status_created"
        and [column.name for column in index.columns] == ["status", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_search_index_worker_fleet_targets_action_created"
        and [column.name for column in index.columns] == ["orchestration_action", "created_at"]
        for index in table.indexes
    )
    assert any(
        index.name == "ix_search_index_worker_fleet_targets_claim_expires"
        and [column.name for column in index.columns] == ["status", "claim_expires_at"]
        for index in table.indexes
    )


def test_frontier_decision_audits_table_exposes_run_next_evidence_columns() -> None:
    table = Base.metadata.tables["frontier_decision_audits"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "decision_kind",
        "status",
        "reason",
        "selected_url_id",
        "selected_url",
        "selected_status",
        "decision_json",
        "counts_json",
        "result_json",
        "created_at",
    }.issubset(columns)


def test_frontier_leases_table_exposes_synchronous_lease_lifecycle_columns() -> None:
    table = Base.metadata.tables["frontier_leases"]
    columns = set(table.columns.keys())

    assert {
        "id",
        "url_id",
        "url",
        "lease_token",
        "status",
        "expires_at",
        "finished_at",
        "result_json",
        "created_at",
    }.issubset(columns)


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


def test_generated_script_benchmark_dataset_tables_expose_reusable_url_records() -> None:
    dataset_table = Base.metadata.tables["generated_script_benchmark_datasets"]
    url_table = Base.metadata.tables["generated_script_benchmark_urls"]

    assert {
        "id",
        "name",
        "description",
        "apex_domain",
        "source",
        "metadata_json",
        "created_at",
    }.issubset(set(dataset_table.columns.keys()))
    assert {
        "id",
        "dataset_id",
        "url",
        "expected_capture_kind",
        "metadata_json",
        "created_at",
    }.issubset(set(url_table.columns.keys()))
