from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_operator_quickstart_doc_exists() -> None:
    assert (ROOT / "docs/operator-quickstart.md").exists()


def test_operator_quickstart_documents_generated_payload_extraction_worker_leases() -> None:
    quickstart = (ROOT / "docs/operator-quickstart.md").read_text(encoding="utf-8")

    assert "generated-site-crawler-frontier-payload-extraction-writer-daemon-run-v1" in quickstart
    assert "--worker-group" in quickstart
    assert "--worker-lease-duration-seconds" in quickstart
    assert "--worker-heartbeat-interval-seconds" in quickstart
    assert "--disable-worker-lease" in quickstart
    assert "worker_lease_acquire_count_total" in quickstart
    assert "worker_lease_renewal_count_total" in quickstart
    assert "worker_lease_release_count_total" in quickstart
    assert "worker_lease_does_not_replace_work_item_claim" in quickstart
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE" in quickstart
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_BATCH_SIZE" in quickstart
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS" in quickstart
    assert "background_maintenance.generated_payload_worker_lease_expire_stale" in quickstart
    assert "background_maintenance.generated_payload_work_item_reclaim" in quickstart
    assert "background-maintenance:generated-payload-worker-lease-expire-stale" in quickstart
    assert "background-maintenance:generated-payload-work-item-reclaim" in quickstart
    assert "generated-site-crawler-payload-extraction-worker-lease-acquire" in quickstart
    assert "generated-site-crawler-payload-extraction-worker-lease-renew" in quickstart
    assert "generated-site-crawler-payload-extraction-worker-lease-release" in quickstart
    assert "generated-site-crawler-payload-extraction-worker-lease-expire-stale" in quickstart
    assert "generated-site-crawler-payload-extraction-worker-lease-liveness-profile" in quickstart
    assert "generated-site-crawler-payload-extraction-worker-fleet-profile" in quickstart
    assert "POST /api/generated-scripts/site-crawlers/payload-extraction-worker-lease-acquire" in quickstart
    assert "POST /api/generated-scripts/site-crawlers/payload-extraction-worker-lease-renew" in quickstart
    assert "POST /api/generated-scripts/site-crawlers/payload-extraction-worker-lease-release" in quickstart
    assert "POST /api/generated-scripts/site-crawlers/payload-extraction-worker-lease-expire-stale" in quickstart
    assert "GET /api/generated-scripts/site-crawlers/payload-extraction-worker-lease-liveness-profile" in quickstart
    assert "GET /api/generated-scripts/site-crawlers/payload-extraction-worker-fleet-profile" in quickstart
    assert "generated-site-crawler-payload-extraction-worker-lease-acquire-v1" in quickstart
    assert "generated-site-crawler-payload-extraction-worker-lease-renewal-v1" in quickstart
    assert "generated-site-crawler-payload-extraction-worker-lease-release-v1" in quickstart
    assert "generated-site-crawler-payload-extraction-worker-lease-expire-stale-v1" in quickstart
    assert "generated-site-crawler-payload-extraction-worker-lease-liveness-profile-v1" in quickstart
    assert "generated-site-crawler-payload-extraction-worker-fleet-profile-v1" in quickstart
    assert "scaling_recommendation" in quickstart


def test_operator_quickstart_mentions_topic_review_pause_ban_and_label_export() -> None:
    quickstart = (ROOT / "docs/operator-quickstart.md").read_text(encoding="utf-8")

    assert "POST /api/domains/{apex_domain_id}/status" in quickstart
    assert "POST /api/topic-review/labels" in quickstart
    assert "POST /api/topic-review/training-examples/export" in quickstart
    assert "POST /api/topic-review/learning-runs" in quickstart
    assert "GET /api/topic-review/learning-runs" in quickstart
    assert "GET /api/topic-review/scorer-versions" in quickstart
    assert "GET /api/topic-review/scorer-maintenance-profile" in quickstart
    assert "GET /api/topic-review/scorer-promotion-risk-profile" in quickstart
    assert "POST /api/topic-review/scorer-versions/{scorer_version_id}/activate" in quickstart
    assert "GET /api/topic-review/branch-yield-metrics" in quickstart
    assert "POST /api/topic-review/branch-yield-metrics/recompute" in quickstart
    assert "auto_activate` 必须是真布尔值" in quickstart
    assert "evidently-river-inspired-topic-scorer-maintenance-profile-v1" in quickstart
    assert "create_learning_run_manual_review" in quickstart
    assert "does_not_create_learning_run" in quickstart
    assert "topic_scorer_versions" in quickstart
    assert "branch_yield_metrics" in quickstart
    assert "未传 `base_scorer_version` 时使用 active topic scorer version" in quickstart
    assert "没有 active row 时回退 `topic-link-rule-v1`" in quickstart
    assert "host 和 path signature branch yield" in quickstart
    assert "host pacing 仍只同步 host 级 branch yield" in quickstart


