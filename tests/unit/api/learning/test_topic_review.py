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
        assert decision.evidence == ()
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
        "discovery": "unknown",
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
        app.state.resources.topic_review, "current_page_label",
        lambda db, *, url_id: {
            "subject": {"url_id": url_id, "url": "https://example.com/topic"},
            "label": None,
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

    response = client.get("/api/topic-review/labels/11")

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
        "discovery": "unknown",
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


def test_topic_review_term_candidates_reads_resident_state(monkeypatch) -> None:
    candidate = {"term": "福沢祐巳", "status": "active", "support": 8.0}
    monkeypatch.setattr(app.state.resources.topic_review, "list_term_candidates",
        lambda *, matcher, limit=50: [candidate] if matcher is app.state.resources.keyword_matcher else [])
    response = TestClient(app).get("/api/topic-review/term-candidates")
    assert response.status_code == 200
    assert response.json() == {"items": [candidate]}


@pytest.mark.parametrize("decision", ["pin", "veto", "clear"])
def test_term_decision_uses_the_exact_term_without_a_database_id(monkeypatch, decision) -> None:
    def record(*, term, decision, matcher):
        assert term == "Qwen喵Cloud-v9β"
        assert matcher is app.state.resources.keyword_matcher
        return {"term": term, "decision": decision}
    monkeypatch.setattr(app.state.resources.topic_review, "record_term_candidate_decision", record)
    response = TestClient(app).post("/api/topic-review/term-candidates/decision",
        json={"term": "Qwen喵Cloud-v9β", "decision": decision})
    assert response.status_code == 200
    assert response.json() == {"term": "Qwen喵Cloud-v9β", "decision": decision}


@pytest.mark.parametrize("payload", [
    {"term": "foo", "decision": "approve"},
    {"term": "", "decision": "pin"},
    {"term": "foo", "decision": "pin", "confidence": 1.0},
    {"decision": "pin"},
])
def test_term_decision_rejects_invalid_payload(payload) -> None:
    response = TestClient(app).post("/api/topic-review/term-candidates/decision", json=payload)
    assert response.status_code == 422


def test_term_decision_returns_capacity_errors(monkeypatch) -> None:
    def conflict(**_kwargs):
        raise ValueError("manual word decisions exceed their capacity")
    monkeypatch.setattr(app.state.resources.topic_review, "record_term_candidate_decision", conflict)
    response = TestClient(app).post("/api/topic-review/term-candidates/decision", json={"term": "foo", "decision": "pin"})
    assert response.status_code == 400


def test_term_decision_requires_the_resident_matcher() -> None:
    app.state.resources.keyword_matcher = None
    response = TestClient(app).post("/api/topic-review/term-candidates/decision", json={"term": "foo", "decision": "pin"})
    assert response.status_code == 503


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


@pytest.mark.parametrize('discovery', ['useful', 'not_useful'])
def test_discovery_only_human_label_requires_current_capture_and_reaches_storage(monkeypatch, discovery):
    client = TestClient(app)
    payload = {**_page_label_payload(), 'label': 'abstain', 'discovery': discovery}
    assert client.post('/api/topic-review/labels', json={**payload, 'observed_capture_id': None}).status_code == 422
    monkeypatch.setattr(app.state.resources.topic_review, 'page_features', lambda *args, **kwargs: _page_features())
    calls = []
    def record(db, **kwargs):
        calls.append(kwargs)
        assert kwargs['decision'].persistent_label is None
        assert kwargs['decision'].discovery.value == discovery
        return SimpleNamespace(id=5)
    monkeypatch.setattr(app.state.resources.topic_review, 'record_page_label', record)
    response = client.post('/api/topic-review/labels', json=payload)
    assert response.status_code == 200
    assert response.json()['persisted'] is True
    assert response.json()['discovery'] == discovery
    assert calls[0]['expected_capture_id'] == 123
