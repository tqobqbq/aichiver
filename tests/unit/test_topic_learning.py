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


def test_frontier_ltr_feature_store_profile_summarizes_feature_logs_without_raw_urls() -> None:
    states = [
        SimpleNamespace(
            id=1,
            topic_score=82,
            uncertainty_score=20,
            metadata_json={
                "topic_feature_log": {
                    "same_domain": True,
                    "source_page_score": 70,
                    "matched_signal_counts": {"anchor": 2},
                    "graph_priority_adjustment": {"bonus": 8},
                    "raw_url": "https://private.example.com/secret",
                }
            },
        ),
        SimpleNamespace(
            id=2,
            topic_score=45,
            uncertainty_score=85,
            metadata_json={
                "topic_feature_log": {
                    "same_domain": False,
                    "looks_like_trap": False,
                    "dom_region": "main",
                }
            },
        ),
        SimpleNamespace(id=3, topic_score=10, uncertainty_score=55, metadata_json={}),
    ]
    labels = [
        SimpleNamespace(id=1, label=TopicPageLabel.STRONG),
        SimpleNamespace(id=2, label=TopicPageLabel.IRRELEVANT),
    ]
    db = _FakeLearningDb(
        {
            (TopicFrontierState,): states,
            (TopicPageLabelRecord,): labels,
        }
    )
    service = TopicLearningService()

    profile = service.frontier_ltr_feature_store_profile(db, limit=50)

    assert profile == {
        "profile": "solr-ltr-inspired-frontier-feature-store-profile-v1",
        "source": "topic_frontier_states_and_topic_page_labels",
        "limit": 50,
        "feature_store": {
            "name": "frontier_topic_ranking_v1",
            "namespace_model": "solr_ltr_feature_store",
            "feature_schema_version": "topic-frontier-feature-log-v1",
            "feature_format": "sparse_compact_json",
            "raw_url_persisted": False,
            "raw_page_text_persisted": False,
        },
        "model_store": {
            "candidate_model_family": "learning_to_rank_frontier_priority",
            "training_mode": "offline_review_gated",
            "runtime_rerank": "not_enabled",
            "activation": "manual_scorer_promotion_gate",
        },
        "sample": {
            "state_count": 3,
            "feature_logged_state_count": 2,
            "feature_log_coverage_rate": 0.6667,
            "malformed_feature_log_count": 0,
            "judgment_count": 2,
            "label_counts": {"irrelevant": 1, "strong": 1},
            "scorer_version_counts": {},
            "topic_score_bucket_counts": {"0-19": 1, "40-59": 1, "80-100": 1},
            "uncertainty_bucket_counts": {"0-24": 1, "50-74": 1, "75-100": 1},
        },
        "feature_summary": {
            "distinct_feature_name_count": 6,
            "feature_name_counts": {
                "dom_region": 1,
                "graph_priority_adjustment": 1,
                "looks_like_trap": 1,
                "matched_signal_counts": 1,
                "same_domain": 2,
                "source_page_score": 1,
            },
            "raw_like_feature_name_count": 1,
            "scalar_feature_value_count": 4,
            "graph_feature_logged_count": 1,
        },
        "training_readiness": {
            "status": "ready_for_offline_training",
            "minimum_feature_logged_states": 1,
            "minimum_judgments": 1,
            "has_feature_logs": True,
            "has_judgments": True,
        },
        "ltr_boundaries": {
            "feature_logging": "current_topic_feature_log_metadata",
            "judgments": "topic_page_label_records",
            "feature_store_upload": "not_solr_feature_store_upload",
            "model_store_upload": "not_model_store_upload",
            "reranking": "not_runtime_frontier_rerank",
        },
        "limitations": [
            "compact_profile_only",
            "bounded_recent_state_sample_only",
            "bounded_recent_judgment_sample_only",
            "not_runtime_feature_store",
            "not_ltr_model_training",
            "not_runtime_frontier_rerank",
            "not_automatic_scorer_activation",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
        ],
    }
    dumped = str(profile)
    assert "https://private.example.com" not in dumped
    assert "secret" not in dumped


def test_frontier_ltr_feature_store_profile_rejects_invalid_limit() -> None:
    service = TopicLearningService()

    try:
        service.frontier_ltr_feature_store_profile(_FakeLearningDb({}), limit=0)
    except ValueError as exc:
        assert str(exc) == "limit must be >= 1"
    else:
        raise AssertionError("expected ValueError")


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


def test_topic_scorer_maintenance_profile_recommends_manual_learning_run_for_recent_drift() -> None:
    active_scorer = TopicScorerVersion(
        id=7,
        version="topic-link-rule-v1-learned-7",
        status="active",
        base_version="topic-link-rule-v1",
        scorer_kind="rule_weighted_topic_link",
        weights_json={"anchor_match": 40},
        thresholds_json={"strong": 70, "weak": 35},
        activated_at=datetime(2026, 5, 18, 12, 0, tzinfo=UTC),
    )
    rows = [
        (
            _label_at(1, TopicPageLabel.IRRELEVANT, datetime(2026, 5, 20, 11, 0, tzinfo=UTC)),
            _url(1, "https://example.com/noise/1"),
            _state(1, topic_score=85, scorer_version="topic-link-rule-v1-learned-7"),
        ),
        (
            _label_at(2, TopicPageLabel.IRRELEVANT, datetime(2026, 5, 20, 10, 0, tzinfo=UTC)),
            _url(2, "https://example.com/noise/2"),
            _state(2, topic_score=80, scorer_version="topic-link-rule-v1-learned-7"),
        ),
        (
            _label_at(3, TopicPageLabel.STRONG, datetime(2026, 5, 20, 9, 0, tzinfo=UTC)),
            _url(3, "https://example.com/topic/3"),
            _state(3, topic_score=20, scorer_version="topic-link-rule-v1-learned-7"),
        ),
        (
            _label_at(4, TopicPageLabel.WEAK, datetime(2026, 5, 20, 8, 0, tzinfo=UTC)),
            _url(4, "https://example.com/topic/4"),
            _state(4, topic_score=15, scorer_version="topic-link-rule-v1-learned-7"),
        ),
        (
            _label_at(5, TopicPageLabel.STRONG, datetime(2026, 5, 17, 8, 0, tzinfo=UTC)),
            _url(5, "https://example.com/old/5"),
            _state(5, topic_score=90, scorer_version="topic-link-rule-v1"),
        ),
    ]
    db = _FakeLearningDb(
        {
            (TopicScorerVersion,): [active_scorer],
            (TopicPageLabelRecord, Url, TopicFrontierState): rows,
        }
    )
    service = TopicLearningService()

    profile = service.topic_scorer_maintenance_profile(
        db,
        limit=10,
        now=datetime(2026, 5, 20, 12, 0, tzinfo=UTC),
    )

    assert profile == {
        "profile": "evidently-river-inspired-topic-scorer-maintenance-profile-v1",
        "source": "recent_topic_labels_joined_to_frontier_state",
        "limit": 10,
        "active_scorer_version": "topic-link-rule-v1-learned-7",
        "active_scorer": {
            "id": 7,
            "status": "active",
            "version": "topic-link-rule-v1-learned-7",
            "activated_at": "2026-05-18T12:00:00+00:00",
            "age_hours": 48.0,
            "fallback_default": False,
        },
        "counts": {
            "recent_label_count": 5,
            "profiled_label_count": 5,
            "labels_since_active_scorer": 4,
            "minimum_examples": 4,
        },
        "label_counts": {"irrelevant": 2, "strong": 2, "weak": 1},
        "scorer_version_counts": {
            "topic-link-rule-v1": 1,
            "topic-link-rule-v1-learned-7": 4,
        },
        "calibration": {
            "positive_threshold": 50,
            "confusion": {
                "true_positive": 1,
                "false_positive": 2,
                "true_negative": 0,
                "false_negative": 2,
            },
            "precision": 0.333,
            "recall": 0.333,
            "false_positive_rate": 1.0,
        },
        "window_drift": {
            "comparison": "recent_half_vs_older_half",
            "current_window": {
                "label_count": 2,
                "mean_topic_score": 82.5,
                "positive_label_rate": 0.0,
            },
            "reference_window": {
                "label_count": 3,
                "mean_topic_score": 41.6667,
                "positive_label_rate": 1.0,
            },
            "mean_topic_score_delta": 40.8333,
            "positive_label_rate_delta": -1.0,
        },
        "maintenance_flags": [
            "false_positive_pressure",
            "mean_score_shift",
            "label_mix_shift",
        ],
        "recommended_action": {
            "action": "create_learning_run_manual_review",
            "reason": "drift_flags_with_new_labels",
            "auto_activate": False,
        },
        "limitations": [
            "compact_profile_only",
            "recent_labels_only",
            "not_full_feature_store",
            "not_time_based_backtest",
            "not_online_ab_test",
            "raw_urls_not_returned",
            "does_not_create_learning_run",
            "does_not_auto_activate_scorer",
        ],
    }
    assert db.added == []
    assert db.committed is False


