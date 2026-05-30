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
        "advisory_lock": {"enabled": False, "skipped_count": 0, "last_key": None, "last_acquired": None},
    }


def test_health_status_ok_when_background_probes_have_no_current_errors() -> None:
    service = _FakeBackgroundMaintenanceService(
        {
            "enabled": True,
            "runtime_frontier_queue": _background_task_snapshot(name="runtime_frontier_queue"),
            "generated_site_crawler_due_scan": _background_task_snapshot(name="generated_site_crawler_due_scan"),
        }
    )
    client = TestClient(create_app(background_maintenance_service=service))

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_health_status_degraded_when_background_probe_has_current_error() -> None:
    service = _FakeBackgroundMaintenanceService(
        {
            "enabled": True,
            "runtime_frontier_queue": _background_task_snapshot(name="runtime_frontier_queue", last_error="RuntimeError: failed"),
            "generated_site_crawler_due_scan": _background_task_snapshot(name="generated_site_crawler_due_scan"),
        }
    )
    client = TestClient(create_app(background_maintenance_service=service))

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "degraded"


def test_app_routes_expose_current_frontier_and_generated_site_crawler_surface() -> None:
    paths = {route.path for route in app.router.routes}

    assert "/api/frontier" in paths
    assert "/api/frontier/page" in paths
    assert "/api/frontier/runtime-queue" in paths
    assert "/api/frontier/run-next" in paths
    assert "/api/frontier/seen-filter-key" in paths
    assert "/api/frontier/attempt-decision-evidence" in paths
    assert "/api/frontier/learning-events" in paths
    assert "/api/generated-scripts/site-crawlers/due" in paths
    assert "/api/generated-scripts/site-crawlers/schedule-worker-tick" in paths
    assert "/api/generated-scripts/site-crawlers/{crawler_id}/advance-schedule-cursor" in paths
    assert "/api/generated-scripts/site-crawlers/{crawler_id}/payloads" in paths


def test_app_routes_keep_frontier_runtime_surface_small() -> None:
    paths = {route.path for route in app.router.routes}
    joined = "\n".join(paths)

    assert "/api/frontier/worker-tick" not in paths
    assert "/api/generated-scripts/automation-requests" not in joined
    assert "/api/generated-scripts/site-crawlers/schedule-requests" not in paths
