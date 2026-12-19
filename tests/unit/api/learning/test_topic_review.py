from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import pytest

from aichiver.api.app import create_app
from aichiver.api.deps import db_session
from aichiver.api.pagination import CursorError
from aichiver.config import get_settings
from aichiver.crawl.learning.providers import PageLabelChoice, ProviderDecisionError
from aichiver.crawl.learning.review import ManualBatchRunning, PageEvidenceUnavailable, TopicReviewService
from aichiver.db.enums import PageDiscoveryLabel
from aichiver.keyword_matcher import KeywordMatcherSnapshot

app = create_app()
_VOCABULARY = KeywordMatcherSnapshot(version="test", primary_terms=("topic",))


@pytest.fixture(autouse=True)
def _project_db_dependency():
    app.state.resources = SimpleNamespace(
        learning=object(),
        topic_review=TopicReviewService(storage=MagicMock()),
        topic_page_label_provider=None,
        keyword_matcher=SimpleNamespace(snapshot=lambda: _VOCABULARY),
    )
    db = MagicMock()
    app.dependency_overrides[db_session] = lambda: db
    try:
        yield db
    finally:
        app.dependency_overrides.pop(db_session, None)


@pytest.fixture
def client():
    return TestClient(app, headers={"Origin": get_settings().app_origin})


def test_topic_review_queue_endpoint_returns_only_identity(client, monkeypatch) -> None:
    result = {"items": [{"url_id": 11, "url": "https://example.com/topic"}], "has_more": False, "next_cursor": None}
    queue = MagicMock(return_value=result)
    monkeypatch.setattr(app.state.resources.topic_review, "review_queue", queue)
    app.state.resources.keyword_matcher.snapshot = lambda: pytest.fail("queue must not build a vocabulary")

    response = client.get("/api/topic-review/queue")

    assert response.status_code == 200
    assert response.json() == result
    assert queue.call_args.kwargs == {"limit": 25, "after": None}


def test_topic_review_label_endpoint_returns_the_current_record(client, monkeypatch) -> None:
    record = MagicMock(return_value=_label_record())
    monkeypatch.setattr(app.state.resources.topic_review, "record_human_label", record)

    response = client.post("/api/topic-review/labels", json=_page_label_payload())

    assert response.status_code == 200
    assert response.json() == _label_record()
    assert record.call_args.kwargs == {
        "url_id": 11, "capture_id": 123, "label": PageLabelChoice.STRONG,
        "discovery": PageDiscoveryLabel.UNKNOWN, "vocabulary": _VOCABULARY,
    }


@pytest.mark.parametrize("field,value", [
    ("confidence", 0.2), ("reason_codes", ["spoofed"]),
    ("evidence", []), ("provider", "spoofed"), ("source", "llm"),
])
def test_human_label_rejects_client_metadata(client, field, value):
    response = client.post("/api/topic-review/labels", json={**_page_label_payload(), field: value})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", field]


@pytest.mark.parametrize("field", ["url_id", "observed_capture_id", "label"])
def test_human_label_requires_identity_capture_and_decision(client, field):
    payload = _page_label_payload()
    del payload[field]
    response = client.post("/api/topic-review/labels", json=payload)
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", field]


@pytest.mark.parametrize("label", ["strong", "abstain"])
@pytest.mark.parametrize("capture", [None, 123, True, "1e3", "+123", "0123", "-1", "9223372036854775808", ""])
def test_human_label_requires_a_canonical_nonnull_capture_string(client, label, capture):
    response = client.post("/api/topic-review/labels", json={
        **_page_label_payload(), "label": label, "observed_capture_id": capture,
    })
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "observed_capture_id"]


def test_topic_review_label_endpoint_rejects_invalid_label(client) -> None:
    response = client.post("/api/topic-review/labels", json={**_page_label_payload(), "label": "unknown"})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "label"]


@pytest.mark.parametrize("error,status", [
    (PageEvidenceUnavailable("page evidence changed; refresh review"), 409),
    (LookupError("Topic review URL not found."), 404),
    (ProviderDecisionError("insufficient current page evidence requires abstain"), 400),
    (TypeError("invalid current page evidence"), 400),
])
def test_human_label_maps_service_failures(client, monkeypatch, error, status) -> None:
    monkeypatch.setattr(app.state.resources.topic_review, "record_human_label", MagicMock(side_effect=error))
    response = client.post("/api/topic-review/labels", json=_page_label_payload())
    assert response.status_code == status
    assert response.json() == {"detail": str(error)}


