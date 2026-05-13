from __future__ import annotations

from fastapi.testclient import TestClient

from webarchiver.api.app import app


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
