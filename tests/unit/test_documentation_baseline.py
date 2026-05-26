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


def test_requirements_and_implementation_plan_reference_debt_doc() -> None:
    requirements = _read("docs/requirements-and-framework.md")
    implementation = _read("docs/implementation-plan.md")

    assert "docs/current-state-and-architecture-debt.md" in requirements
    assert "docs/current-state-and-architecture-debt.md" in implementation
    assert "阶段 4：收敛数据模型现实差异" in implementation


def test_maturity_gap_documents_site_crawler_background_maintenance_cursor_gap() -> None:
    maturity_gap = _read("docs/maturity-gap-analysis.md")

    assert "BackgroundMaintenanceService.tick_generated_site_crawler_schedule_enqueue()" in maturity_gap
    assert "BackgroundMaintenanceService.tick_generated_site_crawler_schedule_cursor_advance()" in maturity_gap
    assert "BackgroundMaintenanceService.tick_generated_crawler_automation_stale_reclaim()" in maturity_gap
    assert "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCE_INTERVAL_SECONDS" in maturity_gap
    assert "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCE_BATCH_SIZE" in maturity_gap
    assert "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_INTERVAL_SECONDS" in maturity_gap
    assert "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_BATCH_SIZE" in maturity_gap
    assert "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_MAX_STALLED_COUNT" in maturity_gap
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS" in maturity_gap
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE" in maturity_gap
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_INTERVAL_SECONDS" in maturity_gap
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_BATCH_SIZE" in maturity_gap
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS" in maturity_gap
    assert "background_maintenance.generated_payload_work_item_reclaim" in maturity_gap
    assert "BackgroundMaintenanceService.tick_generated_payload_work_item_reclaim()" in maturity_gap
    assert "background-maintenance:generated-payload-work-item-reclaim" in maturity_gap
    assert "WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_INTERVAL_SECONDS" in maturity_gap
    assert "WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_BATCH_SIZE" in maturity_gap
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_INTERVAL_SECONDS" in maturity_gap
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_BATCH_SIZE" in maturity_gap
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS" in maturity_gap
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS" in maturity_gap
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE" in maturity_gap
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
    assert "BackgroundMaintenanceService.tick_search_index_coverage_repair()" in maturity_gap
    assert "BackgroundMaintenanceService.tick_search_index_work_item_reclaim()" in maturity_gap
    assert "BackgroundMaintenanceService.tick_search_index_worker_lease_expire_stale()" in maturity_gap
    assert "BackgroundMaintenanceService.tick_search_index_worker_fleet_recommendation_record()" in maturity_gap
    assert "BackgroundMaintenanceService.tick_search_index_worker_fleet_target_record()" in maturity_gap
    assert "expire_stale_search_index_worker_leases()" in maturity_gap
    assert "GeneratedSiteCrawlerService.advance_terminal_schedule_cursors()" in maturity_gap
    assert "GeneratedSiteCrawlerService.expire_stale_payload_extraction_worker_leases()" in maturity_gap
    assert "GeneratedScriptRunService.reclaim_stale_generated_crawler_automation_requests()" in maturity_gap
    assert "background_maintenance.generated_site_crawler_schedule_cursor_advance" in maturity_gap
    assert "background_maintenance.generated_crawler_automation_stale_reclaim" in maturity_gap
    assert "background_maintenance.generated_payload_worker_lease_expire_stale" in maturity_gap
    assert "background_maintenance.search_index_coverage_repair" in maturity_gap
    assert "background_maintenance.search_index_work_item_reclaim" in maturity_gap
    assert "background_maintenance.search_index_worker_lease_expire_stale" in maturity_gap
    assert "background_maintenance.search_index_worker_fleet_recommendation_record" in maturity_gap
    assert "background_maintenance.search_index_worker_fleet_target_record" in maturity_gap
    assert "background-maintenance:generated-site-crawler-schedule-cursor-advance" in maturity_gap
    assert "background-maintenance:generated-crawler-automation-stale-reclaim" in maturity_gap
    assert "background-maintenance:generated-payload-worker-lease-expire-stale" in maturity_gap
    assert "background-maintenance:search-index-coverage-repair" in maturity_gap
    assert "background-maintenance:search-index-work-item-reclaim" in maturity_gap
    assert "background-maintenance:search-index-worker-lease-expire-stale" in maturity_gap
    assert "background-maintenance:search-index-worker-fleet-recommendation-record" in maturity_gap
    assert "background-maintenance:search-index-worker-fleet-target-record" in maturity_gap
    assert "schedule_cursor_processed_at" in maturity_gap
    assert (
        "due-window 入队、terminal cursor advancement、generated automation stale-claim reclaim、payload worker lease expire-stale 和 payload extraction work item expired-claim reclaim 已经可以由 background maintenance 周期化"
        in maturity_gap
    )
    assert "不是 crawler executor、worker claim、completion protocol 或自动 promotion" in maturity_gap
    assert "不执行 crawler、不续约 claim、不写 worker heartbeat、不调用 completion protocol、不推进 cursor" in maturity_gap
    assert "generated-site-crawler-schedule-worker-daemon" in maturity_gap
    assert "compose profile `generated-site-crawler-schedule-worker`" in maturity_gap
    assert "GeneratedSiteCrawlerService.schedule_worker_tick()" in maturity_gap
    assert "generated-site-crawler-schedule-worker-daemon-run-v1" in maturity_gap
    assert "single_process_generated_site_crawler_schedule_worker_daemon" in maturity_gap
    assert "claim_and_plan_only" in maturity_gap
    assert "--complete-blocked-plan" in maturity_gap
    assert "--launch-ready-plan-crawl-job" in maturity_gap
    assert "generated-site-crawler-schedule-blocked-plan-completion-summary-v1" in maturity_gap
    assert "generated-site-crawler-schedule-ready-plan-crawl-job-launch-v1" in maturity_gap
    assert "generated-site-crawler-schedule-ready-plan-completion-summary-v1" in maturity_gap
    assert "frontier_crawl_job_launch_only" in maturity_gap
    assert "raw_seed_urls_returned=false" in maturity_gap
    assert "frontier-payload-writer-candidate-profile" in maturity_gap
    assert "generated-site-crawler-frontier-payload-writer-candidate-profile-v1" in maturity_gap
    assert "idempotency key hash prefix" in maturity_gap
    assert "frontier-payload-extraction-write-next" in maturity_gap
    assert "generated-site-crawler-frontier-payload-extraction-write-next-v1" in maturity_gap
    assert "baseline visible-text extractor" in maturity_gap
    assert "非 AI 站点特化 extractor" in maturity_gap
    assert "generated-site-crawler-frontier-payload-extraction-writer-daemon" in maturity_gap
    assert "generated-site-crawler-frontier-payload-extraction-writer-daemon-run-v1" in maturity_gap
    assert "--use-work-items" in maturity_gap
    assert "process_claimed_payload_extraction_work_item()" in maturity_gap
    assert "heartbeat_payload_extraction_work_item()" in maturity_gap
    assert "renew_payload_extraction_work_item_claim()" in maturity_gap
    assert "payload_extraction_work_item_liveness_profile()" in maturity_gap
    assert "work_item_claimed_count_total" in maturity_gap
    assert "work item 的 claim/process/heartbeat/complete 接入 daemon" in maturity_gap
    assert "generated_site_crawler_payload_extraction_work_items" in maturity_gap
    assert "generated-site-crawler-payload-extraction-work-item-enqueue-v1" in maturity_gap
    assert "generated-site-crawler-payload-extraction-work-item-claim-next-v1" in maturity_gap
    assert "generated-site-crawler-payload-extraction-work-item-heartbeat-v1" in maturity_gap
    assert "generated-site-crawler-payload-extraction-work-item-claim-renewal-v1" in maturity_gap
    assert "generated-site-crawler-payload-extraction-work-item-liveness-profile-v1" in maturity_gap
    assert "generated-site-crawler-payload-extraction-work-item-completion-v1" in maturity_gap
    assert "generated-site-crawler-payload-extraction-work-item-expired-claim-reclaim-v1" in maturity_gap
    assert "generated_site_crawler_payload_extraction_worker_leases" in maturity_gap
    assert "generated-site-crawler-payload-extraction-worker-lease-acquire-v1" in maturity_gap
    assert "generated-site-crawler-payload-extraction-worker-lease-renewal-v1" in maturity_gap
    assert "generated-site-crawler-payload-extraction-worker-lease-release-v1" in maturity_gap
    assert "generated-site-crawler-payload-extraction-worker-lease-expire-stale-v1" in maturity_gap
    assert "generated-site-crawler-payload-extraction-worker-lease-liveness-profile-v1" in maturity_gap
    assert "generated-site-crawler-payload-extraction-worker-fleet-profile-v1" in maturity_gap
    assert "payload_extraction_worker_fleet_profile()" in maturity_gap
    assert "payload-extraction-worker-fleet-profile" in maturity_gap
    assert "fleet_summary" in maturity_gap
    assert "scaling_recommendation" in maturity_gap
    assert "selector-repair-policy-profile" in maturity_gap
    assert "GeneratedSiteCrawlerService.selector_repair_policy_profile()" in maturity_gap
    assert "generated-site-crawler-selector-repair-policy-profile-v1" in maturity_gap
    assert "permission_matrix" in maturity_gap
    assert "automation_boundaries" in maturity_gap
    assert "not_auto_selector_mutation" in maturity_gap
    assert "raw claim token 只返回一次" in maturity_gap
    assert "blocked_plan_completion_only" in maturity_gap
    assert "not_generated_automation_worker_cluster" in maturity_gap
    assert "当前 generated site crawler schedule worker daemon 仍只是 claim+plan loop" in maturity_gap
    assert "background-maintenance-daemon" in maturity_gap
    assert "compose profile `background-maintenance`" in maturity_gap
    assert "single_process_background_maintenance_daemon" in maturity_gap
    assert "reuses_background_maintenance_service_loops" in maturity_gap
    assert "not_distributed_worker_cluster" in maturity_gap
    assert "not_leader_election" in maturity_gap
    assert "not_exactly_once_worker_runtime" in maturity_gap
    assert "distributed worker cluster" in maturity_gap
    assert "leader election" in maturity_gap
    assert "exactly-once worker runtime" in maturity_gap
    assert "下一步要明确完整 claim / heartbeat / result commit / reclaim 的多 worker 后台循环和恢复协议" in maturity_gap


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
    assert "compose profile `frontier-worker`" in maturity_gap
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
    assert "compose profile `search-indexer`" in maturity_gap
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
    assert "search-index-work-item-alert-notification-enqueue" in maturity_gap
    assert "search-index-work-item-alert-notification-deliver-next" in maturity_gap
    assert "search-index-work-item-alert-notification-delivery-daemon" in maturity_gap
    assert "search-index-work-item-alert-notification-queue-profile" in maturity_gap
    assert "GET /api/search/work-item-alert-notification-queue-profile" in maturity_gap
    assert "search-index-work-item-alert-notification-delivery-daemon-run-v1" in maturity_gap
    assert "search-index-alert-notification-queue-profile-v1" in maturity_gap
    assert "low_cardinality_notification_payload" in maturity_gap
    assert "metadata_only_notification_queue_sample" in maturity_gap
    assert "bounded_search_index_alert_notification_queue_profile" in maturity_gap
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
    assert "compose profile `artifact-storage-fixity-sample`" in maturity_gap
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
    assert "compose profile `artifact-storage-payload-fixity-verifier`" in maturity_gap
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
    assert "compose profile `artifact-storage-payload-fixity-work-item-verifier`" in maturity_gap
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
    assert "compose profile `artifact-storage-payload-fixity-work-item-reclaim`" in maturity_gap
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


def test_maturity_gap_documents_artifact_storage_deletion_plan_page_daemon_boundary() -> None:
    maturity_gap = _read("docs/maturity-gap-analysis.md")

    assert "artifact-storage-deletion-plan-page-daemon" in maturity_gap
    assert "compose profile `artifact-storage-deletion-plan-page`" in maturity_gap
    assert "artifact_storage_deletion_plan_page()" in maturity_gap
    assert "artifact-storage-deletion-plan-page-daemon-run-v1" in maturity_gap
    assert "single_process_artifact_storage_deletion_plan_page_daemon" in maturity_gap
    assert "dry_run_page_plan_only" in maturity_gap
    assert "page_scope_only" in maturity_gap
    assert "cursor_not_persisted" in maturity_gap
    assert "not_delete_execution" in maturity_gap
    assert "not_deletion_approval_writer" in maturity_gap
    assert "not_cross_page_consistent_snapshot" in maturity_gap
    assert "not_storage_inventory_manifest_reader" in maturity_gap
    assert "not_object_lock_verification" in maturity_gap
    assert "delete executor" in maturity_gap
    assert "durable work queue" in maturity_gap
    assert "result ledger" in maturity_gap


def test_maturity_gap_documents_artifact_storage_missing_reference_daemon_boundary() -> None:
    maturity_gap = _read("docs/maturity-gap-analysis.md")

    assert "artifact-storage-missing-reference-daemon" in maturity_gap
    assert "compose profile `artifact-storage-missing-reference`" in maturity_gap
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
    assert "premis-inspired-compact-preservation-event-log-write-v1" in maturity_gap
    assert "preservation_event_log" in maturity_gap
    assert "compact_preservation_event_writer" in maturity_gap
    assert "missing-reference repair" in maturity_gap
    assert "durable work queue" in maturity_gap
    assert "result ledger" in maturity_gap


def test_maturity_gap_documents_artifact_storage_object_lock_readiness_daemon_boundary() -> None:
    maturity_gap = _read("docs/maturity-gap-analysis.md")

    assert "artifact-storage-object-lock-readiness-daemon" in maturity_gap
    assert "compose profile `artifact-storage-object-lock-readiness`" in maturity_gap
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


def test_schema_doc_documents_generated_script_run_audit_table() -> None:
    schema = _read("docs/schema.md")

    assert "generated_script_runs" in schema
    assert "generated_script_run_benchmarks" in schema
    assert "generated_script_run_prompts" in schema
    assert "generated_ai_call_quota_ledger" in schema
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


def test_generated_crawler_automation_plan_derives_schedule_sensor_and_repair_candidates_without_raw_payloads() -> None:
    schema = _read("docs/schema.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    dagster = _read("docs/external-project-research/dagster/README.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")

    shared_phrases = (
        "`GET /api/generated-scripts/automation-plan?limit=20`",
        "generated_crawler_automation_plan.profile=dagster-inspired-generated-crawler-automation-plan-v1",
        "`GET /api/generated-scripts/deployment-profile`",
        "schedule_candidates",
        "sensor_candidates",
        "repair_candidates",
        "ready_for_review",
        "needs_repair",
        "run_key_policy",
        "cursor_plan",
        "automation_status_counts",
        "deployment_profile",
        "candidate_limit",
        "candidate_count",
        "candidate_total_count",
        "candidate_truncated",
        "compact_automation_plan_only",
        "derived_from_deployment_profile",
        "not_schedule_runtime",
        "not_sensor_daemon",
        "not_persistent_cursor_store",
        "not_run_launcher",
        "not_auto_script_promotion",
        "not_raw_validation_store",
        "raw_urls_not_returned",
        "raw_script_source_not_returned",
    )
    for content in (schema, architecture, quickstart, dagster, decisions):
        for phrase in shared_phrases:
            assert phrase in content

    assert "raw crawler script source" in schema
    assert "raw validation payloads" in schema
    assert "Disabled/insufficient scripts are skipped except via counts/statuses" in schema
    assert "RunRequest" in dagster
    assert "run keys to prevent duplicate runs" in dagster
    assert "cursors manage progress for high-volume events" in dagster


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


def test_generated_crawler_automation_plan_route_uses_bounded_limit() -> None:
    schema = _read("docs/schema.md")
    quickstart = _read("docs/operator-quickstart.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")

    for content in (schema, quickstart, decisions):
        assert "`GET /api/generated-scripts/automation-plan?limit=20`" in content
        assert "default `limit=20`" in content
        assert "`limit + 1` probe" in content
        assert "candidate_limit" in content
        assert "candidate_count" in content
        assert "candidate_total_count" in content
        assert "candidate_truncated" in content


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


def test_schema_doc_documents_frontier_lease_table() -> None:
    schema = _read("docs/schema.md")

    assert "frontier_leases" in schema
    assert "frontier_result_commits" in schema
    assert "uq_frontier_result_commits_commit_key" in schema
    assert "ix_frontier_result_commits_lease_attempt_url_status" in schema
    assert "frontier-result-commit-ledger-entry-v1" in schema
    assert "ledger_status=already_recorded" in schema
    assert "INSERT ... ON CONFLICT DO NOTHING RETURNING id" in schema
    assert "not_atomic_database_upsert" in schema
    assert "非 PostgreSQL / mock fallback" in schema
    assert "not_frontier_result_commit_ledger_write" in schema
    assert "lease_token" in schema
    assert "expires_at" in schema
    assert "finished_at" in schema
    assert "lease_expired" in schema
    assert "GET /api/frontier/lease-health-profile" in schema
    assert "lease_sample_truncated" in schema
    assert "in-process background maintenance" in schema
    assert "没有后台 reclaim scheduler" not in schema


def test_requirements_docs_explain_urls_vs_frontier_state_split() -> None:
    requirements = _read("docs/requirements-and-framework.md")

    assert "urls 表保留 URL 身份与最新抓取摘要" in requirements
    assert "apex_domains 表保留域名健康、冷却和预算状态" in requirements
    assert "topic_frontier_states" in requirements
    assert "不是持久化队列表" in requirements


def test_schema_docs_document_topic_frontier_state_table() -> None:
    schema = _read("docs/schema.md")
    old_delegate_limit = "delegates_" "single_row_claim"
    old_delegate_text = "单行 claim 委托"

    assert "topic_frontier_states" in schema
    assert "单 topic frontier 的持久调度状态表" in schema
    assert "url_id" in schema
    assert "crawl_status" in schema
    assert "priority_score" in schema
    assert "topic_score" in schema
    assert "uncertainty_score" in schema
    assert "suppression_reason" in schema
    assert "retry_after" in schema
    assert "revisit_after" in schema
    assert "next_eligible_at" in schema
    assert "ix_topic_frontier_states_status_next_eligible_priority" in schema
    assert "0032" in schema
    assert "selected_count" in schema
    assert "frontier_host_partition()" in schema
    assert "frontier_worker_assignment()" in schema
    assert "ubicrawler-inspired-frontier-host-partition-v1" in schema
    assert "ubicrawler-inspired-frontier-worker-assignment-v1" in schema
    assert "partition_count" in schema
    assert "ring_version" in schema
    assert "worker_set_hash" in schema
    assert "highest-random-weight" in schema
    assert "GET /api/frontier/worker-rebalance-plan" in schema
    assert "rendezvous-ubicrawler-inspired-frontier-worker-rebalance-plan-v1" in schema
    assert "moved_host_sample_limit" in schema
    assert "moved_host_sample_count" in schema
    assert "moved_host_samples_truncated" in schema
    assert "moved host / URL count" in schema
    assert "刚好等于 limit 时不标记截断" in schema
    assert "not_worker_lease" in schema
    assert "not_frontier_claim" in schema
    assert "worker_lease_generation" in schema
    assert "`worker_id` 会在 API 和 service 边界去除首尾空白" in schema
    assert "worker_claim_evidence" in schema
    assert "kubernetes-inspired-ready-queue-worker-claim-v1" in schema
    assert "worker_shard_filter_evidence" in schema
    assert "kubernetes-inspired-ready-queue-worker-shard-filter-v1" in schema
    assert "POST /api/frontier/worker-tick" in schema
    assert "FrontierRunner.frontier_worker_tick()" in schema
    assert "kubernetes-inspired-frontier-worker-tick-v1" in schema
    assert "WEBARCHIVER_FRONTIER_WORKER_TICK_INTERVAL_SECONDS" in schema
    assert "WEBARCHIVER_FRONTIER_WORKER_TICK_ASSIGNMENTS" in schema
    assert "python3 -m webarchiver.main frontier-worker-daemon --worker-id worker-a --shard-id 7" in schema
    assert "compose profile `frontier-worker`" in schema
    assert "frontier-worker-daemon-run-v1" in schema
    assert "single_process_worker_daemon" in schema
    assert "requires_explicit_shard_assignment" in schema
    assert "not_distributed_worker_cluster" in schema
    assert "not_auto_rebalance" in schema
    assert "not_exactly_once_worker_runtime" in schema
    assert "python3 -m webarchiver.main background-maintenance-daemon" in schema
    assert "compose profile `background-maintenance`" in schema
    assert "background-maintenance-daemon-run-v1" in schema
    assert "single_process_background_maintenance_daemon" in schema
    assert "reuses_background_maintenance_service_loops" in schema
    assert "--respect-enabled-env" in schema
    assert "--max-run-seconds 0" in schema
    assert "python3 -m webarchiver.main generated-site-crawler-schedule-worker-daemon --worker-id site-worker-a" in schema
    assert "compose profile `generated-site-crawler-schedule-worker`" in schema
    assert "GeneratedSiteCrawlerService.schedule_worker_tick()" in schema
    assert "generated-site-crawler-schedule-worker-daemon-run-v1" in schema
    assert "single_process_generated_site_crawler_schedule_worker_daemon" in schema
    assert "claim_and_plan_only" in schema
    assert "--complete-blocked-plan" in schema
    assert "--launch-ready-plan-crawl-job" in schema
    assert "--enqueue-ready-plan-seeds" in schema
    assert "--advance-terminal-cursor" in schema
    assert "blocked_plan_completion_count_total" in schema
    assert "ready_plan_crawl_job_count_total" in schema
    assert "ready_plan_seed_enqueue_count_total" in schema
    assert "schedule_cursor_advancement_count_total" in schema
    assert "generated-site-crawler-crawl-job-seed-ready-queue-enqueue-v1" in schema
    assert "generated-site-crawler-schedule-ready-plan-crawl-job-launch-v1" in schema
    assert "GET /api/generated-scripts/site-crawlers/{crawler_id}/frontier-result-handoff-profile" in schema
    assert "generated-site-crawler-frontier-result-handoff-profile-v1" in schema
    assert "payload_writer_ready_count" in schema
    assert "frontier_crawl_job_launch_only" in schema
    assert "ready_queue_materialization_only" in schema
    assert "cursor_advancement_gate_only" in schema
    assert "blocked_plan_completion_only" in schema
    assert "not_generated_automation_worker_cluster" in schema
    assert "--visibility-timeout-seconds" in schema
    assert "--max-ticks 1" in schema
    assert "WEBARCHIVER_BRANCH_YIELD_RECOMPUTE_INTERVAL_SECONDS" in schema
    assert "background_maintenance.branch_yield_recompute" in schema
    assert "BackgroundMaintenanceService.tick_branch_yield_recompute()" in schema
    assert "background-maintenance:branch-yield-recompute" in schema
    assert "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_ENQUEUE_INTERVAL_SECONDS" in schema
    assert "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_ENQUEUE_BATCH_SIZE" in schema
    assert "background_maintenance.generated_site_crawler_schedule_enqueue" in schema
    assert "BackgroundMaintenanceService.tick_generated_site_crawler_schedule_enqueue()" in schema
    assert "GeneratedSiteCrawlerService.record_due_schedule_requests()" in schema
    assert "background-maintenance:generated-site-crawler-schedule-enqueue" in schema
    assert "不执行 crawler、不 claim worker、不 complete request、不推进 cursor" in schema
    assert "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCE_INTERVAL_SECONDS" in schema
    assert "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCE_BATCH_SIZE" in schema
    assert "background_maintenance.generated_site_crawler_schedule_cursor_advance" in schema
    assert "BackgroundMaintenanceService.tick_generated_site_crawler_schedule_cursor_advance()" in schema
    assert "GeneratedSiteCrawlerService.advance_terminal_schedule_cursors()" in schema
    assert "generated-site-crawler-schedule-cursor-maintenance-tick-v1" in schema
    assert "schedule_cursor_processed_at" in schema
    assert "ix_generated_crawler_automation_requests_site_schedule_cursor" in schema
    assert "cursor_advancement_gate_only" in schema
    assert "background-maintenance:generated-site-crawler-schedule-cursor-advance" in schema
    assert "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_INTERVAL_SECONDS" in schema
    assert "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_BATCH_SIZE" in schema
    assert "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_MAX_STALLED_COUNT" in schema
    assert "background_maintenance.generated_crawler_automation_stale_reclaim" in schema
    assert "BackgroundMaintenanceService.tick_generated_crawler_automation_stale_reclaim()" in schema
    assert "GeneratedScriptRunService.reclaim_stale_generated_crawler_automation_requests()" in schema
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS" in schema
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE" in schema
    assert "background_maintenance.generated_payload_worker_lease_expire_stale" in schema
    assert "BackgroundMaintenanceService.tick_generated_payload_worker_lease_expire_stale()" in schema
    assert "background-maintenance:generated-payload-worker-lease-expire-stale" in schema
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_INTERVAL_SECONDS" in schema
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_BATCH_SIZE" in schema
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS" in schema
    assert "background_maintenance.generated_payload_work_item_reclaim" in schema
    assert "BackgroundMaintenanceService.tick_generated_payload_work_item_reclaim()" in schema
    assert "background-maintenance:generated-payload-work-item-reclaim" in schema
    assert "generated-site-crawler-payload-extraction-worker-fleet-profile-v1" in schema
    assert "payload_extraction_worker_fleet_profile()" in schema
    assert "payload-extraction-worker-fleet-profile" in schema
    assert "scaling_recommendation" in schema
    assert "background-maintenance:generated-crawler-automation-stale-reclaim" in schema
    assert "WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_INTERVAL_SECONDS" in schema
    assert "WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_BATCH_SIZE" in schema
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_INTERVAL_SECONDS" in schema
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_BATCH_SIZE" in schema
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS" in schema
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS" in schema
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE" in schema
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_INTERVAL_SECONDS" in schema
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_LIMIT" in schema
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_EXPIRING_SOON_SECONDS" in schema
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_HEARTBEAT_STALE_AFTER_SECONDS" in schema
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_TARGET_READY_BACKLOG_PER_WORKER" in schema
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_MAX_RECOMMENDED_WORKER_COUNT" in schema
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_WORKER_GROUP" in schema
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_FORCE_RECORD" in schema
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_INTERVAL_SECONDS" in schema
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECOMMENDATION_LIMIT" in schema
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_MIN_WORKER_COUNT" in schema
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_MAX_WORKER_COUNT" in schema
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_WORKER_GROUP" in schema
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_FORCE_RECORD" in schema
    assert "background_maintenance.search_index_coverage_repair" in schema
    assert "background_maintenance.search_index_work_item_reclaim" in schema
    assert "background_maintenance.search_index_worker_lease_expire_stale" in schema
    assert "background_maintenance.search_index_worker_fleet_recommendation_record" in schema
    assert "background_maintenance.search_index_worker_fleet_target_record" in schema
    assert "BackgroundMaintenanceService.tick_search_index_coverage_repair()" in schema
    assert "BackgroundMaintenanceService.tick_search_index_work_item_reclaim()" in schema
    assert "BackgroundMaintenanceService.tick_search_index_worker_lease_expire_stale()" in schema
    assert "BackgroundMaintenanceService.tick_search_index_worker_fleet_recommendation_record()" in schema
    assert "BackgroundMaintenanceService.tick_search_index_worker_fleet_target_record()" in schema
    assert "expire_stale_search_index_worker_leases()" in schema
    assert "background-maintenance:search-index-coverage-repair" in schema
    assert "background-maintenance:search-index-work-item-reclaim" in schema
    assert "background-maintenance:search-index-worker-lease-expire-stale" in schema
    assert "background-maintenance:search-index-worker-fleet-recommendation-record" in schema
    assert "background-maintenance:search-index-worker-fleet-target-record" in schema
    assert "--max-work-items-per-tick" in schema
    assert "bounded_search_index_work_items_per_tick" in schema
    assert "search-index-work-queue-alert-profile" in schema
    assert "GET /api/search/work-queue-alert-profile" in schema
    assert "search-index-work-queue-alert-profile-v1" in schema
    assert "bounded_search_index_work_queue_alert_profile" in schema
    assert "search-index-work-item-heartbeat" in schema
    assert "POST /api/search/work-item-heartbeat" in schema
    assert "search-index-work-item-heartbeat-v1" in schema
    assert "heartbeat_search_index_work_item()" in schema
    assert "search-index-work-item-worker-fleet-profile" in schema
    assert "GET /api/search/work-item-worker-fleet-profile" in schema
    assert "search-index-work-item-worker-fleet-profile-v1" in schema
    assert "search_index_work_item_worker_fleet_profile()" in schema
    assert "search-index-work-item-worker-fleet-recommendation-record" in schema
    assert "POST /api/search/work-item-worker-fleet-recommendation-record" in schema
    assert "search-index-work-item-worker-fleet-recommendation-record-v1" in schema
    assert "record_search_index_work_item_worker_fleet_recommendation()" in schema
    assert "search-index-worker-fleet-recommendation-profile" in schema
    assert "GET /api/search/work-item-worker-fleet-recommendation-profile" in schema
    assert "search-index-worker-fleet-recommendation-ledger-profile-v1" in schema
    assert "search_index_worker_fleet_recommendation_profile()" in schema
    assert "search-index-worker-fleet-recommendation-compact-v1" in schema
    assert "search_index_worker_fleet_recommendations" in schema
    assert "search-index-worker-fleet-target-record" in schema
    assert "POST /api/search/worker-fleet-target-record" in schema
    assert "search-index-worker-fleet-target-record-v1" in schema
    assert "record_search_index_worker_fleet_target()" in schema
    assert "search-index-worker-fleet-target-profile" in schema
    assert "GET /api/search/worker-fleet-target-profile" in schema
    assert "search-index-worker-fleet-target-profile-v1" in schema
    assert "search_index_worker_fleet_target_profile()" in schema
    assert "search-index-worker-fleet-target-compact-v1" in schema
    assert "search_index_worker_fleet_targets" in schema
    assert "search-index-worker-fleet-target-claim-next" in schema
    assert "POST /api/search/worker-fleet-target-claim-next" in schema
    assert "search-index-worker-fleet-target-claim-next-v1" in schema
    assert "claim_next_search_index_worker_fleet_target()" in schema
    assert "search-index-worker-fleet-target-complete" in schema
    assert "POST /api/search/worker-fleet-target-complete" in schema
    assert "search-index-worker-fleet-target-completion-v1" in schema
    assert "complete_search_index_worker_fleet_target()" in schema
    assert "bounded_search_index_work_item_worker_fleet_profile" in schema
    assert "search_index_worker_fleet_recommendation_ledger" in schema
    assert "bounded_search_index_worker_fleet_recommendation" in schema
    assert "durable_recommendation_only" in schema
    assert "metadata_only_worker_fleet_recommendation_ledger_scan" in schema
    assert "search_index_worker_fleet_target_ledger" in schema
    assert "bounded_search_index_worker_fleet_target" in schema
    assert "search_index_worker_fleet_target_claim_next" in schema
    assert "target_completion_only" in schema
    assert "target_claim_token_returned_once" in schema
    assert "claim_token_hash_only_persisted" in schema
    assert "claim_token_hash_only_verified" in schema
    assert "orchestrator_id_hash_only_persisted" in schema
    assert "orchestrator_id_hash_only_verified" in schema
    assert "external_orchestrator_consumption_protocol" in schema
    assert "external_orchestrator_result_recorded" in schema
    assert "orchestrator_handoff_only" in schema
    assert "durable_target_only" in schema
    assert "not_kubernetes_api_call" in schema
    assert "search-index-worker-fleet-target-kubernetes-scale-readiness-profile" in schema
    assert "search_index_worker_fleet_target_kubernetes_scale_readiness_profile()" in schema
    assert "search-index-worker-fleet-target-kubernetes-scale-readiness-profile-v1" in schema
    assert "search-index-worker-fleet-target-kubernetes-scale-rbac-check" in schema
    assert "check_search_index_worker_fleet_target_kubernetes_scale_rbac()" in schema
    assert "search-index-worker-fleet-target-kubernetes-scale-rbac-check-v1" in schema
    assert "search-index-worker-fleet-target-kubernetes-scale-current-profile" in schema
    assert "search_index_worker_fleet_target_kubernetes_scale_current_profile()" in schema
    assert "search-index-worker-fleet-target-kubernetes-scale-current-profile-v1" in schema
    assert "kubernetes_scale_subresource_get_only" in schema
    assert "scale_observation_only" in schema
    assert "search-index-worker-fleet-target-kubernetes-scale-reconciliation-profile" in schema
    assert "search_index_worker_fleet_target_kubernetes_scale_reconciliation_profile()" in schema
    assert "search-index-worker-fleet-target-kubernetes-scale-reconciliation-profile-v1" in schema
    assert "kubernetes_scale_reconciliation_profile" in schema
    assert "hpa_control_loop_evidence_only" in schema
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-profile" in schema
    assert "search_index_worker_fleet_target_kubernetes_scale_control_loop_profile()" in schema
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-profile-v1" in schema
    assert "kubernetes_scale_control_loop_profile" in schema
    assert "evidence_only_control_loop" in schema
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-apply" in schema
    assert "search_index_worker_fleet_target_kubernetes_scale_control_loop_apply()" in schema
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-apply-v1" in schema
    assert "kubernetes_scale_control_loop_apply" in schema
    assert "single_shot_kubernetes_scale_patch_executor" in schema
    assert "--apply-kubernetes-control-loop-scale" in schema
    assert "apply_search_index_worker_fleet_target_kubernetes_scale_control_loop()" in schema
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-target-apply-v1" in schema
    assert "target_ledger_control_loop_apply" in schema
    assert "--advisory-lock-key" in schema
    assert "skipped_advisory_lock_busy" in schema
    assert "advisory_lock.key_hash_prefix" in schema
    assert "postgres_transaction_advisory_lock_guard" in schema
    assert "advisory_lock_only" in schema
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-daemon" in schema
    assert "run_search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon()" in schema
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-daemon-run-v1" in schema
    assert "single_process_kubernetes_scale_control_loop_daemon" in schema
    assert "uses_single_shot_kubernetes_scale_patch_executor" in schema
    assert "SelfSubjectAccessReview" in schema
    assert "--kubernetes-bearer-token-file" in schema
    assert "kubernetes_bearer_token_source" in schema
    assert "mounted_bearer_token_file_supported" in schema
    assert "raw_bearer_token_file_path_returned" in schema
    assert "kubernetes_self_subject_access_review_only" in schema
    assert "authorization_check_only" in schema
    assert "not_subject_access_review_for_other_user" in schema
    assert "required_kubernetes_rbac" in schema
    assert "local_configuration_only" in schema
    assert "does_not_call_kubernetes_api" in schema
    assert "not_subject_access_review" in schema
    assert "not_secret_manager" in schema
    assert "not_hpa_adapter" in schema
    assert "not_worker_process_mutation" in schema
    assert "metadata_only_worker_fleet_profile" in schema
    assert "search-index-worker-lease-acquire" in schema
    assert "search-index-worker-lease-renew" in schema
    assert "search-index-worker-lease-release" in schema
    assert "search-index-worker-lease-expire-stale" in schema
    assert "search-index-worker-lease-liveness-profile" in schema
    assert "POST /api/search/worker-lease-acquire" in schema
    assert "POST /api/search/worker-lease-renew" in schema
    assert "POST /api/search/worker-lease-release" in schema
    assert "POST /api/search/worker-lease-expire-stale" in schema
    assert "GET /api/search/worker-lease-liveness-profile" in schema
    assert "search-index-worker-lease-acquire-v1" in schema
    assert "search-index-worker-lease-renewal-v1" in schema
    assert "search-index-worker-lease-release-v1" in schema
    assert "search-index-worker-lease-expire-stale-v1" in schema
    assert "search-index-worker-lease-liveness-profile-v1" in schema
    assert "search_index_worker_leases" in schema
    assert "worker_lease_enabled" in schema
    assert "worker_lease_generation" in schema
    assert "worker_lease_acquire_count_total" in schema
    assert "worker_lease_renewal_count_total" in schema
    assert "worker_lease_renewal_not_active_count_total" in schema
    assert "worker_lease_release_count_total" in schema
    assert "worker_lease_release_not_active_count_total" in schema
    assert "worker_lease_release_error_count_total" in schema
    assert "worker_lease_renewal_before_tick" in schema
    assert "worker_lease_reacquire_when_not_active" in schema
    assert "worker_lease_release_on_shutdown" in schema
    assert "worker_lease_release_best_effort" in schema
    assert "worker_lease_does_not_replace_work_item_claim" in schema
    assert "bounded_search_index_worker_lease_expire_stale" in schema
    assert "worker_lease_observed_worker_count" in schema
    assert "worker_lease_active_worker_count" in schema
    assert "worker_lease_expiring_soon_worker_count" in schema
    assert "worker_lease_expired_active_worker_count" in schema
    assert "worker_lease_liveness_counts" in schema
    assert "worker_lease_status_counts" in schema
    assert "worker_observation_sources" in schema
    assert "metadata_only_search_index_worker_lease_liveness_profile" in schema
    assert "bounded_search_index_worker_lease_scan" in schema
    assert "derived_from_search_index_worker_lease_liveness_profile" in schema
    assert "search_index_worker_lease_liveness_only" in schema
    assert "not_work_item_claim" in schema
    assert "raw_worker_ids_not_returned" in schema
    assert "not_worker_membership_registry" in schema
    assert "not_autoscaler" in schema
    assert "search_index_alert_notifications" in schema
    assert "search-index-work-item-alert-notification-enqueue" in schema
    assert "search-index-work-item-alert-notification-deliver-next" in schema
    assert "search-index-work-item-alert-notification-delivery-daemon" in schema
    assert "search-index-work-item-alert-notification-enqueue-v1" in schema
    assert "search-index-work-item-alert-notification-delivery-v1" in schema
    assert "search-index-work-item-alert-notification-delivery-daemon-run-v1" in schema
    assert "search-index-work-item-alert-notification-queue-profile" in schema
    assert "GET /api/search/work-item-alert-notification-queue-profile" in schema
    assert "search-index-alert-notification-queue-profile-v1" in schema
    assert "bounded_search_index_alert_notification_queue_profile" in schema
    assert "metadata_only_notification_queue_sample" in schema
    assert "raw_webhook_urls_not_returned" in schema
    assert "webhook_url_hash_only_persisted" in schema
    assert "not_raw_webhook_url_store" in schema
    assert "single_process_search_index_alert_notification_delivery_daemon" in schema
    assert "bounded_search_index_alert_notifications_per_tick" in schema
    assert "0060：新增 `search_index_alert_notifications`" in schema
    assert "0061：新增 `search_index_worker_leases`" in schema
    assert "0062：新增 `search_index_worker_fleet_recommendations`" in schema
    assert "0063：新增 `search_index_worker_fleet_targets`" in schema
    assert "0064：新增 `search_index_worker_fleet_targets` 的 external orchestrator claim/completion metadata" in schema
    assert "claim_token_required" in schema
    assert "claim_token_hash_only_verified" in schema
    assert "claim_token_hash_only_persisted" in schema
    assert "heartbeat_metadata_only" in schema
    assert "search-index-work-item-reclaim" in schema
    assert "POST /api/search/work-item-reclaim" in schema
    assert "search-index-work-item-expired-claim-reclaim-v1" in schema
    assert "bounded_search_index_work_item_expired_claim_reclaim" in schema
    assert "WEBARCHIVER_BACKGROUND_MAINTENANCE_ADVISORY_LOCKS_ENABLED" in schema
    assert "pg_try_advisory_xact_lock" in schema
    assert "advisory_lock.skipped_count" in schema
    assert "advisory_lock.last_acquired" in schema
    assert "不是 leader election" in schema
    assert "worker_id:shard_id:worker_lease_generation[:crawl_job_id]" in schema
    assert "BackgroundMaintenanceService.tick_frontier_worker()" in schema
    assert "不会自动 acquire worker lease、rebalance shard 或执行 leader election" in schema
    assert "没有 assignment 时 `background_maintenance.frontier_worker_tick.status=disabled`" in schema
    assert "not_background_worker_daemon" in schema
    assert "not_leader_election" in schema
    assert "ix_frontier_worker_leases_worker_generation_status_expires" in schema
    assert "GET /api/frontier/worker-leases/liveness-profile" in schema
    assert "kubernetes-inspired-frontier-worker-lease-liveness-profile-v1" in schema
    assert "raw_worker_identity_not_returned" in schema
    assert "not_worker_process_probe" in schema
    assert (
        "| `frontier_worker_leases` | 是 | worker/shard runtime lease holder generation；"
        "`ix_frontier_worker_leases_worker_generation_status_expires` 支持 worker-bound claim-next owned shard lookup |"
        in schema
    )
    assert "claim-next 会先按 worker active lease 拥有的 shard 缩小 ready row scan" in schema
    assert "GET /api/frontier/ready-queue/claim-preview" in schema
    assert "preview_truncated" in schema
    assert "bounded_preview" in schema
    assert "claim_order_policy.profile=cassandra-rocksdb-inspired-frontier-ready-queue-claim-order-v1" in schema
    assert "single_shard_hot_key_order" in schema
    assert "global_ready_bucket_topic_order" in schema
    assert "ix_frontier_ready_queue_global_topic_claim_ordering" in schema
    assert "shard_id_tie_breaker_only_to_avoid_low_shard_bias" in schema
    assert "GET /api/frontier/scope-profile" in schema
    assert "heritrix-inspired-frontier-scope-profile-v1" in schema
    assert "scope_decision_counts" in schema
    assert "not_scope_enforcement" in schema
    assert "not_site_specific_sheet_runtime" in schema
    assert "GET /api/frontier/crawl-trap-pressure-profile" in schema
    assert "bubing-heritrix-inspired-frontier-crawl-trap-pressure-profile-v1" in schema
    assert "trap_signal_profiles" in schema
    assert "crawl_trap_evidence_not_topic_negative_label" in schema
    assert "not_trap_classifier_training" in schema
    assert "not_topic_relevance_label" in schema
    assert "not_auto_suppression_update" in schema
    assert "POST /api/frontier/ready-queue/reconcile" in schema
    assert "kafka-inspired-frontier-ready-queue-reconciliation-v1" in schema
    assert "reconcile_frontier_ready_queue()" in schema
    assert "mutated_row_count" in schema
    assert "stale_reason_counts" in schema
    assert "not_full_queue_reconciliation" in schema
    assert "not_queue_delete" in schema
    assert "limit + 1" in schema
    assert "claim-next 候选扫描也会使用 `SKIP LOCKED`" in schema
    assert "locked_candidate_claim" in schema
    assert old_delegate_limit not in schema
    assert old_delegate_text not in schema
    assert "worker-bound run-next 不会回退到 runtime projection fallback" in schema
    assert "require_ready_queue_worker_lease" in schema
    assert "ready queue worker lease policy" in schema
    assert "默认运行时仍兼容未提交 worker evidence 的 claim" in schema
    assert "WEBARCHIVER_FRONTIER_RUN_NEXT_ALLOW_RUNTIME_PROJECTION_FALLBACK=true" in schema
    assert "FrontierRunner(allow_runtime_projection_fallback=False)" in schema
    assert "FrontierRunner(allow_runtime_projection_fallback=True)" in schema
    assert "_run_next_from_projection_fallback()" in schema
    assert "API runtime 默认构造" in schema
    assert "legacy fallback opt-in" in schema
    assert "不是常驻 worker daemon、queue migration completion 或 exactly-once claim runtime" in schema
    assert "ready queue claim 尚未强制引用它" not in schema
    assert "ready queue claim 尚未强制绑定 worker lease" not in schema
    assert "mercator_host_locality_key()" in schema
    assert "mercator-inspired-host-locality-url-key-v1" in schema
    assert "frontier_locality_key" in schema
    assert "not_url_seen_store" in schema
    assert "frontier_url_seen_filter_plan()" in schema
    assert "GET /api/frontier/seen-filter-plan" in schema
    assert "redisbloom-rocksdb-inspired-url-seen-filter-plan-v1" in schema
    assert "frontier_tiered_seen_filter_plan()" in schema
    assert "GET /api/frontier/tiered-seen-filter-plan" in schema
    assert "ribbon-xor-inspired-frontier-tiered-seen-filter-plan-v1" in schema
    assert "sealed Ribbon / Xor / Binary fuse filter candidate segment sizing" in schema
    assert "dedupe_boundaries.authoritative_store_required=true" in schema
    assert "not_filter_builder" in schema
    assert "not_sealed_segment_writer" in schema
    assert "static_filters_require_rebuild_for_new_keys" in schema
    assert "GET /api/frontier/seen-filter-observation-profile" in schema
    assert "redisbloom-rocksdb-inspired-url-seen-observation-profile-v1" in schema
    assert "sample_coverage.truncated" in schema
    assert "top_duplicate_cluster_limit" in schema
    assert "top_duplicate_cluster_count" in schema
    assert "top_duplicate_cluster_truncated" in schema
    assert "false_positive_rate" in schema
    assert "bits_per_key" in schema
    assert "not_runtime_membership_check" in schema
    assert "false_positive_possible" in schema
    assert "frontier_cardinality_sketch_plan()" in schema
    assert "GET /api/frontier/cardinality-sketch-plan" in schema
    assert "datasketches-redis-inspired-frontier-cardinality-sketch-plan-v1" in schema
    assert "只聚合前 `limit` 条" in schema
    assert "relative_standard_error" in schema
    assert "recommended_lg_k" in schema
    assert "not_runtime_counter" in schema
    assert "not_deduplication_decision" in schema
    assert "frontier_state_log_compaction_plan()" in schema
    assert "GET /api/frontier/state-log-compaction-plan" in schema
    assert "kafka-inspired-frontier-state-log-compaction-plan-v1" in schema
    assert "GET /api/frontier/checkpoint-recovery-readiness-profile" in schema
    assert "flink-delta-inspired-frontier-checkpoint-recovery-readiness-profile-v1" in schema
    assert "bounded_recent_attempts_only" in schema
    assert "not_checkpoint_writer" in schema
    assert "not_recovery_executor" in schema
    assert "raw_error_text_not_returned" in schema
    assert "keyed compacted latest frontier state" in schema
    assert "uncompacted_update_head" in schema
    assert "not_runtime_log" in schema
    assert "frontier_ready_bucket_scan_plan()" in schema
    assert "GET /api/frontier/ready-bucket-scan-plan" in schema
    assert "bigtable-cassandra-inspired-frontier-ready-bucket-scan-plan-v1" in schema
    assert "ready_bucket_seconds" in schema
    assert "expected_rows_per_ready_bucket_per_shard" in schema
    assert "not_runtime_queue_scan" in schema
    assert "0045：新增 `ix_frontier_ready_queue_global_topic_claim_ordering`" in schema
    assert "`claim_order_policy.profile=cassandra-rocksdb-inspired-frontier-ready-queue-claim-order-v1`" in schema
    assert "frontier_host_priority_bucket_plan()" in schema
    assert "GET /api/frontier/host-priority-bucket-plan" in schema
    assert "ubicrawler-cassandra-inspired-host-priority-bucket-plan-v1" in schema
    assert "compact_host_topic_priority_bucket_index" in schema
    assert "estimated_active_bucket_count" in schema
    assert "host_topic_priority_bucket_then_ready_row_lookup" in schema
    assert "not_runtime_priority_queue" in schema
    assert "not_host_budget_update" in schema
    assert "raw_page_text_not_returned" in schema
    assert "claim_locking_evidence.profile=postgres-skip-locked-ready-queue-claim-locking-v1" in schema
    assert "not_single_sql_dequeue_update" in schema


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
    assert "0056 新增 `frontier_attempt_cold_export_manifests`" in schema
    assert "| `crawl_jobs` | 是 | Frontier run control / crawl job 生命周期 |" in schema
    assert "| `frontier_attempts` | 是 | URL 选择、执行和反馈事实 |" in schema
    assert "| `frontier_result_commits` | 是 | unique `commit_key` result commit ledger；PostgreSQL terminal path 使用 `ON CONFLICT DO NOTHING`，仍不是完整 exactly-once worker side-effect commit |" in schema
    assert "| `frontier_attempt_cold_export_manifests` | 是 | terminal frontier attempt cold-export manifest ledger" in schema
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


def test_external_research_decision_doc_records_5_1_to_5_8_completion_audit() -> None:
    schema = _read("docs/schema.md")
    quickstart = _read("docs/operator-quickstart.md")
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    old_delegate_limit = "delegates_" "single_row_claim"
    old_delegate_text = "单行 claim 委托"
    old_delegated_text = "delegated " "single-row"

    assert "## 5A. 5.1-5.8 当前完成度审计" in decisions
    for item in ("5.1", "5.2", "5.3", "5.4", "5.5", "5.6", "5.7", "5.8"):
        assert f"| {item} |" in decisions
    assert "本轮补齐：host budget `status` 和 `cooldown_until` 已参与 `run_next()` capacity 判断" in decisions
    assert "本轮补齐：frontier projection 会读取 active `TopicScorerVersion`" in decisions
    assert "`TopicLearningService.create_learning_run()` 和 `recompute_branch_yield_metrics()`" in decisions
    assert "学习运行和 branch-yield 重算不再默认固定回 `topic-link-rule-v1`" in decisions
    assert "`GET /api/topic-review/scorer-maintenance-profile`" in decisions
    assert "`evidently-river-inspired-topic-scorer-maintenance-profile-v1`" in decisions
    assert "`create_learning_run_manual_review`" in decisions
    assert "test_topic_scorer_maintenance_profile_recommends_manual_learning_run_for_recent_drift" in decisions
    assert "配合 SKIP LOCKED 让 multi-worker 真正安全" not in decisions
    assert "ready-row 单行 claim 的 SKIP LOCKED 原子锁定" in decisions
    assert "claim-next 候选扫描也会使用 `SKIP LOCKED`" in decisions
    assert "claim_locking_evidence.profile=postgres-skip-locked-ready-queue-claim-locking-v1" in decisions
    assert "locked_candidate_claim" in decisions
    assert old_delegate_limit not in decisions
    assert old_delegate_text not in decisions
    assert old_delegated_text not in decisions
    assert "run-next-from-ready-queue 路径的执行结果 limitations 仍保留 `not_skip_locked`" not in decisions
    assert "candidate 参数和 baseline evaluation 也会继承 active scorer 的 weights/thresholds" in decisions
    assert "本轮继续补齐：baseline script topic link observation scoring" in decisions
    assert "`topic_link_edges` 紧凑 source -> target URL-ID 聚合" in decisions
    assert "`TopicLinkEdge`" in decisions
    assert "GET /api/topic-review/topic-link-arc-stream" in decisions
    assert "GET /api/topic-review/topic-graph-host-domain-feature-profile" in decisions
    assert "test_build_topic_graph_host_domain_feature_profile_summarizes_aggregates_without_raw_keys" in decisions
    assert "test_topic_review_topic_graph_host_domain_feature_profile_endpoint_delegates_to_graph_helper" in decisions
    assert "test_topic_review_topic_link_arc_stream_endpoint_delegates_to_graph_helper" in decisions
    assert "test_topic_review_topic_link_arc_stream_rejects_partial_cursor" in decisions
    assert "本轮补齐：frontier strategy 已从裸字符串提升为版本化 descriptor" in decisions
    assert "DOM context 负向 evidence" in decisions
    assert "`boilerplate_region_penalty`" in decisions
    assert "`feature_log`" in decisions
    assert "same_domain、likely_content_path、looks_like_trap、dom_region、source_page_score" in decisions
    assert "training example features" in decisions
    assert "GET /api/topic-review/feature-log-capacity-plan" in decisions
    assert "vespa-river-inspired-topic-feature-log-capacity-plan-v1" in decisions
    assert "estimated_feature_row_count" in decisions
    assert "not_runtime_feature_store" in decisions
    assert "raw_page_text_not_returned" in decisions
    assert "apache-solr-ltr/README.md" in decisions
    assert "GET /api/topic-review/frontier-ltr-feature-store-profile" in decisions
    assert "solr-ltr-inspired-frontier-feature-store-profile-v1" in decisions
    assert "raw_like_feature_name_count" in decisions
    assert "not_runtime_frontier_rerank" in decisions
    assert "test_frontier_ltr_feature_store_profile_summarizes_feature_logs_without_raw_urls" in decisions
    assert "GET /api/topic-review/scorer-feature-cache-plan" in decisions
    assert "vespa-rocksdb-inspired-topic-scorer-feature-cache-plan-v1" in decisions
    assert "topic_scorer_feature_cache_plan()" in decisions
    assert "estimated_cache_miss_count_per_day" in decisions
    assert "bounded_feature_cache_read_before_topic_scoring" in decisions
    assert "not_frontier_claim" in decisions
    assert "GET /api/topic-review/topic-embedding-capacity-plan" in decisions
    assert "pgvector-inspired-topic-embedding-capacity-plan-v1" in decisions
    assert "topic_embedding_capacity_plan()" in decisions
    assert "estimated_retained_vector_count" in decisions
    assert "embedding_model_version_required=true" in decisions
    assert "capture_search_documents" in decisions
    assert "topic_centroids" in decisions
    assert "not_pgvector_extension_install" in decisions
    assert "not_embedding_model_runtime" in decisions
    assert "not_hnsw_index_creation" in decisions
    assert "not_runtime_vector_search" in decisions
    assert "test_topic_embedding_capacity_plan_sizes_pgvector_storage_without_raw_text" in decisions
    assert "test_topic_review_topic_embedding_capacity_plan_endpoint_returns_plan" in decisions
    assert "GET /api/topic-review/scorer-refresh-backlog-plan" in decisions
    assert "vespa-river-inspired-topic-scorer-refresh-backlog-plan-v1" in decisions
    assert "topic_scorer_refresh_backlog_plan()" in decisions
    assert "estimated_refresh_days_required" in decisions
    assert "future_refresh_worker_must_use_frontier_lease_or_queue_claim" in decisions
    assert "not_runtime_refresh_queue" in decisions
    assert "GET /api/topic-review/active-learning-sample-plan" in decisions
    assert "river-vowpal-inspired-topic-active-learning-sample-plan-v1" in decisions
    assert "topic_active_learning_sample_plan()" in decisions
    assert "uncertain_candidate_rate" in decisions
    assert "novelty_candidate_rate" in decisions
    assert "target_review_sample_rate" in decisions
    assert "deterministic_url_id_bucket_plus_score_priority" in decisions
    assert "GET /api/topic-review/active-learning-retention-plan" in decisions
    assert "river-label-studio-inspired-topic-active-learning-retention-plan-v1" in decisions
    assert "topic_active_learning_retention_plan()" in decisions
    assert "expected_candidate_count_per_day" in decisions
    assert "candidate_day_bucket_ttl_after_hot_retention" in decisions
    assert "not_candidate_delete_job" in decisions
    assert "GET /api/topic-review/active-learning-aging-pressure-plan" in decisions
    assert "river-label-studio-inspired-topic-active-learning-aging-pressure-plan-v1" in decisions
    assert "topic_active_learning_aging_pressure_plan()" in decisions
    assert "review_capacity_per_day" in decisions
    assert "recommended_candidate_acceptance_rate" in decisions
    assert "not_runtime_sampler" in decisions
    assert "GET /api/topic-review/frontier-shard-capacity-plan" in decisions
    assert "ubicrawler-rendezvous-cassandra-inspired-frontier-shard-capacity-plan-v1" in decisions
    assert "frontier_shard_capacity_plan()" in decisions
    assert "estimated_ready_queue_row_count" in decisions
    assert "worker_pressure" in decisions
    assert "not_runtime_queue_scan" in decisions
    assert "not_worker_rebalance_operation" in decisions
    assert "not_queue_table_creation" in decisions
    for content in (schema, quickstart):
        assert "GET /api/topic-review/frontier-ltr-feature-store-profile" in content
        assert "solr-ltr-inspired-frontier-feature-store-profile-v1" in content
        assert "raw_like_feature_name_count" in content
        assert "not_runtime_frontier_rerank" in content
        assert "raw_page_text_not_returned" in content
    for content in (schema, quickstart):
        assert "GET /api/topic-review/scorer-feature-cache-plan" in content
        assert "vespa-rocksdb-inspired-topic-scorer-feature-cache-plan-v1" in content
        assert "estimated_feature_cache_row_count" in content
        assert "estimated_cache_miss_count_per_day" in content
        assert "bounded_feature_cache_read_before_topic_scoring" in content
        assert "not_runtime_feature_store" in content
        assert "not_frontier_claim" in content
        assert "raw_page_text_not_returned" in content
    pgvector = _read("docs/external-project-research/pgvector/README.md")
    for content in (schema, quickstart, architecture, pgvector):
        assert "GET /api/topic-review/topic-embedding-capacity-plan" in content
        assert "pgvector-inspired-topic-embedding-capacity-plan-v1" in content
        assert "embedding_model_version_required" in content
        assert "capture_search_documents" in content
        assert "topic_centroids" in content
        assert "not_pgvector_extension_install" in content
        assert "not_embedding_model_runtime" in content
        assert "not_embedding_table_migration" in content
        assert "not_hnsw_index_creation" in content
        assert "not_runtime_vector_search" in content
        assert "not_semantic_deduplication_decision" in content
        assert "raw_page_text_not_returned" in content
    for content in (schema, quickstart):
        assert "GET /api/topic-review/scorer-refresh-backlog-plan" in content
        assert "vespa-river-inspired-topic-scorer-refresh-backlog-plan-v1" in content
        assert "estimated_stale_score_row_count" in content
        assert "estimated_refresh_days_required" in content
        assert "future_refresh_worker_must_use_frontier_lease_or_queue_claim" in content
        assert "not_runtime_refresh_queue" in content
        assert "not_frontier_claim" in content
        assert "raw_page_text_not_returned" in content
    for content in (schema, quickstart):
        assert "GET /api/topic-review/active-learning-retention-plan" in content
        assert "river-label-studio-inspired-topic-active-learning-retention-plan-v1" in content
        assert "estimated_hot_candidate_row_count" in content
        assert "candidate_day_bucket_ttl_after_hot_retention" in content
        assert "not_runtime_review_queue" in content
        assert "not_candidate_delete_job" in content
        assert "raw_page_text_not_returned" in content
    for content in (schema, quickstart):
        assert "GET /api/topic-review/active-learning-aging-pressure-plan" in content
        assert "river-label-studio-inspired-topic-active-learning-aging-pressure-plan-v1" in content
        assert "estimated_unreviewed_aging_count" in content
        assert "recommended_candidate_acceptance_rate" in content
        assert "not_runtime_sampler" in content
        assert "not_candidate_delete_job" in content
        assert "raw_page_text_not_returned" in content
    for content in (schema, quickstart):
        assert "GET /api/topic-review/frontier-shard-capacity-plan" in content
        assert "ubicrawler-rendezvous-cassandra-inspired-frontier-shard-capacity-plan-v1" in content
        assert "estimated_ready_queue_row_count" in content
        assert "worker_pressure" in content
        assert "not_runtime_queue_scan" in content
        assert "not_worker_rebalance_operation" in content
        assert "not_queue_table_creation" in content
    assert "not_runtime_sampler" in decisions
    assert "not_review_queue_table" in decisions
    assert "feature_log_coverage_rate" in decisions
    assert "feature_log_coverage_status" in decisions
    assert "matched_signal_counts" in decisions
    assert "topic-learning-deterministic-holdout-v1" in decisions
    assert "`training_validation_split" in decisions
    assert "`model_ops_summary.validation_holdout`" in decisions
    assert "`not_time_based_backtest`" in decisions
    assert "test_create_learning_run_reports_deterministic_train_validation_split" in decisions
    assert "test_list_scorer_versions_model_ops_summary_includes_validation_holdout" in decisions
    assert "`nav`、`aside`、`sidebar`、`related`、`comment`" in decisions
    assert "本轮补齐：host budget `rolling_yield_score` 已参与 effective concurrency" in decisions
    assert "本轮补齐：run-next 成功路径会用实际执行耗时更新 `rolling_latency_ms`" in decisions
    assert "本轮继续补齐：host budget `rolling_latency_ms` 已参与 effective concurrency" in decisions
    assert "本轮继续补齐：慢成功会写入 host budget cooldown" in decisions
    assert "本轮继续补齐：pacing 阈值已进入 frontier strategy descriptor" in decisions
    assert "本轮继续补齐：host 级 branch yield metric 会同步到 `HostBudgetState.rolling_yield_score`" in decisions
    assert "本轮继续补齐：frontier ranking 会同时消费 host 和 path signature branch yield" in decisions
    assert "test_project_frontier_applies_path_signature_branch_yield_within_same_host" in decisions
    assert "test_project_frontier_caps_combined_host_and_path_branch_yield_adjustment" in decisions
    assert "本轮继续补齐：极低 rolling yield 会写入 host budget cooldown" in decisions
    assert "本轮继续补齐：`frontier_strategy_versions` 已成为数据库一等对象" in decisions
    assert "descriptor_validation" in decisions
    assert "strategy.runtime_resolution" in decisions
    assert "invalid_active_descriptor" in decisions
    assert "test_next_decision_invalid_active_strategy_clears_stale_runtime_strategy" in decisions
    assert "本轮继续补齐：frontier strategy list / candidate creation / activation API 已建立" in decisions
    assert "frontier_strategy_manually_activated" in decisions
    assert "POST /api/frontier/strategy-scorecard" in decisions
    assert "historical outcome scorecard" in decisions
    assert "discovery-yield metrics" in decisions
    assert "discovery_hit_rate" in decisions
    assert "mean_discovered_url_count" in decisions
    assert "yield evidence coverage counts" in decisions
    assert "evidence_coverage.profile=frontier-strategy-scorecard-evidence-coverage-v1" in decisions
    assert "`evidence_gaps`" in decisions
    assert "missing_attempts 大于 0" in decisions
    assert "`coverage_rate`" in decisions
    assert "discovery_evidence_attempts" in decisions
    assert "saved_information_summary_attempts" in decisions
    assert "search_index_matchable_attempts" in decisions
    assert "saved-information yield metrics" in decisions
    assert "saved_information_hit_rate" in decisions
    assert "mean_saved_record_count" in decisions
    assert "mean_structured_field_count" in decisions
    assert "record_identity_evidence" in decisions
    assert "airbyte-singer-inspired-saved-record-identity-v1" in decisions
    assert "cursor_value_digest_preview_limit" in decisions
    assert "cursor_value_digest_preview_count" in decisions
    assert "saved_identity_evidence_hit_rate" in decisions
    assert "mean_saved_identity_digest_count" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_summarizes_saved_record_identity_evidence" in decisions
    assert "search-index yield metrics" in decisions
    assert "search_index_hit_rate" in decisions
    assert "mean_search_index_document_count" in decisions
    assert "readable_search_index_hit_rate" in decisions
    assert "mean_readable_search_index_document_count" in decisions
    assert "low_noise_search_index_hit_rate" in decisions
    assert "mean_low_noise_search_index_document_count" in decisions
    assert "quality_yield_policy.low_noise_template_noise_ratio_max=0.25" in decisions
    assert "quality_yield_policy.readable_search_index_signal=readability_signal.is_probably_readable" in decisions
    assert "`shadow_replay` selected-only score comparison" in decisions
    assert "decision_json.candidate_snapshot" in decisions
    assert "candidate_snapshot_replay" in decisions
    assert "total_decisions" in decisions
    assert "replay_coverage_rate" in decisions
    assert "skipped_decision_rate" in decisions
    assert "baseline_selected_url_change_rate" in decisions
    assert "candidate_selected_url_change_rate" in decisions
    assert "changed_decision_rate" in decisions
    assert "unchanged_decision_rate" in decisions
    assert "mean_top_score_delta" in decisions
    assert "去除首尾空白" in decisions
    assert "canonical key 比较" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_compares_snapshot_urls_by_canonical_key" in decisions
    assert "missing_selected_url" in decisions
    assert "非空白 live selected URL" in decisions
    assert "non_fetchable_selected_url" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_treats_non_fetchable_selected_url_as_incomplete_replay" in decisions
    assert "malformed HTTP(S) URL" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_treats_malformed_selected_url_as_incomplete_replay" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_ignores_malformed_snapshot_item_urls" in decisions
    assert "malformed_candidate_snapshot_items" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_treats_malformed_snapshot_items_as_incomplete_replay" in decisions
    assert "no_selectable_candidate_snapshot_items" in decisions
    assert "绝对 HTTP(S) URL" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_ignores_non_fetchable_snapshot_item_urls" in decisions
    assert "snapshot item status" in decisions
    assert "去除首尾空白并小写化" in decisions
    assert "`queued` / `retry` / `revisit`" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_ignores_non_selectable_snapshot_statuses" in decisions
    assert "空白 `suppression_hint`" in decisions
    assert "布尔值 `suppression_hint=false`" in decisions
    assert '`suppression_hint="false"`' in decisions
    assert "数值 `suppression_hint=0`" in decisions
    assert '`suppression_hint="0"`' in decisions
    assert "视为缺失" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_treats_false_snapshot_suppression_hint_as_absent" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_treats_string_false_snapshot_suppression_hint_as_absent" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_treats_numeric_zero_snapshot_suppression_hint_as_absent" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_treats_string_zero_snapshot_suppression_hint_as_absent" in decisions
    assert "非空 `next_eligible_at`" in decisions
    assert "布尔值 `next_eligible_at=false`" in decisions
    assert '`next_eligible_at="false"`' in decisions
    assert "数值 `next_eligible_at=0`" in decisions
    assert '`next_eligible_at="0"`' in decisions
    assert "暂未释放" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_ignores_snapshot_items_waiting_for_next_eligible_at" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_treats_false_snapshot_next_eligible_at_as_absent" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_treats_string_false_snapshot_next_eligible_at_as_absent" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_treats_numeric_zero_snapshot_next_eligible_at_as_absent" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_treats_string_zero_snapshot_next_eligible_at_as_absent" in decisions
    assert "按 `ranking_factors` 顺序逐项比较" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_replays_snapshot_top_candidate_with_live_factor_order" in decisions
    assert "布尔值 `should_render=true`" in decisions
    assert "非布尔 `should_render`" in decisions
    assert "`eligible_by_domain=false`" in decisions
    assert '`eligible_by_domain="false"`' in decisions
    assert "数值 `eligible_by_domain=0`" in decisions
    assert '`eligible_by_domain="0"`' in decisions
    assert "test_evaluate_frontier_strategy_scorecard_ignores_snapshot_items_ineligible_by_domain" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_treats_string_false_snapshot_domain_eligibility_as_hard_gate" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_treats_numeric_zero_snapshot_domain_eligibility_as_hard_gate" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_treats_string_zero_snapshot_domain_eligibility_as_hard_gate" in decisions
    assert "正整数 `frontier_id`" in decisions
    assert "正整数 `url_id`" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_falls_back_to_snapshot_url_id_for_tiebreaker" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_ignores_fractional_snapshot_id_tiebreakers" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_ignores_float_snapshot_id_tiebreakers" in decisions
    assert "浮点 ID（包括 `1.0`）" in decisions
    assert "布尔值数值因子" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_ignores_boolean_snapshot_numeric_factors" in decisions
    assert "非整数浮点数值因子" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_ignores_fractional_snapshot_numeric_factors" in decisions
    assert "即使同一 audit 因其他原因 skipped" in decisions
    assert "truncated_snapshot_rate" in decisions
    assert '`candidate_snapshot.truncated="true"`' in decisions
    assert "test_evaluate_frontier_strategy_scorecard_counts_string_true_truncated_snapshots" in decisions
    assert "candidate_snapshot_replay_evidence_missing" in decisions
    assert "candidate_snapshot_replay_truncated" in decisions
    assert "candidate_snapshot_replay_incomplete" in decisions
    assert "candidate_snapshot_replay_baseline_mismatch" in decisions
    assert "candidate_snapshot_replay_unsupported_baseline" in decisions
    assert "unsupported_baseline_strategy_version" in decisions
    assert "supported_baseline_strategy_version" in decisions
    assert "comparison_mode_not_shadow_replay" in decisions
    assert "candidate_snapshot_replay_comparison_mode_not_shadow_replay" in decisions
    assert "frontier strategy activation blocked" in decisions
    assert "test_activate_frontier_strategy_version_rejects_scorecard_activation_blockers_without_mutation" in decisions
    assert "bounded snapshot comparison" in decisions
    assert "skipped_reasons" in decisions
    assert "truncated_snapshots" in decisions
    assert "bounded_candidate_snapshot_only" in decisions
    assert "test_run_next_records_bounded_candidate_snapshot_in_decision_audit" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_summarizes_discovery_yield" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_summarizes_saved_information_yield" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_summarizes_search_index_yield" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_reports_yield_evidence_coverage" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_replays_bounded_candidate_snapshots" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_blocks_activation_when_changed_ranking_uses_truncated_snapshots" in decisions
    assert "test_evaluate_frontier_strategy_scorecard_blocks_activation_when_changed_ranking_has_partial_snapshot_replay" in decisions
    assert "`no_full_candidate_set_replay`" in decisions
    assert "counterfactual decision replay" in decisions
    assert "本轮继续补齐：frontier strategy creation / activation 会校验 descriptor_json" in decisions
    assert "projection / diagnose" in decisions
    assert "bounded candidate batch" in decisions
    assert "execution-filtered projection" in decisions
    assert "diagnostic projection" in decisions
    assert "`NULL` status 仍按 active 处理" in decisions
    assert "持久 `suppression_reason`" in decisions
    assert "future `ApexDomain.cooldown_until`" in decisions
    assert "test_candidate_rows_prefilters_future_apex_cooldown_for_execution_batches" in decisions
    assert "test_candidate_rows_paginated_prefilters_future_apex_cooldown_for_execution_batches" in decisions
    assert "TopicFrontierState.next_eligible_at" in decisions
    assert "ix_topic_frontier_states_status_next_eligible_priority" in decisions
    assert "test_candidate_rows_prefilters_next_eligible_at_for_execution_batches" in decisions
    assert "test_candidate_rows_paginated_prefilters_next_eligible_at_for_execution_batches" in decisions
    assert "not_new_durable_queue" in decisions
    assert "_candidate_rows_paginated()" in decisions
    assert "frontera-inspired-keyset-frontier-page-v1" in decisions
    assert "GET /api/frontier/page" in decisions
    assert "`after_url_id`、`limit`、`next_cursor`、`has_more`" in decisions
    assert "`url_id_order_not_priority_order`" in decisions
    assert "`not_live_selection_order`" in decisions
    assert "ubicrawler-inspired-frontier-host-partition-v1" in decisions
    assert "frontier_host_partition()" in decisions
    assert "frontier_worker_assignment()" in decisions
    assert "partition_key_hash_prefix" in decisions
    assert "ubicrawler-inspired-frontier-worker-assignment-v1" in decisions
    assert "frontier_worker_rebalance_plan()" in decisions
    assert "test_frontier_worker_rebalance_plan_does_not_mark_exact_limit_truncated" in decisions
    assert "highest-random-weight" in decisions
    assert "ring_version" in decisions
    assert "worker_set_hash" in decisions
    assert "modulo_partition_not_consistent_hash_ring" in decisions
    assert "not_worker_lease" in decisions
    assert "frontier_lease_health_profile()" in decisions
    assert "lease_sample_truncated" in decisions
    assert "test_frontier_lease_health_profile_summarizes_bounded_claim_visibility" in decisions
    assert "not_frontier_claim" in decisions
    assert "test_frontier_host_partition_is_stable_by_normalized_host" in decisions
    assert "test_frontier_worker_assignment_uses_membership_aware_host_assignment" in decisions
    assert "0035 `frontier_result_commits`" in decisions
    assert "uq_frontier_result_commits_commit_key" in decisions
    assert "frontier-result-commit-ledger-entry-v1" in decisions
    assert "frontier attempt cold export manifest ledger" in decisions
    assert "0056_add_frontier_attempt_cold_export_manifests" in decisions
    assert "frontier-attempt-cold-export-manifest-record-v1" in decisions
    assert "frontier attempt full-fidelity restore executor" in decisions
    assert "FrontierRunner.restore_frontier_attempts_from_full_fidelity_cold_export()" in decisions
    assert "POST /api/frontier/attempts/full-fidelity-restores" in decisions
    assert "frontier-attempt-full-fidelity-restore-execution-batch-v1" in decisions
    assert "bounded_frontier_attempt_full_fidelity_restore_executor" in decisions
    assert "useful payload cross-crawler exact signature skip" in decisions
    assert "ix_generated_site_crawler_payloads_global_signature" in decisions
    assert "cross_crawler_exact_signature_skip_enabled" in decisions
    assert "skipped_cross_crawler_signature" in decisions
    assert "useful payload MinHash/LSH band index writer" in decisions
    assert "GeneratedSiteCrawlerPayloadLshBand" in decisions
    assert "generated_site_crawler_payload_lsh_bands" in decisions
    assert "minhash_lsh_index_enabled" in decisions
    assert "minhash_lsh_index_writer_only" in decisions
    assert "useful payload LSH candidate profile" in decisions
    assert "GeneratedSiteCrawlerService.payload_lsh_candidate_profile()" in decisions
    assert "GET /api/generated-scripts/site-crawlers/payload-lsh-candidate-profile" in decisions
    assert "generated-site-crawler-payload-lsh-candidate-profile-v1" in decisions
    assert "bounded index-key bucket lookup" in decisions
    assert "candidate_band_lookup_truncated_count" in decisions
    assert "bounded_lsh_band_key_bucket_lookups_only" in decisions
    assert "shared_lsh_band_count" in decisions
    assert "lsh_band_overlap_ratio" in decisions
    assert "lsh_band_overlap_ratio_bucket" in decisions
    assert "candidate_strength_bucket" in decisions
    assert "candidate_review_status" in decisions
    assert "candidate_verification_evidence_only" in decisions
    assert "band_collision_strength_only" in decisions
    assert "lsh_band_overlap_evidence_only" in decisions
    assert "not_similarity_verification" in decisions
    assert "not_payload_level_similarity_verification" in decisions
    assert "useful payload LSH similarity verification profile" in decisions
    assert "GeneratedSiteCrawlerService.payload_lsh_similarity_verification_profile()" in decisions
    assert "payload-lsh-similarity-verification-profile" in decisions
    assert "generated-site-crawler-payload-lsh-similarity-verification-profile-v1" in decisions
    assert "bounded_external_payload_reads_only" in decisions
    assert "normalized_shingle_jaccard_only" in decisions
    assert "not_semantic_similarity" in decisions
    assert "not_embedding_similarity" in decisions
    assert "useful payload similarity verification ledger" in decisions
    assert "GeneratedSiteCrawlerPayloadSimilarityVerification" in decisions
    assert "generated_site_crawler_payload_similarity_verifications" in decisions
    assert "0059" in decisions
    assert "GeneratedSiteCrawlerService.record_payload_lsh_similarity_verifications()" in decisions
    assert "POST /api/generated-scripts/site-crawlers/payload-lsh-similarity-verifications" in decisions
    assert "generated-site-crawler-payload-lsh-similarity-verification-ledger-v1" in decisions
    assert "uq_generated_site_crawler_payload_similarity_verifications_key" in decisions
    assert "bounded_similarity_verification_ledger_write" in decisions
    assert "useful payload similarity storage gate preview" in decisions
    assert "GeneratedSiteCrawlerService.payload_similarity_storage_gate_preview()" in decisions
    assert "payload-similarity-storage-gate-preview" in decisions
    assert "generated-site-crawler-payload-similarity-storage-gate-preview-v1" in decisions
    assert "dry_run_only" in decisions
    assert "useful payload similarity storage skip writer gate" in decisions
    assert "similarity_storage_skip_enabled=true" in decisions
    assert "cross_crawler_similarity_storage_skip_enabled=true" in decisions
    assert "decision_reason=verified_similarity_match" in decisions
    assert "near_duplicate_decision=skipped_verified_similarity" in decisions
    assert "decision_reason=cross_crawler_similarity_match" in decisions
    assert "near_duplicate_decision=skipped_cross_crawler_similarity" in decisions
    assert "candidate_scope=cross_crawler" in decisions
    assert "generated-site-crawler-payload-similarity-storage-gate-write-evidence-v1" in decisions
    assert "useful payload field evidence minimization gate" in decisions
    assert "generated-site-crawler-field-evidence-minimized-v1" in decisions
    assert "raw_field_values_returned=false" in decisions
    assert "raw_text_returned=false" in decisions
    assert "useful payload field similarity candidate profile" in decisions
    assert "GeneratedSiteCrawlerService.payload_field_similarity_candidate_profile()" in decisions
    assert "payload-field-similarity-candidate-profile" in decisions
    assert "generated-site-crawler-payload-field-similarity-candidate-profile-v1" in decisions
    assert "minimized_field_evidence_only" in decisions
    assert "field_value_digest_prefix_match_only" in decisions
    assert "returns_raw_field_value=false" in decisions
    assert "useful payload field similarity storage gate preview" in decisions
    assert "GeneratedSiteCrawlerService.payload_field_similarity_storage_gate_preview()" in decisions
    assert "payload-field-similarity-storage-gate-preview" in decisions
    assert "generated-site-crawler-payload-field-similarity-storage-gate-preview-v1" in decisions
    assert "min_shared_field_digest_count" in decisions
    assert "would_skip_payload_id" in decisions
    assert "bounded_field_similarity_candidate_pairs_only" in decisions
    assert "useful payload field similarity storage skip writer gate" in decisions
    assert "field_similarity_storage_skip_enabled=true" in decisions
    assert "cross_crawler_field_similarity_storage_skip_enabled=true" in decisions
    assert "decision_reason=field_similarity_match" in decisions
    assert "near_duplicate_decision=skipped_field_similarity" in decisions
    assert "decision_reason=cross_crawler_field_similarity_match" in decisions
    assert "near_duplicate_decision=skipped_cross_crawler_field_similarity" in decisions
    assert "generated-site-crawler-payload-field-similarity-storage-gate-write-evidence-v1" in decisions
    assert "ledger_status=already_recorded" in decisions
    assert "INSERT ... ON CONFLICT DO NOTHING RETURNING id" in decisions
    assert "not_atomic_database_upsert" in decisions
    assert "非 PostgreSQL / mock fallback" in decisions
    assert "not_frontier_result_commit_ledger_write" in decisions
    assert "not_unique_database_constraint" not in decisions
    assert "mercator-inspired-host-locality-url-key-v1" in decisions
    assert "mercator_host_locality_key()" in decisions
    assert "frontier_locality_key.host_hash_prefix" in decisions
    assert "not_url_seen_store" in decisions
    assert "RedisBloom" in decisions
    assert "RocksDB Bloom filter" in decisions
    assert "RocksDB Ribbon filter" in decisions
    assert "Xor filter" in decisions
    assert "Binary fuse filter" in decisions
    assert "frontier_url_seen_filter_plan()" in decisions
    assert "frontier_url_seen_filter_key()" in decisions
    assert "frontier_tiered_seen_filter_plan()" in decisions
    assert "redisbloom-rocksdb-inspired-url-seen-filter-plan-v1" in decisions
    assert "redisbloom-rocksdb-inspired-url-seen-filter-key-v1" in decisions
    assert "ribbon-xor-inspired-frontier-tiered-seen-filter-plan-v1" in decisions
    assert "GET /api/frontier/seen-filter-plan" in decisions
    assert "GET /api/frontier/seen-filter-key" in decisions
    assert "GET /api/frontier/tiered-seen-filter-plan" in decisions
    assert "hot mutable Bloom" in decisions
    assert "sealed static filter" in decisions
    assert "bytes_saved_vs_all_mutable_bloom" in decisions
    assert "relative_byte_saving" in decisions
    assert "dedupe_boundaries.authoritative_store_required=true" in decisions
    assert "not_filter_builder" in decisions
    assert "not_sealed_segment_writer" in decisions
    assert "bits_per_key" in decisions
    assert "false_positive_rate" in decisions
    assert "GET /api/frontier/seen-filter-observation-profile" in decisions
    assert "redisbloom-rocksdb-inspired-url-seen-observation-profile-v1" in decisions
    assert "canonical_duplicate_url_count" in decisions
    assert "false_positive_budget" in decisions
    assert "sample_coverage.truncated" in decisions
    assert "top_duplicate_cluster_limit" in decisions
    assert "top_duplicate_cluster_count" in decisions
    assert "top_duplicate_cluster_truncated" in decisions
    assert "not_runtime_membership_check" in decisions
    assert "false_positive_possible" in decisions
    assert "test_frontier_url_seen_filter_plan_sizes_probabilistic_membership_without_raw_urls" in decisions
    assert "test_url_seen_filter_plan_returns_compact_capacity_diagnostic" in decisions
    assert "test_frontier_tiered_seen_filter_plan_splits_hot_bloom_from_sealed_static_filters" in decisions
    assert "test_url_tiered_seen_filter_plan_returns_compact_capacity_diagnostic" in decisions
    assert "test_frontier_url_seen_filter_key_compacts_canonical_url_without_raw_url" in decisions
    assert "test_frontier_url_seen_filter_key_route_returns_compact_key_without_raw_url" in decisions
    assert "Apache DataSketches" in decisions
    assert "Redis HyperLogLog" in decisions
    assert "frontier_cardinality_sketch_plan()" in decisions
    assert "datasketches-redis-inspired-frontier-cardinality-sketch-plan-v1" in decisions
    assert "GET /api/frontier/cardinality-sketch-plan" in decisions
    assert "GET /api/frontier/cardinality-observation-profile" in decisions
    assert "datasketches-inspired-frontier-cardinality-observation-profile-v1" in decisions
    assert "test_frontier_cardinality_observation_profile_does_not_mark_exact_limit_truncated" in decisions
    assert "test_frontier_url_seen_observation_profile_does_not_mark_exact_limit_truncated" in decisions
    assert "scylladb-cassandra-inspired-hot-attempt-compaction-policy-v1" in decisions
    assert "time_window_compaction_with_ttl" in decisions
    assert "not_runtime_compaction_policy" in decisions
    assert "timescaledb-inspired-frontier-attempt-hot-store-plan-v1" in decisions
    assert "timescaledb-inspired-frontier-attempt-continuous-aggregate-plan-v1" in decisions
    assert "hypertable_with_compressed_chunks" in decisions
    assert "host_attempt_hourly_v1" in decisions
    assert "not_timescaledb_extension_install" in decisions
    assert "not_hypertable_migration" in decisions
    assert "not_continuous_aggregate_creation" in decisions
    assert "test_url_attempt_retention_plan_splits_hot_rows_from_columnar_exports" in decisions
    assert "relative_standard_error" in decisions
    assert "recommended_lg_k" in decisions
    assert "not_runtime_counter" in decisions
    assert "test_frontier_cardinality_sketch_plan_sizes_distinct_counting_without_raw_urls" in decisions
    assert "test_url_cardinality_sketch_plan_returns_compact_capacity_diagnostic" in decisions
    assert "test_mercator_host_locality_key_groups_by_normalized_host_with_full_url_suffix" in decisions
    assert "test_project_frontier_page_returns_keyset_diagnostic_page_without_priority_reordering" in decisions
    assert "test_frontier_page_returns_keyset_projection_payload" in decisions
    assert "本轮继续补齐：frontier attempt success result 会记录 `discovered_count`" in decisions
    assert "discovery_fanout_summary" in decisions
    assert "irlbot-inspired-discovery-fanout-v1" in decisions
    assert "test_run_next_records_compact_discovery_fanout_summary_without_raw_urls" in decisions
    assert "not_spam_classifier" in decisions
    assert "Apache Nutch `FetchSchedule` / `AdaptiveFetchSchedule`" in decisions
    assert "`FrontierStrategyDescriptor` 增加 `refetch_policy`" in decisions
    assert "`TopicFrontierState.revisit_after`" in decisions
    assert "ReplayWeb.page 强调 serverless browser replay" in decisions
    assert "Memento / RFC 7089" in decisions
    assert "Brozzler" in decisions
    assert "`rendering_policy`" in decisions
    assert "`browser_capture_mode=conditional`" in decisions
    assert "`archive_proxy=not_configured`" in decisions
    assert "`rendering-policy-always`" in decisions
    assert "`rendering-policy-never`" in decisions
    assert "`rendering_policy_evidence`" in decisions
    assert "`selected_for_browser`" in decisions
    assert "`not_selected_for_browser`" in decisions
    assert "`status_flow_summary.profile=stormcrawler-inspired-url-status-v1`" in decisions
    assert "`scheduler_selectable`" in decisions
    assert "`waiting`" in decisions
    assert "frontier_queue_summary.profile=heritrix-inspired-frontier-queue-summary-v1" in decisions
    assert "frontier_decision_audits.decision_json.frontier_queue_summary" in decisions
    assert "returned_queue_count" in decisions
    assert "test_next_decision_includes_heritrix_style_frontier_queue_summary" in decisions
    assert "`max_priority`" in decisions
    assert "decision_rule_evidence.profile=heritrix-inspired-frontier-decision-rule-evidence-v1" in decisions
    assert "frontier_decision_audits.decision_json.candidate_snapshot.items[*]" in decisions
    assert "status、domain eligibility、suppression、time" in decisions
    assert "GET /api/frontier/host-pacing-profile" in decisions
    assert "scrapy-autothrottle-inspired-host-pacing-profile-v1" in decisions
    assert "GET /api/frontier/scope-profile" in decisions
    assert "heritrix-inspired-frontier-scope-profile-v1" in decisions
    assert "GET /api/frontier/crawl-trap-pressure-profile" in decisions
    assert "bubing-heritrix-inspired-frontier-crawl-trap-pressure-profile-v1" in decisions
    assert "trap_candidate_rate" in decisions
    assert "crawl_trap_evidence_not_topic_negative_label" in decisions
    assert "test_frontier_crawl_trap_pressure_profile_summarizes_traps_without_raw_urls" in decisions
    assert "test_frontier_crawl_trap_pressure_profile_route_delegates_to_runner" in decisions
    assert "GET /api/frontier/generate-readiness-profile" in decisions
    assert "nutch-inspired-frontier-generate-readiness-profile-v1" in decisions
    assert "test_frontier_generate_readiness_profile_summarizes_due_topn_without_raw_urls" in decisions
    assert "test_frontier_generate_readiness_profile_route_delegates_to_runner" in decisions
    assert "heritrix_decide_rules_and_sheets" in decisions
    assert "test_frontier_scope_profile_summarizes_scope_without_raw_urls" in decisions
    assert "host_pacing_profile()" in decisions
    assert "test_host_pacing_profile_summarizes_wait_reasons_and_host_budget_pressure_without_urls" in decisions
    assert "not_runtime_autothrottle_controller" in decisions
    assert "`Memento-Datetime`" in decisions
    assert "`Link: rel=\"original\"`" in decisions
    assert "`GET /api/replay/timemap?url=...`" in decisions
    assert "`format=link`" in decisions
    assert "`application/link-format`" in decisions
    assert "`format=cdxj`" in decisions
    assert "`application/cdxj+plain`" in decisions
    assert "`format=ndjson`" in decisions
    assert "`application/x-ndjson`" in decisions
    assert "`timegate_url`" in decisions
    assert "`timemap_urls`" in decisions
    assert "`limit`" in decisions
    assert "`cursor`" in decisions
    assert "`page`" in decisions
    assert "limit must be between 1 and 5000" in decisions
    assert "timestamp:capture_kind:capture_id" in decisions
    assert "bounded_timemap_page" in decisions
    assert "cursor_uses_urlkey_timestamp_capture_id" in decisions
    assert "not_full_timemap_when_has_more" in decisions
    assert "replay_urlkey_capture_index" in decisions
    assert "capture_table_scan_fallback" in decisions
    assert "test_replay_urlkey_index_timemap_entries_apply_keyset_cursor" in decisions
    assert "`Accept` header" in decisions
    assert "显式 `format=` 参数优先于 `Accept`" in decisions
    assert "按 `q=` quality values 选择最高优先级" in decisions
    assert "URI-M 和 TimeGate `Link` headers 会同时暴露 JSON、link-format、CDXJ 和 NDJSON TimeMap relation" in decisions
    assert "`GET /api/replay/cdxj-lookup-key?url=...&datetime=...`" in decisions
    assert "pywb-cdxj-inspired-replay-lookup-key-v1" in decisions
    assert "diagnostic_lookup_key_only" in decisions
    assert "not_runtime_lookup" in decisions
    assert "not_global_cdx_server" in decisions
    assert "replay_urlkey_capture_index" in decisions
    assert "minimal_persisted_index_exists" in decisions
    assert "not_latest_pointer_index" in decisions
    assert "not_warc_record_locator" in decisions
    assert "not_access_control_decision" in decisions
    assert "`GET /api/replay/lookup-profile`" in decisions
    assert "openwayback-outbackcdx-inspired-replay-lookup-profile-v1" in decisions
    assert "persisted_urlkey_index_metadata_only" in decisions
    assert "capture_table_scan_fallback" in decisions
    assert "raw_url_not_returned" in decisions
    assert "payload_bytes_not_returned" in decisions
    assert "`GET /api/replay/{capture_kind}/{capture_id}/readiness-profile`" in decisions
    assert "replayweb-pywb-inspired-uri-m-replay-readiness-profile-v1" in decisions
    assert "not_full_browser_replay" in decisions
    assert "artifact_paths_not_returned" in decisions
    assert "`GET /api/replay/urlkey-index-plan`" in decisions
    assert "pywb-outbackcdx-inspired-replay-urlkey-index-plan-v1" in decisions
    assert "`GET /api/replay/urlkey-index-coverage-profile?limit=100`" in decisions
    assert "outbackcdx-pywb-inspired-replay-urlkey-index-coverage-profile-v1" in decisions
    assert "coverage_status_counts" in decisions
    assert "freshness.index_lag_seconds" in decisions
    assert "missing_index_row" in decisions
    assert "stale_index_metadata" in decisions
    assert "indexed_current" in decisions
    assert "read_only_coverage_profile" in decisions
    assert "bounded_recent_capture_sample" in decisions
    assert "not_full_index_scan" in decisions
    assert "not_index_repair_job" in decisions
    assert "test_replay_urlkey_index_coverage_profile_samples_recent_captures_without_raw_urls" in decisions
    assert "test_replay_urlkey_index_coverage_profile_route_delegates_limit" in decisions
    assert "not_warc_record_locator_source_of_truth" in decisions
    assert "scheduler.url_identity.surt_canonical_key" in decisions
    assert "surt_lookup_key_runtime" in decisions
    assert "IDN punycode" in decisions
    assert "`GET /api/replay/timegate?url=...`" in decisions
    assert "`GET /api/replay/timegate-preview?url=...&datetime=...`" in decisions
    assert "memento-pywb-openwayback-inspired-replay-timegate-preview-v1" in decisions
    assert "selected_memento" in decisions
    assert "selection_policy" in decisions
    assert "read_only_timegate_preview" in decisions
    assert "not_redirect_response" in decisions
    assert "`Accept-Datetime`" in decisions
    assert "`Vary: accept-datetime`" in decisions
    assert "最小 JSON TimeMap 和 link-format TimeMap" in decisions
    assert "按 capture datetime 升序排列" in decisions
    assert "父 capture 的 `finished_at` 作为资源 lookup 时间上界" in decisions
    assert "GET 与 POST 候选之间按 capture datetime 跨类型选最新" in decisions
    assert "缺失 committed resource capture 时" in decisions
    assert "`PendingNetworkResponse`" in decisions
    assert "`source_capture_kind/source_capture_id`" in decisions
    assert "不设置 `used_at`" in decisions
    assert "仍不是 browser-native WARC/proxy capture" in decisions
    assert "`replay.memento` descriptor" in decisions
    assert "`memento_url`、`timegate_url`、`timemap_url`、`timemap_urls`、headers、original URL 和缺失原因" in decisions
    assert "302 response 不返回 `Memento-Datetime`" in decisions
    assert "WACZ 更适合作为 export / interchange package" in decisions
    assert "portable_formats.wacz.component_descriptors" in decisions
    assert "OutbackCDX" in decisions
    assert "minimal-cdxj-descriptor" in decisions
    assert "indexes/index.cdxj" in decisions
    assert "minimal-wacz-pages-jsonl-descriptor" in decisions
    assert "pages/pages.jsonl" in decisions
    assert "search.readable_text_extraction" in decisions
    assert "derived_metadata.document_title" in decisions
    assert "derived_metadata` 会在可确定时保留 `language`" in decisions
    assert "`facets.language`" in decisions
    assert "GET /api/search?language=en-US" in decisions
    assert "SearchFilters.language" in decisions
    assert "facets.readability_status" in decisions
    assert "GET /api/search?readability_status=probably_readable" in decisions
    assert "GET /api/search?max_template_noise_ratio=0.25" in decisions
    assert "GET /api/search?min_readability_score=100" in decisions
    assert "readability_score" in decisions
    assert "template_noise_ratio" in decisions
    assert "OpenSearch" in decisions
    assert "bool.filter" in decisions
    assert "facets / aggregations" in decisions
    assert "facets_metadata.source=result_side_bounded_items" in decisions
    assert "search_plan.profile=webarchiver-search-query-filter-plan-v1" in decisions
    assert "filters_affect_rank=false" in decisions
    assert "field_weights_plus_topic_bonus" in decisions
    assert "GET /api/search/index-capacity-plan" in decisions
    assert "lucene-tantivy-inspired-search-inverted-index-plan-v1" in decisions
    assert "GET /api/search/segment-merge-plan" in decisions
    assert "lucene-tantivy-inspired-search-segment-merge-plan-v1" in decisions
    assert "GET /api/search/query-fanout-plan" in decisions
    assert "lucene-tantivy-inspired-search-query-fanout-plan-v1" in decisions
    assert "scatter_gather_shard_top_k_merge" in decisions
    assert "GET /api/search/routing-partition-plan" in decisions
    assert "vespa-opensearch-inspired-search-routing-partition-plan-v1" in decisions
    assert "metadata_partition_pruning_before_scatter_gather" in decisions
    assert "not_cluster_routing_table" in decisions
    assert "not_distributed_query_executor" in decisions
    assert "not_payload_fetch_plan" in decisions
    assert "immutable_segments_with_background_merges" in decisions
    assert "not_tantivy_index_writer" in decisions
    assert "not_merge_scheduler" in decisions
    assert "not_runtime_search_backend" in decisions
    assert "not_lucene_index_writer" in decisions
    assert "not_index_side_aggregation" in decisions
    assert "Apache Tika" in decisions
    assert "2026-05-20.1" in decisions
    assert "Dragnet" in decisions
    assert "useful_text_signature" in decisions
    assert "dragnet-inspired-readable-content-signature-v1" in decisions
    assert "SimHash" in decisions
    assert "Detecting Near-Duplicates for Web Crawling" in decisions
    assert "near_duplicate_signature" in decisions
    assert "simhash-inspired-readable-near-duplicate-signature-v1" in decisions
    assert "near_duplicate_storage_skip_advisory" in decisions
    assert "simhash-inspired-generated-near-duplicate-storage-skip-advisory-v1" in decisions
    assert "candidate_pair_limit" in decisions
    assert "candidate_pair_count" in decisions
    assert "candidate_pair_truncated" in decisions
    assert "simhash64-token-frequency" in decisions
    assert "fingerprint_hex" in decisions
    assert "near_duplicate_evidence_only" in decisions
    assert "not_deduplication_decision" in decisions
    assert "test_readability_signal_includes_compact_near_duplicate_signature" in decisions
    assert "test_search_captures_exposes_near_duplicate_signature_as_evidence_only" in decisions
    assert "test_serialize_generated_script_run_adds_near_duplicate_storage_skip_advisory" in decisions
    assert "derived_metadata.leading_heading" in decisions
    assert "pages_jsonl_not_generated" in decisions
    assert "minimal-wacz-datapackage-descriptor" in decisions
    assert "wacz_version = \"1.1.1\"" in decisions
    assert "WACZ contextual metadata" in decisions
    assert "`mainPageUrl`" in decisions
    assert "minimal-wacz-datapackage-digest-descriptor" in decisions
    assert "package_endpoint_ready" in decisions
    assert "/api/captures/{capture_kind}/{capture_id}/export.wacz" in decisions
    assert "Generated Spec v1 的 `action_plan.steps` 可以携带显式 `browser_action`" in decisions
    assert "`browser_action.tool_name`" in decisions
    assert "`browser_action.observation`" in decisions
    assert "`browser_observation_count`" in decisions
    assert "`render_label` 先做 HTML escape" in decisions
    assert "Python 字面量写入源码" in decisions
    assert "`browser.navigate` / `browser.click` / `browser.type` / `browser.wait` / `browser.scroll` / `browser.screenshot`" in decisions
    assert "Generated Spec v1 的 `save_policy`" in decisions
    assert "template_noise" in decisions
    assert "evidence_requirements" in decisions
    assert "不能为空" in decisions
    assert "Generated Spec v1 的 `extraction_spec` 增加 `field_quality_expectations`" in decisions
    assert "evidence_selectors" in decisions
    assert "generated_spec_field_quality_expectations" in decisions
    assert "Outlines" in decisions
    assert "`field_quality_summary`" in decisions
    assert "`browser_action_summary`" in decisions
    assert "`browser_trace_summary`" in decisions
    assert "playwright-stagehand-inspired-browser-action-trace-summary-v1" in decisions
    assert "GeneratedScriptRunService.browser_trace_readiness_profile()" in decisions
    assert "`GET /api/generated-scripts/browser-trace-readiness-profile`" in decisions
    assert "playwright-stagehand-inspired-generated-browser-trace-readiness-profile-v1" in decisions
    assert "not_playwright_trace_zip_store" in decisions
    assert "not_artifact_writer" in decisions
    assert "test_browser_trace_readiness_profile_aggregates_trace_evidence_without_raw_artifacts" in decisions
    assert "test_browser_trace_readiness_profile_route_uses_bounded_limit" in decisions
    assert "raw_dom_snapshot_persisted=false" in decisions
    assert "failed_actions_preview_count" in decisions
    assert "failed_actions_preview_truncated" in decisions
    assert "not_playwright_trace_zip" in decisions
    assert "not_dom_snapshot_store" in decisions
    assert "not_screenshot_store" in decisions
    assert "GeneratedSpecV1.model_json_schema(mode=\"validation\")" in decisions
    assert "generation_json.generated_spec_comparable" in decisions
    assert "generated_spec_manifest_summary.profile=airbyte-inspired-generated-spec-manifest-summary-v1" in decisions
    assert "canonical JSON 形式的 comparable spec" in decisions
    assert "稳定 `manifest_hash`" in decisions
    assert "declarative manifest 版本" in decisions
    assert "JSON boolean `use_generated_spec`" in decisions
    assert "test_create_generated_script_passes_use_generated_spec_flag" in decisions
    assert "test_create_generated_script_rejects_non_boolean_use_generated_spec" in decisions
    assert "`max_evaluation_repair_cycles`" in decisions
    assert "`evaluation_repair_attempts`" in decisions
    assert "`generated_spec_repair_summary`" in decisions
    assert "`evaluation_repair_summary`" in decisions
    assert "repair_attempt_summary.profile=guardrails-instructor-inspired-generated-repair-attempt-summary-v1" in decisions
    assert "`repair_attempt_source_counts`" in decisions
    assert "`not_raw_repair_attempt_store`" in decisions
    assert "browser_escalation_summary.profile=stagehand-browser-use-inspired-browser-escalation-summary-v1" in decisions
    assert "`GET /api/generated-scripts/browser-escalation-scorecard`" in decisions
    assert "`GET /api/generated-scripts/ai-call-usage-scorecard`" in decisions
    assert "`GET /api/generated-scripts/structured-metadata-scorecard`" in decisions
    assert "structured_metadata_summary.profile=extruct-inspired-generated-structured-metadata-summary-v1" in decisions
    assert "extruct-inspired-generated-structured-metadata-profile-v1" in decisions
    assert "`not_raw_metadata_values`" in decisions
    assert "`raw_urls_not_returned`" in decisions
    assert "ai_call_usage_scorecard.profile=openai-responses-generated-ai-call-usage-scorecard-v1" in decisions
    assert "prompt_key_profile_limit" in decisions
    assert "prompt_key_profile_count" in decisions
    assert "prompt_key_profile_total_count" in decisions
    assert "prompt_key_profile_truncated" in decisions
    assert "stage_profile_limit" in decisions
    assert "stage_profile_count" in decisions
    assert "stage_profile_total_count" in decisions
    assert "stage_profile_truncated" in decisions
    assert "test_ai_call_usage_scorecard_bounds_stage_profiles" in decisions
    assert "model_profile_limit" in decisions
    assert "model_profile_count" in decisions
    assert "model_profile_total_count" in decisions
    assert "model_profile_truncated" in decisions
    assert "`top_token_call_profiles`" in decisions
    assert "`top_token_call_truncated`" in decisions
    assert "`top_token_calls_bounded`" in decisions
    assert "`not_price_estimate`" in decisions
    assert "`not_budget_enforcement`" in decisions
    assert "`not_prompt_cache`" in decisions
    assert "`browser_escalation_scorecard.profile=stagehand-browser-use-inspired-browser-escalation-profile-v1`" in decisions
    assert "`escalation_advisory_run_count`" in decisions
    assert "`current_runtime_mode_counts`" in decisions
    assert "`recommended_runtime_mode_counts`" in decisions
    assert "`trigger_counts`" in decisions
    assert "`reason_counts`" in decisions
    assert "trigger_profile_limit" in decisions
    assert "trigger_profile_count" in decisions
    assert "trigger_profile_total_count" in decisions
    assert "trigger_profile_truncated" in decisions
    assert "reason_profile_limit" in decisions
    assert "reason_profile_count" in decisions
    assert "reason_profile_total_count" in decisions
    assert "reason_profile_truncated" in decisions
    assert "test_browser_escalation_scorecard_bounds_reason_profiles" in decisions
    assert "test_browser_escalation_scorecard_aggregates_recent_advisories_without_raw_payloads" in decisions
    assert "test_ai_call_usage_scorecard_aggregates_provider_usage_without_raw_payloads" in decisions
    assert "test_ai_call_usage_scorecard_route_uses_bounded_limit" in decisions
    assert "`decide_browser_escalation()` 零调用方；trial 不会" not in decisions
    assert "recommendation 还没有进入 generated run summary scorecard 聚合" not in decisions
    assert "`previous_evaluation_failures`" in decisions
    assert "`failed_quality_metrics`" in decisions
    assert "`field_limit`" in decisions
    assert "`field_count`" in decisions
    assert "`field_total_count`" in decisions
    assert "`field_truncated`" in decisions
    assert "`failed_quality_metric_limit`" in decisions
    assert "`failed_quality_metric_count`" in decisions
    assert "`failed_quality_metric_total_count`" in decisions
    assert "`failed_quality_metric_truncated`" in decisions
    assert "test_serialize_generated_script_run_summary_bounds_saved_information_fields" in decisions
    assert "test_serialize_generated_script_run_summary_bounds_saved_information_failed_quality_metrics" in decisions
    assert "`quality_repair_hints`" in decisions
    assert "`failed_benchmark_schema_fields`" in decisions
    assert "`benchmark_schema_repair_hints`" in decisions
    assert "`benchmark_example_failed_trial_count`" in decisions
    assert "autoscraper-inspired-benchmark-example-expectations-v1" in decisions
    assert "autoscraper-inspired-generated-example-repair-v1" in decisions
    assert "test_score_evaluation_against_benchmark_cases_adds_compact_example_expectations_without_raw_values" in decisions
    assert "test_build_evaluation_repair_feedback_aggregates_benchmark_examples_without_raw_values" in decisions
    assert "selector drift repair feedback enters Generated Spec loop" in decisions
    assert "selector_drift_failed_trial_count" in decisions
    assert "selector_drift_repair_directives.profile=scrapling-robula-inspired-generated-selector-drift-repair-v1" in decisions
    assert "`accepted` relocation 仍只作为 observation，不触发 repair" in decisions
    assert "raw_selectors_not_returned" in decisions
    assert "raw_dom_not_returned" in decisions
    assert "test_build_evaluation_repair_feedback_aggregates_selector_drift_without_raw_values" in decisions
    assert "test_generated_workflow_retries_generated_spec_with_selector_drift_repair_feedback" in decisions
    assert "generated selector robustness scorecard" in decisions
    assert "GET /api/generated-scripts/selector-robustness-scorecard" in decisions
    assert "robula-scrapling-inspired-generated-selector-robustness-profile-v1" in decisions
    assert "test_selector_robustness_scorecard_lints_artifacts_without_raw_selectors" in decisions
    assert "test_list_selector_robustness_scorecard_returns_recent_compact_profile" in decisions
    assert "benchmark expected/actual" in decisions
    assert "workflow-level evaluation repair cycle" in decisions
    assert "test_generated_workflow_retries_generated_spec_with_evaluation_repair_feedback" in decisions
    assert "test_generated_workflow_does_not_repair_generated_spec_when_schema_fields_pass" in decisions
    assert "test_build_evaluation_repair_feedback_aggregates_benchmark_quality_failures_without_raw_values" in decisions
    assert "River" in decisions
    assert "`parameter_drift`" in decisions
    assert "`parameter_drift_too_large`" in decisions
    assert "Crawler-Commons" in decisions
    assert "Google robotstxt / RFC 9309" in decisions
    assert "`Allow` / `Disallow`" in decisions
    assert "`evaluate_robots_policy()`" in decisions
    assert "`ApexDomain.notes_json[\"robots_txt_body\"]`" in decisions
    assert "`robots-disallowed`" in decisions
    assert "`robots-crawl-delay`" in decisions
    assert "`next_eligible_at`" in decisions
    assert "`crawl_delay_seconds`" in decisions
    assert "`request_rate`" in decisions
    assert "`source=robots_body`" in decisions
    assert "`RobotsPolicyResult.to_evidence_json()`" in decisions
    assert "`robots_policy_evidence`" in decisions
    assert "`robots_body_not_available`" in decisions
    assert "`robots_policy`" in decisions
    assert "`respect_allow_disallow`" in decisions
    assert "`respect_crawl_delay`" in decisions
    assert "`respect_request_rate`" in decisions
    assert "`SiteMap` / `SiteMapIndex`" in decisions
    assert "`priority_hint`" in decisions
    assert "`revisit_hint`" in decisions
    assert "`changefreq` -> `revisit_hint`" in decisions
    assert "`tests/unit/test_sitemaps.py`" in decisions
    assert "Great Expectations" in decisions
    assert "`quality_expectations.min_non_empty_structured_fields`" in decisions
    assert "`require_probably_readable`" in decisions
    assert "`min_readability_score`" in decisions
    assert "`max_template_noise_ratio`" in decisions
    assert "`expected_useful_text_digest`" in decisions
    assert "`useful_text_signature.digest`" in decisions
    assert "`benchmark_expectation.quality_expectations`" in decisions
    assert "`include_readability_signal=True`" in decisions
    assert "`benchmark_quality_summary`" in decisions
    assert "metric_result_limit" in decisions
    assert "metric_result_count" in decisions
    assert "metric_result_total_count" in decisions
    assert "metric_result_truncated" in decisions
    assert "metric_limit" in decisions
    assert "metric_count" in decisions
    assert "metric_total_count" in decisions
    assert "metric_truncated" in decisions
    assert "failed_metric_limit" in decisions
    assert "failed_metric_count" in decisions
    assert "failed_metric_total_count" in decisions
    assert "failed_metric_truncated" in decisions
    assert "test_serialize_generated_script_run_bounds_benchmark_quality_metrics" in decisions
    assert "`validation_outcome_summary.profile=great-expectations-guardrails-inspired-generated-validation-outcomes-v1`" in decisions
    assert "`validation_outcome_summary.failed_quality_metrics`" in decisions
    assert "`validation_outcome_summary.failed_schema_fields`" in decisions
    assert "`validation_outcome_summary.repair_targets`" in decisions
    assert "`not_raw_validation_store`" in decisions
    assert "test_serialize_generated_script_run_summary_bounds_validation_outcome_failed_quality_metrics" in decisions
    assert "test_serialize_generated_script_run_summary_bounds_validation_outcome_failed_schema_fields" in decisions
    assert "test_serialize_generated_script_run_summary_bounds_validation_outcome_repair_targets" in decisions
    assert "test_validation_outcome_scorecard_bounds_repair_target_profiles" in decisions
    assert "`validation_outcome_scorecard.profile=whylogs-inspired-generated-validation-profile-v1`" in decisions
    assert "failed_quality_metric_profile_limit" in decisions
    assert "failed_quality_metric_profile_count" in decisions
    assert "failed_quality_metric_profile_total_count" in decisions
    assert "failed_quality_metric_profile_truncated" in decisions
    assert "failed_schema_field_limit" in decisions
    assert "failed_schema_field_count" in decisions
    assert "failed_schema_field_total_count" in decisions
    assert "failed_schema_field_truncated" in decisions
    assert "failed_schema_field_profile_limit" in decisions
    assert "failed_schema_field_profile_count" in decisions
    assert "failed_schema_field_profile_total_count" in decisions
    assert "failed_schema_field_profile_truncated" in decisions
    assert "repair_target_profile_limit" in decisions
    assert "repair_target_profile_count" in decisions
    assert "repair_target_profile_total_count" in decisions
    assert "repair_target_profile_truncated" in decisions
    assert "`saved_information_scorecard.profile=unstructured-inspired-generated-saved-information-profile-v1`" in decisions
    assert "field_profile_limit" in decisions
    assert "field_profile_count" in decisions
    assert "field_profile_total_count" in decisions
    assert "field_profile_truncated" in decisions
    assert "test_saved_information_scorecard_bounds_failed_quality_metric_profiles" in decisions
    assert "test_saved_information_scorecard_bounds_failed_schema_field_profiles" in decisions
    assert "test_serialize_generated_script_run_summary_bounds_saved_information_failed_schema_fields" in decisions
    assert "near_duplicate_storage_skip_advisory_run_count" in decisions
    assert "near_duplicate_storage_skip_candidate_count" in decisions
    assert "near_duplicate_storage_skip_cluster_count" in decisions
    assert "`repair_readiness_scorecard.profile=guardrails-instructor-inspired-generated-repair-readiness-profile-v1`" in decisions
    assert "storage_policy_repair_directive_count" in decisions
    assert "storage_policy_repair_directive_profiles" in decisions
    assert "save_policy_repair_directive_profile_limit" in decisions
    assert "save_policy_repair_directive_profile_count" in decisions
    assert "save_policy_repair_directive_profile_total_count" in decisions
    assert "save_policy_repair_directive_profile_truncated" in decisions
    assert "storage_policy_repair_directive_profile_limit" in decisions
    assert "storage_policy_repair_directive_profile_count" in decisions
    assert "storage_policy_repair_directive_profile_total_count" in decisions
    assert "storage_policy_repair_directive_profile_truncated" in decisions
    assert "near_duplicate_storage_skip_pressure" in decisions
    assert "test_repair_readiness_scorecard_aggregates_recent_validation_failures_without_raw_payloads" in decisions
    assert "test_repair_readiness_scorecard_bounds_failed_quality_metric_profiles" in decisions
    assert "test_repair_readiness_scorecard_bounds_failed_schema_field_profiles" in decisions
    assert "runtime_failure_profile_limit" in decisions
    assert "runtime_failure_profile_count" in decisions
    assert "runtime_failure_profile_total_count" in decisions
    assert "runtime_failure_profile_truncated" in decisions
    assert "test_repair_readiness_scorecard_bounds_runtime_failure_profiles" in decisions
    assert "test_repair_readiness_scorecard_bounds_save_policy_repair_directive_profiles" in decisions
    assert "test_repair_readiness_scorecard_bounds_storage_policy_repair_directive_profiles" in decisions
    assert "repair_attempt_source_profile_limit" in decisions
    assert "repair_attempt_source_profile_count" in decisions
    assert "repair_attempt_source_profile_total_count" in decisions
    assert "repair_attempt_source_profile_truncated" in decisions
    assert "test_repair_readiness_scorecard_bounds_repair_attempt_source_profiles" in decisions
    assert "not_payload_delete_decision" in decisions
    assert "raw_text_not_returned" in decisions
    assert "`GET /api/generated-scripts/repair-plan`" in decisions
    assert "`generated_repair_plan.profile=guardrails-instructor-inspired-generated-repair-plan-v1`" in decisions
    assert "repair_batch_limit" in decisions
    assert "repair_batch_count" in decisions
    assert "repair_batch_total_count" in decisions
    assert "repair_batch_truncated" in decisions
    assert "test_generated_repair_plan_bounds_repair_batches" in decisions
    assert "batch_type=storage_policy" in decisions
    assert "tighten_near_duplicate_storage_skip_policy" in decisions
    assert "test_generated_repair_plan_batches_near_duplicate_storage_pressure_without_raw_payloads" in decisions
    assert "`GET /api/generated-scripts/promotion-readiness-profile`" in decisions
    assert "great-expectations-whylogs-inspired-generated-promotion-readiness-profile-v1" in decisions
    assert "`GET /api/generated-scripts/deployment-profile`" in decisions
    assert "dagster-inspired-generated-crawler-deployment-profile-v1" in decisions
    assert "test_generated_crawler_deployment_profile_combines_registry_and_promotion_readiness_without_raw_payloads" in decisions
    assert "test_generated_crawler_deployment_profile_route_uses_bounded_limit" in decisions
    assert "candidate_profile_limit" in decisions
    assert "candidate_profile_count" in decisions
    assert "candidate_profile_total_count" in decisions
    assert "candidate_profile_truncated" in decisions
    assert "test_promotion_readiness_profile_bounds_candidate_profiles" in decisions
    assert "max_near_duplicate_storage_skip_candidate_count=0" in decisions
    assert "near_duplicate_storage_skip_pressure_present" in decisions
    assert "`promotion_status`" in decisions
    assert "`repair_batches`" in decisions
    assert "`raw_field_values_not_returned`" in decisions
    assert "`platform_storage_summary`" in decisions
    assert "`profile=apify-inspired-generated-run-v1`" in decisions
    assert "`default_request_queue.source=benchmark_dataset`" in decisions
    assert "`pass_rate`" in decisions
    assert "`metric_results`" in decisions
    assert "`expected_values`" in decisions
    assert "`actual_values`" in decisions
    assert "`actual_count`" in decisions
    assert "`missing_actual_count`" in decisions
    assert "`failed_url_count`" in decisions
    assert "bounded `failed_urls`" in decisions
    assert "bounded `failed_examples`" in decisions
    assert "failed_url_preview_limit" in decisions
    assert "failed_url_preview_count" in decisions
    assert "failed_url_preview_truncated" in decisions
    assert "failed_example_preview_limit" in decisions
    assert "failed_example_preview_count" in decisions
    assert "failed_example_preview_truncated" in decisions
    assert "test_serialize_generated_script_run_marks_benchmark_quality_failed_preview_truncated" in decisions
    assert "`repair_hint.profile=guardrails-inspired-benchmark-quality-repair-v1`" in decisions
    assert "`serialize_generated_script_run()` 的单次 run 详情响应" in decisions
    assert "`failed_expectation_count`" in decisions
    assert "readable_text_extraction.readability_signal" in decisions
    quickstart = _read("docs/operator-quickstart.md")
    assert '"use_generated_spec": true' in quickstart
    assert "Generated Spec v1 -> compiled script plan -> trial path" in quickstart
    assert "两个开关都必须是 JSON boolean" in quickstart
    assert "`max_evaluation_repair_cycles`" in quickstart
    assert "`previous_evaluation_failures`" in quickstart
    assert "`failed_quality_metrics`" in quickstart
    assert "`benchmark_example_failed_trial_count`" in quickstart
    assert "example_repair_directives.profile=autoscraper-inspired-generated-example-repair-v1" in quickstart
    assert "`selector_drift_failed_trial_count`" in quickstart
    assert (
        "`selector_drift_repair_directives.profile=scrapling-robula-inspired-generated-selector-drift-repair-v1`"
        in quickstart
    )
    assert "accepted relocation 只作为 observation，不触发 repair" in quickstart
    assert "不包含 raw selectors、raw DOM" in quickstart
    assert "不是 selector relocation runtime" in quickstart
    assert "不会自动采用 relocated selector 或晋升脚本" in quickstart
    assert "`wanted_examples`、`negative_examples` 和 `field_examples`" in quickstart
    assert "不返回 raw example value" in quickstart
    assert "`validation_outcome_summary.failed_quality_metrics`" in quickstart
    assert "`validation_outcome_summary.failed_schema_fields`" in quickstart
    assert "`validation_outcome_summary.repair_targets`" in quickstart
    assert "`field_limit`" in quickstart
    assert "`field_count`" in quickstart
    assert "`field_total_count`" in quickstart
    assert "`field_truncated`" in quickstart
    assert "`failed_quality_metric_limit`" in quickstart
    assert "`failed_quality_metric_count`" in quickstart
    assert "`failed_quality_metric_total_count`" in quickstart
    assert "`failed_quality_metric_truncated`" in quickstart
    assert "`quality_repair_hints`" in quickstart
    assert "`failed_benchmark_schema_fields`" in quickstart
    assert "`benchmark_schema_repair_hints`" in quickstart
    assert "Generated Spec 路径" in quickstart
    assert "默认 `0`" in quickstart
    assert "不会覆盖 legacy `generate()` 路径" in quickstart
    assert "`generated_spec_save_policy` 写入模板脚本元数据" in quickstart
    assert "`generated_spec_browser_action_plan` 中写入 `browser_action.tool_name`" in quickstart
    assert "`browser_action.observation`" in quickstart
    assert "`browser_observation_count`" in quickstart
    assert "`field_quality_expectations` 会绑定到已声明 extraction field" in quickstart
    assert "`field_quality_summary`" in quickstart
    assert "`browser_action_summary`" in quickstart
    assert "`browser_trace_summary`" in quickstart
    assert "playwright-stagehand-inspired-browser-action-trace-summary-v1" in quickstart
    assert "`GET /api/generated-scripts/browser-trace-readiness-profile`" in quickstart
    assert "playwright-stagehand-inspired-generated-browser-trace-readiness-profile-v1" in quickstart
    assert "not_playwright_trace_zip_store" in quickstart
    assert "not_artifact_writer" in quickstart
    assert "raw_trace_not_returned" in quickstart
    assert "raw_dom_snapshot_persisted=false" in quickstart
    assert "failed_actions_preview_count" in quickstart
    assert "failed_actions_preview_truncated" in quickstart
    assert "not_playwright_trace_zip" in quickstart
    assert "not_dom_snapshot_store" in quickstart
    assert "not_screenshot_store" in quickstart
    assert "`render_label` 会先做 HTML escape" in quickstart
    assert "Python 字面量写入生成源码" in quickstart
    assert "`script_metadata` 会通过静态 AST literal 解析暴露" in quickstart
    assert "该 summary 路径不会 import 执行未审核脚本" in quickstart
    assert "`quality_expectations.min_non_empty_structured_fields`" in quickstart
    assert "`quality_expectations.require_probably_readable`" in quickstart
    assert "`quality_expectations.min_readability_score`" in quickstart
    assert "`quality_expectations.max_template_noise_ratio`" in quickstart
    assert "`quality_expectations.expected_useful_text_digest`" in quickstart
    assert "`useful_text_signature.digest`" in quickstart
    assert "`include_readability_signal=True`" in quickstart
    assert "`benchmark_quality_summary`" in quickstart
    assert "metric_result_limit" in quickstart
    assert "metric_result_count" in quickstart
    assert "metric_result_total_count" in quickstart
    assert "metric_result_truncated" in quickstart
    assert "metric_limit" in quickstart
    assert "metric_count" in quickstart
    assert "metric_total_count" in quickstart
    assert "metric_truncated" in quickstart
    assert "failed_metric_limit" in quickstart
    assert "failed_metric_count" in quickstart
    assert "failed_metric_total_count" in quickstart
    assert "failed_metric_truncated" in quickstart
    assert "`validation_outcome_summary`" in quickstart
    assert "great-expectations-guardrails-inspired-generated-validation-outcomes-v1" in quickstart
    assert "`GET /api/generated-scripts/validation-outcome-scorecard`" in quickstart
    assert "whylogs-inspired-generated-validation-profile-v1" in quickstart
    assert "failed_quality_metric_profile_limit" in quickstart
    assert "failed_quality_metric_profile_count" in quickstart
    assert "failed_quality_metric_profile_total_count" in quickstart
    assert "failed_quality_metric_profile_truncated" in quickstart
    assert "failed_schema_field_limit" in quickstart
    assert "failed_schema_field_count" in quickstart
    assert "failed_schema_field_total_count" in quickstart
    assert "failed_schema_field_truncated" in quickstart
    assert "failed_schema_field_profile_limit" in quickstart
    assert "failed_schema_field_profile_count" in quickstart
    assert "repair_target_profile_limit" in quickstart
    assert "repair_target_profile_count" in quickstart
    assert "repair_target_profile_total_count" in quickstart
    assert "repair_target_profile_truncated" in quickstart
    assert "failed_schema_field_profile_total_count" in quickstart
    assert "failed_schema_field_profile_truncated" in quickstart
    assert "runtime_failure_profile_limit" in quickstart
    assert "runtime_failure_profile_count" in quickstart
    assert "runtime_failure_profile_total_count" in quickstart
    assert "runtime_failure_profile_truncated" in quickstart
    assert "save_policy_repair_directive_profile_limit" in quickstart
    assert "save_policy_repair_directive_profile_count" in quickstart
    assert "save_policy_repair_directive_profile_total_count" in quickstart
    assert "save_policy_repair_directive_profile_truncated" in quickstart
    assert "storage_policy_repair_directive_profile_limit" in quickstart
    assert "storage_policy_repair_directive_profile_count" in quickstart
    assert "storage_policy_repair_directive_profile_total_count" in quickstart
    assert "storage_policy_repair_directive_profile_truncated" in quickstart
    assert "repair_attempt_source_profile_limit" in quickstart
    assert "repair_attempt_source_profile_count" in quickstart
    assert "repair_attempt_source_profile_total_count" in quickstart
    assert "repair_attempt_source_profile_truncated" in quickstart
    assert "`GET /api/generated-scripts/saved-information-scorecard`" in quickstart
    assert "unstructured-inspired-generated-saved-information-profile-v1" in quickstart
    assert "`GET /api/generated-scripts/structured-metadata-scorecard`" in quickstart
    assert "extruct-inspired-generated-structured-metadata-profile-v1" in quickstart
    assert "structured metadata hit rate" in quickstart
    assert "not_raw_metadata_values" in quickstart
    assert "not_schema_org_validation" in quickstart
    assert "field_profile_limit" in quickstart
    assert "field_profile_count" in quickstart
    assert "field_profile_total_count" in quickstart
    assert "field_profile_truncated" in quickstart
    assert "trigger_profile_limit" in quickstart
    assert "trigger_profile_count" in quickstart
    assert "trigger_profile_total_count" in quickstart
    assert "trigger_profile_truncated" in quickstart
    assert "reason_profile_limit" in quickstart
    assert "reason_profile_count" in quickstart
    assert "reason_profile_total_count" in quickstart
    assert "reason_profile_truncated" in quickstart
    assert "`GET /api/generated-scripts/repair-readiness-scorecard`" in quickstart
    assert "guardrails-instructor-inspired-generated-repair-readiness-profile-v1" in quickstart
    assert "storage-policy repair directive profiles" in quickstart
    assert "near-duplicate storage-skip candidate/cluster counts" in quickstart
    assert "near_duplicate_storage_skip_pressure" in quickstart
    assert "not_storage_skip_decision" in quickstart
    assert "not_payload_delete_decision" in quickstart
    assert "raw_text_not_returned" in quickstart
    assert "guardrails-instructor-inspired-generated-repair-attempt-summary-v1" in quickstart
    assert "`repair_attempt_source_counts`" in quickstart
    assert "`browser_escalation_summary`" in quickstart
    assert "stagehand-browser-use-inspired-browser-escalation-summary-v1" in quickstart
    assert "`GET /api/generated-scripts/browser-escalation-scorecard`" in quickstart
    assert "`GET /api/generated-scripts/ai-call-usage-scorecard`" in quickstart
    assert "`GET /api/generated-scripts/prompt-model-evaluation-scorecard`" in quickstart
    assert "`GET /api/generated-scripts/prompt-model-rollback-advisory-preview`" in quickstart
    assert "`runs_limit`" in quickstart
    assert "`runs_count`" in quickstart
    assert "`runs_truncated`" in quickstart
    assert "`input_run_limit`" in quickstart
    assert "`input_run_truncated`" in quickstart
    assert "openai-responses-generated-ai-call-usage-scorecard-v1" in quickstart
    assert "`token_usage_only`" in quickstart
    assert "prompt_key_profile_limit" in quickstart
    assert "prompt_key_profile_count" in quickstart
    assert "prompt_key_profile_total_count" in quickstart
    assert "prompt_key_profile_truncated" in quickstart
    assert "stage_profile_limit" in quickstart
    assert "stage_profile_count" in quickstart
    assert "stage_profile_total_count" in quickstart
    assert "stage_profile_truncated" in quickstart
    assert "model_profile_limit" in quickstart
    assert "model_profile_count" in quickstart
    assert "model_profile_total_count" in quickstart
    assert "model_profile_truncated" in quickstart
    assert "`top_token_call_profiles`" in quickstart
    assert "`top_token_call_limit`" in quickstart
    assert "`top_token_call_count`" in quickstart
    assert "`top_token_call_truncated`" in quickstart
    assert "`top_token_calls_bounded`" in quickstart
    assert "`operator_supplied_price_estimate_only`" in quickstart
    assert "`not_authoritative_price_estimate`" in quickstart
    assert "`not_budget_enforcement`" in quickstart
    assert "`single_process_response_cache_only`" in quickstart
    assert "`not_persistent_prompt_cache`" in quickstart
    assert "mlflow-evidently-inspired-generated-prompt-model-evaluation-scorecard-v1" in quickstart
    assert "prompt_model_profile_limit" in quickstart
    assert "prompt_model_profile_count" in quickstart
    assert "prompt_model_profile_total_count" in quickstart
    assert "prompt_model_profile_truncated" in quickstart
    assert "`not_offline_replay_executor`" in quickstart
    assert "`not_model_registry`" in quickstart
    assert "`not_prompt_rollout_controller`" in quickstart
    assert "`not_auto_rollback`" in quickstart
    assert "`not_training_job`" in quickstart
    assert "mlflow-evidently-inspired-generated-prompt-model-rollback-advisory-preview-v1" in quickstart
    assert "`read_only_rollback_advisory_preview`" in quickstart
    assert "`heuristic_thresholds_only`" in quickstart
    assert "`POST /api/generated-scripts/prompt-model-rollout-decision-record`" in quickstart
    assert "`GET /api/generated-scripts/prompt-model-rollout-decision-profile`" in quickstart
    assert "mlflow-evidently-inspired-generated-prompt-model-rollout-decision-record-v1" in quickstart
    assert "mlflow-evidently-inspired-generated-prompt-model-rollout-decision-profile-v1" in quickstart
    assert "generated_prompt_model_rollout_decisions" in quickstart
    assert "`decision_limit`" in quickstart
    assert "`decision_truncated`" in quickstart
    assert "`decided_by_hash_prefix`" in quickstart
    assert "`POST /api/generated-scripts/prompt-model-offline-replay-work-items-enqueue?limit=20`" in quickstart
    assert "`POST /api/generated-scripts/prompt-model-offline-replay-work-items/{work_item_id}/process-claimed`" in quickstart
    assert "`POST /api/generated-scripts/prompt-model-offline-replay-worker-tick`" in quickstart
    assert "generated-prompt-model-offline-replay-worker-daemon-run-v1" in quickstart
    assert "docker compose --profile generated-prompt-model-offline-replay-worker" in quickstart
    assert "`GET /api/generated-scripts/prompt-model-offline-replay-work-item-profile?limit=20`" in quickstart
    assert "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-enqueue-v1" in quickstart
    assert "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-process-claimed-v1" in quickstart
    assert "temporal-sqs-inspired-generated-prompt-model-offline-replay-worker-tick-v1" in quickstart
    assert "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-profile-v1" in quickstart
    assert "generated_prompt_model_offline_replay_work_items" in quickstart
    assert "`work_item_limit`" in quickstart
    assert "`work_item_truncated`" in quickstart
    assert "webarchiver-ai-provider-response-cache-event-v1" in quickstart
    assert "openai-responses-generated-ai-call-response-cache-summary-v1" in quickstart
    assert "`response_cache_observation_only`" in quickstart
    assert "`POST /api/generated-scripts/ai-call-quota-ledger-record?limit=20`" in quickstart
    assert "openai-responses-generated-ai-call-quota-ledger-record-v1" in quickstart
    assert "generated_ai_call_quota_ledger" in quickstart
    assert "webarchiver-ai-provider-circuit-breaker-policy-v1" in quickstart
    assert "stagehand-browser-use-inspired-browser-escalation-profile-v1" in quickstart
    assert "`escalation_advisory_run_count`" in quickstart
    assert "`not_automatic_trial_rerun`" in quickstart
    assert "`not_runtime_browser_capability_grant`" in quickstart
    assert "`raw_urls_not_returned`" in quickstart
    assert "`GET /api/generated-scripts/repair-plan`" in quickstart
    assert "guardrails-instructor-inspired-generated-repair-plan-v1" in quickstart
    assert "tighten_near_duplicate_storage_skip_policy" in quickstart
    assert "`GET /api/generated-scripts/promotion-readiness-profile`" in quickstart
    assert "great-expectations-whylogs-inspired-generated-promotion-readiness-profile-v1" in quickstart
    assert "`GET /api/generated-scripts/deployment-profile`" in quickstart
    assert "dagster-inspired-generated-crawler-deployment-profile-v1" in quickstart
    assert "`GET /api/generated-scripts/monitoring-window-capacity-plan`" in quickstart
    assert "dagster-nats-inspired-generated-monitoring-window-capacity-plan-v1" in quickstart
    assert "monitoring_window_hours=6" in quickstart
    assert "not_due_window_scan_runtime" in quickstart
    assert "`not_schedule_runtime`" in quickstart
    assert "`raw_script_source_not_returned`" in quickstart
    assert "near_duplicate_storage_skip_pressure_present" in quickstart
    assert "`promotion_status`" in quickstart
    assert "`blockers`" in quickstart
    assert "candidate_profile_limit" in quickstart
    assert "candidate_profile_count" in quickstart
    assert "candidate_profile_total_count" in quickstart
    assert "candidate_profile_truncated" in quickstart
    assert "`repair_batches`" in quickstart
    assert "repair_batch_limit" in quickstart
    assert "repair_batch_count" in quickstart
    assert "repair_batch_total_count" in quickstart
    assert "repair_batch_truncated" in quickstart
    assert "`raw_field_values_not_returned`" in quickstart
    assert "`quality_gate_status`" in quickstart
    assert "`not_prompt_retry`" in quickstart
    assert "`not_auto_runtime_repair_execution`" in quickstart
    assert "`expected_values`" in quickstart
    assert "`actual_values`" in quickstart
    assert "`missing_actual_count`" in quickstart
    assert "`failed_url_count`" in quickstart
    assert "bounded `failed_urls`" in quickstart
    assert "bounded `failed_examples`" in quickstart
    assert "failed_url_preview_limit" in quickstart
    assert "failed_url_preview_count" in quickstart
    assert "failed_url_preview_truncated" in quickstart
    assert "failed_example_preview_limit" in quickstart
    assert "failed_example_preview_count" in quickstart
    assert "failed_example_preview_truncated" in quickstart
    assert "`repair_hint`" in quickstart
    assert "列表摘要和单次 run 详情都会带上 `benchmark_quality_summary`" in quickstart
    assert "`platform_storage_summary`" in quickstart
    assert "`profile=apify-inspired-generated-run-v1`" in quickstart
    assert "`default_request_queue.source`" in quickstart
    assert "`pass_rate`" in quickstart
    assert "`metric_results`" in quickstart
    assert "`failed_expectation_count`" in quickstart
    assert "`GET /api/replay/{capture_kind}/{capture_id}/render`" in quickstart
    assert "`GET /api/replay/timemap?url=...`" in quickstart
    assert "`format=link`" in quickstart
    assert "`application/link-format`" in quickstart
    assert "`format=cdxj`" in quickstart
    assert "`application/cdxj+plain`" in quickstart
    assert "`format=ndjson`" in quickstart
    assert "`application/x-ndjson`" in quickstart
    assert "`timegate_url`" in quickstart
    assert "`timemap_urls`" in quickstart
    assert "`limit`" in quickstart
    assert "`cursor`" in quickstart
    assert "`page`" in quickstart
    assert "limit must be between 1 and 5000" in quickstart
    assert "timestamp:capture_kind:capture_id" in quickstart
    assert "bounded_timemap_page" in quickstart
    assert "cursor_uses_urlkey_timestamp_capture_id" in quickstart
    assert "not_full_timemap_when_has_more" in quickstart
    assert "replay_urlkey_capture_index" in quickstart
    assert "capture_table_scan_fallback" in quickstart
    assert "`Accept` header" in quickstart
    assert "显式 `format=` 参数优先于 `Accept`" in quickstart
    assert "按 `q=` quality values 选择最高优先级" in quickstart
    assert "URI-M 和 TimeGate `Link` headers 会同时暴露 JSON、link-format、CDXJ 和 NDJSON TimeMap relation" in quickstart
    assert "`GET /api/replay/cdxj-lookup-key?url=...&datetime=...`" in quickstart
    assert "pywb-cdxj-inspired-replay-lookup-key-v1" in quickstart
    assert "diagnostic_lookup_key_only" in quickstart
    assert "not_runtime_lookup" in quickstart
    assert "not_global_cdx_server" in quickstart
    assert "replay_urlkey_capture_index" in quickstart
    assert "minimal_persisted_index_exists" in quickstart
    assert "not_latest_pointer_index" in quickstart
    assert "not_warc_record_locator" in quickstart
    assert "not_access_control_decision" in quickstart
    assert "`GET /api/replay/lookup-profile?url=...&datetime=...`" in quickstart
    assert "openwayback-outbackcdx-inspired-replay-lookup-profile-v1" in quickstart
    assert "raw_url_not_returned" in quickstart
    assert "payload_bytes_not_returned" in quickstart
    assert "`GET /api/replay/{capture_kind}/{capture_id}/readiness-profile`" in quickstart
    assert "replayweb-pywb-inspired-uri-m-replay-readiness-profile-v1" in quickstart
    assert "not_full_browser_replay" in quickstart
    assert "artifact_paths_not_returned" in quickstart
    assert "`GET /api/replay/urlkey-index-plan`" in quickstart
    assert "pywb-outbackcdx-inspired-replay-urlkey-index-plan-v1" in quickstart
    assert "`GET /api/replay/urlkey-index-coverage-profile?limit=100`" in quickstart
    assert "outbackcdx-pywb-inspired-replay-urlkey-index-coverage-profile-v1" in quickstart
    assert "coverage_status_counts" in quickstart
    assert "freshness.index_lag_seconds" in quickstart
    assert "not_index_repair_job" in quickstart
    assert "payload_bytes_not_returned" in quickstart
    assert "not_warc_record_locator_source_of_truth" in quickstart
    assert "scheduler.url_identity.surt_canonical_key" in quickstart
    assert "surt_lookup_key_runtime" in quickstart
    assert "IDN host 会转成 punycode" in quickstart
    assert "`GET /api/replay/timegate?url=...`" in quickstart
    assert "`GET /api/replay/timegate-preview?url=...&datetime=...`" in quickstart
    assert "memento-pywb-openwayback-inspired-replay-timegate-preview-v1" in quickstart
    assert "selected_memento" in quickstart
    assert "selection_policy" in quickstart
    assert "read_only_timegate_preview" in quickstart
    assert "not_redirect_response" in quickstart
    assert "`Accept-Datetime` header 或 `datetime=...` query 参数" in quickstart
    assert "`Vary: accept-datetime`" in quickstart
    assert "302 response 不返回 `Memento-Datetime`" in quickstart
    assert "按 capture datetime 升序排列" in quickstart
    assert "父 capture 的 `finished_at` 做时间上界" in quickstart
    assert "GET 与 POST 候选之间按 capture datetime 跨类型选最新" in quickstart
    assert "缺失 committed resource capture 时" in quickstart
    assert "`PendingNetworkResponse`" in quickstart
    assert "`source_capture_kind/source_capture_id`" in quickstart
    assert "不设置 `used_at`" in quickstart
    assert "不是完整 browser-native WARC/proxy capture" in quickstart
    assert "`Memento-Datetime` 使用 `finished_at` 优先" in quickstart
    assert "`Link` 暴露 `<original-url>; rel=\"original\"`、`timegate` 和 `timemap` relation" in quickstart
    assert "`replay.memento` descriptor" in quickstart
    assert "`memento_url`、`timegate_url`、`timemap_url`、`timemap_urls`、headers、original URL" in quickstart
    assert "`evaluate_robots_policy(target_url, robots_body, user_agent=...)`" in quickstart
    assert "`ApexDomain.notes_json[\"robots_txt_body\"]`" in quickstart
    assert "`robots-disallowed`" in quickstart
    assert "`robots-crawl-delay`" in quickstart
    assert "`next_eligible_at`" in quickstart
    assert "`RobotsPolicyResult`" in quickstart
    assert "`crawl_delay_seconds`" in quickstart
    assert "`request_rate`" in quickstart
    assert "`source=\"robots_body\"`" in quickstart
    assert "`RobotsPolicyResult.to_evidence_json()`" in quickstart
    assert "`robots_policy_evidence`" in quickstart
    assert "`robots_body_not_available`" in quickstart
    assert "不会直接覆盖 topic relevance" in quickstart
    assert "`robots_policy`" in quickstart
    assert "`rendering_policy`" in quickstart
    assert "`browser_capture_mode=conditional`" in quickstart
    assert "`archive_proxy=not_configured`" in quickstart
    assert "`rendering-policy-always`" in quickstart
    assert "`rendering-policy-never`" in quickstart
    assert "`rendering_policy_evidence`" in quickstart
    assert "`selected_for_browser`" in quickstart
    assert "`not_selected_for_browser`" in quickstart
    assert "`respect_allow_disallow`" in quickstart
    assert "`respect_crawl_delay`" in quickstart
    assert "`respect_request_rate`" in quickstart
    assert "`navigate` / `click` / `type` / `wait` / `scroll` / `screenshot`" in decisions
    assert "generated_spec_browser_action_plan" in decisions
    assert "ACHE 提供 focused crawler" in decisions
    assert "`focus_policy`" in decisions
    assert "`soft-focus` + `score`" in decisions
    assert "`hard-focus` + `discard`" in decisions
    assert "hard-focus-source-irrelevant" in decisions
    assert "`topic_relevance`" in decisions
    assert "WebArchiver-Topic-Score" in decisions
    assert "Common Crawl" in decisions
    assert "warcio" in decisions
    assert "portable_formats.warc.writer" in decisions
    assert "WAT/WET" in decisions
    assert "Apache Lucene" in decisions
    assert "lightweight query analyzer" in decisions
    assert "多词 query 可以跨 readable text 与 structured fields 命中同一 capture" in decisions
    assert "纯标点 query 不会退化成 match-all" in decisions
    assert "`snippet_diagnostics`" in decisions
    assert "`term_field_matches`" in decisions
    assert "完整 query phrase 不在 snippet source field 中时" in decisions
    assert "Trafilatura" in decisions
    assert "Mozilla Readability" in decisions
    assert "jusText" in decisions
    assert "readability-lxml" in decisions
    assert "readable-text fallback" in decisions
    assert "sidebar、related、comments、share、ad、promo" in decisions
    assert "webarchiver-readable-html-text-fallback" in decisions
    assert "portable_formats.wet.readable_text_extraction" in decisions
    assert "`readability_signal`" in decisions
    assert "`is_probably_readable`" in decisions
    assert "indexed_fields_json.readable_text_extraction.readability_signal" in decisions
    assert "`template_noise_ratio`" in decisions
    assert "readability_signal.derived_metadata" in decisions
    assert "`document_title`" in decisions
    assert "`leading_heading`" in decisions
    assert "不是完整 article extraction" in decisions


def test_architecture_documents_capture_topic_relevance_metadata() -> None:
    architecture = _read("docs/architecture.md")

    assert "topic_relevance" in architecture
    assert "topic_score" in architecture
    assert "TopicFrontierState" in architecture
    assert "WebArchiver-Topic-Score" in architecture
    assert "CaptureSearchDocument" in architecture
    assert "indexed_fields_json.topic_relevance" in architecture
    assert "readable_search_index_hit_rate" in architecture
    assert "mean_readable_search_index_document_count" in architecture
    assert "low_noise_search_index_hit_rate" in architecture
    assert "mean_low_noise_search_index_document_count" in architecture
    assert "quality_yield_policy.low_noise_template_noise_ratio_max=0.25" in architecture
    assert "quality_yield_policy.readable_search_index_signal=readability_signal.is_probably_readable" in architecture
    assert "WAT/WET" in architecture
    assert "wat_file_not_generated" in architecture
    assert "Apache Lucene" in architecture
    assert "轻量 query analyzer" in architecture
    assert "snippet_diagnostics" in architecture
    assert "term_field_matches" in architecture
    assert "实际命中的 analyzed term" in architecture
    assert "纯标点 query 不会退化成 match-all" in architecture
    assert "src/webarchiver/scoring/topic_link_scorer.py" in architecture
    assert "`boilerplate_region_penalty`" in architecture
    assert "`feature_log`" in architecture
    assert "GET /api/topic-review/feature-log-capacity-plan" in architecture
    assert "vespa-river-inspired-topic-feature-log-capacity-plan-v1" in architecture
    assert "not_runtime_feature_store" in architecture
    assert "raw_page_text_not_returned" in architecture
    assert "GET /api/topic-review/frontier-ltr-feature-store-profile" in architecture
    assert "solr-ltr-inspired-frontier-feature-store-profile-v1" in architecture
    assert "raw_like_feature_name_count" in architecture
    assert "not_runtime_frontier_rerank" in architecture
    assert "GET /api/topic-review/active-learning-sample-plan" in architecture
    assert "river-vowpal-inspired-topic-active-learning-sample-plan-v1" in architecture
    assert "not_runtime_sampler" in architecture
    assert "not_review_queue_table" in architecture
    assert "GET /api/topic-review/active-learning-retention-plan" in architecture
    assert "river-label-studio-inspired-topic-active-learning-retention-plan-v1" in architecture
    assert "candidate_day_bucket_ttl_after_hot_retention" in architecture
    assert "not_runtime_review_queue" in architecture
    assert "not_candidate_delete_job" in architecture
    assert "GET /api/topic-review/active-learning-aging-pressure-plan" in architecture
    assert "river-label-studio-inspired-topic-active-learning-aging-pressure-plan-v1" in architecture
    assert "recommended_candidate_acceptance_rate" in architecture
    assert "not_runtime_sampler" in architecture
    assert "not_candidate_delete_job" in architecture
    assert "GET /api/topic-review/frontier-shard-capacity-plan" in architecture
    assert "ubicrawler-rendezvous-cassandra-inspired-frontier-shard-capacity-plan-v1" in architecture
    assert "worker_pressure" in architecture
    assert "not_runtime_queue_scan" in architecture
    assert "not_queue_table_creation" in architecture
    assert "`matched_signals`" in architecture
    assert "`topic_link_edges`" in architecture
    assert "source_url_id -> target_url_id" in architecture
    assert "webgraph-inspired-topic-link-arc-stream-v1" in architecture
    assert "GET /api/topic-review/topic-link-arc-stream" in architecture
    assert "GET /api/topic-review/topic-graph-host-domain-feature-profile" in architecture
    assert "commoncrawl-inspired-topic-link-host-domain-feature-profile-v1" in architecture
    assert "not_persisted_host_domain_graph_table" in architecture
    assert "keyset cursor" in architecture
    assert "API cursor 必须同时提供 `after_source_url_id` 和 `after_target_url_id`" in architecture
    assert "默认返回 1000 条、硬上限 10000 条" in architecture
    assert "不是 WebGraph/BVGraph 式压缩 hyperlink graph store" in architecture
    assert "training example features" in architecture
    assert "feature_log_coverage_rate" in architecture
    assert "feature_log_coverage_status" in architecture
    assert "matched_signal_counts" in architecture
    assert "topic-learning-deterministic-holdout-v1" in architecture
    assert "`training_validation_split.profile=topic-learning-deterministic-holdout-v1`" in architecture
    assert "`validation_holdout`" in architecture
    assert "`not_time_based_backtest`" in architecture
    assert "`nav` / `aside` / `sidebar` / `related` / `comment`" in architecture
    assert "readable-text fallback" in architecture
    assert "Trafilatura" in architecture
    assert "Mozilla Readability" in architecture
    assert "jusText" in architecture
    assert "readability-lxml" in architecture
    assert "sidebar、related、comments、share、ad、promo" in architecture
    assert "webarchiver-readable-html-text-fallback" in architecture
    assert "portable_formats.wet.readable_text_extraction" in architecture
    assert "src/webarchiver/readable_text.py" in architecture
    assert "readability_signal" in architecture
    assert "near_duplicate_signature" in architecture
    assert "simhash-inspired-readable-near-duplicate-signature-v1" in architecture
    assert "fingerprint_hex" in architecture
    assert "near_duplicate_evidence_only" in architecture
    assert "not_deduplication_decision" in architecture
    assert "is_probably_readable" in architecture
    assert "derived_metadata.document_title" in architecture
    assert "derived_metadata.leading_heading" in architecture
    assert "derived_metadata.language" in architecture
    assert "Apache Tika" in architecture
    assert "facets.language" in architecture
    assert "facets_metadata.source=result_side_bounded_items" in architecture
    assert "aggregation_scope=returned_items" in architecture
    assert "search_plan.profile=webarchiver-search-query-filter-plan-v1" in architecture
    assert "filters_affect_rank=false" in architecture
    assert "GET /api/search/index-capacity-plan" in architecture
    assert "lucene-tantivy-inspired-search-inverted-index-plan-v1" in architecture
    assert "GET /api/search/segment-merge-plan" in architecture
    assert "lucene-tantivy-inspired-search-segment-merge-plan-v1" in architecture
    assert "GET /api/search/query-fanout-plan" in architecture
    assert "lucene-tantivy-inspired-search-query-fanout-plan-v1" in architecture
    assert "scatter_gather_shard_top_k_merge" in architecture
    assert "GET /api/search/routing-partition-plan" in architecture
    assert "vespa-opensearch-inspired-search-routing-partition-plan-v1" in architecture
    assert "metadata_partition_pruning_before_scatter_gather" in architecture
    assert "not_cluster_routing_table" in architecture
    assert "not_distributed_query_executor" in architecture
    assert "not_payload_fetch_plan" in architecture
    assert "immutable_segments_with_background_merges" in architecture
    assert "not_tantivy_index_writer" in architecture
    assert "not_merge_scheduler" in architecture
    assert "not_runtime_search_backend" in architecture
    assert "not_lucene_index_writer" in architecture
    assert "not_index_side_aggregation" in architecture
    assert "GET /api/search?language=en-US" in architecture
    assert "SearchFilters.language" in architecture
    assert "readability_status" in architecture
    assert "GET /api/search?readability_status=probably_readable" in architecture
    assert "GET /api/search?max_template_noise_ratio=0.25" in architecture
    assert "GET /api/search?min_readability_score=100" in architecture
    assert "readability_score" in architecture
    assert "search confidence" in architecture
    assert "save_policy_summary" in architecture
    assert "field_quality_summary" in architecture
    assert "browser_action_summary" in architecture
    assert "browser_trace_summary" in architecture
    assert "playwright-stagehand-inspired-browser-action-trace-summary-v1" in architecture
    assert "GET /api/generated-scripts/browser-trace-readiness-profile" in architecture
    assert "GeneratedScriptRunService.browser_trace_readiness_profile()" in architecture
    assert "playwright-stagehand-inspired-generated-browser-trace-readiness-profile-v1" in architecture
    assert "not_playwright_trace_zip_store" in architecture
    assert "not_artifact_writer" in architecture
    assert "raw_trace" in architecture
    assert "raw_dom_snapshot_persisted=false" in architecture
    assert "failed_actions_preview_count" in architecture
    assert "failed_actions_preview_truncated" in architecture
    assert "not_playwright_trace_zip" in architecture
    assert "not_dom_snapshot_store" in architecture
    assert "not_screenshot_store" in architecture
    assert "saved_information_summary" in architecture
    assert "generated-crawler-saved-information-summary-v1" in architecture
    assert "field_limit" in architecture
    assert "field_count" in architecture
    assert "field_total_count" in architecture
    assert "field_truncated" in architecture
    assert "failed_quality_metric_limit" in architecture
    assert "failed_quality_metric_count" in architecture
    assert "failed_quality_metric_total_count" in architecture
    assert "failed_quality_metric_truncated" in architecture
    assert "failed_schema_field_limit" in architecture
    assert "failed_schema_field_count" in architecture
    assert "failed_schema_field_total_count" in architecture
    assert "failed_schema_field_truncated" in architecture
    assert "near_duplicate_storage_skip_advisory" in architecture
    assert "simhash-inspired-generated-near-duplicate-storage-skip-advisory-v1" in architecture
    assert "candidate_pair_limit" in architecture
    assert "candidate_pair_count" in architecture
    assert "candidate_pair_truncated" in architecture
    assert "not_raw_text_store" in architecture
    assert "not_template_deduplication_decision" in architecture
    assert "not_storage_skip_decision" in architecture
    assert "failed_schema_fields" in architecture
    assert "generated_spec_manifest_summary.profile=airbyte-inspired-generated-spec-manifest-summary-v1" in architecture
    assert "generation_json.generated_spec_comparable" in architecture
    assert "canonical JSON SHA-256 `manifest_hash`" in architecture
    assert "JSON boolean `use_generated_spec`" in architecture
    assert "非 boolean 会在调用 workflow 前返回 `400`" in architecture
    assert "`max_evaluation_repair_cycles`" in architecture
    assert "`generated_spec_repair_summary`" in architecture
    assert "`evaluation_repair_summary`" in architecture
    assert "repair_attempt_summary.profile=guardrails-instructor-inspired-generated-repair-attempt-summary-v1" in architecture
    assert "`repair_attempt_source_counts`" in architecture
    assert "`not_raw_repair_attempt_store`" in architecture
    assert "browser_escalation_summary.profile=stagehand-browser-use-inspired-browser-escalation-summary-v1" in architecture
    assert "`GET /api/generated-scripts/browser-escalation-scorecard`" in architecture
    assert "`GET /api/generated-scripts/ai-call-usage-scorecard`" in architecture
    assert "`GET /api/generated-scripts/prompt-model-evaluation-scorecard`" in architecture
    assert "`GET /api/generated-scripts/prompt-model-rollback-advisory-preview`" in architecture
    assert "`GET /api/generated-scripts/structured-metadata-scorecard`" in architecture
    assert "extruct-inspired-generated-structured-metadata-profile-v1" in architecture
    assert "`structured_metadata_summary`" in architecture
    assert "`not_raw_metadata_store`" in architecture
    assert "`runs_limit`" in architecture
    assert "`runs_count`" in architecture
    assert "`runs_truncated`" in architecture
    assert "`input_run_limit`" in architecture
    assert "`input_run_truncated`" in architecture
    assert "`ai_call_usage_scorecard.profile=openai-responses-generated-ai-call-usage-scorecard-v1`" in architecture
    assert "prompt_key_profile_limit" in architecture
    assert "prompt_key_profile_count" in architecture
    assert "prompt_key_profile_total_count" in architecture
    assert "prompt_key_profile_truncated" in architecture
    assert "stage_profile_limit" in architecture
    assert "stage_profile_count" in architecture
    assert "stage_profile_total_count" in architecture
    assert "stage_profile_truncated" in architecture
    assert "model_profile_limit" in architecture
    assert "model_profile_count" in architecture
    assert "model_profile_total_count" in architecture
    assert "model_profile_truncated" in architecture
    assert "`top_token_call_profiles`" in architecture
    assert "`top_token_call_truncated`" in architecture
    assert "`top_token_calls_bounded`" in architecture
    assert "`operator_supplied_price_estimate_only`" in architecture
    assert "openai-responses-generated-ai-provider-price-table-profile-v1" in architecture
    assert "generated_ai_provider_price_versions" in architecture
    assert "ai-provider-billing-reconciliation-record" in architecture
    assert "generated_ai_provider_billing_reconciliations" in architecture
    assert "openai-responses-generated-ai-provider-billing-reconciliation-record-v1" in architecture
    assert "ai-budget-approval-record" in architecture
    assert "generated_ai_budget_approvals" in architecture
    assert "openai-responses-generated-ai-budget-approval-profile-v1" in architecture
    assert "openai-responses-generated-ai-budget-approval-enforcement-v1" in architecture
    assert "WEBARCHIVER_AI_BUDGET_APPROVAL_ENFORCEMENT_ENABLED" in architecture
    assert "workflow-level provider-stage gate" in architecture
    assert "provider_stage" in architecture
    assert "`not_budget_enforcement`" in architecture
    assert "`single_process_response_cache_only`" in architecture
    assert "`not_persistent_prompt_cache`" in architecture
    assert "mlflow-evidently-inspired-generated-prompt-model-evaluation-scorecard-v1" in architecture
    assert "prompt_model_profile_limit" in architecture
    assert "prompt_model_profile_count" in architecture
    assert "prompt_model_profile_total_count" in architecture
    assert "prompt_model_profile_truncated" in architecture
    assert "not_offline_replay_executor" in architecture
    assert "not_model_registry" in architecture
    assert "not_prompt_rollout_controller" in architecture
    assert "not_auto_rollback" in architecture
    assert "not_training_job" in architecture
    assert "mlflow-evidently-inspired-generated-prompt-model-rollback-advisory-preview-v1" in architecture
    assert "read_only_rollback_advisory_preview" in architecture
    assert "heuristic_thresholds_only" in architecture
    assert "POST /api/generated-scripts/prompt-model-rollout-decision-record" in architecture
    assert "GET /api/generated-scripts/prompt-model-rollout-decision-profile" in architecture
    assert "mlflow-evidently-inspired-generated-prompt-model-rollout-decision-record-v1" in architecture
    assert "mlflow-evidently-inspired-generated-prompt-model-rollout-decision-profile-v1" in architecture
    assert "generated_prompt_model_rollout_decisions" in architecture
    assert "decided_by_hash_prefix" in architecture
    assert "not_prompt_config_writer" in architecture
    assert "POST /api/generated-scripts/prompt-model-offline-replay-work-items-enqueue" in architecture
    assert "POST /api/generated-scripts/prompt-model-offline-replay-work-items/{work_item_id}/process-claimed" in architecture
    assert "POST /api/generated-scripts/prompt-model-offline-replay-worker-tick" in architecture
    assert "generated-prompt-model-offline-replay-worker-daemon-run-v1" in architecture
    assert "GET /api/generated-scripts/prompt-model-offline-replay-work-item-profile" in architecture
    assert "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-enqueue-v1" in architecture
    assert "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-process-claimed-v1" in architecture
    assert "temporal-sqs-inspired-generated-prompt-model-offline-replay-worker-tick-v1" in architecture
    assert "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-profile-v1" in architecture
    assert "generated_prompt_model_offline_replay_work_items" in architecture
    assert "work_item_key" in architecture
    assert "holdout_sample_count" in architecture
    assert "offline_replay_work_item_enqueue_only" in architecture
    assert "webarchiver-ai-provider-response-cache-event-v1" in architecture
    assert "WEBARCHIVER_AI_RESPONSE_CACHE_BACKEND=local_json" in architecture
    assert "webarchiver-ai-provider-persistent-response-cache-entry-v1" in architecture
    assert "ai-response-cache-maintenance" in architecture
    assert "webarchiver-ai-provider-local-json-response-cache-maintenance-v1" in architecture
    assert "openai-responses-generated-ai-call-response-cache-summary-v1" in architecture
    assert "`response_cache_observation_only`" in architecture
    assert "POST /api/generated-scripts/ai-call-quota-ledger-record" in architecture
    assert "openai-responses-generated-ai-call-quota-ledger-record-v1" in architecture
    assert "generated_ai_call_quota_ledger" in architecture
    assert "webarchiver-ai-provider-circuit-breaker-policy-v1" in architecture
    assert "`browser_escalation_scorecard.profile=stagehand-browser-use-inspired-browser-escalation-profile-v1`" in architecture
    assert "`escalation_advisory_run_count`" in architecture
    assert "`trigger_profiles`" in architecture
    assert "`reason_counts`" in architecture
    assert "trigger_profile_limit" in architecture
    assert "trigger_profile_count" in architecture
    assert "trigger_profile_total_count" in architecture
    assert "trigger_profile_truncated" in architecture
    assert "reason_profile_limit" in architecture
    assert "reason_profile_count" in architecture
    assert "reason_profile_total_count" in architecture
    assert "reason_profile_truncated" in architecture
    assert "`raw_urls_not_returned`" in architecture
    assert "`previous_evaluation_failures`" in architecture
    assert "`failed_quality_metrics`" in architecture
    assert "`quality_repair_hints`" in architecture
    assert "`failed_benchmark_schema_fields`" in architecture
    assert "`benchmark_schema_repair_hints`" in architecture
    assert "`benchmark_example_failed_trial_count`" in architecture
    assert "example_repair_directives.profile=autoscraper-inspired-generated-example-repair-v1" in architecture
    assert "`selector_drift_failed_trial_count`" in architecture
    assert (
        "`selector_drift_repair_directives.profile=scrapling-robula-inspired-generated-selector-drift-repair-v1`"
        in architecture
    )
    assert "accepted relocation 只作为 observation，不触发 repair" in architecture
    assert "不复制 raw selector、raw DOM、raw URL" in architecture
    assert "自动采用 relocated selector" in architecture
    assert "`metadata.wanted_examples`、`metadata.negative_examples` 和 `metadata.field_examples`" in architecture
    assert "autoscraper-inspired-benchmark-example-expectations-v1" in architecture
    assert "只作用于 Generated Spec path" in architecture
    assert "legacy `generate()` path 不会进入该修复循环" in architecture
    assert "GeneratedSpecV1.model_json_schema(mode=\"validation\")" in architecture
    assert "`render_label` 先做 HTML escape" in architecture
    assert "Python 字面量写入源码" in architecture
    assert "extraction_spec.field_quality_expectations" in architecture
    assert "generated_spec_field_quality_expectations" in architecture
    assert "未知字段引用会在运行前被拒绝" in architecture
    assert "metadata.quality_expectations" in architecture
    assert "min_non_empty_structured_fields" in architecture
    assert "require_probably_readable" in architecture
    assert "min_readability_score" in architecture
    assert "max_template_noise_ratio" in architecture
    assert "expected_useful_text_digest" in architecture
    assert "useful_text_signature.digest" in architecture
    assert "include_readability_signal=True" in architecture
    assert "benchmark_quality_summary" in architecture
    assert "metric_result_limit" in architecture
    assert "metric_result_count" in architecture
    assert "metric_result_total_count" in architecture
    assert "metric_result_truncated" in architecture
    assert "metric_limit" in architecture
    assert "metric_count" in architecture
    assert "metric_total_count" in architecture
    assert "metric_truncated" in architecture
    assert "failed_metric_limit" in architecture
    assert "failed_metric_count" in architecture
    assert "failed_metric_total_count" in architecture
    assert "failed_metric_truncated" in architecture
    assert "validation_outcome_summary" in architecture
    assert "validation_outcome_summary.failed_quality_metrics" in architecture
    assert "validation_outcome_summary.failed_schema_fields" in architecture
    assert "validation_outcome_summary.repair_targets" in architecture
    assert "great-expectations-guardrails-inspired-generated-validation-outcomes-v1" in architecture
    assert "validation_outcome_scorecard.profile=whylogs-inspired-generated-validation-profile-v1" in architecture
    assert "failed_quality_metric_profile_limit" in architecture
    assert "failed_quality_metric_profile_count" in architecture
    assert "failed_quality_metric_profile_total_count" in architecture
    assert "failed_quality_metric_profile_truncated" in architecture
    assert "failed_schema_field_profile_limit" in architecture
    assert "failed_schema_field_profile_count" in architecture
    assert "failed_schema_field_profile_total_count" in architecture
    assert "failed_schema_field_profile_truncated" in architecture
    assert "repair_target_profile_limit" in architecture
    assert "repair_target_profile_count" in architecture
    assert "repair_target_profile_total_count" in architecture
    assert "repair_target_profile_truncated" in architecture
    assert "saved_information_scorecard.profile=unstructured-inspired-generated-saved-information-profile-v1" in architecture
    assert "field_profile_limit" in architecture
    assert "field_profile_count" in architecture
    assert "field_profile_total_count" in architecture
    assert "field_profile_truncated" in architecture
    assert "near_duplicate_storage_skip_advisory_run_count" in architecture
    assert "near_duplicate_storage_skip_candidate_count" in architecture
    assert "near_duplicate_storage_skip_cluster_count" in architecture
    assert "repair_readiness_scorecard.profile=guardrails-instructor-inspired-generated-repair-readiness-profile-v1" in architecture
    assert "runtime_failure_profile_limit" in architecture
    assert "runtime_failure_profile_count" in architecture
    assert "runtime_failure_profile_total_count" in architecture
    assert "runtime_failure_profile_truncated" in architecture
    assert "save_policy_repair_directive_profile_limit" in architecture
    assert "save_policy_repair_directive_profile_count" in architecture
    assert "save_policy_repair_directive_profile_total_count" in architecture
    assert "save_policy_repair_directive_profile_truncated" in architecture
    assert "storage_policy_repair_directive_profile_limit" in architecture
    assert "storage_policy_repair_directive_profile_count" in architecture
    assert "storage_policy_repair_directive_profile_total_count" in architecture
    assert "storage_policy_repair_directive_profile_truncated" in architecture
    assert "repair_attempt_source_profile_limit" in architecture
    assert "repair_attempt_source_profile_count" in architecture
    assert "repair_attempt_source_profile_total_count" in architecture
    assert "repair_attempt_source_profile_truncated" in architecture
    assert "storage-policy repair directive profiles" in architecture
    assert "near-duplicate storage pressure" in architecture
    assert "near_duplicate_storage_skip_pressure" in architecture
    assert "not_storage_skip_decision" in architecture
    assert "not_payload_delete_decision" in architecture
    assert "raw_text_not_returned" in architecture
    assert "browser_escalation_scorecard.profile=stagehand-browser-use-inspired-browser-escalation-profile-v1" in architecture
    assert "generated_repair_plan.profile=guardrails-instructor-inspired-generated-repair-plan-v1" in architecture
    assert "batch_type=storage_policy" in architecture
    assert "tighten_near_duplicate_storage_skip_policy" in architecture
    assert "promotion_readiness_profile.profile=great-expectations-whylogs-inspired-generated-promotion-readiness-profile-v1" in architecture
    assert "generated_crawler_deployment_profile.profile=dagster-inspired-generated-crawler-deployment-profile-v1" in architecture
    assert "generated_monitoring_window_capacity_plan.profile=dagster-nats-inspired-generated-monitoring-window-capacity-plan-v1" in architecture
    assert "bounded_due_window_scan_by_site_topic_hash" in architecture
    assert "not_due_window_scan_runtime" in architecture
    assert "not_dagster_asset_graph" in architecture
    assert "not_schedule_runtime" in architecture
    assert "raw_script_source_not_returned" in architecture
    assert "max_near_duplicate_storage_skip_candidate_count=0" in architecture
    assert "near_duplicate_storage_skip_pressure_present" in architecture
    assert "promotion_status" in architecture
    assert "blockers" in architecture
    assert "candidate_profile_limit" in architecture
    assert "candidate_profile_count" in architecture
    assert "candidate_profile_total_count" in architecture
    assert "candidate_profile_truncated" in architecture
    assert "repair_batches" in architecture
    assert "repair_batch_limit" in architecture
    assert "repair_batch_count" in architecture
    assert "repair_batch_total_count" in architecture
    assert "repair_batch_truncated" in architecture
    assert "prompt_context_policy" in architecture
    assert "raw_field_values_not_returned" in architecture
    assert "not_auto_activation_decision" in architecture
    assert "expected_values" in architecture
    assert "actual_values" in architecture
    assert "missing_actual_count" in architecture
    assert "failed_url_count" in architecture
    assert "bounded `failed_urls`" in architecture
    assert "bounded `failed_examples`" in architecture
    assert "failed_url_preview_limit" in architecture
    assert "failed_url_preview_count" in architecture
    assert "failed_url_preview_truncated" in architecture
    assert "failed_example_preview_limit" in architecture
    assert "failed_example_preview_count" in architecture
    assert "failed_example_preview_truncated" in architecture
    assert "`repair_hint`" in architecture
    assert "列表摘要和单次 run 详情中的 `benchmark_quality_summary`" in architecture
    assert "platform_storage_summary" in architecture
    assert "apify-inspired-generated-run-v1" in architecture
    assert "default_request_queue.source=benchmark_dataset" in architecture
    assert "pass_rate" in architecture
    assert "metric_results" in architecture
    assert "failed_expectation_count" in architecture
    assert "普通 capture API 不默认附加该派生信号" in architecture
    assert "Google robotstxt / RFC 9309" in architecture
    assert "evaluate_robots_policy(target_url, robots_body, user_agent=...)" in architecture
    assert "`ApexDomain.notes_json[\"robots_txt_body\"]`" in architecture
    assert "`robots-disallowed`" in architecture
    assert "`robots-crawl-delay`" in architecture
    assert "`next_eligible_at`" in architecture
    assert "RobotsPolicyResult" in architecture
    assert "RobotsPolicyResult.to_evidence_json()" in architecture
    assert "source=\"robots_body\"" in architecture
    assert "`robots_policy_evidence`" in architecture
    assert "`robots_body_not_available`" in architecture
    assert "Brozzler" in architecture
    assert "`rendering_policy`" in architecture
    assert "`browser_capture_mode=conditional`" in architecture
    assert "`archive_proxy=not_configured`" in architecture
    assert "`rendering-policy-always`" in architecture
    assert "`rendering-policy-never`" in architecture
    assert "`rendering_policy_evidence`" in architecture
    assert "`selected_for_browser`" in architecture
    assert "`not_selected_for_browser`" in architecture
    assert "`Crawl-delay` / `Request-rate`" in architecture
    assert "`robots_policy`" in architecture
    assert "`respect_allow_disallow`" in architecture
    assert "`respect_crawl_delay`" in architecture
    assert "`respect_request_rate`" in architecture
    assert "`GET /api/replay/{capture_kind}/{capture_id}/render`" in architecture
    assert "`Memento-Datetime` 使用 `finished_at` 优先" in architecture
    assert "`Link` 暴露 `<original-url>; rel=\"original\"`、`timegate` 和 `timemap` relation" in architecture
    assert "`GET /api/replay/timemap?url=...`" in architecture
    assert "`format=link`" in architecture
    assert "`application/link-format`" in architecture
    assert "`format=cdxj`" in architecture
    assert "`application/cdxj+plain`" in architecture
    assert "`format=ndjson`" in architecture
    assert "`application/x-ndjson`" in architecture
    assert "`timegate_url`" in architecture
    assert "`timemap_urls`" in architecture
    assert "`limit`" in architecture
    assert "`cursor`" in architecture
    assert "`page`" in architecture
    assert "timestamp:capture_kind:capture_id" in architecture
    assert "bounded_timemap_page" in architecture
    assert "cursor_uses_urlkey_timestamp_capture_id" in architecture
    assert "not_full_timemap_when_has_more" in architecture
    assert "replay_urlkey_capture_index" in architecture
    assert "capture_table_scan_fallback" in architecture
    assert "`Accept` header" in architecture
    assert "显式 `format=` 参数优先于 `Accept`" in architecture
    assert "按 `q=` quality values 选择最高优先级" in architecture
    assert "URI-M 和 TimeGate `Link` headers 会同时暴露 JSON、link-format、CDXJ 和 NDJSON TimeMap relation" in architecture
    assert "`GET /api/replay/cdxj-lookup-key?url=...&datetime=...`" in architecture
    assert "pywb-cdxj-inspired-replay-lookup-key-v1" in architecture
    assert "diagnostic_lookup_key_only" in architecture
    assert "not_runtime_lookup" in architecture
    assert "not_global_cdx_server" in architecture
    assert "replay_urlkey_capture_index" in architecture
    assert "minimal_persisted_index_exists" in architecture
    assert "not_latest_pointer_index" in architecture
    assert "not_warc_record_locator" in architecture
    assert "not_access_control_decision" in architecture
    assert "`GET /api/replay/lookup-profile?url=...&datetime=...`" in architecture
    assert "openwayback-outbackcdx-inspired-replay-lookup-profile-v1" in architecture
    assert "persisted-index-or-fallback lookup profile" in architecture
    assert "`GET /api/replay/{capture_kind}/{capture_id}/readiness-profile`" in architecture
    assert "replayweb-pywb-inspired-uri-m-replay-readiness-profile-v1" in architecture
    assert "not_full_browser_replay" in architecture
    assert "artifact_paths_not_returned" in architecture
    assert "`GET /api/replay/urlkey-index-plan`" in architecture
    assert "pywb-outbackcdx-inspired-replay-urlkey-index-plan-v1" in architecture
    assert "`GET /api/replay/urlkey-index-coverage-profile?limit=100`" in architecture
    assert "outbackcdx-pywb-inspired-replay-urlkey-index-coverage-profile-v1" in architecture
    assert "coverage_status_counts" in architecture
    assert "freshness.index_lag_seconds" in architecture
    assert "not_index_repair_job" in architecture
    assert "not_warc_record_locator_source_of_truth" in architecture
    assert "scheduler.url_identity.surt_canonical_key" in architecture
    assert "surt_lookup_key_runtime" in architecture
    assert "IDN punycode" in architecture
    assert "`GET /api/replay/timegate?url=...`" in architecture
    assert "`GET /api/replay/timegate-preview?url=...&datetime=...`" in architecture
    assert "memento-pywb-openwayback-inspired-replay-timegate-preview-v1" in architecture
    assert "selected_memento" in architecture
    assert "selection_policy" in architecture
    assert "read_only_timegate_preview" in architecture
    assert "not_redirect_response" in architecture
    assert "`Accept-Datetime` header 或 `datetime=...` query 参数" in architecture
    assert "`Vary: accept-datetime`" in architecture
    assert "302 response 不返回 `Memento-Datetime`" in architecture
    assert "按 capture datetime 升序排列" in architecture
    assert "父 capture 的 `finished_at`" in architecture
    assert "GET 与 POST 候选之间按 capture datetime 跨类型选最新" in architecture
    assert "缺失 committed resource capture 时" in architecture
    assert "`PendingNetworkResponse`" in architecture
    assert "`source_capture_kind/source_capture_id`" in architecture
    assert "不设置 `used_at`" in architecture
    assert "不是完整 browser-native WARC/proxy capture" in architecture
    assert "`replay.memento` descriptor" in architecture
    assert "`memento_url`、`timegate_url`、`timemap_url`、`timemap_urls`、headers、original URL" in architecture
    assert "审计 URI-M / TimeGate / TimeMap readiness" in architecture
    assert "TopicLearningService.create_learning_run()" in architecture
    assert "`parameter_drift`" in architecture
    assert "`parameter_drift_too_large`" in architecture
    assert "`training_validation_split.profile=topic-learning-deterministic-holdout-v1`" in architecture
    assert "`validation_holdout`" in architecture
    assert "`GET /api/frontier/topic-calibration-drift-profile`" in architecture
    assert "`evidently-river-inspired-topic-calibration-drift-profile-v1`" in architecture
    assert "`GET /api/topic-review/scorer-maintenance-profile`" in architecture
    assert "`evidently-river-inspired-topic-scorer-maintenance-profile-v1`" in architecture
    assert "`create_learning_run_manual_review`" in architecture
    assert "`does_not_create_learning_run`" in architecture
    assert "`raw_urls_not_returned`" in architecture
    assert "Crawler-Commons" in architecture
    assert "src/webarchiver/scheduler/sitemaps.py" in architecture
    assert "parse_robots_sitemaps()" in architecture
    assert "parse_sitemap()" in architecture
    assert "`Sitemap:`" in architecture
    assert "whitespace-prefixed inline comments" in architecture
    assert "UTF-8 BOM" in architecture
    assert "priority_hint" in architecture
    assert "revisit_hint" in architecture
    assert "`always` / `hourly` -> `rapid`" in architecture
    assert "`never` -> `rare`" in architecture
    assert "ignored sitemap url entry without loc" in architecture
    assert "ignored sitemap index entry without loc" in architecture
    assert "ignored RSS sitemap item without link" in architecture
    assert "ignored Atom sitemap entry without link" in architecture
    assert "ignored invalid sitemap lastmod" in architecture
    assert "ignored invalid sitemap changefreq" in architecture
    assert "ignored invalid sitemap priority" in architecture
    assert "non-finite priority" in architecture
    assert "same-site sitemap index scope" in architecture
    assert "ignored sitemap index changefreq" in architecture
    assert "ignored sitemap index priority" in architecture
    assert "GET /api/frontier/sitemap-refresh-capacity-plan" in architecture
    assert "crawler-commons-inspired-sitemap-refresh-capacity-plan-v1" in architecture
    assert "scheduler.sitemaps.sitemap_refresh_capacity_plan()" in architecture
    assert "bounded same-site recursive sitemap index" in architecture
    assert "not_sitemap_fetcher" in architecture
    assert "not_recursive_sitemap_runtime" in architecture
    assert "not_frontier_enqueue" in architecture
    assert "Apache Nutch" in architecture
    assert "`FetchSchedule` / `AdaptiveFetchSchedule`" in architecture
    assert "`refetch_policy`" in architecture
    assert "`path_heuristics.revisit_hint`" in architecture
    assert "`TopicFrontierState.revisit_after`" in architecture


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


def test_timescaledb_research_note_tracks_attempt_retention_plan_extensions() -> None:
    content = _read("docs/external-project-research/timescaledb/README.md")

    for phrase in (
        "TimescaleDB",
        "hypertable",
        "continuous aggregate",
        "frontier_attempt_retention_plan()",
        "GET /api/frontier/attempt-retention-plan",
        "timescaledb-inspired-frontier-attempt-hot-store-plan-v1",
        "timescaledb-inspired-frontier-attempt-continuous-aggregate-plan-v1",
        "hypertable_with_compressed_chunks",
        "compression_policy.compress_after_days",
        "retention_policy.drop_after_days",
        "host_attempt_hourly_v1",
        "topic_label_daily_v1",
        "scorer_version_daily_kpi_v1",
        "not_timescaledb_extension_install",
        "not_hypertable_migration",
        "not_continuous_aggregate_creation",
    ):
        assert phrase in content


def test_citus_research_note_and_docs_track_frontier_distribution_plan() -> None:
    research = _read("docs/external-project-research/citus/README.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")

    shared_phrases = (
        "frontier_citus_distribution_plan()",
        "GET /api/frontier/citus-distribution-plan",
        "citus-inspired-frontier-distribution-plan-v1",
        "citus_co_located_frontier_hot_tables_by_host_hash",
        "host_hash_prefix",
        "frontier_host_locality",
        "urls",
        "topic_frontier_states",
        "frontier_ready_queue",
        "frontier_attempts",
        "frontier_leases",
        "topic_scorer_versions",
        "frontier_strategy_versions",
        "route_packages",
        "domain_route_packages",
        "codebooks",
        "not_citus_extension_install",
        "not_distributed_table_migration",
        "not_shard_rebalance_operation",
        "not_application_id_generator",
        "not_cross_shard_foreign_key_validation",
        "not_runtime_query_router",
    )

    for content in (research, decisions, architecture, quickstart, schema):
        for phrase in shared_phrases:
            assert phrase in content

    for phrase in (
        "Citus",
        "distribution column",
        "colocation",
        "reference_table_candidates",
    ):
        assert phrase in research

    assert "query_routing_requirements" in decisions
    assert "query_routing_requirements" in quickstart
    assert "query_routing_requirements" in schema
    assert "test_frontier_citus_distribution_plan_maps_hot_tables_to_colocated_host_hash" in decisions
    assert "test_url_citus_distribution_plan_rejects_invalid_request" in decisions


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


def test_docs_record_frontier_ready_queue_single_sql_claim_plan_boundary() -> None:
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    pgmq = _read("docs/external-project-research/pgmq/README.md")

    shared_phrases = (
        "GET /api/frontier/ready-queue/single-sql-claim-plan",
        "pgmq-inspired-ready-queue-single-sql-claim-plan-v1",
        "frontier_ready_queue_single_sql_claim_plan()",
        "select_for_update_skip_locked_plus_update_returning_visibility_timeout",
        "estimated_in_flight_visibility_row_count",
        "estimated_claim_state_gibibytes",
        "single_sql_claim_contract",
        "pgmq_read_select_for_update_skip_locked_update_vt_returning",
        "add_or_reuse_claim_expires_at_visibility_column",
        "single_statement_candidate_lock_and_claim_update",
        "stale_projection_rejection_before_attempt_creation",
        "host_budget_capacity_check_before_returning_claim",
        "idempotent_result_commit_key_remains_frontier_lease_attempt_url",
        "manual_rollout_after_claim_pressure_profile_is_healthy",
        "not_pgmq_extension_install",
        "not_single_sql_claim_runtime",
        "not_ready_queue_migration",
        "not_visibility_timeout_column_migration",
        "not_background_reclaim_scheduler",
        "not_claim_order_change",
        "not_frontier_claim",
        "not_crawler_execution",
        "not_exactly_once_commit",
        "raw_worker_identity_not_returned",
    )
    for content in (decisions, architecture, quickstart, schema, pgmq):
        for phrase in shared_phrases:
            assert phrase in content

    assert "test_frontier_ready_queue_single_sql_claim_plan_sizes_pgmq_style_visibility_claim" in decisions
    assert "test_frontier_ready_queue_single_sql_claim_plan_route_delegates_to_runner" in decisions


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
        "frontier_lease_attempt_url",
        "worker_claim_source",
        "late_or_duplicate_worker_results_must_reuse_commit_key",
        "commit_key_digest_prefix",
        "bounded_claimed_ready_rows_only",
        "bounded_recent_terminal_attempts_only",
        "not_live_claim",
        "not_worker_tick",
        "not_lease_renewal",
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


def test_docs_record_urlfrontier_service_contract_plan_boundary() -> None:
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    research_index = _read("docs/external-project-research/README.md")
    url_frontier = _read("docs/external-project-research/url-frontier/README.md")

    shared_phrases = (
        "GET /api/frontier/service-contract-plan",
        "urlfrontier-inspired-frontier-service-contract-plan-v1",
        "frontier_service_contract_plan()",
        "frontier_service_pull_geturls_push_seturls",
        "GetURLs",
        "SetURLs",
        "crawler_commons_url_frontier_grpc_geturls_seturls",
        "not_grpc_service",
        "not_urlfrontier_implementation",
        "not_batch_geturls_runtime",
        "not_seturls_ingest_runtime",
        "not_frontier_backend_replacement",
        "not_worker_auth_protocol",
        "raw_urls_not_returned",
    )
    for content in (decisions, architecture, quickstart, schema, url_frontier):
        for phrase in shared_phrases:
            assert phrase in content

    assert "url-frontier/" in research_index
    assert "ListQueues" in decisions
    assert "DeleteQueue" in decisions
    assert "FrontierRunner" in decisions
    assert "FrontierRunner" in architecture
    assert "frontier_result_commit" in quickstart
    assert "frontier_attempts.result_json" in quickstart
    assert "topic_frontier_states" in quickstart
    assert "discovered_url_upsert_path" in quickstart
    assert "not_grpc_service" in url_frontier
    assert "test_frontier_service_contract_plan_sizes_urlfrontier_geturls_seturls_boundary" in decisions
    assert "test_frontier_service_contract_plan_rejects_invalid_request" in decisions


def test_docs_record_host_politeness_token_bucket_capacity_plan_boundary() -> None:
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    research_index = _read("docs/external-project-research/README.md")
    crawler4j = _read("docs/external-project-research/crawler4j/README.md")

    shared_phrases = (
        "GET /api/frontier/host-politeness-token-bucket-plan",
        "scrapy-heritrix-bubing-inspired-host-politeness-token-bucket-plan-v1",
        "frontier_host_politeness_token_bucket_plan()",
        "host_slot_token_bucket_with_lazy_refill",
        "Scrapy AutoThrottle",
        "Heritrix",
        "crawler4j",
        "BUbiNG",
        "Mercator front/back queues",
        "periodic refill anti-pattern",
        "not_runtime_token_bucket",
        "not_autothrottle_controller",
        "not_host_budget_mutation",
        "not_ready_queue_claim_gate",
        "not_robots_fetcher",
        "not_worker_lease",
        "raw_hosts_not_returned",
        "raw_urls_not_returned",
    )
    for content in (decisions, architecture, quickstart, schema, crawler4j):
        for phrase in shared_phrases:
            assert phrase in content

    assert "crawler4j/" in research_index
    assert "CrawlConfig.setPolitenessDelay()" in crawler4j
    assert "setResumableCrawling(true)" in crawler4j
    assert "host_budget_states" in decisions
    assert "frontier_ready_queue" in decisions
    assert "token_available_and_next_available_at_before_ready_row_claim" in decisions
    assert "test_frontier_host_politeness_token_bucket_plan_sizes_host_slot_state" in decisions
    assert "test_host_politeness_token_bucket_plan_returns_capacity_diagnostic" in decisions
    assert "test_host_politeness_token_bucket_plan_rejects_invalid_request" in decisions


def test_docs_record_frontier_refetch_due_window_capacity_plan_boundary() -> None:
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    research_index = _read("docs/external-project-research/README.md")
    apache_nutch = _read("docs/external-project-research/apache-nutch/README.md")
    apache_stormcrawler = _read("docs/external-project-research/apache-stormcrawler/README.md")

    shared_phrases = (
        "GET /api/frontier/refetch-due-window-plan",
        "nutch-stormcrawler-inspired-frontier-refetch-due-window-plan-v1",
        "frontier_refetch_due_window_plan()",
        "crawldb_fetch_time_plus_ready_bucket_due_window",
        "FetchSchedule",
        "AdaptiveFetchSchedule",
        "StormCrawler",
        "topic_frontier_states.next_eligible_at",
        "topic_frontier_states.revisit_after",
        "not_adaptive_fetchschedule_runtime",
        "not_status_stream_runtime",
        "not_runtime_due_window_scanner",
        "not_ready_queue_mutation",
        "not_http_validator",
        "not_content_change_detector",
        "raw_urls_not_returned",
        "payload_bytes_not_read",
    )
    for content in (decisions, architecture, quickstart, schema, apache_nutch, apache_stormcrawler):
        for phrase in shared_phrases:
            assert phrase in content

    assert "apache-nutch/" in research_index
    assert "FetchSchedule / AdaptiveFetchSchedule-inspired refetch due-window capacity plan" in research_index
    assert "apache-stormcrawler/" in research_index
    assert "status stream / next fetch date-inspired refetch due-window capacity plan" in research_index
    assert "nutch_fetchschedule_shouldfetch_fetch_time_interval" in decisions
    assert "nutch_adaptive_fetchschedule_changed_notmodified_interval_adjustment" in decisions
    assert "stormcrawler_status_stream_next_fetch_date" in decisions
    assert "estimated_due_rows_per_ready_bucket_per_shard" in quickstart
    assert "estimated_changed_url_count" in decisions
    assert "estimated_unchanged_url_count" in decisions
    assert "http_304_not_modified" in decisions
    assert "etag_last_modified_validator" in decisions
    assert "payload_digest_or_readable_text_signature_delta" in decisions
    assert "not_frontier_claim" in decisions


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


def test_docs_record_frontier_opic_cash_capacity_plan_boundary() -> None:
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    research_index = _read("docs/external-project-research/README.md")
    opic = _read("docs/external-project-research/opic/README.md")

    shared_phrases = (
        "GET /api/frontier/opic-cash-capacity-plan",
        "opic-nutch-inspired-frontier-cash-capacity-plan-v1",
        "frontier_opic_cash_capacity_plan()",
        "online_page_importance_cash_state_without_link_matrix",
        "OPIC",
        "Online Page Importance Computation",
        "OPICScoringFilter",
        "estimated_daily_propagation_event_count",
        "estimated_retained_propagation_event_count",
        "cash_state_row_shape",
        "propagation_event_shape",
        "opic_cash_bucket_as_additive_priority_feature",
        "opic_cash_never_overrides_topic_suppression_or_host_budget",
        "topic_link_edges",
        "topic_link_observations",
        "frontier_attempts",
        "topic_frontier_states",
        "frontier_ready_queue",
        "opic_cash_not_persisted",
        "outlink_cash_delta_not_materialized",
        "priority_formula_does_not_include_opic_cash",
        "no_adaptive_opic_window_runtime",
        "not_runtime_opic_scoring_filter",
        "not_cash_propagation_job",
        "not_priority_mutation",
        "not_full_link_matrix_store",
        "not_pagerank_batch_job",
        "not_frontier_claim",
        "not_crawler_execution",
        "not_strategy_activation",
        "raw_urls_not_returned",
        "raw_page_text_not_returned",
        "outlink_lists_not_returned",
    )
    for content in (decisions, architecture, quickstart, schema, opic):
        for phrase in shared_phrases:
            assert phrase in content

    assert "opic/" in research_index
    assert "online page-importance cash capacity plan" in research_index
    assert "GET /api/frontier/opic-cash-capacity-plan" in research_index
    assert "opic_adaptive_online_page_importance_computation" in decisions
    assert "apache_nutch_opicscoringfilter" in decisions
    assert "CrawlDatum.getScore()" in decisions
    assert "test_frontier_opic_cash_capacity_plan_sizes_compact_online_importance_state" in decisions
    assert "test_url_opic_cash_capacity_plan_returns_compact_capacity_diagnostic" in decisions
    assert "test_url_opic_cash_capacity_plan_rejects_invalid_request" in decisions


def test_docs_record_frontier_logged_bandit_feedback_capacity_plan_boundary() -> None:
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    research_index = _read("docs/external-project-research/README.md")
    open_bandit = _read("docs/external-project-research/open-bandit-pipeline/README.md")
    vowpal_wabbit = _read("docs/external-project-research/vowpal-wabbit/README.md")

    core_docs = (decisions, architecture, quickstart, schema)
    core_phrases = (
        "GET /api/topic-review/frontier-logged-bandit-feedback-capacity-plan",
        "open-bandit-vowpal-inspired-frontier-logged-bandit-feedback-capacity-plan-v1",
        "frontier_logged_bandit_feedback_capacity_plan()",
        "compact_context_action_reward_propensity_rows",
        "Open Bandit Pipeline",
        "Vowpal Wabbit",
        "action:cost:probability",
        "action_probability",
        "behavior_policy_required=true",
        "action_probability_required=true",
        "frontier_decision_audits",
        "frontier_attempts",
        "topic_page_labels",
        "branch_yield_metrics",
        "open-bandit-vowpal-metarank-inspired-frontier-logged-feedback-metadata-v1",
        "frontier_runtime_deterministic_policy",
        "behavior_policy_kind=deterministic_best_first",
        "action_probability=1.0",
        "selection_probability=1.0",
        "deterministic_selected_action_probability",
        "selected_runtime_action_probability_logged_as_deterministic_propensity_only",
        "historical_decisions_may_lack_action_probability",
        "candidate_action_set_compact_profile_only",
        "candidate_action_set_not_materialized",
        "reward_join_compact_profile_only",
        "not_runtime_bandit_policy",
        "not_logged_bandit_export_job",
        "not_counterfactual_policy_evaluation",
        "not_exploration_probability_logger",
        "not_full_candidate_action_export_job",
        "not_materialized_candidate_action_table",
        "not_point_in_time_correct_reward_export_job",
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
        "GET /api/topic-review/frontier-logged-bandit-feedback-capacity-plan",
        "open-bandit-vowpal-inspired-frontier-logged-bandit-feedback-capacity-plan-v1",
        "frontier_logged_bandit_feedback_capacity_plan()",
        "compact_context_action_reward_propensity_rows",
        "action:cost:probability",
        "behavior_policy_required=true",
        "action_probability_required=true",
        "open-bandit-vowpal-metarank-inspired-frontier-logged-feedback-metadata-v1",
        "frontier_runtime_deterministic_policy",
        "deterministic_selected_action_probability",
        "selected_runtime_action_probability_logged_as_deterministic_propensity_only",
        "historical_decisions_may_lack_action_probability",
        "candidate_action_set_compact_profile_only",
        "candidate_action_set_not_materialized",
        "reward_join_compact_profile_only",
        "not_runtime_bandit_policy",
        "not_logged_bandit_export_job",
        "not_counterfactual_policy_evaluation",
        "not_exploration_probability_logger",
        "not_online_training_job",
        "not_automatic_strategy_activation",
    ):
        assert phrase in open_bandit
        assert phrase in vowpal_wabbit

    assert "open-bandit-pipeline/" in research_index
    assert "logged bandit feedback capacity plan boundary" in research_index
    assert "vowpal-wabbit/" in research_index
    assert "frontier logged bandit feedback" in research_index
    assert "test_frontier_logged_bandit_feedback_capacity_plan_sizes_compact_ope_rows" in decisions
    assert "test_frontier_logged_bandit_feedback_capacity_plan_rejects_invalid_inputs" in decisions
    assert "test_topic_review_frontier_logged_bandit_feedback_capacity_plan_endpoint_returns_plan" in decisions
    assert (
        "test_topic_review_frontier_logged_bandit_feedback_capacity_plan_endpoint_rejects_invalid_inputs"
        in decisions
    )
    assert "not_worker_lease" in decisions
    assert "test_frontier_refetch_due_window_plan_sizes_revisit_due_pressure" in decisions
    assert "test_url_refetch_due_window_plan_returns_compact_capacity_diagnostic" in decisions
    assert "test_url_refetch_due_window_plan_rejects_invalid_request" in decisions


def test_docs_record_sitemap_refresh_capacity_plan_boundary() -> None:
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    crawler_commons = _read("docs/external-project-research/crawler-commons/README.md")

    shared_phrases = (
        "GET /api/frontier/sitemap-refresh-capacity-plan",
        "crawler-commons-inspired-sitemap-refresh-capacity-plan-v1",
        "sitemap_refresh_capacity_plan()",
        "estimated_total_sitemap_fetch_count",
        "estimated_candidate_url_count_per_refresh",
        "bounded same-site recursive sitemap index refresh",
        "lastmod",
        "content digest change",
        "not_sitemap_fetcher",
        "not_recursive_sitemap_runtime",
        "not_network_request",
        "not_frontier_enqueue",
        "not_url_seen_store",
        "not_topic_scoring_runtime",
        "not_host_budget_mutation",
        "raw_sitemap_urls_not_returned",
        "raw_candidate_urls_not_returned",
        "payload_bytes_not_read",
    )
    for content in (decisions, architecture, quickstart, schema, crawler_commons):
        for phrase in shared_phrases:
            assert phrase in content

    assert "test_sitemap_refresh_capacity_plan_sizes_recursive_index_refresh_without_raw_urls" in decisions
    assert "test_sitemap_refresh_capacity_plan_route_returns_compact_capacity_diagnostic" in decisions


def test_docs_record_frontier_ranking_feedback_readiness_profile_boundary() -> None:
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    research_index = _read("docs/external-project-research/README.md")
    metarank = _read("docs/external-project-research/metarank/README.md")

    core_docs = (decisions, architecture, quickstart, schema)
    core_phrases = (
        "GET /api/topic-review/frontier-ranking-feedback-readiness-profile",
        "metarank-inspired-frontier-ranking-feedback-readiness-profile-v1",
        "frontier_ranking_feedback_readiness_profile()",
        "frontier_decision_audits_frontier_attempts_topic_labels_branch_yield_metrics",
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
        "ranking_event=frontier_decision_audits",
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

    core_docs = (decisions, architecture, quickstart, schema)
    core_phrases = (
        "GET /api/topic-review/frontier-reward-join-profile",
        "feast-inspired-frontier-reward-join-profile-v1",
        "frontier_reward_join_profile()",
        "frontier_decision_audits_frontier_attempts_topic_labels_branch_yield_metrics",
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
        "event_time=frontier_decision_audits.created_at",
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

    core_docs = (decisions, architecture, quickstart, schema)
    core_phrases = (
        "GET /api/topic-review/frontier-candidate-action-profile",
        "open-bandit-metarank-inspired-frontier-candidate-action-profile-v1",
        "frontier_candidate_action_profile()",
        "frontier_decision_audits_candidate_snapshots_logged_feedback_metadata",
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

    core_docs = (decisions, architecture, quickstart, schema)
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
        "event_time=frontier_decision_audits.created_at",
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
    assert "test_frontier_reward_training_export_readiness_profile_returns_compact_rows_without_raw_urls" in decisions
    assert "test_frontier_reward_training_export_readiness_profile_rejects_invalid_limit" in decisions
    assert "test_topic_review_frontier_reward_training_export_readiness_profile_endpoint_returns_profile" in decisions
    assert "test_topic_review_frontier_reward_training_export_readiness_profile_endpoint_rejects_invalid_limit" in decisions


def test_docs_record_frontier_reward_training_snapshot_manifest_plan_boundary() -> None:
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    architecture = _read("docs/architecture.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    research_index = _read("docs/external-project-research/README.md")
    feast = _read("docs/external-project-research/feast/README.md")
    open_bandit = _read("docs/external-project-research/open-bandit-pipeline/README.md")

    core_docs = (decisions, architecture, quickstart, schema)
    core_phrases = (
        "GET /api/topic-review/frontier-reward-training-snapshot-manifest-plan",
        "feast-delta-open-bandit-inspired-frontier-reward-training-snapshot-manifest-plan-v1",
        "frontier_reward_training_snapshot_manifest_plan()",
        "frontier_decision_audits_training_export_partition_metadata",
        "manifest_entry_profiles",
        "decision_day/selected_url_id_mod_export_shard_count",
        "source watermark",
        "point-in-time cutoff",
        "checkpoint interval",
        "content digest requirement",
        "snapshot_manifest_plan_ready",
        "needs_more_snapshot_manifest_evidence",
        "logged-feedback coverage",
        "candidate-set hash coverage",
        "event-time coverage",
        "snapshot_manifest_contract",
        "snapshot_key=decision_day_plus_export_shard_id",
        "source_watermark=max_frontier_decision_audit_event_time_per_partition",
        "point_in_time_cutoff=decision_day_end_utc_before_training_export",
        "metadata_only",
        "not_runtime_export_job",
        "not_snapshot_writer",
        "not_delta_table",
        "not_materialized_training_table",
        "not_point_in_time_correct_export_job",
        "not_logged_bandit_export_job",
        "raw_urls_not_returned",
        "raw_page_text_not_returned",
        "raw_branch_scope_keys_not_returned",
    )
    for content in core_docs:
        for phrase in core_phrases:
            assert phrase in content

    for phrase in (
        "frontier_reward_training_snapshot_manifest_plan()",
        "GET /api/topic-review/frontier-reward-training-snapshot-manifest-plan",
        "feast-delta-open-bandit-inspired-frontier-reward-training-snapshot-manifest-plan-v1",
        "manifest_entry_profiles",
        "not_runtime_export_job",
        "not_snapshot_writer",
        "not_delta_table",
        "not_logged_bandit_export_job",
    ):
        assert phrase in feast
        assert phrase in open_bandit

    assert "frontier reward training snapshot manifest" in research_index
    assert "test_frontier_reward_training_snapshot_manifest_plan_returns_partition_metadata_without_raw_urls" in decisions
    assert "test_frontier_reward_training_snapshot_manifest_plan_rejects_invalid_inputs" in decisions
    assert "test_topic_review_frontier_reward_training_snapshot_manifest_plan_endpoint_returns_plan" in decisions
    assert "test_topic_review_frontier_reward_training_snapshot_manifest_plan_endpoint_rejects_invalid_input" in decisions


def test_operator_quickstart_documents_frontier_strategy_activation_api() -> None:
    quickstart = _read("docs/operator-quickstart.md")
    old_delegate_limit = "delegates_" "single_row_claim"
    old_delegate_text = "委托给单行"

    assert "GET /api/frontier/strategy-versions" in quickstart
    assert "GET /api/frontier/page" in quickstart
    assert "frontera-inspired-keyset-frontier-page-v1" in quickstart
    assert "ordering=url_id_keyset" in quickstart
    assert "next_cursor" in quickstart
    assert "has_more" in quickstart
    assert "url_id_order_not_priority_order" in quickstart
    assert "not_live_selection_order" in quickstart
    assert "ubicrawler-inspired-frontier-host-partition-v1" in quickstart
    assert "partition_key_hash_prefix" in quickstart
    assert "ubicrawler-inspired-frontier-worker-assignment-v1" in quickstart
    assert "worker_ids=worker-a,worker-b" in quickstart
    assert "ring_version" in quickstart
    assert "worker_set_hash" in quickstart
    assert "highest-random-weight" in quickstart
    assert "not_frontier_claim" in quickstart
    assert "modulo_partition_not_consistent_hash_ring" in quickstart
    assert "not_worker_lease" in quickstart
    assert "worker_lease_generation" in quickstart
    assert "`worker_id` 会在 API 和 service 边界去除首尾空白" in quickstart
    assert "worker_claim_evidence" in quickstart
    assert "kubernetes-inspired-ready-queue-worker-claim-v1" in quickstart
    assert "worker_shard_filter_evidence" in quickstart
    assert "kubernetes-inspired-ready-queue-worker-shard-filter-v1" in quickstart
    assert "GET /api/frontier/ready-queue/claim-preview" in quickstart
    assert "preview_truncated" in quickstart
    assert "bounded_preview" in quickstart
    assert "claim_order_policy.profile=cassandra-rocksdb-inspired-frontier-ready-queue-claim-order-v1" in quickstart
    assert "single_shard_hot_key_order" in quickstart
    assert "global_ready_bucket_topic_order" in quickstart
    assert "ix_frontier_ready_queue_global_topic_claim_ordering" in quickstart
    assert "shard_id_tie_breaker_only_to_avoid_low_shard_bias" in quickstart
    assert "GET /api/frontier/scope-profile" in quickstart
    assert "heritrix-inspired-frontier-scope-profile-v1" in quickstart
    assert "scope_decision_counts" in quickstart
    assert "not_scope_enforcement" in quickstart
    assert "GET /api/frontier/crawl-trap-pressure-profile" in quickstart
    assert "bubing-heritrix-inspired-frontier-crawl-trap-pressure-profile-v1" in quickstart
    assert "trap_signal_profiles" in quickstart
    assert "crawl trap pressure" in quickstart
    assert "not_trap_classifier_training" in quickstart
    assert "not_topic_relevance_label" in quickstart
    assert "not_auto_suppression_update" in quickstart
    assert "GET /api/frontier/ready-queue/lag-profile" in quickstart
    assert "nats-jetstream-inspired-frontier-ready-queue-lag-profile-v1" in quickstart
    assert "oldest_ready_lag_seconds" in quickstart
    assert "shard_profiles" in quickstart
    assert "ready_bucket_profiles" in quickstart
    assert "bounded_ready_rows_only" in quickstart
    assert "not_exact_queue_depth" in quickstart
    assert "POST /api/frontier/ready-queue/reconcile" in quickstart
    assert "kafka-inspired-frontier-ready-queue-reconciliation-v1" in quickstart
    assert "mutated_row_count" in quickstart
    assert "stale_reason_counts" in quickstart
    assert "not_full_queue_reconciliation" in quickstart
    assert "not_queue_delete" in quickstart
    assert "POST /api/frontier/worker-tick" in quickstart
    assert "kubernetes-inspired-frontier-worker-tick-v1" in quickstart
    assert "WEBARCHIVER_FRONTIER_WORKER_TICK_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_FRONTIER_WORKER_TICK_ASSIGNMENTS" in quickstart
    assert "python3 -m webarchiver.main frontier-worker-daemon --worker-id worker-a --shard-id 7" in quickstart
    assert "docker compose --profile frontier-worker up --build app frontier-worker" in quickstart
    assert "WEBARCHIVER_FRONTIER_WORKER_ID" in quickstart
    assert "WEBARCHIVER_FRONTIER_WORKER_SHARD_ID" in quickstart
    assert "WEBARCHIVER_FRONTIER_WORKER_LEASE_DURATION_SECONDS" in quickstart
    assert "WEBARCHIVER_FRONTIER_WORKER_HEARTBEAT_INTERVAL_SECONDS" in quickstart
    assert "frontier-worker-daemon-run-v1" in quickstart
    assert "single_process_worker_daemon" in quickstart
    assert "requires_explicit_shard_assignment" in quickstart
    assert "not_distributed_worker_cluster" in quickstart
    assert "not_auto_rebalance" in quickstart
    assert "not_exactly_once_worker_runtime" in quickstart
    assert "python3 -m webarchiver.main background-maintenance-daemon" in quickstart
    assert "docker compose --profile background-maintenance up --build app background-maintenance" in quickstart
    assert "background-maintenance-daemon-run-v1" in quickstart
    assert "single_process_background_maintenance_daemon" in quickstart
    assert "reuses_background_maintenance_service_loops" in quickstart
    assert "--respect-enabled-env" in quickstart
    assert "--max-run-seconds 0" in quickstart
    assert (
        "docker compose --profile generated-site-crawler-schedule-worker "
        "up --build app generated-site-crawler-schedule-worker"
        in quickstart
    )
    assert (
        "python3 -m webarchiver.main generated-site-crawler-schedule-worker-daemon "
        "--worker-id site-worker-a"
        in quickstart
    )
    assert "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_WORKER_ID" in quickstart
    assert "GeneratedSiteCrawlerService.schedule_worker_tick()" in quickstart
    assert "generated-site-crawler-schedule-worker-daemon-run-v1" in quickstart
    assert "single_process_generated_site_crawler_schedule_worker_daemon" in quickstart
    assert "claim_and_plan_only" in quickstart
    assert "--complete-blocked-plan" in quickstart
    assert "--launch-ready-plan-crawl-job" in quickstart
    assert "--enqueue-ready-plan-seeds" in quickstart
    assert "--advance-terminal-cursor" in quickstart
    assert "blocked_plan_completion_count_total" in quickstart
    assert "ready_plan_crawl_job_count_total" in quickstart
    assert "ready_plan_seed_enqueue_count_total" in quickstart
    assert "schedule_cursor_advancement_count_total" in quickstart
    assert "generated-site-crawler-crawl-job-seed-ready-queue-enqueue-v1" in quickstart
    assert "generated-site-crawler-schedule-ready-plan-crawl-job-launch-v1" in quickstart
    assert "GET /api/generated-scripts/site-crawlers/{crawler_id}/frontier-result-handoff-profile" in quickstart
    assert "generated-site-crawler-frontier-result-handoff-profile-v1" in quickstart
    assert "payload_writer_ready_count" in quickstart
    assert "frontier_crawl_job_launch_only" in quickstart
    assert "ready_queue_materialization_only" in quickstart
    assert "cursor_advancement_gate_only" in quickstart
    assert "blocked_plan_completion_only" in quickstart
    assert "not_generated_automation_worker_cluster" in quickstart
    assert "--visibility-timeout-seconds 300" in quickstart
    assert "--max-ticks 1" in quickstart
    assert "python3 -m webarchiver.main search-indexer-daemon --worker-id search-worker-a --max-ticks 1" in quickstart
    assert "docker compose --profile search-indexer up --build app search-indexer" in quickstart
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
        "python3 -m webarchiver.main search-index-work-item-heartbeat "
        "--work-item-id 5 --worker-id search-index-worker-a --claim-token <claim-token> --worker-stage reading_payload"
    ) in quickstart
    assert "python3 -m webarchiver.main search-index-work-queue-lag-profile --limit 100" in quickstart
    assert "GET /api/search/work-queue-lag-profile" in quickstart
    assert "python3 -m webarchiver.main search-index-work-queue-alert-profile --limit 100" in quickstart
    assert "GET /api/search/work-queue-alert-profile" in quickstart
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
    assert "search-index-work-item-consumer-run-v1" in quickstart
    assert "search-index-work-item-heartbeat-v1" in quickstart
    assert "POST /api/search/work-item-heartbeat" in quickstart
    assert "search-index-work-item-daemon-run-v1" in quickstart
    assert "search-index-work-queue-lag-profile-v1" in quickstart
    assert "search-index-work-queue-alert-profile-v1" in quickstart
    assert "search-index-work-item-worker-fleet-profile" in quickstart
    assert "GET /api/search/work-item-worker-fleet-profile" in quickstart
    assert "search-index-work-item-worker-fleet-profile-v1" in quickstart
    assert "search-index-work-item-worker-fleet-recommendation-record" in quickstart
    assert "POST /api/search/work-item-worker-fleet-recommendation-record" in quickstart
    assert "search-index-work-item-worker-fleet-recommendation-record-v1" in quickstart
    assert "record_search_index_work_item_worker_fleet_recommendation()" in quickstart
    assert "search-index-worker-fleet-recommendation-profile" in quickstart
    assert "GET /api/search/work-item-worker-fleet-recommendation-profile" in quickstart
    assert "search-index-worker-fleet-recommendation-ledger-profile-v1" in quickstart
    assert "search-index-worker-fleet-recommendation-compact-v1" in quickstart
    assert "search_index_worker_fleet_recommendations" in quickstart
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
    assert "not_hpa_adapter" in quickstart
    assert "not_worker_process_mutation" in quickstart
    assert "bounded_search_index_worker_lease_expire_stale" in quickstart
    assert "expire_stale_search_index_worker_leases()" in quickstart
    assert "BackgroundMaintenanceService.tick_search_index_worker_lease_expire_stale()" in quickstart
    assert "background_maintenance.search_index_worker_lease_expire_stale" in quickstart
    assert "background-maintenance:search-index-worker-lease-expire-stale" in quickstart
    assert "search-index-coverage-repair-enqueue-sweep-v1" in quickstart
    assert "search-index-work-item-expired-claim-reclaim-v1" in quickstart
    assert "search-index-work-item-alert-notification-enqueue" in quickstart
    assert "search-index-work-item-alert-notification-deliver-next" in quickstart
    assert "search-index-work-item-alert-notification-delivery-daemon" in quickstart
    assert "search-index-work-item-alert-notification-enqueue-v1" in quickstart
    assert "search-index-work-item-alert-notification-delivery-v1" in quickstart
    assert "search-index-work-item-alert-notification-delivery-daemon-run-v1" in quickstart
    assert "search-index-work-item-alert-notification-queue-profile" in quickstart
    assert "GET /api/search/work-item-alert-notification-queue-profile" in quickstart
    assert "search-index-alert-notification-queue-profile-v1" in quickstart
    assert "search_index_alert_notifications" in quickstart
    assert "single_process_search_index_work_item_daemon" in quickstart
    assert "durable_incremental_search_index_queue" in quickstart
    assert "single_search_index_work_item_consumer" in quickstart
    assert "search_index_work_item_heartbeat" in quickstart
    assert "claim_token_required" in quickstart
    assert "claim_token_hash_only_verified" in quickstart
    assert "claim_token_hash_only_persisted" in quickstart
    assert "bounded_search_index_work_items_per_tick" in quickstart
    assert "bounded_search_index_work_queue_lag_profile" in quickstart
    assert "bounded_search_index_work_queue_alert_profile" in quickstart
    assert "bounded_search_index_work_item_worker_fleet_profile" in quickstart
    assert "metadata_only_worker_fleet_profile" in quickstart
    assert "metadata_only_search_index_worker_lease_liveness_profile" in quickstart
    assert "bounded_search_index_worker_lease_scan" in quickstart
    assert "derived_from_search_index_worker_lease_liveness_profile" in quickstart
    assert "search_index_worker_lease_liveness_only" in quickstart
    assert "not_work_item_claim" in quickstart
    assert "raw_worker_ids_not_returned" in quickstart
    assert "not_worker_membership_registry" in quickstart
    assert "not_autoscaler" in quickstart
    assert "search_index_work_item_alert_notification_delivery_queue" in quickstart
    assert "search_index_alert_notification_queue_profile" in quickstart
    assert "webhook_url_hash_only_persisted" in quickstart
    assert "bounded_search_index_alert_notification_queue_profile" in quickstart
    assert "metadata_only_notification_queue_sample" in quickstart
    assert "raw_webhook_urls_not_returned" in quickstart
    assert "single_process_search_index_alert_notification_delivery_daemon" in quickstart
    assert "bounded_search_index_alert_notifications_per_tick" in quickstart
    assert "bounded_search_index_work_item_expired_claim_reclaim" in quickstart
    assert "bounded_search_index_coverage_repair_enqueue_sweep" in quickstart
    assert "durable_queue_enqueue_only" in quickstart
    assert "metadata_only_queue_sample" in quickstart
    assert "metadata_only_expired_claim_scan" in quickstart
    assert "metadata_only_missing_search_document_scan" in quickstart
    assert "not_prometheus_rule_engine" in quickstart
    assert "not_notification_delivery" in quickstart
    assert "not_worker_process_probe" in quickstart
    assert "bounded_payload_preview_read" in quickstart
    assert "--capture-kind` 现在可为 `get`、`post` 或 `site_payload`" in quickstart
    assert "field_evidence_summary.profile=generated-site-crawler-field-evidence-search-summary-v1" in quickstart
    assert "postgres_fts_capture_and_useful_payload_search_documents_only" in quickstart
    assert "postgres_fts_capture_search_documents_only" in quickstart
    assert "not_distributed_search_backend" in quickstart
    assert "WEBARCHIVER_BRANCH_YIELD_RECOMPUTE_INTERVAL_SECONDS" in quickstart
    assert "background_maintenance.branch_yield_recompute" in quickstart
    assert "BackgroundMaintenanceService.tick_branch_yield_recompute()" in quickstart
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
    assert "schedule_cursor_processed_at" in quickstart
    assert "background-maintenance:generated-site-crawler-schedule-cursor-advance" in quickstart
    assert "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_BATCH_SIZE" in quickstart
    assert "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_MAX_STALLED_COUNT" in quickstart
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE" in quickstart
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_BATCH_SIZE" in quickstart
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_BATCH_SIZE" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_BATCH_SIZE" in quickstart
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS" in quickstart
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
    assert "background_maintenance.generated_crawler_automation_stale_reclaim" in quickstart
    assert "background_maintenance.generated_payload_worker_lease_expire_stale" in quickstart
    assert "background_maintenance.generated_payload_work_item_reclaim" in quickstart
    assert "background_maintenance.search_index_coverage_repair" in quickstart
    assert "background_maintenance.search_index_work_item_reclaim" in quickstart
    assert "background_maintenance.search_index_worker_lease_expire_stale" in quickstart
    assert "background_maintenance.search_index_worker_fleet_recommendation_record" in quickstart
    assert "background_maintenance.search_index_worker_fleet_target_record" in quickstart
    assert "BackgroundMaintenanceService.tick_generated_crawler_automation_stale_reclaim()" in quickstart
    assert "BackgroundMaintenanceService.tick_generated_payload_work_item_reclaim()" in quickstart
    assert "BackgroundMaintenanceService.tick_search_index_coverage_repair()" in quickstart
    assert "BackgroundMaintenanceService.tick_search_index_work_item_reclaim()" in quickstart
    assert "BackgroundMaintenanceService.tick_search_index_worker_lease_expire_stale()" in quickstart
    assert "BackgroundMaintenanceService.tick_search_index_worker_fleet_recommendation_record()" in quickstart
    assert "BackgroundMaintenanceService.tick_search_index_worker_fleet_target_record()" in quickstart
    assert "GeneratedScriptRunService.reclaim_stale_generated_crawler_automation_requests()" in quickstart
    assert "enqueue_missing_capture_search_index_work_items()" in quickstart
    assert "reclaim_expired_search_index_work_items()" in quickstart
    assert "expire_stale_search_index_worker_leases()" in quickstart
    assert "background-maintenance:generated-crawler-automation-stale-reclaim" in quickstart
    assert "background-maintenance:generated-payload-work-item-reclaim" in quickstart
    assert "background-maintenance:search-index-coverage-repair" in quickstart
    assert "background-maintenance:search-index-work-item-reclaim" in quickstart
    assert "background-maintenance:search-index-worker-lease-expire-stale" in quickstart
    assert "background-maintenance:search-index-worker-fleet-recommendation-record" in quickstart
    assert "background-maintenance:search-index-worker-fleet-target-record" in quickstart
    assert "status=degraded" in quickstart
    assert "WEBARCHIVER_BACKGROUND_MAINTENANCE_ADVISORY_LOCKS_ENABLED" in quickstart
    assert "WEBARCHIVER_TEST_POSTGRES_URL" in quickstart
    assert "test_background_maintenance.py" in quickstart
    assert "真实 PostgreSQL" in quickstart
    assert "transaction-level advisory lock" in quickstart
    assert "pg_try_advisory_xact_lock" in quickstart
    assert "advisory_lock.skipped_count" in quickstart
    assert "advisory_lock.last_acquired" in quickstart
    assert "不是 leader election" in quickstart
    assert "worker_id:shard_id:worker_lease_generation[:crawl_job_id]" in quickstart
    assert "BackgroundMaintenanceService.tick_frontier_worker()" in quickstart
    assert "background_maintenance.frontier_worker_tick" in quickstart
    assert "assignment_count" in quickstart
    assert "没有 assignment 时 `background_maintenance.frontier_worker_tick.status=disabled`" in quickstart
    assert "不会自动 acquire worker lease" in quickstart
    assert "single_synchronous_tick_only" in quickstart
    assert "not_background_worker_daemon" in quickstart
    assert "not_leader_election" in quickstart
    assert "ix_frontier_worker_leases_worker_generation_status_expires" in quickstart
    assert "GET /api/frontier/worker-leases/liveness-profile" in quickstart
    assert "kubernetes-inspired-frontier-worker-lease-liveness-profile-v1" in quickstart
    assert "raw worker id" in quickstart
    assert "worker process probe" in quickstart
    assert "claim-next 会先按 worker active lease 拥有的 shard 缩小 ready row scan" in quickstart
    assert "claim-next 候选扫描也会使用 `SKIP LOCKED`" in quickstart
    assert "locked_candidate_claim" in quickstart
    assert "projection_limit" in quickstart
    assert "projection_truncated" in quickstart
    assert old_delegate_limit not in quickstart
    assert old_delegate_text not in quickstart
    assert "worker-bound run-next 不会回退到 runtime projection fallback" in quickstart
    assert "require_ready_queue_worker_lease" in quickstart
    assert "ready queue worker lease policy" in quickstart
    assert "默认运行时仍兼容未提交 worker evidence 的 claim" in quickstart
    assert "WEBARCHIVER_FRONTIER_RUN_NEXT_ALLOW_RUNTIME_PROJECTION_FALLBACK=true" in quickstart
    assert "FrontierRunner(allow_runtime_projection_fallback=False)" in quickstart
    assert "FrontierRunner(allow_runtime_projection_fallback=True)" in quickstart
    assert "_run_next_from_projection_fallback()" in quickstart
    assert "默认 `POST /api/frontier/run-next` 已关闭 runtime projection fallback" in quickstart
    assert "legacy fallback opt-in" in quickstart
    assert "不是常驻 worker daemon、queue migration completion 或 exactly-once claim runtime" in quickstart
    assert "not_runtime_worker_loop" in quickstart
    assert "frontier_result_commits" in quickstart
    assert "uq_frontier_result_commits_commit_key" in quickstart
    assert "POST /api/frontier/attempts/cold-export-manifests" in quickstart
    assert "POST /api/frontier/attempts/cold-export-artifacts" in quickstart
    assert "POST /api/frontier/attempts/full-fidelity-cold-export-artifacts" in quickstart
    assert "frontier_attempt_cold_export_manifests" in quickstart
    assert "frontier-attempt-cold-export-manifest-record-v1" in quickstart
    assert "frontier-attempt-cold-export-artifact-write-v1" in quickstart
    assert "frontier-attempt-full-fidelity-cold-export-artifact-write-v1" in quickstart
    assert "full_fidelity_cold_export_artifact" in quickstart
    assert "GET /api/frontier/attempts/full-fidelity-cold-restore-verification-profile" in quickstart
    assert "frontier-attempt-full-fidelity-cold-restore-verification-profile-v1" in quickstart
    assert "POST /api/frontier/attempts/full-fidelity-restores" in quickstart
    assert "frontier-attempt-full-fidelity-restore-execution-batch-v1" in quickstart
    assert "hot_rows_restored" in quickstart
    assert "hot_restore_blocked" in quickstart
    assert "GET /api/frontier/attempts/cold-export-artifact-fixity-profile" in quickstart
    assert "frontier-attempt-cold-export-artifact-fixity-profile-v1" in quickstart
    assert "POST /api/frontier/attempts/cold-export-artifact-fixity-records" in quickstart
    assert "frontier-attempt-cold-export-artifact-fixity-record-batch-v1" in quickstart
    assert "GET /api/frontier/attempts/hot-row-delete-candidate-profile" in quickstart
    assert "frontier-attempt-hot-row-delete-candidate-profile-v1" in quickstart
    assert "POST /api/frontier/attempts/hot-row-delete-candidate-records" in quickstart
    assert "frontier-attempt-hot-row-delete-candidate-record-batch-v1" in quickstart
    assert "hot_delete_candidate_recorded" in quickstart
    assert "hot_delete_candidate_blocked" in quickstart
    assert "POST /api/frontier/attempts/hot-row-deletes" in quickstart
    assert "frontier-attempt-hot-row-delete-execution-batch-v1" in quickstart
    assert "hot_rows_deleted" in quickstart
    assert "hot_delete_blocked" in quickstart
    assert "GET /api/frontier/attempts/cold-restore-verification-profile" in quickstart
    assert "frontier-attempt-cold-restore-verification-profile-v1" in quickstart
    assert "artifact_verified" in quickstart
    assert "artifact_fixity_failed" in quickstart
    assert "gzip JSONL 冷导出对象" in quickstart
    assert "内部 ledger 会保存完整 `storage_key`" in quickstart
    assert "不返回 raw storage key" in quickstart
    assert "WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_ARTIFACT_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_ARTIFACT_BATCH_SIZE" in quickstart
    assert "background_maintenance.frontier_attempt_cold_export_artifact" in quickstart
    assert "background-maintenance:frontier-attempt-cold-export-artifact" in quickstart
    assert "bounded restore executor" in quickstart
    assert "not_point_in_time_database_restore" in quickstart
    assert "仍不是 Parquet / Iceberg writer、native partition detach、hot table TTL、retention scheduler 或 point-in-time database restore" in quickstart
    assert "frontier-result-commit-ledger-entry-v1" in quickstart
    assert "ledger_status=already_recorded" in quickstart
    assert "INSERT ... ON CONFLICT DO NOTHING RETURNING id" in quickstart
    assert "not_atomic_database_upsert" in quickstart
    assert "非 PostgreSQL / mock fallback" in quickstart
    assert "not_frontier_result_commit_ledger_write" in quickstart
    assert "not_unique_database_constraint" not in quickstart
    assert "not_runtime_worker_lease_table" not in quickstart
    assert "ready queue claim 尚未强制绑定 worker lease" not in quickstart
    assert "GET /api/frontier/lease-health-profile" in quickstart
    assert "lease_sample_truncated" in quickstart
    assert "GET /api/frontier/worker-rebalance-plan" in quickstart
    assert "rendezvous-ubicrawler-inspired-frontier-worker-rebalance-plan-v1" in quickstart
    assert "moved_host_sample_limit" in quickstart
    assert "moved_host_sample_count" in quickstart
    assert "moved_host_samples_truncated" in quickstart
    assert "sample_coverage.truncated" in quickstart
    assert "mercator-inspired-host-locality-url-key-v1" in quickstart
    assert "frontier_locality_key" in quickstart
    assert "not_url_seen_store" in quickstart
    assert "GET /api/frontier/seen-filter-plan" in quickstart
    assert "GET /api/frontier/tiered-seen-filter-plan" in quickstart
    assert "GET /api/frontier/seen-filter-key" in quickstart
    assert "redisbloom-rocksdb-inspired-url-seen-filter-plan-v1" in quickstart
    assert "ribbon-xor-inspired-frontier-tiered-seen-filter-plan-v1" in quickstart
    assert "redisbloom-rocksdb-inspired-url-seen-filter-key-v1" in quickstart
    assert "GET /api/frontier/seen-filter-observation-profile" in quickstart
    assert "redisbloom-rocksdb-inspired-url-seen-observation-profile-v1" in quickstart
    assert "canonical_duplicate_url_count" in quickstart
    assert "false_positive_budget" in quickstart
    assert "sample_coverage.truncated" in quickstart
    assert "top_duplicate_cluster_limit" in quickstart
    assert "top_duplicate_cluster_count" in quickstart
    assert "top_duplicate_cluster_truncated" in quickstart
    assert "expected_url_count=1000000000" in quickstart
    assert "hot_mutable_url_count=50000000" in quickstart
    assert "sealed_segment_count=256" in quickstart
    assert "bytes_saved_vs_all_mutable_bloom" in quickstart
    assert "relative_byte_saving" in quickstart
    assert "dedupe_boundaries.authoritative_store_required=true" in quickstart
    assert "false_positive_rate" in quickstart
    assert "bits_per_key" in quickstart
    assert "capacity_plan_only" in quickstart
    assert "not_filter_builder" in quickstart
    assert "not_sealed_segment_writer" in quickstart
    assert "not_runtime_membership_check" in quickstart
    assert "false_positive_possible" in quickstart
    assert "GET /api/frontier/cardinality-sketch-plan" in quickstart
    assert "datasketches-redis-inspired-frontier-cardinality-sketch-plan-v1" in quickstart
    assert "GET /api/frontier/cardinality-observation-profile" in quickstart
    assert "datasketches-inspired-frontier-cardinality-observation-profile-v1" in quickstart
    assert "刚好等于 limit 时不会误报截断" in quickstart
    assert "relative_standard_error" in quickstart
    assert "recommended_lg_k" in quickstart
    assert "not_runtime_counter" in quickstart
    assert "not_deduplication_decision" in quickstart
    assert "GET /api/frontier/hot-queue-storage-plan" in quickstart
    assert "cassandra-rocksdb-inspired-frontier-hot-queue-storage-plan-v1" in quickstart
    assert "compact_hot_queue_plus_append_only_attempt_log" in quickstart
    assert "expected_attempt_count=1000000000000" in quickstart
    assert "ready_row_key" in quickstart
    assert "not_runtime_storage_engine" in quickstart
    assert "not_attempt_retention_policy" in quickstart
    assert "GET /api/frontier/attempt-retention-plan" in quickstart
    assert "parquet-iceberg-inspired-frontier-attempt-retention-plan-v1" in quickstart
    assert "hot_attempt_rows_plus_columnar_cold_exports" in quickstart
    assert "retention_horizon_days=365" in quickstart
    assert "audit_sample_rate=0.001" in quickstart
    assert "not_runtime_export_job" in quickstart
    assert "scylladb-cassandra-inspired-hot-attempt-compaction-policy-v1" in quickstart
    assert "time_window_compaction_with_ttl" in quickstart
    assert "not_runtime_compaction_policy" in quickstart
    assert "timescaledb-inspired-frontier-attempt-hot-store-plan-v1" in quickstart
    assert "timescaledb-inspired-frontier-attempt-continuous-aggregate-plan-v1" in quickstart
    assert "hypertable_with_compressed_chunks" in quickstart
    assert "host_attempt_hourly_v1" in quickstart
    assert "not_timescaledb_extension_install" in quickstart
    assert "not_hypertable_migration" in quickstart
    assert "not_continuous_aggregate_creation" in quickstart
    assert "not_lossless_raw_audit_store" in quickstart
    assert "GET /api/frontier/state-log-compaction-plan" in quickstart
    assert "kafka-inspired-frontier-state-log-compaction-plan-v1" in quickstart
    assert "expected_state_update_count=100000000000" in quickstart
    assert "uncompacted_head_fraction" in quickstart
    assert "tombstone_fraction" in quickstart
    assert "not_exactly_once_guarantee" in quickstart
    assert "GET /api/frontier/ready-bucket-scan-plan" in quickstart
    assert "bigtable-cassandra-inspired-frontier-ready-bucket-scan-plan-v1" in quickstart
    assert "ready_window_seconds=86400" in quickstart
    assert "target_page_size=1000" in quickstart
    assert "expected_rows_per_ready_bucket_per_shard" in quickstart
    assert "not_runtime_queue_scan" in quickstart
    assert "GET /api/frontier/host-priority-bucket-plan" in quickstart
    assert "ubicrawler-cassandra-inspired-host-priority-bucket-plan-v1" in quickstart
    assert "expected_host_count=10000000" in quickstart
    assert "compact_host_topic_priority_bucket_index" in quickstart
    assert "estimated_active_bucket_count" in quickstart
    assert "not_host_budget_update" in quickstart
    assert "TopicFrontierState.next_eligible_at" in quickstart
    assert "ix_topic_frontier_states_status_next_eligible_priority" in quickstart
    assert "compact ready-row scan key" in quickstart
    assert "GET /api/frontier/next-decision" in quickstart
    assert "status_flow_summary.profile=stormcrawler-inspired-url-status-v1" in quickstart
    assert "scheduler_selectable" in quickstart
    assert "terminal" in quickstart
    assert "frontier_queue_summary.profile=heritrix-inspired-frontier-queue-summary-v1" in quickstart
    assert "decision_json.frontier_queue_summary" in quickstart
    assert "queue_limit" in quickstart
    assert "returned_queue_count" in quickstart
    assert "queue_truncated" in quickstart
    assert "max_priority" in quickstart
    assert "decision_rule_evidence.profile=heritrix-inspired-frontier-decision-rule-evidence-v1" in quickstart
    assert "candidate_snapshot.items[*]" in quickstart
    assert "domain eligibility" in quickstart
    assert "GET /api/frontier/host-pacing-profile" in quickstart
    assert "scrapy-autothrottle-inspired-host-pacing-profile-v1" in quickstart
    assert "GET /api/frontier/generate-readiness-profile" in quickstart
    assert "nutch-inspired-frontier-generate-readiness-profile-v1" in quickstart
    assert "sample_coverage" in quickstart
    assert "host budget sample" in quickstart
    assert "raw_urls_not_returned" in quickstart
    assert "strategy descriptor" in quickstart
    assert "POST /api/frontier/strategy-versions" in quickstart
    assert "POST /api/frontier/strategy-versions/{strategy_version_id}/activate" in quickstart
    assert "unsupported frontier strategy name" in quickstart
    assert "invalid frontier strategy descriptor" in quickstart
    assert "focus_policy" in quickstart
    assert "refetch_policy" in quickstart
    assert "robots_policy" in quickstart
    assert "rendering_policy" in quickstart
    assert "queue_policy" in quickstart
    assert "queue_model=projection" in quickstart
    assert "durable request queue" in quickstart
    assert "evaluation_policy" in quickstart
    assert "POST /api/frontier/strategy-scorecard" in quickstart
    assert "GET /api/frontier/topic-calibration-drift-profile" in quickstart
    assert "evidently-river-inspired-topic-calibration-drift-profile-v1" in quickstart
    assert "GET /api/topic-review/scorer-maintenance-profile" in quickstart
    assert "evidently-river-inspired-topic-scorer-maintenance-profile-v1" in quickstart
    assert "create_learning_run_manual_review" in quickstart
    assert "does_not_create_learning_run" in quickstart
    assert "capture_success_rate" in quickstart
    assert "discovery_hit_rate" in quickstart
    assert "mean_discovered_url_count" in quickstart
    assert "discovery_evidence_attempts" in quickstart
    assert "saved_information_summary_attempts" in quickstart
    assert "search_index_matchable_attempts" in quickstart
    assert "saved_information_hit_rate" in quickstart
    assert "mean_saved_record_count" in quickstart
    assert "mean_structured_field_count" in quickstart
    assert "record_identity_evidence" in quickstart
    assert "airbyte-singer-inspired-saved-record-identity-v1" in quickstart
    assert "cursor_value_digest_preview_limit" in quickstart
    assert "cursor_value_digest_preview_count" in quickstart
    assert "saved_identity_evidence_hit_rate" in quickstart
    assert "near_duplicate_storage_skip_advisory" in quickstart
    assert "simhash-inspired-generated-near-duplicate-storage-skip-advisory-v1" in quickstart
    assert "candidate_pair_limit" in quickstart
    assert "candidate_pair_count" in quickstart
    assert "candidate_pair_truncated" in quickstart
    assert "near-duplicate storage-skip advisory run/candidate/cluster counts" in quickstart
    assert "not_storage_skip_decision" in quickstart
    assert "mean_saved_identity_digest_count" in quickstart
    assert "search_index_hit_rate" in quickstart
    assert "mean_search_index_document_count" in quickstart
    assert "readable_search_index_hit_rate" in quickstart
    assert "mean_readable_search_index_document_count" in quickstart
    assert "low_noise_search_index_hit_rate" in quickstart
    assert "mean_low_noise_search_index_document_count" in quickstart
    assert "readability_signal.is_probably_readable=true" in quickstart
    assert "readability_signal.template_noise_ratio <= 0.25" in quickstart
    assert "quality_yield_policy.low_noise_template_noise_ratio_max=0.25" in quickstart
    assert "quality_yield_policy.readable_search_index_signal=readability_signal.is_probably_readable" in quickstart
    assert "activation_blockers" in quickstart
    assert "activation 会先运行同一套 scorecard gate" in quickstart
    assert "frontier strategy activation blocked" in quickstart
    assert "`shadow_replay` selected-only score comparison" in quickstart
    assert "`candidate_snapshot_replay` bounded snapshot comparison" in quickstart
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
    assert "`bounded_candidate_snapshot_only`" in quickstart
    assert "`no_full_candidate_set_replay`" in quickstart
    assert "counterfactual decision replay" in quickstart
    assert "path_heuristics.revisit_hint" in quickstart
    assert "TopicFrontierState.revisit_after" in quickstart
    assert "hard-focus" in quickstart
    assert "hard-focus-source-irrelevant" in quickstart
    assert "frontier_strategy_candidate_created" in quickstart
    assert "frontier_strategy_manually_activated" in quickstart
    assert "discovery_fanout_summary" in quickstart
    assert "irlbot-inspired-discovery-fanout-v1" in quickstart
    assert "fanout_bucket" in quickstart
    assert "raw URL list" in quickstart
    assert "future `ApexDomain.cooldown_until`" in quickstart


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


def test_second_wave_external_project_notes_record_borrowable_lessons() -> None:
    expected = {
        "docs/external-project-research/frontera/README.md": (
            "frontier 是独立服务边界",
            "scheduler-owned queue",
            "discovered link metadata",
            "frontera-inspired-keyset-frontier-page-v1",
            "after_url_id",
            "next_cursor",
            "url_id_order_not_priority_order",
            "not_live_selection_order",
            "claim_order_policy",
            "global_ready_bucket_topic_order",
        ),
        "docs/external-project-research/ubicrawler/README.md": (
            "UbiCrawler",
            "fully distributed",
            "consistent hashing",
            "host assignment",
            "frontier_host_partition",
            "frontier_worker_assignment",
            "ubicrawler-inspired-frontier-host-partition-v1",
            "ubicrawler-inspired-frontier-worker-assignment-v1",
            "modulo_partition_not_consistent_hash_ring",
            "highest-random-weight",
            "ring_version",
            "not_worker_lease",
        ),
        "docs/external-project-research/rendezvous-hashing/README.md": (
            "Rendezvous",
            "highest random weight",
            "Thaler",
            "frontier_worker_assignment",
            "worker_set_hash",
            "ring_version",
            "not_worker_lease",
        ),
        "docs/external-project-research/mercator/README.md": (
            "Mercator",
            "URL-seen",
            "content-seen",
            "GET /api/captures/content-seen-observation-profile",
            "mercator-warc-revisit-inspired-content-seen-observation-profile-v1",
            "not_runtime_content_seen_store",
            "bounded memory",
            "host locality",
            "mercator_host_locality_key",
            "mercator-inspired-host-locality-url-key-v1",
            "front queues",
            "back queues",
        ),
        "docs/external-project-research/redisbloom/README.md": (
            "RedisBloom",
            "BF.RESERVE",
            "CF.RESERVE",
            "probabilistic",
            "frontier_url_seen_filter_plan",
            "frontier_url_seen_filter_key",
            "redisbloom-rocksdb-inspired-url-seen-filter-plan-v1",
            "redisbloom-rocksdb-inspired-url-seen-filter-key-v1",
            "redisbloom-rocksdb-inspired-url-seen-observation-profile-v1",
            "seen-filter-observation-profile",
            "false_positive_rate",
            "capacity_plan_only",
        ),
        "docs/external-project-research/rocksdb-bloom-filter/README.md": (
            "RocksDB",
            "Bloom filter",
            "NewBloomFilterPolicy",
            "bits_per_key",
            "SST",
            "frontier_url_seen_filter_plan",
            "frontier_url_seen_filter_key",
            "redisbloom-rocksdb-inspired-url-seen-observation-profile-v1",
            "not_runtime_membership_check",
        ),
        "docs/external-project-research/xor-binary-fuse-filters/README.md": (
            "Xor",
            "Binary fuse",
            "Ribbon",
            "static approximate membership",
            "frontier_tiered_seen_filter_plan",
            "GET /api/frontier/tiered-seen-filter-plan",
            "ribbon-xor-inspired-frontier-tiered-seen-filter-plan-v1",
            "hot mutable",
            "sealed static",
            "authoritative_store_required",
            "not_filter_builder",
            "not_sealed_segment_writer",
        ),
        "docs/external-project-research/bigtable-hbase-cassandra-wide-rows/README.md": (
            "Bigtable",
            "HBase",
            "Cassandra",
            "wide row",
            "row key",
            "hotspot",
            "frontier_hot_queue_storage_plan",
            "cassandra-rocksdb-inspired-frontier-hot-queue-storage-plan-v1",
            "compact_hot_queue_plus_append_only_attempt_log",
            "frontier_ready_bucket_scan_plan",
            "bigtable-cassandra-inspired-frontier-ready-bucket-scan-plan-v1",
            "expected_rows_per_ready_bucket_per_shard",
            "ix_frontier_ready_queue_global_topic_claim_ordering",
            "global_ready_bucket_topic_order",
        ),
        "docs/external-project-research/apache-parquet-iceberg/README.md": (
            "Apache Parquet",
            "Apache Iceberg",
            "columnar",
            "partition spec",
            "frontier_attempt_retention_plan",
            "parquet-iceberg-inspired-frontier-attempt-retention-plan-v1",
            "hot_attempt_rows_plus_columnar_cold_exports",
            "not_lossless_raw_audit_store",
        ),
        "docs/external-project-research/scylladb-cassandra-compaction/README.md": (
            "ScyllaDB",
            "Apache Cassandra",
            "TimeWindowCompactionStrategy",
            "TTL",
            "frontier_attempt_retention_plan",
            "scylladb-cassandra-inspired-hot-attempt-compaction-policy-v1",
            "time_window_compaction_with_ttl",
            "drop_expired_time_windows_without_row_by_row_delete",
            "not_runtime_compaction_policy",
        ),
        "docs/external-project-research/apache-datasketches/README.md": (
            "Apache DataSketches",
            "HLL",
            "lgK",
            "cardinality estimate",
            "frontier_cardinality_sketch_plan",
            "datasketches-redis-inspired-frontier-cardinality-sketch-plan-v1",
            "datasketches-inspired-frontier-cardinality-observation-profile-v1",
            "cardinality-observation-profile",
            "relative_standard_error",
            "not_runtime_counter",
            "not_deduplication_decision",
        ),
        "docs/external-project-research/apache-kafka/README.md": (
            "Apache Kafka",
            "log compaction",
            "latest value",
            "tombstone",
            "frontier_state_log_compaction_plan",
            "kafka-inspired-frontier-state-log-compaction-plan-v1",
            "uncompacted_update_head",
            "not_runtime_log",
            "not_attempt_history_store",
        ),
        "docs/external-project-research/apache-stormcrawler/README.md": (
            "status updates",
            "topology",
            "status_flow_summary",
            "stormcrawler-inspired-url-status-v1",
            "scheduler_selectable",
            "terminal",
        ),
        "docs/external-project-research/scrapy/README.md": (
            "Scheduler 负责 request queue 和 duplicate filtering",
            "Scheduler-owned priority queue",
            "canonical_key",
            "duplicate_of_frontier_id",
            "duplicate-canonical-url",
        ),
        "docs/external-project-research/ache/README.md": (
            "focused crawler",
            "hard-focus / soft-focus",
            "DOM context",
            "boilerplate_region_penalty",
        ),
        "docs/external-project-research/archiveweb-page/README.md": (
            "浏览器内人工交互归档",
            "WACZ",
        ),
        "docs/external-project-research/common-crawl/README.md": (
            "WARC",
            "WAT",
            "WET",
            "response WARC record `offset`",
            "record byte `length`",
        ),
        "docs/external-project-research/lockss/README.md": (
            "LOCKSS",
            "Archival Unit",
            "audit and repair",
            "consensus thresholds",
            "capture_preservation_replica_quorum_plan",
            "GET /api/captures/preservation-replica-quorum-plan",
            "lockss-inspired-payload-preservation-replica-quorum-plan-v1",
            "not_runtime_replicator",
        ),
        "docs/external-project-research/brozzler/README.md": (
            "browser-based web crawler",
            "Chrome / Chromium",
            "RethinkDB",
            "warcprox",
            "rendering_policy",
            "browser_capture_mode=conditional",
            "archive_proxy=not_configured",
            "rendering-policy-always",
            "rendering-policy-never",
            "rendering_policy_evidence",
            "selected_for_browser",
            "not_selected_for_browser",
        ),
        "docs/external-project-research/pywb/README.md": (
            "pywb",
            "Warcserver",
            "CDX Server API",
            "write-time CDXJ indexing",
            "cdxj_lookup_key_evidence",
            "pywb-cdxj-inspired-replay-lookup-key-v1",
            "replayweb-pywb-inspired-uri-m-replay-readiness-profile-v1",
            "GET /api/replay/{capture_kind}/{capture_id}/readiness-profile",
            "not_full_browser_replay",
            "artifact_paths_not_returned",
            "diagnostic_lookup_key_only",
            "not_global_cdx_server",
        ),
        "docs/external-project-research/warcio/README.md": (
            "stream-oriented writer",
            "WARC writer",
            "WebArchiver-Replay-QA-Version",
            "WebArchiver-Dependency-QA-Status",
            "HTML-like decoded text",
            "WARC-Payload-Digest",
        ),
        "docs/external-project-research/wacz/README.md": (
            "CDXJ index",
            "pages/pages.jsonl",
            "datapackage.json",
            "datapackage-digest.json",
            "component_descriptors",
            "minimal-cdxj-descriptor",
            "minimal-wacz-pages-jsonl-descriptor",
            "search.readable_text_extraction",
            "derived_metadata.document_title",
            "derived_metadata.leading_heading",
            "minimal-wacz-datapackage-descriptor",
            "wacz_version = \"1.1.1\"",
            "WACZ contextual metadata",
            "mainPageUrl",
            "minimal-wacz-datapackage-digest-descriptor",
            "build_capture_wacz()",
            "source_artifact_storage_path",
            "archive/capture-get-7.warc",
            "WARC record `offset`",
            "byte length",
            "伪造 offset",
            "WARC-Payload-Digest",
            "改写 digest",
        ),
        "docs/external-project-research/py-wacz/README.md": (
            "py-wacz",
            "validate",
            "datapackage-digest.json",
            "capture_wacz_integrity_profile()",
            "py-wacz-inspired-wacz-integrity-profile-v1",
        ),
        "docs/external-project-research/outbackcdx/README.md": (
            "CDX index server",
            "CDXJ",
            "capture lookup",
            "minimal-cdxj-descriptor",
            "indexes/index.cdxj",
            "source_artifact_storage_path",
            "WARC record `offset`",
            "byte locator",
            "WARC-Payload-Digest",
            "改写 digest",
        ),
        "docs/external-project-research/memento/README.md": (
            "Original Resource",
            "Memento",
            "TimeGate",
            "TimeMap",
            "Memento-Datetime",
            "Link: <original-url>; rel=\"original\"",
            "GET /api/replay/timegate?url=...",
            "Accept-Datetime",
            "Vary: accept-datetime",
            "302-style TimeGate",
            "GET /api/replay/timemap?url=...",
            "format=link",
            "application/link-format",
            "format=cdxj",
            "application/cdxj+plain",
            "format=ndjson",
            "application/x-ndjson",
            "timemap_urls",
            "limit",
            "cursor",
            "page",
            "bounded_timemap_page",
            "cursor_uses_urlkey_timestamp_capture_id",
            "not_full_timemap_when_has_more",
            "replay_urlkey_capture_index",
            "capture_table_scan_fallback",
            "Accept header",
            "显式 `format=` 参数优先于 `Accept`",
            "按 `q=` quality values 选择最高优先级",
            "URI-M 和 TimeGate `Link` headers 会同时暴露 JSON、link-format、CDXJ 和 NDJSON TimeMap relation",
            "按 capture datetime 升序排列",
            "replay.memento",
            "memento_url",
            "timegate_url",
            "timemap_url",
            "302 response 不返回 `Memento-Datetime`",
        ),
        "docs/external-project-research/lucene/README.md": (
            "query analysis",
            "fielded matching",
            "BM25Similarity",
            "UnifiedHighlighter",
            "snippet_diagnostics",
            "term_field_matches",
            "lucene-tantivy-inspired-search-segment-merge-plan-v1",
            "immutable_segments_with_background_merges",
            "not_merge_scheduler",
        ),
        "docs/external-project-research/tantivy/README.md": (
            "Tantivy",
            "indexed / stored field",
            "TextOptions",
            "bounded stored preview",
            "tantivy-inspired-indexed-vs-stored-text-v1",
            "_search_vector_document",
            "snippet_diagnostics.stored_text_truncated=true",
            "lucene-tantivy-inspired-search-segment-merge-plan-v1",
            "not_tantivy_index_writer",
        ),
        "docs/external-project-research/opensearch/README.md": (
            "OpenSearch",
            "bool.filter",
            "aggregations",
            "keyword/raw field",
            "facets",
            "facets_metadata.source=result_side_bounded_items",
            "search_plan.profile=webarchiver-search-query-filter-plan-v1",
            "filters_affect_rank=false",
        ),
        "docs/external-project-research/norconex/README.md": (
            "Norconex Web Crawler Manual",
            "Collect、Import 和 Commit",
            "incremental crawling",
            "HTTP validator",
            "committer lineage",
            "evaluation_policy",
            "POST /api/frontier/strategy-scorecard",
            "historical outcome scorecard",
            "discovery-yield metrics",
            "discovery_hit_rate",
            "mean_discovered_url_count",
            "yield evidence coverage counts",
            "evidence_coverage.profile=frontier-strategy-scorecard-evidence-coverage-v1",
            "evidence_gaps",
            "discovery_evidence_attempts",
            "saved_information_summary_attempts",
            "search_index_matchable_attempts",
            "saved-information yield metrics",
            "saved_information_hit_rate",
            "mean_saved_record_count",
            "mean_structured_field_count",
            "search-index yield metrics",
            "search_index_hit_rate",
            "mean_search_index_document_count",
            "readable_search_index_hit_rate",
            "mean_readable_search_index_document_count",
            "low_noise_search_index_hit_rate",
            "mean_low_noise_search_index_document_count",
            "quality_yield_policy.low_noise_template_noise_ratio_max=0.25",
            "shadow_replay",
            "selected-only score comparison",
            "candidate_snapshot_replay",
            "bounded snapshot comparison",
            "skipped_reasons",
            "truncated_snapshots",
            "candidate-set counterfactual decision replay",
            "counterfactual decision replay",
        ),
        "docs/external-project-research/yacy/README.md": (
            "YaCy documentation",
            "YaCy Crawler API",
            "search index",
            "scheduler",
            "strategy comparison",
            "shadow_replay",
            "candidate_snapshot_replay",
            "bounded snapshot comparison",
            "skipped_reasons",
            "truncated_snapshots",
            "candidate-set replay",
            "duplicate_suppression_rate",
            "discovery-yield metrics",
            "discovery_hit_rate",
            "mean_discovered_url_count",
            "yield evidence coverage counts",
            "evidence_coverage.profile=frontier-strategy-scorecard-evidence-coverage-v1",
            "evidence_gaps",
            "discovery_evidence_attempts",
            "saved_information_summary_attempts",
            "search_index_matchable_attempts",
            "saved-information yield metrics",
            "saved_information_hit_rate",
            "mean_saved_record_count",
            "mean_structured_field_count",
            "search_index_hit_rate",
            "mean_search_index_document_count",
            "readable_search_index_hit_rate",
            "mean_readable_search_index_document_count",
            "low_noise_search_index_hit_rate",
            "mean_low_noise_search_index_document_count",
            "quality_yield_policy.low_noise_template_noise_ratio_max=0.25",
            "search index yield",
        ),
        "docs/external-project-research/colly/README.md": (
            "轻量 collector",
            "LimitRule",
        ),
        "docs/external-project-research/crawler-commons/README.md": (
            "robots",
            "sitemaps",
            "SiteMapParser",
            "SiteMapIndex",
            "gzip",
            "invalid gzip sitemap body",
            "UTF-8 BOM",
            "重复 URL",
            "RSS",
            "Atom",
            "lastmod",
            "priority_hint",
            "ignored sitemap url entry without loc",
            "ignored sitemap index entry without loc",
            "ignored RSS sitemap item without link",
            "ignored Atom sitemap entry without link",
            "ignored invalid sitemap lastmod",
            "ignored invalid sitemap changefreq",
            "ignored invalid sitemap priority",
            "non-finite priority",
            "same-site sitemap index scope",
            "ignored sitemap index changefreq",
            "ignored sitemap index priority",
            "parse_robots_sitemaps()",
            "`Sitemap:`",
            "whitespace-prefixed inline comments",
            "scheduler/sitemaps.py",
            "sitemap_frontier_ingest.py",
            "sitemap_url_discovered",
            "metadata_json.sitemap_discovery",
            "sitemap_refresh_capacity_plan()",
            "GET /api/frontier/sitemap-refresh-capacity-plan",
            "crawler-commons-inspired-sitemap-refresh-capacity-plan-v1",
            "bounded same-site recursive sitemap index refresh",
            "not_sitemap_fetcher",
            "not_recursive_sitemap_runtime",
            "not_frontier_enqueue",
            "raw_candidate_urls_not_returned",
        ),
        "docs/external-project-research/google-robotstxt/README.md": (
            "Robots Exclusion Protocol",
            "RFC 9309",
            "Allow",
            "Disallow",
            "evaluate_robots_policy",
            "RobotsPolicyResult",
            "crawl_delay_seconds",
            "request_rate",
            "robots_body",
            "robots_policy",
            "respect_allow_disallow",
            "to_evidence_json",
            "robots_policy_evidence",
            "robots_body_not_available",
            "ApexDomain.notes_json[\"robots_txt_body\"]",
            "robots-disallowed",
            "robots-crawl-delay",
            "next_eligible_at",
        ),
        "docs/external-project-research/browser-use/README.md": (
            "custom tools",
            "structured output",
            "browser_action.tool_name",
        ),
        "docs/external-project-research/stagehand/README.md": (
            "act()",
            "extract()",
            "observe()",
            "browser_action.observation",
            "browser_observation_count",
        ),
        "docs/external-project-research/outlines/README.md": (
            "structured generation",
            "JSON Schema",
            "Pydantic",
            "CFG",
            "field_quality_summary",
            "GeneratedSpecV1.model_json_schema(mode=\"validation\")",
        ),
        "docs/external-project-research/great-expectations/README.md": (
            "data quality",
            "Expectation Suite",
            "Checkpoint",
            "min_non_empty_structured_fields",
            "require_probably_readable",
            "min_readability_score",
            "max_template_noise_ratio",
            "expected_useful_text_digest",
            "useful_text_signature.digest",
            "benchmark_expectation.quality_expectations",
            "benchmark_quality_summary",
            "great-expectations-whylogs-inspired-generated-promotion-readiness-profile-v1",
            "promotion-readiness-profile",
        ),
        "docs/external-project-research/river/README.md": (
            "online learning",
            "concept-drift",
            "learn_one",
            "predict_one",
            "parameter_drift_too_large",
            "training_validation_split",
            "topic-calibration-drift-profile",
            "raw_urls_not_returned",
            "time-based backtest",
        ),
        "docs/external-project-research/evidently/README.md": (
            "Data Drift Preset",
            "current/reference",
            "prediction drift",
            "topic-calibration-drift-profile",
            "raw URL",
        ),
        "docs/external-project-research/crawlee/README.md": (
            "persistent queue",
            "session management",
            "request queue",
            "queue_policy",
            "queue_model=projection",
            "max_retries=3",
            "session_pool=not_configured",
            "durable request queue",
        ),
        "docs/external-project-research/apify-platform/README.md": (
            "Actor run lifecycle",
            "Dataset",
            "Key-Value Store",
            "Request Queue",
            "platform_storage_summary",
            "apify-inspired-generated-run-v1",
            "default_dataset.item_count",
            "default_request_queue.source=benchmark_dataset",
        ),
        "docs/external-project-research/trafilatura/README.md": (
            "boilerplate removal",
            "readable text",
            "derived_metadata.document_title",
            "derived_metadata.leading_heading",
        ),
        "docs/external-project-research/apache-tika/README.md": (
            "Apache Tika",
            "text extraction",
            "metadata extraction",
            "language detection",
            "derived_metadata.language",
            "READABLE_TEXT_EXTRACTION_DESCRIPTOR.version",
            "2026-05-20.1",
        ),
        "docs/external-project-research/apache-solr-deduplication/README.md": (
            "Apache Solr",
            "SignatureUpdateProcessorFactory",
            "TextProfileSignature",
            "near duplicate",
            "signatureField",
            "overwriteDupes=false",
            "near_duplicate_signature",
            "simhash-inspired-readable-near-duplicate-signature-v1",
            "near_duplicate_storage_skip_advisory",
            "simhash-inspired-generated-near-duplicate-storage-skip-advisory-v1",
            "not_deduplication_decision",
        ),
        "docs/external-project-research/mozilla-readability/README.md": (
            "Reader View",
            "isProbablyReaderable",
            "readability_signal",
            "is_probably_readable",
            "template_noise_ratio",
            "derived_metadata.document_title",
            "derived_metadata.leading_heading",
            "quality_expectations.require_probably_readable",
            "quality_expectations.min_readability_score",
            "quality_expectations.max_template_noise_ratio",
            "quality_expectations.expected_useful_text_digest",
        ),
        "docs/external-project-research/justext/README.md": (
            "paragraph",
            "boilerplate",
            "template_noise_ratio",
            "quality_expectations.max_template_noise_ratio",
        ),
        "docs/external-project-research/readability-lxml/README.md": (
            "readability.Document",
            "main body",
            "derived_metadata.document_title",
            "derived_metadata.leading_heading",
        ),
        "docs/external-project-research/dragnet/README.md": (
            "block-level classification",
            "boilerplate",
            "useful_text_signature",
            "dragnet-inspired-readable-content-signature-v1",
            "near_duplicate_signature",
            "simhash-inspired-readable-near-duplicate-signature-v1",
            "near_duplicate_storage_skip_advisory",
            "not_storage_skip_decision",
            "expected_useful_text_digest",
            "content_hash",
        ),
        "docs/external-project-research/warcprox/README.md": (
            "warcprox",
            "MITM HTTP/S proxy",
            "browser driver 与 WARC writer 解耦",
            "archive_proxy_capture",
        ),
        "docs/external-project-research/guardrails-ai/README.md": (
            "Guardrails AI",
            "validation failure repair",
            "re-ask loop",
            "generated_spec_validation_feedback",
            "guardrails-instructor-inspired-generated-repair-readiness-profile-v1",
            "guardrails-instructor-inspired-generated-repair-plan-v1",
            "repair-readiness-scorecard",
            "repair-plan",
        ),
        "docs/external-project-research/instructor/README.md": (
            "Instructor",
            "retry feedback",
            "reask_candidate_count",
            "guardrails-instructor-inspired-generated-repair-readiness-profile-v1",
            "guardrails-instructor-inspired-generated-repair-plan-v1",
            "not_auto_runtime_repair_execution",
        ),
        "docs/external-project-research/whylogs/README.md": (
            "whylogs",
            "data profiles",
            "mergeable",
            "whylogs-inspired-generated-validation-profile-v1",
            "validation_outcome_scorecard",
            "great-expectations-whylogs-inspired-generated-promotion-readiness-profile-v1",
            "promotion-readiness-profile",
        ),
        "docs/external-project-research/unstructured/README.md": (
            "Unstructured",
            "typed elements",
            "metadata",
            "unstructured-inspired-generated-saved-information-profile-v1",
            "saved-information-scorecard",
        ),
        "docs/external-project-research/extruct/README.md": (
            "extruct",
            "JSON-LD",
            "Microdata",
            "RDFa",
            "OpenGraph",
            "Microformats",
            "Dublin Core",
            "extruct-inspired-generated-structured-metadata-profile-v1",
            "structured-metadata-scorecard",
            "not_raw_metadata_values",
            "not_schema_org_validation",
        ),
        "docs/external-project-research/dagster/README.md": (
            "Dagster",
            "asset checks",
            "schedules",
            "sensors",
            "run key",
            "cursor",
            "generated crawler",
            "dagster-inspired-generated-crawler-deployment-profile-v1",
            "deployment-profile",
            "not_dagster_asset_graph",
            "not_schedule_runtime",
            "cronjob_control_plane",
        ),
        "docs/external-project-research/kubernetes-cronjob/README.md": (
            "Kubernetes CronJob",
            ".spec.concurrencyPolicy",
            ".spec.startingDeadlineSeconds",
            ".spec.successfulJobsHistoryLimit",
            ".spec.failedJobsHistoryLimit",
            ".spec.timeZone",
            "kubernetes-cronjob-inspired-generated-schedule-control-plane-v1",
            "cronjob_control_plane_only",
        ),
        "docs/external-project-research/robot-framework-browser/README.md": (
            "Robot Framework Browser",
            "Playwright",
            "reviewable browser-action DSL",
            "generated_spec_browser_action_plan",
        ),
        "docs/external-project-research/scrapling/README.md": (
            "Scrapling",
            "adaptive scraping / automatch",
            "selector_relocation_evidence",
            "selector_drift_repair_directives.profile=scrapling-robula-inspired-generated-selector-drift-repair-v1",
            "robula-scrapling-inspired-generated-selector-robustness-profile-v1",
            "selector-robustness-scorecard",
            "`accepted` relocation 仍是 observation-only",
            "不返回 raw selector、raw DOM、raw URL、raw text 或 raw field value",
            "不是 runtime relocation engine",
        ),
        "docs/external-project-research/robula-plus/README.md": (
            "Robula+",
            "XPath locator",
            "selector_drift_repair_directives.profile=scrapling-robula-inspired-generated-selector-drift-repair-v1",
            "robula-scrapling-inspired-generated-selector-robustness-profile-v1",
            "heuristic lint",
            "`needs_review` / `rejected`",
            "`accepted` relocation 只保留为观察信号",
            "selector relocation runtime",
            "auto-promotion",
        ),
        "docs/external-project-research/openwayback/README.md": (
            "OpenWayback",
            "URL-time lookup",
            "access control",
            "TimeMap",
        ),
        "docs/external-project-research/solrwayback/README.md": (
            "SolrWayback",
            "WARC-derived search index",
            "facets",
            "include_facets",
        ),
        "docs/external-project-research/bubing/README.md": (
            "BUbiNG",
            "web-scale frontier",
            "per-host politeness",
            "crawl trap",
            "bounded candidate batch",
            "execution-filtered projection",
            "include_suppressed=false",
            "future `ApexDomain.cooldown_until`",
            "_candidate_rows_paginated()",
        ),
        "docs/external-project-research/irlbot/README.md": (
            "IRLbot",
            "Scaling to 6 Billion Pages",
            "large-scale crawler",
            "discovery_fanout_summary",
            "irlbot-inspired-discovery-fanout-v1",
            "fanout_bucket",
            "raw_url_list_persisted=false",
        ),
        "docs/external-project-research/webgraph/README.md": (
            "WebGraph",
            "compressed web graph",
            "lazy access",
            "integer node id",
            "arc stream",
            "scheduler.url_identity",
            "duplicate_cluster_key",
            "topic_link_edges",
            "source_url_id -> target_url_id",
            "GET /api/topic-review/topic-link-arc-stream",
            "GET /api/topic-review/topic-graph-host-domain-feature-profile",
            "webgraph-inspired-topic-link-arc-stream-v1",
            "commoncrawl-inspired-topic-link-host-domain-feature-profile-v1",
            "bounded compact arc stream",
            "keyset cursor",
            "after_source_url_id",
            "硬上限 10000",
            "不是新的 compressed graph store",
        ),
        "docs/external-project-research/hyphe/README.md": (
            "Hyphe",
            "human-in-the-loop",
            "web corpus",
            "crawl expansion review",
            "topic boundary",
        ),
        "docs/external-project-research/vespa/README.md": (
            "Vespa",
            "ranking profiles",
            "feature logging",
            "model/version deployment",
            "online evaluation",
            "validation_holdout",
        ),
        "docs/external-project-research/webarena/README.md": (
            "WebArena",
            "realistic web environment",
            "functional correctness",
            "benchmark tasks",
            "benchmark_score_summary.pass_rate",
        ),
        "docs/external-project-research/diffbot/README.md": (
            "Diffbot",
            "automatic structured extraction",
            "confidence",
            "provenance",
            "field_confidences",
            "field_provenance",
        ),
        "docs/external-project-research/playwright/README.md": (
            "Playwright",
            "tracing",
            "DOM snapshot",
            "browser_action_trace",
            "min_browser_trace_steps",
            "browser_trace_summary",
            "playwright-stagehand-inspired-browser-action-trace-summary-v1",
            "GET /api/generated-scripts/browser-trace-readiness-profile",
            "playwright-stagehand-inspired-generated-browser-trace-readiness-profile-v1",
            "not_playwright_trace_zip_store",
            "not_artifact_writer",
            "raw_trace_not_returned",
            "lightweight evidence payload",
            "not_playwright_trace_zip",
            "raw_dom_snapshot_persisted=false",
        ),
        "docs/external-project-research/airbyte/README.md": (
            "Airbyte",
            "declarative manifest",
            "primary key",
            "cursor",
            "incremental_cursor_field",
            "record_identity",
            "generated_spec_manifest_summary.profile=airbyte-inspired-generated-spec-manifest-summary-v1",
            "manifest_hash",
            "comparable_spec_available",
            "JSON boolean `use_generated_spec`",
            "workflow 前返回 `400`",
        ),
        "docs/external-project-research/singer-spec/README.md": (
            "Singer",
            "primary key",
            "replication key",
            "STATE",
            "record_identity_evidence",
            "airbyte-singer-inspired-saved-record-identity-v1",
            "saved_identity_evidence_hit_rate",
            "mean_saved_identity_digest_count",
            "not_deduplication_decision",
        ),
        "docs/external-project-research/zyte-api/README.md": (
            "Zyte API",
            "capability-oriented API surface",
            "proxy_fetch",
            "platform proxy",
            "runtime capability",
        ),
        "docs/external-project-research/scrapegraphai/README.md": (
            "ScrapeGraphAI",
            "pipeline graph",
            "workflow_graph",
            "browser_step_count",
            "extraction_step_count",
        ),
    }

    for relative_path, phrases in expected.items():
        content = _read(relative_path)
        for phrase in phrases:
            assert phrase in content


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


def test_architecture_docs_describe_single_topic_frontier_state_flow() -> None:
    architecture = _read("docs/architecture.md")
    old_delegate_limit = "delegates_" "single_row_claim"
    old_delegate_text = "委托给单行"

    assert "单 topic frontier" in architecture
    assert "topic_frontier_states" in architecture
    assert "frontier_leases 和 frontier_decision_audits 是执行证据" in architecture
    assert "in-process background maintenance" in architecture
    assert "没有后台 reclaim scheduler" not in architecture
    assert "discovery_fanout_summary" in architecture
    assert "irlbot-inspired-discovery-fanout-v1" in architecture
    assert "raw URL list" in architecture
    assert "status_flow_summary.profile=stormcrawler-inspired-url-status-v1" in architecture
    assert "frontier_queue_summary.profile=heritrix-inspired-frontier-queue-summary-v1" in architecture
    assert "decision_json.frontier_queue_summary" in architecture
    assert "queue_limit" in architecture
    assert "returned_queue_count" in architecture
    assert "queue_truncated" in architecture
    assert "max_priority" in architecture
    assert "decision_rule_evidence.profile=heritrix-inspired-frontier-decision-rule-evidence-v1" in architecture
    assert "final_decision" in architecture
    assert "scheduler_selectable" in architecture
    assert "scrapy-autothrottle-inspired-host-pacing-profile-v1" in architecture
    assert "projection_truncated" in architecture
    assert "host_budget_truncated" in architecture
    assert "bullmq-sqs-inspired-frontier-lease-health-profile-v1" in architecture
    assert "lease_sample_truncated" in architecture
    assert "datasketches-inspired-frontier-cardinality-observation-profile-v1" in architecture
    assert "由 `limit + 1` projection probe 派生" in architecture
    assert "not_runtime_autothrottle_controller" in architecture
    assert "runtime frontier projection" in architecture
    assert "execution-filtered projection" in architecture
    assert "future `ApexDomain.cooldown_until`" in architecture
    assert "diagnostic projection" in architecture
    assert "frontera-inspired-keyset-frontier-page-v1" in architecture
    assert "Url.id` keyset cursor" in architecture
    assert "next_cursor" in architecture
    assert "has_more" in architecture
    assert "url_id_order_not_priority_order" in architecture
    assert "not_live_selection_order" in architecture
    assert "ubicrawler-inspired-frontier-host-partition-v1" in architecture
    assert "ubicrawler-inspired-frontier-worker-assignment-v1" in architecture
    assert "partition_id" in architecture
    assert "frontier_worker_assignment" in architecture
    assert "worker_set_hash" in architecture
    assert "highest-random-weight" in architecture
    assert "not_frontier_claim" in architecture
    assert "modulo_partition_not_consistent_hash_ring" in architecture
    assert "not_worker_lease" in architecture
    assert "worker_lease_generation" in architecture
    assert "`worker_id` 会在 API 和 service 边界去除首尾空白" in architecture
    assert "worker_claim_evidence" in architecture
    assert "kubernetes-inspired-ready-queue-worker-claim-v1" in architecture
    assert "worker_shard_filter_evidence" in architecture
    assert "kubernetes-inspired-ready-queue-worker-shard-filter-v1" in architecture
    assert "POST /api/frontier/worker-tick" in architecture
    assert "FrontierRunner.frontier_worker_tick()" in architecture
    assert "kubernetes-inspired-frontier-worker-tick-v1" in architecture
    assert "WEBARCHIVER_FRONTIER_WORKER_TICK_INTERVAL_SECONDS" in architecture
    assert "WEBARCHIVER_FRONTIER_WORKER_TICK_ASSIGNMENTS" in architecture
    assert "python3 -m webarchiver.main frontier-worker-daemon --worker-id worker-a --shard-id 7" in architecture
    assert "docker compose profile `frontier-worker`" in architecture
    assert "frontier-worker-daemon-run-v1" in architecture
    assert "single_process_worker_daemon" in architecture
    assert "requires_explicit_shard_assignment" in architecture
    assert "not_distributed_worker_cluster" in architecture
    assert "not_auto_rebalance" in architecture
    assert "not_exactly_once_worker_runtime" in architecture
    assert "python3 -m webarchiver.main background-maintenance-daemon" in architecture
    assert "docker compose profile `background-maintenance`" in architecture
    assert "background-maintenance-daemon-run-v1" in architecture
    assert "single_process_background_maintenance_daemon" in architecture
    assert "reuses_background_maintenance_service_loops" in architecture
    assert "--respect-enabled-env" in architecture
    assert "--max-run-seconds 0" in architecture
    assert "python3 -m webarchiver.main generated-site-crawler-schedule-worker-daemon --worker-id site-worker-a" in architecture
    assert "docker compose profile `generated-site-crawler-schedule-worker`" in architecture
    assert "GeneratedSiteCrawlerService.schedule_worker_tick()" in architecture
    assert "generated-site-crawler-schedule-worker-daemon-run-v1" in architecture
    assert "single_process_generated_site_crawler_schedule_worker_daemon" in architecture
    assert "claim_and_plan_only" in architecture
    assert "--complete-blocked-plan" in architecture
    assert "--launch-ready-plan-crawl-job" in architecture
    assert "--enqueue-ready-plan-seeds" in architecture
    assert "--advance-terminal-cursor" in architecture
    assert "completion_result_counts" in architecture
    assert "ready_plan_crawl_job_count_total" in architecture
    assert "ready_plan_seed_enqueue_count_total" in architecture
    assert "schedule_cursor_advancement_count_total" in architecture
    assert "generated-site-crawler-crawl-job-seed-ready-queue-enqueue-v1" in architecture
    assert "generated-site-crawler-schedule-ready-plan-completion-summary-v1" in architecture
    assert "GET /api/generated-scripts/site-crawlers/{crawler_id}/frontier-result-handoff-profile" in architecture
    assert "generated-site-crawler-frontier-result-handoff-profile-v1" in architecture
    assert "payload_writer_ready_count" in architecture
    assert "frontier_crawl_job_launch_only" in architecture
    assert "ready_queue_materialization_only" in architecture
    assert "cursor_advancement_gate_only" in architecture
    assert "blocked_plan_completion_only" in architecture
    assert "not_generated_automation_worker_cluster" in architecture
    assert "--visibility-timeout-seconds" in architecture
    assert "--max-ticks 1" in architecture
    assert "WEBARCHIVER_BRANCH_YIELD_RECOMPUTE_INTERVAL_SECONDS" in architecture
    assert "background_maintenance.branch_yield_recompute" in architecture
    assert "BackgroundMaintenanceService.tick_branch_yield_recompute()" in architecture
    assert "background-maintenance:branch-yield-recompute" in architecture
    assert "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_ENQUEUE_INTERVAL_SECONDS" in architecture
    assert "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_ENQUEUE_BATCH_SIZE" in architecture
    assert "background_maintenance.generated_site_crawler_schedule_enqueue" in architecture
    assert "BackgroundMaintenanceService.tick_generated_site_crawler_schedule_enqueue()" in architecture
    assert "GeneratedSiteCrawlerService.record_due_schedule_requests()" in architecture
    assert "background-maintenance:generated-site-crawler-schedule-enqueue" in architecture
    assert "不执行 crawler、不 claim worker、不 complete request、不推进 cursor" in architecture
    assert "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCE_INTERVAL_SECONDS" in architecture
    assert "WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCE_BATCH_SIZE" in architecture
    assert "background_maintenance.generated_site_crawler_schedule_cursor_advance" in architecture
    assert "BackgroundMaintenanceService.tick_generated_site_crawler_schedule_cursor_advance()" in architecture
    assert "GeneratedSiteCrawlerService.advance_terminal_schedule_cursors()" in architecture
    assert "generated-site-crawler-schedule-cursor-maintenance-tick-v1" in architecture
    assert "schedule_cursor_processed_at" in architecture
    assert "cursor_advancement_gate_only" in architecture
    assert "background-maintenance:generated-site-crawler-schedule-cursor-advance" in architecture
    assert "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_INTERVAL_SECONDS" in architecture
    assert "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_BATCH_SIZE" in architecture
    assert "WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_MAX_STALLED_COUNT" in architecture
    assert "background_maintenance.generated_crawler_automation_stale_reclaim" in architecture
    assert "BackgroundMaintenanceService.tick_generated_crawler_automation_stale_reclaim()" in architecture
    assert "GeneratedScriptRunService.reclaim_stale_generated_crawler_automation_requests()" in architecture
    assert "background-maintenance:generated-crawler-automation-stale-reclaim" in architecture
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS" in architecture
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE" in architecture
    assert "background_maintenance.generated_payload_worker_lease_expire_stale" in architecture
    assert "BackgroundMaintenanceService.tick_generated_payload_worker_lease_expire_stale()" in architecture
    assert "background-maintenance:generated-payload-worker-lease-expire-stale" in architecture
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_INTERVAL_SECONDS" in architecture
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_BATCH_SIZE" in architecture
    assert "WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS" in architecture
    assert "background_maintenance.generated_payload_work_item_reclaim" in architecture
    assert "BackgroundMaintenanceService.tick_generated_payload_work_item_reclaim()" in architecture
    assert "background-maintenance:generated-payload-work-item-reclaim" in architecture
    assert "generated-site-crawler-payload-extraction-worker-fleet-profile-v1" in architecture
    assert "payload_extraction_worker_fleet_profile()" in architecture
    assert "payload-extraction-worker-fleet-profile" in architecture
    assert "scaling_recommendation" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_INTERVAL_SECONDS" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_BATCH_SIZE" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_INTERVAL_SECONDS" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_BATCH_SIZE" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_INTERVAL_SECONDS" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_LIMIT" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_EXPIRING_SOON_SECONDS" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_HEARTBEAT_STALE_AFTER_SECONDS" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_TARGET_READY_BACKLOG_PER_WORKER" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_MAX_RECOMMENDED_WORKER_COUNT" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_WORKER_GROUP" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_FORCE_RECORD" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_INTERVAL_SECONDS" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECOMMENDATION_LIMIT" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_MIN_WORKER_COUNT" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_MAX_WORKER_COUNT" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_WORKER_GROUP" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_FORCE_RECORD" in architecture
    assert "background_maintenance.search_index_coverage_repair" in architecture
    assert "background_maintenance.search_index_work_item_reclaim" in architecture
    assert "background_maintenance.search_index_worker_lease_expire_stale" in architecture
    assert "background_maintenance.search_index_worker_fleet_recommendation_record" in architecture
    assert "background_maintenance.search_index_worker_fleet_target_record" in architecture
    assert "BackgroundMaintenanceService.tick_search_index_coverage_repair()" in architecture
    assert "BackgroundMaintenanceService.tick_search_index_work_item_reclaim()" in architecture
    assert "BackgroundMaintenanceService.tick_search_index_worker_lease_expire_stale()" in architecture
    assert "BackgroundMaintenanceService.tick_search_index_worker_fleet_recommendation_record()" in architecture
    assert "BackgroundMaintenanceService.tick_search_index_worker_fleet_target_record()" in architecture
    assert "background-maintenance:search-index-coverage-repair" in architecture
    assert "background-maintenance:search-index-work-item-reclaim" in architecture
    assert "background-maintenance:search-index-worker-lease-expire-stale" in architecture
    assert "background-maintenance:search-index-worker-fleet-recommendation-record" in architecture
    assert "background-maintenance:search-index-worker-fleet-target-record" in architecture
    assert "search-index-work-queue-alert-profile" in architecture
    assert "GET /api/search/work-queue-alert-profile" in architecture
    assert "search-index-work-queue-alert-profile-v1" in architecture
    assert "bounded_search_index_work_queue_alert_profile" in architecture
    assert "search-index-work-item-heartbeat" in architecture
    assert "POST /api/search/work-item-heartbeat" in architecture
    assert "search-index-work-item-heartbeat-v1" in architecture
    assert "search-index-work-item-worker-fleet-profile" in architecture
    assert "GET /api/search/work-item-worker-fleet-profile" in architecture
    assert "search-index-work-item-worker-fleet-profile-v1" in architecture
    assert "search-index-work-item-worker-fleet-recommendation-record" in architecture
    assert "POST /api/search/work-item-worker-fleet-recommendation-record" in architecture
    assert "search-index-work-item-worker-fleet-recommendation-record-v1" in architecture
    assert "record_search_index_work_item_worker_fleet_recommendation()" in architecture
    assert "search-index-worker-fleet-recommendation-profile" in architecture
    assert "GET /api/search/work-item-worker-fleet-recommendation-profile" in architecture
    assert "search-index-worker-fleet-recommendation-ledger-profile-v1" in architecture
    assert "search-index-worker-fleet-recommendation-compact-v1" in architecture
    assert "search_index_worker_fleet_recommendations" in architecture
    assert "search-index-worker-fleet-target-record" in architecture
    assert "POST /api/search/worker-fleet-target-record" in architecture
    assert "search-index-worker-fleet-target-record-v1" in architecture
    assert "record_search_index_worker_fleet_target()" in architecture
    assert "search-index-worker-fleet-target-profile" in architecture
    assert "GET /api/search/worker-fleet-target-profile" in architecture
    assert "search-index-worker-fleet-target-profile-v1" in architecture
    assert "search_index_worker_fleet_target_profile()" in architecture
    assert "search-index-worker-fleet-target-compact-v1" in architecture
    assert "search_index_worker_fleet_targets" in architecture
    assert "search-index-worker-fleet-target-claim-next" in architecture
    assert "POST /api/search/worker-fleet-target-claim-next" in architecture
    assert "search-index-worker-fleet-target-claim-next-v1" in architecture
    assert "claim_next_search_index_worker_fleet_target()" in architecture
    assert "search-index-worker-fleet-target-complete" in architecture
    assert "POST /api/search/worker-fleet-target-complete" in architecture
    assert "search-index-worker-fleet-target-completion-v1" in architecture
    assert "complete_search_index_worker_fleet_target()" in architecture
    assert "search-index-worker-lease-acquire" in architecture
    assert "search-index-worker-lease-renew" in architecture
    assert "search-index-worker-lease-release" in architecture
    assert "search-index-worker-lease-expire-stale" in architecture
    assert "search-index-worker-lease-liveness-profile" in architecture
    assert "POST /api/search/worker-lease-acquire" in architecture
    assert "POST /api/search/worker-lease-renew" in architecture
    assert "POST /api/search/worker-lease-release" in architecture
    assert "POST /api/search/worker-lease-expire-stale" in architecture
    assert "GET /api/search/worker-lease-liveness-profile" in architecture
    assert "search-index-worker-lease-acquire-v1" in architecture
    assert "search-index-worker-lease-renewal-v1" in architecture
    assert "search-index-worker-lease-release-v1" in architecture
    assert "search-index-worker-lease-expire-stale-v1" in architecture
    assert "search-index-worker-lease-liveness-profile-v1" in architecture
    assert "search_index_worker_leases" in architecture
    assert "worker_lease_enabled" in architecture
    assert "worker_lease_generation" in architecture
    assert "worker_lease_renewal_before_tick" in architecture
    assert "worker_lease_reacquire_when_not_active" in architecture
    assert "worker_lease_release_on_shutdown" in architecture
    assert "worker_lease_release_best_effort" in architecture
    assert "worker_lease_does_not_replace_work_item_claim" in architecture
    assert "worker_observation_sources" in architecture
    assert "bounded_search_index_work_item_worker_fleet_profile" in architecture
    assert "search_index_worker_fleet_recommendation_ledger" in architecture
    assert "bounded_search_index_worker_fleet_recommendation" in architecture
    assert "durable_recommendation_only" in architecture
    assert "metadata_only_worker_fleet_recommendation_ledger_scan" in architecture
    assert "search_index_worker_fleet_target_ledger" in architecture
    assert "bounded_search_index_worker_fleet_target" in architecture
    assert "search_index_worker_fleet_target_claim_next" in architecture
    assert "target_completion_only" in architecture
    assert "target_claim_token_returned_once" in architecture
    assert "claim_token_hash_only_persisted" in architecture
    assert "claim_token_hash_only_verified" in architecture
    assert "orchestrator_id_hash_only_persisted" in architecture
    assert "orchestrator_id_hash_only_verified" in architecture
    assert "external_orchestrator_consumption_protocol" in architecture
    assert "external_orchestrator_result_recorded" in architecture
    assert "orchestrator_handoff_only" in architecture
    assert "durable_target_only" in architecture
    assert "not_kubernetes_api_call" in architecture
    assert "search-index-worker-fleet-target-kubernetes-scale-readiness-profile" in architecture
    assert "search_index_worker_fleet_target_kubernetes_scale_readiness_profile()" in architecture
    assert "search-index-worker-fleet-target-kubernetes-scale-readiness-profile-v1" in architecture
    assert "search-index-worker-fleet-target-kubernetes-scale-rbac-check" in architecture
    assert "check_search_index_worker_fleet_target_kubernetes_scale_rbac()" in architecture
    assert "search-index-worker-fleet-target-kubernetes-scale-rbac-check-v1" in architecture
    assert "search-index-worker-fleet-target-kubernetes-scale-current-profile" in architecture
    assert "search_index_worker_fleet_target_kubernetes_scale_current_profile()" in architecture
    assert "search-index-worker-fleet-target-kubernetes-scale-current-profile-v1" in architecture
    assert "kubernetes_scale_subresource_get_only" in architecture
    assert "scale_observation_only" in architecture
    assert "search-index-worker-fleet-target-kubernetes-scale-reconciliation-profile" in architecture
    assert "search_index_worker_fleet_target_kubernetes_scale_reconciliation_profile()" in architecture
    assert "search-index-worker-fleet-target-kubernetes-scale-reconciliation-profile-v1" in architecture
    assert "kubernetes_scale_reconciliation_profile" in architecture
    assert "hpa_control_loop_evidence_only" in architecture
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-profile" in architecture
    assert "search_index_worker_fleet_target_kubernetes_scale_control_loop_profile()" in architecture
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-profile-v1" in architecture
    assert "kubernetes_scale_control_loop_profile" in architecture
    assert "evidence_only_control_loop" in architecture
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-apply" in architecture
    assert "search_index_worker_fleet_target_kubernetes_scale_control_loop_apply()" in architecture
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-apply-v1" in architecture
    assert "kubernetes_scale_control_loop_apply" in architecture
    assert "single_shot_kubernetes_scale_patch_executor" in architecture
    assert "--apply-kubernetes-control-loop-scale" in architecture
    assert "apply_search_index_worker_fleet_target_kubernetes_scale_control_loop()" in architecture
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-target-apply-v1" in architecture
    assert "target_ledger_control_loop_apply" in architecture
    assert "--advisory-lock-key" in architecture
    assert "skipped_advisory_lock_busy" in architecture
    assert "advisory_lock.key_hash_prefix" in architecture
    assert "postgres_transaction_advisory_lock_guard" in architecture
    assert "advisory_lock_only" in architecture
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-daemon" in architecture
    assert "run_search_index_worker_fleet_target_kubernetes_scale_control_loop_daemon()" in architecture
    assert "search-index-worker-fleet-target-kubernetes-scale-control-loop-daemon-run-v1" in architecture
    assert "single_process_kubernetes_scale_control_loop_daemon" in architecture
    assert "uses_single_shot_kubernetes_scale_patch_executor" in architecture
    assert "SelfSubjectAccessReview" in architecture
    assert "--kubernetes-bearer-token-file" in architecture
    assert "kubernetes_bearer_token_source" in architecture
    assert "mounted_bearer_token_file_supported" in architecture
    assert "raw_bearer_token_file_path_returned" in architecture
    assert "kubernetes_self_subject_access_review_only" in architecture
    assert "authorization_check_only" in architecture
    assert "not_subject_access_review_for_other_user" in architecture
    assert "required_kubernetes_rbac" in architecture
    assert "local_configuration_only" in architecture
    assert "does_not_call_kubernetes_api" in architecture
    assert "not_subject_access_review" in architecture
    assert "not_secret_manager" in architecture
    assert "not_hpa_adapter" in architecture
    assert "not_worker_process_mutation" in architecture
    assert "metadata_only_worker_fleet_profile" in architecture
    assert "metadata_only_search_index_worker_lease_liveness_profile" in architecture
    assert "bounded_search_index_worker_lease_scan" in architecture
    assert "bounded_search_index_worker_lease_expire_stale" in architecture
    assert "expire_stale_search_index_worker_leases()" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS" in architecture
    assert "WEBARCHIVER_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE" in architecture
    assert "derived_from_search_index_worker_lease_liveness_profile" in architecture
    assert "search_index_worker_lease_liveness_only" in architecture
    assert "not_work_item_claim" in architecture
    assert "raw_worker_ids_not_returned" in architecture
    assert "not_worker_membership_registry" in architecture
    assert "not_autoscaler" in architecture
    assert "search-index-work-item-alert-notification-enqueue" in architecture
    assert "search-index-work-item-alert-notification-deliver-next" in architecture
    assert "search-index-work-item-alert-notification-delivery-daemon" in architecture
    assert "search-index-work-item-alert-notification-queue-profile" in architecture
    assert "GET /api/search/work-item-alert-notification-queue-profile" in architecture
    assert "search-index-work-item-alert-notification-delivery-daemon-run-v1" in architecture
    assert "search-index-alert-notification-queue-profile-v1" in architecture
    assert "search_index_alert_notifications" in architecture
    assert "bounded_search_index_alert_notification_queue_profile" in architecture
    assert "metadata_only_notification_queue_sample" in architecture
    assert "raw_webhook_urls_not_returned" in architecture
    assert "claim_token_required" in architecture
    assert "claim_token_hash_only_verified" in architecture
    assert "claim_token_hash_only_persisted" in architecture
    assert "--max-work-items-per-tick" in architecture
    assert "bounded_search_index_work_items_per_tick" in architecture
    assert "search-index-work-item-reclaim" in architecture
    assert "POST /api/search/work-item-reclaim" in architecture
    assert "search-index-work-item-expired-claim-reclaim-v1" in architecture
    assert "bounded_search_index_work_item_expired_claim_reclaim" in architecture
    assert "status=degraded" in architecture
    assert "WEBARCHIVER_BACKGROUND_MAINTENANCE_ADVISORY_LOCKS_ENABLED" in architecture
    assert "WEBARCHIVER_TEST_POSTGRES_URL" in architecture
    assert "真实 PostgreSQL" in architecture
    assert "GET /api/frontier/scope-profile" in architecture
    assert "heritrix-inspired-frontier-scope-profile-v1" in architecture
    assert "scope_rule_profiles" in architecture
    assert "not_site_specific_sheet_runtime" in architecture
    assert "GET /api/frontier/crawl-trap-pressure-profile" in architecture
    assert "bubing-heritrix-inspired-frontier-crawl-trap-pressure-profile-v1" in architecture
    assert "trap_candidate_rate" in architecture
    assert "crawl_trap_evidence_not_topic_negative_label" in architecture
    assert "not_trap_classifier_training" in architecture
    assert "not_topic_relevance_label" in architecture
    assert "not_auto_suppression_update" in architecture
    assert "GET /api/frontier/generate-readiness-profile" in architecture
    assert "nutch-inspired-frontier-generate-readiness-profile-v1" in architecture
    assert "fetchlist_truncated" in architecture
    assert "not_nutch_crawldb_segment_generator" in architecture
    assert "transaction-level advisory lock" in architecture
    assert "pg_try_advisory_xact_lock" in architecture
    assert "advisory_lock.skipped_count" in architecture
    assert "advisory_lock.last_acquired" in architecture
    assert "不是 leader election" in architecture
    assert "worker_id:shard_id:worker_lease_generation[:crawl_job_id]" in architecture
    assert "BackgroundMaintenanceService.tick_frontier_worker()" in architecture
    assert "不自动 acquire、rebalance 或做 leader election" in architecture
    assert "没有 assignment 时 `background_maintenance.frontier_worker_tick.status=disabled`" in architecture
    assert "not_background_worker_daemon" in architecture
    assert "not_leader_election" in architecture
    assert "ix_frontier_worker_leases_worker_generation_status_expires" in architecture
    assert "GET /api/frontier/worker-leases/liveness-profile" in architecture
    assert "kubernetes-inspired-frontier-worker-lease-liveness-profile-v1" in architecture
    assert "metadata_only_worker_lease_liveness_profile" in architecture
    assert "raw_worker_identity_not_returned" in architecture
    assert "claim-next 会先按 worker active lease 拥有的 shard 缩小 ready row scan" in architecture
    assert "GET /api/frontier/ready-queue/claim-preview" in architecture
    assert "preview_truncated" in architecture
    assert "bounded_preview" in architecture
    assert "claim_order_policy.profile=cassandra-rocksdb-inspired-frontier-ready-queue-claim-order-v1" in architecture
    assert "single_shard_hot_key_order" in architecture
    assert "global_ready_bucket_topic_order" in architecture
    assert "ix_frontier_ready_queue_global_topic_claim_ordering" in architecture
    assert "shard_id_tie_breaker_only_to_avoid_low_shard_bias" in architecture
    assert "GET /api/frontier/ready-queue/lag-profile" in architecture
    assert "nats-jetstream-inspired-frontier-ready-queue-lag-profile-v1" in architecture
    assert "frontier_ready_queue_lag_profile()" in architecture
    assert "oldest_ready_lag_seconds" in architecture
    assert "shard_profiles" in architecture
    assert "ready_bucket_profiles" in architecture
    assert "bounded_ready_rows_only" in architecture
    assert "not_exact_queue_depth" in architecture
    assert "POST /api/frontier/ready-queue/reconcile" in architecture
    assert "kafka-inspired-frontier-ready-queue-reconciliation-v1" in architecture
    assert "reconcile_frontier_ready_queue()" in architecture
    assert "mutated_row_count" in architecture
    assert "stale_reason_counts" in architecture
    assert "not_full_queue_reconciliation" in architecture
    assert "not_queue_delete" in architecture
    assert "limit + 1" in architecture
    assert "projection_limit" in architecture
    assert "projection_truncated" in architecture
    assert "claim-next 候选扫描也会使用 `SKIP LOCKED`" in architecture
    assert "claim_order_policy.profile=cassandra-rocksdb-inspired-frontier-ready-queue-claim-order-v1" in architecture
    assert "claim_locking_evidence.profile=postgres-skip-locked-ready-queue-claim-locking-v1" in architecture
    assert "locked_candidate_claim" in architecture
    assert old_delegate_limit not in architecture
    assert old_delegate_text not in architecture
    assert "当前 path-level `not_skip_locked`" not in architecture
    assert "worker-bound run-next 不会回退到 runtime projection fallback" in architecture
    assert "require_ready_queue_worker_lease" in architecture
    assert "ready queue worker lease policy" in architecture
    assert "默认运行时仍兼容未提交 worker evidence 的 claim" in architecture
    assert "WEBARCHIVER_FRONTIER_RUN_NEXT_ALLOW_RUNTIME_PROJECTION_FALLBACK=true" in architecture
    assert "FrontierRunner(allow_runtime_projection_fallback=False)" in architecture
    assert "FrontierRunner(allow_runtime_projection_fallback=True)" in architecture
    assert "_run_next_from_projection_fallback()" in architecture
    assert "默认 `run_next()` 已关闭 runtime projection fallback" in architecture
    assert "legacy fallback opt-in" in architecture
    assert "不是常驻 worker daemon、队列迁移完成标志或 exactly-once claim runtime" in architecture
    assert "frontier_result_commits" in architecture
    assert "uq_frontier_result_commits_commit_key" in architecture
    assert "frontier_attempt_cold_export_manifests" in architecture
    assert "POST /api/frontier/attempts/cold-export-manifests" in architecture
    assert "POST /api/frontier/attempts/cold-export-artifacts" in architecture
    assert "POST /api/frontier/attempts/full-fidelity-cold-export-artifacts" in architecture
    assert "frontier-attempt-cold-export-manifest-record-v1" in architecture
    assert "frontier-attempt-cold-export-artifact-write-v1" in architecture
    assert "frontier-attempt-full-fidelity-cold-export-artifact-write-v1" in architecture
    assert "GET /api/frontier/attempts/full-fidelity-cold-restore-verification-profile" in architecture
    assert "frontier-attempt-full-fidelity-cold-restore-verification-profile-v1" in architecture
    assert "POST /api/frontier/attempts/full-fidelity-restores" in architecture
    assert "frontier-attempt-full-fidelity-restore-execution-batch-v1" in architecture
    assert "hot_rows_restored" in architecture
    assert "hot_restore_blocked" in architecture
    assert "GET /api/frontier/attempts/cold-export-artifact-fixity-profile" in architecture
    assert "frontier-attempt-cold-export-artifact-fixity-profile-v1" in architecture
    assert "POST /api/frontier/attempts/cold-export-artifact-fixity-records" in architecture
    assert "frontier-attempt-cold-export-artifact-fixity-record-batch-v1" in architecture
    assert "GET /api/frontier/attempts/hot-row-delete-candidate-profile" in architecture
    assert "frontier-attempt-hot-row-delete-candidate-profile-v1" in architecture
    assert "POST /api/frontier/attempts/hot-row-delete-candidate-records" in architecture
    assert "frontier-attempt-hot-row-delete-candidate-record-batch-v1" in architecture
    assert "POST /api/frontier/attempts/hot-row-deletes" in architecture
    assert "frontier-attempt-hot-row-delete-execution-batch-v1" in architecture
    assert "GET /api/frontier/attempts/cold-restore-verification-profile" in architecture
    assert "frontier-attempt-cold-restore-verification-profile-v1" in architecture
    assert "内部 ledger 保存完整 `storage_key`" in architecture
    assert "不返回 raw storage key" in architecture
    assert "WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_ARTIFACT_INTERVAL_SECONDS" in architecture
    assert "background_maintenance.frontier_attempt_cold_export_artifact" in architecture
    assert "background-maintenance:frontier-attempt-cold-export-artifact" in architecture
    assert "compact_jsonl_gzip_cold_export_artifact" in architecture
    assert "bounded_frontier_attempt_cold_export_artifact_fixity" in architecture
    assert "bounded_frontier_attempt_cold_export_artifact_fixity_record" in architecture
    assert "bounded_frontier_attempt_hot_row_delete_candidate_profile" in architecture
    assert "metadata_only_hot_row_delete_dry_run" in architecture
    assert "bounded_frontier_attempt_hot_row_delete_candidate_record" in architecture
    assert "metadata_only_hot_row_delete_candidate_evidence" in architecture
    assert "bounded_frontier_attempt_hot_row_delete_execution" in architecture
    assert "candidate_evidence_rechecked" in architecture
    assert "bounded_frontier_attempt_cold_restore_verification_profile" in architecture
    assert "compact_jsonl_gzip_restore_verification" in architecture
    assert "bounded_frontier_attempt_full_fidelity_restore_executor" in architecture
    assert "not_point_in_time_database_restore" in architecture
    assert "not_hot_row_delete" in architecture
    assert "frontier-result-commit-ledger-entry-v1" in architecture
    assert "ledger_status=already_recorded" in architecture
    assert "INSERT ... ON CONFLICT DO NOTHING RETURNING id" in architecture
    assert "not_atomic_database_upsert" in architecture
    assert "非 PostgreSQL / mock fallback" in architecture
    assert "not_frontier_result_commit_ledger_write" in architecture
    assert "not_unique_database_constraint" not in architecture
    assert "ready queue claim 尚未强制绑定 worker lease" not in architecture
    assert "GET /api/frontier/worker-rebalance-plan" in architecture
    assert "rendezvous-ubicrawler-inspired-frontier-worker-rebalance-plan-v1" in architecture
    assert "moved_host_sample_limit" in architecture
    assert "moved_host_sample_count" in architecture
    assert "moved_host_samples_truncated" in architecture
    assert "sample_coverage.truncated" in architecture
    assert "mercator-inspired-host-locality-url-key-v1" in architecture
    assert "frontier_locality_key" in architecture
    assert "not_url_seen_store" in architecture
    assert "redisbloom-rocksdb-inspired-url-seen-filter-plan-v1" in architecture
    assert "redisbloom-rocksdb-inspired-url-seen-filter-key-v1" in architecture
    assert "redisbloom-rocksdb-inspired-url-seen-observation-profile-v1" in architecture
    assert "frontier_url_seen_filter_plan" in architecture
    assert "frontier_url_seen_filter_key" in architecture
    assert "GET /api/frontier/seen-filter-plan" in architecture
    assert "GET /api/frontier/seen-filter-key" in architecture
    assert "GET /api/frontier/seen-filter-observation-profile" in architecture
    assert "canonical_duplicate_url_count" in architecture
    assert "false_positive_budget" in architecture
    assert "top_duplicate_cluster_limit" in architecture
    assert "top_duplicate_cluster_count" in architecture
    assert "top_duplicate_cluster_truncated" in architecture
    assert "刚好等于 limit 时误报截断" in architecture
    assert "false_positive_rate" in architecture
    assert "bits_per_key" in architecture
    assert "not_runtime_membership_check" in architecture
    assert "false_positive_possible" in architecture
    assert "frontier_hot_queue_storage_plan" in architecture
    assert "GET /api/frontier/hot-queue-storage-plan" in architecture
    assert "cassandra-rocksdb-inspired-frontier-hot-queue-storage-plan-v1" in architecture
    assert "frontier_ready_row_key" in architecture
    assert "GET /api/frontier/page?include_ready_key=true" in architecture
    assert "cassandra-rocksdb-inspired-frontier-ready-row-key-v1" in architecture
    assert "compact_hot_queue_plus_append_only_attempt_log" in architecture
    assert "compact_hot_queue_ready_row" in architecture
    assert "ready_row_key" in architecture
    assert "not_new_durable_queue" in architecture
    assert "not_runtime_storage_engine" in architecture
    assert "not_attempt_retention_policy" in architecture
    assert "frontier_attempt_retention_plan" in architecture
    assert "GET /api/frontier/attempt-retention-plan" in architecture
    assert "parquet-iceberg-inspired-frontier-attempt-retention-plan-v1" in architecture
    assert "hot_attempt_rows_plus_columnar_cold_exports" in architecture
    assert "not_runtime_export_job" in architecture
    assert "scylladb-cassandra-inspired-hot-attempt-compaction-policy-v1" in architecture
    assert "time_window_compaction_with_ttl" in architecture
    assert "not_runtime_compaction_policy" in architecture
    assert "timescaledb-inspired-frontier-attempt-hot-store-plan-v1" in architecture
    assert "timescaledb-inspired-frontier-attempt-continuous-aggregate-plan-v1" in architecture
    assert "hypertable_with_compressed_chunks" in architecture
    assert "host_attempt_hourly_v1" in architecture
    assert "topic_label_daily_v1" in architecture
    assert "scorer_version_daily_kpi_v1" in architecture
    assert "not_timescaledb_extension_install" in architecture
    assert "not_hypertable_migration" in architecture
    assert "not_continuous_aggregate_creation" in architecture
    assert "not_lossless_raw_audit_store" in architecture
    assert "frontier_state_log_compaction_plan" in architecture
    assert "GET /api/frontier/state-log-compaction-plan" in architecture
    assert "kafka-inspired-frontier-state-log-compaction-plan-v1" in architecture
    assert "keyed_compacted_latest_frontier_state_plus_uncompacted_update_head" in architecture
    assert "not_runtime_log" in architecture
    assert "frontier_ready_bucket_scan_plan" in architecture
    assert "GET /api/frontier/ready-bucket-scan-plan" in architecture
    assert "bigtable-cassandra-inspired-frontier-ready-bucket-scan-plan-v1" in architecture
    assert "estimated_pages_per_ready_bucket_per_shard" in architecture
    assert "not_hotspot_detector" in architecture
    assert "frontier_host_priority_bucket_plan" in architecture
    assert "GET /api/frontier/host-priority-bucket-plan" in architecture
    assert "compact_host_topic_priority_bucket_index" in architecture
    assert "host_topic_priority_bucket_then_ready_row_lookup" in architecture
    assert "raw_page_text_not_returned" in architecture
    assert "bounded diagnostic batch" in architecture
    assert "decision_json.candidate_snapshot" in architecture
    assert "candidate_snapshot_replay" in architecture
    assert "total_decisions" in architecture
    assert "replay_coverage_rate" in architecture
    assert "skipped_decision_rate" in architecture
    assert "baseline_selected_url_change_rate" in architecture
    assert "candidate_selected_url_change_rate" in architecture
    assert "changed_decision_rate" in architecture
    assert "unchanged_decision_rate" in architecture
    assert "mean_top_score_delta" in architecture
    assert "去除首尾空白" in architecture
    assert "canonical key 比较" in architecture
    assert "strategy.runtime_resolution" in architecture
    assert "invalid_active_descriptor" in architecture
    assert "bounded snapshot comparison" in architecture
    assert "skipped_reasons" in architecture
    assert "missing_selected_url" in architecture
    assert "非空白 live selected URL" in architecture
    assert "non_fetchable_selected_url" in architecture
    assert "live selected URL 不是带 host 的绝对 HTTP(S) URL" in architecture
    assert "malformed HTTP(S) URL" in architecture
    assert "非法端口" in architecture
    assert "malformed_candidate_snapshot_items" in architecture
    assert "no_selectable_candidate_snapshot_items" in architecture
    assert "绝对 HTTP(S) URL" in architecture
    assert "snapshot item status" in architecture
    assert "去除首尾空白并小写化" in architecture
    assert "`queued` / `retry` / `revisit`" in architecture
    assert "空白 `suppression_hint`" in architecture
    assert "布尔值 `suppression_hint=false`" in architecture
    assert '`suppression_hint="false"`' in architecture
    assert "数值 `suppression_hint=0`" in architecture
    assert '`suppression_hint="0"`' in architecture
    assert "视为缺失" in architecture
    assert "非空 `next_eligible_at`" in architecture
    assert "布尔值 `next_eligible_at=false`" in architecture
    assert '`next_eligible_at="false"`' in architecture
    assert "数值 `next_eligible_at=0`" in architecture
    assert '`next_eligible_at="0"`' in architecture
    assert "暂未释放" in architecture
    assert "按 `ranking_factors` 顺序逐项比较" in architecture
    assert "live projection ordering" in architecture
    assert "布尔值 `should_render=true`" in architecture
    assert "非布尔 `should_render`" in architecture
    assert "`eligible_by_domain=false`" in architecture
    assert '`eligible_by_domain="false"`' in architecture
    assert "数值 `eligible_by_domain=0`" in architecture
    assert '`eligible_by_domain="0"`' in architecture
    assert "正整数 `frontier_id`" in architecture
    assert "正整数 `url_id`" in architecture
    assert "浮点 ID（包括 `1.0`）" in architecture
    assert "布尔值数值因子" in architecture
    assert "无效数值" in architecture
    assert "非整数浮点数值因子" in architecture
    assert "truncated_snapshots" in architecture
    assert "truncated_snapshot_rate" in architecture
    assert '`candidate_snapshot.truncated="true"`' in architecture
    assert "即使同一 audit 因其他原因 skipped" in architecture
    assert "candidate_snapshot_replay_truncated" in architecture
    assert "candidate_snapshot_replay_incomplete" in architecture
    assert "candidate_snapshot_replay_baseline_mismatch" in architecture
    assert "candidate_snapshot_replay_unsupported_baseline" in architecture
    assert "unsupported_baseline_strategy_version" in architecture
    assert "supported_baseline_strategy_version" in architecture
    assert "comparison_mode_not_shadow_replay" in architecture
    assert "candidate_snapshot_replay_comparison_mode_not_shadow_replay" in architecture
    assert "full candidate-set replay" in architecture
    assert "truncated" in architecture


def test_architecture_docs_describe_wacz_embedded_replay_adapter() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")

    assert "replayweb-page-service-worker-adapter" in architecture
    assert "webarchiver-built-in-stream-warc-writer" in architecture
    assert "writer.warcinfo_record" in architecture
    assert "writer.http_message_blocks" in architecture
    assert "writer.archive_proxy_capture" in architecture
    assert "writer.extension_headers" in architecture
    assert "`warcinfo_record`、`http_message_blocks`、`archive_proxy_capture` 和 `extension_headers`" in decisions
    assert "warcinfo_record" in quickstart
    assert "http_message_blocks" in quickstart
    assert "archive_proxy_capture" in quickstart
    assert "extension_headers" in quickstart
    assert "warcprox_not_configured" in architecture
    assert "captures_browser_network = false" in architecture
    assert "warcprox_not_configured" in decisions
    assert "captures_browser_network=false" in quickstart
    assert "WARC-Type: warcinfo" in architecture
    assert "WARC-Warcinfo-ID" in architecture
    assert "WARC-Payload-Digest" in architecture
    assert "`WARC-Warcinfo-ID` 指回该 `warcinfo` record" in decisions
    assert "WARC-Payload-Digest" in decisions
    assert "`WARC-Warcinfo-ID` 指回该 `warcinfo` record" in quickstart
    assert "WARC-Payload-Digest" in quickstart
    assert "application/warc-fields" in decisions
    assert "stream 以 `WARC-Type: warcinfo` 开头" in quickstart
    assert "application/http; msgtype=request" in architecture
    assert "application/http; msgtype=response" in architecture
    assert "WebArchiver-Replay-QA-Version" in architecture
    assert "WebArchiver-Replay-QA-Status" in architecture
    assert "WebArchiver-Replay-QA-Failures" in architecture
    assert "WebArchiver-Dependency-QA-Status" in architecture
    assert "WebArchiver-Dependency-QA-Checked" in architecture
    assert "WebArchiver-Dependency-QA-Archived" in architecture
    assert "WebArchiver-Dependency-QA-Missing" in architecture
    assert "`POST` 请求行、`Host`、`Content-Length`" in decisions
    assert "WebArchiver-Replay-QA-Version" in decisions
    assert "WebArchiver-Replay-QA-Status" in decisions
    assert "WebArchiver-Replay-QA-Failures" in decisions
    assert "WebArchiver-Dependency-QA-Status" in decisions
    assert "WebArchiver-Dependency-QA-Checked" in decisions
    assert "WebArchiver-Dependency-QA-Archived" in decisions
    assert "WebArchiver-Dependency-QA-Missing" in decisions
    assert "request record 使用 `application/http; msgtype=request` block" in quickstart
    assert "WebArchiver-Replay-QA-Version" in quickstart
    assert "WebArchiver-Replay-QA-Status" in quickstart
    assert "WebArchiver-Replay-QA-Failures" in quickstart
    assert "WebArchiver-Dependency-QA-Status" in quickstart
    assert "WebArchiver-Dependency-QA-Checked" in quickstart
    assert "WebArchiver-Dependency-QA-Archived" in quickstart
    assert "WebArchiver-Dependency-QA-Missing" in quickstart
    assert "`HTTP/1.1` 状态行" in decisions
    assert "response record 使用 `application/http; msgtype=response` block" in quickstart
    assert "replay_interpretation.dependency_indexes" in architecture
    assert "WACZ compatibility descriptor" in decisions
    assert "component_descriptors" in architecture
    assert "OutbackCDX" in architecture
    assert "minimal-cdxj-descriptor" in architecture
    assert "indexes/index.cdxj" in architecture
    assert "source_artifact_storage_path" in architecture
    assert "archive/capture-get-7.warc" in architecture
    assert "response 或 revisit WARC record `offset`" in architecture
    assert "WARC record 的 byte length" in architecture
    assert "普通 export-package descriptor 不伪造尚未生成的 byte locator" in architecture
    assert "CDXJ `digest` 会复用对应 WARC record 的 `WARC-Payload-Digest`" in architecture
    assert "普通 export-package descriptor 不改写 digest" in architecture
    assert "优先 `finished_at`，缺失时回退到 `started_at`" in architecture
    assert "minimal-wacz-pages-jsonl-descriptor" in architecture
    assert "pages/pages.jsonl" in architecture
    assert "search.readable_text_extraction" in architecture
    assert "derived_metadata.document_title" in architecture
    assert "derived_metadata.leading_heading" in architecture
    assert "pages_jsonl_not_generated" in architecture
    assert "minimal-wacz-datapackage-descriptor" in architecture
    assert "wacz_version = \"1.1.1\"" in architecture
    assert "WACZ contextual metadata" in architecture
    assert "`mainPageUrl`" in architecture
    assert "minimal-wacz-datapackage-digest-descriptor" in architecture
    assert "package_endpoint_ready" in architecture
    assert "portable_formats.wacz.component_descriptors" in quickstart
    assert "minimal-cdxj-descriptor" in quickstart
    assert "indexes/index.cdxj" in quickstart
    assert "source_artifact_storage_path" in quickstart
    assert "response 或 revisit WARC record `offset`" in quickstart
    assert "WARC record 的 byte length" in quickstart
    assert "普通 export-package descriptor 不伪造尚未生成的 byte locator" in quickstart
    assert "CDXJ `digest` 会复用对应 WARC record 的 `WARC-Payload-Digest`" in quickstart
    assert "普通 export-package descriptor 不改写 digest" in quickstart
    assert "优先 `finished_at`，缺失时回退到 `started_at`" in quickstart
    assert "minimal-wacz-pages-jsonl-descriptor" in quickstart
    assert "pages/pages.jsonl" in quickstart
    assert "search.readable_text_extraction" in quickstart
    assert "derived_metadata.document_title" in quickstart
    assert "derived_metadata.leading_heading" in quickstart
    assert "derived_metadata.language" in quickstart
    assert "facets.language" in quickstart
    assert "facets_metadata.source=result_side_bounded_items" in quickstart
    assert "aggregation_scope=returned_items" in quickstart
    assert "search_plan.profile=webarchiver-search-query-filter-plan-v1" in quickstart
    assert "field_weights_plus_topic_bonus" in quickstart
    assert "GET /api/search/index-capacity-plan" in quickstart
    assert "lucene-tantivy-inspired-search-inverted-index-plan-v1" in quickstart
    assert "GET /api/search/segment-merge-plan" in quickstart
    assert "lucene-tantivy-inspired-search-segment-merge-plan-v1" in quickstart
    assert "GET /api/search/query-fanout-plan" in quickstart
    assert "lucene-tantivy-inspired-search-query-fanout-plan-v1" in quickstart
    assert "scatter/gather shard top-k merge" in quickstart
    assert "GET /api/search/routing-partition-plan" in quickstart
    assert "vespa-opensearch-inspired-search-routing-partition-plan-v1" in quickstart
    assert "metadata_only_partition_pruning" in quickstart
    assert "not_cluster_routing_table" in quickstart
    assert "not_distributed_query_executor" in quickstart
    assert "not_payload_fetch_plan" in quickstart
    assert "immutable_segments_with_background_merges" in quickstart
    assert "not_tantivy_index_writer" in quickstart
    assert "not_merge_scheduler" in quickstart
    assert "not_runtime_search_backend" in quickstart
    assert "not_lucene_index_writer" in quickstart
    assert "not_index_side_aggregation" in quickstart
    assert "GET /api/search?language=en-US" in quickstart
    assert "fallback 扫描因没有语言证据不会匹配该过滤器" in quickstart
    assert "facets.readability_status" in quickstart
    assert "GET /api/search?readability_status=probably_readable" in quickstart
    assert "GET /api/search?max_template_noise_ratio=0.25" in quickstart
    assert "GET /api/search?min_readability_score=100" in quickstart
    assert "fallback 扫描因没有可读性证据不会匹配这些过滤器" in quickstart
    assert "minimal-wacz-datapackage-descriptor" in quickstart
    assert "wacz_version = \"1.1.1\"" in quickstart
    assert "WACZ contextual metadata" in quickstart
    assert "`mainPageUrl`" in quickstart
    assert "minimal-wacz-datapackage-digest-descriptor" in quickstart
    assert "GET /api/captures/{capture_kind}/{capture_id}/export.wacz" in quickstart
    assert "package_endpoint_ready" in quickstart
    assert "GET /api/captures/{capture_kind}/{capture_id}/dependency-index" in decisions
    assert "GET /api/captures/{capture_kind}/{capture_id}/dependency-index" in quickstart
    assert "没有独立 dependency-index endpoint" not in decisions


def test_docs_describe_capture_payload_dedupe_plan() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    research_index = _read("docs/external-project-research/README.md")
    warc_revisit = _read("docs/external-project-research/warc-revisit-records/README.md")
    zstd_dictionary = _read("docs/external-project-research/zstandard-dictionary/README.md")

    for document in (architecture, quickstart):
        assert "GET /api/captures/payload-dedupe-plan" in document
        assert "GET /api/captures/warc-revisit-savings-plan" in document
        assert "GET /api/captures/payload-fixity-sample-plan" in document
        assert "GET /api/captures/payload-fixity-sample-profile" in document
        assert "GET /api/captures/payload-fixity-verifier-profile" in document
        assert "GET /api/captures/pending-response-body-storage-plan" in document
        assert "GET /api/captures/zstd-dictionary-training-plan" in document
        assert "GET /api/captures/payload-digest-index-key" in document
        assert "GET /api/captures/payload-digest-index-observation-profile" in document
        assert "GET /api/captures/content-seen-observation-profile" in document
        assert "GET /api/captures/http-validator-coverage-profile" in document
        assert "GET /api/captures/payload-reuse-observation-profile" in document
        assert "GET /api/captures/{capture_kind}/{capture_id}/revisit-candidate-profile" in document
        assert "warc-revisit-content-addressed-payload-dedupe-plan-v1" in document
        assert "warcio-warc-revisit-storage-savings-plan-v1" in document
        assert "bagit-warcio-inspired-payload-fixity-sample-plan-v1" in document
        assert "bagit-warcio-inspired-payload-fixity-sample-profile-v1" in document
        assert "bagit-warcio-inspired-payload-fixity-verifier-profile-v1" in document
        assert "artifact_storage_fixity_work_items" in document
        assert "artifact-storage-payload-fixity-work-queue-enqueue-v1" in document
        assert "artifact-storage-payload-fixity-work-item-claim-next-v1" in document
        assert "artifact-storage-payload-fixity-work-item-heartbeat-v1" in document
        assert "artifact-storage-payload-fixity-work-item-claim-renewal-v1" in document
        assert "artifact-storage-payload-fixity-work-item-completion-v1" in document
        assert "artifact-storage-payload-fixity-work-item-liveness-profile-v1" in document
        assert "artifact-storage-payload-fixity-work-item-heartbeat" in document
        assert "artifact-storage-payload-fixity-work-item-liveness-profile" in document
        assert "heartbeat_artifact_storage_payload_fixity_work_item()" in document
        assert "artifact_storage_payload_fixity_work_item_liveness_profile()" in document
        assert "artifact-storage-payload-fixity-work-item-renew" in document
        assert "renew_artifact_storage_payload_fixity_work_item_claim()" in document
        assert "claim_token_hash_only_verified" in document
        assert "compact_progress_only" in document
        assert "metadata_only_liveness_profile" in document
        assert "bounded_claimed_work_item_scan" in document
        assert "not_background_heartbeat_loop" in document
        assert "not_worker_process_probe" in document
        assert "artifact-storage-payload-fixity-work-item-verifier-daemon" in document
        assert "artifact-storage-payload-fixity-work-item-verifier-daemon-run-v1" in document
        assert "verify_next_artifact_storage_payload_fixity_work_item()" in document
        assert "single_work_item_queue_consumer" in document
        assert "inline_claim_heartbeat_only" in document
        assert "heartbeat_write_count_total" in document
        assert "artifact-storage-payload-fixity-work-item-reclaim-daemon" in document
        assert "artifact-storage-payload-fixity-work-item-reclaim-daemon-run-v1" in document
        assert "reclaim_expired_artifact_storage_payload_fixity_work_items()" in document
        assert "bounded_expired_claim_reclaim" in document
        assert "artifact_storage_fixity_results" in document
        assert "artifact-storage-payload-fixity-result-ledger-write-v1" in document
        assert "net_payload_pebibytes_saved" in document
        assert "export_recomputes_WARC-Payload-Digest_before_revisit_record" in document
        assert "estimated_daily_fixity_object_count" in document
        assert "not_runtime_fixity_verifier" in document
        assert "enqueued_work_item_count_total" in document
        assert "durable_work_queue_enqueue_only" in document
        assert "bounded_payload_byte_verification" in document
        assert "verification_status_counts" in document
        assert "payload_bytes_read" in document
        assert "result_ledger_write_count_total" in document
        assert "record_artifact_storage_payload_fixity_result_ledger()" in document
        assert "pending-network-response-compressed-body-storage-plan-v1" in document
        assert "zstd-dictionary-training-capacity-plan-v1" in document
        assert "zstd_external_body_object_plus_segment_dictionary_registry" in document
        assert "not_dictionary_trainer" in document
        assert "warc-revisit-payload-digest-index-key-v1" in document
        assert "warc-revisit-payload-digest-index-observation-profile-v1" in document
        assert "mercator-warc-revisit-inspired-content-seen-observation-profile-v1" in document
        assert "norconex-nutch-inspired-capture-http-validator-coverage-profile-v1" in document
        assert "warc-revisit-payload-reuse-observation-profile-v1" in document
        assert "bounded_payload_digest_index_sample_only" in document
        assert "content_seen_observation_only" in document
        assert "not_runtime_content_seen_store" in document
        assert "not_conditional_fetch_runtime" in document
        assert "raw_header_values_not_returned" in document
        assert "payload_byte_compare_required_before_runtime_deduplication" in document
        assert "top_duplicate_payload_truncated" in document
        assert "warc-revisit-candidate-profile-v1" in document
        assert "payload_digest_index_plus_warc_revisit_records" in document
        assert "not_runtime_deduplication_store" in document
        assert "not_payload_byte_compare" in document
        assert "not_warc_writer" in document
        assert "artifact_paths_not_returned" in document
        assert "export-layer" in document
        assert "WARC-Truncated: length" in document

    for document in (architecture, quickstart):
        assert "metadata_row_plus_compressed_external_body_object" in document
        assert "external_brotli_zstd_gzip_body_object_runtime" in document
        assert "gzip_fallback_when_optional_codecs_unavailable" in document
        assert "inline_gzip_envelope_backward_compatible" in document
        assert "external_body_metadata_columns_prepared" in document
        assert "not_external_body_object_store" not in document
        assert "not_pending_response_schema_migration" not in document
        assert "zstd_brotli_not_runtime_codecs" not in document

    assert "GET /api/captures/zstd-dictionary-training-plan" in schema
    assert "capture_zstd_dictionary_training_plan()" in schema
    assert "capture_http_validator_coverage_profile()" in schema
    assert "dictionary_artifacts.artifact_key_shape=zstd-dictionaries" in schema
    assert "payload_bytes_not_read" in schema
    assert "zstandard-dictionary/" in research_index
    assert "GET /api/captures/http-validator-coverage-profile" in research_index
    assert "GET /api/captures/zstd-dictionary-training-plan" in research_index
    assert "capture_zstd_dictionary_training_plan()" in zstd_dictionary
    assert "zstd-dictionary-training-capacity-plan-v1" in zstd_dictionary
    assert "not_runtime_compressor" in zstd_dictionary
    assert "not_payload_recompression_job" in zstd_dictionary
    assert "warc-revisit-records/" in research_index
    assert "WARC-Refers-To-Target-URI" in warc_revisit
    assert "WARC-Refers-To-Date" in warc_revisit
    assert "capacity diagnostic" in warc_revisit
    assert "diagnostic_index_key_only" in warc_revisit
    assert "capture_payload_reuse_observation_profile()" in warc_revisit
    assert "capture_payload_digest_index_observation_profile()" in warc_revisit
    assert "capture_content_seen_observation_profile()" in warc_revisit
    assert "warc-revisit-payload-reuse-observation-profile-v1" in warc_revisit
    assert "warc-revisit-payload-digest-index-observation-profile-v1" in warc_revisit
    assert "mercator-warc-revisit-inspired-content-seen-observation-profile-v1" in warc_revisit
    assert "top_duplicate_payload_truncated" in warc_revisit
    assert "test_capture_payload_reuse_observation_profile_marks_top_duplicates_truncated" in warc_revisit
    assert "capture_revisit_candidate_profile()" in warc_revisit
    assert "raw_url_not_returned" in warc_revisit
    assert "export-layer revisit writer" in warc_revisit
    assert "WARC-Truncated: length" in warc_revisit
    assert "capture_payload_fixity_sample_plan()" in decisions
    assert "artifact_storage_payload_fixity_sample_profile()" in decisions
    assert "test_capture_payload_fixity_sample_plan_sizes_bounded_payload_reads" in decisions
    assert "test_payload_fixity_sample_plan_route_returns_capacity_descriptor" in decisions
    assert "test_artifact_storage_payload_fixity_sample_profile_selects_bounded_metadata_only_rows" in decisions
    assert "test_payload_fixity_sample_profile_route_delegates_to_lifecycle_service" in decisions
    assert "capture_pending_response_body_storage_plan()" in decisions
    assert "test_capture_payload_digest_index_observation_profile_summarizes_index_metadata_only" in decisions
    assert "test_capture_content_seen_observation_profile_summarizes_digest_reuse_without_raw_urls" in decisions
    assert "test_capture_content_seen_observation_profile_rejects_invalid_limit" in decisions
    assert "test_content_seen_observation_profile_route_returns_compact_profile" in decisions
    assert "test_capture_http_validator_coverage_profile_summarizes_validators_without_raw_values" in decisions
    assert "test_http_validator_coverage_profile_route_returns_compact_profile" in decisions
    assert "Postgres WAL bytes avoided" in decisions
    assert "pending-network-response-compressed-body-envelope-v1" in decisions
    assert "pending-network-response-external-body-object-v1" in decisions
    assert "0040_add_pending_response_external_body_metadata" in decisions
    assert "test_replay_resource_decodes_compressed_parent_scoped_pending_network_response" in decisions
    assert "test_store_pending_network_response_writes_large_body_to_external_object" in decisions
    assert "test_store_pending_network_response_prefers_brotli_for_text_body_when_available" in decisions
    assert "test_store_pending_network_response_prefers_zstd_for_binary_body_when_available" in decisions
    assert "test_pending_network_response_body_decodes_brotli_and_zstd_external_objects" in decisions
    assert "test_pending_network_response_body_reads_external_object_and_verifies_digest" in decisions
    assert "test_pending_network_response_external_body_metadata_columns_and_indexes" in decisions
    assert "test_pending_response_body_storage_plan_estimates_wal_savings_for_compressed_external_body_store" in decisions
    assert "test_pending_response_body_storage_plan_route_returns_capacity_descriptor" in decisions
    assert "capture_zstd_dictionary_training_plan()" in decisions
    assert "test_capture_zstd_dictionary_training_plan_sizes_dictionary_registry_and_mapping_index" in decisions
    assert "test_zstd_dictionary_training_plan_route_returns_capacity_descriptor" in decisions
    assert "WACZ descriptor 尚未消费 dependency index" not in decisions
    assert "`missing_by_host` 和 `missing_by_source` 汇总" in decisions
    for document in (architecture, decisions, quickstart, warc_revisit):
        assert "not_warc_revisit_writer" not in document
        assert "还没有在 WARC writer 中发出实际 revisit record" not in document
        assert "无 WARC revisit writer" not in document
        assert "is_revisit_of_artifact_id" not in document


def test_docs_describe_artifact_storage_deletion_approval_http_surface() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")

    for document in (architecture, quickstart, schema):
        assert "POST /api/captures/artifact-storage-deletion-approval" in document
        assert "GET /api/captures/artifact-storage-deletion-approval-status" in document
        assert "content-addressed-artifact-deletion-approval-v1" in document
        assert "content-addressed-artifact-deletion-approval-status-v1" in document
        assert "artifact_storage_deletion_approvals" in document
        assert "不保存完整 candidate key" in document
        assert "不执行删除" in document
        assert "latest decision" in document
        assert "deletion_gate_open" in document

    assert "latest deletion plan decision is not approved" in decisions
    assert "test_cleanup_orphan_artifacts_rejects_plan_when_latest_decision_is_rejected" in decisions
    assert "artifact_storage_deletion_approval_status" in decisions
    assert "test_artifact_storage_deletion_approval_status_reports_latest_decision_without_candidate_keys" in decisions
    assert "storage-audit --approval-status" in decisions
    assert "test_parser_includes_storage_approval_status_mode" in decisions
    assert "test_main_storage_audit_approval_status_prints_latest_decision_and_closes_session" in decisions
    assert "storage-audit --approval-status" in quickstart
    assert "--approval-status-plan" in quickstart
    for document in (architecture, quickstart, schema):
        assert "orphan_key_limit" in document
        assert "orphan_key_count" in document
        assert "orphan_key_truncated" in document
    assert "test_audit_artifact_storage_reports_unreferenced_storage_keys" in decisions
    assert "test_audit_artifact_storage_applies_prefix_and_output_limit" in decisions
    assert "current_plan_digest_matches_latest" in schema
    assert "current_plan_digest_matches_latest" in decisions
    assert "current_plan_ready_for_delete_gate" in quickstart
    assert "current_plan_ready_for_delete_gate" in schema
    assert "current_plan_ready_for_delete_gate" in decisions
    assert "current_plan_id=artifact-delete-plan:abc123&current_plan_digest=sha256:..." in quickstart
    assert "current_plan_id and current_plan_digest must be provided together" in decisions
    assert "HTTP status endpoint 也支持 compact current-plan precheck" in schema
    assert "HTTP route 可成对接收 `current_plan_id` / `current_plan_digest`" in architecture
    assert "test_artifact_storage_deletion_approval_status_compares_current_plan_digest_without_candidate_keys" in decisions
    assert "test_artifact_storage_deletion_approval_status_marks_current_plan_not_ready_when_digest_differs" in decisions
    assert "test_main_storage_audit_approval_status_reads_current_plan_file" in decisions
    assert "test_artifact_storage_deletion_approval_status_route_forwards_current_plan_digest_precheck" in decisions
    assert "test_artifact_storage_deletion_approval_status_route_rejects_partial_current_plan_precheck" in decisions

    assert "artifact_storage_deletion_approval()" in decisions
    assert "approval metadata ledger" in decisions
    assert "PendingNetworkResponse.body_storage_path" in architecture
    assert "PendingNetworkResponse.body_storage_path" in schema
    assert "pending_response_reference_count" in architecture
    assert "pending_response_reference_count" in quickstart
    assert "pending_response_reference_count" in schema
    assert "active_reference_bytes" in architecture
    assert "distinct_referenced_storage_bytes" in quickstart
    assert "unknown_size_reference_count" in schema
    assert "top_referenced_key_truncated" in architecture
    assert "top_referenced_key_truncated" in quickstart
    assert "top_referenced_keys_bounded" in schema
    for document in (architecture, quickstart, schema):
        assert "GET /api/captures/artifact-storage-missing-reference-profile" in document
        assert "s3-inventory-ozone-inspired-artifact-missing-reference-profile-v1" in document
        assert "missing_reference_count" in document
        assert "missing_storage_key_count" in document
        assert "not_payload_fixity_verification" in document
        assert "artifact-storage-missing-reference-daemon" in document
        assert "artifact-storage-missing-reference-daemon-run-v1" in document
        assert "single_process_artifact_storage_missing_reference_daemon" in document
        assert "metadata_only_missing_reference_profile" in document
        assert "live_listing_required" in document
        assert "not_inventory_manifest_reader" in document
        assert "not_repair_executor" in document
        assert "not_delete_execution" in document
        assert "artifact-storage-inventory-manifest-profile" in document
        assert "artifact_storage_inventory_manifest_profile()" in document
        assert "s3-inventory-inspired-artifact-storage-inventory-manifest-profile-v1" in document
        assert "inventory_manifest_read" in document
        assert "live_storage_listing_read=false" in document
        assert "bounded_inventory_manifest_reader" in document
        assert "single_manifest_object_only" in document
        assert "jsonl_or_csv_manifest_only" in document
        assert "not_cross_manifest_consistent_snapshot" in document
        assert "artifact-storage-inventory-manifest-record" in document
        assert "record_artifact_storage_inventory_manifest_run()" in document
        assert "s3-inventory-inspired-artifact-storage-inventory-manifest-ledger-record-v1" in document
        assert "artifact_storage_inventory_manifest_runs" in document
        assert "inventory_manifest_ledger_write" in document
        assert "single_manifest_ledger_record" in document
        assert "cursor_persisted_for_manifest_sequence_only" in document
        assert "not_inventory_ledger_reconciler" in document
        assert "artifact-storage-inventory-manifest-ledger-reconciliation-profile" in document
        assert "artifact_storage_inventory_manifest_ledger_reconciliation_profile()" in document
        assert "s3-inventory-inspired-artifact-storage-inventory-manifest-ledger-reconciliation-profile-v1" in document
        assert "bounded_inventory_manifest_ledger_reconciliation_profile" in document
        assert "artifact-storage-missing-reference-repair" in document
        assert "repair_missing_artifact_storage_references()" in document
        assert "content-addressed-artifact-missing-reference-repair-executor-v1" in document
        assert "bounded_missing_reference_repair_executor" in document
        assert "repairs_only_from_existing_duplicate_payload_object" in document
        assert "source_payload_digest_verified_before_write" in document
        assert "pending_response_references_not_repaired" in document
        assert "not_general_restore_from_backup" in document
        assert "not_replica_quorum_repair" in document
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
    assert "docker compose profile `artifact-storage-missing-reference`" in architecture
    assert "artifact_storage_missing_reference_profile()" in schema
    assert "missing_reference_count_total" in architecture
    assert "missing_reference_count_total" in quickstart
    assert "missing_reference_count_total" in schema
    assert "artifact_storage_missing_reference_profile()" in decisions
    assert "storage-audit --missing-reference-profile" in decisions
    assert "test_artifact_storage_missing_reference_profile_finds_active_db_references_without_objects" in decisions
    assert "test_main_storage_audit_missing_reference_profile_prints_report_and_closes_session" in decisions
    for document in (architecture, quickstart, schema):
        assert "GET /api/captures/payload-fixity-verifier-profile" in document
        assert "bagit-warcio-inspired-payload-fixity-verifier-profile-v1" in document
        assert "artifact-storage-payload-fixity-verifier-daemon" in document
        assert "artifact-storage-payload-fixity-verifier-daemon-run-v1" in document
        assert "single_process_artifact_storage_payload_fixity_verifier_daemon" in document
        assert "bounded_payload_byte_verification" in document
        assert "payload_bytes_read" in document
        assert "result_ledger_write" in document
        assert "artifact_storage_fixity_work_items" in document
        assert "artifact_storage_fixity_results" in document
        assert "enqueued_work_item_count_total" in document
        assert "durable_work_queue_enqueue_only" in document
        assert "artifact-storage-payload-fixity-work-item-verifier-daemon" in document
        assert "artifact-storage-payload-fixity-work-item-verifier-daemon-run-v1" in document
        assert "verify_next_artifact_storage_payload_fixity_work_item()" in document
        assert "inline_claim_heartbeat_only" in document
        assert "heartbeat_write_count_total" in document
        assert "heartbeat_artifact_storage_payload_fixity_work_item()" in document
        assert "artifact-storage-payload-fixity-work-item-heartbeat-v1" in document
        assert "artifact_storage_payload_fixity_work_item_liveness_profile()" in document
        assert "artifact-storage-payload-fixity-work-item-liveness-profile-v1" in document
        assert "renew_artifact_storage_payload_fixity_work_item_claim()" in document
        assert "artifact-storage-payload-fixity-work-item-claim-renewal-v1" in document
        assert "claim_token_hash_only_verified" in document
        assert "compact_progress_only" in document
        assert "metadata_only_liveness_profile" in document
        assert "not_background_heartbeat_loop" in document
        assert "single_process_artifact_storage_payload_fixity_work_item_verifier_daemon" in document
        assert "single_work_item_queue_consumer" in document
        assert "claimed_work_item_count_total" in document
        assert "completed_work_item_count_total" in document
        assert "retried_work_item_count_total" in document
        assert "failed_work_item_count_total" in document
        assert "artifact-storage-payload-fixity-work-item-reclaim-daemon" in document
        assert "artifact-storage-payload-fixity-work-item-reclaim-daemon-run-v1" in document
        assert "reclaim_expired_artifact_storage_payload_fixity_work_items()" in document
        assert "single_process_artifact_storage_payload_fixity_work_item_reclaim_daemon" in document
        assert "bounded_expired_claim_reclaim" in document
        assert "reclaimed_work_item_count_total" in document
        assert "dead_lettered_work_item_count_total" in document
        assert "eligible_verification_count_total" in document
        assert "selected_verification_count_total" in document
        assert "payload_bytes_read_total" in document
        assert "result_ledger_write_count_total" in document
        assert "verification_status_counts" in document
        assert "not_payload_fixity_queue_consumer" in document
        assert "not_storage_inventory_reader" in document
        assert "not_repair_executor" in document
        assert "not_object_lock_verification" in document
        assert "not_delete_execution" in document
        assert "not_exactly_once_worker_runtime" in document
        assert "raw_urls_not_returned" in document
        assert "artifact_paths_not_returned" in document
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
    assert "docker compose profile `artifact-storage-payload-fixity-verifier`" in architecture
    assert "artifact_storage_payload_fixity_verifier_profile()" in schema
    assert "record_artifact_storage_payload_fixity_result_ledger()" in architecture
    assert "enqueue_artifact_storage_payload_fixity_work_items()" in architecture
    assert "claim_next_artifact_storage_payload_fixity_work_item()" in architecture
    assert "heartbeat_artifact_storage_payload_fixity_work_item()" in architecture
    assert "artifact_storage_payload_fixity_work_item_liveness_profile()" in architecture
    assert "complete_artifact_storage_payload_fixity_work_item()" in architecture
    assert "verify_next_artifact_storage_payload_fixity_work_item()" in architecture
    assert "reclaim_expired_artifact_storage_payload_fixity_work_items()" in architecture
    assert "artifact_storage_fixity_work_items" in schema
    assert "artifact_storage_fixity_results" in schema
    for document in (architecture, quickstart, schema):
        assert "artifact-storage-object-lock-readiness-daemon" in document
        assert "artifact-storage-object-lock-readiness-daemon-run-v1" in document
        assert "single_process_artifact_storage_object_lock_readiness_daemon" in document
        assert "metadata_only_retention_readiness_profile" in document
        assert "reference_coverage_counts_only" in document
        assert "readiness_status_counts" in document
        assert "backend_object_lock_status_counts" in document
        assert "not_object_lock_configuration" in document
        assert "not_object_lock_verification" in document
        assert "not_legal_hold_writer" in document
        assert "not_retention_policy_enforcement" in document
        assert "not_delete_execution" in document
        assert "not_storage_inventory_reader" in document
        assert "not_payload_fixity_verification" in document
        assert "not_exactly_once_worker_runtime" in document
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
    assert "docker compose profile `artifact-storage-object-lock-readiness`" in architecture
    assert "artifact_storage_object_lock_readiness_profile()" in schema
    for document in (architecture, quickstart, schema):
        assert "GET /api/captures/artifact-storage-wacz-fixity-inventory-plan" in document
        assert "bagit-wacz-inspired-fixity-inventory-plan-v1" in document
        assert "manifest-sha256.txt" in document
        assert "tagmanifest-sha256.txt" in document
        assert "not_multi_capture_wacz_builder" in document
        assert "not_fixity_verification_runtime" in document
        assert "not_storage_inventory_reader" in document
        assert "artifact_paths_not_returned" in document
        assert "raw_urls_not_returned" in document
    assert "artifact_storage_wacz_fixity_inventory_plan()" in decisions
    assert "test_artifact_storage_wacz_fixity_inventory_plan_sizes_bagit_manifests_without_payload_reads" in decisions
    assert "test_artifact_storage_wacz_fixity_inventory_plan_route_returns_capacity_plan" in decisions
    assert "content-addressed-artifact-deletion-plan-page-v1" in architecture
    assert "storage-audit --deletion-plan --page" in quickstart
    assert "artifact_storage_deletion_plan_page()" in schema
    assert "artifact-storage-deletion-plan-page-daemon" in architecture
    assert "artifact-storage-deletion-plan-page-daemon" in quickstart
    assert "artifact-storage-deletion-plan-page-daemon" in schema
    assert "docker compose --profile artifact-storage-deletion-plan-page up --build app artifact-storage-deletion-plan-page" in quickstart
    assert (
        "python3 -m webarchiver.main artifact-storage-deletion-plan-page-daemon "
        "--worker-id deletion-plan-page-worker-a --prefix get-artifacts/ --max-ticks 1"
        in quickstart
    )
    assert "docker compose profile `artifact-storage-deletion-plan-page`" in architecture
    assert "artifact-storage-deletion-plan-page-daemon-run-v1" in architecture
    assert "artifact-storage-deletion-plan-page-daemon-run-v1" in quickstart
    assert "artifact-storage-deletion-plan-page-daemon-run-v1" in schema
    assert "candidate_delete_count_total" in architecture
    assert "candidate_delete_count_total" in quickstart
    assert "candidate_delete_count_total" in schema
    for document in (architecture, quickstart, schema):
        assert "single_process_artifact_storage_deletion_plan_page_daemon" in document
        assert "dry_run_page_plan_only" in document
        assert "page_scope_only" in document
        assert "cursor_not_persisted" in document
        assert "not_delete_execution" in document
        assert "not_deletion_approval_writer" in document
        assert "not_cross_page_consistent_snapshot" in document
        assert "not_storage_inventory_manifest_reader" in document
        assert "not_object_lock_verification" in document
        assert "not_exactly_once_worker_runtime" in document
    for document in (architecture, quickstart, schema):
        assert "candidate_delete_key_limit" in document
        assert "candidate_delete_key_count" in document
        assert "candidate_delete_key_truncated" in document
        assert "blocked_referenced_key_limit" in document
        assert "blocked_referenced_key_count" in document
        assert "blocked_referenced_key_truncated" in document
        assert "blocked_retention_key_limit" in document
        assert "blocked_retention_key_count" in document
        assert "blocked_retention_key_truncated" in document
        assert "deleted_key_limit" in document
        assert "deleted_key_count" in document
        assert "deleted_key_truncated" in document
    assert "test_artifact_storage_deletion_plan_marks_bounded_key_lists_truncated" in decisions
    assert "test_cleanup_orphan_artifacts_marks_bounded_delete_and_retention_lists_truncated" in decisions
    assert "cleanup_orphan_artifacts_for_deletion_plan_page()" in schema
    assert "storage-audit --delete --approved-plan-page" in quickstart
    assert "content-addressed-artifact-deletion-plan-page-delete-v1" in decisions
    assert "limit 来自 `page_limit`" in decisions
    assert "has_more=true" in quickstart
    assert "has_more` 只表示后续 page 是否存在" in schema
    assert "page plan 的 limit 来自 `page_limit`" in decisions
    assert "各 `*_key_truncated=false` 表示当前页列表完整" in decisions
    assert "test_artifact_storage_deletion_plan_page_marks_retention_key_list_page_scoped" in decisions
    assert "test_artifact_storage_deletion_plan_page_uses_paged_storage_and_candidate_reference_lookup" in decisions
    assert "test_cleanup_orphan_artifacts_for_deletion_plan_page_recomputes_page_and_deletes_only_matching_candidates" in decisions
    assert "test_artifact_storage_deletion_plan_blocks_pending_response_body_objects" in decisions
    assert "test_cleanup_orphan_artifacts_does_not_delete_pending_response_body_objects" in decisions
    assert "test_artifact_storage_reference_profile_counts_pending_response_body_references" in decisions
    assert "test_artifact_storage_reference_profile_marks_top_referenced_keys_truncated" in decisions
    for document in (architecture, quickstart, schema):
        assert "artifact-payload-contract-profile" in document
        assert "storage-audit --payload-contract-profile" in document
        assert "webarchiver-unified-payload-contract-profile-v1" in document
        assert "screenshot_artifacts_not_in_unified_writer_gate" in document
        assert "warc_wacz_exports_not_in_unified_writer_gate" in document
    assert "artifact_payload_contract_profile()" in decisions
    assert "test_main_storage_audit_payload_contract_profile_prints_report_and_closes_session" in decisions
    assert "metadata_only_payload_contract_profile" in decisions
    assert "not_unified_payload_writer_gate" in decisions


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


def test_docs_describe_ocfl_inspired_artifact_lifecycle_plan_boundaries() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    research_index = _read("docs/external-project-research/README.md")
    ocfl_research = _read("docs/external-project-research/ocfl/README.md")

    for document in (architecture, decisions, quickstart, schema):
        assert "GET /api/captures/artifact-storage-ocfl-lifecycle-plan" in document
        assert "ocfl-inspired-content-addressed-artifact-lifecycle-plan-v1" in document
        assert "artifact_storage_ocfl_lifecycle_plan()" in document
        assert "content_addressed_payload_objects_plus_sharded_ocfl_inventory_sidecars" in document
        assert "inventory.json.sha256" in document
        assert "sharded_inventory_segments_not_one_ocfl_object_per_payload" in document
        assert "avoid_per_payload_ocfl_object_at_billion_scale" in document
        assert "not_ocfl_runtime_writer" in document
        assert "not_ocfl_validator" in document
        assert "not_per_payload_ocfl_object_layout" in document
        assert "not_storage_inventory_reader" in document
        assert "not_delete_execution" in document
        assert "payload_bytes_not_read" in document
        assert "raw_urls_not_returned" in document
        assert "artifact_paths_not_returned" in document

    assert "storage-audit --ocfl-lifecycle-plan" in quickstart
    assert "ocfl/" in research_index
    assert "Oxford Common File Layout" in ocfl_research
    assert "inventory.json" in ocfl_research
    assert "inventory digest sidecar" in ocfl_research
    assert "storage root" in ocfl_research
    assert "not_per_payload_ocfl_object_layout" in ocfl_research
    assert "test_artifact_storage_ocfl_lifecycle_plan_sizes_sharded_inventory_sidecars_without_payload_reads" in decisions
    assert "test_artifact_storage_ocfl_lifecycle_plan_route_returns_capacity_plan" in decisions
    assert "test_main_storage_audit_ocfl_lifecycle_plan_prints_report_and_closes_session" in decisions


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
    assert "openai-responses-generated-ai-provider-billing-reconciliation-record-v1" in quickstart
    assert "generated_ai_provider_billing_reconciliations" in schema
    assert "generated_ai_budget_approvals" in schema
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
    assert "webarchiver-ai-provider-circuit-breaker-policy-v1" in quickstart
    assert "openai-responses-generated-ai-budget-approval-profile-v1" in quickstart
    assert "openai-responses-generated-ai-budget-approval-enforcement-v1" in quickstart
    assert "WEBARCHIVER_AI_BUDGET_APPROVAL_ENFORCEMENT_ENABLED" in quickstart
    assert "not_bottom_level_provider_sdk_gate" in schema
    assert "provider_stage" in schema


def test_docs_describe_generated_learning_export_capacity_plan_boundaries() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")

    shared_phrases = (
        "GET /api/generated-scripts/learning-export-capacity-plan",
        "label-studio-mlflow-delta-inspired-generated-learning-export-capacity-plan-v1",
        "compact_row_shape",
        "not_runtime_export_job",
        "not_training_job",
        "not_repair_job_creation",
        "not_crawler_execution",
        "raw_script_source_not_returned",
        "raw_prompts_not_returned",
        "raw_completions_not_returned",
    )
    for document in (architecture, decisions, quickstart, schema):
        for phrase in shared_phrases:
            assert phrase in document

    assert "not_model_registry" in architecture
    assert "not_model_registry" in quickstart
    assert "not_model_registry" in schema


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


def test_docs_describe_generated_learning_snapshot_manifest_plan_boundaries() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")

    shared_phrases = (
        "GET /api/generated-scripts/learning-snapshot-manifest-plan",
        "delta-openlineage-inspired-generated-learning-snapshot-manifest-plan-v1",
        "manifest_entry_shape",
        "snapshot_boundaries",
        "not_runtime_export_job",
        "not_snapshot_writer",
        "not_delta_table",
        "not_lineage_server",
        "not_training_job",
        "not_repair_job_creation",
        "not_crawler_execution",
        "raw_script_source_not_returned",
        "raw_prompts_not_returned",
        "raw_completions_not_returned",
    )
    for document in (architecture, decisions, quickstart, schema):
        for phrase in shared_phrases:
            assert phrase in document

    assert "estimated_manifest_entry_count" in quickstart
    assert "estimated_checkpoint_count" in quickstart
    assert "OpenLineage-style dataset facets without payloads" in decisions
    assert "Delta CDF-style append snapshot manifest only" in decisions
    assert "test_generated_crawler_learning_snapshot_manifest_plan_shapes_checkpoint_metadata" in decisions
    assert "test_generated_crawler_learning_snapshot_manifest_plan_route_delegates_inputs" in decisions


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


def test_docs_describe_generated_saved_field_coverage_plan_boundaries() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")

    shared_phrases = (
        "GET /api/generated-scripts/saved-field-coverage-plan",
        "singer-great-expectations-inspired-generated-saved-field-coverage-plan-v1",
        "compact_saved_field_presence_and_quality_evidence",
        "estimated_observed_field_evidence_count",
        "estimated_missing_field_evidence_count",
        "field_evidence_row_shape",
        "not_runtime_field_store",
        "not_training_job",
        "not_repair_job_creation",
        "not_crawler_execution",
        "raw_field_values_not_returned",
        "raw_script_source_not_returned",
        "raw_prompts_not_returned",
        "raw_completions_not_returned",
    )
    for document in (architecture, decisions, quickstart, schema):
        for phrase in shared_phrases:
            assert phrase in document

    assert "saved_information_summary_and_schema_validation_field_summary" in decisions
    assert "test_generated_crawler_saved_field_coverage_plan_sizes_compact_field_evidence" in decisions
    assert "test_generated_crawler_saved_field_coverage_plan_route_delegates_inputs" in decisions


def test_docs_describe_generated_content_near_duplicate_index_plan_boundaries() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    research_index = _read("docs/external-project-research/README.md")
    datasketch = _read("docs/external-project-research/datasketch/README.md")
    text_dedup = _read("docs/external-project-research/text-dedup/README.md")
    datatrove = _read("docs/external-project-research/datatrove/README.md")

    shared_phrases = (
        "GET /api/generated-scripts/content-near-duplicate-index-plan",
        "datasketch-text-dedup-inspired-generated-content-near-duplicate-index-plan-v1",
        "compact_minhash_lsh_saved_content_signature_index",
        "estimated_signature_row_count",
        "estimated_lsh_bucket_entry_count",
        "estimated_candidate_pair_count",
        "signature_row_shape",
        "lsh_bucket_entry_shape",
        "candidate_pair_row_shape",
        "saved_information_summary_useful_text_digest_and_readability_signal",
        "minhash_lsh_candidate_generation_before_manual_storage_policy_activation",
        "manual_strategy_descriptor_required_before_runtime_skip",
        "not_runtime_minhash_index",
        "not_runtime_lsh_query",
        "not_storage_skip_decision",
        "not_payload_delete_decision",
        "not_exact_content_hash",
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

    assert "datasketch/" in research_index
    assert "text-dedup/" in research_index
    assert "datatrove/" in research_index
    assert "datasketch MinHash LSH" in decisions
    assert "text-dedup MinHash+LSH" in decisions
    assert "DataTrove large-scale text deduplication" in decisions
    assert "datasketch_minhash_lsh" in decisions
    assert "text_dedup_minhash_lsh" in decisions
    assert "datatrove_large_scale_text_deduplication" in decisions
    assert "test_generated_crawler_content_near_duplicate_index_plan_sizes_compact_lsh_signature_index" in decisions
    assert "test_generated_crawler_content_near_duplicate_index_plan_route_delegates_inputs" in decisions
    assert "MinHash + LSH" in text_dedup
    assert "DataTrove" in datatrove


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


def test_docs_describe_generated_recurring_schedule_capacity_plan_boundaries() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")

    shared_phrases = (
        "GET /api/generated-scripts/recurring-schedule-capacity-plan",
        "dagster-temporal-inspired-generated-recurring-schedule-capacity-plan-v1",
        "site_topic_recurring_generated_crawler_runs",
        "estimated_daily_run_count",
        "estimated_daily_url_budget",
        "schedule_row_shape",
        "cronjob_control_plane.profile=kubernetes-cronjob-inspired-generated-schedule-control-plane-v1",
        "concurrency_policy",
        "starting_deadline_seconds",
        "successful_history_limit",
        "failed_history_limit",
        "time_zone",
        "retained history rows/bytes",
        "cronjob_control_plane_only",
        "not_schedule_daemon",
        "not_workflow_runtime",
        "not_run_launcher",
        "not_automation_request_creation",
        "not_crawler_execution",
        "raw_script_source_not_returned",
        "raw_prompts_not_returned",
        "raw_completions_not_returned",
    )
    for document in (architecture, decisions, quickstart, schema):
        for phrase in shared_phrases:
            assert phrase in document

    assert "test_generated_crawler_recurring_schedule_capacity_plan_sizes_site_topic_runs" in decisions
    assert "test_generated_crawler_recurring_schedule_capacity_plan_route_delegates_inputs" in decisions
    assert "kubernetes-cronjob/" in _read("docs/external-project-research/README.md")
    cronjob = _read("docs/external-project-research/kubernetes-cronjob/README.md")
    assert "Kubernetes CronJob" in cronjob
    assert ".spec.concurrencyPolicy" in cronjob
    assert ".spec.startingDeadlineSeconds" in cronjob
    assert ".spec.successfulJobsHistoryLimit" in cronjob
    assert ".spec.failedJobsHistoryLimit" in cronjob
    assert ".spec.timeZone" in cronjob
    assert "kubernetes-cronjob-inspired-generated-schedule-control-plane-v1" in cronjob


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


def test_docs_describe_wacz_multi_capture_package_index_plan() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    wacz = _read("docs/external-project-research/wacz/README.md")
    outbackcdx = _read("docs/external-project-research/outbackcdx/README.md")

    for document in (architecture, quickstart):
        assert "GET /api/captures/wacz-package-index-plan" in document
        assert "wacz-multi-capture-package-index-plan-v1" in document
        assert "multi_capture_wacz_archive_plus_cdxj_pages_datapackage" in document
        assert "captures_per_warc_file" in document
        assert "not_multi_capture_wacz_builder" in document
        assert "not_global_cdx_server" in document

    assert "capture_wacz_package_index_plan()" in decisions
    assert "GET /api/captures/wacz-package-index-plan" in decisions
    assert "wacz-multi-capture-package-index-plan-v1" in decisions
    assert "package-level multi-capture" in wacz
    assert "capture_wacz_package_index_plan()" in wacz
    assert "datapackage-digest.json" in wacz
    assert "package-level multi-capture CDXJ builder" in outbackcdx


def test_docs_describe_wacz_cdxj_shard_index_plan() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")

    for document in (architecture, decisions, quickstart, schema):
        assert "GET /api/captures/wacz-cdxj-shard-index-plan" in document
        assert "pywb-outbackcdx-inspired-wacz-cdxj-shard-index-plan-v1" in document
        assert "surt_urlkey_hash_prefix" in document
        assert "urlkey_plus_capture_timestamp_desc" in document
        assert "not_runtime_cdx_server" in document
        assert "not_outbackcdx_cluster" in document
        assert "not_wacz_builder" in document
        assert "not_warc_record_locator_source_of_truth" in document
        assert "raw_urls_not_returned" in document
        assert "payload_bytes_not_read" in document
        assert "artifact_paths_not_returned" in document

    assert "estimated_latest_pointer_count" in quickstart
    assert "estimated_cdxj_bytes_per_shard" in schema
    assert "test_capture_wacz_cdxj_shard_index_plan_sizes_replay_lookup_metadata" in decisions
    assert "test_wacz_cdxj_shard_index_plan_route_returns_capacity_descriptor" in decisions


def test_docs_describe_warc_segment_index_plan() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")

    for document in (architecture, decisions, quickstart, schema):
        assert "GET /api/captures/warc-segment-index-plan" in document
        assert "warcio-outbackcdx-inspired-warc-segment-index-plan-v1" in document
        assert "warc_segment_file_plus_record_locator_index" in document
        assert "warc_segment_id_hash_prefix" in document
        assert "cdxj_urlkey_timestamp_points_to_warc_segment_locator" in document
        assert "not_warc_writer" in document
        assert "not_runtime_cdx_server" in document
        assert "not_payload_byte_reader" in document
        assert "raw_urls_not_returned" in document
        assert "payload_bytes_not_returned" in document
        assert "artifact_paths_not_returned" in document

    assert "estimated_warc_segment_count" in quickstart
    assert "estimated_locator_index_bytes" in schema
    assert "test_capture_warc_segment_index_plan_sizes_record_locator_metadata" in decisions
    assert "test_warc_segment_index_plan_route_returns_capacity_descriptor" in decisions


def test_docs_describe_capture_preservation_replica_quorum_plan() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    research_index = _read("docs/external-project-research/README.md")
    lockss = _read("docs/external-project-research/lockss/README.md")

    for document in (architecture, decisions, quickstart, schema):
        assert "GET /api/captures/preservation-replica-quorum-plan" in document
        assert "lockss-inspired-payload-preservation-replica-quorum-plan-v1" in document
        assert "capture_preservation_replica_quorum_plan()" in document
        assert "quorum_replica_count" in document
        assert "quorum_margin_replicas" in document
        assert "daily_quorum_digest_reads" in document
        assert "estimated_daily_repair_candidate_count" in document
        assert "not_runtime_replicator" in document
        assert "not_runtime_quorum_protocol" in document
        assert "not_lockss_poll_daemon" in document
        assert "not_repair_execution" in document
        assert "raw_urls_not_returned" in document
        assert "payload_bytes_not_returned" in document
        assert "artifact_paths_not_returned" in document

    assert "lockss/" in research_index
    assert "LOCKSS" in lockss
    assert "Archival Unit" in lockss
    assert "audit and repair" in lockss
    assert "consensus thresholds" in lockss
    assert "not_runtime_quorum_protocol" in lockss
    assert "test_capture_preservation_replica_quorum_plan_sizes_quorum_audit_and_repair_queue" in decisions
    assert "test_preservation_replica_quorum_plan_route_returns_capacity_descriptor" in decisions


def test_docs_describe_capture_preservation_event_log_capacity_plan() -> None:
    architecture = _read("docs/architecture.md")
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    schema = _read("docs/schema.md")
    research_index = _read("docs/external-project-research/README.md")
    archivematica = _read("docs/external-project-research/archivematica/README.md")

    shared_phrases = (
        "GET /api/captures/preservation-event-log-capacity-plan",
        "premis-archivematica-inspired-preservation-event-log-capacity-plan-v1",
        "capture_preservation_event_log_capacity_plan()",
        "append_only_compact_preservation_event_ledger",
        "premis_object_event_agent_rights",
        "archivematica_premis_event_agent_metadata",
        "estimated_annual_event_count",
        "estimated_retained_event_count",
        "daily_event_window",
        "event_row_shape",
        "event_type_registry",
        "agent_registry",
        "event_day_plus_object_digest_prefix",
        "not_runtime_event_writer",
        "not_full_premis_store",
        "not_mets_writer",
        "not_format_registry",
        "not_rights_management_system",
        "not_payload_fixity_verifier",
        "not_repair_execution",
        "raw_urls_not_returned",
        "payload_bytes_not_returned",
        "artifact_paths_not_returned",
        "raw_event_detail_not_returned",
        "operator_identity_not_returned",
    )
    for document in (architecture, decisions, quickstart, schema, archivematica):
        for phrase in shared_phrases:
            assert phrase in document

    assert "archivematica/" in research_index
    assert "PREMIS preservation event/agent metadata" in research_index
    assert "Object / Event / Agent / Rights" in archivematica
    assert "test_capture_preservation_event_log_capacity_plan_sizes_premis_event_ledger" in decisions
    assert "test_preservation_event_log_capacity_plan_route_returns_capacity_descriptor" in decisions
    for document in (architecture, decisions, quickstart, schema):
        assert "POST /api/captures/preservation-event-log" in document
        assert "record_capture_preservation_event()" in document
        assert "premis-inspired-compact-preservation-event-log-write-v1" in document
        assert "preservation_event_log" in document
        assert "compact_preservation_event_writer" in document
        assert "raw_object_identifier_persisted=false" in document or "raw_object_identifier_persisted`" in document
    assert "test_record_capture_preservation_event_writes_compact_append_only_event_without_raw_identifiers" in decisions
    assert "test_preservation_event_log_table_columns_and_indexes" in decisions


def test_docs_describe_wacz_multi_capture_build_manifest_plan() -> None:
    decisions = _read("docs/2026-05-16-external-research-synthesis-and-decisions.md")
    quickstart = _read("docs/operator-quickstart.md")
    research_index = _read("docs/external-project-research/README.md")
    bagit = _read("docs/external-project-research/bagit/README.md")
    wacz = _read("docs/external-project-research/wacz/README.md")

    for document in (decisions, quickstart, wacz):
        assert "GET /api/captures/wacz-multi-capture-build-manifest-plan" in document
        assert "bagit-wacz-inspired-multi-capture-build-manifest-plan-v1" in document
        assert "capture_wacz_multi_capture_build_manifest_plan()" in document
        assert "max_warc_file_payload_bytes" in document
        assert "archive_part_profiles" in document
        assert "capture_count_or_estimated_payload_bytes" in document
        assert "estimated_payload_bytes_only" in document
        assert "manifest-sha256.txt" in document
        assert "tagmanifest-sha256.txt" in document
        assert "payload_bytes_not_read" in document
        assert "raw_urls_not_returned" in document
        assert "artifact_paths_not_returned" in document

    assert "bagit/" in research_index
    assert "RFC 8493" in bagit
    assert "manifest-sha256.txt" in bagit
    assert "tagmanifest-sha256.txt" in bagit
    assert "payload manifest" in bagit
    assert "tag manifest" in bagit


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
