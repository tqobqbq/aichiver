from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from webarchiver.application.frontier_evidence import FrontierDecisionEvidence
from webarchiver.db.enums import TopicPageLabel
from webarchiver.db.models import (
    BranchYieldMetric,
    FrontierAttempt,
    FrontierLearningEvent,
    TopicFrontierState,
    TopicLearningRun,
    TopicLinkObservation,
    TopicPageLabelRecord,
    TopicScorerVersion,
    Url,
)
from webarchiver.application.topic_learning import TopicLearningService


def _create_frontier_attempts_sqlite_table(connection: object) -> None:
    connection.execute(
        text(
            """
            CREATE TABLE frontier_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                crawl_job_id INTEGER NOT NULL,
                url_id INTEGER NOT NULL,
                topic_frontier_state_id INTEGER,
                claim_marker_id INTEGER,
                status VARCHAR(64) NOT NULL,
                selected_priority INTEGER NOT NULL,
                selected_topic_score INTEGER NOT NULL,
                selected_uncertainty_score INTEGER NOT NULL,
                selected_frontier_status VARCHAR(32),
                decision_reason TEXT,
                host_budget_snapshot_json JSON,
                result_json JSON,
                error_kind VARCHAR(120),
                error_message TEXT,
                started_at DATETIME,
                finished_at DATETIME,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
            )
            """
        )
    )


def test_select_topic_active_learning_candidates_prioritizes_uncertainty_and_novelty_without_raw_urls() -> None:
    active_scorer = TopicScorerVersion(
        id=7,
        version="topic-link-rule-v1-learned-7",
        status="active",
        scorer_kind="rule_weighted_topic_link",
        activated_at=datetime(2026, 5, 22, 10, 0, tzinfo=UTC),
    )
    uncertain = _state(1, topic_score=49, uncertainty_score=92, scorer_version="topic-link-rule-v1-learned-7")
    uncertain.priority_score = 61
    uncertain.score_breakdown_json["novelty_score"] = 4
    novel = _state(2, topic_score=78, uncertainty_score=35, scorer_version="topic-link-rule-v1-learned-7")
    novel.priority_score = 78
    novel.score_breakdown_json["novelty_score"] = 88
    low_value = _state(3, topic_score=8, uncertainty_score=10, scorer_version="topic-link-rule-v1-learned-7")
    low_value.priority_score = 8
    already_labeled = _state(4, topic_score=51, uncertainty_score=95, scorer_version="topic-link-rule-v1-learned-7")
    rows = [
        (_url(1, "https://example.com/uncertain"), uncertain),
        (_url(2, "https://example.com/novel"), novel),
        (_url(3, "https://example.com/low"), low_value),
        (_url(4, "https://example.com/labeled"), already_labeled),
    ]
    db = _FakeLearningDb(
        {
            (TopicScorerVersion,): [active_scorer],
            (TopicFrontierState, Url): rows,
            (TopicPageLabelRecord,): [_label(4, TopicPageLabel.STRONG)],
        }
    )
    service = TopicLearningService()

    result = service.select_topic_active_learning_candidates(db, limit=2, candidate_pool_limit=10)

    assert db.queries == [
        (TopicScorerVersion,),
        (TopicFrontierState, Url),
        (TopicPageLabelRecord,),
    ]
    assert result == {
        "profile": "river-vowpal-inspired-topic-active-learning-candidate-selection-v1",
        "source": "topic_frontier_states_join_urls",
        "active_scorer_version": "topic-link-rule-v1-learned-7",
        "limit": 2,
        "candidate_pool_limit": 10,
        "candidate_pool_count": 4,
        "returned_count": 2,
        "reason_counts": {
            "novel_link_neighborhood": 1,
            "uncertain_topic_score": 1,
        },
        "items": [
            {
                "url_id": 1,
                "topic_frontier_state_id": 1,
                "topic_score": 49,
                "uncertainty_score": 92,
                "priority_score": 61,
                "novelty_score": 4,
                "sample_reason": "uncertain_topic_score",
                "review_priority": 192,
                "scorer_version": "topic-link-rule-v1-learned-7",
                "topic_bucket": "40-59",
                "url_digest64": "8945029fd357ed79",
            },
            {
                "url_id": 2,
                "topic_frontier_state_id": 2,
                "topic_score": 78,
                "uncertainty_score": 35,
                "priority_score": 78,
                "novelty_score": 88,
                "sample_reason": "novel_link_neighborhood",
                "review_priority": 181,
                "scorer_version": "topic-link-rule-v1-learned-7",
                "topic_bucket": "60-79",
                "url_digest64": "ea8ee6be357e21d6",
            },
        ],
        "limitations": [
            "bounded_candidate_pool",
            "not_review_queue_persistence",
            "not_labeling_job",
            "not_online_training_job",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
        ],
    }
    assert "https://" not in str(result)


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

    def first(self) -> object | None:
        return self._rows[0] if self._rows else None

    def one_or_none(self) -> object | None:
        return self._rows[0] if self._rows else None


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


