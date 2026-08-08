from fastapi.testclient import TestClient

from webarchiver.api.app import app, create_app
from webarchiver.candidate_discovery.fast_feedback_policy import (
    RUNTIME_FAST_FEEDBACK_PROBABILITIES,
)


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
        }
    )
    client = TestClient(create_app(background_maintenance_service=service))

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_health_liveness_stays_ok_when_background_probe_has_an_error() -> None:
    service = _FakeBackgroundMaintenanceService(
        {
            "enabled": True,
            "runtime_frontier_queue": _background_task_snapshot(name="runtime_frontier_queue", last_error="RuntimeError: failed"),
        }
    )
    client = TestClient(create_app(background_maintenance_service=service))

    response = client.get("/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert (
        payload["background_maintenance"]["runtime_frontier_queue"]["last_error"]
        == "RuntimeError: failed"
    )


def test_app_routes_expose_current_frontier_surface() -> None:
    paths = {route.path for route in app.router.routes}

    assert "/api/frontier" in paths
    assert "/api/frontier/page" in paths
    assert "/api/frontier/runtime-queue" in paths
    assert "/api/frontier/fast-feedback-policy" in paths
    assert "/api/frontier/run-next" in paths
    assert "/api/frontier/seen-filter-key" in paths
    assert "/api/frontier/{frontier_id}/suppress" in paths


def test_fast_feedback_probabilities_can_be_updated_without_restart() -> None:
    client = TestClient(app)
    previous = RUNTIME_FAST_FEEDBACK_PROBABILITIES.snapshot().probabilities
    try:
        response = client.patch(
            "/api/frontier/fast-feedback-policy",
            json={"existing_unfetched": 0.75, "new": 0.5, "existing_fetched": 0.1},
        )

        assert response.status_code == 200
        payload = response.json()
        assert payload["probabilities"] == {
            "existing_unfetched": 0.75,
            "new": 0.5,
            "existing_fetched": 0.1,
        }
        assert client.get("/api/frontier/fast-feedback-policy").json() == payload
    finally:
        RUNTIME_FAST_FEEDBACK_PROBABILITIES.replace(previous)


def test_app_routes_keep_frontier_runtime_surface_small() -> None:
    paths = {route.path for route in app.router.routes}
    joined = "\n".join(paths)

    assert "/api/frontier/worker-tick" not in paths
    assert "/api/frontier/attempt-decision-evidence" not in paths
    assert "/api/frontier/attempts" not in joined
    assert "/api/generated-scripts/automation-requests" not in joined
