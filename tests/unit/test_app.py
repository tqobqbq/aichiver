from __future__ import annotations

import asyncio
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from aichiver.app import AppResources, create_serve_application
from aichiver.config import require_single_worker


class _Resources:
    def __init__(self, events: list[str], *, fail_start: bool = False) -> None:
        self.events = events
        self.coordinator = SimpleNamespace(start=self.start)
        self.fail_start = fail_start
        self.console_only = False

    def start(self) -> None:
        self.events.append("coordinator:start")
        if self.fail_start:
            raise RuntimeError("coordinator unavailable")

    def close(self) -> None:
        self.events.append("resources:close")

    def status_snapshot(self):
        return {}


def test_only_lifespan_builds_and_shares_the_application_resources() -> None:
    events: list[str] = []
    resources = _Resources(events)

    def build():
        events.append("resources:build")
        return resources

    app = create_serve_application(resources_factory=build)
    assert events == []

    with TestClient(app) as client:
        assert events == ["resources:build", "coordinator:start"]
        assert app.state.resources is resources
        assert client.get("/health").json()["status"] == "ok"
    assert events == ["resources:build", "coordinator:start", "resources:close"]
    assert app.state.resources is None


def test_failed_coordinator_start_closes_the_allocated_resources() -> None:
    events: list[str] = []
    app = create_serve_application(resources_factory=lambda: _Resources(events, fail_start=True))
    with pytest.raises(RuntimeError, match="coordinator unavailable"):
        with TestClient(app):
            pass
    assert events == ["coordinator:start", "resources:close"]
    assert app.state.resources is None


def test_console_only_lifespan_stops_admission_without_starting_workers() -> None:
    events: list[str] = []
    resources = _Resources(events)
    resources.console_only = True
    resources.coordinator.request_stop = lambda: events.append("coordinator:stop")
    resources.workflow = SimpleNamespace(request_stop=lambda: events.append("workflow:stop"))
    app = create_serve_application(resources_factory=lambda: resources)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert events == ["coordinator:stop", "workflow:stop"]
    assert events == ["coordinator:stop", "workflow:stop", "resources:close"]


@pytest.mark.parametrize("method,path", [
    ("POST", "/api/topic-review/llm-labels/batch"),
    ("POST", "/api/operator/topic/run"),
    ("POST", "/api/site-ai/jobs/1/resume"),
    ("POST", "/api/site-ai/llm-config/api/tasks/task/retry"),
    ("POST", "/api/site-ai/llm-config/api/tasks/task/cancel"),
    ("PATCH", "/api/site-ai/llm-config/api/tasks/task"),
    ("GET", "/frontend/1/"),
])
def test_console_only_rejects_execution_before_handlers(method, path) -> None:
    from aichiver.api.app import create_app
    from aichiver.config import Settings

    app = create_app(settings=Settings(console_only=True, enforce_write_origin=False))
    with TestClient(app) as client:
        assert client.get("/health", headers={"host": "arbitrary-frp.example"}).status_code == 200
        response = client.request(method, path)
        assert response.status_code == 503
        assert response.json()["detail"].startswith("console_only:")


def test_console_only_allows_llm_configuration_save_and_command_preview(monkeypatch) -> None:
    from aichiver.api.app import create_app
    from aichiver.api.deps import db_session
    from aichiver.authoring.execution import SceneExecutor
    from aichiver.authoring.execution_policy import ExecutionPolicyRepository, default_execution_policy
    from aichiver.config import Settings

    policy = default_execution_policy()
    calls = []
    monkeypatch.setattr(ExecutionPolicyRepository, "read", lambda self, db, *, lock=False: policy)
    monkeypatch.setattr(ExecutionPolicyRepository, "save", lambda self, db, value: calls.append(value) or value)
    app = create_app(settings=Settings(_env_file=None, console_only=True, enforce_write_origin=False))
    app.state.resources = SimpleNamespace(
        console_only=True, authoring=SimpleNamespace(executor=SceneExecutor(lambda: policy)),
    )
    app.dependency_overrides[db_session] = lambda: SimpleNamespace(commit=lambda: calls.append("commit"))
    with TestClient(app, base_url="https://frp.example") as client:
        assert client.get("/api/site-ai/llm-config/panel.js").status_code == 200
        assert client.get("/api/site-ai/llm-config/ui.js").status_code == 200
        assert client.get("/api/site-ai/llm-config/ui.css").status_code == 200
        loaded = client.get("/api/site-ai/llm-config/api/config")
        assert loaded.status_code == 200
        data = loaded.json()
        assert data["features"]["records"] is True
        assert data["features"]["run_control"] is False
        assert data["providers"]
        cfg = data["configuration"]
        cfg["profiles"][0]["model"] = "edited-while-stopped"
        response = client.put(
            "/api/site-ai/llm-config/api/config",
            json={"configuration": cfg, "scene_extras": data["scene_extras"]},
        )
        assert response.status_code == 200
        assert response.json()["configuration"]["profiles"][0]["model"] == "edited-while-stopped"
        assert calls[0].configuration.profiles[0].model == "edited-while-stopped"
        assert calls[1] == "commit"
        preview = client.post(
            "/api/site-ai/llm-config/api/preview",
            json={
                "profile": cfg["profiles"][0],
                "request": {"prompt": "hello", "cwd": ".", "output_mode": "text", "session_mode": "new"},
            },
        )
        assert preview.status_code == 200
        assert "shell_command" in preview.json()
        calls_listing = client.get("/api/site-ai/llm-config/api/calls")
        assert calls_listing.status_code == 200
        call_map = {item["name"]: item for item in calls_listing.json()["calls"]}
        assert {
            "discovery",
            "initial_generation",
            "validation_repair",
            "activation_repair",
            "manual_repair",
            "runtime_diagnosis",
            "package_zero",
            "manual_labels",
            "auto_labels",
        } <= set(call_map)
        assert call_map["manual_labels"]["system"]["parts"][0]["shared_with"] == [
            {"name": "auto_labels", "label": "自动抽样页面标注"}
        ]
        p0_preview = client.post(
            "/api/site-ai/llm-config/api/calls/package_zero/preview",
            json={"cwd": ".", "use_placeholders": True},
        )
        assert p0_preview.status_code == 200
        assert p0_preview.json()["effective_scene"] == "runtime_diagnosis"
        assert client.post("/api/operator/topic/run", json={}).status_code == 503


