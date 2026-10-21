from __future__ import annotations

import asyncio
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from aichiver.app import AppResources, create_serve_application, require_single_worker


class _Resources:
    def __init__(self, events: list[str], *, fail_start: bool = False) -> None:
        self.events = events
        self.coordinator = SimpleNamespace(start=self.start)
        self.fail_start = fail_start

    def start(self) -> None:
        self.events.append("coordinator:start")
        if self.fail_start:
            raise RuntimeError("coordinator unavailable")

    def close(self) -> None:
        self.events.append("resources:close")

    def status_snapshot(self):
        return {"state": "ready"}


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
        stream_learning=resource('stream', 'request_stop', 'close'),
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


def test_product_routes_are_narrow_and_no_generic_runtime_rpc_exists() -> None:
    app = create_serve_application(resources_factory=lambda: _Resources([]))
    paths = set(app.openapi()["paths"])
    assert {"/api/operator/topic/seed", "/api/operator/topic/run", "/api/operator/periodic/run"} <= paths
    assert "/api/archive/captures" in paths
    assert not any("/commands/" in path or "runtime/call" in path for path in paths)