def _attempt_with_decision(
    *,
    decision_id: int,
    selected_url_id: int | None,
    status: str,
    decision_kind: str = "run_next",
    reason: str | None = None,
    selected_status: str | None = None,
    selected_url: str | None = None,
    decision_json: dict[str, object] | None = None,
    attempt_status: str | None = None,
    attempt_result: dict[str, object] | None = None,
    created_at: datetime | None = None,
) -> FrontierAttempt:
    result_json = dict(attempt_result or {})
    audit_payload: dict[str, object] = {
        "decision_kind": decision_kind,
        "status": status,
        "reason": reason,
        "selected_status": selected_status,
        "decision_json": dict(decision_json or {}),
        "counts_json": {},
        "result_json": {},
    }
    if selected_url_id is not None:
        audit_payload["selected_url_id"] = selected_url_id
    if selected_url is not None:
        audit_payload["selected_url"] = selected_url
    result_json["frontier_decision_audit"] = audit_payload
    return FrontierAttempt(
        id=decision_id,
        crawl_job_id=1,
        url_id=selected_url_id or decision_id,
        status=attempt_status or status,
        result_json=result_json,
        started_at=created_at,
        created_at=created_at,
    )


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


def _label_at(url_id: int, label: TopicPageLabel, created_at: datetime) -> TopicPageLabelRecord:
    row = _label(url_id, label)
    row.created_at = created_at
    return row


