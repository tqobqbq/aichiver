from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aichiver.api.deps import db_session
from aichiver.api.routes.site_ai import router
from aichiver.api.routes.site_ai.dependencies import console_service
from aichiver.site_ai.console.errors import (
    ConsoleConflict,
    ConsoleInvalidRequest,
    ConsoleNotFound,
)

MANIFEST_SHA256 = "a" * 64
CANDIDATE_SHA256 = "b" * 64


class _Service:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[tuple[str, object, dict[str, object]]] = []

    def inspect_knowledge_proposal(
        self,
        db: object,
        **values: object,
    ) -> dict[str, object]:
        self._record("inspect", db, values)
        return _proposal_response()

    def promote_knowledge_proposal(
        self,
        db: object,
        **values: object,
    ) -> dict[str, object]:
        self._record("promote", db, values)
        return _promotion_receipt()

    def _record(
        self,
        operation: str,
        db: object,
        values: dict[str, object],
    ) -> None:
        if self.error is not None:
            raise self.error
        self.calls.append((operation, db, values))


def _client(service: _Service) -> tuple[TestClient, object]:
    session = object()
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[db_session] = lambda: session
    app.dependency_overrides[console_service] = lambda: service
    return TestClient(app), session


def test_inspect_forwards_the_exact_identity_and_returns_the_exact_wire() -> None:
    service = _Service()
    client, session = _client(service)
    try:
        response = client.get(
            "/api/site-ai/jobs/7/knowledge-proposal",
            params={
                "apex_domain_id": 11,
                "candidate_commit_oid": "opaque/non-hex-commit",
                "review_epoch": 3,
                "expected_manifest_sha256": MANIFEST_SHA256,
            },
        )
    finally:
        client.close()

    assert response.status_code == 200
    assert response.json() == _proposal_response()
    assert response.headers["cache-control"] == "no-store"
    operation, observed_session, values = service.calls.pop()
    assert operation == "inspect"
    assert observed_session is session
    assert values == {
        "job_id": 7,
        "apex_domain_id": 11,
        "candidate_commit_oid": "opaque/non-hex-commit",
        "review_epoch": 3,
        "expected_manifest_sha256": MANIFEST_SHA256,
    }


def test_promotion_forwards_every_reviewed_cas_field_and_returns_the_receipt() -> None:
    service = _Service()
    client, session = _client(service)
    body = {
        "apex_domain_id": 11,
        "candidate_commit_oid": "opaque/non-hex-commit",
        "review_epoch": 3,
        "manifest_sha256": MANIFEST_SHA256,
        "candidate_path": "principles/candidate.md",
        "candidate_sha256": CANDIDATE_SHA256,
        "approved_path": "reviewed/topic.md",
        "reviewed_content": "human reviewed knowledge\n",
        "expected_approved_sha256": None,
        "reviewed_generic_attestation": True,
    }
    try:
        response = client.post(
            "/api/site-ai/jobs/7/knowledge-proposal/promote",
            json=body,
        )
    finally:
        client.close()

    assert response.status_code == 200
    assert response.json() == _promotion_receipt()
    operation, observed_session, values = service.calls.pop()
    assert operation == "promote"
    assert observed_session is session
    assert values == {"job_id": 7, **body}


@pytest.mark.parametrize(
    ("error", "status_code"),
    [
        (ConsoleConflict("stale review identity"), 409),
        (ConsoleInvalidRequest("invalid promotion"), 400),
        (ConsoleNotFound("job not found"), 404),
    ],
)
def test_knowledge_routes_map_console_failures(
    error: Exception,
    status_code: int,
) -> None:
    client, _session = _client(_Service(error=error))
    try:
        response = client.get(
            "/api/site-ai/jobs/7/knowledge-proposal",
            params={
                "apex_domain_id": 11,
                "candidate_commit_oid": "opaque/non-hex-commit",
                "review_epoch": 3,
            },
        )
    finally:
        client.close()

    assert response.status_code == status_code
    assert response.json() == {"detail": str(error)}


def _proposal_response() -> dict[str, Any]:
    return {
        "profile": "aichiver-site-ai-knowledge-proposal-v1",
        "job_id": 7,
        "apex_domain_id": 11,
        "candidate_commit_oid": "opaque/non-hex-commit",
        "review_epoch": 3,
        "manifest_sha256": MANIFEST_SHA256,
        "captured_at": "2026-08-24T12:00:00+00:00",
        "topics": [
            {
                "candidate_path": "principles/candidate.md",
                "candidate_sha256": CANDIDATE_SHA256,
                "content": "candidate knowledge\n",
                "suggested_approved_path": "principles/candidate.md",
                "expected_approved_sha256": None,
                "promoted": False,
            }
        ],
        "requires_explicit_promotion": True,
    }


def _promotion_receipt() -> dict[str, Any]:
    return {
        "profile": "aichiver-site-ai-knowledge-promotion-v1",
        "promoted_at": "2026-08-24T12:01:00+00:00",
        "job_id": 7,
        "apex_domain_id": 11,
        "candidate_commit_oid": "opaque/non-hex-commit",
        "review_epoch": 3,
        "manifest_sha256": MANIFEST_SHA256,
        "candidate_path": "principles/candidate.md",
        "candidate_sha256": CANDIDATE_SHA256,
        "approved_path": "reviewed/topic.md",
        "previous_approved_sha256": None,
        "approved_sha256": "c" * 64,
        "approved_bytes": 25,
        "reviewed_generic_attestation": True,
    }
