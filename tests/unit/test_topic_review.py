from __future__ import annotations

from webarchiver.application import topic_review
from webarchiver.application.topic_review import TopicReviewService
from webarchiver.db.enums import TopicPageLabel, TopicTermStatus
from webarchiver.db.models import GetUrl, TopicPageLabelRecord
from webarchiver.storage.shared import path_digest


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
            {"id": 9, "term": "福沢祐巳", "status": TopicTermStatus.PENDING.value, "limit": limit}
        ],
    )

    result = service.mine_content_term_candidates(db, limit=5)

    assert observed == {"session": db, "top_k": 5}
    assert result == {
        "run": {"profile": "content-term-mining-v3", "new_candidates": 1},
        "items": [{"id": 9, "term": "福沢祐巳", "status": "pending", "limit": 5}],
    }


def test_review_queue_serializes_reviewable_candidates() -> None:
    url = _url(10, "https://example.com/topic", path="/topic", topic_score=80, uncertainty=20, score=70)
    suppressed = _url(11, "https://example.com/spam", path="/spam", topic_score=90)
    suppressed.suppression_reason = "review-irrelevant"
    db = _Db({(GetUrl, TopicPageLabelRecord): [(url, None), (suppressed, None)]})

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
            }
        ],
        "has_more": False,
        "next_cursor": None,
    }


def test_record_page_label_applies_label_to_url_suppression_and_scores() -> None:
    url = _url(10, "https://example.com/topic", path="/topic", topic_score=80, uncertainty=20, score=70)
    db = _Db({(GetUrl,): [url]})
    service = TopicReviewService()

    service.record_page_label(db, url_id=10, label=TopicPageLabel.IRRELEVANT, reviewer="alice", evidence=None)
    assert url.suppression_reason == "review-irrelevant"

    service.record_page_label(db, url_id=10, label=TopicPageLabel.STRONG, reviewer="alice", evidence=None)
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
) -> GetUrl:
    return GetUrl(
        id=url_id,
        original_url=original_url,
        is_https=True,
        full_domain_id=1,
        path_digest=path_digest(path),
        path=path,
        is_deleted=False,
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
