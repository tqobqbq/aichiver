from __future__ import annotations

import pytest
from unittest.mock import MagicMock
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aichiver.api.deps import db_session
from aichiver.api.authoring.policy import AuthoringPolicyUpdate, router
from aichiver.db.models import SiteAiAuthoringPolicy


@pytest.fixture
def client():
    row = SiteAiAuthoringPolicy(
        id=1,
        success_weight=5,
        failure_weight=1,
        thresholds=[50, 200, 500],
        global_notes_auto=True,
    )
    db = MagicMock()
    db.get.return_value = row
    db.execute.return_value.scalar_one.return_value = row

    def session():
        yield db

    app = FastAPI()
    app.include_router(router, prefix="/api/site-ai")
    app.dependency_overrides[db_session] = session
    with TestClient(app) as api:
        yield api


def test_policy_defaults_partial_updates_and_disabling_persist(client) -> None:
    initial = client.get("/api/site-ai/authoring-policy")
    assert initial.status_code == 200
    assert initial.json() == {
        "success_weight": 5,
        "failure_weight": 1,
        "thresholds": [50, 200, 500],
        "global_notes_auto": True,
    }
    response = client.patch(
        "/api/site-ai/authoring-policy",
        json={"thresholds": [50, 200], "global_notes_auto": False},
    )
    assert response.status_code == 200
    assert response.json() == {
        **initial.json(), "thresholds": [50, 200], "global_notes_auto": False,
    }
    assert client.get("/api/site-ai/authoring-policy").json() == response.json()
    disabled = client.patch("/api/site-ai/authoring-policy", json={"thresholds": []})
    assert disabled.status_code == 200
    assert disabled.json()["thresholds"] == []
    assert disabled.json()["global_notes_auto"] is False


@pytest.mark.parametrize("payload", [
    {"thresholds": [50, 50]},
    {"thresholds": [0]},
    {"thresholds": [-1]},
    {"thresholds": "invalid"},
    {"thresholds": None},
    {"thresholds": [2**31]},
    {"thresholds": [True]},
    {"thresholds": [1.5]},
    {"thresholds": ["50"]},
    {"thresholds": "50,200"},
    {"thresholds": 50},
    {"thresholds": True},
    {"success_weight": 0},
    {"success_weight": 2**31},
    {"failure_weight": -1},
    {"failure_weight": True},
    {"success_weight": "5"},
    {"success_weight": 1.5},
    {"global_notes_auto": "false"},
    {"global_notes_auto": None},
    {"revision": 3},
])
def test_invalid_policy_updates_do_not_change_stored_values(client, payload) -> None:
    initial = client.get("/api/site-ai/authoring-policy").json()
    response = client.patch("/api/site-ai/authoring-policy", json=payload)
    assert response.status_code == 422
    assert isinstance(response.json()["detail"], list)
    assert client.get("/api/site-ai/authoring-policy").json() == initial


@pytest.mark.parametrize("wire", [[50, 200], [], [2**31 - 1], list(range(1, 100))])
def test_thresholds_are_validated_as_integer_arrays(wire) -> None:
    request = AuthoringPolicyUpdate.model_validate({"thresholds": wire})
    assert request.thresholds == wire
    assert request.model_dump(exclude_unset=True) == {"thresholds": wire}
    assert AuthoringPolicyUpdate().model_dump(exclude_unset=True) == {}
    schema = AuthoringPolicyUpdate.model_json_schema()["properties"]["thresholds"]
    assert schema["anyOf"] == [
        {"type": "array", "items": {"type": "integer", "minimum": 1, "maximum": 2**31 - 1}},
        {"type": "null"},
    ]


@pytest.mark.parametrize("wire,message", [
    ([50, 50], "thresholds must be strictly increasing"),
    (None, "policy values must not be null"),
])
def test_invalid_thresholds_report_the_field_and_reason(client, wire, message) -> None:
    response = client.patch("/api/site-ai/authoring-policy", json={"thresholds": wire})
    assert response.status_code == 422
    error = response.json()["detail"][0]
    assert error["loc"] == ["body", "thresholds"]
    assert error["msg"] == f"Value error, {message}"