def _row(
    url_id: int,
    label: TopicPageLabel,
    topic_score: int,
    *,
    feature_log: dict | None = None,
) -> tuple[TopicPageLabelRecord, Url, TopicFrontierState]:
    state = _state(url_id, topic_score=topic_score, uncertainty_score=max(0, 100 - topic_score))
    if feature_log is not None:
        state.metadata_json = {"topic_feature_log": feature_log}
    return (
        _label(url_id, label),
        _url(url_id, f"https://example.com/topic/{url_id}"),
        state,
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

    assert db.queries == [
        (TopicScorerVersion,),
        (TopicPageLabelRecord, Url, TopicFrontierState),
    ]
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


def test_create_learning_run_defaults_to_active_topic_scorer_version() -> None:
    active_scorer = TopicScorerVersion(
        id=7,
        version="topic-link-rule-v1-learned-7",
        status="active",
        base_version="topic-link-rule-v1",
        scorer_kind="rule_weighted_topic_link",
        weights_json={"anchor_match": 55, "trap_penalty": -45},
        thresholds_json={"strong": 82, "weak": 45},
        activated_at=datetime(2026, 5, 16, 10, 0, tzinfo=UTC),
    )
    db = _FakeLearningDb(
        {
            (TopicScorerVersion,): [active_scorer],
            (TopicPageLabelRecord, Url, TopicFrontierState): [
                _row(1, TopicPageLabel.STRONG, 92),
                _row(2, TopicPageLabel.STRONG, 88),
                _row(3, TopicPageLabel.WEAK, 45),
                _row(4, TopicPageLabel.IRRELEVANT, 40),
            ],
        }
    )
    service = TopicLearningService()

    run = service.create_learning_run(db, limit=100, auto_activate=False)

    assert run["base_scorer_version"] == "topic-link-rule-v1-learned-7"
    assert str(run["candidate_scorer_version"]).startswith("topic-link-rule-v1-learned-7-learned-")
    new_scorer = next(
        row
        for row in db.added
        if isinstance(row, TopicScorerVersion) and row.version == run["candidate_scorer_version"]
    )
    assert new_scorer.weights_json["anchor_match"] == 55
    assert new_scorer.weights_json["trap_penalty"] == -45
    assert new_scorer.thresholds_json["weak"] == 45
    assert run["evaluation_report"]["baseline_false_positive_count"] == 0
    assert db.queries[0] == (TopicScorerVersion,)
    assert db.queries[1] == (TopicPageLabelRecord, Url, TopicFrontierState)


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


def test_recompute_branch_yield_metrics_defaults_to_active_topic_scorer_version() -> None:
    active_scorer = TopicScorerVersion(
        id=8,
        version="topic-link-rule-v1-learned-8",
        status="active",
        base_version="topic-link-rule-v1",
        scorer_kind="rule_weighted_topic_link",
        weights_json={"anchor_match": 40},
        thresholds_json={"strong": 70},
        activated_at=datetime(2026, 5, 16, 11, 0, tzinfo=UTC),
    )
    observation = TopicLinkObservation(
        source_url_id=10,
        target_url_id=1,
        source_url="https://source.example.com/index",
        target_url="https://target.example.com/post/123",
        score_json={"hit_score": 80, "scorer_version": "topic-link-rule-v1-learned-8"},
    )
    db = _FakeLearningDb(
        {
            (TopicScorerVersion,): [active_scorer],
            (TopicLinkObservation,): [observation],
        }
    )
    service = TopicLearningService()

    result = service.recompute_branch_yield_metrics(db, labels_by_url_id={1: "strong"})

    assert result["scorer_version"] == "topic-link-rule-v1-learned-8"
    assert any(
        isinstance(row, BranchYieldMetric) and row.scorer_version == "topic-link-rule-v1-learned-8"
        for row in db.added
    )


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
            _row(
                1,
                TopicPageLabel.STRONG,
                92,
                feature_log={"matched_signals": ["anchor_match", "surrounding_text_match"], "looks_like_trap": False},
            ),
            _row(
                2,
                TopicPageLabel.STRONG,
                88,
                feature_log={"matched_signals": ["anchor_match", "main_region_bonus"], "looks_like_trap": False},
            ),
            _row(
                3,
                TopicPageLabel.WEAK,
                45,
                feature_log={"matched_signals": ["anchor_match"], "looks_like_trap": False},
            ),
            _row(
                4,
                TopicPageLabel.WEAK,
                42,
                feature_log={"matched_signals": ["anchor_match", "boilerplate_region_penalty"], "looks_like_trap": True},
            ),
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
    assert run["evaluation_report"]["feature_log_coverage_count"] == 4
    assert run["evaluation_report"]["feature_log_coverage_rate"] == 0.67
    assert run["evaluation_report"]["matched_signal_counts"] == {
        "anchor_match": 4,
        "boilerplate_region_penalty": 1,
        "main_region_bonus": 1,
        "surrounding_text_match": 1,
    }
    assert run["evaluation_report"]["trap_feature_count"] == 1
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


def test_create_learning_run_reports_deterministic_train_validation_split() -> None:
    db = _FakeLearningDb(
        [
            _row(1, TopicPageLabel.STRONG, 92),
            _row(2, TopicPageLabel.STRONG, 88),
            _row(3, TopicPageLabel.WEAK, 45),
            _row(4, TopicPageLabel.WEAK, 42),
            _row(5, TopicPageLabel.IRRELEVANT, 6),
            _row(6, TopicPageLabel.IRRELEVANT, 4),
            _row(7, TopicPageLabel.STRONG, 84),
            _row(8, TopicPageLabel.WEAK, 44),
            _row(9, TopicPageLabel.IRRELEVANT, 20),
            _row(10, TopicPageLabel.WEAK, 43),
        ]
    )
    service = TopicLearningService()

    run = service.create_learning_run(db, limit=100, auto_activate=False)

    assert run["evaluation_report"]["training_validation_split"] == {
        "profile": "topic-learning-deterministic-holdout-v1",
        "split_key": "url_id_modulo_5",
        "validation_bucket_count": 1,
        "validation_bucket_values": [0],
        "train_example_count": 8,
        "validation_example_count": 2,
        "train_label_counts": {"irrelevant": 2, "strong": 3, "weak": 3},
        "validation_label_counts": {"irrelevant": 1, "weak": 1},
        "validation_metrics": {
            "example_count": 2,
            "irrelevant_example_count": 1,
            "positive_example_count": 1,
            "positive_pass_count": 1,
            "strong_false_negative_count": 0,
            "baseline_false_positive_count": 0,
            "candidate_false_positive_count": 0,
            "false_positive_count": 0,
            "false_positive_regression": False,
        },
        "limitations": [
            "deterministic_url_id_holdout_only",
            "not_time_based_backtest",
            "not_online_ab_test",
        ],
    }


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
        (TopicScorerVersion,),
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


def test_activation_decision_rejects_large_parameter_drift() -> None:
    service = TopicLearningService()

    decision = service._activation_decision(
        {
            "example_count": 12,
            "irrelevant_example_count": 4,
            "positive_example_count": 8,
            "positive_pass_count": 8,
            "false_positive_regression": False,
            "parameter_drift": {
                "max_threshold_delta": 35,
                "max_weight_delta": 0,
                "threshold_delta_limit": 20,
                "weight_delta_limit": 30,
            },
        },
        auto_activate=True,
    )

    assert decision == {
        "activated": False,
        "reason": "parameter_drift_too_large",
        "minimum_examples": 4,
        "example_count": 12,
        "parameter_drift": {
            "max_threshold_delta": 35,
            "max_weight_delta": 0,
            "threshold_delta_limit": 20,
            "weight_delta_limit": 30,
        },
    }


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


def test_frontier_attempt_decision_evidence_reads_embedded_attempt_audits_with_real_session() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    with engine.begin() as connection:
        _create_frontier_attempts_sqlite_table(connection)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        db.add(
            FrontierAttempt(
                crawl_job_id=1,
                url_id=11,
                status="captured",
                selected_priority=80,
                selected_topic_score=60,
                selected_uncertainty_score=20,
                selected_frontier_status="queued",
                decision_reason="selected",
                result_json={
                    "frontier_decision_audit": {
                        "decision_kind": "run_next",
                        "status": "captured",
                        "reason": "selected",
                        "selected_url_id": 11,
                        "selected_status": "queued",
                        "decision_json": {
                            "selected": {
                                "url": "https://private.example.com/topic",
                                "topic_score": 60,
                                "uncertainty_score": 20,
                            },
                            "strategy": {"version": "single-topic-best-first-v1"},
                        },
                        "counts_json": {"eligible": 1},
                        "result_json": {"capture_id": 42},
                    }
                },
                started_at=datetime(2026, 5, 20, 10, 0, tzinfo=UTC),
            )
        )
        db.commit()

        audits = TopicLearningService()._frontier_attempt_decision_evidence(db, limit=10)

        assert len(audits) == 1
        audit = audits[0]
        assert isinstance(audit, FrontierDecisionEvidence)
        assert audit.decision_kind == "run_next"
        assert audit.selected_url_id == 11
        assert audit.decision_json["selected"]["topic_score"] == 60
    finally:
        db.close()
        engine.dispose()


def test_active_topic_scorer_query_orders_null_activation_times_last() -> None:
    class RecordingScorerQuery(_FakeLearningQuery):
        def __init__(self) -> None:
            super().__init__([])
            self.order_by_args: tuple[object, ...] = ()

        def order_by(self, *args: object) -> "RecordingScorerQuery":
            self.order_by_args = args
            return self

    class RecordingDb(_FakeLearningDb):
        def __init__(self) -> None:
            super().__init__({})
            self.scorer_query = RecordingScorerQuery()

        def query(self, *models: object) -> _FakeLearningQuery:
            self.queries.append(models)
            if models == (TopicScorerVersion,):
                return self.scorer_query
            return _FakeLearningQuery([])

    db = RecordingDb()
    service = TopicLearningService()

    service._active_topic_scorer(db)

    assert db.scorer_query.order_by_args
    assert "NULLS LAST" in str(db.scorer_query.order_by_args[0]).upper()


def test_recent_topic_label_rows_filters_orders_and_limits_query() -> None:
    class RecordingLabelQuery(_FakeLearningQuery):
        def __init__(self) -> None:
            super().__init__([])
            self.calls: list[str] = []
            self.filter_args: tuple[object, ...] = ()
            self.order_by_args: tuple[object, ...] = ()
            self.limit_value: int | None = None

        def join(self, *args: object) -> "RecordingLabelQuery":
            self.calls.append("join")
            return self

        def outerjoin(self, *args: object) -> "RecordingLabelQuery":
            self.calls.append("outerjoin")
            return self

        def filter(self, *args: object) -> "RecordingLabelQuery":
            self.calls.append("filter")
            self.filter_args = args
            return self

        def order_by(self, *args: object) -> "RecordingLabelQuery":
            self.calls.append("order_by")
            self.order_by_args = args
            return self

        def limit(self, value: int) -> "RecordingLabelQuery":
            self.calls.append("limit")
            self.limit_value = value
            return self

    class RecordingDb(_FakeLearningDb):
        def __init__(self) -> None:
            super().__init__({})
            self.label_query = RecordingLabelQuery()

        def query(self, *models: object) -> _FakeLearningQuery:
            self.queries.append(models)
            if models == (TopicPageLabelRecord, Url, TopicFrontierState):
                return self.label_query
            return _FakeLearningQuery([])

    db = RecordingDb()
    service = TopicLearningService()

    rows = service._recent_topic_label_rows(db, limit=37)

    assert rows == []
    assert db.queries == [(TopicPageLabelRecord, Url, TopicFrontierState)]
    assert db.label_query.calls == ["join", "outerjoin", "filter", "order_by", "limit"]
    assert db.label_query.filter_args
    assert "CREATED_AT DESC" in str(db.label_query.order_by_args[0]).upper()
    assert "ID DESC" in str(db.label_query.order_by_args[1]).upper()
    assert db.label_query.limit_value == 37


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
        evaluation_report_json={
            "example_count": 6,
            "false_positive_regression": False,
            "activation_decision": {"activated": True, "reason": "thresholds_passed"},
            "parameter_drift": {
                "max_threshold_delta": 4,
                "max_weight_delta": 9,
                "too_large": False,
            },
            "feature_log_coverage_rate": 0.83,
            "trap_feature_count": 1,
        },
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
            "evaluation_report": {
                "example_count": 6,
                "false_positive_regression": False,
                "activation_decision": {"activated": True, "reason": "thresholds_passed"},
                "parameter_drift": {
                    "max_threshold_delta": 4,
                    "max_weight_delta": 9,
                    "too_large": False,
                },
                "feature_log_coverage_rate": 0.83,
                "trap_feature_count": 1,
            },
            "model_ops_summary": {
                "status": "active",
                "base_version": "topic-link-rule-v1",
                "example_count": 6,
                "activation": {"activated": True, "reason": "thresholds_passed"},
                "false_positive_regression": False,
                "feature_log_coverage_rate": 0.83,
                "feature_log_coverage_status": "partial",
                "trap_feature_count": 1,
                "parameter_drift": {
                    "max_threshold_delta": 4,
                    "max_weight_delta": 9,
                    "too_large": False,
                },
            },
            "created_by_event_id": 44,
            "activated_at": "2026-05-16T10:15:00+00:00",
            "metadata": {"learning_run_id": 12},
        }
    ]


