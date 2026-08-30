from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from aichiver.api.deps import db_session
from aichiver.api.routes.site_ai import router
from aichiver.api.routes.site_ai.dependencies import console_service as _console_service


class _RuntimeManager:
    def require_authoring(self) -> object:
        raise RuntimeError("provider unavailable")

    def require_governance(self) -> object:
        return SimpleNamespace(console=object())


def _client(service: MagicMock) -> TestClient:
    app = FastAPI()
    app.state.runtime_manager = _RuntimeManager()
    app.include_router(router)
    app.dependency_overrides[db_session] = lambda: object()
    app.dependency_overrides[_console_service] = lambda: service
    return TestClient(app)


def test_package_reads_remain_available_without_authoring() -> None:
    service = MagicMock()
    service.list_packages.return_value = SimpleNamespace(
        payload=lambda: {"items": [], "has_more": False},
        next_id=None,
    )

    with _client(service) as client:
        response = client.get("/api/site-ai/packages")

    assert response.status_code == 200
    assert response.json() == {
        "items": [],
        "has_more": False,
        "next_cursor": None,
    }


def test_generation_command_reports_authoring_unavailable() -> None:
    service = MagicMock()

    with _client(service) as client:
        response = client.post(
            "/api/site-ai/jobs",
            json={"apex_domain_id": 1, "operation": "select"},
        )

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Site-AI package generation unavailable"
    }
    service.start_job.assert_not_called()


def test_non_generation_review_remains_available_without_authoring() -> None:
    service = MagicMock()
    service.review_job.return_value = {"state": "rejected"}

    with _client(service) as client:
        response = client.post(
            "/api/site-ai/jobs/7/review",
            json={
                "action": "reject",
                "expected_review_epoch": 2,
                "expected_candidate_commit_oid": "a" * 40,
            },
        )

    assert response.status_code == 202
    assert response.json() == {"state": "rejected"}


def test_modify_review_reports_authoring_unavailable() -> None:
    service = MagicMock()

    with _client(service) as client:
        response = client.post(
            "/api/site-ai/jobs/7/review",
            json={
                "action": "modify",
                "expected_review_epoch": 2,
                "expected_candidate_commit_oid": "a" * 40,
                "instruction": "revise",
            },
        )

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Site-AI package generation unavailable"
    }
    service.review_job.assert_not_called()
