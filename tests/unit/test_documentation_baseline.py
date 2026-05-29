from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def _read(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


def test_readme_points_to_doc_hierarchy_and_runtime_entrypoints() -> None:
    readme = _read("README.md")

    assert "docs/current-state-and-architecture-debt.md" in readme
    assert "docs/productization-readiness.md" in readme
    assert "python3 -m webarchiver.main serve" in readme
    assert "alembic upgrade head" in readme
    assert "src/webarchiver/application/" in readme


def test_readme_mentions_topic_profile_and_topic_review() -> None:
    readme = _read("README.md")

    assert "config/topic-profile.json" in readme
    assert "/api/topic-review/queue" in readme


def test_productization_readiness_uses_direct_local_cli_not_compose_config() -> None:
    productization = _read("docs/productization-readiness.md")

    assert "python3 -m webarchiver.main print-config" in productization
    assert "python3 -m webarchiver.main productization-gate" in productization
    assert "本机 CLI config" not in productization
    assert "Compose syntax" not in productization


def test_active_docs_use_daemon_preset_language_not_local_cli_profile() -> None:
    active_docs = {
        "architecture": _read("docs/architecture.md"),
        "schema": _read("docs/schema.md"),
        "maturity_gap": _read("docs/maturity-gap-analysis.md"),
    }

    for document in active_docs.values():
        assert "本机 CLI profile" not in document


def test_external_synthesis_does_not_present_legacy_compose_runtime_as_current() -> None:
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")

    assert "本机 CLI profile" not in decisions
    assert "docker_compose" not in decisions
    assert "compose asset" not in decisions
    assert "compose/env" not in decisions
    assert " / compose" not in decisions
    assert "后续 durable notification queue runtime surface 已删除" in decisions


def test_maturity_gap_documents_frontier_runtime_projection_fallback_gate() -> None:
    maturity_gap = _read("docs/maturity-gap-analysis.md")

    assert "WEBARCHIVER_FRONTIER_RUN_NEXT_ALLOW_RUNTIME_PROJECTION_FALLBACK=true" in maturity_gap
    assert "FrontierRunner(allow_runtime_projection_fallback=False)" in maturity_gap
    assert "FrontierRunner(allow_runtime_projection_fallback=True)" in maturity_gap
    assert "_run_next_from_projection_fallback()" in maturity_gap
    assert "已完成默认关闭 runtime projection fallback" in maturity_gap
    assert "旧同步投影兼容路径" in maturity_gap
    assert "还没有常驻 worker fleet、queue migration completion 或 exactly-once claim runtime" in maturity_gap
    assert "ready queue 还不是完整生产真相" in maturity_gap


def test_maturity_gap_documents_frontier_worker_daemon_boundary() -> None:
    maturity_gap = _read("docs/maturity-gap-analysis.md")

    assert "frontier-worker-daemon" in maturity_gap
    assert "本机 daemon preset `frontier-worker`" in maturity_gap
    assert "single_process_worker_daemon" in maturity_gap
    assert "显式 shard assignment" in maturity_gap
    assert "not distributed worker cluster" not in maturity_gap
    assert "distributed worker cluster" in maturity_gap
    assert "auto rebalance" in maturity_gap
    assert "leader election" in maturity_gap
    assert "exactly-once worker runtime" in maturity_gap
    assert "worker 仍不是独立集群" in maturity_gap


def test_maturity_gap_documents_search_indexer_daemon_boundary() -> None:
    maturity_gap = _read("docs/maturity-gap-analysis.md")

    assert "search-indexer-daemon" in maturity_gap
    assert "本机 daemon preset `search-indexer`" in maturity_gap
    assert "search-indexer-daemon-run-v1" in maturity_gap
    assert "single_process_search_indexer_daemon" in maturity_gap
    assert "bounded_recent_capture_reindex" in maturity_gap
    assert "优先补未索引 capture" in maturity_gap
    assert "search_index_work_items" in maturity_gap
    assert "search-index-enqueue" in maturity_gap
    assert "search-index-work-item" in maturity_gap
    assert "search-index-work-item-claim-next" in maturity_gap
    assert "search-index-work-item-heartbeat" in maturity_gap
    assert "search-index-work-item-renew" in maturity_gap
    assert "search-index-work-item-process-claimed" in maturity_gap
    assert "search-index-work-item-slo-profile" in maturity_gap
    assert "search-index-work-item-prometheus-metrics" in maturity_gap
    assert "search-index-work-item-prometheus-alert-rules" in maturity_gap
    assert "search-index-work-item-alert-webhook-notify" in maturity_gap
    assert "search-index-work-item-runbook-profile" in maturity_gap
    assert "search-index-work-item-daemon" in maturity_gap
    assert "--max-work-items-per-tick" in maturity_gap
    assert "search-index-work-queue-lag-profile" in maturity_gap
    assert "search-index-work-queue-alert-profile" in maturity_gap
    assert "search-index-work-item-reclaim" in maturity_gap
    assert "search-index-coverage-repair-enqueue-sweep" in maturity_gap
    assert "GET /api/search/work-queue-lag-profile" in maturity_gap
    assert "GET /api/search/work-queue-alert-profile" in maturity_gap
    assert "POST /api/search/work-item-claim-next" in maturity_gap
    assert "POST /api/search/work-item-heartbeat" in maturity_gap
    assert "POST /api/search/work-item-renew" in maturity_gap
    assert "POST /api/search/work-item-process-claimed" in maturity_gap
    assert "GET /api/search/work-item-slo-profile" in maturity_gap
    assert "GET /api/search/work-item-prometheus-metrics" in maturity_gap
    assert "GET /api/search/work-item-prometheus-alert-rules" in maturity_gap
    assert "GET /api/search/work-item-worker-fleet-profile" in maturity_gap
    assert "GET /api/search/work-item-runbook-profile" in maturity_gap
    assert "POST /api/search/work-item-reclaim" in maturity_gap
    assert "POST /api/search/coverage-repair-enqueue-sweep" in maturity_gap
    assert "search-index-work-queue-enqueue-v1" in maturity_gap
    assert "search-index-work-item-claim-next-v1" in maturity_gap
    assert "search-index-work-item-consumer-run-v1" in maturity_gap
    assert "search-index-work-item-heartbeat-v1" in maturity_gap
    assert "search-index-work-item-claim-renewal-v1" in maturity_gap
    assert "search-index-work-item-process-claimed-v1" in maturity_gap
    assert "search-index-work-item-slo-profile-v1" in maturity_gap
    assert "minimal_prometheus_text_snapshot" in maturity_gap
    assert "search-index-work-item-prometheus-alert-rules-v1" in maturity_gap
    assert "search-index-work-item-worker-fleet-profile" in maturity_gap
    assert "search-index-work-item-worker-fleet-profile-v1" in maturity_gap
    assert "search-index-work-item-worker-fleet-recommendation-record" in maturity_gap
    assert "POST /api/search/work-item-worker-fleet-recommendation-record" in maturity_gap
    assert "search-index-work-item-worker-fleet-recommendation-record-v1" in maturity_gap
    assert "search-index-worker-fleet-recommendation-profile" in maturity_gap
    assert "GET /api/search/work-item-worker-fleet-recommendation-profile" in maturity_gap
    assert "search-index-worker-fleet-recommendation-ledger-profile-v1" in maturity_gap
    assert "search-index-worker-fleet-recommendation-compact-v1" in maturity_gap
    assert "search_index_worker_fleet_recommendations" in maturity_gap
    assert "search-index-worker-fleet-target-record" in maturity_gap
    assert "POST /api/search/worker-fleet-target-record" in maturity_gap
    assert "search-index-worker-fleet-target-record-v1" in maturity_gap
    assert "record_search_index_worker_fleet_target()" in maturity_gap
    assert "search-index-worker-fleet-target-profile" in maturity_gap
    assert "GET /api/search/worker-fleet-target-profile" in maturity_gap
    assert "search-index-worker-fleet-target-profile-v1" in maturity_gap
    assert "search_index_worker_fleet_target_profile()" in maturity_gap
    assert "search-index-worker-fleet-target-compact-v1" in maturity_gap
    assert "search_index_worker_fleet_targets" in maturity_gap
    assert "search-index-worker-fleet-target-claim-next" in maturity_gap
    assert "POST /api/search/worker-fleet-target-claim-next" in maturity_gap
    assert "search-index-worker-fleet-target-claim-next-v1" in maturity_gap
    assert "claim_next_search_index_worker_fleet_target()" in maturity_gap
    assert "search-index-worker-fleet-target-complete" in maturity_gap
    assert "POST /api/search/worker-fleet-target-complete" in maturity_gap
    assert "search-index-worker-fleet-target-completion-v1" in maturity_gap
    assert "complete_search_index_worker_fleet_target()" in maturity_gap
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_INTERVAL_SECONDS" in maturity_gap
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_LIMIT" in maturity_gap
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_EXPIRING_SOON_SECONDS" in maturity_gap
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_HEARTBEAT_STALE_AFTER_SECONDS" in maturity_gap
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_TARGET_READY_BACKLOG_PER_WORKER" in maturity_gap
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_MAX_RECOMMENDED_WORKER_COUNT" in maturity_gap
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_WORKER_GROUP" in maturity_gap
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_FORCE_RECORD" in maturity_gap
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_INTERVAL_SECONDS" in maturity_gap
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECOMMENDATION_LIMIT" in maturity_gap
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_MIN_WORKER_COUNT" in maturity_gap
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_MAX_WORKER_COUNT" in maturity_gap
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_WORKER_GROUP" in maturity_gap
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_FORCE_RECORD" in maturity_gap
    assert "BackgroundMaintenanceService.tick_search_index_worker_fleet_recommendation_record()" in maturity_gap
    assert "BackgroundMaintenanceService.tick_search_index_worker_fleet_target_record()" in maturity_gap
    assert "background_maintenance.search_index_worker_fleet_recommendation_record" in maturity_gap
    assert "background_maintenance.search_index_worker_fleet_target_record" in maturity_gap
    assert "background-maintenance:search-index-worker-fleet-recommendation-record" in maturity_gap
    assert "background-maintenance:search-index-worker-fleet-target-record" in maturity_gap
    assert "search-index-worker-lease-acquire" in maturity_gap
    assert "search-index-worker-lease-renew" in maturity_gap
    assert "search-index-worker-lease-release" in maturity_gap
    assert "search-index-worker-lease-expire-stale" in maturity_gap
    assert "search-index-worker-lease-liveness-profile" in maturity_gap
    assert "POST /api/search/worker-lease-acquire" in maturity_gap
    assert "POST /api/search/worker-lease-renew" in maturity_gap
    assert "POST /api/search/worker-lease-release" in maturity_gap
    assert "POST /api/search/worker-lease-expire-stale" in maturity_gap
    assert "GET /api/search/worker-lease-liveness-profile" in maturity_gap
    assert "search-index-worker-lease-acquire-v1" in maturity_gap
    assert "search-index-worker-lease-renewal-v1" in maturity_gap
    assert "search-index-worker-lease-release-v1" in maturity_gap
    assert "search-index-worker-lease-expire-stale-v1" in maturity_gap
    assert "search-index-worker-lease-liveness-profile-v1" in maturity_gap
    assert "search_index_worker_leases" in maturity_gap
    assert "worker_lease_acquire_count_total" in maturity_gap
    assert "worker_lease_renewal_count_total" in maturity_gap
    assert "worker_lease_renewal_not_active_count_total" in maturity_gap
    assert "worker_lease_release_count_total" in maturity_gap
    assert "worker_lease_release_not_active_count_total" in maturity_gap
    assert "worker_lease_release_error_count_total" in maturity_gap
    assert "worker_lease_renewal_before_tick" in maturity_gap
    assert "worker_lease_reacquire_when_not_active" in maturity_gap
    assert "worker_lease_release_on_shutdown" in maturity_gap
    assert "bounded_search_index_worker_lease_expire_stale" in maturity_gap
    assert "worker_lease_release_best_effort" in maturity_gap
    assert "worker_lease_does_not_replace_work_item_claim" in maturity_gap
    assert "worker_lease_observed_worker_count" in maturity_gap
    assert "worker_lease_active_worker_count" in maturity_gap
    assert "worker_lease_liveness_counts" in maturity_gap
    assert "worker_observation_sources" in maturity_gap
    assert "search_index_worker_fleet_recommendation_ledger" in maturity_gap
    assert "bounded_search_index_worker_fleet_recommendation" in maturity_gap
    assert "durable_recommendation_only" in maturity_gap
    assert "metadata_only_worker_fleet_recommendation_ledger_scan" in maturity_gap
    assert "search_index_worker_fleet_target_ledger" in maturity_gap
    assert "bounded_search_index_worker_fleet_target" in maturity_gap
    assert "search_index_worker_fleet_target_claim_next" in maturity_gap
    assert "target_completion_only" in maturity_gap
    assert "target_claim_token_returned_once" in maturity_gap
    assert "claim_token_hash_only_persisted" in maturity_gap
    assert "claim_token_hash_only_verified" in maturity_gap
    assert "orchestrator_id_hash_only_persisted" in maturity_gap
    assert "orchestrator_id_hash_only_verified" in maturity_gap
    assert "external_orchestrator_consumption_protocol" in maturity_gap
    assert "external_orchestrator_result_recorded" in maturity_gap
    assert "orchestrator_handoff_only" in maturity_gap
    assert "durable_target_only" in maturity_gap
    assert "not_kubernetes_api_call" in maturity_gap
    assert "--apply-kubernetes-scale" in maturity_gap
    assert "apply_search_index_worker_fleet_target_kubernetes_scale()" in maturity_gap
    assert "--apply-kubernetes-control-loop-scale" in maturity_gap
    assert "apply_search_index_worker_fleet_target_kubernetes_scale_control_loop()" in maturity_gap
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-target-apply-v1" in maturity_gap
    assert "target_ledger_control_loop_apply" in maturity_gap
    assert "--advisory-lock-key" in maturity_gap
    assert "pg_try_advisory_xact_lock" in maturity_gap
    assert "skipped_advisory_lock_busy" in maturity_gap
    assert "advisory_lock.key_hash_prefix" in maturity_gap
    assert "postgres_transaction_advisory_lock_guard" in maturity_gap
    assert "advisory_lock_only" in maturity_gap
    assert "search-index-worker-fleet-target-kubernetes-scale-readiness-profile" in maturity_gap
    assert "search_index_worker_fleet_target_kubernetes_scale_readiness_profile()" in maturity_gap
    assert "search-index-worker-fleet-target-kubernetes-scale-readiness-profile-v1" in maturity_gap
    assert "search-index-worker-fleet-target-kubernetes-scale-rbac-check" in maturity_gap
    assert "check_search_index_worker_fleet_target_kubernetes_scale_rbac()" in maturity_gap
    assert "search-index-worker-fleet-target-kubernetes-scale-rbac-check-v1" in maturity_gap
    assert "search-index-worker-fleet-target-kubernetes-scale-current-profile" in maturity_gap
    assert "search_index_worker_fleet_target_kubernetes_scale_current_profile()" in maturity_gap
    assert "search-index-worker-fleet-target-kubernetes-scale-current-profile-v1" in maturity_gap
    assert "kubernetes_scale_subresource_get_only" in maturity_gap
    assert "scale_observation_only" in maturity_gap
    assert "search-index-worker-fleet-target-kubernetes-scale-reconciliation-profile" in maturity_gap
    assert "search_index_worker_fleet_target_kubernetes_scale_reconciliation_profile()" in maturity_gap
    assert "search-index-worker-fleet-target-kubernetes-scale-reconciliation-profile-v1" in maturity_gap
    assert "kubernetes_scale_reconciliation_profile" in maturity_gap
    assert "hpa_control_loop_evidence_only" in maturity_gap
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-profile" in maturity_gap
    assert "search_index_worker_fleet_target_kubernetes_scale_control_loop_profile()" in maturity_gap
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-profile-v1" in maturity_gap
    assert "kubernetes_scale_control_loop_profile" in maturity_gap
    assert "evidence_only_control_loop" in maturity_gap
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-apply" in maturity_gap
    assert "search_index_worker_fleet_target_kubernetes_scale_control_loop_apply()" in maturity_gap
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-apply-v1" in maturity_gap
    assert "kubernetes_scale_control_loop_apply" in maturity_gap
    assert "single_shot_kubernetes_scale_patch_executor" in maturity_gap
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-daemon" in maturity_gap
    assert "run_search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon()" in maturity_gap
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-daemon-run-v1" in maturity_gap
    assert "single_process_kubernetes_scale_control_loop_daemon" in maturity_gap
    assert "uses_single_shot_kubernetes_scale_patch_executor" in maturity_gap
    assert "SelfSubjectAccessReview" in maturity_gap
    assert "--kubernetes-bearer-token-file" in maturity_gap
    assert "kubernetes_bearer_token_source" in maturity_gap
    assert "mounted_bearer_token_file_supported" in maturity_gap
    assert "raw_bearer_token_file_path_returned" in maturity_gap
    assert "kubernetes_self_subject_access_review_only" in maturity_gap
    assert "authorization_check_only" in maturity_gap
    assert "not_subject_access_review_for_other_user" in maturity_gap
    assert "required_kubernetes_rbac" in maturity_gap
    assert "local_configuration_only" in maturity_gap
    assert "does_not_call_kubernetes_api" in maturity_gap
    assert "not_subject_access_review" in maturity_gap
    assert "not_secret_manager" in maturity_gap
    assert "explicit_kubernetes_scale_patch" in maturity_gap
    assert "kubernetes_scale_subresource_only" in maturity_gap
    assert "not_hpa_adapter" in maturity_gap
    assert "not_worker_process_mutation" in maturity_gap
    assert "search-index-work-item-alert-webhook-notification-v1" in maturity_gap
    assert "search-index-work-item-alert-webhook-payload-v1" in maturity_gap
    assert "search-index-work-item-runbook-profile-v1" in maturity_gap
    assert "search-index-work-item-daemon-run-v1" in maturity_gap
    assert "search-index-work-queue-lag-profile-v1" in maturity_gap
    assert "search-index-work-queue-alert-profile-v1" in maturity_gap
    assert "search-index-work-item-expired-claim-reclaim-v1" in maturity_gap
    assert "search-index-coverage-repair-enqueue-sweep-v1" in maturity_gap
    assert "single_process_search_index_work_item_daemon" in maturity_gap
    assert "durable_incremental_search_index_queue" in maturity_gap
    assert "single_search_index_work_item_consumer" in maturity_gap
    assert "search_index_work_item_claim_next" in maturity_gap
    assert "search_index_work_item_heartbeat" in maturity_gap
    assert "search_index_work_item_claim_renewal" in maturity_gap
    assert "search_index_work_item_process_claimed" in maturity_gap
    assert "search_index_work_item_slo_profile" in maturity_gap
    assert "search_index_work_item_prometheus_metrics" in maturity_gap
    assert "search_index_work_item_prometheus_alert_rules" in maturity_gap
    assert "search_index_work_item_worker_fleet_profile" in maturity_gap
    assert "search_index_work_item_alert_webhook_notification" in maturity_gap
    assert "search_index_alert_notifications" in maturity_gap
    assert "notification retry queue runtime surface 已删除" in maturity_gap
    assert "low_cardinality_notification_payload" in maturity_gap
    assert "raw_webhook_urls_not_returned" in maturity_gap
    assert "search_index_work_item_runbook_profile" in maturity_gap
    assert "metadata_only_slo_profile" in maturity_gap
    assert "metadata_only_worker_fleet_profile" in maturity_gap
    assert "metadata_only_search_index_worker_lease_liveness_profile" in maturity_gap
    assert "bounded_search_index_worker_lease_scan" in maturity_gap
    assert "derived_from_search_index_worker_lease_liveness_profile" in maturity_gap
    assert "search_index_worker_lease_liveness_only" in maturity_gap
    assert "not_work_item_claim" in maturity_gap
    assert "raw_worker_ids_not_returned" in maturity_gap
    assert "not_worker_membership_registry" in maturity_gap
    assert "not_autoscaler" in maturity_gap
    assert "metadata_only_runbook_profile" in maturity_gap
    assert "prometheus_alert_rule_template" in maturity_gap
    assert "not_notification_retry_queue" in maturity_gap
    assert "claim_token_returned_once" in maturity_gap
    assert "claim_token_required" in maturity_gap
    assert "claim_token_hash_only_verified" in maturity_gap
    assert "claim_token_hash_only_persisted" in maturity_gap
    assert "bounded_search_index_work_items_per_tick" in maturity_gap
    assert "bounded_search_index_work_queue_lag_profile" in maturity_gap
    assert "bounded_search_index_work_queue_alert_profile" in maturity_gap
    assert "bounded_search_index_work_item_worker_fleet_profile" in maturity_gap
    assert "bounded_search_index_work_item_expired_claim_reclaim" in maturity_gap
    assert "bounded_search_index_work_items_per_tick" in maturity_gap
    assert "bounded_search_index_coverage_repair_enqueue_sweep" in maturity_gap
    assert "durable_queue_enqueue_only" in maturity_gap
    assert "metadata_only_queue_sample" in maturity_gap
    assert "metadata_only_expired_claim_scan" in maturity_gap
    assert "metadata_only_missing_search_document_scan" in maturity_gap
    assert "heartbeat_metadata_only" in maturity_gap
    assert "bounded_payload_preview_read" in maturity_gap
    assert "--capture-kind site_payload" in maturity_gap
    assert "capture_kind=site_payload" in maturity_gap
    assert "generated-site-crawler-field-evidence-search-summary-v1" in maturity_gap
    assert "raw_field_values_indexed=false" in maturity_gap
    assert "postgres_fts_capture_and_useful_payload_search_documents_only" in maturity_gap
    assert "not_prometheus_rule_engine" in maturity_gap
    assert "not_opentelemetry_exporter" in maturity_gap
    assert "not_notification_delivery" in maturity_gap
    assert "not_worker_process_probe" in maturity_gap
    assert "postgres_fts_capture_search_documents_only" in maturity_gap
    assert "not_distributed_search_backend" in maturity_gap
    assert "not_lucene_tantivy_opensearch_vespa_writer" in maturity_gap
    assert "not_segment_merge_scheduler" in maturity_gap
    assert "not_query_fanout_executor" in maturity_gap
    assert "search index worker fleet" in maturity_gap
    assert "后台 repair/alert fleet" in maturity_gap


def test_maturity_gap_documents_artifact_storage_fixity_sample_daemon_boundary() -> None:
    maturity_gap = _read("docs/maturity-gap-analysis.md")

    assert "artifact-storage-fixity-sample-daemon" in maturity_gap
    assert "本机 daemon preset `artifact-storage-fixity-sample`" in maturity_gap
    assert "artifact_storage_payload_fixity_sample_profile()" in maturity_gap
    assert "artifact-storage-fixity-sample-daemon-run-v1" in maturity_gap
    assert "single_process_artifact_storage_fixity_sample_daemon" in maturity_gap
    assert "metadata_only_sample_selection" in maturity_gap
    assert "payload_bytes_not_read" in maturity_gap
    assert "not_runtime_fixity_verifier" in maturity_gap
    assert "not_storage_inventory_reader" in maturity_gap
    assert "not_repair_executor" in maturity_gap
    assert "not_object_lock_verification" in maturity_gap
    assert "artifact-storage-payload-fixity-verifier-daemon" in maturity_gap
    assert "bounded payload byte fixity verifier daemon" in maturity_gap
    assert "durable work queue" in maturity_gap
    assert "result ledger" in maturity_gap


def test_maturity_gap_documents_artifact_storage_payload_fixity_verifier_daemon_boundary() -> None:
    maturity_gap = _read("docs/maturity-gap-analysis.md")

    assert "artifact-storage-payload-fixity-verifier-daemon" in maturity_gap
    assert "本机 daemon preset `artifact-storage-payload-fixity-verifier`" in maturity_gap
    assert "artifact_storage_payload_fixity_verifier_profile()" in maturity_gap
    assert "artifact-storage-payload-fixity-verifier-daemon-run-v1" in maturity_gap
    assert "single_process_artifact_storage_payload_fixity_verifier_daemon" in maturity_gap
    assert "bounded_payload_byte_verification" in maturity_gap
    assert "payload_bytes_read" in maturity_gap
    assert "eligible_verification_count_total" in maturity_gap
    assert "selected_verification_count_total" in maturity_gap
    assert "payload_bytes_read_total" in maturity_gap
    assert "result_ledger_write_count_total" in maturity_gap
    assert "artifact_storage_fixity_results" in maturity_gap
    assert "artifact_storage_fixity_work_items" in maturity_gap
    assert "claim_next_artifact_storage_payload_fixity_work_item()" in maturity_gap
    assert "heartbeat_artifact_storage_payload_fixity_work_item()" in maturity_gap
    assert "renew_artifact_storage_payload_fixity_work_item_claim()" in maturity_gap
    assert "complete_artifact_storage_payload_fixity_work_item()" in maturity_gap
    assert "verify_next_artifact_storage_payload_fixity_work_item()" in maturity_gap
    assert "artifact-storage-payload-fixity-work-item-claim-next-v1" in maturity_gap
    assert "artifact-storage-payload-fixity-work-item-heartbeat-v1" in maturity_gap
    assert "artifact-storage-payload-fixity-work-item-claim-renewal-v1" in maturity_gap
    assert "artifact-storage-payload-fixity-work-item-completion-v1" in maturity_gap
    assert "artifact-storage-payload-fixity-work-item-liveness-profile-v1" in maturity_gap
    assert "artifact-storage-payload-fixity-work-item-heartbeat" in maturity_gap
    assert "artifact-storage-payload-fixity-work-item-liveness-profile" in maturity_gap
    assert "artifact-storage-payload-fixity-work-item-renew" in maturity_gap
    assert "claim_token_hash_prefix" in maturity_gap
    assert "claim_token_hash_only_verified" in maturity_gap
    assert "compact_progress_only" in maturity_gap
    assert "metadata_only_liveness_profile" in maturity_gap
    assert "bounded_claimed_work_item_scan" in maturity_gap
    assert "not_background_heartbeat_loop" in maturity_gap
    assert "not_worker_process_probe" in maturity_gap
    assert "artifact-storage-payload-fixity-work-item-verifier-run-v1" in maturity_gap
    assert "artifact-storage-payload-fixity-work-item-verifier-daemon" in maturity_gap
    assert "本机 daemon preset `artifact-storage-payload-fixity-work-item-verifier`" in maturity_gap
    assert "artifact-storage-payload-fixity-work-item-verifier-daemon-run-v1" in maturity_gap
    assert "single_process_artifact_storage_payload_fixity_work_item_verifier_daemon" in maturity_gap
    assert "single_work_item_queue_consumer" in maturity_gap
    assert "inline_claim_heartbeat_only" in maturity_gap
    assert "heartbeat_write_count_total" in maturity_gap
    assert "claimed_work_item_count_total" in maturity_gap
    assert "completed_work_item_count_total" in maturity_gap
    assert "retried_work_item_count_total" in maturity_gap
    assert "failed_work_item_count_total" in maturity_gap
    assert "reclaim_expired_artifact_storage_payload_fixity_work_items()" in maturity_gap
    assert "artifact-storage-payload-fixity-work-item-expired-claim-reclaim-v1" in maturity_gap
    assert "artifact-storage-payload-fixity-work-item-reclaim-daemon" in maturity_gap
    assert "本机 daemon preset `artifact-storage-payload-fixity-work-item-reclaim`" in maturity_gap
    assert "artifact-storage-payload-fixity-work-item-reclaim-daemon-run-v1" in maturity_gap
    assert "single_process_artifact_storage_payload_fixity_work_item_reclaim_daemon" in maturity_gap
    assert "bounded_expired_claim_reclaim" in maturity_gap
    assert "reclaimed_work_item_count_total" in maturity_gap
    assert "dead_lettered_work_item_count_total" in maturity_gap
    assert "skipped_active_lease_count_total" in maturity_gap
    assert "not_worker_heartbeat" in maturity_gap
    assert "enqueued_work_item_count_total" in maturity_gap
    assert "durable_work_queue_enqueue_only" in maturity_gap
    assert "verification_status_counts" in maturity_gap
    assert "not_payload_fixity_queue_consumer" in maturity_gap
    assert "not_storage_inventory_reader" in maturity_gap
    assert "not_repair_executor" in maturity_gap
    assert "not_object_lock_verification" in maturity_gap
    assert "not_delete_execution" in maturity_gap
    assert "not_exactly_once_worker_runtime" in maturity_gap
    assert "compact durable work queue enqueue ledger" in maturity_gap
    assert "result ledger" in maturity_gap


def test_maturity_gap_documents_artifact_storage_missing_reference_daemon_boundary() -> None:
    maturity_gap = _read("docs/maturity-gap-analysis.md")

    assert "artifact-storage-missing-reference-daemon" in maturity_gap
    assert "本机 daemon preset `artifact-storage-missing-reference`" in maturity_gap
    assert "artifact_storage_missing_reference_profile()" in maturity_gap
    assert "artifact-storage-missing-reference-daemon-run-v1" in maturity_gap
    assert "single_process_artifact_storage_missing_reference_daemon" in maturity_gap
    assert "metadata_only_missing_reference_profile" in maturity_gap
    assert "live_listing_required" in maturity_gap
    assert "not_inventory_manifest_reader" in maturity_gap
    assert "not_cross_page_consistent_snapshot" in maturity_gap
    assert "payload_bytes_not_read" in maturity_gap
    assert "not_payload_fixity_verification" in maturity_gap
    assert "not_repair_executor" in maturity_gap
    assert "not_delete_execution" in maturity_gap
    assert "artifact-storage-inventory-manifest-profile" in maturity_gap
    assert "artifact_storage_inventory_manifest_profile()" in maturity_gap
    assert "s3-inventory-inspired-artifact-storage-inventory-manifest-profile-v1" in maturity_gap
    assert "bounded_inventory_manifest_reader" in maturity_gap
    assert "single_manifest_object_only" in maturity_gap
    assert "not_cross_manifest_consistent_snapshot" in maturity_gap
    assert "artifact-storage-missing-reference-repair" in maturity_gap
    assert "repair_missing_artifact_storage_references()" in maturity_gap
    assert "content-addressed-artifact-missing-reference-repair-executor-v1" in maturity_gap
    assert "bounded_missing_reference_repair_executor" in maturity_gap
    assert "repairs_only_from_existing_duplicate_payload_object" in maturity_gap
    assert "source_payload_digest_verified_before_write" in maturity_gap
    assert "pending_response_references_not_repaired" in maturity_gap
    assert "not_general_restore_from_backup" in maturity_gap
    assert "not_replica_quorum_repair" in maturity_gap
    assert "compact inventory manifest run ledger" in maturity_gap
    assert "artifact-storage-inventory-manifest-record" in maturity_gap
    assert "record_artifact_storage_inventory_manifest_run()" in maturity_gap
    assert "s3-inventory-inspired-artifact-storage-inventory-manifest-ledger-record-v1" in maturity_gap
    assert "artifact_storage_inventory_manifest_runs" in maturity_gap
    assert "single_manifest_ledger_record" in maturity_gap
    assert "not_inventory_ledger_reconciler" in maturity_gap
    assert "artifact-storage-inventory-manifest-ledger-reconciliation-profile" in maturity_gap
    assert "artifact_storage_inventory_manifest_ledger_reconciliation_profile()" in maturity_gap
    assert "s3-inventory-inspired-artifact-storage-inventory-manifest-ledger-reconciliation-profile-v1" in maturity_gap
    assert "bounded_inventory_manifest_ledger_reconciliation_profile" in maturity_gap
    assert "record_capture_preservation_event()" in maturity_gap
    assert "premis-inspired-compact-preservation-event-log-removed-v1" in maturity_gap
    assert "preservation_event_log" in maturity_gap
    assert "preservation_event_log_removed_from_final_schema" in maturity_gap
    assert "missing-reference repair" in maturity_gap
    assert "durable work queue" in maturity_gap
    assert "result ledger" in maturity_gap


def test_maturity_gap_documents_artifact_storage_object_lock_readiness_daemon_boundary() -> None:
    maturity_gap = _read("docs/maturity-gap-analysis.md")

    assert "artifact-storage-object-lock-readiness-daemon" in maturity_gap
    assert "本机 daemon preset `artifact-storage-object-lock-readiness`" in maturity_gap
    assert "artifact_storage_object_lock_readiness_profile()" in maturity_gap
    assert "artifact-storage-object-lock-readiness-daemon-run-v1" in maturity_gap
    assert "single_process_artifact_storage_object_lock_readiness_daemon" in maturity_gap
    assert "metadata_only_retention_readiness_profile" in maturity_gap
    assert "reference_coverage_counts_only" in maturity_gap
    assert "not_object_lock_configuration" in maturity_gap
    assert "not_object_lock_verification" in maturity_gap
    assert "not_legal_hold_writer" in maturity_gap
    assert "not_retention_policy_enforcement" in maturity_gap
    assert "not_delete_execution" in maturity_gap
    assert "not_storage_inventory_reader" in maturity_gap
    assert "not_payload_fixity_verification" in maturity_gap
    assert "payload_bytes_not_read" in maturity_gap
    assert "object-lock verification" in maturity_gap
    assert "durable work queue" in maturity_gap
    assert "result ledger" in maturity_gap


def test_maturity_gap_documents_artifact_storage_object_lock_verification_profile_boundary() -> None:
    maturity_gap = _read("docs/maturity-gap-analysis.md")

    assert "storage-audit --object-lock-verification-profile" in maturity_gap
    assert "GET /api/captures/artifact-storage-object-lock-verification-profile" in maturity_gap
    assert "artifact_storage_object_lock_verification_profile()" in maturity_gap
    assert "s3-object-lock-inspired-artifact-retention-verification-profile-v1" in maturity_gap
    assert "bounded_object_lock_verification" in maturity_gap
    assert "current_version_only" in maturity_gap
    assert "storage_key_hash_prefix" in maturity_gap
    assert "not_object_lock_configuration" in maturity_gap
    assert "not_legal_hold_writer" in maturity_gap
    assert "not_retention_policy_enforcement" in maturity_gap
    assert "not_delete_execution" in maturity_gap
    assert "not_exactly_once_worker_runtime" in maturity_gap
    assert "version-aware WORM compliance proof" in maturity_gap


def test_schema_doc_distinguishes_target_contract_from_current_coverage() -> None:
    schema = _read("docs/schema.md")

    assert "Alembic 迁移层" in schema
    assert "db/models.py" in schema
    assert "已决策移除" in schema
    assert "script_routes" in schema
    assert "已删除" in schema
    assert "GET /api/replay/{capture_kind}/{capture_id}/readiness-profile" in schema
    assert "replayweb-pywb-inspired-uri-m-replay-readiness-profile-v1" in schema
    assert "not_full_browser_replay" in schema
    assert "artifact_paths_not_returned" in schema


def test_schema_doc_documents_generated_script_run_audit_shape() -> None:
    schema = _read("docs/schema.md")

    assert "generated_script_runs" in schema
    assert "generated_script_run_benchmarks" in schema
    assert "generated_script_run_prompts" in schema
    assert "历史表已删除；当前为内存 run DTO" in schema
    assert "benchmark evidence 从 `GeneratedScriptRun.evaluation_json.trial_results` 派生" in schema
    assert "prompt evidence 从 run JSON 字段派生" in schema
    assert "generated_ai_call_quota_ledger" in schema
    assert "token quota enforcement 在真实 session 中 fail closed" in schema
    assert "generated_script_benchmark_datasets" in schema
    assert "generated_script_benchmark_urls" in schema
    assert "模型 lineage" in schema
    assert "acceptance_status" in schema
    assert "expected_fields" in schema
    assert "至少一个非空 URL" in schema
    assert "site_structure_summary" in schema
    assert "site_structure_expectations" in schema
    assert "quality_expectations" in schema
    assert "min_non_empty_structured_fields" in schema
    assert "require_probably_readable" in schema
    assert "min_readability_score" in schema
    assert "max_template_noise_ratio" in schema
    assert "expected_useful_text_digest" in schema
    assert "useful_text_signature.digest" in schema
    assert "near_duplicate_signature" in schema
    assert "simhash-inspired-readable-near-duplicate-signature-v1" in schema
    assert "near_duplicate_storage_skip_advisory" in schema
    assert "simhash-inspired-generated-near-duplicate-storage-skip-advisory-v1" in schema
    assert "candidate_pair_limit" in schema
    assert "candidate_pair_count" in schema
    assert "candidate_pair_truncated" in schema
    assert "near_duplicate_storage_skip_advisory_run_count" in schema
    assert "near_duplicate_evidence_only" in schema
    assert "not_deduplication_decision" in schema
    assert "benchmark_score_summary" in schema
    assert "benchmark_quality_summary" in schema
    assert "metric_result_limit" in schema
    assert "metric_result_count" in schema
    assert "metric_result_total_count" in schema
    assert "metric_result_truncated" in schema
    assert "metric_limit" in schema
    assert "metric_count" in schema
    assert "metric_total_count" in schema
    assert "metric_truncated" in schema
    assert "failed_metric_limit" in schema
    assert "failed_metric_count" in schema
    assert "failed_metric_total_count" in schema
    assert "failed_metric_truncated" in schema
    assert "expected_values" in schema
    assert "actual_values" in schema
    assert "missing_actual_count" in schema
    assert "failed_url_count" in schema
    assert "failed_urls" in schema
    assert "failed_examples" in schema
    assert "failed_url_preview_limit" in schema
    assert "failed_url_preview_count" in schema
    assert "failed_url_preview_truncated" in schema
    assert "failed_example_preview_limit" in schema
    assert "failed_example_preview_count" in schema
    assert "failed_example_preview_truncated" in schema
    assert "repair_hint" in schema
    assert "guardrails-inspired-benchmark-quality-repair-v1" in schema
    assert "`GET /api/generated-scripts/promotion-readiness-profile`" in schema
    assert "great-expectations-whylogs-inspired-generated-promotion-readiness-profile-v1" in schema
    assert "`GET /api/generated-scripts/deployment-profile`" in schema
    assert "dagster-inspired-generated-crawler-deployment-profile-v1" in schema
    assert "`not_dagster_asset_graph`" in schema
    assert "`not_schedule_runtime`" in schema
    assert "`raw_script_source_not_returned`" in schema
    assert "`promotion_status_counts`" in schema
    assert "`candidate_profiles`" in schema
    assert "max_near_duplicate_storage_skip_candidate_count=0" in schema
    assert "near_duplicate_storage_skip_pressure_present" in schema
    assert "`GET /api/generated-scripts/runs/{run_id}` 的详情响应" in schema
    assert "field_quality_summary" in schema
    assert "compiled_script_plan.extraction_schema" in schema
    assert "site_structure" in schema
    assert "ai_summary" in schema
    assert "`max_evaluation_repair_cycles`" in schema
    assert "`evaluation_repair_attempts`" in schema
    assert "`generated_spec_repair_summary`" in schema
    assert "`evaluation_repair_summary`" in schema
    assert "repair_attempt_summary.profile=guardrails-instructor-inspired-generated-repair-attempt-summary-v1" in schema
    assert "`repair_attempt_source_counts`" in schema
    assert "`not_raw_repair_attempt_store`" in schema
    assert "browser_escalation_summary.profile=stagehand-browser-use-inspired-browser-escalation-summary-v1" in schema
    assert "runtime_failure_summary.profile=generated-crawler-runtime-failure-summary-v1" in schema
    assert "`runtime_failure_profiles`" in schema
    assert "`not_auto_runtime_repair_execution`" in schema
    assert "`GET /api/generated-scripts/browser-escalation-scorecard`" in schema
    assert "`GET /api/generated-scripts/ai-call-usage-scorecard`" in schema
    assert "`GET /api/generated-scripts/prompt-model-evaluation-scorecard`" in schema
    assert "`GET /api/generated-scripts/prompt-model-rollback-advisory-preview`" in schema
    assert "`GET /api/generated-scripts/structured-metadata-scorecard`" in schema
    assert "extruct-inspired-generated-structured-metadata-profile-v1" in schema
    assert "`not_raw_metadata_values`" in schema
    assert "`not_schema_org_validation`" in schema
    assert "openai-responses-generated-ai-call-usage-scorecard-v1" in schema
    assert "`top_token_call_profiles`" in schema
    assert "`top_token_call_truncated`" in schema
    assert "`top_token_calls_bounded`" in schema
    assert "`operator_supplied_price_estimate_only`" in schema
    assert "`not_authoritative_price_estimate`" in schema
    assert "`not_budget_enforcement`" in schema
    assert "`single_process_response_cache_only`" in schema
    assert "`not_persistent_prompt_cache`" in schema
    assert "mlflow-evidently-inspired-generated-prompt-model-evaluation-scorecard-v1" in schema
    assert "`prompt_model_profiles`" in schema
    assert "`governance_readiness`" in schema
    assert "`not_offline_replay_executor`" in schema
    assert "`not_model_registry`" in schema
    assert "`not_prompt_rollout_controller`" in schema
    assert "`not_auto_rollback`" in schema
    assert "`not_training_job`" in schema
    assert "mlflow-evidently-inspired-generated-prompt-model-rollback-advisory-preview-v1" in schema
    assert "`advisory_items`" in schema
    assert "`read_only_rollback_advisory_preview`" in schema
    assert "`heuristic_thresholds_only`" in schema
    assert "`POST /api/generated-scripts/prompt-model-rollout-decision-record`" in schema
    assert "`GET /api/generated-scripts/prompt-model-rollout-decision-profile`" in schema
    assert "mlflow-evidently-inspired-generated-prompt-model-rollout-decision-record-v1" in schema
    assert "mlflow-evidently-inspired-generated-prompt-model-rollout-decision-profile-v1" in schema
    assert "generated_prompt_model_rollout_decisions" in schema
    assert "`decision_key`" in schema
    assert "`decided_by_hash_prefix`" in schema
    assert "`not_prompt_config_writer`" in schema
    assert "`POST /api/generated-scripts/prompt-model-offline-replay-work-items-enqueue`" in schema
    assert "`POST /api/generated-scripts/prompt-model-offline-replay-work-items/{work_item_id}/process-claimed`" in schema
    assert "`POST /api/generated-scripts/prompt-model-offline-replay-worker-tick`" in schema
    assert "generated-prompt-model-offline-replay-worker-daemon-run-v1" in schema
    assert "`GET /api/generated-scripts/prompt-model-offline-replay-work-item-profile`" in schema
    assert "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-enqueue-v1" in schema
    assert "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-process-claimed-v1" in schema
    assert "temporal-sqs-inspired-generated-prompt-model-offline-replay-worker-tick-v1" in schema
    assert "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-profile-v1" in schema
    assert "generated_prompt_model_offline_replay_work_items" in schema
    assert "`work_item_key`" in schema
    assert "`holdout_sample_count`" in schema
    assert "`offline_replay_work_item_enqueue_only`" in schema
    assert "webarchiver-ai-provider-response-cache-event-v1" in schema
    assert "openai-responses-generated-ai-call-response-cache-summary-v1" in schema
    assert "`response_cache_observation_only`" in schema
    assert "`POST /api/generated-scripts/ai-call-quota-ledger-record`" in schema
    assert "openai-responses-generated-ai-call-quota-ledger-record-v1" in schema
    assert "`compact_quota_ledger_only`" in schema
    assert "`not_provider_billing_source`" in schema
    assert "webarchiver-ai-provider-circuit-breaker-policy-v1" in schema
    assert "`GET /api/generated-scripts/quality-improvement-profile`" in schema
    assert "whylogs-evidently-inspired-generated-quality-improvement-profile-v1" in schema
    assert "`quality_score_delta`" in schema
    assert "`improvement_status_counts`" in schema
    assert "`not_time_series_store`" in schema
    assert "`not_model_training_signal`" in schema
    assert "`raw_text_not_returned`" in schema
    assert "`GET /api/generated-scripts/learning-backlog-profile`" in schema
    assert "evidently-guardrails-inspired-generated-learning-backlog-profile-v1" in schema
    assert "`learning_priority_counts`" in schema
    assert "`learning_signal_counts`" in schema
    assert "`bounded_backlog_items`" in schema
    assert "`not_training_job`" in schema
    assert "`not_repair_job_creation`" in schema
    assert "`raw_script_source_not_returned`" in schema
    assert "`GET /api/generated-scripts/learning-export-capacity-plan`" in schema
    assert "label-studio-mlflow-delta-inspired-generated-learning-export-capacity-plan-v1" in schema
    assert "`estimated_learning_candidate_row_count`" in schema
    assert "`estimated_export_row_count`" in schema
    assert "`compact_row_shape`" in schema
    assert "`not_runtime_export_job`" in schema
    assert "`not_model_registry`" in schema
    assert "`raw_prompts_not_returned`" in schema
    assert "`raw_completions_not_returned`" in schema
    assert "`GET /api/generated-scripts/learning-export-readiness-profile`" in schema
    assert "label-studio-mlflow-delta-inspired-generated-learning-export-readiness-profile-v1" in schema
    assert "`export_ready_run_count`" in schema
    assert "`export_readiness_counts`" in schema
    assert "`evidence_coverage`" in schema
    assert "`bounded_export_row_profiles`" in schema
    assert "`not_snapshot_writer`" in schema
    assert "`GET /api/generated-scripts/learning-snapshot-manifest-plan`" in schema
    assert "delta-openlineage-inspired-generated-learning-snapshot-manifest-plan-v1" in schema
    assert "`estimated_manifest_entry_count`" in schema
    assert "`estimated_checkpoint_count`" in schema
    assert "`manifest_entry_shape`" in schema
    assert "`snapshot_boundaries`" in schema
    assert "`not_snapshot_writer`" in schema
    assert "`not_delta_table`" in schema
    assert "`not_lineage_server`" in schema
    assert "`GET /api/generated-scripts/recurring-schedule-capacity-plan`" in schema
    assert "dagster-temporal-inspired-generated-recurring-schedule-capacity-plan-v1" in schema
    assert "`estimated_daily_run_count`" in schema
    assert "`estimated_daily_url_budget`" in schema
    assert "`GET /api/generated-scripts/monitoring-window-capacity-plan`" in schema
    assert "dagster-nats-inspired-generated-monitoring-window-capacity-plan-v1" in schema
    assert "`estimated_due_run_count`" in schema
    assert "`bounded_due_window_scan_by_site_topic_hash`" in schema
    assert "`not_due_window_scan_runtime`" in schema
    assert "`not_schedule_daemon`" in schema
    assert "`not_crawler_execution`" in schema
    assert "stagehand-browser-use-inspired-browser-escalation-profile-v1" in schema
    assert "`escalation_advisory_run_count`" in schema
    assert "`current_runtime_mode_counts`" in schema
    assert "`recommended_runtime_mode_counts`" in schema
    assert "`trigger_counts`" in schema
    assert "`reason_counts`" in schema
    assert "`not_automatic_trial_rerun`" in schema
    assert "`not_runtime_browser_capability_grant`" in schema
    assert "`raw_urls_not_returned`" in schema
    assert "`previous_evaluation_failures`" in schema
    assert "`failed_quality_metrics`" in schema
    assert "`benchmark_example_failed_trial_count`" in schema
    assert "example_repair_directives.profile=autoscraper-inspired-generated-example-repair-v1" in schema
    assert "`selector_drift_failed_trial_count`" in schema
    assert (
        "`selector_drift_repair_directives.profile=scrapling-robula-inspired-generated-selector-drift-repair-v1`"
        in schema
    )
    assert "accepted relocation 只作为 observation，不触发 repair" in schema
    assert "`raw_selectors_not_returned`" in schema
    assert "`raw_dom_not_returned`" in schema
    assert "`metadata.wanted_examples`、`metadata.negative_examples` 和 `metadata.field_examples`" in schema
    assert "`not_raw_example_values`" in schema
    assert "不是 AutoScraper learned selector model" in schema
    assert "不是 selector relocation runtime" in schema
    assert "不会自动 promotion 或自动采用 relocated selector" in schema
    assert "`runtime_failed_trial_count`" in schema
    assert "raw-like / URL-like / stack-like error kind 会归并为 `runtime_error`" in schema
    assert "raw-like acceptance reason 会按 status 归并" in schema
    assert "`quality_repair_hints`" in schema
    assert "`failed_benchmark_schema_fields`" in schema
    assert "`benchmark_schema_repair_hints`" in schema
    assert (
        "不复制 raw selector、raw DOM、raw URL、raw field value、raw example value、raw error text、benchmark expected/actual 或完整 validation report"
        in schema
    )
    assert "raw error text" in schema
    assert "不新增表" in schema
    assert "legacy `generate()`" in schema


def test_docs_describe_generated_recurring_schedule_readiness_profile_boundaries() -> None:
    schema = _read("docs/schema.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    dagster = _read("docs/external-project-research/dagster/README.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")

    shared_phrases = (
        "GET /api/generated-scripts/recurring-schedule-readiness-profile",
        "dagster-kubernetes-cronjob-inspired-generated-recurring-schedule-readiness-profile-v1",
        "generated_crawler_automation_requests",
        "schedule_readiness.status",
        "readiness_status_counts",
        "request_status_counts",
        "bounded `schedule_profiles`",
        "activation_gate.profile=dagster-kubernetes-cronjob-inspired-generated-schedule-activation-gate-v1",
        "already_queued",
        "schedule_request_already_recorded",
        "read_only_schedule_readiness_profile",
        "derived_from_automation_plan",
        "bounded_schedule_profiles",
        "not_schedule_daemon",
        "not_workflow_runtime",
        "not_automation_request_creation",
        "not_crawler_execution",
        "not_persistent_cursor_store",
        "request_json_not_returned",
        "raw_urls_not_returned",
        "raw_page_text_not_returned",
        "raw_script_source_not_returned",
        "raw_prompts_not_returned",
        "raw_completions_not_returned",
    )
    for content in (schema, architecture, quickstart, dagster, decisions):
        for phrase in shared_phrases:
            assert phrase in content

    assert "generated_recurring_schedule_readiness_profile.profile" in schema
    assert "test_generated_crawler_recurring_schedule_readiness_profile_checks_schedule_candidates_without_enqueueing" in decisions
    assert "test_generated_crawler_recurring_schedule_readiness_profile_route_uses_bounded_limit" in decisions


def test_generated_crawler_automation_request_ledger_records_run_key_dedupe_without_execution() -> None:
    schema = _read("docs/schema.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    temporal = _read("docs/external-project-research/temporal/README.md")
    airflow = _read("docs/external-project-research/apache-airflow/README.md")
    argo = _read("docs/external-project-research/argo-workflows/README.md")
    celery = _read("docs/external-project-research/celery/README.md")
    bullmq = _read("docs/external-project-research/bullmq/README.md")
    rq = _read("docs/external-project-research/rq/README.md")
    sidekiq = _read("docs/external-project-research/sidekiq/README.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")

    shared_phrases = (
        "`POST /api/generated-scripts/automation-requests?limit=20`",
        "generated_crawler_automation_requests",
        "temporal-inspired-generated-crawler-automation-request-ledger-v1",
        "uq_generated_crawler_automation_requests_run_key",
        "request_status_counts",
        "inserted_request_count",
        "already_recorded_request_count",
        "request_ledger_only",
        "derived_from_automation_plan",
        "not_workflow_runtime",
        "not_schedule_daemon",
        "not_crawler_execution",
        "not_persistent_cursor_store",
        "not_atomic_database_upsert",
        "raw_urls_not_returned",
        "raw_script_source_not_returned",
    )
    for content in (schema, architecture, quickstart, temporal, decisions):
        for phrase in shared_phrases:
            assert phrase in content

    list_phrases = (
        "`GET /api/generated-scripts/automation-requests?limit=20&status=pending`",
        "temporal-inspired-generated-crawler-automation-request-list-v1",
        "request_truncated",
        "automation_kind_counts",
        "automation_kind_filter",
        "read_only_ledger_view",
        "bounded_preview",
        "not_request_claim",
        "not_worker_lease",
        "request_json_not_returned",
    )
    for content in (schema, architecture, quickstart, temporal, decisions):
        for phrase in list_phrases:
            assert phrase in content

    queue_profile_phrases = (
        "`GET /api/generated-scripts/automation-requests/queue-profile?limit=20`",
        "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-queue-profile-v1",
        "pending_kind_counts",
        "pending_age_buckets",
        "oldest_pending_age_seconds",
        "kind_profiles",
        "read_only_queue_profile",
        "bounded_pending_sample",
        "not_full_ledger_scan",
        "not_request_claim",
        "not_claim_token_creation",
        "request_json_not_returned",
    )
    for content in (schema, architecture, quickstart, temporal, decisions):
        for phrase in queue_profile_phrases:
            assert phrase in content

    health_profile_phrases = (
        "`GET /api/generated-scripts/automation-requests/health-profile?limit=20&max_stalled_count=3`",
        "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-health-profile-v1",
        "claim_pressure",
        "heartbeat_pressure",
        "stale_claim_count",
        "renewable_claim_count",
        "heartbeat_reported_claim_count",
        "heartbeat_missing_claim_count",
        "latest_heartbeat_age_seconds",
        "worker_stage_counts",
        "automation_kind_filter",
        "max_stalled_risk_count",
        "dead_lettered_request_count",
        "read_only_health_profile",
        "bounded_recent_sample",
        "not_reclaim_operation",
        "not_worker_liveness_probe",
    )
    for content in (schema, architecture, quickstart, temporal, decisions):
        for phrase in health_profile_phrases:
            assert phrase in content

    dead_letter_review_phrases = (
        "`GET /api/generated-scripts/automation-requests/dead-letter-review?limit=20`",
        "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-review-v1",
        "review_cards",
        "failure_reason_counts",
        "completion_profile_counts",
        "read_only_dead_letter_review",
        "not_retry_operation",
        "raw_worker_identity_not_returned",
        "claim_token_hash_not_returned",
    )
    for content in (schema, architecture, quickstart, temporal, decisions):
        for phrase in dead_letter_review_phrases:
            assert phrase in content

    completion_outcome_phrases = (
        "`GET /api/generated-scripts/automation-requests/completion-outcome-profile?limit=20`",
        "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-outcome-profile-v1",
        "completion_status_counts",
        "kind_outcome_profiles",
        "read_only_completion_outcome_profile",
        "bounded_terminal_sample",
        "not_retry_operation",
        "raw_worker_identity_not_returned",
        "claim_token_hash_not_returned",
    )
    for content in (schema, architecture, quickstart, temporal, decisions):
        for phrase in completion_outcome_phrases:
            assert phrase in content

    improvement_priority_phrases = (
        "`GET /api/generated-scripts/automation-requests/improvement-priority-profile?limit=20`",
        "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-improvement-priority-profile-v1",
        "repair_action_counts",
        "improvement_priority_profiles",
        "read_only_improvement_priority_profile",
        "bounded_failed_sample",
        "not_requeue_operation",
        "raw_worker_identity_not_returned",
        "claim_token_hash_not_returned",
    )
    for content in (schema, architecture, quickstart, temporal, decisions):
        for phrase in improvement_priority_phrases:
            assert phrase in content

    repair_advisory_phrases = (
        "`GET /api/generated-scripts/automation-requests/repair-advisory-preview?limit=20`",
        "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-repair-advisory-preview-v1",
        "advisory_repair_items",
        "repair_action_filter",
        "failure_reason_filter",
        "read_only_repair_advisory_preview",
        "bounded_failed_sample",
        "not_requeue_operation",
        "raw_worker_identity_not_returned",
        "claim_token_hash_not_returned",
    )
    for content in (schema, architecture, quickstart, temporal, decisions):
        for phrase in repair_advisory_phrases:
            assert phrase in content

    retry_backoff_phrases = (
        "`GET /api/generated-scripts/automation-requests/retry-backoff-profile",
        "airflow-argo-inspired-generated-crawler-automation-request-retry-backoff-profile-v1",
        "generated_crawler_automation_request_retry_backoff_profile()",
        "generated_crawler_automation_requests",
        "airflow_retry_exponential_backoff_and_argo_retry_strategy",
        "max_retry_count",
        "initial_backoff_seconds",
        "max_backoff_seconds",
        "retry_status_counts",
        "retry_ready_count",
        "retry_waiting_count",
        "retry_exhausted_count",
        "manual_review_required_count",
        "backoff_bucket_counts",
        "retry_candidate_profiles",
        "read_only_retry_backoff_profile",
        "bounded_failed_sample",
        "not_full_ledger_scan",
        "not_retry_operation",
        "not_requeue_operation",
        "not_request_claim",
        "not_worker_lease",
        "not_crawler_execution",
        "not_schedule_daemon",
        "not_workflow_runtime",
        "not_airflow_dag",
        "not_argo_workflow",
        "request_json_not_returned",
        "raw_urls_not_returned",
        "raw_worker_identity_not_returned",
        "raw_script_source_not_returned",
        "claim_token_hash_not_returned",
    )
    for content in (schema, architecture, quickstart, airflow, argo, decisions):
        for phrase in retry_backoff_phrases:
            assert phrase in content

    requeue_phrases = (
        "`POST /api/generated-scripts/automation-requests/{request_id}/requeue`",
        "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-requeue-v1",
        "manual_requeue_only",
        "failed_request_only",
        "not_background_redrive_task",
        "reset_claim_count",
        "raw_worker_identity_not_returned",
        "claim_token_hash_not_returned",
    )
    for content in (schema, architecture, quickstart, temporal, decisions):
        for phrase in requeue_phrases:
            assert phrase in content

    retry_requeue_phrases = (
        "`POST /api/generated-scripts/automation-requests/{request_id}/retry-requeue`",
        "celery-airflow-argo-inspired-generated-crawler-automation-request-retry-requeue-v1",
        "retry_requeue_failed_generated_crawler_automation_request()",
        "celery_airflow_argo_retry_backoff_policy",
        "policy_checked_retry_requeue_only",
        "failed_request_only",
        "retry_ready_only",
        "claim_count_preserved",
        "not_background_retry_worker",
        "not_bulk_redrive",
        "not_request_claim",
        "not_worker_lease",
        "not_crawler_execution",
        "not_schedule_daemon",
        "not_workflow_runtime",
        "request_json_not_returned",
        "raw_urls_not_returned",
        "raw_worker_identity_not_returned",
        "raw_script_source_not_returned",
        "claim_token_hash_not_returned",
        "preserved_claim_count",
        "reset_claim_count=false",
    )
    for content in (schema, architecture, quickstart, celery, decisions):
        for phrase in retry_requeue_phrases:
            assert phrase in content

    retry_requeue_ready_phrases = (
        "`POST /api/generated-scripts/automation-requests/retry-requeue-ready`",
        "rq-sidekiq-celery-inspired-generated-crawler-automation-request-retry-requeue-ready-v1",
        "retry_requeue_ready_generated_crawler_automation_requests()",
        "rq-sidekiq-celery-inspired-generated-crawler-automation-request-retry-requeue-ready-metadata-v1",
        "celery_airflow_argo_retry_backoff_policy",
        "bounded_retry_requeue_ready",
        "skip_locked_failed_scan",
        "failed_request_only",
        "retry_ready_only",
        "claim_count_preserved",
        "not_background_retry_worker",
        "not_bulk_redrive",
        "not_request_claim",
        "not_worker_lease",
        "not_crawler_execution",
        "not_schedule_daemon",
        "not_workflow_runtime",
        "request_json_not_returned",
        "raw_urls_not_returned",
        "raw_worker_identity_not_returned",
        "raw_script_source_not_returned",
        "claim_token_hash_not_returned",
        "sampled_failed_request_count",
        "retry_requeue_ready_truncated",
        "retry_requeued_count",
        "skipped_request_count",
        "refused_request_profiles",
    )
    for content in (schema, architecture, quickstart, celery, rq, sidekiq, decisions):
        for phrase in retry_requeue_ready_phrases:
            assert phrase in content

    dead_letter_requeue_phrases = (
        "`POST /api/generated-scripts/automation-requests/dead-letter-requeue`",
        "rq-sidekiq-bullmq-inspired-generated-crawler-automation-request-dead-letter-requeue-v1",
        "requeue_dead_letter_generated_crawler_automation_requests()",
        "rq-sidekiq-bullmq-inspired-generated-crawler-automation-request-dead-letter-requeue-metadata-v1",
        "bounded_dead_letter_requeue",
        "skip_locked_failed_scan",
        "dead_letter_metadata_required",
        "failed_request_only",
        "claim_count_reset",
        "not_background_redrive_task",
        "not_bulk_redrive",
        "not_request_claim",
        "not_worker_lease",
        "not_crawler_execution",
        "not_schedule_daemon",
        "not_workflow_runtime",
        "request_json_not_returned",
        "raw_urls_not_returned",
        "raw_worker_identity_not_returned",
        "raw_script_source_not_returned",
        "claim_token_hash_not_returned",
        "sampled_failed_request_count",
        "dead_letter_requeue_truncated",
        "dead_letter_requeued_count",
        "skipped_request_profiles",
    )
    for content in (schema, architecture, quickstart, bullmq, rq, sidekiq, decisions):
        for phrase in dead_letter_requeue_phrases:
            assert phrase in content

    claim_phrases = (
        "`POST /api/generated-scripts/automation-requests/{request_id}/claim`",
        "temporal-sqs-inspired-generated-crawler-automation-request-claim-v1",
        "0042_add_generated_crawler_automation_request_claim_lease",
        "claimed_by_worker",
        "claim_expires_at",
        "claim_token_hash",
        "ix_generated_crawler_automation_requests_status_claim_expires",
        "ix_generated_crawler_automation_requests_worker_status_expires",
        "claim_only",
        "not_worker_heartbeat",
        "not_claim_renewal",
        "not_completion_protocol",
        "claim_token_returned_once",
        "claim_token_hash_only_persisted",
    )
    for content in (schema, architecture, quickstart, temporal, decisions):
        for phrase in claim_phrases:
            assert phrase in content

    claim_next_phrases = (
        "`POST /api/generated-scripts/automation-requests/claim-next`",
        "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-v1",
        "claim_next_only",
        "bounded_pending_scan",
        "automation_kind_filter",
        "queue_style_kind_routing",
        "not_worker_heartbeat_loop",
        "not_cursor_advancement",
        "claim_token_returned_once",
        "claim_token_hash_only_persisted",
        "request_json_not_returned",
    )
    for content in (schema, architecture, quickstart, temporal, decisions):
        for phrase in claim_next_phrases:
            assert phrase in content

    claim_next_preview_phrases = (
        "`GET /api/generated-scripts/automation-requests/claim-next-preview`",
        "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-preview-v1",
        "read_only_claim_next_preview",
        "bounded_pending_scan",
        "automation_kind_filter",
        "not_request_claim",
        "not_claim_token_creation",
        "not_cursor_advancement",
        "request_json_not_returned",
    )
    for content in (schema, architecture, quickstart, temporal, decisions):
        for phrase in claim_next_preview_phrases:
            assert phrase in content

    heartbeat_phrases = (
        "`POST /api/generated-scripts/automation-requests/{request_id}/heartbeat`",
        "temporal-prefect-celery-inspired-generated-crawler-automation-request-heartbeat-v1",
        "heartbeat_only",
        "worker_stage",
        "compact_progress_only",
        "not_background_heartbeat_loop",
        "not_claim_renewal",
        "not_completion_protocol",
        "not_cursor_advancement",
    )
    for content in (schema, architecture, quickstart, temporal, decisions):
        for phrase in heartbeat_phrases:
            assert phrase in content

    renewal_phrases = (
        "`POST /api/generated-scripts/automation-requests/{request_id}/renew`",
        "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-renewal-v1",
        "renewal_only",
        "renewed_at",
        "visibility_timeout_seconds",
        "claim_token_required",
        "claim_token_hash_only_verified",
        "not_worker_heartbeat_loop",
        "not_background_claim_renewal",
        "not_completion_protocol",
        "not_cursor_advancement",
    )
    for content in (schema, architecture, quickstart, temporal, decisions):
        for phrase in renewal_phrases:
            assert phrase in content

    completion_phrases = (
        "`POST /api/generated-scripts/automation-requests/{request_id}/complete`",
        "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-v1",
        "0043_add_generated_crawler_automation_request_completion",
        "completed_at",
        "completion_status",
        "completion_json",
        "ix_generated_crawler_automation_requests_status_completed",
        "completion_only",
        "claim_token_required",
        "claim_token_hash_only_verified",
        "not_cursor_advancement",
    )
    for content in (schema, architecture, quickstart, temporal, decisions):
        for phrase in completion_phrases:
            assert phrase in content

    stale_reclaim_phrases = (
        "`POST /api/generated-scripts/automation-requests/reclaim-stale`",
        "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-stale-reclaim-v1",
        "request_status=claimed",
        "request_status=pending",
        "reclaim_limit",
        "reclaimed_request_count",
        "expired_claim_count",
        "dead_lettered_request_count",
        "max_stalled_count",
        "bounded_reclaim",
        "stale_claim_reclaim_only",
        "max_stalled_policy",
        "not_background_reclaim_scheduler",
    )
    for content in (schema, architecture, quickstart, temporal, decisions):
        for phrase in stale_reclaim_phrases:
            assert phrase in content

    stale_reclaim_background_phrases = (
        "BackgroundMaintenanceService.tick_generated_crawler_automation_stale_reclaim()",
        "GeneratedScriptRunService.reclaim_stale_generated_crawler_automation_requests()",
        "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_INTERVAL_SECONDS",
        "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_BATCH_SIZE",
        "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_MAX_STALLED_COUNT",
        "background_maintenance.generated_crawler_automation_stale_reclaim",
        "background-maintenance:generated-crawler-automation-stale-reclaim",
        "不执行 crawler、不续约 claim、不写 worker heartbeat、不调用 completion protocol、不推进 cursor",
    )
    for content in (schema, architecture, quickstart):
        for phrase in stale_reclaim_background_phrases:
            assert phrase in content

    assert "Schedule ID" in temporal
    assert "ScheduleOverlapPolicy" in temporal
    assert "workflow id" in temporal
    assert "test_record_generated_crawler_automation_requests_dedupes_by_run_key_without_launching_runs" in decisions
    assert "test_generated_crawler_automation_requests_route_records_bounded_plan" in decisions
    assert "test_list_generated_crawler_automation_requests_filters_pending_with_bounded_preview" in decisions
    assert "test_list_generated_crawler_automation_requests_filters_by_automation_kind" in decisions
    assert "test_generated_crawler_automation_requests_route_lists_bounded_status_filter" in decisions
    assert "test_generated_crawler_automation_requests_route_lists_automation_kind_filter" in decisions
    assert "test_generated_crawler_automation_requests_route_rejects_invalid_automation_kind_before_service" in decisions
    assert "test_generated_crawler_automation_request_queue_profile_summarizes_pending_pressure_by_kind" in decisions
    assert "test_generated_crawler_automation_request_queue_profile_route_delegates_limit_and_kind" in decisions
    assert (
        "test_generated_crawler_automation_request_health_profile_summarizes_claim_pressure_without_raw_payloads"
        in decisions
    )
    assert "heartbeat_pressure" in decisions
    assert (
        "test_generated_crawler_automation_request_health_profile_route_delegates_bounded_limit_and_max_stalled"
        in decisions
    )
    assert "test_generated_crawler_automation_request_health_profile_filters_by_automation_kind" in decisions
    assert "test_generated_crawler_automation_request_health_profile_route_delegates_automation_kind_filter" in decisions
    assert (
        "test_generated_crawler_automation_request_health_profile_route_rejects_invalid_automation_kind_before_service"
        in decisions
    )
    assert (
        "test_generated_crawler_automation_request_dead_letter_review_summarizes_failed_requests_without_raw_payloads"
        in decisions
    )
    assert (
        "test_generated_crawler_automation_request_dead_letter_review_route_delegates_bounded_limit" in decisions
    )
    assert (
        "test_generated_crawler_automation_request_completion_outcome_profile_summarizes_terminal_outcomes"
        in decisions
    )
    assert (
        "test_generated_crawler_automation_request_completion_outcome_profile_route_delegates_limit_and_kind"
        in decisions
    )
    assert (
        "test_generated_crawler_automation_request_improvement_priority_profile_summarizes_failed_actions"
        in decisions
    )
    assert (
        "test_generated_crawler_automation_request_improvement_priority_profile_route_delegates_limit_and_kind"
        in decisions
    )
    assert (
        "test_generated_crawler_automation_request_repair_advisory_preview_returns_bounded_action_items"
        in decisions
    )
    assert (
        "test_generated_crawler_automation_request_repair_advisory_preview_route_delegates_limit_and_kind"
        in decisions
    )
    assert (
        "test_generated_crawler_automation_request_repair_advisory_preview_filters_by_repair_action" in decisions
    )
    assert (
        "test_generated_crawler_automation_request_repair_advisory_preview_route_rejects_invalid_repair_action_before_service"
        in decisions
    )
    assert (
        "test_generated_crawler_automation_request_repair_advisory_preview_filters_by_failure_reason" in decisions
    )
    assert (
        "test_generated_crawler_automation_request_repair_advisory_preview_route_rejects_raw_failure_reason_before_service"
        in decisions
    )
    assert (
        "test_generated_crawler_automation_request_retry_backoff_profile_classifies_failed_requests_without_payloads"
        in decisions
    )
    assert "test_generated_crawler_automation_request_retry_backoff_profile_route_delegates_policy" in decisions
    assert (
        "test_requeue_failed_generated_crawler_automation_request_resets_terminal_state_without_execution" in decisions
    )
    assert "test_requeue_failed_generated_crawler_automation_request_route_delegates_with_reviewer" in decisions
    assert (
        "test_retry_requeue_failed_generated_crawler_automation_request_requeues_ready_without_resetting_claim_count"
        in decisions
    )
    assert "test_retry_requeue_failed_generated_crawler_automation_request_route_delegates_policy" in decisions
    assert (
        "test_retry_requeue_ready_generated_crawler_automation_requests_requeues_only_ready_rows"
        in decisions
    )
    assert "test_retry_requeue_ready_generated_crawler_automation_requests_route_delegates_policy" in decisions
    assert "test_requeue_dead_letter_generated_crawler_automation_requests_requeues_only_dead_letters" in decisions
    assert (
        "test_requeue_dead_letter_generated_crawler_automation_requests_filters_kind_and_commits_only_when_mutated"
        in decisions
    )
    assert (
        "test_requeue_dead_letter_generated_crawler_automation_requests_route_delegates_reviewer_limit_and_kind"
        in decisions
    )
    assert "test_claim_generated_crawler_automation_request_marks_pending_with_visibility_token_without_execution" in decisions
    assert "test_generated_crawler_automation_request_claim_route_delegates_with_worker_and_visibility_timeout" in decisions
    assert (
        "test_claim_next_generated_crawler_automation_request_claims_oldest_pending_without_execution" in decisions
    )
    assert "test_claim_next_generated_crawler_automation_request_filters_pending_by_automation_kind" in decisions
    assert (
        "test_generated_crawler_automation_request_claim_next_route_delegates_with_worker_and_visibility_timeout"
        in decisions
    )
    assert "test_heartbeat_generated_crawler_automation_request_records_progress_without_execution" in decisions
    assert (
        "test_generated_crawler_automation_request_heartbeat_route_delegates_with_token_stage_and_progress"
        in decisions
    )
    assert "test_generated_crawler_automation_request_claim_lease_migration_metadata" in decisions
    assert "test_renew_generated_crawler_automation_request_extends_claim_with_token_without_execution" in decisions
    assert "test_renew_generated_crawler_automation_request_rejects_expired_claim_without_mutation" in decisions
    assert "test_generated_crawler_automation_request_renewal_route_delegates_with_token_and_timeout" in decisions
    assert "test_complete_generated_crawler_automation_request_closes_claim_with_token_without_execution" in decisions
    assert "test_generated_crawler_automation_request_completion_route_delegates_with_token_and_status" in decisions
    assert "test_generated_crawler_automation_request_completion_migration_metadata" in decisions
    assert "test_reclaim_stale_generated_crawler_automation_requests_requeues_expired_claims_without_execution" in decisions
    assert (
        "test_reclaim_stale_generated_crawler_automation_requests_dead_letters_over_max_stalled_without_execution"
        in decisions
    )
    assert "test_reclaim_stale_generated_crawler_automation_requests_skips_unexpired_and_terminal_rows" in decisions
    assert "test_generated_crawler_automation_request_stale_reclaim_route_delegates_bounded_limit" in decisions
    assert "test_generated_crawler_automation_request_stale_reclaim_route_delegates_max_stalled_count" in decisions
    assert "test_generated_crawler_automation_request_table_columns_and_indexes" in decisions


def test_schema_doc_documents_frontier_decision_audit_table() -> None:
    schema = _read("docs/schema.md")

    assert "frontier_decision_audits" in schema
    assert "frontier_decision_audits`（已删除）" in schema
    assert "frontier_attempts.result_json.frontier_decision_audit" in schema
    assert "application/frontier_records.py` 已删除" in schema
    assert "GET /api/frontier/attempt-decision-evidence` 是从最近 `frontier_attempts` 派生" in schema
    assert "heritrix-inspired-frontier-queue-summary-v1" in schema
    assert "returned_queue_count" in schema
    assert "queue_truncated" in schema
    assert "decision_kind" in schema
    assert "selected_url_id" in schema
    assert "counts_json" in schema
    assert "decision_json" in schema
    assert "selected" in schema
    assert "candidate_snapshot" in schema
    assert "strategy" in schema
    assert "strategy.runtime_resolution" in schema
    assert "invalid_active_descriptor" in schema
    assert "validation_error" in schema
    assert "descriptor_validation" in schema
    assert "activation 会先运行同一套 scorecard gate" in schema
    assert "frontier strategy activation blocked" in schema
    assert "unsupported_baseline_strategy_version" in schema
    assert "supported_baseline_strategy_version" in schema
    assert "comparison_mode_not_shadow_replay" in schema
    assert "record_identity_evidence" in schema
    assert "airbyte-singer-inspired-saved-record-identity-v1" in schema
    assert "saved_identity_evidence_hit_rate" in schema
    assert "mean_saved_identity_digest_count" in schema
    assert "total_decisions" in schema
    assert "replay_coverage_rate" in schema
    assert "skipped_decision_rate" in schema
    assert "baseline_selected_url_change_rate" in schema
    assert "candidate_selected_url_change_rate" in schema
    assert "changed_decision_rate" in schema
    assert "unchanged_decision_rate" in schema
    assert "mean_top_score_delta" in schema
    assert "去除首尾空白" in schema
    assert "canonical key 比较" in schema
    assert "missing_selected_url" in schema
    assert "非空白 live selected URL" in schema
    assert "non_fetchable_selected_url" in schema
    assert "live selected URL 不是带 host 的绝对 HTTP(S) URL" in schema
    assert "malformed HTTP(S) URL" in schema
    assert "非法端口" in schema
    assert "malformed_candidate_snapshot_items" in schema
    assert "no_selectable_candidate_snapshot_items" in schema
    assert "绝对 HTTP(S) URL" in schema
    assert "snapshot item status" in schema
    assert "去除首尾空白并小写化" in schema
    assert "`queued` / `retry` / `revisit`" in schema
    assert "空白 `suppression_hint`" in schema
    assert "布尔值 `suppression_hint=false`" in schema
    assert '`suppression_hint="false"`' in schema
    assert "数值 `suppression_hint=0`" in schema
    assert '`suppression_hint="0"`' in schema
    assert "视为缺失" in schema
    assert "非空 `next_eligible_at`" in schema
    assert "布尔值 `next_eligible_at=false`" in schema
    assert '`next_eligible_at="false"`' in schema
    assert "数值 `next_eligible_at=0`" in schema
    assert '`next_eligible_at="0"`' in schema
    assert "暂未释放" in schema
    assert "按 `ranking_factors` 顺序逐项比较" in schema
    assert "live projection ordering" in schema
    assert "布尔值 `should_render=true`" in schema
    assert "非布尔 `should_render`" in schema
    assert "`eligible_by_domain=false`" in schema
    assert '`eligible_by_domain="false"`' in schema
    assert "数值 `eligible_by_domain=0`" in schema
    assert '`eligible_by_domain="0"`' in schema
    assert "正整数 `frontier_id`" in schema
    assert "正整数 `url_id`" in schema
    assert "浮点 ID（包括 `1.0`）" in schema
    assert "布尔值数值因子" in schema
    assert "无效数值" in schema
    assert "非整数浮点数值因子" in schema
    assert "即使同一 audit 因其他原因 skipped" in schema
    assert "truncated_snapshot_rate" in schema
    assert '`candidate_snapshot.truncated="true"`' in schema
    assert "candidate_snapshot_replay_truncated" in schema
    assert "candidate_snapshot_replay_incomplete" in schema
    assert "candidate_snapshot_replay_baseline_mismatch" in schema
    assert "candidate_snapshot_replay_unsupported_baseline" in schema
    assert "candidate_snapshot_replay_comparison_mode_not_shadow_replay" in schema


def test_schema_doc_documents_frontier_claim_marker_identity() -> None:
    schema = _read("docs/schema.md")

    assert "frontier_leases" in schema
    assert "已删除" in schema
    assert "claim_marker_id`：当前 ready-row claim marker 主键" in schema
    assert "不会在新迁移中恢复" in schema
    assert "不会注册到 `Base.metadata.tables`" in schema
    assert "FrontierLease` fake-session 行形状也已删除" in schema
    assert "GET /api/frontier/ready-queue/claim-markers` 是从 claimed `frontier_ready_queue.row_key_json.claim` 派生" in schema
    assert "不应把 `frontier_leases` 纳入 hot table" in schema
    assert "frontier_result_commits" in schema
    assert "uq_frontier_result_commits_commit_key" in schema
    assert "ix_frontier_result_commits_claim_marker_attempt_url_status" in schema
    assert "frontier-result-commit-ledger-entry-v1" in schema
    assert "ledger_status=already_recorded" in schema
    assert "INSERT ... ON CONFLICT DO NOTHING RETURNING id" in schema
    assert "not_atomic_database_upsert" in schema
    assert "非 PostgreSQL / mock fallback" in schema
    assert "not_frontier_result_commit_ledger_write" in schema
    assert "claim / expiry / reclaim evidence 应写入" in schema
    assert "没有后台 reclaim scheduler" not in schema


def test_requirements_docs_explain_urls_vs_frontier_state_split() -> None:
    requirements = _read("docs/requirements-and-framework.md")

    assert "urls 表保留 URL 身份与最新抓取摘要" in requirements
    assert "apex_domains 表保留域名健康、冷却和预算状态" in requirements
    assert "topic_frontier_states" in requirements
    assert "不是持久化队列表" in requirements


def test_schema_docs_document_topic_link_edge_aggregate() -> None:
    schema = _read("docs/schema.md")

    assert "topic_link_observations" in schema
    assert "topic_link_edges" in schema
    assert "迁移 0031 新增" in schema
    assert "source_url_id -> target_url_id" in schema
    assert "observation_count" in schema
    assert "last_topic_score" in schema
    assert "max_topic_score" in schema
    assert "last_scorer_version" in schema
    assert "build_topic_link_arc_stream()" in schema
    assert "GET /api/topic-review/topic-link-arc-stream" in schema
    assert "build_topic_graph_host_domain_feature_profile()" in schema
    assert "GET /api/topic-review/topic-graph-host-domain-feature-profile" in schema
    assert "commoncrawl-inspired-topic-link-host-domain-feature-profile-v1" in schema
    assert "raw_hosts_not_returned" in schema
    assert "bounded compact arc stream" in schema
    assert "默认上限 1000，硬上限 10000" in schema
    assert "`(source_url_id, target_url_id)` keyset cursor" in schema
    assert "`after_source_url_id` 和 `after_target_url_id`" in schema
    assert "uq_topic_link_edges_source_target" in schema
    assert "ix_topic_link_edges_target_score" in schema
    assert "不是完整 WebGraph/BVGraph 式压缩 hyperlink graph store" in schema
    assert "random-access offset index" in schema


def test_schema_doc_documents_frontier_maturity_tables_as_current_orm_facts() -> None:
    schema = _read("docs/schema.md")

    assert "0025：新增 `crawl_jobs` 和 `frontier_attempts`" in schema
    assert "0026：新增 `host_budget_states`" in schema
    assert "0027：新增 `frontier_learning_events`" in schema
    assert "0028：新增 `topic_scorer_versions`、`topic_learning_runs` 和 `branch_yield_metrics`" in schema
    assert "`GET /api/topic-review/scorer-maintenance-profile`" in schema
    assert "`evidently-river-inspired-topic-scorer-maintenance-profile-v1`" in schema
    assert "`does_not_create_learning_run`" in schema
    assert "0029：新增 `frontier_strategy_versions`" in schema
    assert "0031：新增 `topic_link_edges`" in schema
    assert "0035：新增 `frontier_result_commits`" in schema
    assert "旧 `frontier_attempt_cold_export_manifests` 已从最终 schema 删除" in schema
    assert "| `crawl_jobs` | 是 | Frontier run control / crawl job 生命周期 |" in schema
    assert "| `frontier_attempts` | 是 | URL 选择、执行和反馈事实 |" in schema
    assert "| `frontier_result_commits` | 是 | unique `commit_key` result commit ledger；PostgreSQL terminal path 使用 `ON CONFLICT DO NOTHING`，仍不是完整 exactly-once worker side-effect commit |" in schema
    assert "| `frontier_attempt_cold_export_manifests` | 否 | 已删除；`record_frontier_attempt_cold_export_manifest()`" in schema
    assert "frontier-attempt-cold-export-manifest-record-v1" in schema
    assert "not_parquet_writer" in schema
    assert "future idempotent result commit" not in schema
    assert "尚未自动写入 ledger" not in schema
    assert "| `host_budget_states` | 是 | host/domain 预算、并发和冷却状态 |" in schema
    assert "| `frontier_learning_events` | 是 | append-only 学习与复审事件账本 |" in schema
    assert "| `frontier_strategy_versions` | 是 | frontier strategy 版本状态 |" in schema
    assert "| `topic_link_observations` | 是 | topic link observation 审计证据 |" in schema
    assert "| `topic_link_edges` | 是 | URL id source -> target 的紧凑链接聚合 |" in schema
    assert "discovery_fanout_summary" in schema
    assert "irlbot-inspired-discovery-fanout-v1" in schema
    assert "raw_url_list_persisted=false" in schema


def test_docs_document_topic_scorer_deployment_profile() -> None:
    schema = _read("docs/schema.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    research_index = _read("docs/external-project-research/README.md")

    shared_phrases = (
        "GET /api/topic-review/scorer-deployment-profile",
        "mlflow-vespa-inspired-topic-scorer-deployment-profile-v1",
        "compact_deployment_profile_only",
        "not_model_artifact_registry",
        "not_automatic_scorer_activation",
        "raw_training_examples_not_returned",
    )
    for content in (schema, architecture, quickstart, decisions):
        for phrase in shared_phrases:
            assert phrase in content

    assert "test_scorer_deployment_profile_summarizes_recent_versions_without_raw_training_data" in decisions
    assert "test_topic_review_scorer_deployment_profile_endpoint_returns_profile" in decisions
    assert "mlflow-model-registry/" in research_index

    mlflow_note = _read("docs/external-project-research/mlflow-model-registry/README.md")
    for phrase in (
        "MLflow Model Registry",
        "registered model",
        "model version",
        "aliases",
        "tags",
        "deployment workflow",
        "scorer_deployment_profile",
        "not_model_artifact_registry",
    ):
        assert phrase in mlflow_note


def test_external_research_decision_doc_does_not_list_frontier_v1_facts_as_missing() -> None:
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")

    assert "缺少明确的 `crawl_job` 概念" not in decisions
    assert "缺少 durable `frontier_attempt`" not in decisions
    assert "4. 实现 crawl job / frontier attempt / host budget state / learning event 的最小数据库模型和迁移。" not in decisions
    assert "已完成：实现 crawl job / frontier attempt / host budget state / learning event 的最小数据库模型和迁移。" in decisions


def test_external_project_research_index_includes_second_wave_projects() -> None:
    index = _read("docs/external-project-research/README.md")

    for path in (
        "frontera/",
        "apache-stormcrawler/",
        "ache/",
        "archiveweb-page/",
        "outbackcdx/",
        "common-crawl/",
        "brozzler/",
        "warcio/",
        "wacz/",
        "py-wacz/",
        "lucene/",
        "tantivy/",
        "opensearch/",
        "norconex/",
        "colly/",
        "yacy/",
        "google-robotstxt/",
        "browser-use/",
        "outlines/",
        "great-expectations/",
        "river/",
        "crawler-commons/",
        "crawlee/",
        "trafilatura/",
        "apache-tika/",
        "mozilla-readability/",
        "justext/",
        "readability-lxml/",
        "dragnet/",
        "warcprox/",
        "pywb/",
        "openwayback/",
        "solrwayback/",
        "bubing/",
        "irlbot/",
        "ubicrawler/",
        "rendezvous-hashing/",
        "mercator/",
        "redisbloom/",
        "rocksdb-bloom-filter/",
        "bigtable-hbase-cassandra-wide-rows/",
        "apache-parquet-iceberg/",
        "apache-datasketches/",
        "apache-solr-deduplication/",
        "singer-spec/",
        "webgraph/",
        "hyphe/",
        "vespa/",
        "webarena/",
        "diffbot/",
        "playwright/",
        "airbyte/",
        "zyte-api/",
        "scrapegraphai/",
        "guardrails-ai/",
        "whylogs/",
        "unstructured/",
        "extruct/",
        "robot-framework-browser/",
        "graphile-worker/",
        "kubernetes-cronjob/",
    ):
        assert path in index


def test_graphile_worker_external_project_note_records_postgres_queue_lessons() -> None:
    content = _read("docs/external-project-research/graphile-worker/README.md")
    old_claim_next_boundary = "delegated " "single-row claim"

    for phrase in (
        "PostgreSQL-backed job queue",
        "at-least-once",
        "LISTEN/NOTIFY",
        "keep the jobs table small",
        "claim_locking_evidence.profile=postgres-skip-locked-ready-queue-claim-locking-v1",
        "locked_candidate_claim",
        "not_single_sql_dequeue_update",
    ):
        assert phrase in content
    assert old_claim_next_boundary not in content


def test_queue_external_project_notes_track_locked_candidate_claim_boundary() -> None:
    old_delegate_limit = "delegates_" "single_row_claim"
    old_delegate_text = "单行 claim 委托"
    old_delegated_text = "delegated " "single-row"

    for relative_path in (
        "docs/external-project-research/pgmq/README.md",
        "docs/external-project-research/amazon-sqs/README.md",
        "docs/external-project-research/foundationdb/README.md",
        "docs/external-project-research/graphile-worker/README.md",
    ):
        content = _read(relative_path)
        assert "locked candidate" in content or "locked candidate helper" in content
        assert old_delegate_limit not in content
        assert old_delegate_text not in content
        assert old_delegated_text not in content


def test_docs_record_frontier_ready_queue_claim_pressure_profile_boundary() -> None:
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    research_index = _read("docs/external-project-research/README.md")
    solid_queue = _read("docs/external-project-research/solid-queue/README.md")
    pgmq = _read("docs/external-project-research/pgmq/README.md")
    graphile_worker = _read("docs/external-project-research/graphile-worker/README.md")

    shared_phrases = (
        "GET /api/frontier/ready-queue/claim-pressure-profile",
        "solid-queue-pgmq-inspired-frontier-ready-queue-claim-pressure-profile-v1",
        "single_row_dequeue_readiness",
        "solid-queue-pgmq-inspired-ready-queue-single-row-dequeue-readiness-v1",
        "claimability_counts",
        "reason_counts",
        "would_single_row_dequeue_stall_on_top_candidate",
        "bounded_scan_required_to_find_first_claimable",
        "read_only_pressure_profile",
        "not_row_lock",
        "not_queue_mutation",
        "not_single_sql_dequeue_update",
        "raw_urls_not_returned",
    )
    for content in (decisions, architecture, quickstart, schema, solid_queue):
        for phrase in shared_phrases:
            assert phrase in content

    assert "solid-queue/" in research_index
    assert "Database-backed Active Job backend" in solid_queue
    assert "FOR UPDATE SKIP LOCKED" in solid_queue
    assert "delayed jobs" in solid_queue
    assert "concurrency controls" in solid_queue
    assert "queue order priority" in solid_queue
    assert "claim-pressure-profile" in pgmq
    assert "claim-pressure-profile" in graphile_worker


def test_docs_record_frontier_ready_queue_worker_commit_profile_boundary() -> None:
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    research_index = _read("docs/external-project-research/README.md")
    sidekiq = _read("docs/external-project-research/sidekiq/README.md")

    shared_phrases = (
        "GET /api/frontier/ready-queue/worker-commit-profile",
        "sidekiq-temporal-inspired-frontier-worker-commit-profile-v1",
        "frontier_ready_queue_worker_commit_profile()",
        "frontier_ready_queue_and_frontier_attempts",
        "worker_claim_coverage",
        "result_commit_coverage",
        "idempotency_contract",
        "sidekiq_at_least_once_idempotent_jobs",
        "frontier_result_commit",
        "frontier_result_commits",
        "uq_frontier_result_commits_commit_key",
        "claim_marker_attempt_url",
        "worker_claim_source",
        "late_or_duplicate_worker_results_must_reuse_commit_key",
        "commit_key_digest_prefix",
        "bounded_claimed_ready_rows_only",
        "bounded_recent_terminal_attempts_only",
        "not_live_claim",
        "not_worker_tick",
        "not_claim_renewal",
        "not_result_commit_writer",
        "not_exactly_once_commit",
        "raw_urls_not_returned",
        "raw_worker_identity_not_returned",
        "payload_bytes_not_read",
    )
    for document in (architecture, decisions, quickstart, schema, sidekiq):
        for phrase in shared_phrases:
            assert phrase in document

    assert "sidekiq/" in research_index
    assert "at-least-once worker claim / idempotent result commit coverage profile" in research_index
    assert "idempotent and transactional" in sidekiq
    assert "Sidekiq" in sidekiq
    assert "test_frontier_ready_queue_worker_commit_profile_summarizes_worker_claim_and_commit_coverage" in decisions
    assert "test_frontier_ready_queue_worker_commit_profile_route_delegates_to_runner" in decisions


def test_docs_record_frontier_adaptive_refetch_status_profile_boundary() -> None:
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    research_index = _read("docs/external-project-research/README.md")
    apache_nutch = _read("docs/external-project-research/apache-nutch/README.md")
    apache_stormcrawler = _read("docs/external-project-research/apache-stormcrawler/README.md")

    shared_phrases = (
        "GET /api/frontier/adaptive-refetch-status-profile",
        "nutch-stormcrawler-inspired-frontier-adaptive-refetch-status-profile-v1",
        "frontier_adaptive_refetch_status_profile()",
        "topic_frontier_states_refetch_metadata",
        "nutch_adaptive_fetchschedule_and_stormcrawler_next_fetch_date",
        "topic_frontier_states.next_eligible_at",
        "topic_frontier_states.retry_after",
        "topic_frontier_states.revisit_after",
        "topic_frontier_states.last_content_signature",
        "due_now_count",
        "waiting_count",
        "stale_due_count",
        "overdue_bucket_counts",
        "future_wait_bucket_counts",
        "revisit_hint_counts",
        "adaptive_refetch_evidence",
        "read_only_profile",
        "bounded_recent_frontier_states_only",
        "not_full_due_window_scan",
        "not_adaptive_fetchschedule_runtime",
        "not_status_stream_runtime",
        "not_ready_queue_mutation",
        "not_http_validator",
        "not_content_change_detector",
        "not_frontier_claim",
        "not_worker_lease",
        "raw_urls_not_returned",
        "payload_bytes_not_read",
    )
    for content in (decisions, architecture, quickstart, schema, apache_nutch, apache_stormcrawler):
        for phrase in shared_phrases:
            assert phrase in content

    assert "apache-nutch/" in research_index
    assert "apache-stormcrawler/" in research_index
    assert "adaptive refetch status profile" in research_index
    assert "test_frontier_adaptive_refetch_status_profile_summarizes_bounded_due_state_without_urls" in decisions
    assert "test_frontier_adaptive_refetch_status_profile_route_delegates_to_runner" in decisions


def test_docs_record_frontier_ranking_feedback_readiness_profile_boundary() -> None:
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    research_index = _read("docs/external-project-research/README.md")
    metarank = _read("docs/external-project-research/metarank/README.md")

    core_docs = (architecture, quickstart)
    core_phrases = (
        "GET /api/topic-review/frontier-ranking-feedback-readiness-profile",
        "metarank-inspired-frontier-ranking-feedback-readiness-profile-v1",
        "frontier_ranking_feedback_readiness_profile()",
        "frontier_attempts_embedded_decision_audit_frontier_attempts_topic_labels_branch_yield_metrics",
        "ranking_event_count",
        "ranking_event_with_action_probability_count",
        "ranking_event_with_strategy_version_count",
        "selected_url_id_count",
        "terminal_attempt_count",
        "attempt_result_event_count",
        "topic_label_event_count",
        "branch_yield_metric_count",
        "decision_to_attempt_join_ready_count",
        "decision_to_label_join_ready_count",
        "reward_signal_event_count",
        "ready_for_offline_feedback_join",
        "needs_more_feedback_evidence",
        "action_probability_missing",
        "selected_url_id_missing",
        "reward_signal_missing",
        "ranking_event=frontier_attempts.result_json.frontier_decision_audit",
        "interaction_event=frontier_attempts + topic_page_labels",
        "reward_join_key=selected_url_id/url_id",
        "action_probability_required=true",
        "feature_events=compact_topic_feature_log",
        "bounded_readiness_profile_only",
        "not_runtime_ranker_training",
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
    )
    for content in core_docs:
        for phrase in core_phrases:
            assert phrase in content

    for phrase in (
        "GET /api/topic-review/frontier-ranking-feedback-readiness-profile",
        "metarank-inspired-frontier-ranking-feedback-readiness-profile-v1",
        "frontier_ranking_feedback_readiness_profile()",
        "frontier_attempts_embedded_decision_audit_frontier_attempts_topic_labels_branch_yield_metrics",
        "frontier_attempts.result_json.frontier_decision_audit",
        "topic_page_labels",
        "branch_yield_metrics",
        "ranking_event=frontier_attempts.result_json.frontier_decision_audit",
        "interaction_event=frontier_attempts + topic_page_labels",
        "reward_join_key=selected_url_id/url_id",
        "action_probability_required=true",
        "不新增表",
        "不新增 runtime ranker",
    ):
        assert phrase in schema

    for phrase in (
        "Metarank",
        "/feedback",
        "item、user、interaction 和 ranking event",
        "click-through",
        "frontier_ranking_feedback_readiness_profile()",
        "GET /api/topic-review/frontier-ranking-feedback-readiness-profile",
        "metarank-inspired-frontier-ranking-feedback-readiness-profile-v1",
        "ranking_event_count",
        "decision_to_attempt_join_ready_count",
        "decision_to_label_join_ready_count",
        "ready_for_offline_feedback_join",
        "needs_more_feedback_evidence",
        "action_probability_missing",
        "selected_url_id_missing",
        "reward_signal_missing",
        "not_runtime_ranker",
        "not_feedback_join_job",
        "not_model_training",
        "raw_urls_not_returned",
        "raw_branch_scope_keys_not_returned",
    ):
        assert phrase in metarank

    assert "metarank/" in research_index
    assert "frontier ranking feedback readiness / bounded event join profile" in research_index
    assert "GET /api/topic-review/frontier-ranking-feedback-readiness-profile" in decisions
    assert "metarank-inspired-frontier-ranking-feedback-readiness-profile-v1" in decisions
    assert "frontier_ranking_feedback_readiness_profile()" in decisions
    assert "test_frontier_ranking_feedback_readiness_profile_summarizes_event_join_readiness_without_raw_urls" in decisions
    assert "test_frontier_ranking_feedback_readiness_profile_rejects_invalid_limit" in decisions
    assert "test_topic_review_frontier_ranking_feedback_readiness_profile_endpoint_returns_profile" in decisions
    assert "test_topic_review_frontier_ranking_feedback_readiness_profile_endpoint_rejects_invalid_limit" in decisions


def test_docs_record_frontier_reward_join_profile_boundary() -> None:
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    research_index = _read("docs/external-project-research/README.md")
    feast = _read("docs/external-project-research/feast/README.md")

    core_docs = (architecture, quickstart)
    core_phrases = (
        "GET /api/topic-review/frontier-reward-join-profile",
        "feast-inspired-frontier-reward-join-profile-v1",
        "frontier_reward_join_profile()",
        "frontier_attempts_embedded_decision_audit_frontier_attempts_topic_labels_branch_yield_metrics",
        "reward_rows",
        "decision_id",
        "selected_url_id",
        "attempt_id",
        "topic_label_id",
        "behavior_policy_id",
        "action_probability_present",
        "topic label bucket",
        "capture success bucket",
        "saved-information bucket",
        "reward bucket",
        "join_status",
        "decision-to-attempt",
        "decision-to-label",
        "logged-feedback coverage",
        "reward bucket counts",
        "branch reward summary",
        "point_in_time_contract",
        "entity_key=selected_url_id",
        "event_time=frontier_attempts.started_at_or_created_at",
        "reward_observed_after_decision=true",
        "not_materialized_training_table",
        "not_point_in_time_correct_export_job",
        "not_counterfactual_policy_evaluation",
        "not_online_training_job",
        "not_automatic_strategy_activation",
        "raw_urls_not_returned",
        "raw_page_text_not_returned",
        "raw_branch_scope_keys_not_returned",
    )
    for content in core_docs:
        for phrase in core_phrases:
            assert phrase in content

    for phrase in (
        "GET /api/topic-review/frontier-reward-join-profile",
        "feast-inspired-frontier-reward-join-profile-v1",
        "frontier_reward_join_profile()",
        "frontier_attempts_embedded_decision_audit_frontier_attempts_topic_labels_branch_yield_metrics",
        "bounded recent embedded decision audit",
        "reward_rows",
        "point_in_time_contract",
        "entity_key=selected_url_id",
        "event_time=frontier_attempts.started_at_or_created_at",
        "reward_observed_after_decision=true",
        "不新增表",
        "不新增 materialized training table",
    ):
        assert phrase in schema

    for phrase in (
        "Feast",
        "point-in-time",
        "Feature retrieval",
        "GET /api/topic-review/frontier-reward-join-profile",
        "feast-inspired-frontier-reward-join-profile-v1",
        "frontier_reward_join_profile()",
        "feast-inspired-frontier-compact-reward-row-v1",
        "not_materialized_training_table",
        "not_point_in_time_correct_export_job",
        "raw_urls_not_returned",
        "raw_page_text_not_returned",
        "raw_branch_scope_keys_not_returned",
    ):
        assert phrase in feast

    assert "feast/" in research_index
    assert "frontier reward join profile / point-in-time correct export boundary" in research_index
    assert "GET /api/topic-review/frontier-reward-join-profile" in decisions
    assert "feast-inspired-frontier-reward-join-profile-v1" in decisions
    assert "frontier_reward_join_profile()" in decisions
    assert "test_frontier_reward_join_profile_returns_compact_reward_rows_without_raw_urls" in decisions
    assert "test_frontier_reward_join_profile_rejects_invalid_limit" in decisions
    assert "test_topic_review_frontier_reward_join_profile_endpoint_returns_profile" in decisions
    assert "test_topic_review_frontier_reward_join_profile_endpoint_rejects_invalid_limit" in decisions


def test_docs_record_frontier_candidate_action_profile_boundary() -> None:
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    open_bandit = _read("docs/external-project-research/open-bandit-pipeline/README.md")
    metarank = _read("docs/external-project-research/metarank/README.md")

    core_docs = (architecture, quickstart)
    core_phrases = (
        "GET /api/topic-review/frontier-candidate-action-profile",
        "open-bandit-metarank-inspired-frontier-candidate-action-profile-v1",
        "frontier_candidate_action_profile()",
        "frontier_attempts_result_json_frontier_decision_audit_candidate_snapshots_logged_feedback_metadata",
        "candidate_action_rows",
        "candidate_url_id",
        "candidate_frontier_id",
        "candidate_rank",
        "candidate_status",
        "candidate_set_hash_prefix",
        "candidate_action_profile_ready",
        "needs_more_candidate_action_evidence",
        "candidate_action_snapshot_missing",
        "logged_feedback_metadata_missing",
        "candidate_set_hash_missing",
        "not_materialized_candidate_action_table",
        "not_full_candidate_action_export_job",
        "raw_urls_not_returned",
        "raw_page_text_not_returned",
        "raw_branch_scope_keys_not_returned",
    )
    for content in core_docs:
        for phrase in core_phrases:
            assert phrase in content

    for phrase in (
        "GET /api/topic-review/frontier-candidate-action-profile",
        "open-bandit-metarank-inspired-frontier-candidate-action-profile-v1",
        "frontier_candidate_action_profile()",
        "frontier_attempts_result_json_frontier_decision_audit_candidate_snapshots_logged_feedback_metadata",
        "frontier_attempts.result_json.frontier_decision_audit.decision_json.candidate_snapshot.items",
        "candidate_action_rows",
        "join_key=decision_id_plus_candidate_url_id",
        "position_field=candidate_rank",
        "selected_action_field=selected",
        "不新增表",
        "不创建完整 candidate-action export",
    ):
        assert phrase in schema

    for phrase in (
        "frontier_candidate_action_profile()",
        "GET /api/topic-review/frontier-candidate-action-profile",
        "open-bandit-metarank-inspired-frontier-candidate-action-profile-v1",
        "candidate_action_rows",
        "not_materialized_candidate_action_table",
        "not_full_candidate_action_export_job",
        "raw_urls_not_returned",
    ):
        assert phrase in open_bandit
        assert phrase in metarank

    assert "GET /api/topic-review/frontier-candidate-action-profile" in decisions
    assert "open-bandit-metarank-inspired-frontier-candidate-action-profile-v1" in decisions
    assert "frontier_candidate_action_profile()" in decisions
    assert "test_frontier_candidate_action_profile_returns_compact_rows_without_raw_urls" in decisions
    assert "test_frontier_candidate_action_profile_rejects_invalid_limit" in decisions
    assert "test_topic_review_frontier_candidate_action_profile_endpoint_returns_profile" in decisions
    assert "test_topic_review_frontier_candidate_action_profile_endpoint_rejects_invalid_limit" in decisions


def test_docs_record_frontier_reward_training_export_readiness_profile_boundary() -> None:
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    research_index = _read("docs/external-project-research/README.md")
    feast = _read("docs/external-project-research/feast/README.md")
    open_bandit = _read("docs/external-project-research/open-bandit-pipeline/README.md")

    core_docs = (architecture, quickstart)
    core_phrases = (
        "GET /api/topic-review/frontier-reward-training-export-readiness-profile",
        "feast-open-bandit-inspired-frontier-reward-training-export-readiness-profile-v1",
        "frontier_reward_training_export_readiness_profile()",
        "frontier_reward_join_and_candidate_action_profiles",
        "training_row_profiles",
        "decision_id",
        "selected_url_id",
        "decision_day",
        "export_shard_id",
        "behavior_policy_id",
        "action_probability_present",
        "candidate_set_hash_prefix",
        "reward bucket",
        "training_export_readiness",
        "training_export_profile_ready",
        "needs_more_training_export_evidence",
        "logged-feedback coverage",
        "behavior-policy coverage",
        "candidate snapshot coverage",
        "selected candidate action coverage",
        "candidate-set hash coverage",
        "reward observed coverage",
        "event-time coverage",
        "reward_rows_missing",
        "logged_feedback_missing",
        "candidate_action_snapshot_missing",
        "candidate_set_hash_missing",
        "event_time_missing",
        "training_export_contract",
        "entity_key=selected_url_id",
        "event_time=frontier_attempts.started_at_or_created_at",
        "partition_key=decision_day_plus_selected_url_id_mod_4096",
        "point_in_time_correct_export_required_before_training=true",
        "not_materialized_training_table",
        "not_point_in_time_correct_export_job",
        "not_logged_bandit_export_job",
        "not_full_candidate_action_export_job",
        "not_counterfactual_policy_evaluation",
        "not_online_training_job",
        "raw_urls_not_returned",
        "raw_page_text_not_returned",
        "raw_branch_scope_keys_not_returned",
    )
    for content in core_docs:
        for phrase in core_phrases:
            assert phrase in content

    for phrase in (
        "GET /api/topic-review/frontier-reward-training-export-readiness-profile",
        "feast-open-bandit-inspired-frontier-reward-training-export-readiness-profile-v1",
        "frontier_reward_training_export_readiness_profile()",
        "frontier_reward_join_and_candidate_action_profiles",
        "training_row_profiles",
        "training_export_contract",
        "entity_key=selected_url_id",
        "event_time=frontier_attempts.started_at_or_created_at",
        "partition_key=decision_day_plus_selected_url_id_mod_4096",
        "point_in_time_correct_export_required_before_training=true",
        "不新增表",
        "不创建 materialized training table",
    ):
        assert phrase in schema

    for phrase in (
        "frontier_reward_training_export_readiness_profile()",
        "GET /api/topic-review/frontier-reward-training-export-readiness-profile",
        "feast-open-bandit-inspired-frontier-reward-training-export-readiness-profile-v1",
        "training_row_profiles",
        "not_materialized_training_table",
        "not_point_in_time_correct_export_job",
        "not_logged_bandit_export_job",
        "raw_urls_not_returned",
    ):
        assert phrase in feast
        assert phrase in open_bandit

    assert "frontier reward join profile / training export readiness / point-in-time correct export boundary" in research_index
    assert "GET /api/topic-review/frontier-reward-training-export-readiness-profile" in decisions
    assert "feast-open-bandit-inspired-frontier-reward-training-export-readiness-profile-v1" in decisions
    assert "frontier_reward_training_export_readiness_profile()" in decisions
    assert "test_frontier_reward_training_export_readiness_profile_returns_compact_rows_without_raw_urls" in decisions
    assert "test_frontier_reward_training_export_readiness_profile_rejects_invalid_limit" in decisions
    assert "test_topic_review_frontier_reward_training_export_readiness_profile_endpoint_returns_profile" in decisions
    assert "test_topic_review_frontier_reward_training_export_readiness_profile_endpoint_rejects_invalid_limit" in decisions


def test_docs_record_low_cardinality_health_operations_profile() -> None:
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    research_index = _read("docs/external-project-research/README.md")
    opentelemetry_prometheus = _read("docs/external-project-research/opentelemetry-prometheus/README.md")

    for content in (decisions, architecture, quickstart, opentelemetry_prometheus):
        assert "operations_profile.profile=opentelemetry-prometheus-inspired-api-health-operations-profile-v1" in content
        assert "low_cardinality_fields_only" in content
        assert "not_raw_error_text" in content
        assert "not_raw_advisory_lock_keys" in content
        assert "not_worker_identity" in content
        assert "not_raw_urls" in content
    assert "opentelemetry-prometheus/" in research_index
    assert "OpenTelemetry" in opentelemetry_prometheus
    assert "Prometheus" in opentelemetry_prometheus
    assert "task_status_counts" in opentelemetry_prometheus
    assert "error_type_counts" in opentelemetry_prometheus
    assert "test_health_includes_low_cardinality_operations_profile_without_raw_runtime_values" in decisions


def test_third_wave_external_project_notes_record_replayweb_lessons() -> None:
    index = _read("docs/external-project-research/README.md")
    content = _read("docs/external-project-research/replayweb-page/README.md")

    assert "replayweb-page/" in index
    for phrase in (
        "serverless browser replay",
        "service worker",
        "WACZ",
        "on-demand",
        "decide_replay_rewrite()",
        "content-type-aware replay dispatch",
        "GET /api/replay/{capture_kind}/{capture_id}/readiness-profile",
        "replayweb-pywb-inspired-uri-m-replay-readiness-profile-v1",
        "not_full_browser_replay",
        "artifact_paths_not_returned",
        "PendingNetworkResponse",
        "source_capture_kind/source_capture_id",
        "不设置 `used_at`",
    ):
        assert phrase in content


def test_docs_describe_artifact_storage_object_lock_readiness_profile_boundaries() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    research_index = _read("docs/external-project-research/README.md")
    object_lock_research = _read("docs/external-project-research/s3-object-lock/README.md")

    for document in (architecture, decisions, quickstart, schema):
        assert "GET /api/captures/artifact-storage-object-lock-readiness-profile" in document
        assert "s3-object-lock-inspired-artifact-retention-readiness-profile-v1" in document
        assert "artifact_storage_object_lock_readiness_profile()" in document
        assert "s3_object_lock_retention_legal_hold" in document
        assert "backend_retention_capabilities" in document
        assert "object_lock_supported" in document
        assert "retention_modes" in document
        assert "governance" in document
        assert "compliance" in document
        assert "legal_hold" in document
        assert "application_delete_gate_source" in document
        assert "artifact_storage_deletion_plan_and_approval_status" in document
        assert "minimum_age_seconds" in document
        assert "blocked_retention_keys" in document
        assert "content-addressed-artifact-deletion-approval-status-v1" in document
        assert "reference_coverage" in document
        assert "not_object_lock_configuration" in document
        assert "not_object_lock_verification" in document
        assert "not_legal_hold_writer" in document
        assert "not_retention_policy_enforcement" in document
        assert "not_delete_execution" in document
        assert "payload_bytes_not_read" in document
        assert "raw_urls_not_returned" in document
        assert "artifact_paths_not_returned" in document

    assert "s3-object-lock/" in research_index
    assert "S3 Object Lock" in object_lock_research
    assert "MinIO" in object_lock_research
    assert "WORM" in object_lock_research
    assert "retention period" in object_lock_research
    assert "legal hold" in object_lock_research
    assert "governance" in object_lock_research
    assert "compliance" in object_lock_research
    assert "not_storage_inventory_reader" in object_lock_research
    assert "test_artifact_storage_object_lock_readiness_profile_reports_backend_and_application_delete_gates" in decisions
    assert "test_artifact_storage_object_lock_readiness_profile_route_delegates_to_lifecycle_service" in decisions


def test_docs_describe_artifact_storage_object_lock_verification_profile_boundaries() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    research_index = _read("docs/external-project-research/README.md")
    object_lock_research = _read("docs/external-project-research/s3-object-lock/README.md")

    for document in (architecture, decisions, quickstart, schema):
        assert "GET /api/captures/artifact-storage-object-lock-verification-profile" in document
        assert "storage-audit --object-lock-verification-profile" in document
        assert "artifact_storage_object_lock_verification_profile()" in document
        assert "s3-object-lock-inspired-artifact-retention-verification-profile-v1" in document
        assert "object_lock_metadata()" in document
        assert "get_object_retention" in document
        assert "get_object_legal_hold" in document
        assert "checked_storage_key_count" in document
        assert "object_lock_covered_key_count" in document
        assert "object_lock_missing_key_count" in document
        assert "verification_status_counts" in document
        assert "retention_mode_counts" in document
        assert "legal_hold_status_counts" in document
        assert "storage_key_hash_prefix" in document
        assert "bounded_object_lock_verification" in document
        assert "current_version_only" in document
        assert "not_object_lock_configuration" in document
        assert "not_legal_hold_writer" in document
        assert "not_retention_policy_enforcement" in document
        assert "not_delete_execution" in document
        assert "payload_bytes_not_read" in document
        assert "raw_urls_not_returned" in document
        assert "artifact_paths_not_returned" in document

    assert "artifact-storage-object-lock-verification-profile" in research_index
    assert "artifact_storage_object_lock_verification_profile()" in object_lock_research
    assert "bounded_object_lock_verification" in object_lock_research
    assert "test_artifact_storage_object_lock_verification_profile_checks_bounded_object_metadata_without_paths" in decisions
    assert "test_artifact_storage_object_lock_verification_profile_route_delegates_to_lifecycle_service" in decisions


def test_docs_describe_ai_call_usage_observation_without_raw_prompts() -> None:
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")

    for document in (architecture, quickstart, schema):
        assert "openai-responses-ai-call-usage-v1" in document
        assert "usage" in document
        assert "raw prompt" in document
        assert "API key" in document

    assert "ai-provider-price-version-record" in architecture
    assert "ai-provider-price-table-profile" in architecture
    assert "不是分布式 LLM response cache" in architecture
    assert "operator-supplied 单价估算" in quickstart
    assert "不新增表" in schema
    assert "openai-responses-generated-ai-call-usage-scorecard-v1" in architecture
    assert "openai-responses-generated-ai-call-usage-scorecard-v1" in quickstart
    assert "openai-responses-generated-ai-call-usage-scorecard-v1" in schema
    assert "mlflow-evidently-inspired-generated-prompt-model-evaluation-scorecard-v1" in architecture
    assert "mlflow-evidently-inspired-generated-prompt-model-evaluation-scorecard-v1" in quickstart
    assert "mlflow-evidently-inspired-generated-prompt-model-evaluation-scorecard-v1" in schema
    assert "mlflow-evidently-inspired-generated-prompt-model-rollback-advisory-preview-v1" in architecture
    assert "mlflow-evidently-inspired-generated-prompt-model-rollback-advisory-preview-v1" in quickstart
    assert "mlflow-evidently-inspired-generated-prompt-model-rollback-advisory-preview-v1" in schema
    assert "GET /api/generated-scripts/ai-call-usage-scorecard" in quickstart
    assert "GET /api/generated-scripts/ai-call-usage-scorecard" in schema
    assert "GET /api/generated-scripts/prompt-model-evaluation-scorecard" in quickstart
    assert "GET /api/generated-scripts/prompt-model-evaluation-scorecard" in schema
    assert "GET /api/generated-scripts/prompt-model-rollback-advisory-preview" in quickstart
    assert "GET /api/generated-scripts/prompt-model-rollback-advisory-preview" in schema
    assert "POST /api/generated-scripts/prompt-model-rollout-decision-record" in quickstart
    assert "POST /api/generated-scripts/prompt-model-rollout-decision-record" in schema
    assert "GET /api/generated-scripts/prompt-model-rollout-decision-profile" in quickstart
    assert "GET /api/generated-scripts/prompt-model-rollout-decision-profile" in schema
    assert "POST /api/generated-scripts/prompt-model-offline-replay-work-items-enqueue" in quickstart
    assert "POST /api/generated-scripts/prompt-model-offline-replay-work-items-enqueue" in schema
    assert "POST /api/generated-scripts/prompt-model-offline-replay-work-items/{work_item_id}/process-claimed" in quickstart
    assert "POST /api/generated-scripts/prompt-model-offline-replay-work-items/{work_item_id}/process-claimed" in schema
    assert "POST /api/generated-scripts/prompt-model-offline-replay-worker-tick" in quickstart
    assert "POST /api/generated-scripts/prompt-model-offline-replay-worker-tick" in schema
    assert "generated-prompt-model-offline-replay-worker-daemon-run-v1" in quickstart
    assert "generated-prompt-model-offline-replay-worker-daemon-run-v1" in schema
    assert "GET /api/generated-scripts/prompt-model-offline-replay-work-item-profile" in quickstart
    assert "GET /api/generated-scripts/prompt-model-offline-replay-work-item-profile" in schema
    assert "top_token_call_profiles" in quickstart
    assert "top_token_calls_bounded" in schema
    assert "prompt_model_profiles" in quickstart
    assert "governance_readiness" in schema
    assert "advisory_items" in quickstart
    assert "read_only_rollback_advisory_preview" in schema
    assert "operator_supplied_price_estimate_only" in quickstart
    assert "not_authoritative_price_estimate" in quickstart
    assert "openai-responses-generated-ai-provider-price-table-profile-v1" in quickstart
    assert "generated_ai_provider_price_versions" in schema
    assert "price version record/profile 只返回 removed-ledger evidence" in schema
    assert "openai-responses-generated-ai-provider-billing-reconciliation-record-v1" in quickstart
    assert "generated_ai_provider_billing_reconciliations" in schema
    assert "billing reconciliation record 只返回 removed-ledger evidence" in schema
    assert "generated_ai_budget_approvals" in schema
    assert "budget approval record/profile 只返回 removed-ledger evidence" in schema
    assert "generated_prompt_model_rollout_decisions" in schema
    assert "generated_prompt_model_offline_replay_work_items" in schema
    assert "mlflow-evidently-inspired-generated-prompt-model-rollout-decision-profile-v1" in quickstart
    assert "mlflow-evidently-inspired-generated-prompt-model-rollout-decision-record-v1" in schema
    assert "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-profile-v1" in quickstart
    assert "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-enqueue-v1" in schema
    assert "openai-responses-generated-ai-budget-approval-record-v1" in schema
    assert "openai-responses-generated-ai-budget-approval-enforcement-v1" in schema
    assert "not_provider_invoice_line_item_ingest" in schema
    assert "not_budget_enforcement" in quickstart
    assert "single_process_response_cache_only" in quickstart
    assert "not_persistent_prompt_cache" in quickstart
    assert "webarchiver-ai-provider-response-cache-event-v1" in quickstart
    assert "openai-responses-generated-ai-call-response-cache-summary-v1" in quickstart
    assert "response_cache_observation_only" in quickstart
    assert "WEBARCHIVER_AI_RESPONSE_CACHE_BACKEND=local_json" in quickstart
    assert "WEBARCHIVER_AI_RESPONSE_CACHE_MAX_ENTRY_BYTES" in quickstart
    assert "ai-response-cache-maintenance" in quickstart
    assert "webarchiver-ai-provider-local-json-response-cache-maintenance-v1" in schema
    assert "POST /api/generated-scripts/ai-call-quota-ledger-record" in quickstart
    assert "openai-responses-generated-ai-call-quota-ledger-record-v1" in quickstart
    assert "generated_ai_call_quota_ledger" in quickstart
    assert "quota_ledger_write_skipped=true" in quickstart
    assert "webarchiver-ai-provider-circuit-breaker-policy-v1" in quickstart
    assert "openai-responses-generated-ai-budget-approval-profile-v1" in quickstart
    assert "openai-responses-generated-ai-budget-approval-enforcement-v1" in quickstart
    assert "WEBARCHIVER_AI_BUDGET_APPROVAL_ENFORCEMENT_ENABLED" in quickstart
    assert "not_bottom_level_provider_sdk_gate" in schema
    assert "provider_stage" in schema


def test_docs_describe_generated_learning_export_readiness_profile_boundaries() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    label_studio = _read("docs/external-project-research/label-studio/README.md")
    mlflow = _read("docs/external-project-research/mlflow-model-registry/README.md")

    shared_phrases = (
        "GET /api/generated-scripts/learning-export-readiness-profile",
        "label-studio-mlflow-delta-inspired-generated-learning-export-readiness-profile-v1",
        "export_ready_run_count",
        "export_readiness_counts",
        "evidence_coverage",
        "bounded_export_row_profiles",
        "generated-learning-export-row-v1",
        "not_runtime_export_job",
        "not_snapshot_writer",
        "not_training_job",
        "not_model_registry",
        "raw_script_source_not_returned",
        "raw_prompts_not_returned",
        "raw_completions_not_returned",
    )
    for document in (architecture, decisions, quickstart, schema, label_studio, mlflow):
        for phrase in shared_phrases:
            assert phrase in document

    manifest_phrases = (
        "GET /api/generated-scripts/learning-sample-manifest-profile",
        "label-studio-mlflow-delta-inspired-generated-learning-sample-manifest-profile-v1",
        "manifest_entries",
        "split_counts",
        "deterministic_sha256_mod_5_holdout",
        "not_training_sample_table",
        "not_holdout_dataset_store",
    )
    for document in (architecture, decisions, quickstart, schema):
        for phrase in manifest_phrases:
            assert phrase in document

    label_phrases = (
        "POST /api/generated-scripts/learning-sample-label-record",
        "GET /api/generated-scripts/learning-sample-label-profile",
        "GET /api/generated-scripts/learning-holdout-label-readiness-profile",
        "GET /api/generated-scripts/learning-label-studio-task-export-profile",
        "GET /api/generated-scripts/learning-holdout-dataset-package-profile",
        "label-studio-mlflow-delta-inspired-generated-learning-sample-label-record-v1",
        "label-studio-mlflow-delta-inspired-generated-learning-sample-label-profile-v1",
        "label-studio-mlflow-inspired-generated-learning-holdout-label-readiness-profile-v1",
        "label-studio-inspired-generated-learning-task-export-profile-v1",
        "label-studio-inspired-generated-learning-task-export-entry-v1",
        "mlflow-delta-inspired-generated-learning-holdout-dataset-package-profile-v1",
        "mlflow-delta-inspired-generated-learning-holdout-dataset-row-v1",
        "generated_learning_sample_labels",
        "reviewer_hash_prefix",
        "bounded_label_studio_task_export_profile",
        "compact_holdout_dataset_package_profile",
        "not_label_studio_api_sync",
        "not_raw_sample_warehouse",
        "not_label_studio_task_exporter",
    )
    for document in (architecture, decisions, quickstart, schema):
        for phrase in label_phrases:
            assert phrase in document

    assert "GeneratedScriptRunService.learning_export_readiness_profile()" in decisions
    assert "GeneratedScriptRunService.learning_sample_manifest_profile()" in decisions
    assert "GeneratedScriptRunService.record_learning_sample_label()" in decisions
    assert "GeneratedScriptRunService.learning_sample_label_profile()" in decisions
    assert "GeneratedScriptRunService.learning_holdout_label_readiness_profile()" in decisions
    assert "GeneratedScriptRunService.learning_label_studio_task_export_profile()" in decisions
    assert "GeneratedScriptRunService.learning_holdout_dataset_package_profile()" in decisions
    assert "test_generated_crawler_learning_export_readiness_profile_shapes_compact_rows_without_raw_payloads" in decisions
    assert "test_generated_crawler_learning_export_readiness_profile_route_uses_bounded_limit" in decisions
    assert "test_generated_crawler_learning_sample_manifest_profile_builds_deterministic_compact_entries" in decisions
    assert "test_generated_crawler_learning_sample_manifest_profile_route_uses_bounded_limit" in decisions
    assert "test_record_learning_sample_label_writes_compact_label_without_raw_values" in decisions
    assert "test_learning_sample_label_profile_summarizes_compact_labels" in decisions
    assert "test_learning_holdout_label_readiness_profile_joins_manifest_hashes_without_raw_samples" in decisions
    assert "test_learning_label_studio_task_export_profile_builds_compact_tasks_without_raw_samples" in decisions
    assert "test_learning_holdout_dataset_package_profile_builds_compact_rows_without_raw_samples" in decisions
    assert "test_generated_crawler_learning_sample_label_record_route_delegates_sanitized_payload" in decisions
    assert "test_generated_crawler_learning_sample_label_profile_route_delegates_filters" in decisions
    assert "test_generated_crawler_learning_holdout_label_readiness_profile_route_delegates_inputs" in decisions
    assert "test_generated_crawler_learning_label_studio_task_export_profile_route_delegates_filters" in decisions
    assert "test_generated_crawler_learning_holdout_dataset_package_profile_route_delegates_inputs" in decisions
    assert "estimated_learning_candidate_row_count" in quickstart
    assert "estimated_export_row_count" in quickstart
    assert "test_generated_crawler_learning_export_capacity_plan_sizes_compact_training_evidence" in decisions
    assert "test_generated_crawler_learning_export_capacity_plan_route_delegates_inputs" in decisions


def test_docs_record_frontier_checkpoint_recovery_readiness_profile_boundary() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    flink = _read("docs/external-project-research/apache-flink/README.md")
    delta = _read("docs/external-project-research/delta-lake-cdf/README.md")

    shared_phrases = (
        "GET /api/frontier/checkpoint-recovery-readiness-profile",
        "flink-delta-inspired-frontier-checkpoint-recovery-readiness-profile-v1",
        "frontier_ready_queue_and_frontier_attempts",
        "recovery_readiness.status",
        "checkpoint_recovery_contract.reference_model=flink_checkpoint_plus_delta_change_feed_replay_tail",
        "bounded_hot_state_rows_only",
        "bounded_recent_attempts_only",
        "not_runtime_checkpoint",
        "not_checkpoint_writer",
        "not_recovery_executor",
        "not_point_in_time_correct_replay",
        "not_worker_lease",
        "not_exactly_once_guarantee",
        "not_failure_detector",
        "raw_urls_not_returned",
        "raw_error_text_not_returned",
        "raw_worker_identity_not_returned",
    )
    for document in (architecture, decisions, quickstart, schema, flink, delta):
        for phrase in shared_phrases:
            assert phrase in document

    assert "FrontierRunner.frontier_checkpoint_recovery_readiness_profile()" in decisions
    assert "test_frontier_checkpoint_recovery_readiness_profile_summarizes_hot_state_and_replay_tail" in decisions
    assert "test_frontier_checkpoint_recovery_readiness_profile_route_delegates_to_runner" in decisions


def test_docs_describe_generated_learning_snapshot_manifest_ledger_boundaries() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")

    shared_phrases = (
        "generated_learning_snapshot_manifests",
        "POST /api/generated-scripts/learning-snapshot-manifest-record",
        "GET /api/generated-scripts/learning-snapshot-manifest-profile",
        "delta-openlineage-inspired-generated-learning-snapshot-manifest-record-v1",
        "delta-openlineage-inspired-generated-learning-snapshot-manifest-profile-v1",
        "source_run_watermark",
        "source_label_watermark",
        "labeled_holdout_row_count",
        "manifest_digest_prefix",
        "not_runtime_export_job",
        "not_raw_sample_warehouse",
        "not_delta_table",
        "not_lineage_server",
        "not_training_job",
        "not_model_registry",
    )
    for document in (architecture, decisions, quickstart, schema):
        for phrase in shared_phrases:
            assert phrase in document

    assert "0082" in schema
    assert "test_record_learning_snapshot_manifest_writes_compact_manifest_without_raw_values" in decisions
    assert "test_generated_learning_snapshot_manifests_table_exposes_compact_columns" in decisions


def test_docs_describe_generated_learning_snapshot_export_work_item_boundaries() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")

    shared_phrases = (
        "generated_learning_snapshot_export_work_items",
        "POST /api/generated-scripts/learning-snapshot-export-work-items-enqueue",
        "GET /api/generated-scripts/learning-snapshot-export-work-item-profile",
        "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-enqueue-v1",
        "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-profile-v1",
        "manifest_run_key_hash_prefix",
        "manifest_digest_prefix",
        "source_run_watermark",
        "source_label_watermark",
        "labeled_holdout_row_count",
        "not_snapshot_writer",
        "not_delta_table",
        "not_lineage_server",
        "not_raw_sample_warehouse",
        "not_training_job",
        "not_model_registry",
    )
    for document in (architecture, decisions, quickstart, schema):
        for phrase in shared_phrases:
            assert phrase in document

    assert "0083" in schema
    assert "test_enqueue_learning_snapshot_export_work_items_from_manifest_ledger_without_raw_values" in decisions
    assert "test_generated_learning_snapshot_export_work_items_table_exposes_compact_columns" in decisions


def test_docs_describe_generated_learning_snapshot_export_work_item_lifecycle_boundaries() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")

    shared_phrases = (
        "POST /api/generated-scripts/learning-snapshot-export-work-item-claim-next",
        "POST /api/generated-scripts/learning-snapshot-export-work-items/{work_item_id}/heartbeat",
        "POST /api/generated-scripts/learning-snapshot-export-work-items/{work_item_id}/complete",
        "POST /api/generated-scripts/learning-snapshot-export-work-item-reclaim-expired",
        "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-claim-next-v1",
        "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-heartbeat-v1",
        "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-completion-v1",
        "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-expired-claim-reclaim-v1",
        "claim_token_hash_prefix",
        "last_heartbeat_at",
        "attempt_count",
        "not_snapshot_writer",
        "not_delta_table",
        "not_lineage_server",
        "not_raw_sample_warehouse",
        "not_training_job",
        "not_model_registry",
    )
    for document in (architecture, decisions, quickstart, schema):
        for phrase in shared_phrases:
            assert phrase in document

    assert "0084" in schema
    assert "test_learning_snapshot_export_work_item_claim_heartbeat_and_complete_are_token_checked" in decisions
    assert "test_generated_learning_snapshot_export_claims_migration_metadata" in decisions


def test_docs_describe_generated_learning_snapshot_export_result_boundaries() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")

    shared_phrases = (
        "generated_learning_snapshot_export_results",
        "POST /api/generated-scripts/learning-snapshot-export-work-items/{work_item_id}/process-claimed",
        "POST /api/generated-scripts/learning-snapshot-export-worker-tick",
        "webarchiver generated-learning-snapshot-export-worker-daemon",
        "generated-learning-snapshot-export-worker",
        "GET /api/generated-scripts/learning-snapshot-export-result-profile",
        "GET /api/generated-scripts/learning-snapshot-export-artifact-fixity-profile",
        "POST /api/generated-scripts/learning-snapshot-export-artifact-fixity-records",
        "delta-openlineage-inspired-generated-learning-snapshot-export-work-item-process-claimed-v1",
        "delta-openlineage-inspired-generated-learning-snapshot-compact-artifact-v1",
        "delta-openlineage-inspired-generated-learning-snapshot-compact-artifact-write-v1",
        "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-worker-tick-v1",
        "generated-learning-snapshot-export-worker-daemon-run-v1",
        "delta-openlineage-inspired-generated-learning-snapshot-export-result-record-v1",
        "delta-openlineage-inspired-generated-learning-snapshot-export-result-profile-v1",
        "delta-openlineage-inspired-generated-learning-snapshot-export-artifact-fixity-profile-v1",
        "delta-openlineage-inspired-generated-learning-snapshot-export-artifact-fixity-row-v1",
        "delta-openlineage-inspired-generated-learning-snapshot-export-artifact-fixity-record-batch-v1",
        "delta-openlineage-inspired-generated-learning-snapshot-export-artifact-fixity-record-v1",
        "artifact_storage_key",
        "artifact_digest_prefix",
        "artifact_storage_key_hash_prefix",
        "artifact_size_bytes",
        "manifest_digest_prefix",
        "worker hash prefix",
        "claim token hash prefix",
        "single_synchronous_worker_tick",
        "single_process_generated_learning_snapshot_export_worker_daemon",
        "claim_token_not_returned",
        "not_worker_daemon",
        "compact_snapshot_artifact_writer_only",
        "bounded_learning_snapshot_export_artifact_fixity_profile",
        "bounded_learning_snapshot_export_artifact_fixity_record",
        "compact_json_artifact_verification",
        "raw_storage_key_not_returned",
        "not_raw_sample_snapshot_writer",
        "not_delta_table",
        "not_lineage_server",
        "not_raw_sample_warehouse",
        "not_training_job",
        "not_model_registry",
    )
    for document in (architecture, decisions, quickstart, schema):
        for phrase in shared_phrases:
            assert phrase in document

    assert "0085" in schema
    assert "0086" in schema
    assert "test_process_claimed_learning_snapshot_export_work_item_records_result_and_completes" in decisions
    assert "test_learning_snapshot_export_worker_tick_claims_processes_and_hides_raw_claim_token" in decisions
    assert "test_run_generated_learning_snapshot_export_worker_daemon_ticks_without_claim_token" in decisions
    assert "test_learning_snapshot_export_artifact_fixity_profile_verifies_compact_artifacts_without_raw_keys" in decisions
    assert "test_record_learning_snapshot_export_artifact_fixity_persists_summary_without_raw_keys" in decisions
    assert "test_generated_crawler_learning_snapshot_export_artifact_fixity_profile_route_delegates_filters" in decisions
    assert "test_generated_crawler_learning_snapshot_export_artifact_fixity_record_route_delegates_payload" in decisions
    assert "test_generated_learning_snapshot_export_results_table_exposes_compact_columns" in decisions


def test_docs_describe_generated_content_near_duplicate_signature_profile_boundaries() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    datasketch = _read("docs/external-project-research/datasketch/README.md")

    shared_phrases = (
        "GET /api/generated-scripts/content-near-duplicate-signature-profile",
        "datasketch-inspired-generated-content-near-duplicate-signature-profile-v1",
        "generated_script_runs.saved_information_summary_near_duplicate_evidence",
        "signature_ready_run_count",
        "signature_readiness_counts",
        "signature pressure score",
        "datasketch_minhash_lsh_saved_useful_text_signatures",
        "not_runtime_minhash_index",
        "not_runtime_lsh_query",
        "not_storage_skip_decision",
        "not_payload_delete_decision",
        "raw_urls_not_returned",
        "raw_text_not_returned",
        "raw_field_values_not_returned",
        "raw_script_source_not_returned",
    )
    for document in (architecture, decisions, quickstart, schema, datasketch):
        for phrase in shared_phrases:
            assert phrase in document

    assert "GeneratedScriptRunService.content_near_duplicate_signature_profile()" in decisions
    assert "test_generated_crawler_content_near_duplicate_signature_profile_reports_readiness_without_raw_text" in decisions
    assert "test_generated_crawler_content_near_duplicate_signature_profile_route_uses_bounded_limit" in decisions


def test_docs_describe_generated_content_near_duplicate_index_feed_readiness_profile_boundaries() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    datasketch = _read("docs/external-project-research/datasketch/README.md")
    text_dedup = _read("docs/external-project-research/text-dedup/README.md")
    datatrove = _read("docs/external-project-research/datatrove/README.md")

    shared_phrases = (
        "GET /api/generated-scripts/content-near-duplicate-index-feed-readiness-profile",
        "datatrove-text-dedup-inspired-generated-content-near-duplicate-index-feed-readiness-profile-v1",
        "GeneratedScriptRunService.content_near_duplicate_index_feed_readiness_profile()",
        "generated_script_runs.saved_information_summary_for_near_duplicate_index_feed",
        "index_feed_ready_run_count",
        "signature_row_candidate_count",
        "lsh_bucket_entry_candidate_count",
        "manual_review_candidate_count",
        "index_feed_readiness",
        "feed_row_profiles",
        "script_id_mod_1024_plus_recent_signature_window",
        "datasketch-inspired-generated-content-near-duplicate-signature-profile-v1",
        "datasketch-text-dedup-inspired-generated-content-near-duplicate-index-plan-v1",
        "not_index_writer",
        "not_runtime_minhash_index",
        "not_runtime_lsh_query",
        "not_storage_skip_decision",
        "not_payload_delete_decision",
        "not_training_job",
        "not_repair_job_creation",
        "not_crawler_execution",
        "not_auto_script_promotion",
        "raw_urls_not_returned",
        "raw_text_not_returned",
        "raw_field_values_not_returned",
        "raw_script_source_not_returned",
        "raw_prompts_not_returned",
        "raw_completions_not_returned",
    )
    for document in (architecture, decisions, quickstart, schema, datasketch):
        for phrase in shared_phrases:
            assert phrase in document

    assert "content-near-duplicate-index-feed-readiness-profile" in text_dedup
    assert "datatrove-text-dedup-inspired-generated-content-near-duplicate-index-feed-readiness-profile-v1" in datatrove
    assert "test_generated_crawler_content_near_duplicate_index_feed_readiness_profile_bridges_signature_evidence_without_raw_text" in decisions
    assert "test_generated_crawler_content_near_duplicate_index_feed_readiness_profile_route_uses_bounded_limit" in decisions


def test_docs_describe_generated_crawler_usefulness_pressure_profile_boundaries() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    research_index = _read("docs/external-project-research/README.md")
    langextract = _read("docs/external-project-research/langextract/README.md")

    shared_phrases = (
        "GET /api/generated-scripts/usefulness-pressure-profile",
        "langextract-unstructured-inspired-generated-usefulness-pressure-profile-v1",
        "generated_script_runs.saved_information_summary_and_validation_evidence",
        "pressure_signal_counts",
        "recommended_action_counts",
        "bounded_run_profiles",
        "field_grounding_gap",
        "template_noise_pressure",
        "saved_information_gap",
        "near_duplicate_pressure",
        "low_useful_text_diversity",
        "add_or_repair_field_grounding",
        "tighten_save_policy_template_noise",
        "langextract_source_grounded_extractions",
        "not_raw_text_store",
        "not_source_span_store",
        "not_storage_skip_decision",
        "not_training_job",
        "not_auto_script_promotion",
        "raw_urls_not_returned",
        "raw_field_values_not_returned",
        "raw_script_source_not_returned",
    )
    for document in (architecture, decisions, quickstart, schema, langextract):
        for phrase in shared_phrases:
            assert phrase in document

    assert "langextract/" in research_index
    assert "source-grounded structured extraction" in decisions
    assert "source grounding" in langextract
    assert "example/schema guided" in decisions
    assert "test_generated_crawler_usefulness_pressure_profile_ranks_compact_repair_signals" in decisions
    assert "test_generated_crawler_usefulness_pressure_profile_route_uses_bounded_limit" in decisions


def test_docs_describe_psl_apex_backfill_migration() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    tldextract = _read("docs/external-project-research/tldextract/README.md")

    for document in (architecture, decisions, schema):
        assert "0039_backfill_psl_apex_domains" in document
        assert "PSL" in document
        assert "full_domains" in document
        assert "frontier_ready_queue" in document

    for document in (architecture, decisions, quickstart, schema, tldextract):
        assert "public_suffix_identity_profile()" in document
        assert "GET /api/domains/public-suffix/identity-profile" in document
        assert "tldextract-inspired-public-suffix-identity-profile-v1" in document
        assert "include_psl_private_domains" in document
        assert "suffix_list_source" in document
        assert "offline_mode" in document
        assert "WEBARCHIVER_PUBLIC_SUFFIX_LIST_PATH" in document
        assert "configured_snapshot_path_present" in document
        assert "configured_snapshot_available" in document
        assert "configured_snapshot_digest_prefix" in document
        assert "apex_storage_contract=apex_domains.apex_hostname=eTLD_plus_one_or_private_suffix_owner" in document
        assert "full_domain_storage_contract=full_domains.subdomain=labels_above_apex_or_null" in document
        assert "not_psl_update_checker" in document
        assert "not_domain_backfill_migration" in document
        assert "not_runtime_budget_mutation" in document
        assert "raw_urls_not_returned" in document

    assert "forum.example.co.uk" in schema
    assert "bar.github.io" in schema
    assert "host_budget_states" in schema
    assert "domain_route_packages" in schema
    assert "host_budget_contract=host_budget_and_frontier_grouping_use_apex_domain" in decisions
    assert "suffix_list_source=configured_local_snapshot" in decisions
    assert "not_psl_snapshot_pin" in decisions
    assert "test_public_suffix_identity_profile_exposes_private_suffix_contract_without_raw_urls" in decisions
    assert "test_public_suffix_identity_uses_configured_local_snapshot" in decisions
    assert "test_public_suffix_identity_profile_route_delegates_to_identity_helper" in decisions
    assert "test_psl_apex_backfill_migration_metadata_and_mapping" in decisions
    assert "test_psl_apex_backfill_migration_merges_full_domain_references" in decisions
    assert "test_alembic_revision_graph_loads_psl_apex_backfill_head" in decisions
    assert "PSL apex backfill migration（主线 2" not in decisions


def test_docs_describe_wacz_integrity_profile() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    py_wacz = _read("docs/external-project-research/py-wacz/README.md")

    for document in (architecture, quickstart, schema, decisions, py_wacz):
        assert "GET /api/captures/{capture_kind}/{capture_id}/wacz-integrity-profile" in document
        assert "py-wacz-inspired-wacz-integrity-profile-v1" in document
        assert "datapackage_resource_hash_checked_count" in document
        assert "not_full_wacz_schema_validation" in document

    assert "capture_wacz_integrity_profile()" in py_wacz


def test_architecture_docs_describe_frontier_canonical_duplicate_evidence() -> None:
    architecture = _read("docs/architecture.md")

    assert "duplicate-canonical-url" in architecture
    assert "canonical_key" in architecture
    assert "duplicate_of_frontier_id" in architecture


def test_open_questions_tracks_remaining_structure_decisions() -> None:
    open_questions = _read("docs/open-questions.md")

    assert "script_routes" in open_questions
    assert "ORM" in open_questions
    assert "bootstrap" in open_questions
