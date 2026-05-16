from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import Mock

from webarchiver.db.enums import TopicPageLabel, TopicTermApprovalStatus
from webarchiver.db.models import TopicFrontierState, TopicPageLabelRecord, TopicTermApproval, TopicTermCandidate, Url
from webarchiver.topic_review import TopicReviewService


class _FakeReviewQuery:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def join(self, *args: object) -> "_FakeReviewQuery":
        return self

    def outerjoin(self, *args: object) -> "_FakeReviewQuery":
        return self

    def filter(self, *args: object) -> "_FakeReviewQuery":
        return self

    def order_by(self, *args: object) -> "_FakeReviewQuery":
        return self

    def limit(self, value: int) -> "_FakeReviewQuery":
        return self

    def all(self) -> list[object]:
        return self._rows

    def one_or_none(self) -> object | None:
        if not self._rows:
            return None
        if len(self._rows) > 1:
            raise AssertionError(f"Expected one row, found {len(self._rows)}")
        return self._rows[0]


class _FakeReviewDb:
    def __init__(self, rows: list[object]) -> None:
        self.rows = rows
        self.queries: list[tuple[object, ...]] = []

    def query(self, *models: object) -> _FakeReviewQuery:
        self.queries.append(models)
        return _FakeReviewQuery(self.rows)


def _url(url_id: int, url: str, *, deleted: bool = False) -> Url:
    return Url(
        id=url_id,
        full_domain_id=1,
        scheme_code=1,
        method_code=1,
        path="/topic",
        original_url=url,
        is_deleted=deleted,
    )


def _state(
    url_id: int,
    *,
    topic_score: int,
    uncertainty_score: int,
    crawl_status: str = "queued",
    suppression_reason: str | None = None,
) -> TopicFrontierState:
    return TopicFrontierState(
        id=url_id,
        url_id=url_id,
        discovered_at=datetime(2026, 5, 16, 8, url_id % 60, tzinfo=UTC),
        discovery_depth=1,
        crawl_status=crawl_status,
        priority_score=topic_score,
        topic_score=topic_score,
        uncertainty_score=uncertainty_score,
        score_breakdown_json={"anchor_match": min(topic_score, 40)},
        suppression_reason=suppression_reason,
        selected_count=0,
        success_count=0,
        failure_count=0,
    )


def test_review_queue_returns_unlabeled_high_topic_and_uncertain_frontier_candidates() -> None:
    labeled = TopicPageLabelRecord(url_id=4, label=TopicPageLabel.STRONG)
    db = _FakeReviewDb(
        [
            (_state(1, topic_score=40, uncertainty_score=90), _url(1, "https://example.com/uncertain"), None),
            (_state(2, topic_score=80, uncertainty_score=20), _url(2, "https://example.com/high-topic"), None),
            (_state(3, topic_score=10, uncertainty_score=100), _url(3, "https://example.com/low-topic"), None),
            (_state(4, topic_score=95, uncertainty_score=90), _url(4, "https://example.com/labeled"), labeled),
            (
                _state(5, topic_score=99, uncertainty_score=99, suppression_reason="domain-banned"),
                _url(5, "https://example.com/suppressed"),
                None,
            ),
            (_state(6, topic_score=99, uncertainty_score=99, crawl_status="retired"), _url(6, "https://example.com/retired"), None),
        ]
    )
    service = TopicReviewService()

    items = service.review_queue(db, limit=3)

    assert db.queries == [(TopicFrontierState, Url, TopicPageLabelRecord)]
    assert [item["url_id"] for item in items] == [2, 1, 3]
    assert items[0] == {
        "url_id": 2,
        "url": "https://example.com/high-topic",
        "crawl_status": "queued",
        "topic_hit_score": 80,
        "topic_uncertainty_score": 20,
        "priority_score": 80,
        "score_breakdown": {"anchor_match": 40},
        "discovered_at": "2026-05-16T08:02:00+00:00",
        "review_reason": "high-topic",
    }
    assert items[1]["review_reason"] == "uncertain-topic"


def test_list_term_candidates_returns_pending_candidates_with_evidence() -> None:
    candidate = TopicTermCandidate(
        id=9,
        term="福沢祐巳",
        evidence_json={"strong_count": 4, "irrelevant_count": 0},
        status=TopicTermApprovalStatus.PENDING,
    )
    db = _FakeReviewDb([candidate])
    service = TopicReviewService()

    items = service.list_term_candidates(db, limit=10)

    assert db.queries == [(TopicTermCandidate,)]
    assert items == [
        {
            "id": 9,
            "term": "福沢祐巳",
            "status": "pending",
            "evidence": {"strong_count": 4, "irrelevant_count": 0},
        }
    ]


