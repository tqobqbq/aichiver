from __future__ import annotations

from unittest.mock import MagicMock
from dataclasses import replace

from datetime import UTC, datetime
from types import SimpleNamespace
from threading import Barrier, Event, get_ident
from concurrent.futures import ThreadPoolExecutor

import pytest
from site_package_sdk import LearningPrediction

from aichiver.crawl.learning import review as topic_review
from aichiver.crawl.learning.providers import (
    PageLabelChoice,
    PageLabelDecision,
    ProviderDecisionError,
    ProviderProvenance,
)
from aichiver.crawl.learning.review import (
    ManualBatchRunning,
    PageEvidenceUnavailable,
    TopicReviewService,
)
from aichiver.db.enums import LabelArm, PageDiscoveryLabel, PageLabelSource, TopicPageLabel
from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    TopicPageLabelRecord,
)
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from tests.helpers.crawl import extract_page_features


def test_review_queue_returns_only_identity_without_loading_evidence(monkeypatch) -> None:
    url, url_state = _url(
        10,
        "https://example.com/topic",
        path="/topic",
        score=70,
    )
    domain = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    apex = ApexDomain(id=1, apex_hostname="example.com")
    db = _Db(
        {
            (GetUrl, GetUrlState, FullDomain, ApexDomain): [
                (url, url_state, domain, apex),
            ]
        }
    )

    service = TopicReviewService(storage=MagicMock())
    evidence = MagicMock(side_effect=AssertionError("queue must not read artifacts"))
    monkeypatch.setattr(service, "page_evidence", evidence)

    assert service.review_queue(db, limit=5) == {
        "items": [{"url_id": 10, "url": "https://example.com/topic"}],
        "has_more": False,
        "next_cursor": None,
    }
    evidence.assert_not_called()


def test_review_ranking_returns_only_two_extra_probabilities_and_keeps_cursor(monkeypatch) -> None:
    service = TopicReviewService(storage=MagicMock())
    domain = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    apex = ApexDomain(id=1, apex_hostname="example.com")
    rows = [(*_url(i, f"https://example.com/{i}", path=f"/{i}", score=70), domain, apex) for i in (10, 11)]
    cursor = {"score": 70, "url_id": 11}
    monkeypatch.setattr(service, "_review_page", lambda *args, **kwargs: (rows, cursor))
    evidence = MagicMock(side_effect=[topic_review.PageEvidence(123, _features()), None])
    monkeypatch.setattr(service, "page_evidence", evidence)
    predictor = MagicMock()
    predictor.predict_page.return_value = LearningPrediction(0.6, strong=0.1, discovery=0.9)
    result = service.review_queue(MagicMock(), predictor=predictor)
    assert result["items"] == [
        {"url_id": 10, "url": "https://example.com/10", "strong": 0.1, "discovery": 0.9},
        {"url_id": 11, "url": "https://example.com/11", "strong": None, "discovery": None},
    ]
    assert result["next_cursor"] == cursor
    predictor.predict_page.assert_called_once()


def test_exact_review_item_keeps_labeled_or_suppressed_pages_correctable() -> None:
    url, state = _url(
        10,
        "https://example.com/topic",
        path="/topic",
        score=70,
    )
    state.suppression_reason = "operator-policy"
    domain = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    apex = ApexDomain(id=1, apex_hostname="example.com")
    db = _Db(
        {(GetUrl, GetUrlState, FullDomain, ApexDomain): [(url, state, domain, apex)]}
    )

    item = TopicReviewService(storage=MagicMock()).review_item(
        db, url_id=10, vocabulary=None, predictor=MagicMock(),
    )

    assert item["url_id"] == 10
    assert item["url"] == "https://example.com/topic"
    assert item["observed_capture_id"] is None
    assert item["evidence_complete"] is False


def test_manual_llm_batch_parallelizes_only_provider_calls(monkeypatch):
    service = TopicReviewService(storage=MagicMock())
    caller = get_ident()
    barrier = Barrier(3)
    features = extract_page_features('<article><p>Enough primary page evidence to classify its direct relevance to our topic.</p></article>')
    decision = PageLabelDecision(
        PageLabelChoice.WEAK,
        ProviderProvenance(PageLabelSource.LLM, 'test', 'test', 'test'),
    )
    page = [(SimpleNamespace(id=index), None, None, None) for index in range(3)]
    monkeypatch.setattr(service, '_review_page', lambda *args, **kwargs: (page, None))
    database_threads = []
    def evidence(*args, **kwargs):
        database_threads.append(get_ident())
        return SimpleNamespace(capture_id=42, features=features)
    def record(*args, **kwargs):
        database_threads.append(get_ident())
        return SimpleNamespace(id=kwargs['url_id'] + 100)
    def label(request):
        assert get_ident() != caller
        barrier.wait(timeout=3)
        return decision
    monkeypatch.setattr(service, 'page_evidence', evidence)
    monkeypatch.setattr(service, 'record_page_label', record)
    result = service.label_pages_with_provider(
        object(), provider=SimpleNamespace(label=label, concurrency_limit=lambda: 3),
        vocabulary=None, limit=3,
    )
    assert result['persisted_count'] == 3
    assert database_threads == [caller] * 6


