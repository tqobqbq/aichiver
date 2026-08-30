from __future__ import annotations

from fastapi.testclient import TestClient

from aichiver.composition.api_application import build_api_application


class _Runtime:
    def __init__(self) -> None:
        self.started = 0
        self.stopped = 0

    async def start(self) -> None:
        self.started += 1

    async def stop(self) -> None:
        self.stopped += 1

    def require_execution(self) -> None:
        return None

    def status_snapshot(self) -> dict[str, object]:
        return {"execution": {"available": True, "ready": True}}


def _app():
    runtime = _Runtime()
    app = build_api_application(runtime_manager=runtime)
    return app, runtime


def test_spa_routes_refresh_without_swallowing_api_or_render_paths() -> None:
    app, _maintenance = _app()
    client = TestClient(app)

    page = client.get("/archive", headers={"host": "localhost:8000"})
    missing_api = client.get("/api/does-not-exist", headers={"host": "localhost:8000"})
    missing_render = client.get("/render", headers={"host": "localhost:8000"})

    assert page.status_code == 200
    assert "Aichiver Operations" in page.text
    assert missing_api.status_code == 404
    assert missing_api.headers["content-type"].startswith("application/json")
    assert missing_render.status_code == 404


def test_replay_origin_exposes_only_render_namespace() -> None:
    app, _maintenance = _app()
    client = TestClient(app)

    for path in ("/", "/archive", "/api/readiness", "/health", "/assets/missing.js"):
        response = client.get(path, headers={"host": "replay.localhost:8000"})
        assert response.status_code == 404, path
        assert response.json() == {"detail": "not found"}


def test_app_lifespan_starts_and_stops_runtime() -> None:
    app, runtime = _app()

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        assert runtime.started == 1

    assert runtime.stopped == 1
