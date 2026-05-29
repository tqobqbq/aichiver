import json

from fastapi.testclient import TestClient

from webarchiver.api.app import app, create_app


class _FakeBackgroundMaintenanceService:
    def __init__(self, snapshot):
        self._snapshot = snapshot

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def status_snapshot(self):
        return self._snapshot


def _background_task_snapshot(*, name: str, last_error: str | None = None) -> dict[str, object]:
    return {
        "name": name,
        "status": "active",
        "tick_count": 1,
        "error_count": 1 if last_error else 0,
        "last_error": last_error,
        "advisory_lock": {
            "enabled": False,
            "skipped_count": 0,
            "last_key": None,
            "last_acquired": None,
        },
    }


def test_health_status_ok_when_background_maintenance_has_no_current_errors() -> None:
    service = _FakeBackgroundMaintenanceService(
        {
            "enabled": True,
            "claim_reclaim": _background_task_snapshot(name="claim_reclaim"),
            "ready_queue_sync": _background_task_snapshot(name="ready_queue_sync"),
            "branch_yield_recompute": _background_task_snapshot(name="branch_yield_recompute"),
            "generated_site_crawler_schedule_enqueue": _background_task_snapshot(
                name="generated_site_crawler_schedule_enqueue"
            ),
            "generated_site_crawler_schedule_cursor_advance": _background_task_snapshot(
                name="generated_site_crawler_schedule_cursor_advance"
            ),
            "generated_crawler_automation_stale_reclaim": _background_task_snapshot(
                name="generated_crawler_automation_stale_reclaim"
            ),
            "frontier_worker_tick": _background_task_snapshot(name="frontier_worker_tick"),
        }
    )
    client = TestClient(create_app(background_maintenance_service=service))

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_health_status_degraded_when_background_maintenance_has_current_error() -> None:
    service = _FakeBackgroundMaintenanceService(
        {
            "enabled": True,
            "claim_reclaim": _background_task_snapshot(name="claim_reclaim"),
            "ready_queue_sync": _background_task_snapshot(name="ready_queue_sync"),
            "branch_yield_recompute": _background_task_snapshot(
                name="branch_yield_recompute",
                last_error="RuntimeError: branch yield failed",
            ),
            "generated_site_crawler_schedule_enqueue": _background_task_snapshot(
                name="generated_site_crawler_schedule_enqueue"
            ),
            "generated_site_crawler_schedule_cursor_advance": _background_task_snapshot(
                name="generated_site_crawler_schedule_cursor_advance"
            ),
            "generated_crawler_automation_stale_reclaim": _background_task_snapshot(
                name="generated_crawler_automation_stale_reclaim"
            ),
            "frontier_worker_tick": _background_task_snapshot(name="frontier_worker_tick"),
        }
    )
    client = TestClient(create_app(background_maintenance_service=service))

    response = client.get("/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "degraded"
    assert (
        payload["background_maintenance"]["branch_yield_recompute"]["last_error"]
        == "RuntimeError: branch yield failed"
    )


def test_health_includes_low_cardinality_operations_profile_without_raw_runtime_values() -> None:
    service = _FakeBackgroundMaintenanceService(
        {
            "enabled": True,
            "claim_reclaim": _background_task_snapshot(
                name="claim_reclaim",
                last_error="RuntimeError: failed https://secret.example/private/path\nstack",
            ),
            "ready_queue_sync": _background_task_snapshot(name="ready_queue_sync"),
            "branch_yield_recompute": _background_task_snapshot(name="branch_yield_recompute"),
            "generated_site_crawler_schedule_enqueue": _background_task_snapshot(
                name="generated_site_crawler_schedule_enqueue"
            ),
            "generated_site_crawler_schedule_cursor_advance": _background_task_snapshot(
                name="generated_site_crawler_schedule_cursor_advance"
            ),
            "generated_crawler_automation_stale_reclaim": _background_task_snapshot(
                name="generated_crawler_automation_stale_reclaim"
            ),
            "frontier_worker_tick": {
                **_background_task_snapshot(name="frontier_worker_tick"),
                "advisory_lock": {
                    "enabled": True,
                    "skipped_count": 2,
                    "last_key": "background-maintenance:frontier-worker:worker-secret:8:9:",
                    "last_acquired": False,
                },
            },
        }
    )
    client = TestClient(create_app(background_maintenance_service=service))

    response = client.get("/health")

    assert response.status_code == 200
    profile = response.json()["operations_profile"]
    assert profile == {
        "profile": "opentelemetry-prometheus-inspired-api-health-operations-profile-v1",
        "source": "api.app.health",
        "service_status": "degraded",
        "background_maintenance_enabled": True,
        "task_count": 7,
        "task_status_counts": {"active": 7},
        "current_error_task_count": 1,
        "error_type_counts": {"RuntimeError": 1},
        "advisory_lock_enabled_task_count": 1,
        "advisory_lock_skipped_total": 2,
        "advisory_lock_last_acquired_counts": {"busy": 1},
        "limitations": [
            "compact_health_profile_only",
            "low_cardinality_fields_only",
            "not_raw_error_text",
            "not_raw_advisory_lock_keys",
            "not_worker_identity",
            "not_raw_urls",
        ],
    }
    profile_text = json.dumps(profile)
    assert "https://secret.example" not in profile_text
    assert "worker-secret" not in profile_text
    assert "background-maintenance:frontier-worker" not in profile_text
    assert "stack" not in profile_text


def test_app_routes_include_router_domains_frontier_generated_executions_overview_and_review_dashboard() -> None:
    paths = {route.path for route in app.router.routes}
    assert '/api/router' in paths
    assert '/api/domains' in paths
    assert '/api/frontier' in paths
    assert '/api/frontier/jobs' in paths
    assert '/api/frontier/jobs/{job_id}/pause' in paths
    assert '/api/frontier/jobs/{job_id}/resume' in paths
    assert '/api/frontier/jobs/{job_id}/finish' in paths
    assert '/api/frontier/attempts' in paths
    assert '/api/frontier/attempts/cold-export-manifests' in paths
    assert '/api/frontier/attempts/cold-export-artifacts' in paths
    assert '/api/frontier/attempts/full-fidelity-cold-export-artifacts' in paths
    assert '/api/frontier/attempts/cold-export-artifact-fixity-profile' in paths
    assert '/api/frontier/attempts/cold-export-artifact-fixity-records' in paths
    assert '/api/frontier/attempts/hot-row-delete-candidate-profile' in paths
    assert '/api/frontier/attempts/hot-row-delete-candidate-records' in paths
    assert '/api/frontier/attempts/hot-row-deletes' in paths
    assert '/api/frontier/attempts/cold-restore-verification-profile' in paths
    assert '/api/frontier/attempts/full-fidelity-cold-restore-verification-profile' in paths
    assert '/api/frontier/attempts/full-fidelity-restores' in paths
    assert '/api/frontier/attempts/cold-restore-plan' in paths
    assert '/api/frontier/host-budgets' in paths
    assert '/api/frontier/host-pacing-profile' in paths
    assert '/api/frontier/scope-profile' in paths
    assert '/api/frontier/crawl-trap-pressure-profile' in paths
    assert '/api/frontier/generate-readiness-profile' in paths
    assert '/api/frontier/ready-queue/claim-markers/health-profile' in paths
    assert '/api/frontier/lease-health-profile' not in paths
    assert '/api/frontier/cardinality-observation-profile' in paths
    assert '/api/frontier/seen-filter-observation-profile' in paths
    assert '/api/frontier/tiered-seen-filter-plan' in paths
    assert '/api/frontier/host-priority-bucket-plan' in paths
    assert '/api/frontier/refetch-due-window-plan' in paths
    assert '/api/frontier/adaptive-refetch-status-profile' in paths
    assert '/api/frontier/opic-cash-capacity-plan' in paths
    assert '/api/frontier/ready-queue/sync' in paths
    assert '/api/frontier/ready-queue/claim-preview' in paths
    assert '/api/frontier/ready-queue/lag-alert-profile' in paths
    assert '/api/frontier/ready-queue/lag-runbook-profile' in paths
    assert '/api/frontier/ready-queue/lag-prometheus-metrics' in paths
    assert '/api/frontier/ready-queue/lag-prometheus-alert-rules' in paths
    assert '/api/frontier/ready-queue/lag-webhook-payload-profile' in paths
    assert '/api/frontier/ready-queue/lag-notification-enqueue-preview' not in paths
    assert '/api/frontier/ready-queue/lag-notifications-enqueue' not in paths
    assert '/api/frontier/ready-queue/lag-notification-queue-profile' not in paths
    assert '/api/frontier/ready-queue/lag-notification-claim-next' not in paths
    assert '/api/frontier/ready-queue/lag-notifications/{notification_id}/delivery-result' not in paths
    assert '/api/frontier/ready-queue/lag-notification-reclaim-expired' not in paths
    assert '/api/frontier/ready-queue/lag-notification-worker-tick' not in paths
    assert '/api/frontier/ready-queue/claim-pressure-profile' in paths
    assert '/api/frontier/ready-queue/worker-commit-profile' in paths
    assert '/api/frontier/ready-queue/reconcile' in paths
    assert '/api/frontier/ready-queue/claim-next' in paths
    assert '/api/frontier/ready-queue/{ready_queue_id}/run-next' in paths
    assert '/api/frontier/ready-queue/{ready_queue_id}/claim' in paths
    assert '/api/frontier/host-politeness-token-bucket-plan' in paths
    assert '/api/frontier/worker-lease-plan' in paths
    assert '/api/frontier/service-contract-plan' in paths
    assert '/api/frontier/worker-leases/acquire' in paths
    assert '/api/frontier/worker-leases/liveness-profile' in paths
    assert '/api/frontier/worker-leases/liveness-alert-profile' in paths
    assert '/api/frontier/worker-leases/liveness-runbook-profile' in paths
    assert '/api/frontier/worker-leases/liveness-prometheus-metrics' in paths
    assert '/api/frontier/worker-leases/liveness-prometheus-alert-rules' in paths
    assert '/api/frontier/worker-leases/liveness-webhook-payload-profile' in paths
    assert '/api/frontier/worker-leases/liveness-notification-enqueue-preview' not in paths
    assert '/api/frontier/worker-leases/liveness-notifications-enqueue' not in paths
    assert '/api/frontier/worker-leases/liveness-notification-queue-profile' not in paths
    assert '/api/frontier/worker-leases/liveness-notification-claim-next' not in paths
    assert '/api/frontier/worker-leases/liveness-notifications/{notification_id}/delivery-result' not in paths
    assert '/api/frontier/worker-leases/liveness-notification-reclaim-expired' not in paths
    assert '/api/frontier/worker-leases/liveness-notification-worker-tick' not in paths
    assert '/api/frontier/worker-leases/{shard_id}/renew' in paths
    assert '/api/frontier/worker-tick' in paths
    assert '/api/frontier/host-budgets/{budget_id}/policy' in paths
    assert '/api/frontier/strategy-versions' in paths
    assert '/api/frontier/strategy-scorecard' in paths
    assert '/api/frontier/strategy-comparison' in paths
    assert '/api/frontier/strategy-versions/{strategy_version_id}/activate' in paths
    assert '/api/frontier/learning-events' in paths
    assert '/api/frontier/attempt-decision-evidence' in paths
    assert '/api/frontier/ready-queue/claim-markers' in paths
    assert '/api/frontier/ready-queue/reclaim-expired-claims' in paths
    assert '/api/frontier/ready-queue/claim-markers/{claim_marker_id}/renew' in paths
    assert '/api/frontier/{frontier_id}/retry' in paths
    assert '/api/frontier/{frontier_id}/revisit' in paths
    assert '/api/frontier/{frontier_id}/retire' in paths
    assert '/api/frontier/{frontier_id}/suppress' in paths
    assert '/api/generated-scripts' in paths
    assert '/api/generated-scripts/runs/{run_id}' in paths
    assert '/api/generated-scripts/browser-escalation-scorecard' in paths
    assert '/api/generated-scripts/browser-trace-readiness-profile' in paths
    assert '/api/generated-scripts/repair-readiness-scorecard' in paths
    assert '/api/generated-scripts/structured-metadata-scorecard' in paths
    assert '/api/generated-scripts/selector-robustness-scorecard' in paths
    assert '/api/generated-scripts/repair-plan' in paths
    assert '/api/generated-scripts/quality-improvement-profile' in paths
    assert '/api/generated-scripts/usefulness-pressure-profile' in paths
    assert '/api/generated-scripts/monitoring-change-evidence-profile' in paths
    assert '/api/generated-scripts/promotion-readiness-profile' in paths
    assert '/api/generated-scripts/saved-field-coverage-plan' in paths
    assert '/api/generated-scripts/content-near-duplicate-index-plan' in paths
    assert '/api/generated-scripts/content-near-duplicate-index-feed-readiness-profile' in paths
    assert '/api/generated-scripts/recurring-schedule-capacity-plan' in paths
    assert '/api/generated-scripts/monitoring-window-capacity-plan' in paths
    assert '/api/generated-scripts/monitoring-change-evidence-plan' in paths
    assert '/api/generated-scripts/deployment-profile' in paths
    assert '/api/generated-scripts/automation-plan' in paths
    assert '/api/generated-scripts/recurring-schedule-readiness-profile' in paths
    assert '/api/generated-scripts/automation-requests' in paths
    assert '/api/generated-scripts/automation-requests/queue-profile' in paths
    assert '/api/generated-scripts/automation-requests/health-profile' in paths
    assert '/api/generated-scripts/automation-requests/completion-outcome-profile' in paths
    assert '/api/generated-scripts/automation-requests/improvement-priority-profile' in paths
    assert '/api/generated-scripts/automation-requests/repair-advisory-preview' in paths
    assert '/api/generated-scripts/automation-requests/retry-backoff-profile' in paths
    assert '/api/generated-scripts/automation-requests/dead-letter-review' in paths
    assert '/api/generated-scripts/automation-requests/reclaim-stale' in paths
    assert '/api/generated-scripts/automation-requests/retry-requeue-ready' in paths
    assert '/api/generated-scripts/automation-requests/dead-letter-requeue' in paths
    assert '/api/generated-scripts/automation-requests/claim-next' in paths
    assert '/api/generated-scripts/automation-requests/claim-next-preview' in paths
    assert '/api/generated-scripts/automation-requests/{request_id}/requeue' in paths
    assert '/api/generated-scripts/automation-requests/{request_id}/retry-requeue' in paths
    assert '/api/generated-scripts/automation-requests/{request_id}/claim' in paths
    assert '/api/generated-scripts/automation-requests/{request_id}/heartbeat' in paths
    assert '/api/generated-scripts/automation-requests/{request_id}/renew' in paths
    assert '/api/generated-scripts/automation-requests/{request_id}/complete' in paths
    assert '/api/generated-scripts/site-crawlers' in paths
    assert '/api/generated-scripts/site-crawlers/schedule-requests' in paths
    assert '/api/generated-scripts/site-crawlers/schedule-worker-tick' in paths
    assert '/api/generated-scripts/site-crawlers/schedule-requests/{request_id}/advance-cursor' in paths
    assert '/api/generated-scripts/site-crawlers/payload-storage-pressure-profile' in paths
    assert '/api/generated-scripts/site-crawlers/payload-schema-compatibility-profile' in paths
    assert '/api/generated-scripts/site-crawlers/payload-lsh-candidate-profile' in paths
    assert '/api/generated-scripts/site-crawlers/payload-lsh-similarity-verification-profile' in paths
    assert '/api/generated-scripts/site-crawlers/payload-lsh-similarity-verifications' in paths
    assert '/api/generated-scripts/site-crawlers/payload-similarity-storage-gate-preview' in paths
    assert '/api/generated-scripts/site-crawlers/payload-field-similarity-candidate-profile' in paths
    assert '/api/generated-scripts/site-crawlers/payload-field-similarity-storage-gate-preview' in paths
    assert '/api/generated-scripts/site-crawlers/payload-quality-trend-profile' in paths
    assert '/api/generated-scripts/site-crawlers/payload-quality-alert-profile' in paths
    assert '/api/generated-scripts/site-crawlers/payload-quality-runbook-profile' in paths
    assert '/api/generated-scripts/site-crawlers/payload-quality-prometheus-metrics' in paths
    assert '/api/generated-scripts/site-crawlers/payload-quality-prometheus-alert-rules' in paths
    assert '/api/generated-scripts/site-crawlers/payload-quality-webhook-payload-profile' in paths
    assert '/api/generated-scripts/site-crawlers/payload-quality-alert-notifications-enqueue' not in paths
    assert '/api/generated-scripts/site-crawlers/payload-quality-alert-notification-queue-profile' not in paths
    assert '/api/generated-scripts/site-crawlers/payload-quality-alert-notification-queue-alert-profile' not in paths
    assert '/api/generated-scripts/site-crawlers/payload-quality-alert-notification-claim-next' not in paths
    assert '/api/generated-scripts/site-crawlers/payload-quality-alert-notification-reclaim-expired' not in paths
    assert '/api/generated-scripts/site-crawlers/payload-quality-alert-notifications/{notification_id}/delivery-result' not in paths
    assert '/api/generated-scripts/site-crawlers/payload-selector-drift-repair-profile' in paths
    assert '/api/generated-scripts/site-crawlers/{crawler_id}/selector-drift-repair-requests' in paths
    assert '/api/generated-scripts/site-crawlers/selector-drift-repair-requests/{request_id}/process-claimed' in paths
    assert '/api/generated-scripts/site-crawlers/selector-drift-repair-requests/{request_id}/trial-profile' in paths
    assert '/api/generated-scripts/site-crawlers/selector-drift-repair-requests/{request_id}/candidate-selector-trial-profile' in paths
    assert '/api/generated-scripts/site-crawlers/selector-drift-repair-requests/{request_id}/candidate-selector-trials' in paths
    assert '/api/generated-scripts/site-crawlers/selector-repair-trials/{trial_id}/approval' in paths
    assert '/api/generated-scripts/site-crawlers/selector-repair-approvals/{approval_id}/update-proposal' in paths
    assert '/api/generated-scripts/site-crawlers/selector-update-proposals/{proposal_id}/materialization-requests' in paths
    assert '/api/generated-scripts/site-crawlers/selector-materialization-requests/{materialization_request_id}/process' in paths
    assert '/api/generated-scripts/site-crawlers/selector-materialization-requests/{materialization_request_id}/materialize-deterministic-patch-artifact' in paths
    assert '/api/generated-scripts/site-crawlers/selector-materialization-requests/{materialization_request_id}/patch-artifacts' in paths
    assert '/api/generated-scripts/site-crawlers/selector-patch-artifacts/{patch_artifact_id}/verify' in paths
    assert '/api/generated-scripts/site-crawlers/selector-patch-artifacts/{patch_artifact_id}/apply' in paths
    assert '/api/generated-scripts/site-crawlers/selector-patch-artifacts/{patch_artifact_id}/post-apply-trial' in paths
    assert '/api/generated-scripts/site-crawlers/selector-patch-artifacts/{patch_artifact_id}/post-apply-source-trial' in paths
    assert '/api/generated-scripts/site-crawlers/selector-patch-artifacts/{patch_artifact_id}/post-apply-live-payload-trial' in paths
    assert '/api/generated-scripts/site-crawlers/selector-patch-artifacts/{patch_artifact_id}/promotion-review' in paths
    assert '/api/generated-scripts/site-crawlers/selector-patch-artifacts/{patch_artifact_id}/rollback' in paths
    assert '/api/generated-scripts/site-crawlers/{crawler_id}/selector-patch-health-rollback-controller' in paths
    assert '/api/generated-scripts/site-crawlers/{crawler_id}/selector-patch-holdout-profile' in paths
    assert '/api/generated-scripts/site-crawlers/{crawler_id}/selector-patch-auto-promotion-controller' in paths
    assert '/api/generated-scripts/site-crawlers/{crawler_id}/selector-patch-registry-promotion-controller' in paths
    assert '/api/generated-scripts/site-crawlers/{crawler_id}/selector-patch-script-registry-activation-controller' in paths
    assert '/api/generated-scripts/site-crawlers/{crawler_id}/selector-patch-deployment-rollout-controller' in paths
    assert '/api/generated-scripts/site-crawlers/{crawler_id}/selector-patch-schedule-activation-controller' in paths
    assert '/api/generated-scripts/site-crawlers/{crawler_id}/selector-patch-schedule-request-enqueue-controller' in paths
    assert '/api/generated-scripts/site-crawlers/payload-extraction-work-items/{work_item_id}/heartbeat' in paths
    assert '/api/generated-scripts/site-crawlers/payload-extraction-work-items/{work_item_id}/renew' in paths
    assert '/api/generated-scripts/site-crawlers/payload-extraction-work-items/liveness-profile' in paths
    assert '/api/generated-scripts/site-crawlers/payload-extraction-worker-lease-acquire' in paths
    assert '/api/generated-scripts/site-crawlers/payload-extraction-worker-lease-renew' in paths
    assert '/api/generated-scripts/site-crawlers/payload-extraction-worker-lease-release' in paths
    assert '/api/generated-scripts/site-crawlers/payload-extraction-worker-lease-expire-stale' in paths
    assert '/api/generated-scripts/site-crawlers/payload-extraction-worker-lease-liveness-profile' in paths
    assert '/api/generated-scripts/site-crawlers/payload-extraction-worker-fleet-profile' in paths
    assert '/api/generated-scripts/site-crawlers/{crawler_id}/payloads' in paths
    assert '/api/generated-scripts/site-crawlers/{crawler_id}' in paths
    assert '/api/generated-scripts/site-crawlers/{crawler_id}/review' in paths
    generated_request_methods = {
        method
        for route in app.router.routes
        if route.path == '/api/generated-scripts/automation-requests'
        for method in getattr(route, "methods", set())
    }
    assert {"GET", "POST"}.issubset(generated_request_methods)
    generated_site_crawler_methods = {
        method
        for route in app.router.routes
        if route.path == '/api/generated-scripts/site-crawlers'
        for method in getattr(route, "methods", set())
    }
    assert {"GET", "POST"}.issubset(generated_site_crawler_methods)
    assert '/api/executions/recent' in paths
    assert '/api/overview' in paths
    assert '/api/review-dashboard/{script_id}' in paths
    assert '/api/router/register' not in paths
    assert '/api/workspaces' not in paths
    assert '/api/workspaces/bootstrap' not in paths
    assert '/api/auth/status' in paths
    assert '/api/replay/timegate' in paths
    assert '/api/replay/timegate-preview' in paths
    assert '/api/replay/urlkey-index-plan' in paths
    assert '/api/replay/lookup-profile' in paths
    assert '/api/replay/temporal-coverage-profile' in paths
    assert '/api/replay/{capture_kind}/{capture_id}/readiness-profile' in paths
    assert '/api/search/segment-merge-plan' in paths
    assert '/api/search/query-fanout-plan' in paths
    assert '/api/search/work-queue-lag-profile' in paths
    assert '/api/search/work-queue-alert-profile' in paths
    assert '/api/search/work-item-claim-next' in paths
    assert '/api/search/work-item-heartbeat' in paths
    assert '/api/search/work-item-renew' in paths
    assert '/api/search/work-item-process-claimed' in paths
    assert '/api/search/work-item-liveness-profile' in paths
    assert '/api/search/work-item-liveness-alert-profile' in paths
    assert '/api/search/work-item-slo-profile' in paths
    assert '/api/search/work-item-prometheus-metrics' in paths
    assert '/api/search/work-item-prometheus-alert-rules' in paths
    assert '/api/search/work-item-runbook-profile' in paths
    assert '/api/search/work-item-alert-notification-queue-profile' not in paths
    assert '/api/search/coverage-repair-enqueue-sweep' in paths
    assert '/api/search/work-item-reclaim' in paths
    assert '/api/captures/payload-dedupe-plan' in paths
    assert '/api/captures/warc-revisit-savings-plan' in paths
    assert '/api/captures/warc-segment-index-plan' in paths
    assert '/api/captures/payload-fixity-sample-plan' in paths
    assert '/api/captures/payload-fixity-verifier-profile' in paths
    assert '/api/captures/preservation-replica-quorum-plan' in paths
    assert '/api/captures/preservation-event-log-capacity-plan' in paths
    assert '/api/captures/preservation-event-log' in paths
    assert '/api/captures/zstd-dictionary-training-plan' in paths
    assert '/api/captures/payload-digest-index-key' in paths
    assert '/api/captures/payload-digest-index-observation-profile' in paths
    assert '/api/captures/http-validator-coverage-profile' in paths
    assert '/api/captures/payload-reuse-observation-profile' in paths
    assert '/api/captures/wacz-cdxj-shard-index-plan' in paths
    assert '/api/captures/artifact-storage-reference-profile' in paths
    assert '/api/captures/artifact-payload-contract-profile' in paths
    assert '/api/captures/artifact-storage-cost-observation-profile' in paths
    assert '/api/captures/artifact-storage-price-version-record' in paths
    assert '/api/captures/artifact-storage-price-table-profile' in paths
    assert '/api/captures/artifact-storage-billing-reconciliation-record' in paths
    assert '/api/captures/artifact-storage-billing-reconciliation-profile' in paths
    assert '/api/captures/artifact-storage-invoice-line-summary-record' in paths
    assert '/api/captures/artifact-storage-invoice-line-summary-profile' in paths
    assert '/api/captures/artifact-storage-cost-allocation-record' in paths
    assert '/api/captures/artifact-storage-cost-allocation-profile' in paths
    assert '/api/captures/artifact-storage-missing-reference-profile' in paths
    assert '/api/captures/artifact-storage-object-lock-readiness-profile' in paths
    assert '/api/captures/artifact-storage-ocfl-lifecycle-plan' in paths
    assert '/api/captures/artifact-storage-deletion-plan' in paths
    assert '/api/captures/{capture_kind}/{capture_id}/dependency-index' in paths
    assert '/api/captures/{capture_kind}/{capture_id}/export.wacz' in paths
    assert '/api/extractors' not in paths
    assert '/api/script-generation' not in paths
    assert '/api/sites' not in paths
    assert '/api/sessions' not in paths
    assert '/api/crawl-jobs' not in paths


def test_app_routes_include_readiness_route() -> None:
    paths = {route.path for route in app.router.routes}
    assert '/api/readiness' in paths


def test_app_mounts_topic_review_routes() -> None:
    paths = {route.path for route in app.router.routes}
    assert "/api/topic-review/queue" in paths
    assert "/api/topic-review/labels" in paths
    assert "/api/topic-review/term-candidates" in paths
    assert "/api/topic-review/training-examples/export" in paths
    assert "/api/topic-review/training-examples/snapshot" in paths
    assert "/api/topic-review/learning-runs" in paths
    assert "/api/topic-review/scorer-versions" in paths
    assert "/api/topic-review/scorer-deployment-profile" in paths
    assert "/api/topic-review/scorer-maintenance-profile" in paths
    assert "/api/topic-review/frontier-exploration-policy-profile" in paths
    assert "/api/topic-review/frontier-logged-bandit-feedback-capacity-plan" in paths
    assert "/api/topic-review/frontier-ltr-feature-store-profile" in paths
    assert "/api/topic-review/frontier-ranking-feedback-readiness-profile" in paths
    assert "/api/topic-review/frontier-reward-join-profile" in paths
    assert "/api/topic-review/frontier-candidate-action-profile" in paths
    assert "/api/topic-review/frontier-reward-training-snapshot-manifest-plan" in paths
    assert "/api/topic-review/scorer-feature-cache-plan" in paths
    assert "/api/topic-review/scorer-refresh-backlog-plan" in paths
    assert "/api/topic-review/active-learning-retention-plan" in paths
    assert "/api/topic-review/active-learning-aging-pressure-plan" in paths
    assert "/api/topic-review/scorer-versions/{scorer_version_id}/activate" in paths
    assert "/api/topic-review/branch-yield-metrics" in paths
    assert "/api/topic-review/topic-link-arc-stream" in paths
    assert "/api/topic-review/topic-graph-host-domain-feature-profile" in paths
    assert "/api/topic-review/branch-yield-metrics/recompute" in paths


def test_frontier_strategy_version_activate_route_delegates_to_frontier_runner(monkeypatch) -> None:
    client = TestClient(app)

    def fake_activate(db, *, strategy_version_id, reviewer):
        assert strategy_version_id == 7
        assert reviewer == "alice"
        return {"id": 7, "version": "single-topic-best-first-v2", "status": "active"}

    monkeypatch.setattr(
        "webarchiver.api.routes_frontier.service.frontier_runner.activate_frontier_strategy_version",
        fake_activate,
    )

    response = client.post("/api/frontier/strategy-versions/7/activate", json={"reviewer": "alice"})

    assert response.status_code == 200
    assert response.json() == {"id": 7, "version": "single-topic-best-first-v2", "status": "active"}


def test_frontier_strategy_versions_route_delegates_to_frontier_runner(monkeypatch) -> None:
    client = TestClient(app)

    def fake_list(db, *, limit):
        assert limit == 25
        return [{"id": 7, "version": "single-topic-best-first-v2", "status": "active"}]

    monkeypatch.setattr(
        "webarchiver.api.routes_frontier.service.frontier_runner.list_frontier_strategy_versions",
        fake_list,
    )

    response = client.get("/api/frontier/strategy-versions?limit=25")

    assert response.status_code == 200
    assert response.json() == {
        "items": [{"id": 7, "version": "single-topic-best-first-v2", "status": "active"}]
    }


def test_frontier_strategy_version_create_route_delegates_to_frontier_runner(monkeypatch) -> None:
    client = TestClient(app)

    def fake_create(db, *, name, version, descriptor_json, created_by, metadata_json):
        assert name == "single-topic-best-first"
        assert version == "single-topic-best-first-v3"
        assert descriptor_json == {"ranking_factors": ["domain_eligibility"]}
        assert created_by == "alice"
        assert metadata_json == {"source": "operator"}
        return {"id": 9, "version": version, "status": "candidate"}

    monkeypatch.setattr(
        "webarchiver.api.routes_frontier.service.frontier_runner.create_frontier_strategy_version",
        fake_create,
    )

    response = client.post(
        "/api/frontier/strategy-versions",
        json={
            "name": "single-topic-best-first",
            "version": "single-topic-best-first-v3",
            "descriptor": {"ranking_factors": ["domain_eligibility"]},
            "created_by": "alice",
            "metadata": {"source": "operator"},
        },
    )

    assert response.status_code == 200
    assert response.json() == {"id": 9, "version": "single-topic-best-first-v3", "status": "candidate"}


def test_frontier_strategy_scorecard_route_delegates_to_frontier_runner(monkeypatch) -> None:
    client = TestClient(app)

    def fake_scorecard(db, *, descriptor_json, name, version):
        assert name == "single-topic-best-first"
        assert version == "single-topic-best-first-v4"
        assert descriptor_json == {"evaluation_policy": {"lookback_attempts": 25}}
        return {
            "strategy": {"name": name, "version": version},
            "metrics": {"capture_success_rate": 0.75},
            "shadow_replay": {"status": "available", "evaluated_attempts": 12},
            "candidate_snapshot_replay": {
                "status": "available",
                "evaluated_decisions": 6,
                "skipped_reasons": {"missing_candidate_snapshot": 2},
                "truncated_snapshots": 1,
            },
            "eligible_for_activation": True,
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_frontier.service.frontier_runner.evaluate_frontier_strategy_scorecard",
        fake_scorecard,
    )

    response = client.post(
        "/api/frontier/strategy-scorecard",
        json={
            "name": "single-topic-best-first",
            "version": "single-topic-best-first-v4",
            "descriptor": {"evaluation_policy": {"lookback_attempts": 25}},
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "strategy": {"name": "single-topic-best-first", "version": "single-topic-best-first-v4"},
        "metrics": {"capture_success_rate": 0.75},
        "shadow_replay": {"status": "available", "evaluated_attempts": 12},
        "candidate_snapshot_replay": {
            "status": "available",
            "evaluated_decisions": 6,
            "skipped_reasons": {"missing_candidate_snapshot": 2},
            "truncated_snapshots": 1,
        },
        "eligible_for_activation": True,
    }


def test_frontier_strategy_comparison_route_delegates_to_frontier_runner(monkeypatch) -> None:
    client = TestClient(app)

    def fake_comparison(db, *, candidates):
        assert candidates == [
            {
                "name": "single-topic-best-first",
                "version": "candidate-a",
                "descriptor": {"ranking_factors": ["topic_score"]},
            },
            {
                "name": "single-topic-best-first",
                "version": "candidate-b",
                "descriptor_json": {"ranking_factors": ["path_priority"]},
            },
        ]
        return {
            "profile": "frontier-strategy-comparison-v1",
            "compared_count": 2,
            "recommended_strategy": {"name": "single-topic-best-first", "version": "candidate-a"},
            "items": [],
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_frontier.service.frontier_runner.compare_frontier_strategy_scorecards",
        fake_comparison,
    )

    response = client.post(
        "/api/frontier/strategy-comparison",
        json={
            "candidates": [
                {
                    "name": "single-topic-best-first",
                    "version": "candidate-a",
                    "descriptor": {"ranking_factors": ["topic_score"]},
                },
                {
                    "name": "single-topic-best-first",
                    "version": "candidate-b",
                    "descriptor_json": {"ranking_factors": ["path_priority"]},
                },
            ]
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "profile": "frontier-strategy-comparison-v1",
        "compared_count": 2,
        "recommended_strategy": {"name": "single-topic-best-first", "version": "candidate-a"},
        "items": [],
    }


def test_frontier_strategy_version_create_route_returns_400_for_invalid_descriptor(monkeypatch) -> None:
    client = TestClient(app, raise_server_exceptions=False)

    def fake_create(db, *, name, version, descriptor_json, created_by, metadata_json):
        raise ValueError("invalid frontier strategy descriptor: pacing_policy.slow_success_cooldown_seconds must be non-negative")

    monkeypatch.setattr(
        "webarchiver.api.routes_frontier.service.frontier_runner.create_frontier_strategy_version",
        fake_create,
    )

    response = client.post(
        "/api/frontier/strategy-versions",
        json={
            "name": "single-topic-best-first",
            "version": "single-topic-best-first-v3",
            "descriptor": {"pacing_policy": {"slow_success_cooldown_seconds": -30}},
        },
    )

    assert response.status_code == 400
    assert response.json() == {
        "detail": "invalid frontier strategy descriptor: pacing_policy.slow_success_cooldown_seconds must be non-negative"
    }


def test_frontier_strategy_version_activate_route_returns_404_for_missing_version(monkeypatch) -> None:
    client = TestClient(app, raise_server_exceptions=False)

    monkeypatch.setattr(
        "webarchiver.api.routes_frontier.service.frontier_runner.activate_frontier_strategy_version",
        lambda db, *, strategy_version_id, reviewer: None,
    )

    response = client.post("/api/frontier/strategy-versions/7/activate", json={"reviewer": "alice"})

    assert response.status_code == 404
    assert response.json() == {"detail": "frontier strategy version not found"}


def test_frontier_strategy_version_activate_route_returns_400_for_invalid_version(monkeypatch) -> None:
    client = TestClient(app, raise_server_exceptions=False)

    def fake_activate(db, *, strategy_version_id, reviewer):
        raise ValueError("unsupported frontier strategy name: experimental-other-strategy")

    monkeypatch.setattr(
        "webarchiver.api.routes_frontier.service.frontier_runner.activate_frontier_strategy_version",
        fake_activate,
    )

    response = client.post("/api/frontier/strategy-versions/7/activate", json={"reviewer": "alice"})

    assert response.status_code == 400
    assert response.json() == {"detail": "unsupported frontier strategy name: experimental-other-strategy"}


def test_frontier_strategy_version_activate_route_returns_400_for_activation_blockers(monkeypatch) -> None:
    client = TestClient(app, raise_server_exceptions=False)

    def fake_activate(db, *, strategy_version_id, reviewer):
        raise ValueError("frontier strategy activation blocked: candidate_snapshot_replay_evidence_missing")

    monkeypatch.setattr(
        "webarchiver.api.routes_frontier.service.frontier_runner.activate_frontier_strategy_version",
        fake_activate,
    )

    response = client.post("/api/frontier/strategy-versions/7/activate", json={"reviewer": "alice"})

    assert response.status_code == 400
    assert response.json() == {
        "detail": "frontier strategy activation blocked: candidate_snapshot_replay_evidence_missing"
    }