def test_manual_batch_applies_live_dispatch_limits_without_starting_all_rows(monkeypatch):
    service = TopicReviewService(storage=MagicMock())
    limit = [1]
    lowered = Event()
    entered = [Event() for _ in range(4)]
    release = [Event() for _ in range(4)]
    features = extract_page_features('<article><p>Enough primary page evidence to classify its direct relevance to our topic.</p></article>')
    decision = PageLabelDecision(
        PageLabelChoice.WEAK,
        ProviderProvenance(PageLabelSource.LLM, 'test', 'test', 'test'),
    )
    page = [(SimpleNamespace(id=index), None, None, None) for index in range(4)]
    monkeypatch.setattr(service, '_review_page', lambda *args, **kwargs: (page, None))
    monkeypatch.setattr(service, 'page_evidence', lambda *args, **kwargs: SimpleNamespace(capture_id=42, features=features))
    monkeypatch.setattr(service, 'record_page_label', lambda *args, **kwargs: SimpleNamespace(id=kwargs['url_id'] + 100))
    def concurrency_limit():
        if limit[0] == 1 and entered[2].is_set():
            lowered.set()
        return limit[0]
    def label(request):
        entered[request.url_id].set()
        assert release[request.url_id].wait(5)
        return decision
    with ThreadPoolExecutor(max_workers=1) as pool:
        batch = pool.submit(service.label_pages_with_provider, object(),
                            provider=SimpleNamespace(label=label, concurrency_limit=concurrency_limit),
                            vocabulary=None, limit=4)
        try:
            assert entered[0].wait(3)
            assert not entered[1].wait(0.1)
            limit[0] = 3
            assert entered[2].wait(3)
            limit[0] = 1
            assert lowered.wait(3)
            release[0].set()
            release[1].set()
            assert not entered[3].wait(0.2)
            release[2].set()
            assert entered[3].wait(3)
            release[3].set()
            result = batch.result(timeout=3)
        finally:
            for event in release:
                event.set()
    assert result['persisted_count'] == 4


def test_current_label_shares_one_subject_lookup_and_bounded_evidence_snapshot(
    monkeypatch,
) -> None:
    url, state = _url(
        10,
        "https://example.com/topic",
        path="/topic",
        score=58,
    )
    state.page_pct = 900
    domain = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    apex = ApexDomain(id=1, apex_hostname="example.com")
    db = _Db(
        {(GetUrl, GetUrlState, FullDomain, ApexDomain): [(url, state, domain, apex)]},
        latest_capture_ids={10: 123},
    )
    monkeypatch.setattr(
        topic_review.capture_lookup,
        "latest_capture_selection",
        lambda _db, *, capture_kind, url_id: SimpleNamespace(
            capture=SimpleNamespace(id=123, url_id=url_id, http_status=200, error_kind=None, url_kind=None), response_content_type="text/html",
        ),
    )
    storage = MagicMock()
    read_bytes = MagicMock(return_value=(
        b"<nav><a href='/index'>Home</a></nav>"
        b"<main><p><a href='/topic'>Rosarium</a> one two three four five six seven stable current "
        b"page evidence is readable.</p></main>"
    ))
    monkeypatch.setattr(
        topic_review.capture_lookup, "read_decoded_selection_bytes", read_bytes,
    )
    prediction = LearningPrediction(0.61, percentile=0.9, verify=True, strong=0.2, discovery=0.8)
    predicted = []

    def predict_page(features):
        # New evidence arriving during serialization must not relabel old X.
        db.latest_capture_ids[10] = 124
        predicted.append(features)
        return prediction

    predictor = SimpleNamespace(predict_page=predict_page)

    payload = TopicReviewService(storage=storage).current_page_label(
        db,
        url_id=10,
        vocabulary=KeywordMatcherSnapshot.from_terms(
            version="test", canonical_name="Rosarium", negative_terms=("checkout",),
        ),
        predictor=predictor,
    )
    item = payload["review_item"]
    assert payload["subject"] == {"url_id": 10, "url": "https://example.com/topic"}
    assert payload["label"] is None
    assert db.queries.count((GetUrl, GetUrlState, FullDomain, ApexDomain)) == 1

    assert read_bytes.call_count == 1
    assert read_bytes.call_args.kwargs["storage"] is storage
    assert item["observed_capture_id"] == "123"
    assert len(predicted) == 1
    assert item["evidence_complete"] is True
    preview = item["page_evidence"]["readable_text"]
    assert preview == predicted[0].label_text
    assert "[NAV]\n<a>Home</a>\n[/NAV]" in preview
    assert "<a>Rosarium</a>" in preview and "/topic" not in preview
    assert item["page_evidence"]["keyword_matches"] == [
        {"term": "rosarium", "kind": "approved", "occurrences": 1}
    ]
    assert item["page_model"] == {
        "strong": 0.2, "weak": pytest.approx(0.41), "discovery": 0.8, "expected_value": pytest.approx(0.364),
        "value": 0.61, "percentile": 0.9, "verify": True, "acquisition": 0.0, "disagreement": 0.0,
    }
    assert item["current_projection"] == {
        "score": 0.58, "page_percentile": 0.9,
        "best_parent_percentile": None, "admission_propensity": 1.0,
    }


