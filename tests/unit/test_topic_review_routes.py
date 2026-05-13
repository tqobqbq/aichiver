from __future__ import annotations

from types import SimpleNamespace

from fastapi.testclient import TestClient

from webarchiver.api.app import app
from webarchiver.db.enums import TopicPageLabel


def test_topic_review_queue_endpoint_returns_items(monkeypatch) -> None:
    client = TestClient(app)

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_review_service.review_queue",
        lambda db, limit=25: [
            {
                "url_id": 11,
                "url": "https://example.com/topic",
                "topic_hit_score": 58,
                "topic_uncertainty_score": 77,
            }
        ],
    )

    response = client.get("/api/topic-review/queue")

    assert response.status_code == 200
    assert response.json()["items"][0]["topic_uncertainty_score"] == 77


def test_topic_review_label_endpoint_returns_serialized_row(monkeypatch) -> None:
    client = TestClient(app)

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_review_service.record_page_label",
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
        "webarchiver.api.routes_topic_review.topic_review_service.list_term_candidates",
        lambda db, limit=50: [{"term": "福沢祐巳", "score": 9}],
    )

    response = client.get("/api/topic-review/term-candidates")

    assert response.status_code == 200
    assert response.json() == {"items": [{"term": "福沢祐巳", "score": 9}]}


def test_topic_review_training_examples_export_endpoint_returns_items(monkeypatch) -> None:
    client = TestClient(app)

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_review_service.export_training_examples",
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