def test_topic_scorer_maintenance_profile_defaults_to_no_action_without_enough_labels() -> None:
    db = _FakeLearningDb(
        [
            _row(1, TopicPageLabel.STRONG, 80),
            _row(2, TopicPageLabel.IRRELEVANT, 10),
        ]
    )
    service = TopicLearningService()

    profile = service.topic_scorer_maintenance_profile(
        db,
        limit=10,
        now=datetime(2026, 5, 20, 12, 0, tzinfo=UTC),
    )

    assert profile["active_scorer_version"] == "topic-link-rule-v1"
    assert profile["active_scorer"]["fallback_default"] is True
    assert profile["counts"]["recent_label_count"] == 2
    assert profile["maintenance_flags"] == ["insufficient_recent_labels"]
    assert profile["recommended_action"] == {
        "action": "none",
        "reason": "insufficient_recent_labels",
        "auto_activate": False,
    }
    assert db.added == []
    assert db.committed is False


def test_scorer_promotion_risk_profile_combines_activation_and_branch_yield_without_raw_keys() -> None:
    candidate = TopicScorerVersion(
        id=21,
        version="topic-link-rule-v1-learned-21",
        status="rejected",
        base_version="topic-link-rule-v1",
        scorer_kind="rule_weighted_topic_link",
        weights_json={"anchor_match": 45},
        thresholds_json={"strong": 65, "weak": 35},
        evaluation_report_json={
            "example_count": 8,
            "candidate_false_positive_count": 0,
            "false_positive_regression": False,
            "activation_decision": {
                "activated": False,
                "reason": "auto_activation_disabled",
                "example_count": 8,
            },
            "parameter_drift": {
                "max_threshold_delta": 5,
                "max_weight_delta": 8,
                "too_large": False,
            },
        },
    )
    risky = TopicScorerVersion(
        id=22,
        version="topic-link-rule-v1-learned-22",
        status="rejected",
        base_version="topic-link-rule-v1",
        scorer_kind="rule_weighted_topic_link",
        weights_json={"anchor_match": 10},
        thresholds_json={"strong": 90, "weak": 80},
        evaluation_report_json={
            "example_count": 8,
            "candidate_false_positive_count": 3,
            "false_positive_regression": True,
            "activation_decision": {
                "activated": False,
                "reason": "false_positive_regression",
                "example_count": 8,
            },
            "parameter_drift": {
                "max_threshold_delta": 35,
                "max_weight_delta": 40,
                "too_large": True,
            },
        },
    )
    metrics = [
        BranchYieldMetric(
            scope_type="host",
            scope_key="private.example.com",
            host_key="private.example.com",
            selected_count=10,
            strong_label_count=6,
            weak_label_count=2,
            irrelevant_label_count=1,
            average_topic_score=72,
            yield_score=80,
            scorer_version="topic-link-rule-v1-learned-21",
        ),
        BranchYieldMetric(
            scope_type="path_signature",
            scope_key="/private/:id",
            path_signature="/private/:id",
            selected_count=8,
            strong_label_count=0,
            weak_label_count=1,
            irrelevant_label_count=6,
            average_topic_score=78,
            yield_score=12,
            scorer_version="topic-link-rule-v1-learned-22",
        ),
    ]
    db = _FakeLearningDb(
        {
            (TopicScorerVersion,): [candidate, risky],
            (BranchYieldMetric,): metrics,
        }
    )
    service = TopicLearningService()

    profile = service.scorer_promotion_risk_profile(db, limit=10)

    assert profile == {
        "profile": "vowpal-wabbit-inspired-topic-scorer-promotion-risk-profile-v1",
        "source": "topic_scorer_versions_and_branch_yield_metrics",
        "limit": 10,
        "scorer_version_count": 2,
        "candidate_profile_limit": 10,
        "candidate_profile_count": 2,
        "candidate_profile_total_count": 2,
        "candidate_profile_truncated": False,
        "candidate_profiles": [
            {
                "scorer_version": "topic-link-rule-v1-learned-21",
                "status": "rejected",
                "base_version": "topic-link-rule-v1",
                "activation_decision": {
                    "activated": False,
                    "reason": "auto_activation_disabled",
                    "example_count": 8,
                },
                "promotion_status": "review_candidate",
                "risk_flags": [],
                "example_count": 8,
                "false_positive_count": 0,
                "false_positive_regression": False,
                "parameter_drift_too_large": False,
                "branch_metric_count": 1,
                "branch_selected_count": 10,
                "positive_branch_metric_count": 1,
                "low_yield_branch_metric_count": 0,
                "average_yield_score": 80.0,
            },
            {
                "scorer_version": "topic-link-rule-v1-learned-22",
                "status": "rejected",
                "base_version": "topic-link-rule-v1",
                "activation_decision": {
                    "activated": False,
                    "reason": "false_positive_regression",
                    "example_count": 8,
                },
                "promotion_status": "blocked",
                "risk_flags": [
                    "false_positive_regression",
                    "parameter_drift_too_large",
                    "low_branch_yield",
                ],
                "example_count": 8,
                "false_positive_count": 3,
                "false_positive_regression": True,
                "parameter_drift_too_large": True,
                "branch_metric_count": 1,
                "branch_selected_count": 8,
                "positive_branch_metric_count": 0,
                "low_yield_branch_metric_count": 1,
                "average_yield_score": 12.0,
            },
        ],
        "limitations": [
            "bounded_scorer_versions_only",
            "branch_yield_metrics_only",
            "not_online_ab_test",
            "not_counterfactual_policy_evaluation",
            "not_automatic_scorer_activation",
            "raw_urls_not_returned",
            "raw_branch_scope_keys_not_returned",
        ],
    }
    dumped = str(profile)
    assert "private.example.com" not in dumped
    assert "/private/:id" not in dumped
    assert db.added == []
    assert db.committed is False


