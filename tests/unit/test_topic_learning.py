from __future__ import annotations

from datetime import UTC, datetime

from webarchiver.db.enums import TopicPageLabel
from webarchiver.db.models import (
    BranchYieldMetric,
    FrontierLearningEvent,
    TopicFrontierState,
    TopicLearningRun,
    TopicLinkObservation,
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
        if not self.rows:
            return _FakeLearningQuery([])
        first = self.rows[0]
        if len(models) == 1 and isinstance(models[0], type):
            return _FakeLearningQuery(self.rows if isinstance(first, models[0]) else [])
        if len(models) > 1:
            return _FakeLearningQuery(self.rows if isinstance(first, tuple) else [])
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


def test_recompute_branch_yield_metrics_groups_by_source_host_and_path_signature() -> None:
    observations = [
        TopicLinkObservation(
            source_url_id=10,
            target_url_id=1,
            source_url="https://source.example.com/index",
            target_url="https://target.example.com/post/123",
            score_json={"hit_score": 80, "scorer_version": "topic-link-rule-v1"},
        ),
        TopicLinkObservation(
            source_url_id=10,
            target_url_id=2,
            source_url="https://source.example.com/index",
            target_url="https://target.example.com/search?q=noise",
            score_json={"hit_score": 5, "scorer_version": "topic-link-rule-v1"},
        ),
    ]
    labels = {1: "strong", 2: "irrelevant"}
    db = _FakeLearningDb([])
    service = TopicLearningService()

    result = service.recompute_branch_yield_metrics(db, observations=observations, labels_by_url_id=labels)

    metrics = [row for row in db.added if isinstance(row, BranchYieldMetric)]
    assert result["metric_count"] == 4
    assert {metric.scope_type for metric in metrics} == {"source_url", "host", "path_signature"}
    source_metric = next(metric for metric in metrics if metric.scope_type == "source_url")
    assert source_metric.strong_label_count == 1
    assert source_metric.irrelevant_label_count == 1
    assert source_metric.host_key is None
    assert source_metric.path_signature is None
    host_metric = next(metric for metric in metrics if metric.scope_type == "host")
    assert host_metric.host_key == "target.example.com"
    assert host_metric.source_url_id is None
    assert host_metric.path_signature is None
    path_metric = next(
        metric
        for metric in metrics
        if metric.scope_type == "path_signature" and metric.path_signature == "/post/:id"
    )
    assert path_metric.source_url_id is None
    assert path_metric.host_key is None
    assert path_metric.yield_score > 0
    assert db.committed is True


def test_recompute_branch_yield_metrics_ignores_observations_from_other_scorer_versions() -> None:
    observations = [
        TopicLinkObservation(
            source_url_id=10,
            target_url_id=1,
            source_url="https://source.example.com/index",
            target_url="https://target.example.com/post/123",
            score_json={"hit_score": 80, "scorer_version": "topic-link-rule-v1"},
        ),
        TopicLinkObservation(
            source_url_id=11,
            target_url_id=2,
            source_url="https://source.example.com/other",
            target_url="https://other.example.com/post/999",
            score_json={"hit_score": 5, "scorer_version": "topic-link-rule-v2"},
        ),
    ]
    db = _FakeLearningDb([])
    service = TopicLearningService()

    result = service.recompute_branch_yield_metrics(
        db,
        observations=observations,
        labels_by_url_id={1: "strong", 2: "irrelevant"},
        scorer_version="topic-link-rule-v1",
    )

    metrics = [row for row in db.added if isinstance(row, BranchYieldMetric)]
    assert result["metric_count"] == 3
    assert {metric.scorer_version for metric in metrics} == {"topic-link-rule-v1"}
    assert {metric.scope_key for metric in metrics} == {"10", "target.example.com", "/post/:id"}
    assert "other.example.com" not in {metric.scope_key for metric in metrics}


def test_recompute_branch_yield_metrics_filters_db_observations_by_scorer_before_limit() -> None:
    observation = TopicLinkObservation(
        source_url_id=10,
        target_url_id=1,
        source_url="https://source.example.com/index",
        target_url="https://target.example.com/post/123",
        score_json={"hit_score": 80, "scorer_version": "topic-link-rule-v1"},
    )

    class RecordingObservationQuery(_FakeLearningQuery):
        def __init__(self) -> None:
            super().__init__([observation])
            self.calls: list[str] = []
            self.criteria: list[object] = []

        def filter(self, *args: object) -> "RecordingObservationQuery":
            self.calls.append("filter")
            self.criteria.extend(args)
            return self

        def order_by(self, *args: object) -> "RecordingObservationQuery":
            self.calls.append("order_by")
            return self

        def limit(self, value: int) -> "RecordingObservationQuery":
            self.calls.append("limit")
            return self

    class RecordingDb(_FakeLearningDb):
        def __init__(self) -> None:
            super().__init__({})
            self.observation_query = RecordingObservationQuery()

        def query(self, *models: object) -> _FakeLearningQuery:
            self.queries.append(models)
            if models == (TopicLinkObservation,):
                return self.observation_query
            return _FakeLearningQuery([])

    db = RecordingDb()
    service = TopicLearningService()

    service.recompute_branch_yield_metrics(db, labels_by_url_id={1: "strong"}, scorer_version="topic-link-rule-v1")

    assert db.observation_query.calls == ["filter", "order_by", "limit"]
    assert db.observation_query.criteria
    assert getattr(db.observation_query.criteria[0].right, "value", None) == "topic-link-rule-v1"


def test_recompute_branch_yield_metrics_updates_existing_metric_without_duplicate() -> None:
    existing = BranchYieldMetric(
        scope_type="source_url",
        scope_key="10",
        source_url_id=10,
        selected_count=99,
        success_count=0,
        failure_count=99,
        strong_label_count=0,
        weak_label_count=0,
        irrelevant_label_count=99,
        average_topic_score=1,
        yield_score=-100,
        scorer_version="topic-link-rule-v1",
    )
    observation = TopicLinkObservation(
        source_url_id=10,
        target_url_id=1,
        source_url="https://source.example.com/index",
        target_url="https://target.example.com/post/123",
        score_json={"hit_score": 80, "scorer_version": "topic-link-rule-v1"},
    )
    db = _FakeLearningDb({(BranchYieldMetric,): [existing]})
    service = TopicLearningService()

    result = service.recompute_branch_yield_metrics(
        db,
        observations=[observation],
        labels_by_url_id={1: "strong"},
    )

    added_metrics = [row for row in db.added if isinstance(row, BranchYieldMetric)]
    assert result["metric_count"] == 3
    assert not any(metric.scope_type == "source_url" and metric.scope_key == "10" for metric in added_metrics)
    assert existing.selected_count == 1
    assert existing.strong_label_count == 1
    assert existing.irrelevant_label_count == 0
    assert existing.yield_score == 100


def test_recompute_branch_yield_metrics_counts_unlabeled_observations_as_selected() -> None:
    observations = [
        TopicLinkObservation(
            source_url_id=10,
            target_url_id=1,
            source_url="https://source.example.com/index",
            target_url="https://target.example.com/post/123",
            score_json={"hit_score": 80, "scorer_version": "topic-link-rule-v1"},
        ),
        TopicLinkObservation(
            source_url_id=10,
            target_url_id=99,
            source_url="https://source.example.com/index",
            target_url="https://target.example.com/post/456",
            score_json={"hit_score": 35, "scorer_version": "topic-link-rule-v1"},
        ),
    ]
    db = _FakeLearningDb([])
    service = TopicLearningService()

    service.recompute_branch_yield_metrics(db, observations=observations, labels_by_url_id={1: "strong"})

    source_metric = next(row for row in db.added if isinstance(row, BranchYieldMetric) and row.scope_type == "source_url")
    assert source_metric.selected_count == 2
    assert source_metric.strong_label_count == 1
    assert source_metric.weak_label_count == 0
    assert source_metric.irrelevant_label_count == 0


def test_recompute_branch_yield_metrics_groups_path_signature_across_hosts() -> None:
    observations = [
        TopicLinkObservation(
            source_url_id=10,
            target_url_id=1,
            source_url="https://source.example.com/index",
            target_url="https://first.example.com/post/123",
            score_json={"hit_score": 80, "scorer_version": "topic-link-rule-v1"},
        ),
        TopicLinkObservation(
            source_url_id=11,
            target_url_id=2,
            source_url="https://other-source.example.com/index",
            target_url="https://second.example.com/post/456",
            score_json={"hit_score": 70, "scorer_version": "topic-link-rule-v1"},
        ),
    ]
    db = _FakeLearningDb([])
    service = TopicLearningService()

    service.recompute_branch_yield_metrics(
        db,
        observations=observations,
        labels_by_url_id={1: "strong", 2: "weak"},
    )

    path_metrics = [row for row in db.added if isinstance(row, BranchYieldMetric) and row.scope_type == "path_signature"]
    assert len(path_metrics) == 1
    assert path_metrics[0].scope_key == "/post/:id"
    assert path_metrics[0].path_signature == "/post/:id"
    assert path_metrics[0].source_url_id is None
    assert path_metrics[0].host_key is None
    assert path_metrics[0].selected_count == 2


def test_recompute_branch_yield_metrics_keys_source_metrics_by_source_url_id() -> None:
    observations = [
        TopicLinkObservation(
            source_url_id=10,
            target_url_id=1,
            source_url="https://source.example.com/index",
            target_url="https://target.example.com/post/123",
            score_json={"hit_score": 80, "scorer_version": "topic-link-rule-v1"},
        ),
        TopicLinkObservation(
            source_url_id=20,
            target_url_id=2,
            source_url="https://source.example.com/index",
            target_url="https://target.example.com/post/456",
            score_json={"hit_score": 5, "scorer_version": "topic-link-rule-v1"},
        ),
    ]
    db = _FakeLearningDb([])
    service = TopicLearningService()

    service.recompute_branch_yield_metrics(
        db,
        observations=observations,
        labels_by_url_id={1: "strong", 2: "irrelevant"},
    )

    source_metrics = [row for row in db.added if isinstance(row, BranchYieldMetric) and row.scope_type == "source_url"]
    assert {metric.scope_key for metric in source_metrics} == {"10", "20"}
    assert len(source_metrics) == 2


def test_recompute_branch_yield_metrics_skips_host_and_path_for_relative_target_url() -> None:
    observation = TopicLinkObservation(
        source_url_id=10,
        target_url_id=1,
        source_url="https://source.example.com/index",
        target_url="/relative",
        score_json={"hit_score": 80, "scorer_version": "topic-link-rule-v1"},
    )
    db = _FakeLearningDb([])
    service = TopicLearningService()

    result = service.recompute_branch_yield_metrics(db, observations=[observation], labels_by_url_id={1: "strong"})

    metrics = [row for row in db.added if isinstance(row, BranchYieldMetric)]
    assert result["metric_count"] == 1
    assert [metric.scope_type for metric in metrics] == ["source_url"]


def test_labels_by_url_id_uses_first_label_from_created_desc_id_desc_order() -> None:
    newer = TopicPageLabelRecord(id=20, url_id=1, label=TopicPageLabel.STRONG)
    older = TopicPageLabelRecord(id=10, url_id=1, label=TopicPageLabel.IRRELEVANT)
    observation = TopicLinkObservation(
        source_url_id=10,
        target_url_id=1,
        source_url="https://source.example.com/index",
        target_url="https://target.example.com/post/123",
        score_json={"hit_score": 80, "scorer_version": "topic-link-rule-v1"},
    )
    db = _FakeLearningDb({(TopicPageLabelRecord,): [newer, older]})
    service = TopicLearningService()

    labels = service._labels_by_url_id(db, [observation])

    assert labels == {1: "strong"}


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


def test_create_learning_run_auto_activates_when_false_positives_do_not_regress() -> None:
    db = _FakeLearningDb(
        [
            _row(1, TopicPageLabel.STRONG, 92),
            _row(2, TopicPageLabel.STRONG, 88),
            _row(3, TopicPageLabel.WEAK, 45),
            _row(4, TopicPageLabel.WEAK, 42),
            _row(5, TopicPageLabel.IRRELEVANT, 36),
            _row(6, TopicPageLabel.IRRELEVANT, 35),
        ]
    )
    service = TopicLearningService()

    run = service.create_learning_run(db, limit=100, auto_activate=True)

    assert run["status"] == "auto_activated"
    assert run["evaluation_report"]["baseline_false_positive_count"] == 2
    assert run["evaluation_report"]["candidate_false_positive_count"] == 2
    assert run["evaluation_report"]["false_positive_count"] == 2
    assert run["evaluation_report"]["false_positive_regression"] is False
    assert run["auto_activation_decision"]["reason"] == "thresholds_passed"


def test_create_learning_run_auto_activation_deactivates_existing_active_scorers() -> None:
    existing = TopicScorerVersion(
        id=20,
        version="topic-link-rule-v1",
        status="active",
        base_version=None,
        scorer_kind="rule_weighted_topic_link",
        weights_json={"anchor_match": 40},
        thresholds_json={"weak": 35},
    )
    db = _FakeLearningDb(
        {
            (TopicPageLabelRecord, Url, TopicFrontierState): [
                _row(1, TopicPageLabel.STRONG, 92),
                _row(2, TopicPageLabel.STRONG, 88),
                _row(3, TopicPageLabel.WEAK, 45),
                _row(4, TopicPageLabel.WEAK, 42),
                _row(5, TopicPageLabel.IRRELEVANT, 6),
                _row(6, TopicPageLabel.IRRELEVANT, 4),
            ],
            (TopicScorerVersion,): [existing],
        }
    )
    service = TopicLearningService()

    run = service.create_learning_run(db, limit=100, auto_activate=True)

    new_scorer = next(
        row
        for row in db.added
        if isinstance(row, TopicScorerVersion) and row.version == run["candidate_scorer_version"]
    )
    assert existing.status == "inactive"
    assert new_scorer.status == "active"
    assert db.queries == [
        (TopicPageLabelRecord, Url, TopicFrontierState),
        (TopicScorerVersion,),
    ]


def test_create_learning_run_rejects_auto_activation_without_irrelevant_examples() -> None:
    db = _FakeLearningDb(
        [
            _row(1, TopicPageLabel.STRONG, 92),
            _row(2, TopicPageLabel.STRONG, 88),
            _row(3, TopicPageLabel.WEAK, 45),
            _row(4, TopicPageLabel.WEAK, 42),
        ]
    )
    service = TopicLearningService()

    run = service.create_learning_run(db, limit=100, auto_activate=True)

    scorer = next(row for row in db.added if isinstance(row, TopicScorerVersion))
    assert run["status"] == "rejected"
    assert run["evaluation_report"]["irrelevant_example_count"] == 0
    assert run["auto_activation_decision"] == {
        "activated": False,
        "reason": "missing_irrelevant_examples",
        "minimum_examples": 4,
        "example_count": 4,
    }
    assert scorer.status == "rejected"


def test_create_learning_run_rejects_auto_activation_without_positive_signal() -> None:
    db = _FakeLearningDb(
        [
            _row(1, TopicPageLabel.STRONG, 8),
            _row(2, TopicPageLabel.STRONG, 10),
            _row(3, TopicPageLabel.WEAK, 12),
            _row(4, TopicPageLabel.IRRELEVANT, 0),
        ]
    )
    service = TopicLearningService()

    run = service.create_learning_run(db, limit=100, auto_activate=True)

    scorer = next(row for row in db.added if isinstance(row, TopicScorerVersion))
    assert run["status"] == "rejected"
    assert run["evaluation_report"]["positive_example_count"] == 3
    assert run["evaluation_report"]["positive_pass_count"] == 0
    assert run["evaluation_report"]["strong_false_negative_count"] == 2
    assert run["auto_activation_decision"] == {
        "activated": False,
        "reason": "missing_positive_signal",
        "minimum_examples": 4,
        "example_count": 4,
    }
    assert scorer.status == "rejected"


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


def test_candidate_version_uses_topic_prefix_for_custom_base_version() -> None:
    service = TopicLearningService()

    candidate_version = service._candidate_version("custom", 7)

    assert candidate_version.startswith("topic-link-rule-v")
    assert candidate_version.endswith("-7")


def test_list_learning_runs_serializes_recent_runs() -> None:
    finished_at = datetime(2026, 5, 16, 9, 30, tzinfo=UTC)
    row = TopicLearningRun(
        id=12,
        status="auto_activated",
        base_scorer_version="topic-link-rule-v1",
        candidate_scorer_version="topic-link-rule-v1-learned-12",
        training_snapshot_json={"example_count": 6},
        evaluation_report_json={"false_positive_regression": False},
        auto_activation_decision_json={"activated": True},
        created_event_id=77,
        finished_at=finished_at,
    )
    db = _FakeLearningDb([row])
    service = TopicLearningService()

    items = service.list_learning_runs(db, limit=5)

    assert db.queries == [(TopicLearningRun,)]
    assert items == [
        {
            "id": 12,
            "status": "auto_activated",
            "base_scorer_version": "topic-link-rule-v1",
            "candidate_scorer_version": "topic-link-rule-v1-learned-12",
            "training_snapshot": {"example_count": 6},
            "evaluation_report": {"false_positive_regression": False},
            "auto_activation_decision": {"activated": True},
            "created_event_id": 77,
            "finished_at": "2026-05-16T09:30:00+00:00",
            "error": None,
        }
    ]


def test_list_scorer_versions_serializes_recent_versions() -> None:
    activated_at = datetime(2026, 5, 16, 10, 15, tzinfo=UTC)
    row = TopicScorerVersion(
        id=5,
        version="topic-link-rule-v1-learned-12",
        status="active",
        base_version="topic-link-rule-v1",
        scorer_kind="rule_weighted_topic_link",
        weights_json={"anchor_match": 40},
        thresholds_json={"strong": 70},
        evaluation_report_json={"example_count": 6},
        created_by_event_id=44,
        activated_at=activated_at,
        metadata_json={"learning_run_id": 12},
    )
    db = _FakeLearningDb([row])
    service = TopicLearningService()

    items = service.list_scorer_versions(db, limit=5)

    assert db.queries == [(TopicScorerVersion,)]
    assert items == [
        {
            "id": 5,
            "version": "topic-link-rule-v1-learned-12",
            "status": "active",
            "base_version": "topic-link-rule-v1",
            "scorer_kind": "rule_weighted_topic_link",
            "weights": {"anchor_match": 40},
            "thresholds": {"strong": 70},
            "evaluation_report": {"example_count": 6},
            "created_by_event_id": 44,
            "activated_at": "2026-05-16T10:15:00+00:00",
            "metadata": {"learning_run_id": 12},
        }
    ]
