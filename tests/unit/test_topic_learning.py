from __future__ import annotations

from types import SimpleNamespace

from webarchiver.db.enums import TopicPageLabel
from webarchiver.db.models import TopicFrontierState, TopicPageLabelRecord, TopicScorerVersion, Url
from webarchiver.application.topic_learning import TopicLearningService


def test_select_topic_active_learning_candidates_uses_frontier_states_and_labels() -> None:
    active_scorer = TopicScorerVersion(version="topic-link-rule-v1", status="active", scorer_kind="rule_weighted_topic_link")
    uncertain = _state(1, topic_score=49, uncertainty_score=92)
    novel = _state(2, topic_score=78, uncertainty_score=35, novelty_score=88)
    already_labeled = _state(3, topic_score=80, uncertainty_score=90)
    db = _Db(
        {
            (TopicScorerVersion,): [active_scorer],
            (TopicFrontierState, Url): [
                (uncertain, _url(1, "https://example.com/uncertain")),
                (novel, _url(2, "https://example.com/novel")),
                (already_labeled, _url(3, "https://example.com/labeled")),
            ],
            (TopicPageLabelRecord,): [TopicPageLabelRecord(url_id=3, label=TopicPageLabel.STRONG)],
        }
    )

    result = TopicLearningService().select_topic_active_learning_candidates(db, limit=2, candidate_pool_limit=10)

    assert result["source"] == "topic_frontier_states_join_urls"
    assert result["returned_count"] == 2
    assert [item["url_id"] for item in result["items"]] == [2, 1]
    assert "https://" not in str(result)
    assert db.queries == [(TopicScorerVersion,), (TopicFrontierState, Url), (TopicPageLabelRecord,)]


def test_build_frontier_learning_profile_delegates_to_frontier_learning_service(monkeypatch) -> None:
    calls: list[tuple[object, int]] = []

    class _FrontierLearningService:
        def build_profile(self, db, *, limit: int):
            calls.append((db, limit))
            return {"profile": "topic-frontier-learning-profile-v1"}

    monkeypatch.setattr(
        "webarchiver.application.topic_learning.TopicFrontierLearningService",
        _FrontierLearningService,
    )
    db = object()

    result = TopicLearningService().build_frontier_learning_profile(db, limit=25)

    assert result == {"profile": "topic-frontier-learning-profile-v1"}
    assert calls == [(db, 25)]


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

    def first(self):
        return self.rows[0] if self.rows else None

    def one_or_none(self):
        return self.rows[0] if self.rows else None


class _Db:
    def __init__(self, rows_by_query: dict[tuple[object, ...], list[object]]) -> None:
        self.rows_by_query = rows_by_query
        self.queries: list[tuple[object, ...]] = []

    def query(self, *models: object) -> _Query:
        self.queries.append(models)
        return _Query(self.rows_by_query.get(models, []))
