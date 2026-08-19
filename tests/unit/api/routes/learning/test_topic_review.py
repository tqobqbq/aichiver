from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import pytest

from aichiver.composition.api_application import app
from aichiver.api.deps import db_session
from aichiver.db.enums import TopicPageLabel, TopicTermStatus


@pytest.fixture(autouse=True)
def _project_db_dependency() -> None:
    """Route tests inject a DB double instead of bypassing production gates."""

    app.dependency_overrides[db_session] = lambda: MagicMock()
    try:
        yield
    finally:
        app.dependency_overrides.pop(db_session, None)


def test_topic_review_queue_endpoint_returns_items(monkeypatch) -> None:
    client = TestClient(app)

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.review_queue",
        lambda db, limit=25, after=None: {
            "items": [
                {
                    "url_id": 11,
                    "url": "https://example.com/topic",
                    "topic_hit_score": 58,
                    "topic_uncertainty_score": 77,
                }
            ],
            "has_more": False,
            "next_cursor": None,
        },
    )

    response = client.get("/api/topic-review/queue")

    assert response.status_code == 200
    assert response.json()["items"][0]["topic_uncertainty_score"] == 77
    assert response.json()["has_more"] is False


def test_topic_review_label_studio_tasks_endpoint_returns_export(monkeypatch) -> None:
    client = TestClient(app)

    def fake_export(db, *, limit=25):
        assert limit == 12
        return {
            "profile": "label-studio-inspired-topic-review-task-export-v1",
            "task_count": 1,
            "tasks": [{"id": "topic-review-url-11"}],
        }

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.export_label_studio_tasks",
        fake_export,
    )

    response = client.get("/api/topic-review/label-studio/tasks?limit=12")

    assert response.status_code == 200
    assert response.json() == {
        "profile": "label-studio-inspired-topic-review-task-export-v1",
        "task_count": 1,
        "tasks": [{"id": "topic-review-url-11"}],
    }


def test_topic_review_label_studio_annotation_import_endpoint_returns_result(monkeypatch) -> None:
    client = TestClient(app)

    def fake_import(db, *, task):
        assert task["id"] == "topic-review-url-11"
        return {
            "profile": "label-studio-inspired-topic-review-annotation-import-v1",
            "url_id": 11,
            "label": "strong",
            "annotation_id": "501",
            "agreement_status": "agreed",
        }

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.import_label_studio_annotation",
        fake_import,
    )

    response = client.post(
        "/api/topic-review/label-studio/annotations/import",
        json={
            "id": "topic-review-url-11",
            "data": {"url_id": 11},
            "annotations": [
                {
                    "id": 501,
                    "result": [
                        {
                            "from_name": "topic_label",
                            "to_name": "url",
                            "type": "choices",
                            "value": {"choices": ["strong"]},
                        }
                    ],
                }
            ],
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "profile": "label-studio-inspired-topic-review-annotation-import-v1",
        "url_id": 11,
        "label": "strong",
        "annotation_id": "501",
        "agreement_status": "agreed",
    }


def test_topic_review_active_learning_candidates_endpoint_returns_compact_candidates(monkeypatch) -> None:
    client = TestClient(app)
    expected = {
        "profile": "river-vowpal-inspired-topic-active-learning-candidate-selection-v1",
        "items": [{"url_id": 1, "sample_reason": "uncertain_topic_score"}],
    }

    def fake_candidates(db, **kwargs):
        assert kwargs == {"limit": 25, "candidate_pool_limit": 500}
        return expected

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_active_learning.select_candidates",
        fake_candidates,
    )

    response = client.get("/api/topic-review/active-learning-candidates?limit=25&candidate_pool_limit=500")

    assert response.status_code == 200
    assert response.json() == expected


def test_topic_review_active_learning_candidates_endpoint_rejects_invalid_inputs(monkeypatch) -> None:
    client = TestClient(app, raise_server_exceptions=False)

    def fake_candidates(db, **kwargs):
        raise ValueError("limit must be >= 1")

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_active_learning.select_candidates",
        fake_candidates,
    )

    response = client.get("/api/topic-review/active-learning-candidates?limit=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "limit must be >= 1"}


def test_topic_review_label_endpoint_returns_serialized_row(monkeypatch) -> None:
    client = TestClient(app)

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.record_page_label",
        lambda db, *, url_id, label, reviewer, evidence: SimpleNamespace(
            id=5,
            url_id=url_id,
            label=label,
        ),
    )

    response = client.post(
        "/api/topic-review/labels",
        json={"url_id": 11, "label": "strong", "reviewer": "alice"},
    )

    assert response.status_code == 200
    assert response.json() == {"id": 5, "url_id": 11, "label": "strong"}