def test_frontier_exploration_policy_profile_summarizes_logged_decisions_without_raw_urls_or_branch_keys() -> None:
    decision_attempts = [
        _attempt_with_decision(
            decision_id=1,
            decision_kind="next_frontier_decision",
            status="selected",
            selected_url_id=11,
            selected_url="https://private.example.com/secret",
            decision_json={
                "selected_topic_score": 88,
                "selected_uncertainty_score": 20,
                "strategy": {"version": "single-topic-best-first-v1"},
                "logged_bandit_feedback": {
                    "profile": "open-bandit-vowpal-metarank-inspired-frontier-logged-feedback-metadata-v1",
                    "source": "frontier_runtime_deterministic_policy",
                    "behavior_policy_id": "single-topic-best-first-v1",
                    "action_probability": 1.0,
                    "selection_probability": 1.0,
                    "propensity_model": "deterministic_selected_action_probability",
                    "selected_url_id": 11,
                    "raw_url_persisted": False,
                },
            },
        ),
        _attempt_with_decision(
            decision_id=2,
            decision_kind="next_frontier_decision",
            status="selected",
            selected_url_id=12,
            selected_url="https://private.example.com/uncertain",
            decision_json={
                "selected": {
                    "topic_score": 51,
                    "uncertainty_score": 91,
                },
                "strategy": {"version": "single-topic-best-first-v1"},
            },
        ),
        _attempt_with_decision(
            decision_id=3,
            decision_kind="next_frontier_decision",
            status="selected",
            selected_url_id=13,
            selected_url="https://private.example.com/low-score",
            decision_json={
                "selected_topic_score": 15,
                "selected_uncertainty_score": 30,
                "strategy_version": "single-topic-best-first-v2",
            },
        ),
    ]
    metrics = [
        BranchYieldMetric(
            scope_type="host",
            scope_key="private.example.com",
            selected_count=10,
            strong_label_count=4,
            weak_label_count=2,
            irrelevant_label_count=1,
            yield_score=70,
            scorer_version="topic-link-rule-v1",
        ),
        BranchYieldMetric(
            scope_type="path_signature",
            scope_key="/private/:id",
            selected_count=5,
            strong_label_count=0,
            weak_label_count=0,
            irrelevant_label_count=4,
            yield_score=10,
            scorer_version="topic-link-rule-v1",
        ),
    ]
    db = _FakeLearningDb(
        {
            (FrontierAttempt,): decision_attempts,
            (BranchYieldMetric,): metrics,
        }
    )
    service = TopicLearningService()

    profile = service.frontier_exploration_policy_profile(db, limit=50, target_exploration_rate=0.2)

    assert profile == {
        "profile": "open-bandit-vowpal-inspired-frontier-exploration-policy-profile-v1",
        "source": "frontier_attempts_result_json_frontier_decision_audit_and_branch_yield_metrics",
        "limit": 50,
        "target_exploration_rate": 0.2,
        "decision_count": 3,
        "selected_count": 3,
        "exploration_selected_count": 2,
        "exploitation_selected_count": 1,
        "exploration_rate": 0.6667,
        "logged_feedback_ready_count": 1,
        "logged_feedback_coverage_rate": 0.3333,
        "selection_mode_counts": {
            "exploitation": 1,
            "low_score_exploration": 1,
            "uncertainty_exploration": 1,
        },
        "topic_score_bucket_counts": {"0-19": 1, "40-59": 1, "80-100": 1},
        "uncertainty_bucket_counts": {"0-24": 1, "25-49": 1, "75-100": 1},
        "strategy_version_counts": {
            "single-topic-best-first-v1": 2,
            "single-topic-best-first-v2": 1,
        },
        "branch_yield_summary": {
            "metric_count": 2,
            "selected_count": 15,
            "positive_metric_count": 1,
            "low_yield_metric_count": 1,
            "average_yield_score": 40.0,
        },
        "policy_adjustment": {
            "status": "reduce_exploration",
            "recommended_exploration_rate": 0.2,
            "reason": "reduce_exploration",
        },
        "logged_bandit_feedback_shape": {
            "context": ["topic_score_bucket", "uncertainty_bucket", "strategy_version", "branch_yield_bucket"],
            "action": "selected_url_or_branch",
            "reward": "topic_label_or_capture_success_bucket",
            "action_probability": "logged_behavior_policy_propensity_or_future_explicit_exploration_probability",
            "raw_url_persisted": False,
            "raw_branch_scope_key_persisted": False,
        },
        "limitations": [
            "compact_profile_only",
            "bounded_recent_decisions_only",
            "not_runtime_bandit_policy",
            "not_counterfactual_policy_evaluation",
            "deterministic_selected_action_probability_only",
            "not_exploration_probability_logger",
            "not_automatic_strategy_activation",
            "raw_urls_not_returned",
            "raw_branch_scope_keys_not_returned",
        ],
    }
    dumped = str(profile)
    assert "https://private.example.com" not in dumped
    assert "private.example.com" not in dumped
    assert "/private/:id" not in dumped
    assert db.added == []
    assert db.committed is False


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


