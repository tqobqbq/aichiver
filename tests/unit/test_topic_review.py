from __future__ import annotations

from webarchiver.application.topic_review import TopicReviewService
from webarchiver.db.enums import TopicPageLabel, TopicTermStatus
from webarchiver.db.models import TopicFrontierState, TopicPageLabelRecord, TopicTermCandidate, Url


def test_mine_term_candidates_uses_labeled_frontier_pages() -> None:
    state = TopicFrontierState(
        id=1,
        url_id=10,
        crawl_status="queued",
        priority_score=80,
        topic_score=80,
        uncertainty_score=20,
        score_breakdown_json={"approved_term_match": 10},
        metadata_json={"topic_feature_log": {"matched_terms": ["Maria-sama", "Yumi"]}},
    )
    url = Url(id=10, original_url="https://example.com/maria-sama/yumi", scheme_code=2, method_code=1, full_domain_id=1, path="/maria-sama/yumi", is_deleted=False)
    label = TopicPageLabelRecord(url_id=10, label=TopicPageLabel.STRONG)
    db = _Db({(TopicFrontierState, Url, TopicPageLabelRecord): [(state, url, label)], (TopicTermCandidate,): []})

    result = TopicReviewService().mine_term_candidates(db, limit=5)

    assert result
    assert {item["term"] for item in result} >= {"/maria-sama/yumi"}
    assert db.committed is True
    assert all(item["status"] == TopicTermStatus.PENDING.value for item in result)


def test_review_queue_serializes_reviewable_candidates() -> None:
    state = TopicFrontierState(
        id=1,
        url_id=10,
        crawl_status="queued",
        priority_score=70,
        topic_score=80,
        uncertainty_score=20,
        score_breakdown_json={"approved_term_match": 10},
    )
    url = Url(id=10, original_url="https://example.com/topic", scheme_code=2, method_code=1, full_domain_id=1, path="/topic", is_deleted=False)
    db = _Db({(TopicFrontierState, Url, TopicPageLabelRecord): [(state, url, None)]})

    result = TopicReviewService().review_queue(db, limit=5)

    assert result == [
        {
            "url_id": 10,
            "url": "https://example.com/topic",
            "crawl_status": "queued",
            "topic_hit_score": 80,
            "topic_uncertainty_score": 20,
            "priority_score": 70,
            "score_breakdown": {"approved_term_match": 10},
            "discovered_at": None,
            "review_reason": "high-topic",
        }
    ]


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