def test_record_term_candidate_decision_updates_candidate_and_appends_approval() -> None:
    candidate = TopicTermCandidate(
        id=9,
        term="福沢祐巳",
        evidence_json={"strong_count": 4},
        status=TopicTermApprovalStatus.PENDING,
    )
    db = Mock()
    db.query.return_value.filter.return_value.one_or_none.return_value = candidate
    service = TopicReviewService()

    result = service.record_term_candidate_decision(
        db,
        candidate_id=9,
        status=TopicTermApprovalStatus.APPROVED,
        reviewer="operator",
    )

    approval = db.add.call_args.args[0]
    assert isinstance(approval, TopicTermApproval)
    assert approval.candidate_id == 9
    assert approval.status == TopicTermApprovalStatus.APPROVED
    assert approval.reviewer == "operator"
    assert candidate.status == TopicTermApprovalStatus.APPROVED
    assert result is candidate
    db.commit.assert_called_once_with()


def test_record_page_label_is_append_only() -> None:
    db = Mock()
    db.query.return_value.filter.return_value.one_or_none.return_value = None
    service = TopicReviewService()

    service.record_page_label(
        db,
        url_id=11,
        label=TopicPageLabel.STRONG,
        reviewer="operator",
        evidence={"reason": "canonical alias in title"},
    )

    added = db.add.call_args.args[0]
    assert added.url_id == 11
    assert added.label == TopicPageLabel.STRONG
    assert added.reviewer == "operator"
    assert added.evidence_json == {"reason": "canonical alias in title"}


def test_record_page_label_suppresses_irrelevant_frontier_state() -> None:
    state = _state(11, topic_score=70, uncertainty_score=40)
    db = Mock()
    db.query.return_value.filter.return_value.one_or_none.return_value = state
    service = TopicReviewService()

    service.record_page_label(
        db,
        url_id=11,
        label=TopicPageLabel.IRRELEVANT,
        reviewer="operator",
        evidence={"reason": "false positive"},
    )

    assert state.crawl_status == "suppressed"
    assert state.suppression_reason == "review-irrelevant"
    assert state.topic_score == 70
    assert state.uncertainty_score == 40
    db.commit.assert_called_once_with()


def test_record_page_label_boosts_strong_frontier_state_and_clears_suppression() -> None:
    state = _state(11, topic_score=30, uncertainty_score=80, crawl_status="suppressed", suppression_reason="low-topic")
    db = Mock()
    db.query.return_value.filter.return_value.one_or_none.return_value = state
    service = TopicReviewService()

    service.record_page_label(
        db,
        url_id=11,
        label=TopicPageLabel.STRONG,
        reviewer="operator",
        evidence={"reason": "confirmed topic page"},
    )

    assert state.crawl_status == "revisit"
    assert state.suppression_reason is None
    assert state.priority_score == 100
    assert state.topic_score == 100
    assert state.uncertainty_score == 0


def test_record_page_label_keeps_weak_frontier_state_reviewable_with_lower_priority() -> None:
    state = _state(11, topic_score=90, uncertainty_score=10)
    db = Mock()
    db.query.return_value.filter.return_value.one_or_none.return_value = state
    service = TopicReviewService()

    service.record_page_label(
        db,
        url_id=11,
        label=TopicPageLabel.WEAK,
        reviewer="operator",
        evidence={"reason": "related but low value"},
    )

    assert state.crawl_status == "queued"
    assert state.suppression_reason is None
    assert state.priority_score == 40
    assert state.topic_score == 40
    assert state.uncertainty_score == 60


def test_export_training_example_captures_link_and_label() -> None:
    db = Mock()
    service = TopicReviewService()

    service.export_training_example(
        db,
        url_id=12,
        source_url="https://example.com/post/1",
        target_url="https://other.example.org/topic/maria-sama",
        label="weak",
        features={"anchor_text": "マリみて", "dom_region": "main"},
    )

    added = db.add.call_args.args[0]
    assert added.url_id == 12
    assert added.label == "weak"
    assert added.features_json["anchor_text"] == "マリみて"


def test_export_training_examples_returns_labeled_urls_with_frontier_score_features() -> None:
    label = TopicPageLabelRecord(
        id=20,
        url_id=2,
        label=TopicPageLabel.WEAK,
        reviewer="operator",
        evidence_json={"note": "probably related"},
    )
    state = _state(2, topic_score=80, uncertainty_score=20)
    db = _FakeReviewDb([(label, _url(2, "https://example.com/high-topic"), state)])
    service = TopicReviewService()

    items = service.export_training_examples(db, limit=10)

    assert db.queries == [(TopicPageLabelRecord, Url, TopicFrontierState)]
    assert items == [
        {
            "url_id": 2,
            "url": "https://example.com/high-topic",
            "label": "weak",
            "reviewer": "operator",
            "evidence": {"note": "probably related"},
            "features": {
                "topic_hit_score": 80,
                "topic_uncertainty_score": 20,
                "priority_score": 80,
                "crawl_status": "queued",
                "score_breakdown": {"anchor_match": 40},
            },
        }
    ]
