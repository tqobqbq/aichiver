from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aichiver.api.authoring.notes import router
from aichiver.authoring.global_notes import GlobalNotesReview, read_shared_global_notes


@pytest.fixture
def notes_api(tmp_path):
    shared = tmp_path / "global-notes.md"
    shared.write_text("Original notes\n", encoding="utf-8")
    owner = SimpleNamespace(
        pending_global_notes_reviews={
            (7, "turn-one"): GlobalNotesReview(
                tmp_path, "Original notes\n", "First edit\n"
            ),
            (7, "turn-two"): GlobalNotesReview(
                tmp_path, "Original notes\n", "Second edit\n"
            ),
        },
        global_notes_reviews_lock=Lock(),
    )
    app = FastAPI()
    app.include_router(router, prefix="/api/site-ai")
    app.state.resources = SimpleNamespace(authoring=owner)
    with TestClient(app) as client:
        yield client, owner, tmp_path


def test_notes_reviews_do_not_require_job_state_or_database(notes_api) -> None:
    client, owner, shared_root = notes_api
    response = client.get("/api/site-ai/global-notes/reviews")
    assert response.status_code == 200
    assert response.json() == {
        "items": [
            {"job_id": job_id, "turn_id": turn_id, "diff": review.diff}
            for (job_id, turn_id), review in owner.pending_global_notes_reviews.items()
        ]
    }

    approved = client.post(
        "/api/site-ai/global-notes/reviews/approve",
        json={
            "job_id": 7,
            "turn_id": "turn-one",
        },
    )
    assert approved.status_code == 200
    assert approved.json() == {
        "job_id": 7,
        "turn_id": "turn-one",
        "decision": "approved",
        "changed": True,
    }
    assert read_shared_global_notes(shared_root) == "First edit\n"
    assert (7, "turn-one") not in owner.pending_global_notes_reviews

    rejected = client.post(
        "/api/site-ai/global-notes/reviews/reject",
        json={
            "job_id": 7,
            "turn_id": "turn-two",
        },
    )
    assert rejected.status_code == 200
    assert rejected.json()["decision"] == "rejected"
    assert rejected.json()["changed"] is False
    assert read_shared_global_notes(shared_root) == "First edit\n"
    assert client.get("/api/site-ai/global-notes/reviews").json() == {"items": []}


def test_approval_is_last_writer_wins_and_preserves_complete_text(notes_api) -> None:
    client, owner, shared_root = notes_api
    content = "完整共享笔记\n" * 10000
    owner.pending_global_notes_reviews[(7, "turn-one")].after = content
    (shared_root / "global-notes.md").write_text(
        "Concurrent update\n", encoding="utf-8"
    )
    response = client.post(
        "/api/site-ai/global-notes/reviews/approve",
        json={
            "job_id": 7,
            "turn_id": "turn-one",
        },
    )
    assert response.status_code == 200
    assert read_shared_global_notes(shared_root) == content


def test_concurrent_decisions_apply_once(notes_api) -> None:
    client, owner, _shared_root = notes_api

    def approve():
        return client.post(
            "/api/site-ai/global-notes/reviews/approve",
            json={
                "job_id": 7,
                "turn_id": "turn-one",
            },
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        statuses = list(executor.map(lambda _: approve(), range(2)))
    assert sorted(statuses) == [200, 404]
    assert (7, "turn-two") in owner.pending_global_notes_reviews


@pytest.mark.parametrize(
    "payload",
    [
        {"job_id": 7, "turn_id": "turn-one", "manifest_sha256": "unused"},
        {"job_id": True, "turn_id": "turn-one"},
        {"job_id": 7, "turn_id": ""},
        {"job_id": 7},
    ],
)
def test_review_identity_is_only_job_and_turn(notes_api, payload) -> None:
    client, owner, _shared_root = notes_api
    assert (
        client.post(
            "/api/site-ai/global-notes/reviews/approve", json=payload
        ).status_code
        == 422
    )
    assert len(owner.pending_global_notes_reviews) == 2
