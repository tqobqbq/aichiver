from __future__ import annotations

from webarchiver.application.topic_active_learning import select_candidates, topic_score_bucket
from webarchiver.db.enums import TopicPageLabel
from webarchiver.db.models import TopicFrontierState, TopicPageLabelRecord, Url


def test_select_candidates_filters_labeled_urls_and_keeps_payload_compact() -> None:
    uncertain = _state(1, topic_score=49, uncertainty_score=92)
    novel = _state(2, topic_score=78, uncertainty_score=35, novelty_score=88)
    labeled = _state(3, topic_score=80, uncertainty_score=90)
    db = _Db(
        {
            (TopicFrontierState, Url): [
                (uncertain, _url(1, "https://example.com/uncertain")),
                (novel, _url(2, "https://example.com/novel")),
                (labeled, _url(3, "https://example.com/labeled")),
            ],
            (TopicPageLabelRecord,): [TopicPageLabelRecord(url_id=3, label=TopicPageLabel.STRONG)],
        }
    )

    result = select_candidates(db, active_scorer_version="topic-link-rule-v1", limit=2, candidate_pool_limit=10)

    assert result["source"] == "topic_frontier_states_join_urls"
    assert result["returned_count"] == 2
    assert [item["url_id"] for item in result["items"]] == [2, 1]
    assert result["reason_counts"] == {"novel_link_neighborhood": 1, "uncertain_topic_score": 1}
    assert "https://" not in str(result)
    assert db.queries == [(TopicFrontierState, Url), (TopicPageLabelRecord,)]


def test_topic_score_bucket_is_stable() -> None:
    assert [topic_score_bucket(score) for score in (0, 20, 40, 60, 80)] == [
        "0-19",
        "20-39",
        "40-59",
        "60-79",
        "80-100",
    ]


def _state(url_id: int, *, topic_score: int, uncertainty_score: int, novelty_score: int = 0) -> TopicFrontierState:
    return TopicFrontierState(
        id=url_id,
        url_id=url_id,
        crawl_status="queued",
        priority_score=topic_score,
        topic_score=topic_score,
        uncertainty_score=uncertainty_score,
        score_breakdown_json={"novelty_score": novelty_score},
    )


def _url(url_id: int, original_url: str) -> Url:
    return Url(
        id=url_id,
        original_url=original_url,
        scheme_code=2,
        method_code=1,
        full_domain_id=1,
        path="/",
        is_deleted=False,
    )


class _Query:
    def __init__(self, rows: list[object]) -> None:
        self.rows = rows

    def join(self, *_args):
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
        self.queries: list[tuple[object, ...]] = []

    def query(self, *models: object) -> _Query:
        self.queries.append(models)
        return _Query(self.rows_by_query.get(models, []))
