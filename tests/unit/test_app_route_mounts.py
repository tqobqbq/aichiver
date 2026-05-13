from webarchiver.api.app import app


def test_app_routes_include_router_domains_frontier_generated_executions_overview_and_review_dashboard() -> None:
    paths = {route.path for route in app.router.routes}
    assert '/api/router' in paths
    assert '/api/domains' in paths
    assert '/api/frontier' in paths
    assert '/api/frontier/decision-audits' in paths
    assert '/api/frontier/leases' in paths
    assert '/api/frontier/leases/expire-stale' in paths
    assert '/api/generated-scripts' in paths
    assert '/api/generated-scripts/runs/{run_id}' in paths
    assert '/api/executions/recent' in paths
    assert '/api/overview' in paths
    assert '/api/review-dashboard/{script_id}' in paths
    assert '/api/router/register' not in paths
    assert '/api/workspaces' not in paths
    assert '/api/workspaces/bootstrap' not in paths
    assert '/api/auth/status' in paths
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
