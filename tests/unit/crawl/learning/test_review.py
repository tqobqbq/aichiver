from __future__ import annotations

from unittest.mock import MagicMock

from datetime import UTC, datetime
from types import SimpleNamespace
from threading import Barrier, Event, get_ident
from concurrent.futures import ThreadPoolExecutor

import pytest
from site_package_sdk import FeatureVector

from aichiver.crawl.learning import review as topic_review
from aichiver.crawl.learning.providers import (
    PageLabelChoice,
    PageLabelDecision,
    ProviderEvidence,
    ProviderProvenance,
)
from aichiver.crawl.learning.review import (
    PageEvidenceUnavailable,
    TopicReviewService,
)
from aichiver.db.enums import PageLabelSource, TopicPageLabel
from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    TopicPageLabelRecord,
)
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.topic.features import (
    extract_page_features,
)


def test_term_decision_updates_the_streaming_matcher_without_a_database() -> None:
    service = TopicReviewService(storage=MagicMock())
    matcher = SimpleNamespace(review=MagicMock(return_value={"term": "福沢祐巳", "decision": "pin"}))
    result = service.record_term_candidate_decision(term="福沢祐巳", decision="pin", matcher=matcher)
    assert result == {"term": "福沢祐巳", "decision": "pin"}
    matcher.review.assert_called_once_with("福沢祐巳", "pin")


def test_review_queue_serializes_reviewable_candidates() -> None:
    url, url_state = _url(
        10,
        "https://example.com/topic",
        path="/topic",
        topic_score=80,
        uncertainty=20,
        score=70,
    )
    suppressed, suppressed_state = _url(
        11, "https://example.com/spam", path="/spam", topic_score=90
    )
    suppressed_state.suppression_reason = "review-irrelevant"
    domain = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    apex = ApexDomain(id=1, apex_hostname="example.com")
    db = _Db(
        {
            (GetUrl, GetUrlState, FullDomain, ApexDomain): [
                (url, url_state, domain, apex),
                (suppressed, suppressed_state, domain, apex),
            ]
        }
    )

    result = TopicReviewService(storage=MagicMock()).review_queue(db, vocabulary=None, limit=5)

    assert result == {
        "items": [
            {
                "url_id": 10,
                "url": "https://example.com/topic",
                "topic_hit_score": 80,
                "topic_uncertainty_score": 20,
                "priority_score": 70,
                "review_reason": "high-topic",
                "observed_capture_id": None,
                "page_evidence": None,
                "evidence_complete": False,
                "page_direct_model": None,
                "current_projection": {
                    "d": 0.8,
                    "e1": None, "discovery": None,
                    "v": 0.7,
                    "uncertainty": 0.2,
                },
            }
        ],
        "has_more": False,
        "next_cursor": None,
    }


def test_exact_review_item_keeps_labeled_or_suppressed_pages_correctable() -> None:
    url, state = _url(
        10,
        "https://example.com/topic",
        path="/topic",
        topic_score=80,
        uncertainty=20,
        score=70,
    )
    state.suppression_reason = "operator-policy"
    domain = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    apex = ApexDomain(id=1, apex_hostname="example.com")
    db = _Db(
        {(GetUrl, GetUrlState, FullDomain, ApexDomain): [(url, state, domain, apex)]}
    )

    item = TopicReviewService(storage=MagicMock()).review_item(db, url_id=10, vocabulary=None)

    assert item["url_id"] == 10
    assert item["url"] == "https://example.com/topic"
    assert item["observed_capture_id"] is None
    assert item["evidence_complete"] is False


def test_llm_batch_uses_only_never_labeled_rows(monkeypatch) -> None:
    service = TopicReviewService(storage=MagicMock())
    observed: dict[str, object] = {}
    db = object()

    def queue(db, *, limit, after, unlabeled_only):
        observed.update(
            db=db,
            limit=limit,
            after=after,
            unlabeled_only=unlabeled_only,
        )
        return [], {"url_id": 9}

    monkeypatch.setattr(service, "_review_page", queue)

    vocabulary = KeywordMatcherSnapshot(version="test", primary_terms=("topic",))
    result = service.label_pages_with_provider(
        db,
        provider=object(),  # no item means the provider is intentionally unused
        vocabulary=vocabulary,
        limit=7,
    )

    assert observed == {
        "db": db,
        "limit": 7,
        "after": None,
        "unlabeled_only": True,
    }
    assert result["processed_count"] == 0
    assert result["has_more"] is True
    assert result["next_cursor"] == {"url_id": 9}