def test_topic_review_current_label_includes_one_fresh_correction_snapshot(client, monkeypatch) -> None:
    snapshot = {
        "subject": {"url_id": 11, "url": "https://example.com/topic"}, "label": None,
        "review_item": {"url_id": 11, "observed_capture_id": "123", "evidence_complete": True},
    }
    current = MagicMock(return_value=snapshot)
    monkeypatch.setattr(app.state.resources.topic_review, "current_page_label", current)
    monkeypatch.setattr(app.state.resources.topic_review, "review_item", MagicMock(side_effect=AssertionError("second detail read")))

    response = client.get("/api/topic-review/labels/11")

    assert response.status_code == 200
    assert response.json() == snapshot
    assert current.call_args.kwargs == {"url_id": 11, "vocabulary": _VOCABULARY, "predictor": app.state.resources.learning}
    assert current.call_count == 1


def test_current_label_missing_subject_has_structured_not_found(client, monkeypatch):
    monkeypatch.setattr(app.state.resources.topic_review, "current_page_label", MagicMock(side_effect=LookupError("Topic review URL not found.")))
    response = client.get("/api/topic-review/labels/11")
    assert response.status_code == 404
    assert response.json()["detail"]["reason"] == "topic_review_url_not_found"


def test_topic_review_abstain_returns_null_without_reading_subject_or_evidence(client, monkeypatch, _project_db_dependency) -> None:
    monkeypatch.setattr(app.state.resources.topic_review, "page_evidence", MagicMock(side_effect=AssertionError("abstain must not read evidence")))
    response = client.post("/api/topic-review/labels", json={**_page_label_payload(), "label": "abstain"})
    assert response.status_code == 200
    assert response.json() is None
    _project_db_dependency.query.assert_not_called()
    _project_db_dependency.commit.assert_not_called()


@pytest.mark.parametrize("discovery", ["useful", "not_useful"])
def test_discovery_only_human_label_requires_current_capture_and_reaches_storage(client, monkeypatch, discovery):
    payload = {**_page_label_payload(), "label": "abstain", "discovery": discovery}
    assert client.post("/api/topic-review/labels", json={**payload, "observed_capture_id": None}).status_code == 422
    saved = {**_label_record(), "label": "abstain", "target": None, "discovery": discovery}
    record = MagicMock(return_value=saved)
    monkeypatch.setattr(app.state.resources.topic_review, "record_human_label", record)
    response = client.post("/api/topic-review/labels", json=payload)
    assert response.status_code == 200
    assert response.json() == saved
    assert record.call_args.kwargs["capture_id"] == 123
    assert record.call_args.kwargs["label"] is PageLabelChoice.ABSTAIN
    assert record.call_args.kwargs["discovery"].value == discovery


def test_topic_review_llm_batch_requires_an_injected_provider_and_preserves_cursor(client, monkeypatch) -> None:
    assert client.post("/api/topic-review/llm-labels/batch", json={"limit": 3}).status_code == 503
    provider = object()
    app.state.resources.topic_page_label_provider = provider
    observed_after = []
    counters = {
        "persisted_count": 1, "abstained_count": 2, "cancelled_count": 1, "failed_count": 0, "human_label_kept_count": 3,
        "skipped_no_evidence_count": 4, "skipped_input_limit_count": 5, "skipped_evidence_changed_count": 6,
    }

    def batch(db, **kwargs):
        assert kwargs["provider"] is provider
        assert kwargs["vocabulary"] is _VOCABULARY
        assert kwargs["limit"] == 25
        observed_after.append(kwargs["after"])
        return {**counters, "next_cursor": {"score": 80, "url_id": 11}}

    monkeypatch.setattr(app.state.resources.topic_review, "label_pages_with_provider", batch)
    response = client.post("/api/topic-review/llm-labels/batch")
    assert response.status_code == 200
    cursor = response.json()["next_cursor"]
    assert isinstance(cursor, str)
    assert response.json() == {**counters, "next_cursor": cursor}
    continued = client.post("/api/topic-review/llm-labels/batch", json={"cursor": cursor})
    assert continued.status_code == 200
    assert observed_after == [None, (80, 11)]


@pytest.mark.parametrize("error,status", [
    (ManualBatchRunning("LLM batch already running"), 409),
    (ProviderDecisionError("provider unavailable"), 502),
    (ValueError("invalid batch input"), 400),
])
def test_llm_batch_maps_overlap_and_provider_failures(client, monkeypatch, error, status):
    app.state.resources.topic_page_label_provider = object()
    monkeypatch.setattr(app.state.resources.topic_review, "label_pages_with_provider", MagicMock(side_effect=error))
    response = client.post("/api/topic-review/llm-labels/batch", json={"limit": 1})
    assert response.status_code == status
    assert response.json() == {"detail": str(error)}


@pytest.mark.parametrize("endpoint", ["queue", "llm-labels/batch"])
def test_review_cursor_errors_use_the_central_handler(client, endpoint):
    app.state.resources.topic_page_label_provider = object()
    response = client.get(f"/api/topic-review/{endpoint}", params={"cursor": "not/a/cursor"}) if endpoint == "queue" else client.post(
        f"/api/topic-review/{endpoint}", json={"cursor": "not/a/cursor"},
    )
    assert response.status_code == 400
    assert response.json()["detail"]["reason"] == "invalid_cursor"


