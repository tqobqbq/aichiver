from __future__ import annotations

import pytest

from aichiver.db.models import ApexDomain, LlmJob, SiteAiPackage


def test_delete_endpoint_durably_fences_and_returns_async_receipt(api) -> None:
    client, db, _console = api
    apex = db.get(ApexDomain, 1)
    apex.site_ai_package_id = 1
    db.commit()

    response = client.post(
        "/api/site-ai/packages/1/delete",
        json={"replacements": {"1": 0}},
    )

    assert response.status_code == 202
    receipt = response.json()
    assert receipt["state"] == "fencing"
    package = db.get(SiteAiPackage, 1)
    job = db.get(LlmJob, receipt["job_id"])
    db.refresh(apex)
    assert package.is_active is False
    assert job.operation == "delete"
    assert job.review_instruction == '{"1":0}'
    assert apex.site_ai_package_id == 1
    assert apex.pending_site_ai_package_id is None
    assert apex.site_ai_package_waiting is False


def test_delete_endpoint_is_idempotent_and_can_refine_fencing_intent(api) -> None:
    client, db, _console = api
    db.add(
        SiteAiPackage(id=2, is_active=True, current_commit_oid="package-2-commit")
    )
    db.get(ApexDomain, 1).site_ai_package_id = 1
    db.commit()

    first = client.post(
        "/api/site-ai/packages/1/delete",
        json={"replacements": {}},
    )
    second = client.post(
        "/api/site-ai/packages/1/delete",
        json={"replacements": {"1": 2}},
    )

    assert first.status_code == 202
    assert second.status_code == 202
    assert second.json()["job_id"] == first.json()["job_id"]
    assert db.query(LlmJob).count() == 1
    assert db.get(LlmJob, first.json()["job_id"]).review_instruction == '{"1":2}'


def test_delete_endpoint_rejects_default_missing_and_invalid_targets(api) -> None:
    client, db, _console = api

    immutable = client.post(
        "/api/site-ai/packages/0/delete",
        json={"replacements": {}},
    )
    missing = client.post(
        "/api/site-ai/packages/99/delete",
        json={"replacements": {}},
    )
    self_replacement = client.post(
        "/api/site-ai/packages/1/delete",
        json={"replacements": {"1": 1}},
    )

    assert immutable.status_code == 409
    assert missing.status_code == 404
    assert self_replacement.status_code == 409
    assert db.get(SiteAiPackage, 0).is_active is True
    assert db.get(SiteAiPackage, 1).is_active is True
    assert db.query(LlmJob).count() == 0


@pytest.mark.parametrize(
    "replacements",
    [
        {str(-(1 << 31) - 1): 0},
        {str(1 << 31): 0},
        {"01": 0},
        {"true": 0},
        {"1": -(1 << 31) - 1},
        {"1": 1 << 31},
        {"1": True},
    ],
)
def test_delete_replacement_map_is_strictly_typed(api, replacements) -> None:
    client, db, _console = api

    response = client.post(
        "/api/site-ai/packages/1/delete",
        json={"replacements": replacements},
    )

    assert response.status_code == 422
    assert db.query(LlmJob).count() == 0
    assert db.get(SiteAiPackage, 1).is_active is True
