from __future__ import annotations

from webarchiver.application.topic_review import TopicReviewService
from webarchiver.db.enums import TopicPageLabel, TopicTermStatus
from webarchiver.db.models import TopicPageLabelRecord, TopicTermCandidate, Url


def test_mine_term_candidates_uses_labeled_pages() -> None:
    url = _url(10, "https://example.com/maria-sama/yumi", path="/maria-sama/yumi", topic_score=80)
    label = TopicPageLabelRecord(url_id=10, label=TopicPageLabel.STRONG)
    db = _Db({(Url, TopicPageLabelRecord): [(url, label)], (TopicTermCandidate,): []})

    result = TopicReviewService().mine_term_candidates(db, limit=5)

    assert result
    assert {item["term"] for item in result} >= {"/maria-sama/yumi"}
    assert db.committed is True
    assert all(item["status"] == TopicTermStatus.PENDING.value for item in result)


def test_review_queue_serializes_reviewable_candidates() -> None:
    url = _url(10, "https://example.com/topic", path="/topic", topic_score=80, uncertainty=20, score=70)
    suppressed = _url(11, "https://example.com/spam", path="/spam", topic_score=90, state="suppressed")
    suppressed.suppression_reason = "review-irrelevant"
    db = _Db({(Url, TopicPageLabelRecord): [(url, None), (suppressed, None)]})

    result = TopicReviewService().review_queue(db, limit=5)

    assert result == [
        {
            "url_id": 10,
            "url": "https://example.com/topic",
            "state": "queued",
            "topic_hit_score": 80,
            "topic_uncertainty_score": 20,
            "priority_score": 70,
            "review_reason": "high-topic",
        }
    ]


def test_record_page_label_applies_label_to_url_state_and_scores() -> None:
    url = _url(10, "https://example.com/topic", path="/topic", topic_score=80, uncertainty=20, score=70)
    db = _Db({(Url,): [url]})
    service = TopicReviewService()

    service.record_page_label(db, url_id=10, label=TopicPageLabel.IRRELEVANT, reviewer="alice", evidence=None)
    assert url.state == "suppressed"
    assert url.suppression_reason == "review-irrelevant"

    service.record_page_label(db, url_id=10, label=TopicPageLabel.STRONG, reviewer="alice", evidence=None)
    assert url.state == "queued"
    assert url.suppression_reason is None
    assert (url.score, url.topic_score, url.uncertainty) == (100, 100, 0)

    service.record_page_label(db, url_id=10, label=TopicPageLabel.WEAK, reviewer="alice", evidence=None)
    assert (url.score, url.topic_score, url.uncertainty) == (40, 40, 60)
    assert len(db.added) == 3
    assert db.committed is True


def _url(
    url_id: int,
    original_url: str,
    *,
    path: str,
    topic_score: int = 0,
    uncertainty: int = 100,
    score: int = 0,
    state: str = "queued",
) -> Url:
    return Url(
        id=url_id,
        original_url=original_url,
        scheme_code=2,
        method_code=1,
        full_domain_id=1,
        path=path,
        is_deleted=False,
        state=state,
        score=score,
        topic_score=topic_score,
        uncertainty=uncertainty,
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

    def order_by(self, *_args):
        return self

    def limit(self, _limit):
        return self

    def all(self):
        return self.rows

    def one_or_none(self):
        return self.rows[0] if self.rows else None


class _Db:
    def __init__(self, rows_by_query: dict[tuple[object, ...], list[object]]) -> None:
        self.rows_by_query = rows_by_query
        self.added: list[object] = []
        self.committed = False

    def query(self, *models: object) -> _Query:
        return _Query(self.rows_by_query.get(models, []))

    def add(self, row: object) -> None:
        self.added.append(row)

    def commit(self) -> None:
        self.committed = True