def test_frontier_ranking_feedback_readiness_profile_summarizes_event_join_readiness_without_raw_urls() -> None:
    attempts = [
        _attempt_with_decision(
            decision_id=1,
            decision_kind="next_frontier_decision",
            status="selected",
            selected_url_id=11,
            selected_url="https://private.example.com/secret",
            attempt_status="captured",
            attempt_result={"saved_information_summary": {"saved_record_count": 2}},
            decision_json={
                "selected_topic_score": 88,
                "selected_uncertainty_score": 20,
                "strategy": {"version": "single-topic-best-first-v1"},
                "logged_bandit_feedback": {
                    "profile": "open-bandit-vowpal-metarank-inspired-frontier-logged-feedback-metadata-v1",
                    "source": "frontier_runtime_deterministic_policy",
                    "behavior_policy_id": "single-topic-best-first-v1",
                    "action_probability": 1.0,
                    "selection_probability": 1.0,
                    "selected_url_id": 11,
                    "raw_url_persisted": False,
                },
            },
        ),
        _attempt_with_decision(
            decision_id=2,
            decision_kind="next_frontier_decision",
            status="selected",
            selected_url_id=12,
            selected_url="https://private.example.com/failed",
            attempt_status="failed",
            decision_json={
                "selected_topic_score": 45,
                "strategy_version": "single-topic-best-first-v2",
            },
        ),
    ]
    labels = [
        TopicPageLabelRecord(id=1, url_id=11, label=TopicPageLabel.STRONG),
        TopicPageLabelRecord(id=2, url_id=13, label=TopicPageLabel.IRRELEVANT),
    ]
    metrics = [
        BranchYieldMetric(
            id=1,
            scope_type="host",
            scope_key="private.example.com",
            selected_count=10,
            success_count=3,
            failure_count=1,
            strong_label_count=2,
            weak_label_count=1,
            irrelevant_label_count=1,
            yield_score=80,
            scorer_version="topic-link-rule-v1",
        )
    ]
    db = _FakeLearningDb(
        {
            (FrontierAttempt,): attempts,
            (TopicPageLabelRecord,): labels,
            (BranchYieldMetric,): metrics,
        }
    )
    service = TopicLearningService()

    profile = service.frontier_ranking_feedback_readiness_profile(db, limit=50)

    assert profile == {
        "profile": "metarank-inspired-frontier-ranking-feedback-readiness-profile-v1",
        "source": "frontier_attempts_embedded_decision_audit_frontier_attempts_topic_labels_branch_yield_metrics",
            "limit": 50,
            "sample": {
                "decision_count": 2,
                "ranking_event_count": 2,
                "ranking_event_with_action_probability_count": 1,
                "ranking_event_with_strategy_version_count": 2,
                "selected_url_id_count": 2,
            "attempt_count": 2,
            "terminal_attempt_count": 2,
            "attempt_result_event_count": 2,
            "topic_label_event_count": 2,
            "branch_yield_metric_count": 1,
        },
        "join_readiness": {
            "decision_to_attempt_join_ready_count": 2,
            "decision_to_label_join_ready_count": 1,
            "selected_url_id_without_attempt_count": 0,
            "selected_url_id_without_label_count": 1,
            "reward_signal_event_count": 5,
            "reward_signal_sources": {
                "frontier_attempt_result_event_count": 2,
                "topic_label_event_count": 2,
                "branch_yield_metric_event_count": 1,
            },
            "readiness_status": "ready_for_offline_feedback_join",
                "blockers": [],
                "selected_url_id_missing": False,
                "action_probability_coverage_rate": 0.5,
                "decision_to_attempt_join_coverage_rate": 1.0,
                "decision_to_label_join_coverage_rate": 0.5,
            },
        "event_stream_contract": {
            "ranking_event": "frontier_attempts.result_json.frontier_decision_audit",
            "interaction_event": "frontier_attempts + topic_page_labels",
            "item_event": "topic_frontier_states/url_id metadata (not read here)",
            "reward_join_key": "selected_url_id/url_id",
            "action_probability_required": True,
        },
        "metarank_boundaries": {
            "ranking_events": "frontier_attempts.result_json.frontier_decision_audit",
            "interaction_events": "frontier_attempts_and_topic_page_labels",
            "feature_events": "compact_topic_feature_log",
            "feedback_join": "bounded_readiness_profile_only",
            "ranker_training": "not_runtime_ranker_training",
        },
        "limitations": [
            "compact_profile_only",
            "bounded_recent_decisions_only",
            "bounded_recent_attempts_only",
            "bounded_recent_labels_only",
            "bounded_branch_yield_metrics_only",
            "not_runtime_ranker",
            "not_feedback_join_job",
            "not_model_training",
            "not_counterfactual_policy_evaluation",
            "not_automatic_strategy_activation",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
            "raw_branch_scope_keys_not_returned",
        ],
    }
    dumped = str(profile)
    assert "https://private.example.com" not in dumped
    assert "private.example.com" not in dumped
    assert "secret" not in dumped
    assert db.added == []
    assert db.committed is False


def test_frontier_ranking_feedback_readiness_profile_rejects_invalid_limit() -> None:
    service = TopicLearningService()

    try:
        service.frontier_ranking_feedback_readiness_profile(_FakeLearningDb({}), limit=0)
    except ValueError as exc:
        assert str(exc) == "limit must be >= 1"
    else:
        raise AssertionError("expected ValueError")


