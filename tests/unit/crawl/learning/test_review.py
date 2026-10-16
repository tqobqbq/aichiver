from __future__ import annotations

from unittest.mock import MagicMock

from datetime import UTC, datetime
from types import SimpleNamespace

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
from aichiver.db.enums import PageLabelSource, TopicPageLabel, TopicTermStatus
from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    TopicPageLabelRecord,
    TopicTermCandidate,
)
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.topic.features import (
    decode_page_feature_vector,
    encode_page_feature_vector,
    extract_page_features,
)


def test_term_decision_commits_through_the_vocabulary_gate() -> None:
    candidate = TopicTermCandidate(
        id=9,
        term="福沢祐巳",
        is_approved=None,
        reviewed_at=None,
    )
    db = _Db({(TopicTermCandidate,): [candidate]})
    service = TopicReviewService(storage=MagicMock())
    gated: list[bool | None] = []

    def commit(session: _Db) -> None:
        gated.append(candidate.is_approved)
        session.commit()

    matcher = SimpleNamespace(commit_review=commit)

    approved = service.record_term_candidate_decision(
        db, candidate_id=9, approved=True, matcher=matcher,
    )

    assert approved is candidate
    assert candidate.status is TopicTermStatus.APPROVED
    assert isinstance(candidate.reviewed_at, datetime)
    assert db.committed is True

    rejected = service.record_term_candidate_decision(
        db, candidate_id=9, approved=False, matcher=matcher,
    )
    assert rejected is candidate
    assert candidate.status is TopicTermStatus.REJECTED
    assert gated == [True, False]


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
                    "e1": None,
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

    def queue(db, *, vocabulary, limit, after, unlabeled_only):
        observed.update(
            db=db,
            vocabulary=vocabulary,
            limit=limit,
            after=after,
            unlabeled_only=unlabeled_only,
        )
        return {"items": [], "has_more": True, "next_cursor": {"url_id": 9}}

    monkeypatch.setattr(service, "review_queue", queue)

    vocabulary = KeywordMatcherSnapshot(version="test", primary_terms=("topic",))
    result = service.label_pages_with_provider(
        db,
        provider=object(),  # no item means the provider is intentionally unused
        vocabulary=vocabulary,
        limit=7,
    )

    assert observed == {
        "db": db,
        "vocabulary": vocabulary,
        "limit": 7,
        "after": None,
        "unlabeled_only": True,
    }
    assert result["processed_count"] == 0
    assert result["has_more"] is True
    assert result["next_cursor"] == {"url_id": 9}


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
            capture=SimpleNamespace(url_id=10)
        ),
    )
    storage = MagicMock()
    read_bytes = MagicMock(return_value=(
        b"<main><p>Rosarium one two three four five six seven stable current "
        b"page evidence is readable.</p></main>"
    ))
    monkeypatch.setattr(
        topic_review.capture_lookup, "read_selection_bytes", read_bytes,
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
        "e1": 0.3,
        "v": 0.58,
        "uncertainty": 0.3,
    }


def test_record_page_label_persists_immutable_x_before_projection(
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
        lambda session, *, url_id: session.added[-1],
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
    assert decode_page_feature_vector(bytes(row.feature_blob)) == features.vector
    assert row.source is PageLabelSource.HUMAN
    assert row.confidence == 0.75
    assert (state.score, state.topic_score, state.uncertainty) == (70, 0, 20)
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
    ) == (70, 40, None, 31)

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


def test_later_llm_label_cannot_change_a_human_projection(monkeypatch) -> None:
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

    assert row is not None
    assert row.source is PageLabelSource.LLM
    assert (state.score, state.topic_score, state.uncertainty, state.score_version) == (
        100,
        100,
        0,
        0,
    )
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


def test_page_model_rebuild_reads_authoritative_feature_blobs_not_url_state() -> None:
    vector = _features().vector
    row = _label_row(TopicPageLabel.WEAK, row_id=7, source="llm")
    row.url_id = 10
    row.feature_blob = encode_page_feature_vector(vector)
    row.confidence = 0.75
    db = _Db({(TopicPageLabelRecord,): [row]})

    (example,) = TopicReviewService(storage=MagicMock()).iter_page_model_rebuild_examples(db)

    assert (example.label_id, example.url_id) == (7, 10)
    assert example.label is TopicPageLabel.WEAK
    assert (example.target, example.sample_weight) == (0.4, 0.75)
    assert example.source is PageLabelSource.LLM
    assert example.features == vector
    assert db.queries == [(TopicPageLabelRecord,)]


def test_full_page_rebuild_stream_accepts_the_whole_signed_url_id_range() -> None:
    blob = encode_page_feature_vector(_features().vector)
    rows = []
    for url_id in (SIGNED_INT32_MIN, -1, 0, SIGNED_INT32_MAX):
        row = _label_row(TopicPageLabel.STRONG, row_id=url_id)
        row.url_id = url_id
        row.feature_blob = blob
        rows.append(row)
    service = TopicReviewService(storage=MagicMock())

    examples = tuple(
        service.iter_page_model_rebuild_examples(_Db({(TopicPageLabelRecord,): rows}))
    )

    assert [(example.label_id, example.url_id) for example in examples] == [
        (SIGNED_INT32_MIN, SIGNED_INT32_MIN),
        (-1, -1),
        (0, 0),
        (SIGNED_INT32_MAX, SIGNED_INT32_MAX),
    ]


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
