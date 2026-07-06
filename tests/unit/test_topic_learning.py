from __future__ import annotations

from webarchiver.application.topic_learning import TopicLearningService
from webarchiver.db.enums import TopicPageLabel
from webarchiver.db.models import TopicPageLabelRecord, TopicScorerVersion, Url
from webarchiver.scoring.topic_scorer_versions import DEFAULT_TOPIC_SCORER_PARAMETERS


def test_select_topic_active_learning_candidates_reads_urls_and_labels() -> None:
    active_scorer = TopicScorerVersion(version="topic-link-rule-v1", status="active", scorer_kind="rule_weighted_topic_link")
    uncertain = _url(1, "https://example.com/uncertain", topic_score=49, uncertainty=92, score=49)
    boundary = _url(2, "https://example.com/boundary", topic_score=60, uncertainty=40, score=80)
    already_labeled = _url(3, "https://example.com/labeled", topic_score=80, uncertainty=90, score=80)
    db = _Db(
        {
            (TopicScorerVersion,): [active_scorer],
            (Url,): [uncertain, boundary, already_labeled],
            (TopicPageLabelRecord,): [TopicPageLabelRecord(url_id=3, label=TopicPageLabel.STRONG)],
        }
    )

    result = TopicLearningService().select_topic_active_learning_candidates(db, limit=2, candidate_pool_limit=10)

    assert result["source"] == "urls"
    assert result["active_scorer_version"] == "topic-link-rule-v1"
    assert result["returned_count"] == 2
    assert [item["url_id"] for item in result["items"]] == [1, 2]
    assert "https://" not in str(result)
    assert db.queries == [(TopicScorerVersion,), (Url,), (TopicPageLabelRecord,)]


def test_select_topic_active_learning_candidates_falls_back_to_default_scorer_version() -> None:
    db = _Db({(TopicScorerVersion,): [], (Url,): [], (TopicPageLabelRecord,): []})

    result = TopicLearningService().select_topic_active_learning_candidates(db, limit=2)

    assert result["active_scorer_version"] == DEFAULT_TOPIC_SCORER_PARAMETERS.version
    assert result["items"] == []


def _url(url_id: int, original_url: str, *, topic_score: int, uncertainty: int, score: int) -> Url:
    return Url(
        id=url_id,
        original_url=original_url,
        scheme_code=2,
        method_code=1,
        full_domain_id=1,
        path="/",
        is_deleted=False,
        state="queued",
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
