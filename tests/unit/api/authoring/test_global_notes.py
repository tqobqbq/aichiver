from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aichiver.api.authoring.notes import router
from aichiver.authoring.global_notes import GlobalNotesError, GlobalNotesReview, read_shared_global_notes
from aichiver.authoring.service import AuthoringService


@pytest.fixture
def notes_api(tmp_path):
    shared = tmp_path / "global-notes.md"
    shared.write_text("Original notes\n", encoding="utf-8")
    owner = AuthoringService(
        session_scope=lambda: pytest.fail("notes review must not use the database"),
        exports=None, selection_root=tmp_path / "selection", run_root=tmp_path / "runs",
        authoring_cgroup_root=tmp_path / "cgroup", direct_capabilities=None, executor=None,
        authoring_subject=None, preflight={"status": "not_ready"},
    )
    owner.pending_global_notes_reviews.update({
        (7, "turn-one"): GlobalNotesReview(tmp_path, "Original notes\n", "First edit\n"),
        (7, "turn-two"): GlobalNotesReview(tmp_path, "Original notes\n", "Second edit\n"),
    })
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
            {"job_id": job_id, "turn_id": turn_id, "diff": review.diff, "conflicted": False, "revision": 0}
            for (job_id, turn_id), review in owner.pending_global_notes_reviews.items()
        ]
    }

    approved = client.post(
        "/api/site-ai/global-notes/reviews/approve",
        json={
            "job_id": 7,
            "turn_id": "turn-one",
            "expected_revision": 0,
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
            "expected_revision": 0,
        },
    )
    assert rejected.status_code == 200
    assert rejected.json()["decision"] == "rejected"
    assert rejected.json()["changed"] is False
    assert read_shared_global_notes(shared_root) == "First edit\n"
    assert client.get("/api/site-ai/global-notes/reviews").json() == {"items": []}


def test_stale_approval_keeps_candidate_and_refreshes_review_diff(notes_api) -> None:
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
            "expected_revision": 0,
        },
    )
    assert response.status_code == 409
    assert read_shared_global_notes(shared_root) == "Concurrent update\n"
    assert (7, "turn-one") in owner.pending_global_notes_reviews
    pending = client.get("/api/site-ai/global-notes/reviews").json()["items"][0]
    assert pending["conflicted"]
    assert pending["revision"] == 1
    assert "-Concurrent update\n" in pending["diff"]
    assert client.post(
        "/api/site-ai/global-notes/reviews/approve",
        json={"job_id": 7, "turn_id": "turn-one", "expected_revision": pending["revision"]},
    ).status_code == 200
    assert read_shared_global_notes(shared_root) == content


def test_failed_notes_write_retains_pending_review(notes_api, monkeypatch) -> None:
    client, owner, shared_root = notes_api

    def fail(*args, **kwargs):
        raise GlobalNotesError("notes are unavailable")

    monkeypatch.setattr("aichiver.authoring.global_notes.replace_shared_global_notes", fail)
    response = client.post(
        "/api/site-ai/global-notes/reviews/approve",
        json={"job_id": 7, "turn_id": "turn-one", "expected_revision": 0},
    )
    assert response.status_code == 503
    assert response.json()["detail"] == "notes are unavailable"
    assert (7, "turn-one") in owner.pending_global_notes_reviews
    assert read_shared_global_notes(shared_root) == "Original notes\n"


def test_stale_revision_does_not_change_pending_review(notes_api) -> None:
    client, owner, shared_root = notes_api
    response = client.post(
        "/api/site-ai/global-notes/reviews/reject",
        json={"job_id": 7, "turn_id": "turn-one", "expected_revision": 1},
    )
    assert response.status_code == 409
    assert response.json()["detail"] == "Global notes review changed; refresh the diff before deciding"
    assert owner.pending_global_notes_reviews[(7, "turn-one")].revision == 0
    assert read_shared_global_notes(shared_root) == "Original notes\n"


def test_concurrent_decisions_apply_once(notes_api) -> None:
    client, owner, _shared_root = notes_api

    def approve():
        return client.post(
            "/api/site-ai/global-notes/reviews/approve",
            json={
                "job_id": 7,
                "turn_id": "turn-one",
                "expected_revision": 0,
            },
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        statuses = list(executor.map(lambda _: approve(), range(2)))
    assert sorted(statuses) == [200, 404]
    assert (7, "turn-two") in owner.pending_global_notes_reviews


def test_concurrent_stale_approvals_cannot_approve_a_refreshed_diff(notes_api) -> None:
    client, owner, shared_root = notes_api
    (shared_root / "global-notes.md").write_text("Concurrent update\n", encoding="utf-8")

    def approve(_):
        return client.post(
            "/api/site-ai/global-notes/reviews/approve",
            json={"job_id": 7, "turn_id": "turn-one", "expected_revision": 0},
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert list(executor.map(approve, range(2))) == [409, 409]
    assert read_shared_global_notes(shared_root) == "Concurrent update\n"
    assert owner.pending_global_notes_reviews[(7, "turn-one")].after == "First edit\n"
    assert owner.pending_global_notes_reviews[(7, "turn-one")].revision == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"job_id": 7, "turn_id": "turn-one", "expected_revision": 0, "manifest_sha256": "unused"},
        {"job_id": True, "turn_id": "turn-one", "expected_revision": 0},
        {"job_id": 7, "turn_id": "", "expected_revision": 0},
        {"job_id": 7, "expected_revision": 0},
        {"job_id": 7, "turn_id": "turn-one"},
        {"job_id": 7, "turn_id": "turn-one", "expected_revision": True},
        {"job_id": 7, "turn_id": "turn-one", "expected_revision": -1},
    ],
)
def test_decision_requires_exact_review_identity(notes_api, payload) -> None:
    client, owner, _shared_root = notes_api
    assert (
        client.post(
            "/api/site-ai/global-notes/reviews/approve", json=payload
        ).status_code
        == 422
    )
    assert len(owner.pending_global_notes_reviews) == 2
