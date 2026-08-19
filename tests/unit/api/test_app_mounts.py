from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import aichiver.composition.api_application as application_composition
from aichiver.composition.api_application import app, build_api_application


class _FakeBackgroundMaintenanceService:
    def __init__(self, snapshot):
        self._snapshot = snapshot

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def status_snapshot(self):
        return self._snapshot


class _FakeRuntimeManager:
    def __init__(
        self,
        *,
        governance_status: dict[str, object] | None = None,
    ) -> None:
        self.started = 0
        self.stopped = 0
        self.governance_status = (
            governance_status
            if governance_status is not None
            else {"available": True, "ready": True}
        )
        self.execution = SimpleNamespace(
            frontend_runtime=object(),
            package_render_service=object(),
            frontier_runner=object(),
        )

    async def start(self) -> None:
        self.started += 1

    async def stop(self) -> None:
        self.stopped += 1

    def require_execution(self) -> object:
        return self.execution

    def status_snapshot(self) -> dict[str, object]:
        return {
            "profile": "aichiver-runtime-slots-v1",
            "execution": {"available": True, "ready": True},
            "learning": {"available": True, "ready": False, "disabled": True},
            "governance": self.governance_status,
            "authoring": {"available": True, "ready": True},
        }


def _background_task_snapshot(
    *, name: str, last_error: str | None = None
) -> dict[str, object]:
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


def test_health_status_ok_when_background_probes_have_no_current_errors() -> None:
    service = _FakeBackgroundMaintenanceService(
        {
            "enabled": True,
            "runtime_frontier_queue": _background_task_snapshot(
                name="runtime_frontier_queue"
            ),
        }
    )
    client = TestClient(
        build_api_application(background_maintenance_service=service)
    )

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_health_liveness_stays_ok_when_background_probe_has_an_error() -> None:
    service = _FakeBackgroundMaintenanceService(
        {
            "enabled": True,
            "runtime_frontier_queue": _background_task_snapshot(
                name="runtime_frontier_queue", last_error="RuntimeError: failed"
            ),
        }
    )
    client = TestClient(
        build_api_application(background_maintenance_service=service)
    )

    response = client.get("/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert (
        payload["background_maintenance"]["runtime_frontier_queue"]["last_error"]
        == "RuntimeError: failed"
    )


@pytest.mark.parametrize(
    "governance_status",
    [
        {
            "plane": "governance",
            "state": "ready",
            "available": True,
            "ready": False,
            "degraded": True,
            "disabled": False,
            "error_kind": "ConnectionError",
        },
        {
            "plane": "governance",
            "state": "unavailable",
            "available": False,
            "ready": False,
            "degraded": False,
            "disabled": False,
            "error_kind": "RuntimeError",
        },
    ],
    ids=["degraded", "unavailable"],
)
def test_health_liveness_stays_ok_when_governance_is_not_ready(
    governance_status: dict[str, object],
) -> None:
    runtime = _FakeRuntimeManager(governance_status=governance_status)
    service = _FakeBackgroundMaintenanceService({"enabled": False})
    client = TestClient(
        build_api_application(
            runtime_manager=runtime,
            background_maintenance_service=service,
        )
    )

    response = client.get("/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["runtime_slots"]["execution"]["ready"] is True
    assert payload["runtime_slots"]["governance"] == governance_status


def test_lifespan_closes_runtime_when_post_start_setup_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _FakeRuntimeManager()

    def fail_setup(**_kwargs: object) -> object:
        raise RuntimeError("maintenance setup failed")

    monkeypatch.setattr(
        application_composition,
        "build_default_background_maintenance_service",
        fail_setup,
    )
    application = build_api_application(runtime_manager=runtime)

    with pytest.raises(RuntimeError, match="maintenance setup failed"):
        with TestClient(application):
            pass

    assert runtime.started == 1
    assert runtime.stopped == 1


def test_app_routes_expose_current_frontier_surface() -> None:
    paths = {route.path for route in app.router.routes}

    assert "/api/frontier/page" in paths
    assert "/api/frontier/summary" in paths
    assert "/api/frontier/{frontier_id}/suppress" in paths
    assert "/api/frontier/run-next" not in paths


def test_app_routes_keep_frontier_runtime_surface_small() -> None:
    paths = {route.path for route in app.router.routes}
    joined = "\n".join(paths)

    assert "/api/frontier/fast-feedback-policy" not in paths
    assert "/api/frontier/worker-tick" not in paths
    assert "/api/frontier/attempt-decision-evidence" not in paths
    assert "/api/frontier/attempts" not in joined
    assert "/api/generated-scripts/automation-requests" not in joined