def test_manual_batch_rejects_overlap_until_provider_work_finishes(monkeypatch) -> None:
    service = TopicReviewService(storage=MagicMock())
    entered, release = Event(), Event()
    page = [(SimpleNamespace(id=10), None, None, None)]
    queue = MagicMock(return_value=(page, None))
    monkeypatch.setattr(service, "_review_page", queue)
    monkeypatch.setattr(service, "page_evidence", lambda *a, **kw: topic_review.PageEvidence(123, _features()))
    monkeypatch.setattr(service, "record_page_label", lambda *a, **kw: SimpleNamespace(id=1))

    def label(request):
        entered.set()
        assert release.wait(3)
        return _decision(PageLabelChoice.WEAK, source=PageLabelSource.LLM)

    provider = SimpleNamespace(label=label, concurrency_limit=lambda: 1)
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(service.label_pages_with_provider, object(), provider=provider, vocabulary=None, limit=1)
        try:
            assert entered.wait(3)
            with pytest.raises(ManualBatchRunning, match="already running"):
                service.label_pages_with_provider(object(), provider=provider, vocabulary=None, limit=1)
            assert queue.call_count == 1
        finally:
            release.set()
        assert running.result(timeout=3)["persisted_count"] == 1
    assert service.label_pages_with_provider(object(), provider=provider, vocabulary=None, limit=1)["persisted_count"] == 1


def test_manual_batch_skips_changed_items_and_distinguishes_human_kept_from_abstain(monkeypatch) -> None:
    service = TopicReviewService(storage=MagicMock())
    page = [(SimpleNamespace(id=index), None, None, None) for index in range(4)]
    monkeypatch.setattr(service, "_review_page", lambda *a, **kw: (page, None))
    monkeypatch.setattr(service, "page_evidence", lambda *a, **kw: topic_review.PageEvidence(123, _features()))
    def record(_db, *, url_id, **kwargs):
        if url_id == 0:
            raise PageEvidenceUnavailable("response type changed")
        return SimpleNamespace(id=1) if url_id == 3 else None
    monkeypatch.setattr(service, "record_page_label", record)
    provider = SimpleNamespace(concurrency_limit=lambda: 2, label=lambda request: _decision(
        PageLabelChoice.ABSTAIN if request.url_id == 2 else PageLabelChoice.WEAK, source=PageLabelSource.LLM,
    ))
    assert service.label_pages_with_provider(object(), provider=provider, vocabulary=None, limit=4) == {
        "persisted_count": 1, "abstained_count": 1, "cancelled_count": 0, "failed_count": 0, "human_label_kept_count": 1,
        "skipped_no_evidence_count": 0, "skipped_input_limit_count": 0,
        "skipped_evidence_changed_count": 1, "next_cursor": None,
    }


def test_manual_batch_provider_error_preserves_prior_writes_and_releases_single_flight(monkeypatch) -> None:
    service = TopicReviewService(storage=MagicMock())
    page = [(SimpleNamespace(id=index), None, None, None) for index in range(3)]
    monkeypatch.setattr(service, "_review_page", lambda *a, **kw: (page, None))
    monkeypatch.setattr(service, "page_evidence", lambda *a, **kw: topic_review.PageEvidence(123, _features()))
    saved = []
    def record(_db, *, url_id, **kwargs):
        saved.append(url_id)
        return SimpleNamespace(id=url_id)
    def label(request):
        if request.url_id == 1:
            raise ProviderDecisionError("provider failed")
        return _decision(PageLabelChoice.WEAK, source=PageLabelSource.LLM)
    monkeypatch.setattr(service, "record_page_label", record)
    provider = SimpleNamespace(label=label, concurrency_limit=lambda: 1)
    batch = service.label_pages_with_provider(object(), provider=provider, vocabulary=None, limit=3)
    assert saved == [0, 2]
    assert batch["failed_count"] == 1 and batch["cancelled_count"] == 0
    assert batch["persisted_count"] == 2
    page.clear()
    assert service.label_pages_with_provider(object(), provider=provider, vocabulary=None, limit=3)["persisted_count"] == 0