def test_frontier_reward_join_profile_returns_compact_reward_rows_without_raw_urls() -> None:
    attempts = [
        _attempt_with_decision(
            decision_id=10,
            decision_kind="run_next",
            status="captured",
            selected_url_id=11,
            selected_url="https://private.example.com/secret",
            attempt_status="captured",
            attempt_result={"saved_information_summary": {"saved_record_count": 2, "structured_field_count": 3}},
            decision_json={
                "logged_bandit_feedback": {
                    "behavior_policy_id": "single-topic-best-first-v1",
                    "action_probability": 1.0,
                }
            },
        ),
        _attempt_with_decision(
            decision_id=11,
            decision_kind="run_next",
            status="failed",
            selected_url_id=12,
            selected_url="https://private.example.com/failed",
            attempt_status="failed",
            attempt_result={"error_kind": "runtime_error"},
            decision_json={"strategy": {"version": "single-topic-best-first-v1"}},
        ),
    ]
    labels = [
        TopicPageLabelRecord(id=20, url_id=11, label=TopicPageLabel.STRONG),
        TopicPageLabelRecord(id=21, url_id=12, label=TopicPageLabel.IRRELEVANT),
    ]
    metrics = [
        BranchYieldMetric(
            id=30,
            scope_type="host",
            scope_key="private.example.com",
            selected_count=5,
            success_count=2,
            failure_count=1,
            strong_label_count=1,
            yield_score=80,
        )
    ]
    db = _FakeLearningDb(
        {
            (FrontierAttempt,): attempts,
            (TopicPageLabelRecord,): labels,
            (BranchYieldMetric,): metrics,
        }
    )
    service = TopicLearningService()

    profile = service.frontier_reward_join_profile(db, limit=50)

    assert profile == {
        "profile": "feast-inspired-frontier-reward-join-profile-v1",
        "source": "frontier_attempts_embedded_decision_audit_frontier_attempts_topic_labels_branch_yield_metrics",
        "limit": 50,
        "sample": {
            "decision_count": 2,
            "selected_decision_count": 2,
            "logged_feedback_decision_count": 1,
            "attempt_count": 2,
            "topic_label_count": 2,
            "branch_yield_metric_count": 1,
            "joined_attempt_count": 2,
            "joined_topic_label_count": 2,
            "reward_row_count": 2,
            "reward_row_truncated": False,
        },
        "reward_join": {
            "join_status": "reward_join_preview_ready",
            "blockers": [],
            "decision_to_attempt_join_rate": 1.0,
            "decision_to_label_join_rate": 1.0,
            "logged_feedback_coverage_rate": 0.5,
            "reward_bucket_counts": {"negative_topic_reward": 1, "positive_topic_reward": 1},
            "topic_label_bucket_counts": {"topic_irrelevant": 1, "topic_strong": 1},
            "capture_success_bucket_counts": {"capture_success": 1, "capture_unsuccessful": 1},
            "saved_information_bucket_counts": {
                "saved_information_missing": 1,
                "saved_information_present": 1,
            },
            "branch_reward_summary": {
                "metric_count": 1,
                "selected_count": 5,
                "positive_metric_count": 1,
                "low_yield_metric_count": 0,
                "average_yield_score": 80.0,
            },
        },
        "reward_rows": [
            {
                "profile": "feast-inspired-frontier-compact-reward-row-v1",
                "decision_id": 10,
                "selected_url_id": 11,
                "attempt_id": 10,
                "topic_label_id": 20,
                "logged_feedback_ready": True,
                "behavior_policy_id": "single-topic-best-first-v1",
                "action_probability_present": True,
                "topic_label_bucket": "topic_strong",
                "capture_success_bucket": "capture_success",
                "saved_information_bucket": "saved_information_present",
                "reward_bucket": "positive_topic_reward",
                "reward_observed": True,
                "raw_url_persisted": False,
                "raw_page_text_persisted": False,
            },
            {
                "profile": "feast-inspired-frontier-compact-reward-row-v1",
                "decision_id": 11,
                "selected_url_id": 12,
                "attempt_id": 11,
                "topic_label_id": 21,
                "logged_feedback_ready": False,
                "behavior_policy_id": "single-topic-best-first-v1",
                "action_probability_present": False,
                "topic_label_bucket": "topic_irrelevant",
                "capture_success_bucket": "capture_unsuccessful",
                "saved_information_bucket": "saved_information_missing",
                "reward_bucket": "negative_topic_reward",
                "reward_observed": True,
                "raw_url_persisted": False,
                "raw_page_text_persisted": False,
            },
        ],
        "point_in_time_contract": {
            "entity_key": "selected_url_id",
            "event_time": "frontier_attempts.started_at_or_created_at",
            "attempt_join": "latest_frontier_attempt_for_selected_url_id_in_bounded_sample",
            "topic_label_join": "latest_topic_page_label_for_selected_url_id_in_bounded_sample",
            "reward_observed_after_decision": True,
            "raw_url_persisted": False,
            "raw_page_text_persisted": False,
            "raw_branch_scope_key_persisted": False,
        },
        "limitations": [
            "compact_profile_only",
            "bounded_recent_decisions_only",
            "bounded_recent_attempts_only",
            "bounded_recent_labels_only",
            "bounded_branch_yield_metrics_only",
            "not_materialized_training_table",
            "not_point_in_time_correct_export_job",
            "not_counterfactual_policy_evaluation",
            "not_online_training_job",
            "not_automatic_strategy_activation",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
            "raw_branch_scope_keys_not_returned",
        ],
    }
    dumped = str(profile)
    assert "https://private.example.com" not in dumped
    assert "private.example.com" not in dumped
    assert "secret" not in dumped
    assert db.added == []
    assert db.committed is False


def test_frontier_reward_join_profile_rejects_invalid_limit() -> None:
    service = TopicLearningService()

    try:
        service.frontier_reward_join_profile(_FakeLearningDb({}), limit=0)
    except ValueError as exc:
        assert str(exc) == "limit must be >= 1"
    else:
        raise AssertionError("expected ValueError")


