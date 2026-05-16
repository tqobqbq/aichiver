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
    assert "POST /api/topic-review/scorer-versions/{scorer_version_id}/activate" in quickstart
    assert "GET /api/topic-review/branch-yield-metrics" in quickstart
    assert "POST /api/topic-review/branch-yield-metrics/recompute" in quickstart
    assert "auto_activate` 必须是真布尔值" in quickstart
    assert "topic_scorer_versions" in quickstart
    assert "branch_yield_metrics" in quickstart
    assert "默认 `topic-link-rule-v1`" in quickstart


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
    assert "site_structure_expectations" in quickstart
    assert "duplicate-canonical-url" in quickstart
    assert "orphan artifact" in quickstart
    assert "capture_search_documents" in quickstart
    assert "`rank`" in quickstart
    assert "index_document_count" in quickstart
    assert "unindexed_capture_count" in quickstart
    assert "replay_qa" in quickstart
    assert "artifact_hashes_present" in quickstart
    assert "portable_formats" in quickstart
    assert "wacz_zip_not_generated" in quickstart
    assert "capability_policy" in quickstart
    assert "default capability_policy" in quickstart
    assert "capability_policy must be allowed" in quickstart
    assert "requested_capabilities" in quickstart
    assert "GET /api/frontier/decision-audits" in quickstart
    assert "GET /api/frontier/leases" in quickstart
    assert "POST /api/frontier/leases/expire-stale" in quickstart
    assert "GET /api/route-packages/{package_id}/trial-runs" in quickstart
    assert "route_package_service_error" in quickstart
    assert "stale_claimed_lease_count" in quickstart
    assert "route_package_status_counts" in quickstart
    assert "route_package_trial_runs" in quickstart
    assert "frontier_decision_audits" in quickstart
    assert "frontier_leases" in quickstart
    assert "lease_expired" in quickstart
    assert "不要给这个角色 `public` schema 的写权限" in quickstart