def test_operator_quickstart_documents_real_entrypoints_and_trial_role_setup() -> None:
    quickstart = (ROOT / "docs/operator-quickstart.md").read_text(encoding="utf-8")

    assert "python3 -m webarchiver.main serve" in quickstart
    assert "python3 -m webarchiver.main print-config" in quickstart
    assert "[REDACTED]" in quickstart
    assert "python3 -m webarchiver.main ai-provider-status" in quickstart
    assert "python3 -m webarchiver.main ai-provider-smoke" in quickstart
    assert "python3 -m webarchiver.main readiness-snapshot" in quickstart
    assert "readiness-snapshot` 失败" in quickstart
    assert "结构化 JSON 错误" in quickstart
    assert "退出码 1" in quickstart
    assert "python3 -m webarchiver.main bootstrap" in quickstart
    assert "python3 -m webarchiver.main storage-audit" in quickstart
    assert "python3 -m webarchiver.main storage-audit --reference-profile --limit 50" in quickstart
    assert "python3 -m webarchiver.main storage-audit --deletion-plan --prefix get-artifacts/ --limit 50" in quickstart
    assert "python3 -m webarchiver.main storage-audit --deletion-plan --page --prefix get-artifacts/ --limit 1000" in quickstart
    assert "python3 -m webarchiver.main storage-audit --approve-plan deletion-plan.json --approved-by alice" in quickstart
    assert "python3 -m webarchiver.main storage-audit --delete --approved-plan-page page-deletion-plan.json" in quickstart
    assert "--min-age-seconds 86400" in quickstart
    assert "GET /api/captures/artifact-storage-deletion-plan?prefix=get-artifacts/&limit=50&min_age_seconds=86400" in quickstart
    assert "GET /api/captures/artifact-storage-deletion-plan?prefix=get-artifacts/&limit=1000&paged=true&cursor=<next_cursor>" in quickstart
    assert "GET /api/generated-scripts/ai-call-usage-scorecard?limit=20" in quickstart
    assert "POST /api/captures/artifact-storage-deletion-approval" in quickstart
    assert "blocked_retention_keys" in quickstart
    assert "plan_id" in quickstart
    assert "plan_digest" in quickstart
    assert "plan_fingerprint" in quickstart
    assert "artifact_storage_deletion_approvals" in quickstart
    assert "不保存完整 candidate key 列表" in quickstart
    assert "content-addressed-artifact-reference-profile-v1" in quickstart
    assert "content-addressed-artifact-deletion-plan-v1" in quickstart
    assert "content-addressed-artifact-deletion-plan-page-v1" in quickstart
    assert "storage-audit --delete --approved-plan-page" in quickstart
    assert "content-addressed-artifact-deletion-approval-v1" in quickstart
    assert "不能和 `--delete` 同时使用" in quickstart
    assert "python3 -m webarchiver.main search-reindex" in quickstart
    assert "docker compose --profile search-indexer up --build app search-indexer" in quickstart
    assert "python3 -m webarchiver.main search-indexer-daemon --worker-id search-worker-a --max-ticks 1" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEXER_WORKER_ID" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEXER_BATCH_SIZE" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEXER_TICK_INTERVAL_SECONDS" in quickstart
    assert "search-indexer-daemon-run-v1" in quickstart
    assert "single_process_search_indexer_daemon" in quickstart
    assert "bounded_recent_capture_reindex" in quickstart
    assert "优先补未进入 `capture_search_documents`" in quickstart
    assert "优先补未索引 capture" in quickstart
    assert "python3 -m webarchiver.main search-index-enqueue --capture-kind get --capture-id 7 --source capture_committed" in quickstart
    assert "python3 -m webarchiver.main search-index-work-item --worker-id search-index-worker-a" in quickstart
    assert (
        "python3 -m webarchiver.main search-index-work-item-claim-next "
        "--worker-id search-index-worker-a --visibility-timeout-seconds 300"
    ) in quickstart
    assert (
        "python3 -m webarchiver.main search-index-work-item-heartbeat "
        "--work-item-id 5 --worker-id search-index-worker-a --claim-token <claim-token> --worker-stage reading_payload"
    ) in quickstart
    assert (
        "python3 -m webarchiver.main search-index-work-item-renew "
        "--work-item-id 5 --worker-id search-index-worker-a --claim-token <claim-token>"
    ) in quickstart
    assert (
        "python3 -m webarchiver.main search-index-work-item-process-claimed "
        "--work-item-id 5 --worker-id search-index-worker-a --claim-token <claim-token>"
    ) in quickstart
    assert "python3 -m webarchiver.main search-index-work-queue-lag-profile --limit 100" in quickstart
    assert "GET /api/search/work-queue-lag-profile" in quickstart
    assert "python3 -m webarchiver.main search-index-work-queue-alert-profile --limit 100" in quickstart
    assert "GET /api/search/work-queue-alert-profile" in quickstart
    assert (
        "python3 -m webarchiver.main search-index-work-item-slo-profile "
        "--limit 100 --heartbeat-stale-after-seconds 120"
    ) in quickstart
    assert "python3 -m webarchiver.main search-index-coverage-repair-enqueue-sweep --limit 100" in quickstart
    assert "POST /api/search/coverage-repair-enqueue-sweep" in quickstart
    assert "python3 -m webarchiver.main search-index-work-item-reclaim --limit 100" in quickstart
    assert "POST /api/search/work-item-reclaim" in quickstart
    assert (
        "python3 -m webarchiver.main search-index-work-item-daemon "
        "--worker-id search-index-worker-a --max-work-items-per-tick 10 --max-ticks 1"
    ) in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_MAX_WORK_ITEMS_PER_TICK" in quickstart
    assert "docker compose --profile search-index-work-item up --build app search-index-work-item" in quickstart
    assert "search-index-work-queue-enqueue-v1" in quickstart
    assert "search-index-work-item-claim-next-v1" in quickstart
    assert "search-index-work-item-consumer-run-v1" in quickstart
    assert "search-index-work-item-heartbeat-v1" in quickstart
    assert "search-index-work-item-claim-renewal-v1" in quickstart
    assert "search-index-work-item-process-claimed-v1" in quickstart
    assert "POST /api/search/work-item-claim-next" in quickstart
    assert "POST /api/search/work-item-heartbeat" in quickstart
    assert "POST /api/search/work-item-renew" in quickstart
    assert "POST /api/search/work-item-process-claimed" in quickstart
    assert "GET /api/search/work-item-slo-profile" in quickstart
    assert "GET /api/search/work-item-prometheus-metrics" in quickstart
    assert "GET /api/search/work-item-prometheus-alert-rules" in quickstart
    assert "GET /api/search/work-item-worker-fleet-profile" in quickstart
    assert "GET /api/search/work-item-runbook-profile" in quickstart
    assert "search-index-work-item-daemon-run-v1" in quickstart
    assert "search-index-work-queue-lag-profile-v1" in quickstart
    assert "search-index-work-queue-alert-profile-v1" in quickstart
    assert "search-index-work-item-worker-fleet-profile" in quickstart
    assert "search-index-work-item-worker-fleet-profile-v1" in quickstart
    assert "search-index-work-item-worker-fleet-recommendation-record" in quickstart
    assert "POST /api/search/work-item-worker-fleet-recommendation-record" in quickstart
    assert "search-index-work-item-worker-fleet-recommendation-record-v1" in quickstart
    assert "record_search_index_work_item_worker_fleet_recommendation()" in quickstart
    assert "search-index-worker-fleet-recommendation-profile" in quickstart
    assert "GET /api/search/work-item-worker-fleet-recommendation-profile" in quickstart
    assert "search-index-worker-fleet-recommendation-ledger-profile-v1" in quickstart
    assert "search_index_worker_fleet_recommendations" in quickstart
    assert "search-index-worker-fleet-recommendation-compact-v1" in quickstart
    assert "search-index-worker-fleet-target-record" in quickstart
    assert "POST /api/search/worker-fleet-target-record" in quickstart
    assert "search-index-worker-fleet-target-record-v1" in quickstart
    assert "record_search_index_worker_fleet_target()" in quickstart
    assert "search-index-worker-fleet-target-profile" in quickstart
    assert "GET /api/search/worker-fleet-target-profile" in quickstart
    assert "search-index-worker-fleet-target-profile-v1" in quickstart
    assert "search_index_worker_fleet_target_profile()" in quickstart
    assert "search-index-worker-fleet-target-compact-v1" in quickstart
    assert "search_index_worker_fleet_targets" in quickstart
    assert "search-index-worker-fleet-target-claim-next" in quickstart
    assert "POST /api/search/worker-fleet-target-claim-next" in quickstart
    assert "search-index-worker-fleet-target-claim-next-v1" in quickstart
    assert "claim_next_search_index_worker_fleet_target()" in quickstart
    assert "search-index-worker-fleet-target-complete" in quickstart
    assert "POST /api/search/worker-fleet-target-complete" in quickstart
    assert "search-index-worker-fleet-target-completion-v1" in quickstart
    assert "complete_search_index_worker_fleet_target()" in quickstart
    assert "search-index-worker-lease-acquire" in quickstart
    assert "search-index-worker-lease-renew" in quickstart
    assert "search-index-worker-lease-release" in quickstart
    assert "search-index-worker-lease-expire-stale" in quickstart
    assert "search-index-worker-lease-liveness-profile" in quickstart
    assert "POST /api/search/worker-lease-acquire" in quickstart
    assert "POST /api/search/worker-lease-renew" in quickstart
    assert "POST /api/search/worker-lease-release" in quickstart
    assert "POST /api/search/worker-lease-expire-stale" in quickstart
    assert "GET /api/search/worker-lease-liveness-profile" in quickstart
    assert "search-index-worker-lease-acquire-v1" in quickstart
    assert "search-index-worker-lease-renewal-v1" in quickstart
    assert "search-index-worker-lease-release-v1" in quickstart
    assert "search-index-worker-lease-expire-stale-v1" in quickstart
    assert "search-index-worker-lease-liveness-profile-v1" in quickstart
    assert "search_index_worker_leases" in quickstart
    assert "--worker-lease-duration-seconds" in quickstart
    assert "--worker-heartbeat-interval-seconds" in quickstart
    assert "--disable-worker-lease" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_WORKER_GROUP" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_WORKER_LEASE_DURATION_SECONDS" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_WORKER_HEARTBEAT_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_LIMIT" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_EXPIRING_SOON_SECONDS" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_HEARTBEAT_STALE_AFTER_SECONDS" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_TARGET_READY_BACKLOG_PER_WORKER" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_MAX_RECOMMENDED_WORKER_COUNT" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_WORKER_GROUP" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_FORCE_RECORD" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECOMMENDATION_LIMIT" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_MIN_WORKER_COUNT" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_MAX_WORKER_COUNT" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_WORKER_GROUP" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_FORCE_RECORD" in quickstart
    assert "worker_lease_acquire_count_total" in quickstart
    assert "worker_lease_renewal_count_total" in quickstart
    assert "worker_lease_renewal_not_active_count_total" in quickstart
    assert "worker_lease_release_count_total" in quickstart
    assert "worker_lease_release_not_active_count_total" in quickstart
    assert "worker_lease_release_error_count_total" in quickstart
    assert "worker_lease_renewal_before_tick" in quickstart
    assert "worker_lease_reacquire_when_not_active" in quickstart
    assert "worker_lease_release_on_shutdown" in quickstart
    assert "worker_lease_release_best_effort" in quickstart
    assert "worker_lease_does_not_replace_work_item_claim" in quickstart
    assert "worker_lease_observed_worker_count" in quickstart
    assert "worker_lease_active_worker_count" in quickstart
    assert "worker_lease_expiring_soon_worker_count" in quickstart
    assert "worker_lease_expired_active_worker_count" in quickstart
    assert "worker_lease_liveness_counts" in quickstart
    assert "worker_lease_status_counts" in quickstart
    assert "worker_observation_sources" in quickstart
    assert "search-index-work-item-slo-profile-v1" in quickstart
    assert "search-index-work-item-prometheus-metrics" in quickstart
    assert "minimal_prometheus_text_snapshot" in quickstart
    assert "search-index-work-item-prometheus-alert-rules-v1" in quickstart
    assert "search-index-work-item-alert-webhook-notify" in quickstart
    assert "search-index-work-item-alert-webhook-notification-v1" in quickstart
    assert "search-index-work-item-alert-webhook-payload-v1" in quickstart
    assert "search-index-work-item-alert-notification-enqueue" in quickstart
    assert "search-index-work-item-alert-notification-deliver-next" in quickstart
    assert "search-index-work-item-alert-notification-delivery-daemon" in quickstart
    assert "search-index-work-item-alert-notification-queue-profile" in quickstart
    assert "GET /api/search/work-item-alert-notification-queue-profile" in quickstart
    assert "search-index-work-item-alert-notification-enqueue-v1" in quickstart
    assert "search-index-work-item-alert-notification-delivery-v1" in quickstart
    assert "search-index-work-item-alert-notification-delivery-daemon-run-v1" in quickstart
    assert "search-index-alert-notification-queue-profile-v1" in quickstart
    assert "search_index_alert_notifications" in quickstart
    assert "search-index-work-item-runbook-profile-v1" in quickstart
    assert "search-index-coverage-repair-enqueue-sweep-v1" in quickstart
    assert "search-index-work-item-expired-claim-reclaim-v1" in quickstart
    assert "single_process_search_index_work_item_daemon" in quickstart
    assert "durable_incremental_search_index_queue" in quickstart
    assert "single_search_index_work_item_consumer" in quickstart
    assert "search_index_work_item_heartbeat" in quickstart
    assert "search_index_work_item_claim_next" in quickstart
    assert "search_index_work_item_claim_renewal" in quickstart
    assert "search_index_work_item_process_claimed" in quickstart
    assert "search_index_work_item_slo_profile" in quickstart
    assert "search_index_work_item_prometheus_metrics" in quickstart
    assert "search_index_work_item_prometheus_alert_rules" in quickstart
    assert "search_index_work_item_worker_fleet_profile" in quickstart
    assert "search_index_work_item_alert_webhook_notification" in quickstart
    assert "search_index_work_item_alert_notification_delivery_queue" in quickstart
    assert "search_index_alert_notification_queue_profile" in quickstart
    assert "single_process_search_index_alert_notification_delivery_daemon" in quickstart
    assert "low_cardinality_notification_payload" in quickstart
    assert "webhook_url_hash_only_persisted" in quickstart
    assert "bounded_search_index_work_item_worker_fleet_profile" in quickstart
    assert "search_index_worker_fleet_recommendation_ledger" in quickstart
    assert "bounded_search_index_worker_fleet_recommendation" in quickstart
    assert "durable_recommendation_only" in quickstart
    assert "metadata_only_worker_fleet_recommendation_ledger_scan" in quickstart
    assert "search_index_worker_fleet_target_ledger" in quickstart
    assert "bounded_search_index_worker_fleet_target" in quickstart
    assert "search_index_worker_fleet_target_claim_next" in quickstart
    assert "target_completion_only" in quickstart
    assert "target_claim_token_returned_once" in quickstart
    assert "claim_token_hash_only_persisted" in quickstart
    assert "claim_token_hash_only_verified" in quickstart
    assert "orchestrator_id_hash_only_persisted" in quickstart
    assert "orchestrator_id_hash_only_verified" in quickstart
    assert "external_orchestrator_consumption_protocol" in quickstart
    assert "external_orchestrator_result_recorded" in quickstart
    assert "orchestrator_handoff_only" in quickstart
    assert "durable_target_only" in quickstart
    assert "not_kubernetes_api_call" in quickstart
    assert "--apply-kubernetes-scale" in quickstart
    assert "apply_search_index_worker_fleet_target_kubernetes_scale()" in quickstart
    assert "--apply-kubernetes-control-loop-scale" in quickstart
    assert "apply_search_index_worker_fleet_target_kubernetes_scale_control_loop()" in quickstart
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-target-apply-v1" in quickstart
    assert "target_ledger_control_loop_apply" in quickstart
    assert "--advisory-lock-key" in quickstart
    assert "skipped_advisory_lock_busy" in quickstart
    assert "advisory_lock.key_hash_prefix" in quickstart
    assert "postgres_transaction_advisory_lock_guard" in quickstart
    assert "advisory_lock_only" in quickstart
    assert "search-index-worker-fleet-target-kubernetes-scale-readiness-profile" in quickstart
    assert "search_index_worker_fleet_target_kubernetes_scale_readiness_profile()" in quickstart
    assert "search-index-worker-fleet-target-kubernetes-scale-readiness-profile-v1" in quickstart
    assert "search-index-worker-fleet-target-kubernetes-scale-rbac-check" in quickstart
    assert "check_search_index_worker_fleet_target_kubernetes_scale_rbac()" in quickstart
    assert "search-index-worker-fleet-target-kubernetes-scale-rbac-check-v1" in quickstart
    assert "search-index-worker-fleet-target-kubernetes-scale-current-profile" in quickstart
    assert "search_index_worker_fleet_target_kubernetes_scale_current_profile()" in quickstart
    assert "search-index-worker-fleet-target-kubernetes-scale-current-profile-v1" in quickstart
    assert "kubernetes_scale_subresource_get_only" in quickstart
    assert "scale_observation_only" in quickstart
    assert "search-index-worker-fleet-target-kubernetes-scale-reconciliation-profile" in quickstart
    assert "search_index_worker_fleet_target_kubernetes_scale_reconciliation_profile()" in quickstart
    assert "search-index-worker-fleet-target-kubernetes-scale-reconciliation-profile-v1" in quickstart
    assert "kubernetes_scale_reconciliation_profile" in quickstart
    assert "hpa_control_loop_evidence_only" in quickstart
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-profile" in quickstart
    assert "search_index_worker_fleet_target_kubernetes_scale_control_loop_profile()" in quickstart
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-profile-v1" in quickstart
    assert "kubernetes_scale_control_loop_profile" in quickstart
    assert "evidence_only_control_loop" in quickstart
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-apply" in quickstart
    assert "search_index_worker_fleet_target_kubernetes_scale_control_loop_apply()" in quickstart
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-apply-v1" in quickstart
    assert "kubernetes_scale_control_loop_apply" in quickstart
    assert "single_shot_kubernetes_scale_patch_executor" in quickstart
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-daemon" in quickstart
    assert "run_search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon()" in quickstart
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-daemon-run-v1" in quickstart
    assert "single_process_kubernetes_scale_control_loop_daemon" in quickstart
    assert "uses_single_shot_kubernetes_scale_patch_executor" in quickstart
    assert "SelfSubjectAccessReview" in quickstart
    assert "--kubernetes-bearer-token-file" in quickstart
    assert "kubernetes_bearer_token_source" in quickstart
    assert "mounted_bearer_token_file_supported" in quickstart
    assert "raw_bearer_token_file_path_returned" in quickstart
    assert "kubernetes_self_subject_access_review_only" in quickstart
    assert "authorization_check_only" in quickstart
    assert "not_subject_access_review_for_other_user" in quickstart
    assert "required_kubernetes_rbac" in quickstart
    assert "local_configuration_only" in quickstart
    assert "not_subject_access_review" in quickstart
    assert "not_secret_manager" in quickstart
    assert "explicit_kubernetes_scale_patch" in quickstart
    assert "kubernetes_scale_subresource_only" in quickstart
    assert "not_hpa_adapter" in quickstart
    assert "not_worker_process_mutation" in quickstart
    assert "metadata_only_worker_fleet_profile" in quickstart
    assert "metadata_only_search_index_worker_lease_liveness_profile" in quickstart
    assert "bounded_search_index_worker_lease_scan" in quickstart
    assert "bounded_search_index_worker_lease_expire_stale" in quickstart
    assert "expire_stale_search_index_worker_leases()" in quickstart
    assert "BackgroundMaintenanceService.tick_search_index_worker_lease_expire_stale()" in quickstart
    assert "BackgroundMaintenanceService.tick_search_index_worker_fleet_recommendation_record()" in quickstart
    assert "BackgroundMaintenanceService.tick_search_index_worker_fleet_target_record()" in quickstart
    assert "background_maintenance.search_index_worker_lease_expire_stale" in quickstart
    assert "background_maintenance.search_index_worker_fleet_recommendation_record" in quickstart
    assert "background_maintenance.search_index_worker_fleet_target_record" in quickstart
    assert "background-maintenance:search-index-worker-lease-expire-stale" in quickstart
    assert "background-maintenance:search-index-worker-fleet-recommendation-record" in quickstart
    assert "background-maintenance:search-index-worker-fleet-target-record" in quickstart
    assert "derived_from_search_index_worker_lease_liveness_profile" in quickstart
    assert "search_index_worker_lease_liveness_only" in quickstart
    assert "not_work_item_claim" in quickstart
    assert "raw_worker_ids_not_returned" in quickstart
    assert "not_worker_membership_registry" in quickstart
    assert "not_autoscaler" in quickstart
    assert "bounded_search_index_alert_notification_queue_profile" in quickstart
    assert "metadata_only_notification_queue_sample" in quickstart
    assert "raw_webhook_urls_not_returned" in quickstart
    assert "bounded_search_index_alert_notifications_per_tick" in quickstart
    assert "search_index_work_item_runbook_profile" in quickstart
    assert "metadata_only_slo_profile" in quickstart
    assert "metadata_only_runbook_profile" in quickstart
    assert "prometheus_alert_rule_template" in quickstart
    assert "not_notification_retry_queue" in quickstart
    assert "claim_token_returned_once" in quickstart
    assert "claim_token_required" in quickstart
    assert "claim_token_hash_only_verified" in quickstart
    assert "claim_token_hash_only_persisted" in quickstart
    assert "bounded_search_index_work_items_per_tick" in quickstart
    assert "bounded_search_index_work_queue_lag_profile" in quickstart
    assert "bounded_search_index_work_queue_alert_profile" in quickstart
    assert "bounded_search_index_work_item_expired_claim_reclaim" in quickstart
    assert "bounded_search_index_coverage_repair_enqueue_sweep" in quickstart
    assert "durable_queue_enqueue_only" in quickstart
    assert "metadata_only_queue_sample" in quickstart
    assert "metadata_only_expired_claim_scan" in quickstart
    assert "metadata_only_missing_search_document_scan" in quickstart
    assert "bounded_payload_preview_read" in quickstart
    assert "site_payload" in quickstart
    assert "generated-site-crawler-field-evidence-search-summary-v1" in quickstart
    assert "postgres_fts_capture_and_useful_payload_search_documents_only" in quickstart
    assert "not_prometheus_rule_engine" in quickstart
    assert "not_opentelemetry_exporter" in quickstart
    assert "not_notification_delivery" in quickstart
    assert "not_worker_process_probe" in quickstart
    assert "postgres_fts_capture_search_documents_only" in quickstart
    assert "not_distributed_search_backend" in quickstart
    assert "docker compose --profile artifact-storage-fixity-sample up --build app artifact-storage-fixity-sample" in quickstart
    assert (
        "python3 -m webarchiver.main artifact-storage-fixity-sample-daemon "
        "--worker-id fixity-sample-worker-a --max-ticks 1"
        in quickstart
    )
    assert "WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_WORKER_ID" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_DAILY_SAMPLE_RATE" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_FIXITY_SAMPLE_ROLLING_RESCAN_INTERVAL_DAYS" in quickstart
    assert "artifact-storage-fixity-sample-daemon-run-v1" in quickstart
    assert "single_process_artifact_storage_fixity_sample_daemon" in quickstart
    assert "metadata_only_sample_selection" in quickstart
    assert "payload_bytes_not_read" in quickstart
    assert "not_runtime_fixity_verifier" in quickstart
    assert "not_storage_inventory_reader" in quickstart
    assert "not_repair_executor" in quickstart
    assert "not_object_lock_verification" in quickstart
    assert (
        "docker compose --profile artifact-storage-payload-fixity-work-item-verifier "
        "up --build app artifact-storage-payload-fixity-work-item-verifier"
        in quickstart
    )
    assert (
        "python3 -m webarchiver.main artifact-storage-payload-fixity-work-item-verifier-daemon "
        "--worker-id payload-fixity-work-item-worker-a --max-ticks 1"
        in quickstart
    )
    assert "verify_next_artifact_storage_payload_fixity_work_item()" in quickstart
    assert "artifact-storage-payload-fixity-work-item-verifier-daemon-run-v1" in quickstart
    assert "heartbeat_write_count_total" in quickstart
    assert "inline_claim_heartbeat_only" in quickstart
    assert (
        "python3 -m webarchiver.main artifact-storage-payload-fixity-work-item-heartbeat "
        "--work-item-id 11 --worker-id payload-fixity-work-item-worker-a "
        "--claim-token <claim-token> --worker-stage reading_payload"
        in quickstart
    )
    assert (
        "python3 -m webarchiver.main artifact-storage-payload-fixity-work-item-liveness-profile "
        "--heartbeat-stale-after-seconds 120 --limit 100"
        in quickstart
    )
    assert "heartbeat_artifact_storage_payload_fixity_work_item()" in quickstart
    assert "artifact_storage_payload_fixity_work_item_liveness_profile()" in quickstart
    assert "artifact-storage-payload-fixity-work-item-heartbeat-v1" in quickstart
    assert "artifact-storage-payload-fixity-work-item-liveness-profile-v1" in quickstart
    assert "compact_progress_only" in quickstart
    assert "metadata_only_liveness_profile" in quickstart
    assert "bounded_claimed_work_item_scan" in quickstart
    assert "not_worker_process_probe" in quickstart
    assert (
        "python3 -m webarchiver.main artifact-storage-payload-fixity-work-item-renew "
        "--work-item-id 11 --worker-id payload-fixity-work-item-worker-a "
        "--claim-token <claim-token> --visibility-timeout-seconds 600"
        in quickstart
    )
    assert "renew_artifact_storage_payload_fixity_work_item_claim()" in quickstart
    assert "artifact-storage-payload-fixity-work-item-claim-renewal-v1" in quickstart
    assert "claim_token_hash_prefix" in quickstart
    assert "claim_token_hash_only_verified" in quickstart
    assert "not_background_heartbeat_loop" in quickstart
    assert "not_worker_liveness_probe" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_WORKER_ID" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_TICK_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_VISIBILITY_TIMEOUT_SECONDS" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_DIGEST_PREFIX_LENGTH" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_MAX_PAYLOAD_BYTES" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_VERIFIER_RETRY_DELAY_SECONDS" in quickstart
    assert "single_process_artifact_storage_payload_fixity_work_item_verifier_daemon" in quickstart
    assert "single_work_item_queue_consumer" in quickstart
    assert "claimed_work_item_count_total" in quickstart
    assert "completed_work_item_count_total" in quickstart
    assert "retried_work_item_count_total" in quickstart
    assert "failed_work_item_count_total" in quickstart
    assert (
        "docker compose --profile artifact-storage-payload-fixity-work-item-reclaim "
        "up --build app artifact-storage-payload-fixity-work-item-reclaim"
        in quickstart
    )
    assert (
        "python3 -m webarchiver.main artifact-storage-payload-fixity-work-item-reclaim-daemon "
        "--worker-id payload-fixity-work-item-reclaim-worker-a --max-ticks 1"
        in quickstart
    )
    assert "reclaim_expired_artifact_storage_payload_fixity_work_items()" in quickstart
    assert "artifact-storage-payload-fixity-work-item-reclaim-daemon-run-v1" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_RECLAIM_WORKER_ID" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_RECLAIM_TICK_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_RECLAIM_LIMIT" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS" in quickstart
    assert "single_process_artifact_storage_payload_fixity_work_item_reclaim_daemon" in quickstart
    assert "bounded_expired_claim_reclaim" in quickstart
    assert "reclaimed_work_item_count_total" in quickstart
    assert "dead_lettered_work_item_count_total" in quickstart
    assert "skipped_active_lease_count_total" in quickstart
    assert (
        "docker compose --profile artifact-storage-payload-fixity-verifier "
        "up --build app artifact-storage-payload-fixity-verifier"
        in quickstart
    )
    assert (
        "python3 -m webarchiver.main artifact-storage-payload-fixity-verifier-daemon "
        "--worker-id payload-fixity-verifier-worker-a --max-ticks 1"
        in quickstart
    )
    assert "GET /api/captures/payload-fixity-verifier-profile" in quickstart
    assert "bagit-warcio-inspired-payload-fixity-verifier-profile-v1" in quickstart
    assert "artifact-storage-payload-fixity-verifier-daemon-run-v1" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_WORKER_ID" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_DAILY_SAMPLE_RATE" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_ROLLING_RESCAN_INTERVAL_DAYS" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_DIGEST_PREFIX_LENGTH" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_LIMIT" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_MAX_PAYLOAD_BYTES" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_PAYLOAD_FIXITY_VERIFIER_TICK_INTERVAL_SECONDS" in quickstart
    assert "single_process_artifact_storage_payload_fixity_verifier_daemon" in quickstart
    assert "bounded_payload_byte_verification" in quickstart
    assert "payload_bytes_read" in quickstart
    assert "result_ledger_write" in quickstart
    assert "artifact_storage_fixity_results" in quickstart
    assert "artifact_storage_fixity_work_items" in quickstart
    assert "artifact-storage-payload-fixity-work-queue-enqueue-v1" in quickstart
    assert "artifact-storage-payload-fixity-work-item-claim-next-v1" in quickstart
    assert "artifact-storage-payload-fixity-work-item-heartbeat-v1" in quickstart
    assert "artifact-storage-payload-fixity-work-item-claim-renewal-v1" in quickstart
    assert "artifact-storage-payload-fixity-work-item-completion-v1" in quickstart
    assert "enqueued_work_item_count_total" in quickstart
    assert "durable_work_queue_enqueue_only" in quickstart
    assert "result_ledger_write_count_total" in quickstart
    assert "not_payload_fixity_queue_consumer" in quickstart
    assert "not_delete_execution" in quickstart
    assert (
        "docker compose --profile artifact-storage-deletion-plan-page "
        "up --build app artifact-storage-deletion-plan-page"
        in quickstart
    )
    assert (
        "python3 -m webarchiver.main artifact-storage-deletion-plan-page-daemon "
        "--worker-id deletion-plan-page-worker-a --prefix get-artifacts/ --max-ticks 1"
        in quickstart
    )
    assert "WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_WORKER_ID" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_PREFIX" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_LIMIT" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_CURSOR" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_MIN_AGE_SECONDS" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_DELETION_PLAN_PAGE_TICK_INTERVAL_SECONDS" in quickstart
    assert "artifact-storage-deletion-plan-page-daemon-run-v1" in quickstart
    assert "single_process_artifact_storage_deletion_plan_page_daemon" in quickstart
    assert "dry_run_page_plan_only" in quickstart
    assert "page_scope_only" in quickstart
    assert "cursor_not_persisted" in quickstart
    assert "not_delete_execution" in quickstart
    assert "not_deletion_approval_writer" in quickstart
    assert "not_cross_page_consistent_snapshot" in quickstart
    assert "not_storage_inventory_manifest_reader" in quickstart
    assert (
        "docker compose --profile artifact-storage-missing-reference "
        "up --build app artifact-storage-missing-reference"
        in quickstart
    )
    assert (
        "python3 -m webarchiver.main artifact-storage-missing-reference-daemon "
        "--worker-id missing-reference-worker-a --prefix get-artifacts/ --max-ticks 1"
        in quickstart
    )
    assert "WEBARCHIVER_ARTIFACT_STORAGE_MISSING_REFERENCE_WORKER_ID" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_MISSING_REFERENCE_PREFIX" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_MISSING_REFERENCE_LIMIT" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_MISSING_REFERENCE_TICK_INTERVAL_SECONDS" in quickstart
    assert "artifact-storage-missing-reference-daemon-run-v1" in quickstart
    assert "single_process_artifact_storage_missing_reference_daemon" in quickstart
    assert "metadata_only_missing_reference_profile" in quickstart
    assert "live_listing_required" in quickstart
    assert "not_inventory_manifest_reader" in quickstart
    assert "not_payload_fixity_verification" in quickstart
    assert "not_repair_executor" in quickstart
    assert (
        "python3 -m webarchiver.main artifact-storage-inventory-manifest-profile "
        "--manifest-key inventory/daily.jsonl --manifest-format jsonl --prefix get-artifacts/ "
        "--limit 100 --complete-manifest"
        in quickstart
    )
    assert "artifact_storage_inventory_manifest_profile()" in quickstart
    assert "s3-inventory-inspired-artifact-storage-inventory-manifest-profile-v1" in quickstart
    assert "manifest_row_scan_count" in quickstart
    assert "orphan_candidate_key_count" in quickstart
    assert "missing_reference_key_count" in quickstart
    assert "bounded_inventory_manifest_reader" in quickstart
    assert "single_manifest_object_only" in quickstart
    assert "jsonl_or_csv_manifest_only" in quickstart
    assert "not_cross_manifest_consistent_snapshot" in quickstart
    assert (
        "python3 -m webarchiver.main artifact-storage-missing-reference-repair "
        "--prefix get-artifacts/ --limit 100 --apply"
        in quickstart
    )
    assert "repair_missing_artifact_storage_references()" in quickstart
    assert "content-addressed-artifact-missing-reference-repair-executor-v1" in quickstart
    assert "repair_candidate_count" in quickstart
    assert "skipped_missing_without_source_count" in quickstart
    assert "repaired_count" in quickstart
    assert "bounded_missing_reference_repair_executor" in quickstart
    assert "repairs_only_from_existing_duplicate_payload_object" in quickstart
    assert "source_payload_digest_verified_before_write" in quickstart
    assert "pending_response_references_not_repaired" in quickstart
    assert "not_general_restore_from_backup" in quickstart
    assert "not_replica_quorum_repair" in quickstart
    assert (
        "docker compose --profile artifact-storage-object-lock-readiness "
        "up --build app artifact-storage-object-lock-readiness"
        in quickstart
    )
    assert (
        "python3 -m webarchiver.main artifact-storage-object-lock-readiness-daemon "
        "--worker-id object-lock-readiness-worker-a --max-ticks 1"
        in quickstart
    )
    assert "WEBARCHIVER_ARTIFACT_STORAGE_OBJECT_LOCK_READINESS_WORKER_ID" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_OBJECT_LOCK_READINESS_LIMIT" in quickstart
    assert "WEBARCHIVER_ARTIFACT_STORAGE_OBJECT_LOCK_READINESS_TICK_INTERVAL_SECONDS" in quickstart
    assert "artifact-storage-object-lock-readiness-daemon-run-v1" in quickstart
    assert "single_process_artifact_storage_object_lock_readiness_daemon" in quickstart
    assert "metadata_only_retention_readiness_profile" in quickstart
    assert "reference_coverage_counts_only" in quickstart
    assert "not_object_lock_configuration" in quickstart
    assert "not_object_lock_verification" in quickstart
    assert "not_legal_hold_writer" in quickstart
    assert "not_retention_policy_enforcement" in quickstart
    assert "not_payload_fixity_verification" in quickstart
    assert "python3 -m webarchiver.main frontier-expire-leases" in quickstart
    assert "WEBARCHIVER_ENABLE_TRIAL_DB_ROLE_ISOLATION=true" in quickstart
    assert "WEBARCHIVER_TRIAL_DATABASE_URL" in quickstart
    assert "WEBARCHIVER_TRIAL_DB_ROLE_NAME" in quickstart
    assert "WEBARCHIVER_WORKER_MEMORY_LIMIT_MB" in quickstart
    assert "WEBARCHIVER_SECRET_KEY" in quickstart
    assert "production_secret_configured" in quickstart
    assert "production secret key is not configured" in quickstart
    assert "WEBARCHIVER_CODEX_CONFIG_PATH" in quickstart
    assert "WEBARCHIVER_CODEX_PROVIDER_ID" in quickstart
    assert "WEBARCHIVER_HTTP_PORT" in quickstart
    assert "WEBARCHIVER_READY_QUEUE_SYNC_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_READY_QUEUE_SYNC_BATCH_SIZE" in quickstart
    assert "background_maintenance.ready_queue_sync" in quickstart
    assert "WEBARCHIVER_FRONTIER_RUN_NEXT_ALLOW_RUNTIME_PROJECTION_FALLBACK=true" in quickstart
    assert "FrontierRunner(allow_runtime_projection_fallback=False)" in quickstart
    assert "FrontierRunner(allow_runtime_projection_fallback=True)" in quickstart
    assert "_run_next_from_projection_fallback()" in quickstart
    assert "默认 `POST /api/frontier/run-next` 已关闭 runtime projection fallback" in quickstart
    assert "legacy fallback opt-in" in quickstart
    assert "不是常驻 worker daemon、queue migration completion 或 exactly-once claim runtime" in quickstart
    assert "WEBARCHIVER_BRANCH_YIELD_RECOMPUTE_INTERVAL_SECONDS" in quickstart
    assert "background_maintenance.branch_yield_recompute" in quickstart
    assert "background-maintenance:branch-yield-recompute" in quickstart
    assert "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_ENQUEUE_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_ENQUEUE_BATCH_SIZE" in quickstart
    assert "background_maintenance.generated_site_crawler_schedule_enqueue" in quickstart
    assert "GeneratedSiteCrawlerService.record_due_schedule_requests()" in quickstart
    assert "background-maintenance:generated-site-crawler-schedule-enqueue" in quickstart
    assert "不执行 crawler、不 claim worker、不 complete request、不推进 cursor" in quickstart
    assert "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCE_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCE_BATCH_SIZE" in quickstart
    assert "background_maintenance.generated_site_crawler_schedule_cursor_advance" in quickstart
    assert "BackgroundMaintenanceService.tick_generated_site_crawler_schedule_cursor_advance()" in quickstart
    assert "GeneratedSiteCrawlerService.advance_terminal_schedule_cursors()" in quickstart
    assert "generated-site-crawler-schedule-cursor-maintenance-tick-v1" in quickstart
    assert "cursor_advancement_gate_only" in quickstart
    assert "schedule_cursor_processed_at" in quickstart
    assert "background-maintenance:generated-site-crawler-schedule-cursor-advance" in quickstart
    assert "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_BATCH_SIZE" in quickstart
    assert "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_MAX_STALLED_COUNT" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_BATCH_SIZE" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_BATCH_SIZE" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS" in quickstart
    assert "background_maintenance.generated_crawler_automation_stale_reclaim" in quickstart
    assert "background_maintenance.search_index_coverage_repair" in quickstart
    assert "background_maintenance.search_index_work_item_reclaim" in quickstart
    assert "BackgroundMaintenanceService.tick_generated_crawler_automation_stale_reclaim()" in quickstart
    assert "BackgroundMaintenanceService.tick_search_index_coverage_repair()" in quickstart
    assert "BackgroundMaintenanceService.tick_search_index_work_item_reclaim()" in quickstart
    assert "GeneratedScriptRunService.reclaim_stale_generated_crawler_automation_requests()" in quickstart
    assert "enqueue_missing_capture_search_index_work_items()" in quickstart
    assert "reclaim_expired_search_index_work_items()" in quickstart
    assert "background-maintenance:generated-crawler-automation-stale-reclaim" in quickstart
    assert "background-maintenance:search-index-coverage-repair" in quickstart
    assert "background-maintenance:search-index-work-item-reclaim" in quickstart
    assert "status=degraded" in quickstart
    assert "WEBARCHIVER_FRONTIER_WORKER_TICK_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_FRONTIER_WORKER_TICK_ASSIGNMENTS" in quickstart
    assert "WEBARCHIVER_FRONTIER_WORKER_ID" in quickstart
    assert "WEBARCHIVER_FRONTIER_WORKER_SHARD_ID" in quickstart
    assert "WEBARCHIVER_FRONTIER_WORKER_LEASE_DURATION_SECONDS" in quickstart
    assert "WEBARCHIVER_FRONTIER_WORKER_HEARTBEAT_INTERVAL_SECONDS" in quickstart
    assert "docker compose --profile frontier-worker up --build app frontier-worker" in quickstart
    assert "python3 -m webarchiver.main frontier-worker-daemon --worker-id worker-a --shard-id 7" in quickstart
    assert "frontier-worker-daemon-run-v1" in quickstart
    assert "single_process_worker_daemon" in quickstart
    assert "requires_explicit_shard_assignment" in quickstart
    assert "not_distributed_worker_cluster" in quickstart
    assert "not_auto_rebalance" in quickstart
    assert "not_exactly_once_worker_runtime" in quickstart
    assert "docker compose --profile background-maintenance up --build app background-maintenance" in quickstart
    assert "python3 -m webarchiver.main background-maintenance-daemon" in quickstart
    assert "background-maintenance-daemon-run-v1" in quickstart
    assert "single_process_background_maintenance_daemon" in quickstart
    assert "reuses_background_maintenance_service_loops" in quickstart
    assert "--respect-enabled-env" in quickstart
    assert "--max-run-seconds 0" in quickstart
    assert "WEBARCHIVER_BACKGROUND_MAINTENANCE_ADVISORY_LOCKS_ENABLED" in quickstart
    assert "WEBARCHIVER_TEST_POSTGRES_URL" in quickstart
    assert "test_background_maintenance.py" in quickstart
    assert "真实 PostgreSQL" in quickstart
    assert "pg_try_advisory_xact_lock" in quickstart
    assert "advisory_lock.skipped_count" in quickstart
    assert "advisory_lock.last_acquired" in quickstart
    assert "不是 leader election" in quickstart
    assert "worker_id:shard_id:worker_lease_generation[:crawl_job_id]" in quickstart
    assert "background_maintenance.frontier_worker_tick" in quickstart
    assert "assignment_count" in quickstart
    assert "没有 assignment 时 `background_maintenance.frontier_worker_tick.status=disabled`" in quickstart
    assert "不会自动 acquire worker lease" in quickstart
    assert "auth.json" in quickstart
    assert "api_key_source" in quickstart
    assert "provider_status" in quickstart
    assert "非空 summary" in quickstart
    assert "InvalidProviderOutput" in quickstart
    assert "site_structure" in quickstart
    assert "trial_urls" in quickstart
    assert "非空 URL 字符串" in quickstart
    assert "benchmark dataset URL" in quickstart
    assert "runs?limit" in quickstart
    assert "1 到 100" in quickstart
    assert "DOM" in quickstart
    assert "API keys are not returned" in quickstart
    assert "CREATE ROLE webarchiver_trial" in quickstart
    assert "GRANT CONNECT ON DATABASE webarchiver TO webarchiver_trial" in quickstart
    assert "api/app.py" in quickstart
    assert "routes_workspaces.py` 已删除" in quickstart
    assert "/api/route-packages" in quickstart
    assert "GET /api/generated-scripts/runs/{run_id}" in quickstart
    assert "site_structure_summary" in quickstart
    assert "benchmark_score_summary" in quickstart
    assert "runtime_failure_summary.profile=generated-crawler-runtime-failure-summary-v1" in quickstart
    assert "runtime failure profiles" in quickstart
    assert "not_auto_runtime_repair_execution" in quickstart
    assert "site_structure_expectations" in quickstart
    assert "quality_expectations.require_probably_readable" in quickstart
    assert "quality_expectations.min_readability_score" in quickstart
    assert "quality_expectations.expected_useful_text_digest" in quickstart
    assert "duplicate-canonical-url" in quickstart
    assert "orphan artifact" in quickstart
    assert "capture_search_documents" in quickstart
    assert "`rank`" in quickstart
    assert "term_field_matches" in quickstart
    assert "indexed_fields_json.readable_text_extraction" in quickstart
    assert "readability_signal" in quickstart
    assert "is_probably_readable" in quickstart
    assert "derived_metadata.document_title" in quickstart
    assert "derived_metadata.leading_heading" in quickstart
    assert "index_document_count" in quickstart
    assert "unindexed_capture_count" in quickstart
    assert "replay_qa" in quickstart
    assert "artifact_hashes_present" in quickstart
    assert "portable_formats" in quickstart
    assert "GET /api/captures/{capture_kind}/{capture_id}/export.wacz" in quickstart
    assert "package_endpoint_ready" in quickstart
    assert "wacz-1.1.1-single-capture-package-descriptor" in quickstart
    assert "minimal-wacz-datapackage-descriptor" in quickstart
    assert "minimal-wacz-datapackage-digest-descriptor" in quickstart
    assert "capability_policy" in quickstart
    assert "default capability_policy" in quickstart
    assert "capability_policy must be allowed" in quickstart
    assert "requested_capabilities" in quickstart
    assert "GET /api/frontier/decision-audits" in quickstart
    assert "GET /api/frontier/leases" in quickstart
    assert "POST /api/frontier/leases/expire-stale" in quickstart
    assert "background_maintenance.lease_reclaim" in quickstart
    assert "它不是后台 reclaim scheduler" not in quickstart
    assert "GET /api/route-packages/{package_id}/trial-runs" in quickstart
    assert "route_package_service_error" in quickstart
    assert "stale_claimed_lease_count" in quickstart
    assert "route_package_status_counts" in quickstart
    assert "route_package_trial_runs" in quickstart
    assert "frontier_decision_audits" in quickstart
    assert "candidate_snapshot" in quickstart
    assert "candidate_snapshot_replay" in quickstart
    assert "candidate_snapshot_replay.total_decisions" in quickstart
    assert "candidate_snapshot_replay.replay_coverage_rate" in quickstart
    assert "candidate_snapshot_replay.skipped_decision_rate" in quickstart
    assert "candidate_snapshot_replay.baseline_selected_url_change_rate" in quickstart
    assert "candidate_snapshot_replay.candidate_selected_url_change_rate" in quickstart
    assert "candidate_snapshot_replay.changed_decision_rate" in quickstart
    assert "candidate_snapshot_replay.unchanged_decision_rate" in quickstart
    assert "candidate_snapshot_replay.mean_top_score_delta" in quickstart
    assert "去除首尾空白" in quickstart
    assert "canonical key 比较" in quickstart
    assert "candidate_snapshot_replay.skipped_reasons" in quickstart
    assert "missing_selected_url" in quickstart
    assert "非空白 live selected URL" in quickstart
    assert "non_fetchable_selected_url" in quickstart
    assert "live selected URL 不是带 host 的绝对 HTTP(S) URL" in quickstart
    assert "malformed HTTP(S) URL" in quickstart
    assert "非法端口" in quickstart
    assert "malformed_candidate_snapshot_items" in quickstart
    assert "no_selectable_candidate_snapshot_items" in quickstart
    assert "绝对 HTTP(S) URL" in quickstart
    assert "snapshot item status" in quickstart
    assert "去除首尾空白并小写化" in quickstart
    assert "`queued` / `retry` / `revisit`" in quickstart
    assert "空白 `suppression_hint`" in quickstart
    assert "布尔值 `suppression_hint=false`" in quickstart
    assert '`suppression_hint="false"`' in quickstart
    assert "数值 `suppression_hint=0`" in quickstart
    assert '`suppression_hint="0"`' in quickstart
    assert "视为缺失" in quickstart
    assert "非空 `next_eligible_at`" in quickstart
    assert "布尔值 `next_eligible_at=false`" in quickstart
    assert '`next_eligible_at="false"`' in quickstart
    assert "数值 `next_eligible_at=0`" in quickstart
    assert '`next_eligible_at="0"`' in quickstart
    assert "暂未释放" in quickstart
    assert "按 `ranking_factors` 顺序逐项比较" in quickstart
    assert "live projection ordering" in quickstart
    assert "布尔值 `should_render=true`" in quickstart
    assert "非布尔 `should_render`" in quickstart
    assert "`eligible_by_domain=false`" in quickstart
    assert '`eligible_by_domain="false"`' in quickstart
    assert "数值 `eligible_by_domain=0`" in quickstart
    assert '`eligible_by_domain="0"`' in quickstart
    assert "正整数 `frontier_id`" in quickstart
    assert "正整数 `url_id`" in quickstart
    assert "浮点 ID（包括 `1.0`）" in quickstart
    assert "布尔值数值因子" in quickstart
    assert "无效数值" in quickstart
    assert "非整数浮点数值因子" in quickstart
    assert "candidate_snapshot_replay.truncated_snapshots" in quickstart
    assert "candidate_snapshot_replay.truncated_snapshot_rate" in quickstart
    assert '`candidate_snapshot.truncated="true"`' in quickstart
    assert "即使同一 audit 因其他原因 skipped" in quickstart
    assert "candidate_snapshot_replay_evidence_missing" in quickstart
    assert "candidate_snapshot_replay_truncated" in quickstart
    assert "candidate_snapshot_replay_incomplete" in quickstart
    assert "candidate_snapshot_replay_baseline_mismatch" in quickstart
    assert "candidate_snapshot_replay_unsupported_baseline" in quickstart
    assert "unsupported_baseline_strategy_version" in quickstart
    assert "supported_baseline_strategy_version" in quickstart
    assert "comparison_mode_not_shadow_replay" in quickstart
    assert "candidate_snapshot_replay_comparison_mode_not_shadow_replay" in quickstart
    assert "activation 会先运行同一套 scorecard gate" in quickstart
    assert "frontier strategy activation blocked" in quickstart
    assert "descriptor_validation" in quickstart
    assert "active strategy 的 `ranking_factors` 会影响 live ordering" in quickstart
    assert "`project_frontier()` / `next-decision` / `run-next`" in quickstart
    assert "active strategy row 的 `descriptor_json` 已损坏" in quickstart
    assert "回退到内置 `single-topic-best-first-v1`" in quickstart
    assert "strategy.runtime_resolution" in quickstart
    assert "invalid_active_descriptor" in quickstart
    assert "configured_strategy_version_id" in quickstart
    assert "discovery_hit_rate" in quickstart
    assert "mean_discovered_url_count" in quickstart
    assert "discovery_evidence_attempts" in quickstart
    assert "saved_information_summary_attempts" in quickstart
    assert "search_index_matchable_attempts" in quickstart
    assert "saved_information_hit_rate" in quickstart
    assert "mean_saved_record_count" in quickstart
    assert "mean_structured_field_count" in quickstart
    assert "search_index_hit_rate" in quickstart
    assert "mean_search_index_document_count" in quickstart
    assert "frontier_leases" in quickstart
    assert "lease_expired" in quickstart
    assert "不要给这个角色 `public` schema 的写权限" in quickstart