def test_frontier_candidate_action_profile_returns_compact_rows_without_raw_urls() -> None:
    attempts = [
        _attempt_with_decision(
            decision_id=1,
            decision_kind="run_next",
            status="captured",
            selected_url_id=11,
            selected_url="https://private.example.com/secret",
            attempt_status="captured",
            decision_json={
                "candidate_snapshot": {
                    "profile": "compact-frontier-candidate-snapshot-v1",
                    "limit": 25,
                    "truncated": False,
                    "items": [
                        {
                            "frontier_id": 101,
                            "url_id": 11,
                            "url": "https://private.example.com/secret",
                            "status": "queued",
                            "suggested_priority": 90,
                            "topic_hit_score": 88,
                            "topic_uncertainty_score": 20,
                        },
                        {
                            "frontier_id": 102,
                            "url_id": 12,
                            "url": "https://private.example.com/other",
                            "status": "blocked",
                            "suppression_hint": "trap_path",
                            "suggested_priority": 40,
                            "topic_hit_score": 45,
                            "topic_uncertainty_score": 75,
                        },
                    ],
                },
                "logged_bandit_feedback": {
                    "behavior_policy_id": "single-topic-best-first-v1",
                    "action_probability": 1.0,
                    "candidate_set_hash_prefix": "abc123def456",
                },
            },
        ),
        _attempt_with_decision(
            decision_id=2,
            decision_kind="run_next",
            status="captured",
            selected_url_id=21,
            selected_url="https://private.example.com/truncated",
            attempt_status="captured",
            decision_json={
                "candidate_snapshot": {
                    "profile": "compact-frontier-candidate-snapshot-v1",
                    "limit": 1,
                    "truncated": True,
                    "items": [
                        {
                            "frontier_id": 201,
                            "url_id": 21,
                            "url": "https://private.example.com/truncated",
                            "status": "captured",
                            "topic_hit_score": 12,
                            "topic_uncertainty_score": 55,
                        }
                    ],
                }
            },
        ),
    ]
    db = _FakeLearningDb({(FrontierAttempt,): attempts})
    service = TopicLearningService()

    profile = service.frontier_candidate_action_profile(db, limit=50)

    assert profile == {
        "profile": "open-bandit-metarank-inspired-frontier-candidate-action-profile-v1",
        "source": "frontier_attempts_result_json_frontier_decision_audit_candidate_snapshots_logged_feedback_metadata",
        "limit": 50,
        "sample": {
            "decision_count": 2,
            "decision_with_candidate_snapshot_count": 2,
            "logged_feedback_decision_count": 1,
            "candidate_action_row_count": 3,
            "candidate_action_row_truncated": False,
            "selected_candidate_row_count": 2,
            "candidate_action_set_hash_count": 1,
            "truncated_candidate_set_count": 1,
        },
        "candidate_action_profile": {
            "profile_status": "candidate_action_profile_ready",
            "blockers": [],
            "candidate_snapshot_coverage_rate": 1.0,
            "logged_feedback_coverage_rate": 0.5,
            "selected_candidate_row_coverage_rate": 1.0,
            "candidate_status_counts": {
                "candidate_blocked": 1,
                "candidate_selectable": 1,
                "candidate_terminal": 1,
            },
            "topic_score_bucket_counts": {"0-19": 1, "40-59": 1, "80-100": 1},
            "uncertainty_bucket_counts": {"0-24": 1, "50-74": 1, "75-100": 1},
        },
        "candidate_action_rows": [
            {
                "profile": "open-bandit-metarank-inspired-frontier-compact-candidate-action-row-v1",
                "decision_id": 1,
                "selected_url_id": 11,
                "candidate_url_id": 11,
                "candidate_frontier_id": 101,
                "candidate_rank": 1,
                "candidate_status": "candidate_selectable",
                "selected": True,
                "candidate_set_hash_prefix": "abc123def456",
                "behavior_policy_id": "single-topic-best-first-v1",
                "action_probability_present": True,
                "topic_score_bucket": "80-100",
                "uncertainty_bucket": "0-24",
                "suggested_priority_bucket": "80-plus",
                "suppression_bucket": "not_suppressed",
                "raw_url_persisted": False,
                "raw_page_text_persisted": False,
                "raw_branch_scope_key_persisted": False,
            },
            {
                "profile": "open-bandit-metarank-inspired-frontier-compact-candidate-action-row-v1",
                "decision_id": 1,
                "selected_url_id": 11,
                "candidate_url_id": 12,
                "candidate_frontier_id": 102,
                "candidate_rank": 2,
                "candidate_status": "candidate_blocked",
                "selected": False,
                "candidate_set_hash_prefix": "abc123def456",
                "behavior_policy_id": "single-topic-best-first-v1",
                "action_probability_present": True,
                "topic_score_bucket": "40-59",
                "uncertainty_bucket": "75-100",
                "suggested_priority_bucket": "20-49",
                "suppression_bucket": "suppressed",
                "raw_url_persisted": False,
                "raw_page_text_persisted": False,
                "raw_branch_scope_key_persisted": False,
            },
            {
                "profile": "open-bandit-metarank-inspired-frontier-compact-candidate-action-row-v1",
                "decision_id": 2,
                "selected_url_id": 21,
                "candidate_url_id": 21,
                "candidate_frontier_id": 201,
                "candidate_rank": 1,
                "candidate_status": "candidate_terminal",
                "selected": True,
                "candidate_set_hash_prefix": None,
                "behavior_policy_id": None,
                "action_probability_present": False,
                "topic_score_bucket": "0-19",
                "uncertainty_bucket": "50-74",
                "suggested_priority_bucket": "priority_missing",
                "suppression_bucket": "not_suppressed",
                "raw_url_persisted": False,
                "raw_page_text_persisted": False,
                "raw_branch_scope_key_persisted": False,
            },
        ],
        "candidate_action_contract": {
            "action_set_source": "frontier_attempts.result_json.frontier_decision_audit.decision_json.candidate_snapshot.items",
            "candidate_set_digest_source": (
                "frontier_attempts.result_json.frontier_decision_audit.decision_json."
                "logged_bandit_feedback.candidate_set_hash_prefix"
            ),
            "join_key": "decision_id_plus_candidate_url_id",
            "position_field": "candidate_rank",
            "selected_action_field": "selected",
            "raw_url_persisted": False,
            "raw_page_text_persisted": False,
            "raw_branch_scope_key_persisted": False,
        },
        "limitations": [
            "compact_profile_only",
            "bounded_recent_decisions_only",
            "bounded_candidate_snapshot_only",
            "not_materialized_candidate_action_table",
            "not_full_candidate_action_export_job",
            "not_counterfactual_policy_evaluation",
            "not_online_training_job",
            "not_automatic_strategy_activation",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
            "raw_branch_scope_keys_not_returned",
        ],
    }
    dumped = str(profile)
    assert "https://private.example.com" not in dumped
    assert "private.example.com" not in dumped
    assert "secret" not in dumped
    assert db.added == []
    assert db.committed is False


def test_frontier_candidate_action_profile_rejects_invalid_limit() -> None:
    service = TopicLearningService()

    try:
        service.frontier_candidate_action_profile(_FakeLearningDb({}), limit=0)
    except ValueError as exc:
        assert str(exc) == "limit must be >= 1"
    else:
        raise AssertionError("expected ValueError")


