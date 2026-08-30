from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import pytest

from aichiver.composition.api_application import app
from aichiver.api.deps import db_session
from aichiver.application.learning.providers import (
    ProviderEvidence,
    TermDecisionRequest,
)
from aichiver.application.learning.review import PageEvidenceUnavailable
from aichiver.db.enums import TopicPageLabel, TopicTermStatus
from aichiver.learning.topic.features import extract_page_features


@pytest.fixture(autouse=True)
def _project_db_dependency() -> None:
    """Route tests inject a DB double instead of bypassing production gates."""

    app.dependency_overrides[db_session] = lambda: MagicMock()
    app.state.topic_page_label_provider = None
    app.state.topic_page_model_predictor = None
    try:
        yield
    finally:
        app.dependency_overrides.pop(db_session, None)
        app.state.topic_page_label_provider = None
        app.state.topic_page_model_predictor = None


def test_topic_review_queue_endpoint_returns_items(monkeypatch) -> None:
    client = TestClient(app)

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.review_queue",
        lambda db, limit=25, after=None, predictor=None: {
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


def test_removed_label_studio_routes_are_not_exposed() -> None:
    client = TestClient(app)

    assert client.get("/api/topic-review/label-studio/tasks").status_code == 404
    assert client.post(
        "/api/topic-review/label-studio/annotations/import",
        json={},
    ).status_code in {404, 405}


def test_api_process_does_not_own_a_keyword_matcher_snapshot() -> None:
    assert not hasattr(app.state, "topic_keyword_matcher")


def test_topic_review_label_endpoint_returns_serialized_row(monkeypatch) -> None:
    client = TestClient(app)
    features = _page_features()

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.page_features",
        lambda db, *, url_id: features,
    )

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.record_page_label",
        lambda db, *, url_id, decision, features, expected_capture_id: SimpleNamespace(
            id=5,
            url_id=url_id,
            label=decision.label,
        ),
    )

    response = client.post(
        "/api/topic-review/labels",
        json=_page_label_payload(),
    )

    assert response.status_code == 200
    assert response.json() == {
        "persisted": True,
        "id": 5,
        "url_id": 11,
        "label": "strong",
        "source": "human",
    }


def test_topic_review_label_endpoint_rejects_invalid_label() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post(
        "/api/topic-review/labels",
        json={**_page_label_payload(), "label": "unknown"},
    )

    assert response.status_code == 400
    assert "label is invalid" in response.json()["detail"]


def test_topic_review_label_endpoint_rejects_missing_url_id() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    payload = _page_label_payload()
    del payload["url_id"]
    response = client.post("/api/topic-review/labels", json=payload)

    assert response.status_code == 400
    assert response.json() == {"detail": "payload is missing fields: url_id"}


def test_topic_review_label_endpoint_maps_stale_capture_to_conflict(
    monkeypatch,
) -> None:
    client = TestClient(app, raise_server_exceptions=False)
    features = _page_features()
    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.page_features",
        lambda db, *, url_id: features,
    )

    def stale(*_args, **_kwargs):
        raise PageEvidenceUnavailable("page evidence changed; refresh review")

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.record_page_label",
        stale,
    )

    response = client.post("/api/topic-review/labels", json=_page_label_payload())

    assert response.status_code == 409
    assert response.json() == {
        "detail": "page evidence changed; refresh review"
    }


def test_topic_review_history_includes_fresh_correction_snapshot(
    monkeypatch,
) -> None:
    client = TestClient(app)
    predictor = object()
    app.state.topic_page_model_predictor = predictor
    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.page_label_history",
        lambda db, *, url_id, before, limit: {
            "subject": {"url_id": url_id, "url": "https://example.com/topic"},
            "items": [],
            "authoritative": None,
            "latest": None,
            "latest_append": None,
            "has_more": False,
            "next_cursor": None,
        },
    )

    def review_item(db, *, url_id, predictor):
        assert url_id == 11
        assert predictor is app.state.topic_page_model_predictor
        return {
            "url_id": url_id,
            "observed_capture_id": "123",
            "evidence_complete": True,
        }

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.review_item",
        review_item,
    )

    response = client.get("/api/topic-review/labels/11/history")

    assert response.status_code == 200
    assert response.json()["review_item"] == {
        "url_id": 11,
        "observed_capture_id": "123",
        "evidence_complete": True,
    }