def test_llm_batch_reuses_one_evidence_snapshot(monkeypatch) -> None:
    url, state = _url(10, "https://example.com/topic", path="/topic")
    service = TopicReviewService(storage=MagicMock())
    features = _features()
    evidence = topic_review.PageEvidence(123, features)
    monkeypatch.setattr(service, "_review_page", lambda *_args, **_kwargs: (
        [(url, state, None, None)], None,
    ))
    load = MagicMock(return_value=evidence)
    monkeypatch.setattr(service, "page_evidence", load)
    provider = SimpleNamespace(concurrency_limit=lambda: 1, label=MagicMock(return_value=_decision(
        PageLabelChoice.WEAK, source=PageLabelSource.LLM,
    )))
    record = MagicMock(return_value=SimpleNamespace(id=9))
    monkeypatch.setattr(service, "record_page_label", record)

    result = service.label_pages_with_provider(
        object(), provider=provider, vocabulary=None, limit=1,
    )

    assert result["persisted_count"] == 1
    assert load.call_count == 1
    assert provider.label.call_args.args[0].features is features
    assert record.call_args.kwargs["features"] is features
    assert record.call_args.kwargs["expected_capture_id"] == 123


@pytest.mark.parametrize("evidence", [
    None,
    topic_review.PageEvidence(123, extract_page_features("<p>Too short.</p>")),
])
def test_llm_batch_skips_missing_or_insufficient_evidence(monkeypatch, evidence) -> None:
    url, state = _url(10, "https://example.com/topic", path="/topic")
    service = TopicReviewService(storage=MagicMock())
    monkeypatch.setattr(service, "_review_page", lambda *_args, **_kwargs: (
        [(url, state, None, None)], None,
    ))
    monkeypatch.setattr(service, "page_evidence", lambda *_args, **_kwargs: evidence)
    provider = SimpleNamespace(label=MagicMock())

    result = service.label_pages_with_provider(
        object(), provider=provider, vocabulary=None, limit=1,
    )

    assert result["skipped_no_evidence_count"] == 1
    provider.label.assert_not_called()


@pytest.mark.parametrize("document,reason", [
    ("<p>" + "one two three four five " * 24_000 + "</p>", "html_character_limit"),
    ("<p>" + "one two three four five " * 9_000 + "</p>", "label_text_character_limit"),
    ("<!--" + "x" * 500_000 + "-->", "html_character_limit"),
])
def test_manual_llm_batch_skips_oversized_evidence_without_call_or_write(monkeypatch, document, reason):
    service = TopicReviewService(storage=MagicMock())
    url, state = _url(10, "https://example.com/topic", path="/topic")
    evidence = topic_review.PageEvidence(123, extract_page_features(document))
    monkeypatch.setattr(service, "_review_page", lambda *_args, **_kwargs: (
        [(url, state, None, None)], None,
    ))
    monkeypatch.setattr(service, "page_evidence", lambda *_args, **_kwargs: evidence)
    provider = SimpleNamespace(label=MagicMock())
    record = MagicMock()
    monkeypatch.setattr(service, "record_page_label", record)

    result = service.label_pages_with_provider(object(), provider=provider, vocabulary=None, limit=1)

    assert result["skipped_input_limit_count"] == 1
    assert result["skipped_no_evidence_count"] == result["persisted_count"] == 0
    assert evidence.features.label_skip_reason == reason
    provider.label.assert_not_called()
    record.assert_not_called()


def test_record_page_label_keeps_only_current_metadata_and_consumes_x_after_commit(
    monkeypatch,
) -> None:
    _url_row, state = _url(
        10,
        "https://example.com/topic",
        path="/topic",
        score=70,
    )
    state.suppression_reason = "operator-policy"
    db = _Db({(GetUrlState,): [state]}, latest_capture_ids={10: 123})
    service = TopicReviewService(storage=MagicMock())
    monkeypatch.setattr(
        service,
        "_authoritative_page_label",
        lambda session, *, url_id: None,
    )
    features = _features()

    row = service.record_page_label(
        db,
        url_id=10,
        decision=_decision(PageLabelChoice.IRRELEVANT),
        features=features,
        expected_capture_id=123,
    )

    assert row is db.added[0]
    assert not hasattr(row, "feature_blob")
    assert not hasattr(row, "evidence_json")
    assert row.source is PageLabelSource.HUMAN
    assert state.score == 0
    assert state.suppression_reason == "operator-policy"
    assert state.score_version == 1
    assert db.flushed is True
    assert db.committed is True
    assert db.rolled_back is False


def test_abstain_does_not_touch_the_database_or_projection() -> None:
    db = _Db({})
    outcomes = []

    row = TopicReviewService(storage=MagicMock()).record_page_label(
        db,
        url_id=10,
        decision=replace(_decision(PageLabelChoice.ABSTAIN), on_outcome=outcomes.append),
        features=_features(),
        expected_capture_id=123,
    )

    assert row is None
    assert db.queries == []
    assert db.added == []
    assert db.flushed is False
    assert db.committed is False
    assert db.rolled_back is False
    assert outcomes == [{"outcome": "discarded", "reason": "no_training_target"}]


