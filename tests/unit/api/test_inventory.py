from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, FastAPI

from aichiver.api.app import create_app
from aichiver.api.inventory import route_inventory
from aichiver.config import Settings

ROOT = Path(__file__).resolve().parents[3]


def test_committed_route_inventory_matches_all_mounted_routes() -> None:
    committed = (ROOT / "docs/api-route-inventory.md").read_text(encoding="utf-8")

    assert committed == route_inventory(create_app())


def test_inventory_lists_each_method_under_its_effective_nested_path() -> None:
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    parent = APIRouter(prefix="/operator")
    child = APIRouter()

    @child.api_route("/status", methods=["POST", "GET"], include_in_schema=False)
    def status():
        return {}

    parent.include_router(child, prefix="/archive")
    app.include_router(parent, prefix="/api")
    app.include_router(child, prefix="/alternate")

    assert route_inventory(app).endswith(
        "```text\n"
        "GET    /alternate/status\n"
        "POST   /alternate/status\n"
        "GET    /api/operator/archive/status\n"
        "POST   /api/operator/archive/status\n"
        "```\n"
    )


def test_mounted_routes_are_inspected_under_explicit_settings(monkeypatch) -> None:
    def unexpected_settings_load():
        raise AssertionError("route inspection must use its explicit configuration")

    monkeypatch.setattr("aichiver.api.app.get_settings", unexpected_settings_load)
    app = create_app(settings=Settings(app_name="Route inspection", _env_file=None))

    assert app.state.resources is None
    assert app.openapi()["info"]["title"] == "Route inspection"
    assert "\nPOST   /api/archive/captures\n" in route_inventory(app)
