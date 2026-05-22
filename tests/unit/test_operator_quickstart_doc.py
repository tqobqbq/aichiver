from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_operator_quickstart_doc_exists() -> None:
    assert (ROOT / "docs/operator-quickstart.md").exists()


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
    assert "WEBARCHIVER_BRANCH_YIELD_RECOMPUTE_INTERVAL_SECONDS" in quickstart
    assert "background_maintenance.branch_yield_recompute" in quickstart
    assert "background-maintenance:branch-yield-recompute" in quickstart
    assert "status=degraded" in quickstart
    assert "WEBARCHIVER_FRONTIER_WORKER_TICK_INTERVAL_SECONDS" in quickstart
    assert "WEBARCHIVER_FRONTIER_WORKER_TICK_ASSIGNMENTS" in quickstart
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