@pytest.mark.parametrize("previous_source,previous_capture,source", [
    ("human", 123, PageLabelSource.HUMAN),
    ("llm", 123, PageLabelSource.HUMAN),
    ("llm", 123, PageLabelSource.LLM),
    ("human", 122, PageLabelSource.LLM),
])
def test_valid_label_replaces_current_state_except_same_capture_human(
    monkeypatch, previous_source, previous_capture, source,
) -> None:
    _url_row, state = _url(
        10,
        "https://example.com/topic",
        path="/topic",
        score=100,
    )
    db = _Db({(GetUrlState,): [state]}, latest_capture_ids={10: 123})
    service = TopicReviewService(storage=MagicMock())
    human = _label_row(TopicPageLabel.STRONG, source=previous_source)
    human.capture_id = previous_capture
    monkeypatch.setattr(
        service,
        "_authoritative_page_label",
        lambda _session, *, url_id: human,
    )

    row = service.record_page_label(
        db,
        url_id=10,
        decision=_decision(PageLabelChoice.IRRELEVANT, source=source),
        features=_features(),
        expected_capture_id=123,
    )

    assert row is human
    assert row.label is TopicPageLabel.IRRELEVANT
    assert row.source is source
    assert row.capture_id == 123
    assert (state.score, state.score_version) == (0, 1)
    assert db.added == []
    assert db.committed is True


def test_same_capture_human_label_discards_llm_before_projection_or_learning(monkeypatch) -> None:
    _, state = _url(10, "https://example.com/topic", path="/topic", score=100)
    current = _label_row(TopicPageLabel.STRONG)
    db = _Db({(GetUrlState,): [state], (TopicPageLabelRecord,): [current]}, latest_capture_ids={10: 123})
    flush = MagicMock(wraps=db.flush)
    monkeypatch.setattr(db, "flush", flush)
    service = TopicReviewService(storage=MagicMock())
    learn = MagicMock()
    service.bind_online_label(learn)
    outcomes = []
    decision = replace(_decision(PageLabelChoice.IRRELEVANT, source=PageLabelSource.LLM), on_outcome=outcomes.append)

    assert service.record_page_label(db, url_id=10, decision=decision, features=_features(), expected_capture_id=123) is None

    assert current.label is TopicPageLabel.STRONG
    assert current.source is PageLabelSource.HUMAN
    assert (state.score, state.score_version) == (100, 0)
    assert db.rolled_back and not db.committed
    # Only the lock helper's pre-lock flush occurs, never the label-write flush.
    flush.assert_called_once_with()
    assert outcomes == [{"outcome": "discarded", "reason": "human_label_current"}]
    learn.assert_not_called()


def test_insufficient_evidence_cannot_become_negative_gold() -> None:
    service = TopicReviewService(storage=MagicMock())
    db = _Db({})
    features = extract_page_features("<p>tiny</p>")
    decision = replace(_decision(PageLabelChoice.IRRELEVANT), discovery=PageDiscoveryLabel.NOT_USEFUL)
    with pytest.raises(ProviderDecisionError, match="requires abstain"):
        service.record_page_label(db, url_id=10, decision=decision, features=features, expected_capture_id=123)
    assert service.record_page_label(db, url_id=10, decision=_decision(PageLabelChoice.ABSTAIN),
                                    features=features, expected_capture_id=123) is None
    assert db.queries == [] and not db.added and not db.flushed and not db.committed


def test_human_noop_never_reads_a_subject_or_capture(monkeypatch) -> None:
    service = TopicReviewService(storage=MagicMock())
    evidence = MagicMock(side_effect=AssertionError("no evidence read for abstain"))
    monkeypatch.setattr(service, "page_evidence", evidence)
    db = _Db({})
    assert service.record_human_label(db, url_id=999, capture_id=123, label=PageLabelChoice.ABSTAIN,
                                     discovery=PageDiscoveryLabel.UNKNOWN, vocabulary=None) is None
    assert db.queries == [] and not db.committed
    evidence.assert_not_called()


@pytest.mark.parametrize("exists,evidence,error", [
    (False, None, LookupError),
    (True, None, PageEvidenceUnavailable),
    (True, topic_review.PageEvidence(124, extract_page_features("<p>Current page evidence.</p>")), PageEvidenceUnavailable),
])
def test_human_label_rejects_missing_subject_or_changed_evidence(monkeypatch, exists, evidence, error) -> None:
    _, state = _url(10, "https://example.com/topic", path="/topic")
    service = TopicReviewService(storage=MagicMock())
    read = MagicMock(return_value=evidence)
    monkeypatch.setattr(service, "page_evidence", read)
    db = _Db({(GetUrlState,): [state] if exists else []})
    with pytest.raises(error):
        service.record_human_label(db, url_id=10, capture_id=123, label=PageLabelChoice.STRONG,
                                  discovery=PageDiscoveryLabel.UNKNOWN, vocabulary=None)
    assert read.call_count == int(exists)
    assert not db.added and not db.committed