def test_topic_review_abstain_needs_no_capture_or_page_evidence(monkeypatch) -> None:
    client = TestClient(app)

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.page_features",
        lambda *_args, **_kwargs: pytest.fail("abstain must not read page evidence"),
    )
    response = client.post(
        "/api/topic-review/labels",
        json={
            **_page_label_payload(),
            "observed_capture_id": None,
            "label": "abstain",
            "reason_codes": ["insufficient_content"],
            "evidence": [],
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "persisted": False,
        "id": None,
        "url_id": 11,
        "label": "abstain",
        "source": "human",
    }


def test_topic_review_llm_batch_requires_an_injected_provider(monkeypatch) -> None:
    client = TestClient(app)

    unavailable = client.post(
        "/api/topic-review/llm-labels/batch",
        json={"limit": 3},
    )
    assert unavailable.status_code == 503

    provider = object()
    app.state.topic_page_label_provider = provider
    observed_after = []

    def label_batch(db, *, provider, limit, after):
        observed_after.append(after)
        return {
            "processed_count": 2,
            "persisted_count": 1,
            "abstained_count": 1,
            "skipped_no_evidence_count": 0,
            "has_more": True,
            "next_cursor": {
                "topic_score": 80,
                "uncertainty": 20,
                "priority": 70,
                "url_id": 11,
            },
        }

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.label_pages_with_provider",
        label_batch,
    )

    response = client.post(
        "/api/topic-review/llm-labels/batch",
        json={"limit": 3},
    )
    assert response.status_code == 200
    assert response.json()["persisted_count"] == 1
    cursor = response.json()["next_cursor"]
    assert isinstance(cursor, str)

    continued = client.post(
        "/api/topic-review/llm-labels/batch",
        json={"limit": 3, "cursor": cursor},
    )

    assert continued.status_code == 200
    assert observed_after == [None, (80, 20, 70, 11)]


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

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.term_decision_request",
        lambda db, *, candidate_id: _term_request(candidate_id),
    )

    def fake_decision(db, *, candidate_id, decision):
        assert candidate_id == 9
        assert decision.decision.value == "approve"
        return SimpleNamespace(
            id=9,
            term="福沢祐巳",
            status=TopicTermStatus.APPROVED,
        )

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.record_term_candidate_decision",
        fake_decision,
    )

    response = client.post(
        "/api/topic-review/term-candidates/9/decision",
        json=_term_decision_payload(),
    )

    assert response.status_code == 200
    assert response.json() == {
        "id": 9,
        "term": "福沢祐巳",
        "decision": "approve",
        "status": "approved",
        "persisted": True,
        "source": "human",
    }


def test_topic_review_term_candidate_decision_rejects_invalid_decision(
    monkeypatch,
) -> None:
    client = TestClient(app, raise_server_exceptions=False)
    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.term_decision_request",
        lambda db, *, candidate_id: _term_request(candidate_id),
    )

    response = client.post(
        "/api/topic-review/term-candidates/9/decision",
        json={**_term_decision_payload(), "decision": "maybe"},
    )

    assert response.status_code == 400
    assert "decision value is invalid" in response.json()["detail"]


def test_topic_review_term_candidate_decision_returns_404_for_missing_candidate(monkeypatch) -> None:
    client = TestClient(app, raise_server_exceptions=False)

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.topic_review_service.term_decision_request",
        lambda db, *, candidate_id: None,
    )

    response = client.post(
        "/api/topic-review/term-candidates/9/decision",
        json=_term_decision_payload(),
    )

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


def test_topic_review_status_returns_only_durable_snapshot(monkeypatch) -> None:
    client = TestClient(app)

    def fake_status(db, *, checkpoints):
        assert checkpoints is app.state.learning_checkpoint_reader
        return {
            "profile": "aichiver-durable-learning-status-v1",
            "policy": {"mode": "training"},
            "checkpoints": {"families": []},
            "sweep": {"cursor": 5, "fixed_tail": 10},
            "feedback": {"durable_counts_available": False},
        }

    monkeypatch.setattr(
        "aichiver.api.routes.learning.topic_review.durable_learning_status_service.snapshot",
        fake_status,
    )

    response = client.get("/api/topic-review/status")

    assert response.status_code == 200
    assert response.json()["sweep"] == {"cursor": 5, "fixed_tail": 10}
    assert "rpc" not in str(response.json()).casefold()
    assert "fast_lane" not in str(response.json()).casefold()


def _page_features():
    return extract_page_features(
        "<main><p>one two three four five six seven stable current page evidence "
        "is sufficient for an operator decision</p></main>"
    )


def _page_label_payload() -> dict[str, object]:
    return {
        "url_id": 11,
        "observed_capture_id": "123",
        "label": "strong",
        "confidence": 1.0,
        "reason_codes": ["operator_review"],
        "evidence": [
            {"code": "primary_content", "excerpt": "Stable page evidence."}
        ],
    }


def _term_request(candidate_id: int) -> TermDecisionRequest:
    return TermDecisionRequest(
        candidate_id=candidate_id,
        term="福沢祐巳",
        evidence=(
            ProviderEvidence(
                code="term_candidate_corpus",
                excerpt="Stable contrastive corpus evidence.",
            ),
        ),
        evidence_complete=True,
    )


def _term_decision_payload() -> dict[str, object]:
    return {
        "decision": "approve",
        "confidence": 1.0,
        "reason_codes": ["operator_review"],
        "evidence": [
            {"code": "corpus_evidence", "excerpt": "Positive corpus lift."}
        ],
    }