def test_topic_review_label_endpoint_rejects_invalid_label() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post("/api/topic-review/labels", json={"url_id": 11, "label": "unknown"})

    assert response.status_code == 400
    assert response.json() == {"detail": "invalid label"}


def test_topic_review_label_endpoint_rejects_missing_url_id() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post("/api/topic-review/labels", json={"label": "strong"})

    assert response.status_code == 400
    assert response.json() == {"detail": "url_id must be an integer"}


def test_topic_review_term_candidates_endpoint_returns_items(monkeypatch) -> None:
    client = TestClient(app)

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.list_term_candidates",
        lambda db, limit=50: [{"term": "福沢祐巳", "score": 9}],
    )

    response = client.get("/api/topic-review/term-candidates")

    assert response.status_code == 200
    assert response.json() == {"items": [{"term": "福沢祐巳", "score": 9}]}


def test_topic_review_term_candidate_decision_endpoint_returns_updated_candidate(monkeypatch) -> None:
    client = TestClient(app)

    def fake_decision(db, *, candidate_id, status, reviewer):
        assert candidate_id == 9
        assert status == TopicTermStatus.APPROVED
        assert reviewer == "alice"
        return SimpleNamespace(id=9, term="福沢祐巳", status=status)

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.record_term_candidate_decision",
        fake_decision,
    )

    response = client.post(
        "/api/topic-review/term-candidates/9/decision",
        json={"status": "approved", "reviewer": "alice"},
    )

    assert response.status_code == 200
    assert response.json() == {"id": 9, "term": "福沢祐巳", "status": "approved"}


def test_topic_review_term_candidate_decision_rejects_invalid_status() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post("/api/topic-review/term-candidates/9/decision", json={"status": "maybe"})

    assert response.status_code == 400
    assert response.json() == {"detail": "invalid status"}


def test_topic_review_term_candidate_decision_returns_404_for_missing_candidate(monkeypatch) -> None:
    client = TestClient(app, raise_server_exceptions=False)

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.record_term_candidate_decision",
        lambda db, *, candidate_id, status, reviewer: None,
    )

    response = client.post("/api/topic-review/term-candidates/9/decision", json={"status": "rejected"})

    assert response.status_code == 404
    assert response.json() == {"detail": "term candidate not found"}


def test_topic_review_term_candidate_mine_endpoint_returns_mined_candidates(monkeypatch) -> None:
    client = TestClient(app)

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.mine_content_term_candidates",
        lambda db, limit=50: {
            "run": {"profile": "content-term-mining-v3", "new_candidates": 1},
            "items": [{"id": 9, "term": "福沢祐巳", "status": "pending", "limit": limit}],
        },
    )

    response = client.post("/api/topic-review/term-candidates/mine", json={"limit": 10})

    assert response.status_code == 200
    assert response.json() == {
        "run": {"profile": "content-term-mining-v3", "new_candidates": 1},
        "items": [{"id": 9, "term": "福沢祐巳", "status": "pending", "limit": 10}],
    }


def test_topic_review_term_candidate_mine_rejects_invalid_limit() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post("/api/topic-review/term-candidates/mine", json={"limit": "abc"})

    assert response.status_code == 400
    assert response.json() == {"detail": "limit must be an integer"}


def test_topic_review_training_examples_export_endpoint_returns_items(monkeypatch) -> None:
    client = TestClient(app)

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.export_training_examples",
        lambda db, limit=100: [{"url_id": 11, "label": TopicPageLabel.STRONG.value, "limit": limit}],
    )

    response = client.post("/api/topic-review/training-examples/export", json={"limit": 25})

    assert response.status_code == 200
    assert response.json() == {"items": [{"url_id": 11, "label": "strong", "limit": 25}]}


def test_topic_review_training_examples_export_rejects_invalid_limit() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post("/api/topic-review/training-examples/export", json={"limit": "abc"})

    assert response.status_code == 400
    assert response.json() == {"detail": "limit must be an integer"}


def test_topic_review_training_examples_snapshot_endpoint_returns_report(monkeypatch) -> None:
    client = TestClient(app)

    def fake_snapshot(db, *, limit=100):
        return {
            "evaluation_report": {"example_count": 2, "limit": limit},
            "examples": [{"url_id": 11, "label": "strong"}],
        }

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.create_training_dataset_snapshot",
        fake_snapshot,
    )

    response = client.post(
        "/api/topic-review/training-examples/snapshot",
        json={"limit": 25},
    )

    assert response.status_code == 200
    assert response.json() == {
        "evaluation_report": {"example_count": 2, "limit": 25},
        "examples": [{"url_id": 11, "label": "strong"}],
    }


def test_topic_review_training_examples_snapshot_rejects_invalid_limit() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post("/api/topic-review/training-examples/snapshot", json={"limit": "abc"})

    assert response.status_code == 400
    assert response.json() == {"detail": "limit must be an integer"}
