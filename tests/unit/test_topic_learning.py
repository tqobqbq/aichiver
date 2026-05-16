from __future__ import annotations

from datetime import UTC, datetime

from webarchiver.db.enums import TopicPageLabel
from webarchiver.db.models import (
    FrontierLearningEvent,
    TopicFrontierState,
    TopicPageLabelRecord,
    TopicScorerVersion,
    Url,
)
from webarchiver.topic_learning import TopicLearningService


class _FakeLearningQuery:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def join(self, *args: object) -> "_FakeLearningQuery":
        return self

    def outerjoin(self, *args: object) -> "_FakeLearningQuery":
        return self

    def filter(self, *args: object) -> "_FakeLearningQuery":
        return self

    def order_by(self, *args: object) -> "_FakeLearningQuery":
        return self

    def limit(self, value: int) -> "_FakeLearningQuery":
        return self

    def all(self) -> list[object]:
        return self._rows


class _FakeLearningDb:
    def __init__(self, rows: list[object] | dict[tuple[object, ...], list[object]]) -> None:
        self.rows = rows
        self.queries: list[tuple[object, ...]] = []
        self.added: list[object] = []
        self.committed = False
        self.flushed = 0
        self._next_id = 1

    def query(self, *models: object) -> _FakeLearningQuery:
        self.queries.append(models)
        if isinstance(self.rows, dict):
            return _FakeLearningQuery(self.rows.get(models, []))
        return _FakeLearningQuery(self.rows)

    def add(self, row: object) -> None:
        self.added.append(row)

    def flush(self) -> None:
        self.flushed += 1
        for row in self.added:
            if getattr(row, "id", None) is None:
                row.id = self._next_id
                self._next_id += 1

    def commit(self) -> None:
        self.committed = True


def _url(url_id: int, url: str) -> Url:
    return Url(
        id=url_id,
        full_domain_id=1,
        scheme_code=1,
        method_code=1,
        path=f"/topic/{url_id}",
        original_url=url,
        is_deleted=False,
    )


def _state(
    url_id: int,
    *,
    topic_score: int,
    uncertainty_score: int = 20,
    scorer_version: str = "topic-link-rule-v1",
) -> TopicFrontierState:
    return TopicFrontierState(
        id=url_id,
        url_id=url_id,
        discovered_at=datetime(2026, 5, 16, 8, url_id % 60, tzinfo=UTC),
        discovery_depth=1,
        crawl_status="queued",
        priority_score=topic_score,
        topic_score=topic_score,
        uncertainty_score=uncertainty_score,
        score_breakdown_json={
            "anchor_match": min(topic_score, 40),
            "url_token_match": min(max(topic_score - 40, 0), 20),
            "scorer_version": scorer_version,
        },
        selected_count=0,
        success_count=0,
        failure_count=0,
    )


def _label(url_id: int, label: TopicPageLabel) -> TopicPageLabelRecord:
    return TopicPageLabelRecord(
        id=url_id + 100,
        url_id=url_id,
        label=label,
        reviewer="operator",
        evidence_json={"note": label.value},
    )


def _row(url_id: int, label: TopicPageLabel, topic_score: int) -> tuple[TopicPageLabelRecord, Url, TopicFrontierState]:
    return (
        _label(url_id, label),
        _url(url_id, f"https://example.com/topic/{url_id}"),
        _state(url_id, topic_score=topic_score, uncertainty_score=max(0, 100 - topic_score)),
    )


def test_create_learning_run_rejects_too_few_examples() -> None:
    db = _FakeLearningDb(
        [
            _row(1, TopicPageLabel.STRONG, 90),
            _row(2, TopicPageLabel.IRRELEVANT, 5),
        ]
    )
    service = TopicLearningService()

    run = service.create_learning_run(db, limit=10)

    assert db.queries == [(TopicPageLabelRecord, Url, TopicFrontierState)]
    assert db.committed is True
    assert run["status"] == "rejected"
    assert run["base_scorer_version"] == "topic-link-rule-v1"
    assert str(run["candidate_scorer_version"]).startswith("topic-link-rule-v1-learned-")
    assert run["training_snapshot"]["example_count"] == 2
    assert run["auto_activation_decision"] == {
        "activated": False,
        "reason": "too_few_examples",
        "minimum_examples": 4,
        "example_count": 2,
    }
    scorer = next(row for row in db.added if isinstance(row, TopicScorerVersion))
    assert scorer.status == "rejected"
    assert scorer.version == run["candidate_scorer_version"]
    assert scorer.evaluation_report_json["activation_decision"]["reason"] == "too_few_examples"
    assert [row.event_type for row in db.added if isinstance(row, FrontierLearningEvent)] == [
        "topic_learning_run_created",
        "topic_scorer_candidate_created",
    ]


def test_create_learning_run_generates_candidate_and_auto_activates_when_thresholds_pass() -> None:
    db = _FakeLearningDb(
        [
            _row(1, TopicPageLabel.STRONG, 92),
            _row(2, TopicPageLabel.STRONG, 88),
            _row(3, TopicPageLabel.WEAK, 45),
            _row(4, TopicPageLabel.WEAK, 42),
            _row(5, TopicPageLabel.IRRELEVANT, 6),
            _row(6, TopicPageLabel.IRRELEVANT, 4),
        ]
    )
    service = TopicLearningService()

    run = service.create_learning_run(db, limit=100, auto_activate=True)

    scorer = next(row for row in db.added if isinstance(row, TopicScorerVersion))
    assert run["status"] == "auto_activated"
    assert str(run["candidate_scorer_version"]).startswith("topic-link-rule-v1-learned-")
    assert run["evaluation_report"]["example_count"] == 6
    assert run["evaluation_report"]["false_positive_regression"] is False
    assert run["auto_activation_decision"] == {
        "activated": True,
        "reason": "thresholds_passed",
        "minimum_examples": 4,
        "example_count": 6,
    }
    assert scorer.version == run["candidate_scorer_version"]
    assert scorer.status == "active"
    assert scorer.weights_json["anchor_match"] >= 40
    assert scorer.thresholds_json["strong"] <= 70
    assert scorer.evaluation_report_json == run["evaluation_report"]
    assert scorer.activated_at is not None
    assert [row.event_type for row in db.added if isinstance(row, FrontierLearningEvent)] == [
        "topic_learning_run_created",
        "topic_scorer_candidate_created",
        "topic_scorer_auto_activated",
    ]
    assert db.committed is True


def test_create_learning_run_generates_distinct_candidate_versions_for_distinct_runs() -> None:
    rows = [
        _row(1, TopicPageLabel.STRONG, 92),
        _row(2, TopicPageLabel.STRONG, 88),
        _row(3, TopicPageLabel.WEAK, 45),
        _row(4, TopicPageLabel.WEAK, 42),
        _row(5, TopicPageLabel.IRRELEVANT, 6),
        _row(6, TopicPageLabel.IRRELEVANT, 4),
    ]
    db = _FakeLearningDb(rows)
    service = TopicLearningService()

    first = service.create_learning_run(db, limit=100)
    second = service.create_learning_run(db, limit=100)

    assert first["candidate_scorer_version"] != second["candidate_scorer_version"]
    assert str(first["candidate_scorer_version"]).startswith("topic-link-rule-v1-learned-")
    assert str(second["candidate_scorer_version"]).startswith("topic-link-rule-v1-learned-")
