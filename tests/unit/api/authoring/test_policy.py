from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from aichiver.api.deps import db_session
from aichiver.api.authoring.policy import router
from aichiver.db.models import SiteAiAuthoringPolicy


@pytest.fixture
def client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SiteAiAuthoringPolicy.__table__.create(engine)
    with Session(engine) as db:
        db.add(SiteAiAuthoringPolicy(
            id=1,
            success_weight=5,
            failure_weight=1,
            thresholds="50,200,500",
            global_notes_auto=True,
        ))
        db.commit()

    def session():
        with Session(engine) as db:
            yield db

    app = FastAPI()
    app.include_router(router, prefix="/api/site-ai")
    app.dependency_overrides[db_session] = session
    with TestClient(app) as api:
        yield api
    engine.dispose()


def test_policy_defaults_partial_updates_and_disabling_persist(client) -> None:
    initial = client.get("/api/site-ai/authoring-policy")
    assert initial.status_code == 200
    assert initial.json() == {
        "success_weight": 5,
        "failure_weight": 1,
        "thresholds": "50,200,500",
        "global_notes_auto": True,
    }
    response = client.patch(
        "/api/site-ai/authoring-policy",
        json={"thresholds": " 50, 200 ", "global_notes_auto": False},
    )
    assert response.status_code == 200
    assert response.json() == {
        **initial.json(), "thresholds": "50,200", "global_notes_auto": False,
    }
    assert client.get("/api/site-ai/authoring-policy").json() == response.json()
    disabled = client.patch("/api/site-ai/authoring-policy", json={"thresholds": ""})
    assert disabled.status_code == 200
    assert disabled.json()["thresholds"] == ""
    assert disabled.json()["global_notes_auto"] is False


@pytest.mark.parametrize("payload", [
    {"thresholds": "50,50"},
    {"thresholds": "0"},
    {"thresholds": "-1"},
    {"thresholds": "invalid"},
    {"thresholds": None},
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
    assert client.get("/api/site-ai/authoring-policy").json() == initial
