from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from site_package_sdk import FeatureVector

from aichiver.application.learning import review as topic_review
from aichiver.application.learning.label_authority import (
    PageLabelSource,
    page_label_source_code,
)
from aichiver.application.learning.providers import (
    PageLabelChoice,
    PageLabelDecision,
    ProviderEvidence,
    ProviderProvenance,
    TermDecision,
    TermDecisionChoice,
)
from aichiver.application.learning.review import (
    PageEvidenceUnavailable,
    TopicReviewService,
)
from aichiver.db.enums import TopicPageLabel, TopicTermStatus
from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    TopicPageLabelRecord,
    TopicTermCandidate,
)
from aichiver.integer_limits import SIGNED_INT32_MAX
from aichiver.learning.topic.features import (
    decode_page_feature_vector,
    encode_page_feature_vector,
    extract_page_features,
)
from aichiver.learning.topic.profile import TopicProfile


def test_mine_content_term_candidates_delegates_to_content_miner(monkeypatch) -> None:
    db = object()
    observed: dict[str, object] = {}

    def fake_mine(session, *, parameters):
        observed["session"] = session
        observed["top_k"] = parameters.top_k
        return {"profile": "content-term-mining-v3", "new_candidates": 1}

    service = TopicReviewService()
    monkeypatch.setattr(topic_review, "mine_topic_terms_from_content", fake_mine)
    monkeypatch.setattr(
        service,
        "list_term_candidates",
        lambda session, *, limit: [
            {
                "id": 9,
                "term": "福沢祐巳",
                "status": TopicTermStatus.PENDING.value,
                "limit": limit,
            }
        ],
    )

    result = service.mine_content_term_candidates(db, limit=5)

    assert observed == {"session": db, "top_k": 5}
    assert result == {
        "run": {"profile": "content-term-mining-v3", "new_candidates": 1},
        "items": [{"id": 9, "term": "福沢祐巳", "status": "pending", "limit": 5}],
    }


def test_term_decision_uses_durable_generation_and_abstain_is_noop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = TopicTermCandidate(
        id=9,
        term="福沢祐巳",
        is_approved=None,
        evidence_json={
            "profile": "content-term-mining-v5",
            "log_odds_z": 3.5,
            "positive_doc_freq": 8,
            "background_doc_freq": 1,
        },
    )
    db = _Db({(TopicTermCandidate,): [candidate]})
    service = TopicReviewService()
    generation_changes: list[bool] = []

    def commit(session: _Db, *, approval_changed: bool) -> int:
        generation_changes.append(approval_changed)
        session.commit()
        return len(generation_changes)

    monkeypatch.setattr(topic_review, "commit_topic_keyword_vocabulary", commit)

    approved = service.record_term_candidate_decision(
        db,
        candidate_id=9,
        decision=_term_decision(TermDecisionChoice.APPROVE),
    )

    assert approved is candidate
    assert candidate.status is TopicTermStatus.APPROVED
    review = candidate.evidence_json["last_review"]
    assert review["decision"] == "approve"
    assert review["source_kind"] == "human"
    assert review["provider"] == "operator-ui"
    assert db.committed is True
    assert generation_changes == [True]

    db.committed = False
    repeated = service.record_term_candidate_decision(
        db,
        candidate_id=9,
        decision=_term_decision(TermDecisionChoice.APPROVE),
    )
    assert repeated is candidate
    assert db.committed is True
    assert generation_changes == [True, False]

    db.committed = False
    before = dict(candidate.evidence_json)
    abstained = service.record_term_candidate_decision(
        db,
        candidate_id=9,
        decision=_term_decision(TermDecisionChoice.ABSTAIN),
    )
    assert abstained is candidate
    assert candidate.evidence_json == before
    assert db.committed is False
    assert generation_changes == [True, False]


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

    result = TopicReviewService().review_queue(db, limit=5)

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

    item = TopicReviewService().review_item(db, url_id=10)

    assert item["url_id"] == 10
    assert item["url"] == "https://example.com/topic"
    assert item["observed_capture_id"] is None
    assert item["evidence_complete"] is False