def test_list_scorer_versions_model_ops_summary_includes_validation_holdout() -> None:
    row = TopicScorerVersion(
        id=6,
        version="topic-link-rule-v1-learned-13",
        status="rejected",
        base_version="topic-link-rule-v1",
        scorer_kind="rule_weighted_topic_link",
        weights_json={"anchor_match": 40},
        thresholds_json={"strong": 70, "weak": 35},
        evaluation_report_json={
            "example_count": 10,
            "false_positive_regression": False,
            "activation_decision": {"activated": False, "reason": "auto_activation_disabled"},
            "feature_log_coverage_rate": 1.0,
            "trap_feature_count": 0,
            "training_validation_split": {
                "profile": "topic-learning-deterministic-holdout-v1",
                "validation_example_count": 2,
                "validation_label_counts": {"irrelevant": 1, "weak": 1},
                "validation_metrics": {
                    "positive_pass_count": 1,
                    "false_positive_regression": False,
                },
            },
        },
        created_by_event_id=45,
    )
    db = _FakeLearningDb([row])
    service = TopicLearningService()

    items = service.list_scorer_versions(db, limit=5)

    assert items[0]["model_ops_summary"]["validation_holdout"] == {
        "profile": "topic-learning-deterministic-holdout-v1",
        "status": "available",
        "validation_example_count": 2,
        "validation_label_counts": {"irrelevant": 1, "weak": 1},
        "positive_pass_count": 1,
        "false_positive_regression": False,
    }


