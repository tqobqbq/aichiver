from __future__ import annotations

from contextlib import asynccontextmanager
from fastapi.testclient import TestClient

from aichiver.api.app import create_app


def test_spa_routes_refresh_without_swallowing_api_or_render_paths() -> None:
    client = TestClient(create_app())

    page = client.get("/archive", headers={"host": "localhost:8000"})
    missing_api = client.get("/api/does-not-exist", headers={"host": "localhost:8000"})
    missing_render = client.get("/render", headers={"host": "localhost:8000"})

    assert page.status_code == 200
    assert "Aichiver Operations" in page.text
    assert missing_api.status_code == 404
    assert missing_api.headers["content-type"].startswith("application/json")
    assert missing_render.status_code == 404


def test_replay_origin_exposes_only_render_namespace() -> None:
    client = TestClient(create_app())

    for path in ("/", "/archive", "/api/readiness", "/health", "/assets/missing.js"):
        response = client.get(path, headers={"host": "replay.localhost:8000"})
        assert response.status_code == 404, path
        assert response.json() == {"detail": "not found"}


def test_app_factory_uses_the_explicit_lifespan() -> None:
    events = []

    @asynccontextmanager
    async def lifespan(_app):
        events.append("start")
        yield
        events.append("stop")

    with TestClient(create_app(lifespan=lifespan)) as client:
        assert client.get("/health").status_code == 200
        assert events == ["start"]

    assert events == ["start", "stop"]
