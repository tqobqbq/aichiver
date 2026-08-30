from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI

from aichiver.api.inventory import build_route_inventory, route_inventory_markdown
from aichiver.composition.api_application import build_api_application

ROOT = Path(__file__).resolve().parents[3]


def test_build_route_inventory_uses_mounted_routes_as_truth() -> None:
    app = FastAPI()

    @app.get("/api/readiness", tags=["readiness"])
    def readiness():
        return {}

    @app.post("/api/captures", tags=["captures"])
    def captures():
        return {}

    @app.get("/api/plugin/status", tags=["plugin"])
    def plugin():
        return {}

    @app.get("/api/auth/debug", tags=["auth"])
    def auth_debug():
        return {}

    items = build_route_inventory(app)

    assert {
        "path": "/api/readiness",
        "methods": ["GET"],
        "name": "readiness",
        "endpoint": "readiness",
        "tags": ["readiness"],
        "readiness": "operator",
    } in items
    assert any(item["path"] == "/api/captures" and item["readiness"] == "stable" for item in items)
    assert any(item["path"] == "/api/plugin/status" and item["readiness"] == "experimental" for item in items)
    assert any(item["path"] == "/api/auth/debug" and item["readiness"] == "internal" for item in items)


def test_route_inventory_markdown_renders_table() -> None:
    markdown = route_inventory_markdown(
        [
            {
                "path": "/api/readiness",
                "methods": ["GET"],
                "tags": ["readiness"],
                "readiness": "operator",
                "endpoint": "readiness",
            }
        ]
    )

    assert "| GET | /api/readiness | readiness | operator | readiness |" in markdown


def test_committed_route_inventory_matches_all_mounted_routes() -> None:
    committed = (ROOT / "docs/api-route-inventory.md").read_text(encoding="utf-8")
    generated = route_inventory_markdown(
        build_route_inventory(build_api_application())
    )

    assert committed == generated
