from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from aichiver.api.app import create_app
from aichiver.api.deps import db_session
from aichiver.packages.console.queries import RowPage


def _client(service: MagicMock) -> TestClient:
    app = create_app()
    app.state.resources = SimpleNamespace(console=service, workflow=None)
    app.dependency_overrides[db_session] = lambda: object()
    return TestClient(app, headers={"Origin": "http://localhost:8000"})


def test_package_reads_remain_available_without_authoring() -> None:
    service = MagicMock()
    service.list_packages.return_value = RowPage(rows=[], has_more=False, next_id=None)

    with _client(service) as client:
        response = client.get("/api/site-ai/packages")

    assert response.status_code == 200
    assert response.json() == {
        "items": [],
        "has_more": False,
        "next_cursor": None,
    }


def test_candidate_approval_and_interactive_preview_routes_are_absent() -> None:
    from aichiver.api.inventory import route_inventory

    inventory = route_inventory(create_app())
    assert "/jobs/{job_id}/review" not in inventory
    assert "/jobs/{job_id}/candidate/preview" not in inventory
    with _client(MagicMock()) as client:
        path = "/api/site-ai/jobs/7/candidate/preview/" + "a" * 40 + "/"
        assert client.get(path, headers={"Origin": "null"}).status_code == 403
