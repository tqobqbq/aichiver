from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import pytest

from aichiver.api.app import create_app
from aichiver.config import get_settings
from aichiver.learning.model.checkpoint import FamilyCheckpointStore

app = create_app()
from aichiver.api.deps import db_session
from aichiver.crawl.learning.review import PageEvidenceUnavailable, TopicReviewService
from aichiver.db.enums import TopicTermStatus
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.topic.features import extract_page_features

_VOCABULARY = KeywordMatcherSnapshot(version="test", primary_terms=("topic",))


@pytest.fixture(autouse=True)
def _project_db_dependency() -> None:
    """Inject the same application resource fields used by production routes."""

    app.state.resources = SimpleNamespace(
        learning=object(),
        topic_review=TopicReviewService(storage=MagicMock()),
        topic_page_label_provider=None,
        keyword_matcher=SimpleNamespace(snapshot=lambda: _VOCABULARY),
    )
    app.dependency_overrides[db_session] = lambda: MagicMock()
    try:
        yield
    finally:
        app.dependency_overrides.pop(db_session, None)


def test_topic_review_queue_endpoint_returns_items(monkeypatch) -> None:
    client = TestClient(app)

    def review_queue(db, *, vocabulary, limit=25, after=None, predictor=None):
        assert vocabulary is _VOCABULARY
        return {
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
        }

    monkeypatch.setattr(
        app.state.resources.topic_review, "review_queue",
        review_queue,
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


def test_topic_review_label_endpoint_returns_serialized_row(monkeypatch) -> None:
    client = TestClient(app)
    features = _page_features()

    def page_features(db, *, url_id, vocabulary):
        assert vocabulary is _VOCABULARY
        return features

    monkeypatch.setattr(
        app.state.resources.topic_review, "page_features",
        page_features,
    )

    def record(db, *, url_id, decision, features, expected_capture_id):
        assert decision.confidence == 1
        assert decision.reason_codes == ("human_review",)
        assert decision.evidence[0].excerpt == features.readable_text
        assert decision.provenance.provider == "operator-ui"
        assert decision.provenance.model is None
        assert expected_capture_id == 123
        return SimpleNamespace(id=5, url_id=url_id, label=decision.label)

    monkeypatch.setattr(
        app.state.resources.topic_review, "record_page_label",
        record,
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


@pytest.mark.parametrize("field,value", [
    ("confidence", 0.2), ("reason_codes", ["spoofed"]),
    ("evidence", []), ("provider", "spoofed"), ("source", "llm"),
])
def test_human_label_rejects_client_metadata(field, value):
    response = TestClient(app).post(
        "/api/topic-review/labels", json={**_page_label_payload(), field: value},
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", field]


def test_topic_review_label_endpoint_rejects_invalid_label() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post(
        "/api/topic-review/labels",
        json={**_page_label_payload(), "label": "unknown"},
    )

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "label"]


def test_topic_review_label_endpoint_rejects_missing_url_id() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    payload = _page_label_payload()
    del payload["url_id"]
    response = client.post("/api/topic-review/labels", json=payload)

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "url_id"]


def test_topic_review_label_endpoint_maps_stale_capture_to_conflict(
    monkeypatch,
) -> None:
    client = TestClient(app, raise_server_exceptions=False)
    features = _page_features()
    monkeypatch.setattr(
        app.state.resources.topic_review, "page_features",
        lambda db, *, url_id, vocabulary: features,
    )

    def stale(*_args, **_kwargs):
        raise PageEvidenceUnavailable("page evidence changed; refresh review")

    monkeypatch.setattr(
        app.state.resources.topic_review, "record_page_label",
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
    monkeypatch.setattr(
        app.state.resources.topic_review, "page_label_history",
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

    def review_item(db, *, url_id, vocabulary, predictor):
        assert url_id == 11
        assert vocabulary is _VOCABULARY
        assert predictor is app.state.resources.learning
        return {
            "url_id": url_id,
            "observed_capture_id": "123",
            "evidence_complete": True,
        }

    monkeypatch.setattr(
        app.state.resources.topic_review, "review_item",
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
        app.state.resources.topic_review, "page_features",
        lambda *_args, **_kwargs: pytest.fail("abstain must not read page evidence"),
    )
    response = client.post(
        "/api/topic-review/labels",
        json={
            **_page_label_payload(),
            "observed_capture_id": None,
            "label": "abstain",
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
    app.state.resources.topic_page_label_provider = provider
    observed_after = []

    def label_batch(db, *, provider, vocabulary, limit, after):
        assert vocabulary is _VOCABULARY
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
        app.state.resources.topic_review, "label_pages_with_provider",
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
    candidate = {
        "id": "9007199254740993",
        "term": "福沢祐巳",
        "status": "pending",
        "evidence": {"positive_weight": 8.0, "qualified": True},
        "review": None,
    }

    monkeypatch.setattr(
        app.state.resources.topic_review, "list_term_candidates",
        lambda db, *, vocabulary, limit=50: [candidate] if vocabulary is _VOCABULARY else [],
    )

    response = client.get("/api/topic-review/term-candidates")

    assert response.status_code == 200
    assert response.json() == {"items": [candidate]}


@pytest.mark.parametrize("candidate_id", [9, 9_007_199_254_740_993])
def test_topic_review_term_candidate_decision_endpoint_returns_updated_candidate(
    monkeypatch, candidate_id: int,
) -> None:
    client = TestClient(app)

    def fake_decision(db, *, candidate_id, approved, matcher):
        assert isinstance(candidate_id, int)
        assert approved is True
        assert matcher is app.state.resources.keyword_matcher
        return SimpleNamespace(
            id=candidate_id,
            term="福沢祐巳",
            status=TopicTermStatus.APPROVED,
        )

    monkeypatch.setattr(
        app.state.resources.topic_review, "record_term_candidate_decision",
        fake_decision,
    )

    response = client.post(
        f"/api/topic-review/term-candidates/{candidate_id}/decision",
        json={"decision": "approve"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "id": str(candidate_id),
        "term": "福沢祐巳",
        "status": "approved",
    }


@pytest.mark.parametrize("candidate_id", [-(1 << 63) - 1, 1 << 63])
def test_term_candidate_decision_rejects_id_outside_bigint_before_db_lookup(
    monkeypatch, candidate_id: int,
) -> None:
    client = TestClient(app)
    lookup = MagicMock()
    monkeypatch.setattr(
        app.state.resources.topic_review, "record_term_candidate_decision",
        lookup,
    )

    response = client.post(
        f"/api/topic-review/term-candidates/{candidate_id}/decision",
        json={"decision": "approve"},
    )

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["path", "candidate_id"]
    lookup.assert_not_called()


@pytest.mark.parametrize(
    ("payload", "field"),
    [
        ({"decision": "abstain"}, "decision"),
        ({"decision": []}, "decision"),
        ({"decision": {}}, "decision"),
        ({"decision": "approve", "confidence": 1.0}, "confidence"),
        ({}, "decision"),
    ],
)
def test_topic_review_term_candidate_decision_accepts_only_approve_or_reject(
    monkeypatch, payload: dict[str, object], field: str,
) -> None:
    client = TestClient(app, raise_server_exceptions=False)
    record = MagicMock()
    monkeypatch.setattr(
        app.state.resources.topic_review, "record_term_candidate_decision",
        record,
    )

    response = client.post("/api/topic-review/term-candidates/9/decision", json=payload)

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", field]
    record.assert_not_called()


def test_topic_review_term_candidate_decision_maps_vocabulary_conflicts_to_400(
    monkeypatch,
) -> None:
    client = TestClient(app, raise_server_exceptions=False)

    def conflict(db, *, candidate_id, approved, matcher):
        raise ValueError("approved terms overlap negative terms")

    monkeypatch.setattr(
        app.state.resources.topic_review, "record_term_candidate_decision",
        conflict,
    )

    response = client.post(
        "/api/topic-review/term-candidates/9/decision",
        json={"decision": "approve"},
    )

    assert response.status_code == 400
    assert response.json() == {"detail": "approved terms overlap negative terms"}


def test_topic_review_term_candidate_decision_returns_404_for_missing_candidate(monkeypatch) -> None:
    client = TestClient(app, raise_server_exceptions=False)

    monkeypatch.setattr(
        app.state.resources.topic_review, "record_term_candidate_decision",
        lambda db, *, candidate_id, approved, matcher: None,
    )

    response = client.post(
        "/api/topic-review/term-candidates/9/decision",
        json={"decision": "reject"},
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "term candidate not found"}


def test_term_candidate_decision_requires_the_resident_keyword_matcher(monkeypatch) -> None:
    client = TestClient(app, raise_server_exceptions=False)
    record = MagicMock()
    monkeypatch.setattr(
        app.state.resources.topic_review, "record_term_candidate_decision",
        record,
    )
    app.state.resources.keyword_matcher = None

    response = client.post(
        "/api/topic-review/term-candidates/9/decision",
        json={"decision": "approve"},
    )

    assert response.status_code == 503
    assert response.json() == {"detail": "topic keyword vocabulary is unavailable"}
    record.assert_not_called()


def test_topic_review_does_not_expose_batch_term_mining() -> None:
    client = TestClient(app)

    response = client.post("/api/topic-review/term-candidates/mine", json={"limit": 10})

    assert response.status_code in {404, 405}


@pytest.mark.parametrize("limit", ["0", "-1", "1001", "abc"])
def test_topic_review_term_candidates_reject_invalid_limit(limit: str) -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/api/topic-review/term-candidates", params={"limit": limit})

    assert response.status_code == 422


def test_topic_review_status_returns_only_durable_snapshot(monkeypatch) -> None:
    client = TestClient(app)

    def fake_status(db, *, checkpoints, learning):
        assert checkpoints == FamilyCheckpointStore(
            Path(get_settings().learning_checkpoint_dir)
        )
        assert learning is app.state.resources.learning
        return {
            "profile": "aichiver-durable-learning-status-v1",
            "policy": {"mode": "training"},
            "checkpoints": {"families": []},
            "sweep": {"cursor": 5, "fixed_tail": 10},
        }

    monkeypatch.setattr(
        "aichiver.api.learning.topic_review.durable_learning_status_service.snapshot",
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
    }