def test_human_label_returns_the_current_record_with_capture_cas(monkeypatch) -> None:
    _, state = _url(10, "https://example.com/topic", path="/topic")
    service = TopicReviewService(storage=MagicMock())
    monkeypatch.setattr(service, "page_evidence", lambda *a, **kw: topic_review.PageEvidence(123, _features()))
    db = _Db({(GetUrlState,): [state]}, latest_capture_ids={10: 123})
    result = service.record_human_label(db, url_id=10, capture_id=123, label=PageLabelChoice.WEAK,
                                       discovery=PageDiscoveryLabel.USEFUL, vocabulary=None)
    assert result["capture_id"] == "123"
    assert (result["label"], result["discovery"], result["source"]) == ("weak", "useful", "human")
    assert db.committed and (state.score, state.score_version) == (40, 1)


def test_record_page_label_fails_closed_when_url_state_is_missing() -> None:
    db = _Db({})

    with pytest.raises(RuntimeError, match="missing its 1:1 state row"):
        TopicReviewService(storage=MagicMock()).record_page_label(
            db,
            url_id=10,
            decision=_decision(PageLabelChoice.STRONG),
            features=_features(),
            expected_capture_id=123,
        )

    assert db.added == []
    assert db.committed is False
    assert db.rolled_back is True


def test_record_page_label_rejects_evidence_from_a_stale_capture() -> None:
    _url_row, state = _url(
        10,
        "https://example.com/topic",
        path="/topic",
        score=70,
    )
    db = _Db({(GetUrlState,): [state]}, latest_capture_ids={10: 124})
    outcomes = []

    with pytest.raises(PageEvidenceUnavailable, match="evidence changed"):
        TopicReviewService(storage=MagicMock()).record_page_label(
            db,
            url_id=10,
            decision=replace(_decision(PageLabelChoice.STRONG), on_outcome=outcomes.append),
            features=_features(),
            expected_capture_id=123,
        )

    assert db.added == []
    assert db.committed is False
    assert db.rolled_back is True
    assert (state.score, state.score_version) == (70, 0)
    assert outcomes == [{"outcome": "discarded", "reason": "stale_capture", "error_kind": "PageEvidenceUnavailable"}]


def test_online_label_runs_after_commit_and_records_the_sampling_arm() -> None:
    _, state = _url(10, "https://example.com/topic", path="/topic")
    db = _Db({(GetUrlState,): [state]}, latest_capture_ids={10: 123})
    service = TopicReviewService(storage=MagicMock())
    observed = []
    features = _features()
    outcomes = []

    def audit(outcome):
        assert db.committed
        outcomes.append(outcome)

    def consume(passed_features, label, arm, **kwargs):
        assert db.committed
        observed.append((passed_features, label, arm, kwargs.get("propensity")))

    service.bind_online_label(consume)
    row = service.record_page_label(
        db, url_id=10, decision=replace(_decision(PageLabelChoice.WEAK), on_outcome=audit), features=features,
        expected_capture_id=123, arm=LabelArm.RANDOM, propensity=0.006,
    )
    assert (row.arm, row.propensity) == (LabelArm.RANDOM, 0.006)
    assert observed == [(features, "weak", LabelArm.RANDOM, 0.006)]
    assert outcomes == [{"outcome": "persisted", "url_id": 10, "capture_id": "123"}]


def test_manual_labels_default_to_the_manual_arm() -> None:
    _, state = _url(10, "https://example.com/topic", path="/topic")
    db = _Db({(GetUrlState,): [state]}, latest_capture_ids={10: 123})
    row = TopicReviewService(storage=MagicMock()).record_page_label(
        db, url_id=10, decision=_decision(PageLabelChoice.STRONG), features=_features(), expected_capture_id=123,
    )
    assert (row.arm, row.propensity) == (LabelArm.MANUAL, 1.0)


def test_first_persisted_term_label_observes_the_page_text() -> None:
    _, state = _url(10, "https://example.com/topic", path="/topic")
    db = _Db({(GetUrlState,): [state]}, latest_capture_ids={10: 123})
    service = TopicReviewService(storage=MagicMock())
    features = _features()
    calls = []

    def term_label(readable_text, label, **_kwargs):
        assert db.committed
        calls.append((readable_text, label))

    service.bind_term_label(term_label)
    service.record_page_label(
        db, url_id=10, expected_capture_id=123, features=features,
        decision=_decision(PageLabelChoice.WEAK),
    )

    assert calls == [(features.readable_text, "weak")]


@pytest.mark.parametrize("previous_label", [None, TopicPageLabel.STRONG, TopicPageLabel.IRRELEVANT])
def test_existing_capture_result_never_produces_another_term_observation(previous_label) -> None:
    _, state = _url(10, "https://example.com/topic", path="/topic")
    previous = _label_row(previous_label)
    db = _Db(
        {(GetUrlState,): [state], (TopicPageLabelRecord,): [previous]},
        latest_capture_ids={10: 123},
    )
    service = TopicReviewService(storage=MagicMock())
    term_label = MagicMock()
    service.bind_term_label(term_label)

    row = service.record_page_label(
        db, url_id=10, expected_capture_id=123, features=_features(),
        decision=_decision(PageLabelChoice.WEAK),
    )

    assert row is previous and row.label is TopicPageLabel.WEAK
    term_label.assert_not_called()


