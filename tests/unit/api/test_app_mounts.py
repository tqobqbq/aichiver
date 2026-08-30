from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from aichiver.api.app import create_app
from aichiver.application.learning.page_predictor import (
    DurablePageModelPredictor,
)
from aichiver.composition.api_application import app, build_api_application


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


def test_disabled_api_composition_does_not_serve_stale_page_predictions() -> None:
    application = build_api_application(runtime_manager=_FakeRuntimeManager())

    assert application.state.topic_page_model_predictor is None


def test_predicting_mode_api_composition_uses_a_durable_page_model_reader(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "aichiver.composition.api_application.load_topic_learning_policy",
        lambda: SimpleNamespace(mode=SimpleNamespace(predicts=True)),
    )

    application = build_api_application(runtime_manager=_FakeRuntimeManager())

    assert isinstance(
        application.state.topic_page_model_predictor,
        DurablePageModelPredictor,
    )


def test_health_liveness_reports_runtime_slots() -> None:
    runtime = _FakeRuntimeManager()
    client = TestClient(build_api_application(runtime_manager=runtime))

    response = client.get("/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["runtime_slots"] == runtime.status_snapshot()
    assert "background_maintenance" not in payload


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
    client = TestClient(
        build_api_application(
            runtime_manager=runtime,
        )
    )

    response = client.get("/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["runtime_slots"]["execution"]["ready"] is True
    assert payload["runtime_slots"]["governance"] == governance_status


def test_lifespan_closes_runtime_when_post_start_setup_fails() -> None:
    runtime = _FakeRuntimeManager()

    def fail_setup(_runtime: object) -> object:
        raise RuntimeError("runtime binding failed")

    application = create_app(
        runtime_manager=runtime,
        runtime_binding_factory=fail_setup,
    )

    with pytest.raises(RuntimeError, match="runtime binding failed"):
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