def test_llm_batch_uses_only_never_labeled_rows(monkeypatch) -> None:
    service = TopicReviewService()
    observed: dict[str, object] = {}
    db = object()

    def queue(db, *, limit, after, unlabeled_only):
        observed.update(
            db=db,
            limit=limit,
            after=after,
            unlabeled_only=unlabeled_only,
        )
        return {"items": [], "has_more": True, "next_cursor": {"url_id": 9}}

    monkeypatch.setattr(service, "review_queue", queue)

    result = service.label_pages_with_provider(
        db,
        provider=object(),  # no item means the provider is intentionally unused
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
        topic_review,
        "runtime_topic_profile",
        lambda _db: TopicProfile(
            canonical_name="Rosarium",
            aliases=(),
            transliterations=(),
            negative_terms=("checkout",),
            seed_urls=(),
            approved_terms=(),
        ),
    )
    monkeypatch.setattr(
        topic_review.capture_lookup,
        "capture_selection",
        lambda _db, *, capture_kind, capture_id: SimpleNamespace(
            capture=SimpleNamespace(url_id=10)
        ),
    )
    monkeypatch.setattr(
        topic_review.capture_lookup,
        "read_selection_bytes",
        lambda _selection: (
            b"<main><p>Rosarium one two three four five six seven stable current "
            b"page evidence is readable.</p></main>"
        ),
    )
    prediction = SimpleNamespace(
        mean_expected_value=0.61,
        trust=0.72,
        member_disagreement=0.08,
        model_confidence=0.75,
        evidence_count=12,
        lineage="page-lineage",
        served_update_counter=33,
    )
    predicted_features: list[FeatureVector] = []

    def predict_page(features: FeatureVector):
        predicted_features.append(features)
        return prediction

    predictor = SimpleNamespace(predict_page=predict_page)

    item = TopicReviewService().review_queue(
        db,
        limit=5,
        predictor=predictor,
    )["items"][0]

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
        "confidence": 0.75,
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
    service = TopicReviewService()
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
    assert row.source_code == page_label_source_code(PageLabelSource.HUMAN)
    assert row.confidence == 0.75
    assert (state.score, state.topic_score, state.uncertainty) == (70, 0, 20)
    assert state.suppression_reason == "operator-policy"
    assert state.score_version == 1
    assert db.flushed is True
    assert db.committed is True
    assert db.rolled_back is False


def test_abstain_does_not_touch_the_database_or_projection() -> None:
    db = _Db({})

    row = TopicReviewService().record_page_label(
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
    service = TopicReviewService()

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
    service = TopicReviewService()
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
    assert row.source_code == page_label_source_code(PageLabelSource.LLM)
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
        TopicReviewService().record_page_label(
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
        TopicReviewService().record_page_label(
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


def test_score_label_fails_atomically_when_version_is_exhausted(monkeypatch) -> None:
    _url_row, state = _url(
        10,
        "https://example.com/topic",
        path="/topic",
        topic_score=80,
        uncertainty=20,
        score=70,
    )
    state.score_version = SIGNED_INT32_MAX
    db = _Db({(GetUrlState,): [state]}, latest_capture_ids={10: 123})
    service = TopicReviewService()
    monkeypatch.setattr(
        service,
        "_authoritative_page_label",
        lambda session, *, url_id: session.added[-1],
    )

    with pytest.raises(RuntimeError, match="exhausted score_version"):
        service.record_page_label(
            db,
            url_id=10,
            decision=_decision(PageLabelChoice.STRONG),
            features=_features(),
            expected_capture_id=123,
        )

    assert (state.score, state.topic_score, state.uncertainty) == (70, 80, 20)
    assert state.suppression_reason is None
    assert db.added == []
    assert db.committed is False
    assert db.rolled_back is True


def test_page_model_rebuild_reads_authoritative_feature_blobs_not_url_state() -> None:
    vector = _features().vector
    row = _label_row(TopicPageLabel.WEAK, row_id=7, source="llm")
    row.url_id = 10
    row.feature_blob = encode_page_feature_vector(vector)
    row.confidence = 0.75
    db = _Db({(TopicPageLabelRecord,): [row]})

    examples = TopicReviewService().export_training_examples(db, limit=25)

    assert examples == [
        {
            "label_id": 7,
            "url_id": 10,
            "label": "weak",
            "target": 0.4,
            "sample_weight": 0.75,
            "source": "llm",
            "features": {
                "schema_version": vector.schema_version,
                "indices": list(vector.indices),
                "readable_char_count": vector.readable_char_count,
                "token_count": vector.token_count,
                "truncated": vector.truncated,
            },
        }
    ]
    assert db.queries == [(TopicPageLabelRecord,)]


@pytest.mark.parametrize("limit", (True, 0, 10_001, 1.5, "10"))
def test_page_model_rebuild_rejects_invalid_limits(limit: object) -> None:
    with pytest.raises(ValueError, match="training example limit"):
        TopicReviewService().page_model_rebuild_examples(_Db({}), limit=limit)  # type: ignore[arg-type]


@pytest.mark.parametrize("batch_size", (True, 0, 1_001, 1.5, "10"))
def test_full_page_rebuild_stream_rejects_invalid_batch_size(
    batch_size: object,
) -> None:
    with pytest.raises(ValueError, match="page rebuild batch size"):
        tuple(
            TopicReviewService().iter_page_model_rebuild_examples(
                _Db({}),  # type: ignore[arg-type]
                batch_size=batch_size,  # type: ignore[arg-type]
            )
        )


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
        source_code=page_label_source_code(PageLabelSource(source)),
    )


def _term_decision(choice: TermDecisionChoice) -> TermDecision:
    return TermDecision(
        decision=choice,
        confidence=0.9,
        provenance=ProviderProvenance(
            source=PageLabelSource.HUMAN,
            provider="operator-ui",
            model=None,
            prompt_version="term-decision-rubric-v1",
        ),
        reason_codes=("operator_review",),
        evidence=()
        if choice is TermDecisionChoice.ABSTAIN
        else (
            ProviderEvidence(
                code="corpus_evidence",
                excerpt="Stable positive corpus evidence.",
            ),
        ),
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