def test_manual_llm_batch_parallelizes_only_provider_calls_and_keeps_output_order(monkeypatch):
    service = TopicReviewService(storage=MagicMock())
    caller = get_ident()
    barrier = Barrier(3)
    features = extract_page_features('<article><p>Enough primary page evidence to classify its direct relevance to our topic.</p></article>')
    decision = PageLabelDecision(
        PageLabelChoice.WEAK, 0.8,
        ProviderProvenance(PageLabelSource.LLM, 'test', 'test', 'test'),
        ('partial',), (ProviderEvidence('content', 'Enough primary page evidence'),),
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
    assert [row['url_id'] for row in result['items']] == [0, 1, 2]
    assert database_threads == [caller] * 6


def test_manual_batch_applies_live_dispatch_limits_without_starting_all_rows(monkeypatch):
    service = TopicReviewService(storage=MagicMock())
    limit = [1]
    lowered = Event()
    entered = [Event() for _ in range(4)]
    release = [Event() for _ in range(4)]
    features = extract_page_features('<article><p>Enough primary page evidence to classify its direct relevance to our topic.</p></article>')
    decision = PageLabelDecision(
        PageLabelChoice.WEAK, 0.8,
        ProviderProvenance(PageLabelSource.LLM, 'test', 'test', 'test'),
        ('partial',), (ProviderEvidence('content', 'Enough primary page evidence'),),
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
    assert [row['url_id'] for row in result['items']] == [0, 1, 2, 3]
    assert result['persisted_count'] == 4


def test_review_queue_includes_bounded_page_evidence_and_model_projection(
    monkeypatch,
) -> None:
    url, state = _url(
        10,
        "https://example.com/topic",
        path="/topic",
        topic_score=40,
        uncertainty=30,
        score=58,
    )
    state.one_hop_score = 30
    domain = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    apex = ApexDomain(id=1, apex_hostname="example.com")
    db = _Db(
        {(GetUrl, GetUrlState, FullDomain, ApexDomain): [(url, state, domain, apex)]},
        latest_capture_ids={10: 123},
    )
    monkeypatch.setattr(
        topic_review.capture_lookup,
        "capture_selection",
        lambda _db, *, capture_kind, capture_id: SimpleNamespace(
            capture=SimpleNamespace(url_id=10, http_status=200, error_kind=None), response_content_type="text/html",
        ),
    )
    storage = MagicMock()
    read_bytes = MagicMock(return_value=(
        b"<main><p>Rosarium one two three four five six seven stable current "
        b"page evidence is readable.</p></main>"
    ))
    monkeypatch.setattr(
        topic_review.capture_lookup, "read_decoded_selection_bytes", read_bytes,
    )
    prediction = SimpleNamespace(
        mean_expected_value=0.61,
        trust=0.72,
        member_disagreement=0.08,
        evidence_count=12,
        lineage="page-lineage",
        served_update_counter=33,
    )
    predicted_features: list[FeatureVector] = []

    def review_page_prediction(features: FeatureVector):
        # New evidence arriving during serialization must not relabel old X.
        db.latest_capture_ids[10] = 124
        predicted_features.append(features)
        return prediction

    predictor = SimpleNamespace(review_page_prediction=review_page_prediction)

    item = TopicReviewService(storage=storage).review_queue(
        db,
        vocabulary=KeywordMatcherSnapshot.from_terms(
            version="test", canonical_name="Rosarium", negative_terms=("checkout",),
        ),
        limit=5,
        predictor=predictor,
    )["items"][0]

    assert read_bytes.call_count == 1
    assert read_bytes.call_args.kwargs["storage"] is storage
    assert item["observed_capture_id"] == "123"
    assert len(predicted_features) == 1
    assert type(predicted_features[0]) is FeatureVector
    assert item["evidence_complete"] is True
    assert item["page_evidence"]["keyword_matches"] == [
        {"term": "rosarium", "kind": "approved", "occurrences": 1}
    ]
    assert item["page_direct_model"] == {
        "mean": 0.61,
        "trust": 0.72,
        "disagreement": 0.08,
        "evidence_count": 12,
        "lineage": "page-lineage",
        "served_update_counter": 33,
    }
    assert item["current_projection"] == {
        "d": 0.4,
        "e1": 0.3, "discovery": None,
        "v": 0.58,
        "uncertainty": 0.3,
    }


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
    provider = SimpleNamespace(label=MagicMock(return_value=_decision(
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


def test_record_page_label_keeps_only_current_metadata_and_consumes_x_after_commit(
    monkeypatch,
) -> None:
    _url_row, state = _url(
        10,
        "https://example.com/topic",
        path="/topic",
        topic_score=80,
        uncertainty=20,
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
    assert row.confidence == 0.75
    assert (state.score, state.topic_score, state.uncertainty) == (0, 0, 20)
    assert state.suppression_reason == "operator-policy"
    assert state.score_version == 1
    assert db.flushed is True
    assert db.committed is True
    assert db.rolled_back is False


def test_abstain_does_not_touch_the_database_or_projection() -> None:
    db = _Db({})

    row = TopicReviewService(storage=MagicMock()).record_page_label(
        db,
        url_id=10,
        decision=_decision(PageLabelChoice.ABSTAIN),
        features=_features(),
        expected_capture_id=123,
    )

    assert row is None
    assert db.queries == []
    assert db.added == []
    assert db.flushed is False
    assert db.committed is False
    assert db.rolled_back is False


def test_page_label_projection_obeys_d_e1_value_semantics() -> None:
    service = TopicReviewService(storage=MagicMock())

    _url_row, weak_unknown = _url(
        1, "https://example.com/weak", path="/weak", score=70, uncertainty=31
    )
    service._apply_authoritative_page_label(
        weak_unknown,
        _label_row(TopicPageLabel.WEAK),
    )
    assert (
        weak_unknown.score,
        weak_unknown.topic_score,
        weak_unknown.one_hop_score,
        weak_unknown.uncertainty,
    ) == (40, 40, None, 31)

    _url_row, weak_known = _url(
        2, "https://example.com/weak-e1", path="/weak-e1", score=5, uncertainty=32
    )
    weak_known.one_hop_score = 50
    service._apply_authoritative_page_label(
        weak_known,
        _label_row(TopicPageLabel.WEAK),
    )
    assert (
        weak_known.score,
        weak_known.topic_score,
        weak_known.one_hop_score,
        weak_known.uncertainty,
    ) == (70, 40, 50, 32)

    _url_row, irrelevant_known = _url(
        3,
        "https://example.com/irrelevant-e1",
        path="/irrelevant-e1",
        score=91,
        uncertainty=33,
    )
    irrelevant_known.one_hop_score = 60
    irrelevant_known.suppression_reason = "operator-policy"
    service._apply_authoritative_page_label(
        irrelevant_known,
        _label_row(TopicPageLabel.IRRELEVANT),
    )
    assert (
        irrelevant_known.score,
        irrelevant_known.topic_score,
        irrelevant_known.one_hop_score,
        irrelevant_known.uncertainty,
    ) == (60, 0, 60, 33)
    assert irrelevant_known.suppression_reason == "operator-policy"

    _url_row, strong = _url(
        4, "https://example.com/strong", path="/strong", score=3, uncertainty=99
    )
    strong.one_hop_score = 12
    service._apply_authoritative_page_label(
        strong,
        _label_row(TopicPageLabel.STRONG),
    )
    assert (strong.score, strong.topic_score, strong.one_hop_score, strong.uncertainty) == (
        100,
        100,
        12,
        0,
    )


def test_latest_valid_label_replaces_human_or_llm_current_state(monkeypatch) -> None:
    _url_row, state = _url(
        10,
        "https://example.com/topic",
        path="/topic",
        topic_score=100,
        uncertainty=0,
        score=100,
    )
    db = _Db({(GetUrlState,): [state]}, latest_capture_ids={10: 123})
    service = TopicReviewService(storage=MagicMock())
    human = _label_row(TopicPageLabel.STRONG, row_id=99, source="human")
    monkeypatch.setattr(
        service,
        "_authoritative_page_label",
        lambda _session, *, url_id: human,
    )

    row = service.record_page_label(
        db,
        url_id=10,
        decision=_decision(PageLabelChoice.IRRELEVANT, source=PageLabelSource.LLM),
        features=_features(),
        expected_capture_id=123,
    )

    assert row is human
    assert row.label is TopicPageLabel.IRRELEVANT
    assert row.source is PageLabelSource.LLM
    assert (state.topic_score, state.score_version) == (0, 1)
    assert db.added == []
    assert db.committed is True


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
        topic_score=80,
        uncertainty=20,
        score=70,
    )
    db = _Db({(GetUrlState,): [state]}, latest_capture_ids={10: 124})

    with pytest.raises(PageEvidenceUnavailable, match="evidence changed"):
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
    assert (state.score, state.topic_score, state.score_version) == (70, 80, 0)


@pytest.mark.parametrize("eligible,notify", [(True, True), (False, True), (True, False)])
def test_online_label_callback_runs_only_after_commit_for_fast_feedback(eligible, notify) -> None:
    _, state = _url(10, "https://example.com/topic", path="/topic")
    state.learning_capture_id = 123 if eligible else 122
    db = _Db({(GetUrlState,): [state]}, latest_capture_ids={10: 123})
    service = TopicReviewService(storage=MagicMock())
    observed = []
    features = _features()
    decision = _decision(PageLabelChoice.WEAK)

    def consume(url_id, passed_features, passed_decision):
        assert db.committed
        observed.append((url_id, passed_features, passed_decision))

    service.bind_online_label(consume)
    service.record_page_label(db, url_id=10, decision=decision, features=features,
        expected_capture_id=123, notify_learning=notify)
    assert observed == ([(10, features, decision)] if eligible and notify else [])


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
    monkeypatch.setattr(topic_review.capture_lookup, "capture_selection", lambda *_a, **_k:
        SimpleNamespace(capture=SimpleNamespace(url_id=10, http_status=status, error_kind=None), response_content_type=media))
    monkeypatch.setattr(topic_review.capture_lookup, "read_decoded_selection_bytes", lambda *_a, **_k: body)
    assert TopicReviewService(storage=MagicMock()).page_evidence(db, url_id=10, vocabulary=None) is None


def _url(
    url_id: int,
    original_url: str,
    *,
    path: str,
    topic_score: int = 0,
    uncertainty: int = 100,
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
        topic_score=topic_score,
        uncertainty=uncertainty,
        score_version=0,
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
        confidence=0.75,
        provenance=ProviderProvenance(
            source=source,
            provider="operator-ui" if source is PageLabelSource.HUMAN else "openai",
            model=None if source is PageLabelSource.HUMAN else "gpt-example",
            prompt_version="page-label-rubric-v1",
        ),
        reason_codes=("insufficient_content",) if label is PageLabelChoice.ABSTAIN else ("reviewed",),
        evidence=()
        if label is PageLabelChoice.ABSTAIN
        else (ProviderEvidence(code="primary_content", excerpt="Bounded evidence."),),
    )


def _label_row(
    label: TopicPageLabel,
    *,
    row_id: int = 1,
    source: str = "human",
) -> TopicPageLabelRecord:
    return TopicPageLabelRecord(
        id=row_id,
        url_id=10,
        created_at=datetime(2026, 8, 23, tzinfo=UTC),
        label=label,
        source=PageLabelSource(source),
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
        for index, row in enumerate(self.added, start=1):
            if getattr(row, "id", None) is None:
                row.id = index
            if getattr(row, "created_at", None) is None:
                row.created_at = datetime(2026, 8, 23, tzinfo=UTC)

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True
        self.added.clear()