def test_console_only_allows_post_archive_replay_without_executing_crawls() -> None:
    from aichiver.api.app import create_app
    from aichiver.config import Settings

    app = create_app(settings=Settings(_env_file=None, console_only=True))

    @app.post("/replay/render/replay-probe")
    def replay_probe():
        return {"saved_response": True}

    with TestClient(app) as client:
        assert client.post("/replay/render/replay-probe", content="saved request body").json() == {"saved_response": True}
        assert client.post("/api/archive/captures", json={}).status_code == 503


def test_resource_shutdown_stops_label_admission_before_cancellation_and_joins_before_learning_close():
    events = []

    def resource(name, *methods):
        return SimpleNamespace(**{
            method: lambda method=method: events.append(f'{name}:{method}')
            for method in methods
        })

    resources = AppResources(
        engine=resource('engine', 'dispose'), session_factory=lambda: None,
        leadership=resource('leadership', 'close'),
        package_runtime=resource('package', 'close'), frontend_runtime=None,
        frontier_runner=None, periodic_runner=None, capture_requests=None,
        learning=resource('learning', 'close'), authoring=resource('authoring', 'close'),
        authoring_preflight={}, workflow=resource('workflow', 'request_stop', 'close'),
        console=None, coordinator=resource('coordinator', 'request_stop', 'stop'),
        script_resources=resource('scripts', 'close'), topic_review=None,
        label_sampler=resource('stream', 'request_stop', 'close'),
        topic_page_label_provider=resource('provider', 'close'),
    )
    resources.close()
    resources.close()
    assert events[:4] == [
        'coordinator:request_stop', 'workflow:request_stop', 'stream:request_stop', 'provider:close',
    ]
    assert events.index('stream:close') < events.index('learning:close')
    assert events.index('learning:close') < events.index('engine:dispose')
    assert events.count('stream:close') == events.count('provider:close') == 1


def test_cancelled_start_waits_for_the_builder_and_closes_its_resources() -> None:
    started = Event()
    finish = Event()
    events: list[str] = []

    def build():
        started.set()
        assert finish.wait(5)
        return _Resources(events)

    async def exercise():
        app = create_serve_application(resources_factory=build)
        lifespan = app.router.lifespan_context(app)
        task = asyncio.create_task(lifespan.__aenter__())
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert app.state.resources is None

    asyncio.run(exercise())
    assert events == ["resources:close"]


@pytest.mark.parametrize("variable", ["WEB_CONCURRENCY", "UVICORN_WORKERS"])
@pytest.mark.parametrize("workers", ["0", "2", "8"])
def test_deployment_refuses_multiple_or_zero_workers(monkeypatch, variable, workers) -> None:
    monkeypatch.setenv(variable, workers)
    with pytest.raises(ValueError, match="exactly one"):
        require_single_worker()


def test_absent_learning_policy_disables_gated_sweep_without_blocking_startup() -> None:
    from aichiver.app import _frontier_policy

    assert _frontier_policy(None) == {}


def test_resource_status_snapshot_contains_only_live_components() -> None:
    resources = SimpleNamespace(
        console_only=False,
        package_runtime=SimpleNamespace(status_snapshot=lambda: {"runs": []}),
        coordinator=SimpleNamespace(status_snapshot=lambda: {"accepting": True}),
        learning=SimpleNamespace(status_snapshot=lambda: {"mode": "disabled"}),
    )
    assert AppResources.status_snapshot(resources) == {
        "console_only": False,
        "package_runtime": {"runs": []},
        "coordinator": {"accepting": True},
        "learning": {"mode": "disabled"},
    }


def test_product_routes_are_narrow_and_no_generic_runtime_rpc_exists() -> None:
    app = create_serve_application(resources_factory=lambda: _Resources([]))
    paths = set(app.openapi()["paths"])
    assert {"/api/operator/topic/seed", "/api/operator/topic/run", "/api/operator/periodic/run"} <= paths
    assert "/api/archive/captures" in paths
    assert not any("/commands/" in path or "runtime/call" in path for path in paths)