@pytest.mark.parametrize("failed_callback", ["online", "term"])
def test_postcommit_learning_callbacks_are_ordered_and_fail_independently(caplog, failed_callback) -> None:
    _, state = _url(10, "https://example.com/topic", path="/topic")
    state.learning_capture_id = 123
    db = _Db({(GetUrlState,): [state]}, latest_capture_ids={10: 123})
    service = TopicReviewService(storage=MagicMock())
    calls = []

    def callback(name):
        def consume(*_args, **_kwargs):
            assert db.committed
            calls.append(name)
            if name == failed_callback:
                raise RuntimeError("learning unavailable")
        return consume

    service.bind_online_label(callback("online"))
    service.bind_term_label(callback("term"))
    row = service.record_page_label(
        db, url_id=10, expected_capture_id=123, features=_features(),
        decision=_decision(PageLabelChoice.WEAK),
    )

    assert row.label is TopicPageLabel.WEAK
    assert calls == ["online", "term"]
    assert db.committed and not db.rolled_back
    assert "after the page label committed" in caplog.text


def test_learning_failure_does_not_turn_a_committed_label_into_an_api_failure(caplog) -> None:
    _, state = _url(10, "https://example.com/topic", path="/topic")
    db = _Db({(GetUrlState,): [state]}, latest_capture_ids={10: 123})
    service = TopicReviewService(storage=MagicMock())
    service.bind_online_label(MagicMock(side_effect=RuntimeError("learner unavailable")))

    row = service.record_page_label(db, url_id=10, expected_capture_id=123,
        features=_features(), decision=_decision(PageLabelChoice.WEAK))

    assert row.label is TopicPageLabel.WEAK
    assert db.committed and not db.rolled_back
    assert "after the page label committed" in caplog.text


@pytest.mark.parametrize("status,media,body", [
    (500, "text/html", b"<main>Error</main>"),
    (200, "application/json", b"{}"),
    (200, "text/html", b"<main>verify you are human</main>"),
])
def test_page_evidence_rejects_errors_non_html_and_challenges(monkeypatch, status, media, body) -> None:
    db = _Db({}, latest_capture_ids={10: 123})
    monkeypatch.setattr(topic_review.capture_lookup, "latest_capture_selection", lambda *_a, **_k:
        SimpleNamespace(capture=SimpleNamespace(id=123, url_id=10, http_status=status, error_kind=None, url_kind=None), response_content_type=media))
    monkeypatch.setattr(topic_review.capture_lookup, "read_decoded_selection_bytes", lambda *_a, **_k: body)
    assert TopicReviewService(storage=MagicMock()).page_evidence(db, url_id=10, vocabulary=None) is None


@pytest.mark.parametrize("kind,media,allowed", [
    ("page", "application/json", True),
    ("json", "text/html", False),
    (None, "application/xhtml+xml; charset=utf-8", True),
    (None, "text/html", True),
    (None, "text/plain", False),
    (None, None, False),
])
def test_page_kind_gate_runs_before_artifact_read(monkeypatch, kind, media, allowed) -> None:
    monkeypatch.setattr(topic_review.capture_lookup, "latest_capture_selection", lambda *a, **kw: SimpleNamespace(
        capture=SimpleNamespace(id=123, http_status=200, error_kind=None, url_kind=kind),
        response_content_type=media,
    ))
    read = MagicMock(return_value=b"<main><p>A stable article with enough readable evidence for this review.</p></main>")
    monkeypatch.setattr(topic_review.capture_lookup, "read_decoded_selection_bytes", read)
    result = TopicReviewService(storage=MagicMock()).page_evidence(object(), url_id=10, vocabulary=None)
    assert (result is not None) is allowed
    assert read.call_count == int(allowed)


def test_review_evidence_uses_archived_http_charset_before_conflicting_meta(monkeypatch):
    document = '<meta charset="utf-8"><main>日本語 ① 髙</main>'
    db = _Db({}, latest_capture_ids={10: 123})
    monkeypatch.setattr(topic_review.capture_lookup, "latest_capture_selection", lambda *_a, **_k:
        SimpleNamespace(capture=SimpleNamespace(id=123, url_id=10, http_status=200, error_kind=None, url_kind=None),
                        response_content_type="text/html; charset=windows-31j"))
    monkeypatch.setattr(topic_review.capture_lookup, "read_decoded_selection_bytes", lambda *_a, **_k: document.encode("cp932"))
    seen = []

    def extract(html, vocabulary):
        seen.append(html)
        return _features()

    monkeypatch.setattr(topic_review, "extract_vocabulary_page_features", extract)
    result = TopicReviewService(storage=MagicMock()).page_evidence(db, url_id=10, vocabulary=None)
    assert result is not None and seen == [document]