def test_frontier_reward_training_export_readiness_profile_returns_compact_rows_without_raw_urls() -> None:
    attempts = [
        _attempt_with_decision(
            decision_id=10,
            decision_kind="run_next",
            status="captured",
            selected_url_id=11,
            selected_url="https://private.example.com/secret",
            attempt_status="captured",
            attempt_result={"saved_information_summary": {"saved_record_count": 2}},
            created_at=datetime(2026, 5, 20, 12, 0, tzinfo=UTC),
            decision_json={
                "candidate_snapshot": {
                    "profile": "compact-frontier-candidate-snapshot-v1",
                    "items": [
                        {
                            "frontier_id": 101,
                            "url_id": 11,
                            "url": "https://private.example.com/secret",
                            "status": "queued",
                            "topic_hit_score": 88,
                            "topic_uncertainty_score": 20,
                        }
                    ],
                },
                "logged_bandit_feedback": {
                    "behavior_policy_id": "single-topic-best-first-v1",
                    "action_probability": 1.0,
                    "candidate_set_hash_prefix": "abc123def456",
                },
            },
        ),
        _attempt_with_decision(
            decision_id=11,
            decision_kind="run_next",
            status="failed",
            selected_url_id=12,
            selected_url="https://private.example.com/failed",
            attempt_status="failed",
            attempt_result={"error_kind": "timeout"},
            created_at=datetime(2026, 5, 19, 12, 0, tzinfo=UTC),
            decision_json={"strategy": {"version": "single-topic-best-first-v1"}},
        ),
    ]
    labels = [
        TopicPageLabelRecord(id=20, url_id=11, label=TopicPageLabel.STRONG),
        TopicPageLabelRecord(id=21, url_id=12, label=TopicPageLabel.IRRELEVANT),
    ]
    db = _FakeLearningDb(
        {
            (FrontierAttempt,): attempts,
            (TopicPageLabelRecord,): labels,
        }
    )
    service = TopicLearningService()

    profile = service.frontier_reward_training_export_readiness_profile(db, limit=50)

    assert profile == {
        "profile": "feast-open-bandit-inspired-frontier-reward-training-export-readiness-profile-v1",
        "source": "frontier_reward_join_and_candidate_action_profiles",
        "limit": 50,
        "sample": {
            "decision_count": 2,
            "selected_decision_count": 2,
            "logged_feedback_decision_count": 1,
            "behavior_policy_decision_count": 2,
            "action_probability_decision_count": 1,
            "candidate_snapshot_decision_count": 1,
            "selected_candidate_action_count": 1,
            "candidate_set_hash_count": 1,
            "reward_observed_count": 2,
            "event_time_count": 2,
            "training_row_profile_count": 2,
            "training_row_profile_truncated": False,
        },
        "training_export_readiness": {
            "export_status": "training_export_profile_ready",
            "blockers": [],
            "logged_feedback_coverage_rate": 0.5,
            "behavior_policy_coverage_rate": 1.0,
            "candidate_snapshot_coverage_rate": 0.5,
            "selected_candidate_action_coverage_rate": 0.5,
            "candidate_set_hash_coverage_rate": 0.5,
            "reward_observed_coverage_rate": 1.0,
            "event_time_coverage_rate": 1.0,
            "reward_bucket_counts": {"negative_topic_reward": 1, "positive_topic_reward": 1},
            "decision_day_partition_counts": {"2026-05-19": 1, "2026-05-20": 1},
        },
        "training_row_profiles": [
            {
                "profile": "feast-open-bandit-inspired-frontier-compact-training-row-profile-v1",
                    "decision_id": 10,
                "selected_url_id": 11,
                "decision_day": "2026-05-20",
                "export_shard_id": 11,
                "behavior_policy_id": "single-topic-best-first-v1",
                "action_probability_present": True,
                "candidate_snapshot_present": True,
                "selected_candidate_action_present": True,
                "selected_candidate_rank": 1,
                "candidate_set_hash_prefix": "abc123def456",
                "reward_observed": True,
                "reward_bucket": "positive_topic_reward",
                "topic_label_bucket": "topic_strong",
                "capture_success_bucket": "capture_success",
                "saved_information_bucket": "saved_information_present",
                "raw_url_persisted": False,
                "raw_page_text_persisted": False,
                "raw_branch_scope_key_persisted": False,
            },
            {
                "profile": "feast-open-bandit-inspired-frontier-compact-training-row-profile-v1",
                    "decision_id": 11,
                "selected_url_id": 12,
                "decision_day": "2026-05-19",
                "export_shard_id": 12,
                "behavior_policy_id": "single-topic-best-first-v1",
                "action_probability_present": False,
                "candidate_snapshot_present": False,
                "selected_candidate_action_present": False,
                "selected_candidate_rank": None,
                "candidate_set_hash_prefix": None,
                "reward_observed": True,
                "reward_bucket": "negative_topic_reward",
                "topic_label_bucket": "topic_irrelevant",
                "capture_success_bucket": "capture_unsuccessful",
                "saved_information_bucket": "saved_information_missing",
                "raw_url_persisted": False,
                "raw_page_text_persisted": False,
                "raw_branch_scope_key_persisted": False,
            },
        ],
        "training_export_contract": {
            "entity_key": "selected_url_id",
            "event_time": "frontier_attempts.started_at_or_created_at",
            "partition_key": "decision_day_plus_selected_url_id_mod_4096",
            "reward_join": "bounded_latest_frontier_attempt_and_topic_label_for_selected_url_id",
            "candidate_action_join": "decision_id_plus_selected_url_id_from_candidate_snapshot",
            "behavior_policy_required": True,
            "action_probability_required": True,
            "candidate_set_hash_required": True,
            "point_in_time_correct_export_required_before_training": True,
            "raw_url_persisted": False,
            "raw_page_text_persisted": False,
            "raw_branch_scope_key_persisted": False,
        },
        "limitations": [
            "compact_profile_only",
            "bounded_recent_decisions_only",
            "bounded_recent_attempts_only",
            "bounded_recent_labels_only",
            "not_materialized_training_table",
            "not_point_in_time_correct_export_job",
            "not_logged_bandit_export_job",
            "not_full_candidate_action_export_job",
            "not_counterfactual_policy_evaluation",
            "not_online_training_job",
            "not_automatic_strategy_activation",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
            "raw_branch_scope_keys_not_returned",
        ],
    }
    dumped = str(profile)
    assert "https://private.example.com" not in dumped
    assert "private.example.com" not in dumped
    assert "secret" not in dumped
    assert db.added == []
    assert db.committed is False


def test_frontier_reward_training_export_readiness_profile_rejects_invalid_limit() -> None:
    service = TopicLearningService()

    try:
        service.frontier_reward_training_export_readiness_profile(_FakeLearningDb({}), limit=0)
    except ValueError as exc:
        assert str(exc) == "limit must be >= 1"
    else:
        raise AssertionError("expected ValueError")


def test_topic_scorer_maintenance_profile_handles_naive_datetimes() -> None:
    active_scorer = TopicScorerVersion(
        id=8,
        version="topic-link-rule-v1-learned-8",
        status="active",
        base_version="topic-link-rule-v1",
        scorer_kind="rule_weighted_topic_link",
        weights_json={"anchor_match": 40},
        thresholds_json={"strong": 70, "weak": 35},
        activated_at=datetime(2026, 5, 18, 12, 0),
    )
    rows = [
        (
            _label_at(1, TopicPageLabel.STRONG, datetime(2026, 5, 20, 11, 0)),
            _url(1, "https://example.com/topic/1"),
            _state(1, topic_score=80, scorer_version="topic-link-rule-v1-learned-8"),
        ),
        (
            _label_at(2, TopicPageLabel.IRRELEVANT, datetime(2026, 5, 17, 11, 0)),
            _url(2, "https://example.com/noise/2"),
            _state(2, topic_score=10, scorer_version="topic-link-rule-v1"),
        ),
    ]
    db = _FakeLearningDb(
        {
            (TopicScorerVersion,): [active_scorer],
            (TopicPageLabelRecord, Url, TopicFrontierState): rows,
        }
    )
    service = TopicLearningService()

    profile = service.topic_scorer_maintenance_profile(
        db,
        limit=10,
        now=datetime(2026, 5, 20, 12, 0, tzinfo=UTC),
    )

    assert profile["active_scorer"]["age_hours"] == 48.0
    assert profile["active_scorer"]["activated_at"] == "2026-05-18T12:00:00+00:00"
    assert profile["counts"]["labels_since_active_scorer"] == 1