def test_batch_cursor_encoding_is_outside_business_error_mapping(client, monkeypatch):
    app.state.resources.topic_page_label_provider = object()
    monkeypatch.setattr(app.state.resources.topic_review, "label_pages_with_provider", lambda *a, **kw: {"next_cursor": {"url_id": 11}})
    monkeypatch.setattr("aichiver.api.learning.topic_review.encode_cursor", MagicMock(side_effect=CursorError("cursor state too large")))
    response = client.post("/api/topic-review/llm-labels/batch", json={"limit": 1})
    assert response.status_code == 400
    assert response.json()["detail"]["reason"] == "invalid_cursor"


def test_topic_review_term_candidates_reads_resident_state(client) -> None:
    candidate = {"term": "福沢祐巳", "status": "active", "support": 8.0}
    candidates = MagicMock(return_value={"items": [candidate], "candidate_total": 80})
    app.state.resources.keyword_matcher = SimpleNamespace(candidates=candidates)
    response = client.get("/api/topic-review/term-candidates", params={"limit": 10})
    assert response.status_code == 200
    assert response.json() == {"items": [candidate], "candidate_total": 80}
    candidates.assert_called_once_with(limit=10)


@pytest.mark.parametrize("decision", ["pin", "veto", "clear"])
def test_term_decision_uses_the_exact_term_without_a_database_id(client, decision) -> None:
    term = " Qwen喵/Cloud-v9β +? "
    review = MagicMock(return_value={"term": term, "decision": decision})
    app.state.resources.keyword_matcher = SimpleNamespace(review=review)
    response = client.post("/api/topic-review/term-candidates/decision", json={"term": term, "decision": decision})
    assert response.status_code == 200
    assert response.json() == {"term": term, "decision": decision}
    review.assert_called_once_with(term, decision)


@pytest.mark.parametrize("payload", [
    {"term": "foo", "decision": "approve"}, {"term": "", "decision": "pin"},
    {"term": "foo", "decision": "pin", "confidence": 1.0}, {"decision": "pin"},
])
def test_term_decision_rejects_invalid_payload(client, payload) -> None:
    assert client.post("/api/topic-review/term-candidates/decision", json=payload).status_code == 422


def test_term_decision_returns_capacity_errors(client) -> None:
    app.state.resources.keyword_matcher = SimpleNamespace(review=MagicMock(side_effect=ValueError("manual word decisions exceed their capacity")))
    response = client.post("/api/topic-review/term-candidates/decision", json={"term": "foo", "decision": "pin"})
    assert response.status_code == 400
    assert response.json() == {"detail": "manual word decisions exceed their capacity"}


def test_term_endpoints_require_the_resident_matcher(client) -> None:
    app.state.resources.keyword_matcher = None
    assert client.get("/api/topic-review/term-candidates").status_code == 503
    assert client.post("/api/topic-review/term-candidates/decision", json={"term": "foo", "decision": "pin"}).status_code == 503


@pytest.mark.parametrize("limit", ["0", "-1", "1001", "abc"])
def test_topic_review_term_candidates_reject_invalid_limit(client, limit: str) -> None:
    assert client.get("/api/topic-review/term-candidates", params={"limit": limit}).status_code == 422


def test_topic_review_status_wires_the_durable_snapshot(client, monkeypatch) -> None:
    result = {
        "policy": {"available": False, "version": None, "learning_enabled": False, "error": "invalid policy"},
        "checkpoint": {"state": "missing", "bytes": None},
        "sweep": {"persisted_cursor": 5, "fixed_tail": 10, "completion": 0.5},
    }

    def snapshot(db, *, learning):
        assert learning is app.state.resources.learning
        return result

    monkeypatch.setattr("aichiver.api.learning.topic_review.learning_status_snapshot", snapshot)
    response = client.get("/api/topic-review/status")
    assert response.status_code == 200
    assert response.json() == result


def _page_label_payload() -> dict[str, object]:
    return {"url_id": 11, "observed_capture_id": "123", "label": "strong"}


def _label_record() -> dict[str, object]:
    return {
        "id": 5, "url_id": 11, "label": "strong", "discovery": "unknown",
        "capture_id": "123", "target": 1.0, "source": "human", "provider": "operator-ui",
        "model": None, "prompt_version": "page-label-rubric-v3", "created_at": 1000,
    }


def test_review_queue_only_scores_when_requested(client, monkeypatch):
    result = {"items": [], "has_more": False, "next_cursor": None}
    queue = MagicMock(return_value=result)
    resources = app.state.resources
    monkeypatch.setattr(resources.topic_review, "review_queue", queue)
    assert client.get("/api/topic-review/queue?predictions=true&limit=5").json() == result
    assert queue.call_args.kwargs == {
        "limit": 5, "after": None, "predictor": resources.learning, "vocabulary": _VOCABULARY,
    }