def _url(
    url_id: int,
    original_url: str,
    *,
    path: str,
    score: int = 0,
) -> tuple[GetUrl, GetUrlState]:
    url = GetUrl(
        id=url_id,
        is_https=True,
        full_domain_id=1,
        path=path,
    )
    state = GetUrlState(
        url_id=url_id,
        score=score,
        score_version=0,
        admission_propensity=1000,
        learning_capture_id=123,
    )
    return url, state


def _features():
    return extract_page_features(
        "<main><p>one two three four five six seven stable words provide enough "
        "current primary page evidence for review</p></main>"
    )


def _decision(
    label: PageLabelChoice,
    *,
    source: PageLabelSource = PageLabelSource.HUMAN,
) -> PageLabelDecision:
    return PageLabelDecision(
        label=label,
        provenance=ProviderProvenance(
            source=source,
            provider="operator-ui" if source is PageLabelSource.HUMAN else "openai",
            model=None if source is PageLabelSource.HUMAN else "gpt-example",
            prompt_version="page-label-rubric-v1",
        ),
    )


def _label_row(
    label: TopicPageLabel,
    *,
    source: str = "human",
) -> TopicPageLabelRecord:
    return TopicPageLabelRecord(
        url_id=10,
        created_at=datetime(2026, 8, 23, tzinfo=UTC),
        label=label,
        discovery=PageDiscoveryLabel.UNKNOWN,
        capture_id=123,
        source=PageLabelSource(source),
        provider="test",
        prompt_version="test",
    )


class _Query:
    def __init__(self, rows: list[object]) -> None:
        self.rows = rows

    def join(self, *_args):
        return self

    def outerjoin(self, *_args):
        return self

    def filter(self, *_args):
        return self

    def populate_existing(self):
        return self

    def with_for_update(self):
        return self

    def order_by(self, *_args):
        return self

    def limit(self, _limit):
        return self

    def execution_options(self, **_options):
        return self

    def yield_per(self, _count):
        return self

    def __iter__(self):
        return iter(self.rows)

    def all(self):
        return self.rows

    def one_or_none(self):
        return self.rows[0] if self.rows else None

    def first(self):
        return self.rows[0] if self.rows else None


class _Db:
    def __init__(
        self,
        rows_by_query: dict[tuple[object, ...], list[object]],
        *,
        latest_capture_ids: dict[int, int] | None = None,
    ) -> None:
        self.rows_by_query = rows_by_query
        self.latest_capture_ids = latest_capture_ids or {}
        self.added: list[object] = []
        self.queries: list[tuple[object, ...]] = []
        self.flushed = False
        self.committed = False
        self.rolled_back = False

    def query(self, *models: object) -> _Query:
        self.queries.append(models)
        return _Query(self.rows_by_query.get(models, []))

    def execute(self, statement):
        assert not self.latest_capture_ids
        return _Query([])

    def scalar(self, statement):
        params = statement.compile().params
        url_id = next(
            (
                value
                for value in params.values()
                if isinstance(value, int) and not isinstance(value, bool)
            ),
            None,
        )
        sql = str(statement)
        if "max(get_captures.id)" in sql:
            return self.latest_capture_ids.get(url_id)
        if "full_domains.apex_domain_id" in sql:
            return 1
        if "FROM get_url_states" in sql:
            return next(
                (
                    row
                    for row in self.rows_by_query.get((GetUrlState,), [])
                    if url_id is None or row.url_id == url_id
                ),
                None,
            )
        raise AssertionError(f"unexpected scalar statement: {statement}")

    def add(self, row: object) -> None:
        self.added.append(row)

    def flush(self) -> None:
        self.flushed = True
        for row in self.added:
            if getattr(row, "created_at", None) is None:
                row.created_at = datetime(2026, 8, 23, tzinfo=UTC)

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True
        self.added.clear()


def test_discovery_only_feedback_follows_commit_and_leaves_direct_projection_and_terms_alone() -> None:
    _, state = _url(10, "https://example.com/topic", path="/topic", score=70)
    db = _Db({(GetUrlState,): [state]}, latest_capture_ids={10: 123})
    service = TopicReviewService(storage=MagicMock())
    term, learned = MagicMock(), []

    def learn(features, label, arm, **kwargs):
        assert db.committed
        learned.append((label, kwargs["discovery"], kwargs["capture_id"]))

    service.bind_online_label(learn)
    service.bind_term_label(term)
    row = service.record_page_label(
        db, url_id=10, expected_capture_id=123, features=_features(),
        decision=replace(_decision(PageLabelChoice.ABSTAIN), discovery=PageDiscoveryLabel.USEFUL),
    )
    assert row.label is None and row.discovery is PageDiscoveryLabel.USEFUL
    assert (state.score, state.score_version) == (70, 0)
    assert learned == [("abstain", "useful", 123)]
    term.assert_not_called()