def test_topic_scorer_maintenance_profile_counts_only_profiled_labels_since_active() -> None:
    active_scorer = TopicScorerVersion(
        id=9,
        version="topic-link-rule-v1-learned-9",
        status="active",
        base_version="topic-link-rule-v1",
        scorer_kind="rule_weighted_topic_link",
        weights_json={"anchor_match": 40},
        thresholds_json={"strong": 70, "weak": 35},
        activated_at=datetime(2026, 5, 18, 12, 0, tzinfo=UTC),
    )
    rows = [
        (
            _label_at(1, TopicPageLabel.IRRELEVANT, datetime(2026, 5, 20, 11, 0, tzinfo=UTC)),
            _url(1, "https://example.com/noise/1"),
            _state(1, topic_score=85, scorer_version="topic-link-rule-v1-learned-9"),
        ),
        (
            _label_at(2, TopicPageLabel.IRRELEVANT, datetime(2026, 5, 20, 10, 0, tzinfo=UTC)),
            _url(2, "https://example.com/noise/2"),
            _state(2, topic_score=80, scorer_version="topic-link-rule-v1-learned-9"),
        ),
        (
            _label_at(3, TopicPageLabel.STRONG, datetime(2026, 5, 20, 9, 0, tzinfo=UTC)),
            _url(3, "https://example.com/topic/3"),
            _state(3, topic_score=20, scorer_version="topic-link-rule-v1-learned-9"),
        ),
        (
            _label_at(4, TopicPageLabel.STRONG, datetime(2026, 5, 20, 8, 0, tzinfo=UTC)),
            _url(4, "https://example.com/no-frontier-state"),
            None,
        ),
        (
            _label_at(5, TopicPageLabel.WEAK, datetime(2026, 5, 17, 8, 0, tzinfo=UTC)),
            _url(5, "https://example.com/old/5"),
            _state(5, topic_score=15, scorer_version="topic-link-rule-v1"),
        ),
    ]
    db = _FakeLearningDb(
        {
            (TopicScorerVersion,): [active_scorer],
            (TopicPageLabelRecord, Url, TopicFrontierState): rows,
        }
    )
    service = TopicLearningService()

    profile = service.topic_scorer_maintenance_profile(
        db,
        limit=10,
        now=datetime(2026, 5, 20, 12, 0, tzinfo=UTC),
    )

    assert profile["counts"]["recent_label_count"] == 5
    assert profile["counts"]["profiled_label_count"] == 4
    assert profile["counts"]["labels_since_active_scorer"] == 3
    assert profile["maintenance_flags"] == [
        "false_positive_pressure",
        "mean_score_shift",
        "label_mix_shift",
    ]
    assert profile["recommended_action"] == {
        "action": "review_drift_profile",
        "reason": "drift_flags_without_enough_new_labels",
        "auto_activate": False,
    }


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


def test_scorer_deployment_profile_summarizes_recent_versions_without_raw_training_data() -> None:
    active = TopicScorerVersion(
        id=8,
        version="topic-link-rule-v1-learned-14",
        status="active",
        base_version="topic-link-rule-v1",
        scorer_kind="rule_weighted_topic_link",
        weights_json={"anchor_match": 45},
        thresholds_json={"strong": 72},
        evaluation_report_json={
            "example_count": 12,
            "false_positive_regression": False,
            "activation_decision": {"activated": True, "reason": "thresholds_passed"},
            "feature_log_coverage_rate": 1.0,
            "trap_feature_count": 0,
        },
        activated_at=datetime(2026, 5, 16, 10, 0, tzinfo=UTC),
    )
    candidate = TopicScorerVersion(
        id=9,
        version="topic-link-rule-v1-learned-15",
        status="candidate",
        base_version="topic-link-rule-v1-learned-14",
        scorer_kind="rule_weighted_topic_link",
        weights_json={"anchor_match": 47},
        thresholds_json={"strong": 74},
        evaluation_report_json={
            "example_count": 18,
            "false_positive_regression": False,
            "activation_decision": {"activated": False, "reason": "manual_review_required"},
            "feature_log_coverage_rate": 0.5,
            "trap_feature_count": 1,
            "training_validation_split": {
                "profile": "topic-learning-deterministic-holdout-v1",
                "validation_example_count": 3,
                "validation_label_counts": {"strong": 2, "irrelevant": 1},
                "validation_metrics": {
                    "positive_pass_count": 2,
                    "false_positive_regression": False,
                },
            },
        },
    )
    rejected = TopicScorerVersion(
        id=10,
        version="topic-link-rule-v1-learned-16",
        status="rejected",
        base_version="topic-link-rule-v1-learned-14",
        scorer_kind="rule_weighted_topic_link",
        weights_json={},
        thresholds_json={},
        evaluation_report_json={
            "example_count": 8,
            "false_positive_regression": True,
            "activation_decision": {"activated": False, "reason": "false_positive_regression"},
        },
    )
    db = _FakeLearningDb([active, candidate, rejected])
    service = TopicLearningService()

    profile = service.scorer_deployment_profile(db, limit=10)

    assert db.queries == [(TopicScorerVersion,)]
    assert profile["profile"] == "mlflow-vespa-inspired-topic-scorer-deployment-profile-v1"
    assert profile["source"] == "topic_scorer_versions"
    assert profile["active_scorer_version"] == "topic-link-rule-v1-learned-14"
    assert profile["status_counts"] == {"active": 1, "candidate": 1, "rejected": 1}
    assert profile["deployment_status_counts"] == {
        "active": 1,
        "blocked": 1,
        "needs_manual_review": 1,
    }
    assert profile["deployment_profiles"] == [
        {
            "scorer_version_id": 8,
            "scorer_version": "topic-link-rule-v1-learned-14",
            "status": "active",
            "deployment_status": "active",
            "base_version": "topic-link-rule-v1",
            "example_count": 12,
            "feature_log_coverage_status": "complete",
            "activation_reason": "thresholds_passed",
            "validation_holdout_status": "missing",
            "activated_at": "2026-05-16T10:00:00+00:00",
        },
        {
            "scorer_version_id": 9,
            "scorer_version": "topic-link-rule-v1-learned-15",
            "status": "candidate",
            "deployment_status": "needs_manual_review",
            "base_version": "topic-link-rule-v1-learned-14",
            "example_count": 18,
            "feature_log_coverage_status": "partial",
            "activation_reason": "manual_review_required",
            "validation_holdout_status": "available",
            "activated_at": None,
        },
        {
            "scorer_version_id": 10,
            "scorer_version": "topic-link-rule-v1-learned-16",
            "status": "rejected",
            "deployment_status": "blocked",
            "base_version": "topic-link-rule-v1-learned-14",
            "example_count": 8,
            "feature_log_coverage_status": "missing",
            "activation_reason": "false_positive_regression",
            "validation_holdout_status": "missing",
            "activated_at": None,
        },
    ]
    assert profile["limitations"] == [
        "compact_deployment_profile_only",
        "bounded_scorer_versions_only",
        "not_model_artifact_registry",
        "not_online_ab_test",
        "not_automatic_scorer_activation",
        "raw_training_examples_not_returned",
        "raw_urls_not_returned",
    ]
