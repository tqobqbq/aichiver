from __future__ import annotations

from types import SimpleNamespace

from fastapi.testclient import TestClient

from webarchiver.api.app import app
from webarchiver.db.enums import TopicPageLabel, TopicTermApprovalStatus


def test_topic_review_queue_endpoint_returns_items(monkeypatch) -> None:
    client = TestClient(app)

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_review_service.review_queue",
        lambda db, limit=25: [
            {
                "url_id": 11,
                "url": "https://example.com/topic",
                "topic_hit_score": 58,
                "topic_uncertainty_score": 77,
            }
        ],
    )

    response = client.get("/api/topic-review/queue")

    assert response.status_code == 200
    assert response.json()["items"][0]["topic_uncertainty_score"] == 77


def test_topic_review_label_studio_tasks_endpoint_returns_export(monkeypatch) -> None:
    client = TestClient(app)

    def fake_export(db, *, limit=25):
        assert limit == 12
        return {
            "profile": "label-studio-inspired-topic-review-task-export-v1",
            "task_count": 1,
            "tasks": [{"id": "topic-review-url-11"}],
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_review_service.export_label_studio_tasks",
        fake_export,
    )

    response = client.get("/api/topic-review/label-studio/tasks?limit=12")

    assert response.status_code == 200
    assert response.json() == {
        "profile": "label-studio-inspired-topic-review-task-export-v1",
        "task_count": 1,
        "tasks": [{"id": "topic-review-url-11"}],
    }


def test_topic_review_label_studio_annotation_import_endpoint_returns_result(monkeypatch) -> None:
    client = TestClient(app)

    def fake_import(db, *, task):
        assert task["id"] == "topic-review-url-11"
        return {
            "profile": "label-studio-inspired-topic-review-annotation-import-v1",
            "url_id": 11,
            "label": "strong",
            "annotation_id": "501",
            "agreement_status": "agreed",
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_review_service.import_label_studio_annotation",
        fake_import,
    )

    response = client.post(
        "/api/topic-review/label-studio/annotations/import",
        json={
            "id": "topic-review-url-11",
            "data": {"url_id": 11},
            "annotations": [
                {
                    "id": 501,
                    "result": [
                        {
                            "from_name": "topic_label",
                            "to_name": "url",
                            "type": "choices",
                            "value": {"choices": ["strong"]},
                        }
                    ],
                }
            ],
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "profile": "label-studio-inspired-topic-review-annotation-import-v1",
        "url_id": 11,
        "label": "strong",
        "annotation_id": "501",
        "agreement_status": "agreed",
    }


def test_topic_review_review_qa_summary_endpoint_returns_summary(monkeypatch) -> None:
    client = TestClient(app)

    def fake_summary(db, *, limit=25):
        assert limit == 12
        return {
            "profile": "label-studio-inspired-topic-review-qa-summary-v1",
            "pending_review": {"pending_count": 2},
            "annotation_agreement": {"agreement_counts": {"agreed": 1}},
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_review_service.review_qa_summary",
        fake_summary,
    )

    response = client.get("/api/topic-review/review-qa-summary?limit=12")

    assert response.status_code == 200
    assert response.json() == {
        "profile": "label-studio-inspired-topic-review-qa-summary-v1",
        "pending_review": {"pending_count": 2},
        "annotation_agreement": {"agreement_counts": {"agreed": 1}},
    }


def test_topic_review_scorer_drift_summary_endpoint_returns_summary(monkeypatch) -> None:
    client = TestClient(app)

    def fake_summary(db, *, limit=25):
        assert limit == 12
        return {
            "profile": "label-studio-inspired-topic-scorer-drift-summary-v1",
            "scorer_version_count": 1,
            "scorer_versions": [{"model_version": "topic-link-rule-v2"}],
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_review_service.scorer_drift_summary",
        fake_summary,
    )

    response = client.get("/api/topic-review/scorer-drift-summary?limit=12")

    assert response.status_code == 200
    assert response.json() == {
        "profile": "label-studio-inspired-topic-scorer-drift-summary-v1",
        "scorer_version_count": 1,
        "scorer_versions": [{"model_version": "topic-link-rule-v2"}],
    }


def test_topic_review_scorer_promotion_risk_profile_endpoint_returns_profile(monkeypatch) -> None:
    client = TestClient(app)

    def fake_profile(db, *, limit=50):
        assert limit == 12
        return {
            "profile": "vowpal-wabbit-inspired-topic-scorer-promotion-risk-profile-v1",
            "candidate_profile_count": 1,
            "candidate_profiles": [{"scorer_version": "topic-link-rule-v2"}],
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.scorer_promotion_risk_profile",
        fake_profile,
    )

    response = client.get("/api/topic-review/scorer-promotion-risk-profile?limit=12")

    assert response.status_code == 200
    assert response.json() == {
        "profile": "vowpal-wabbit-inspired-topic-scorer-promotion-risk-profile-v1",
        "candidate_profile_count": 1,
        "candidate_profiles": [{"scorer_version": "topic-link-rule-v2"}],
    }


def test_topic_review_frontier_exploration_policy_profile_endpoint_returns_profile(monkeypatch) -> None:
    client = TestClient(app)

    def fake_profile(db, *, limit=50, target_exploration_rate=0.1):
        assert limit == 12
        assert target_exploration_rate == 0.2
        return {
            "profile": "open-bandit-vowpal-inspired-frontier-exploration-policy-profile-v1",
            "exploration_rate": 0.25,
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.frontier_exploration_policy_profile",
        fake_profile,
    )

    response = client.get("/api/topic-review/frontier-exploration-policy-profile?limit=12&target_exploration_rate=0.2")

    assert response.status_code == 200
    assert response.json() == {
        "profile": "open-bandit-vowpal-inspired-frontier-exploration-policy-profile-v1",
        "exploration_rate": 0.25,
    }


def test_topic_review_frontier_exploration_policy_profile_endpoint_rejects_invalid_inputs(monkeypatch) -> None:
    client = TestClient(app)

    def fake_profile(db, *, limit=50, target_exploration_rate=0.1):
        raise ValueError("target_exploration_rate must be > 0 and <= 1")

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.frontier_exploration_policy_profile",
        fake_profile,
    )

    response = client.get("/api/topic-review/frontier-exploration-policy-profile?target_exploration_rate=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "target_exploration_rate must be > 0 and <= 1"}


def test_topic_review_frontier_logged_bandit_feedback_capacity_plan_endpoint_returns_plan(monkeypatch) -> None:
    client = TestClient(app)

    def fake_plan(**kwargs):
        assert kwargs == {
            "expected_decision_count": 100_000_000_000,
            "logged_feedback_sample_rate": 0.1,
            "average_feedback_row_bytes": 256,
            "candidate_action_log_rate": 0.01,
            "average_candidate_actions_per_decision": 20,
            "average_candidate_action_row_bytes": 96,
            "average_reward_join_row_bytes": 128,
            "retained_policy_count": 4,
            "average_policy_eval_row_bytes": 64,
            "shard_count": 4096,
        }
        return {
            "profile": "open-bandit-vowpal-inspired-frontier-logged-bandit-feedback-capacity-plan-v1",
            "estimated_logged_feedback_row_count": 10_000_000_000,
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.frontier_logged_bandit_feedback_capacity_plan",
        fake_plan,
    )

    response = client.get(
        "/api/topic-review/frontier-logged-bandit-feedback-capacity-plan"
        "?expected_decision_count=100000000000"
        "&logged_feedback_sample_rate=0.1"
        "&average_feedback_row_bytes=256"
        "&candidate_action_log_rate=0.01"
        "&average_candidate_actions_per_decision=20"
        "&average_candidate_action_row_bytes=96"
        "&average_reward_join_row_bytes=128"
        "&retained_policy_count=4"
        "&average_policy_eval_row_bytes=64"
        "&shard_count=4096"
    )

    assert response.status_code == 200
    assert response.json() == {
        "profile": "open-bandit-vowpal-inspired-frontier-logged-bandit-feedback-capacity-plan-v1",
        "estimated_logged_feedback_row_count": 10_000_000_000,
    }


def test_topic_review_frontier_logged_bandit_feedback_capacity_plan_endpoint_rejects_invalid_inputs() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get(
        "/api/topic-review/frontier-logged-bandit-feedback-capacity-plan?logged_feedback_sample_rate=0"
    )

    assert response.status_code == 400
    assert response.json() == {"detail": "logged_feedback_sample_rate must be > 0 and <= 1"}


def test_topic_review_feature_log_capacity_plan_endpoint_returns_plan(monkeypatch) -> None:
    client = TestClient(app)

    def fake_plan(**kwargs):
        assert kwargs == {
            "expected_frontier_url_count": 1_000_000_000,
            "labeled_sample_rate": 0.02,
            "average_feature_log_bytes": 512,
            "retained_scorer_version_count": 8,
            "shard_count": 1024,
        }
        return {
            "profile": "vespa-river-inspired-topic-feature-log-capacity-plan-v1",
            "estimated_feature_row_count": 160_000_000,
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.topic_feature_log_capacity_plan",
        fake_plan,
    )

    response = client.get(
        "/api/topic-review/feature-log-capacity-plan"
        "?expected_frontier_url_count=1000000000"
        "&labeled_sample_rate=0.02"
        "&average_feature_log_bytes=512"
        "&retained_scorer_version_count=8"
        "&shard_count=1024"
    )

    assert response.status_code == 200
    assert response.json() == {
        "profile": "vespa-river-inspired-topic-feature-log-capacity-plan-v1",
        "estimated_feature_row_count": 160_000_000,
    }


def test_topic_review_feature_log_capacity_plan_endpoint_rejects_invalid_inputs() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/api/topic-review/feature-log-capacity-plan?labeled_sample_rate=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "labeled_sample_rate must be > 0 and <= 1"}


def test_topic_review_frontier_ltr_feature_store_profile_endpoint_returns_profile(monkeypatch) -> None:
    client = TestClient(app)

    def fake_profile(db, *, limit=500):
        assert limit == 25
        return {
            "profile": "solr-ltr-inspired-frontier-feature-store-profile-v1",
            "training_readiness": {"status": "ready_for_offline_training"},
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.frontier_ltr_feature_store_profile",
        fake_profile,
    )

    response = client.get("/api/topic-review/frontier-ltr-feature-store-profile?limit=25")

    assert response.status_code == 200
    assert response.json() == {
        "profile": "solr-ltr-inspired-frontier-feature-store-profile-v1",
        "training_readiness": {"status": "ready_for_offline_training"},
    }


def test_topic_review_frontier_ltr_feature_store_profile_endpoint_rejects_invalid_limit(monkeypatch) -> None:
    client = TestClient(app)

    def fake_profile(db, *, limit=500):
        raise ValueError("limit must be >= 1")

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.frontier_ltr_feature_store_profile",
        fake_profile,
    )

    response = client.get("/api/topic-review/frontier-ltr-feature-store-profile?limit=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "limit must be >= 1"}


def test_topic_review_frontier_ranking_feedback_readiness_profile_endpoint_returns_profile(monkeypatch) -> None:
    client = TestClient(app)

    def fake_profile(db, *, limit=500):
        assert limit == 25
        return {
            "profile": "metarank-inspired-frontier-ranking-feedback-readiness-profile-v1",
            "join_readiness": {"readiness_status": "ready_for_offline_feedback_join"},
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.frontier_ranking_feedback_readiness_profile",
        fake_profile,
    )

    response = client.get("/api/topic-review/frontier-ranking-feedback-readiness-profile?limit=25")

    assert response.status_code == 200
    assert response.json() == {
        "profile": "metarank-inspired-frontier-ranking-feedback-readiness-profile-v1",
        "join_readiness": {"readiness_status": "ready_for_offline_feedback_join"},
    }


def test_topic_review_frontier_ranking_feedback_readiness_profile_endpoint_rejects_invalid_limit(monkeypatch) -> None:
    client = TestClient(app)

    def fake_profile(db, *, limit=500):
        raise ValueError("limit must be >= 1")

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.frontier_ranking_feedback_readiness_profile",
        fake_profile,
    )

    response = client.get("/api/topic-review/frontier-ranking-feedback-readiness-profile?limit=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "limit must be >= 1"}


def test_topic_review_frontier_reward_join_profile_endpoint_returns_profile(monkeypatch) -> None:
    client = TestClient(app)

    def fake_profile(db, *, limit=500):
        assert limit == 25
        return {
            "profile": "feast-inspired-frontier-reward-join-profile-v1",
            "reward_join": {"join_status": "reward_join_preview_ready"},
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.frontier_reward_join_profile",
        fake_profile,
    )

    response = client.get("/api/topic-review/frontier-reward-join-profile?limit=25")

    assert response.status_code == 200
    assert response.json() == {
        "profile": "feast-inspired-frontier-reward-join-profile-v1",
        "reward_join": {"join_status": "reward_join_preview_ready"},
    }


def test_topic_review_frontier_reward_join_profile_endpoint_rejects_invalid_limit(monkeypatch) -> None:
    client = TestClient(app)

    def fake_profile(db, *, limit=500):
        raise ValueError("limit must be >= 1")

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.frontier_reward_join_profile",
        fake_profile,
    )

    response = client.get("/api/topic-review/frontier-reward-join-profile?limit=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "limit must be >= 1"}


def test_topic_review_frontier_candidate_action_profile_endpoint_returns_profile(monkeypatch) -> None:
    client = TestClient(app)

    def fake_profile(db, *, limit=500):
        assert limit == 25
        return {
            "profile": "open-bandit-metarank-inspired-frontier-candidate-action-profile-v1",
            "candidate_action_profile": {"profile_status": "candidate_action_profile_ready"},
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.frontier_candidate_action_profile",
        fake_profile,
    )

    response = client.get("/api/topic-review/frontier-candidate-action-profile?limit=25")

    assert response.status_code == 200
    assert response.json() == {
        "profile": "open-bandit-metarank-inspired-frontier-candidate-action-profile-v1",
        "candidate_action_profile": {"profile_status": "candidate_action_profile_ready"},
    }


def test_topic_review_frontier_candidate_action_profile_endpoint_rejects_invalid_limit(monkeypatch) -> None:
    client = TestClient(app)

    def fake_profile(db, *, limit=500):
        raise ValueError("limit must be >= 1")

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.frontier_candidate_action_profile",
        fake_profile,
    )

    response = client.get("/api/topic-review/frontier-candidate-action-profile?limit=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "limit must be >= 1"}


def test_topic_review_frontier_reward_training_export_readiness_profile_endpoint_returns_profile(monkeypatch) -> None:
    client = TestClient(app)

    def fake_profile(db, *, limit=500):
        assert limit == 25
        return {
            "profile": "feast-open-bandit-inspired-frontier-reward-training-export-readiness-profile-v1",
            "training_export_readiness": {"export_status": "training_export_profile_ready"},
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.frontier_reward_training_export_readiness_profile",
        fake_profile,
    )

    response = client.get("/api/topic-review/frontier-reward-training-export-readiness-profile?limit=25")

    assert response.status_code == 200
    assert response.json() == {
        "profile": "feast-open-bandit-inspired-frontier-reward-training-export-readiness-profile-v1",
        "training_export_readiness": {"export_status": "training_export_profile_ready"},
    }


def test_topic_review_frontier_reward_training_export_readiness_profile_endpoint_rejects_invalid_limit(
    monkeypatch,
) -> None:
    client = TestClient(app)

    def fake_profile(db, *, limit=500):
        raise ValueError("limit must be >= 1")

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.frontier_reward_training_export_readiness_profile",
        fake_profile,
    )

    response = client.get("/api/topic-review/frontier-reward-training-export-readiness-profile?limit=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "limit must be >= 1"}


def test_topic_review_frontier_reward_training_snapshot_manifest_plan_endpoint_returns_plan(monkeypatch) -> None:
    client = TestClient(app)

    def fake_plan(db, *, limit=500, export_shard_count=4096, checkpoint_interval_days=7):
        assert limit == 25
        assert export_shard_count == 128
        assert checkpoint_interval_days == 3
        return {
            "profile": "feast-delta-open-bandit-inspired-frontier-reward-training-snapshot-manifest-plan-v1",
            "snapshot_manifest_plan": {"manifest_status": "snapshot_manifest_plan_ready"},
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.frontier_reward_training_snapshot_manifest_plan",
        fake_plan,
    )

    response = client.get(
        "/api/topic-review/frontier-reward-training-snapshot-manifest-plan"
        "?limit=25&export_shard_count=128&checkpoint_interval_days=3"
    )

    assert response.status_code == 200
    assert response.json() == {
        "profile": "feast-delta-open-bandit-inspired-frontier-reward-training-snapshot-manifest-plan-v1",
        "snapshot_manifest_plan": {"manifest_status": "snapshot_manifest_plan_ready"},
    }


def test_topic_review_frontier_reward_training_snapshot_manifest_plan_endpoint_rejects_invalid_input(
    monkeypatch,
) -> None:
    client = TestClient(app)

    def fake_plan(db, *, limit=500, export_shard_count=4096, checkpoint_interval_days=7):
        raise ValueError("export_shard_count must be >= 1")

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.frontier_reward_training_snapshot_manifest_plan",
        fake_plan,
    )

    response = client.get("/api/topic-review/frontier-reward-training-snapshot-manifest-plan?export_shard_count=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "export_shard_count must be >= 1"}


def test_topic_review_scorer_feature_cache_plan_endpoint_returns_plan(monkeypatch) -> None:
    client = TestClient(app)

    def fake_plan(**kwargs):
        assert kwargs == {
            "expected_frontier_url_count": 1_000_000_000,
            "scored_url_fraction_per_day": 0.05,
            "average_feature_cache_row_bytes": 384,
            "cache_hit_rate": 0.85,
            "retained_scorer_version_count": 2,
            "shard_count": 4096,
        }
        return {
            "profile": "vespa-rocksdb-inspired-topic-scorer-feature-cache-plan-v1",
            "estimated_cache_miss_count_per_day": 7_500_000,
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.topic_scorer_feature_cache_plan",
        fake_plan,
    )

    response = client.get(
        "/api/topic-review/scorer-feature-cache-plan"
        "?expected_frontier_url_count=1000000000"
        "&scored_url_fraction_per_day=0.05"
        "&average_feature_cache_row_bytes=384"
        "&cache_hit_rate=0.85"
        "&retained_scorer_version_count=2"
        "&shard_count=4096"
    )

    assert response.status_code == 200
    assert response.json() == {
        "profile": "vespa-rocksdb-inspired-topic-scorer-feature-cache-plan-v1",
        "estimated_cache_miss_count_per_day": 7_500_000,
    }


def test_topic_review_scorer_feature_cache_plan_endpoint_rejects_invalid_inputs() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/api/topic-review/scorer-feature-cache-plan?scored_url_fraction_per_day=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "scored_url_fraction_per_day must be > 0 and <= 1"}


def test_topic_review_topic_embedding_capacity_plan_endpoint_returns_plan(monkeypatch) -> None:
    client = TestClient(app)

    def fake_plan(**kwargs):
        assert kwargs == {
            "expected_document_count": 1_000_000_000,
            "embedding_dimension": 384,
            "bytes_per_dimension": 2,
            "retained_embedding_versions": 2,
            "indexed_document_fraction": 0.2,
            "hnsw_index_overhead_ratio": 1.5,
            "shard_count": 4096,
        }
        return {
            "profile": "pgvector-inspired-topic-embedding-capacity-plan-v1",
            "estimated_total_gibibytes": 715.256,
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.topic_embedding_capacity_plan",
        fake_plan,
    )

    response = client.get(
        "/api/topic-review/topic-embedding-capacity-plan"
        "?expected_document_count=1000000000"
        "&embedding_dimension=384"
        "&bytes_per_dimension=2"
        "&retained_embedding_versions=2"
        "&indexed_document_fraction=0.2"
        "&hnsw_index_overhead_ratio=1.5"
        "&shard_count=4096"
    )

    assert response.status_code == 200
    assert response.json() == {
        "profile": "pgvector-inspired-topic-embedding-capacity-plan-v1",
        "estimated_total_gibibytes": 715.256,
    }


def test_topic_review_topic_embedding_capacity_plan_endpoint_rejects_invalid_inputs() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/api/topic-review/topic-embedding-capacity-plan?embedding_dimension=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "embedding_dimension must be >= 1"}


def test_topic_review_scorer_refresh_backlog_plan_endpoint_returns_plan(monkeypatch) -> None:
    client = TestClient(app)

    def fake_plan(**kwargs):
        assert kwargs == {
            "expected_frontier_url_count": 1_000_000_000,
            "stale_score_fraction": 0.2,
            "refresh_capacity_per_day": 25_000_000,
            "target_refresh_days": 7,
            "average_refresh_marker_bytes": 128,
            "shard_count": 4096,
        }
        return {
            "profile": "vespa-river-inspired-topic-scorer-refresh-backlog-plan-v1",
            "refresh_pressure": "over_target",
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.topic_scorer_refresh_backlog_plan",
        fake_plan,
    )

    response = client.get(
        "/api/topic-review/scorer-refresh-backlog-plan"
        "?expected_frontier_url_count=1000000000"
        "&stale_score_fraction=0.2"
        "&refresh_capacity_per_day=25000000"
        "&target_refresh_days=7"
        "&average_refresh_marker_bytes=128"
        "&shard_count=4096"
    )

    assert response.status_code == 200
    assert response.json() == {
        "profile": "vespa-river-inspired-topic-scorer-refresh-backlog-plan-v1",
        "refresh_pressure": "over_target",
    }


def test_topic_review_scorer_refresh_backlog_plan_endpoint_rejects_invalid_inputs() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/api/topic-review/scorer-refresh-backlog-plan?refresh_capacity_per_day=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "refresh_capacity_per_day must be >= 1"}


def test_topic_review_active_learning_sample_plan_endpoint_returns_plan(monkeypatch) -> None:
    client = TestClient(app)

    def fake_plan(**kwargs):
        assert kwargs == {
            "expected_frontier_url_count": 1_000_000_000,
            "uncertain_candidate_rate": 0.04,
            "novelty_candidate_rate": 0.01,
            "target_review_sample_rate": 0.1,
            "average_candidate_row_bytes": 192,
            "shard_count": 1024,
        }
        return {
            "profile": "river-vowpal-inspired-topic-active-learning-sample-plan-v1",
            "target_review_sample_count": 5_000_000,
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.topic_active_learning_sample_plan",
        fake_plan,
    )

    response = client.get(
        "/api/topic-review/active-learning-sample-plan"
        "?expected_frontier_url_count=1000000000"
        "&uncertain_candidate_rate=0.04"
        "&novelty_candidate_rate=0.01"
        "&target_review_sample_rate=0.1"
        "&average_candidate_row_bytes=192"
        "&shard_count=1024"
    )

    assert response.status_code == 200
    assert response.json() == {
        "profile": "river-vowpal-inspired-topic-active-learning-sample-plan-v1",
        "target_review_sample_count": 5_000_000,
    }


def test_topic_review_active_learning_sample_plan_endpoint_rejects_invalid_inputs() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/api/topic-review/active-learning-sample-plan?target_review_sample_rate=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "target_review_sample_rate must be > 0 and <= 1"}


def test_topic_review_active_learning_candidates_endpoint_returns_compact_candidates(monkeypatch) -> None:
    client = TestClient(app)
    expected = {
        "profile": "river-vowpal-inspired-topic-active-learning-candidate-selection-v1",
        "items": [{"url_id": 1, "sample_reason": "uncertain_topic_score"}],
    }

    def fake_candidates(db, **kwargs):
        assert kwargs == {"limit": 25, "candidate_pool_limit": 500}
        return expected

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.select_topic_active_learning_candidates",
        fake_candidates,
    )

    response = client.get("/api/topic-review/active-learning-candidates?limit=25&candidate_pool_limit=500")

    assert response.status_code == 200
    assert response.json() == expected


def test_topic_review_active_learning_candidates_endpoint_rejects_invalid_inputs(monkeypatch) -> None:
    client = TestClient(app, raise_server_exceptions=False)

    def fake_candidates(db, **kwargs):
        raise ValueError("limit must be >= 1")

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.select_topic_active_learning_candidates",
        fake_candidates,
    )

    response = client.get("/api/topic-review/active-learning-candidates?limit=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "limit must be >= 1"}


def test_topic_review_active_learning_retention_plan_endpoint_returns_plan(monkeypatch) -> None:
    client = TestClient(app)

    def fake_plan(**kwargs):
        assert kwargs == {
            "expected_candidate_count_per_day": 5_000_000,
            "hot_retention_days": 14,
            "cold_retention_days": 180,
            "average_candidate_row_bytes": 192,
            "review_completion_rate": 0.35,
            "shard_count": 1024,
        }
        return {
            "profile": "river-label-studio-inspired-topic-active-learning-retention-plan-v1",
            "estimated_hot_candidate_row_count": 70_000_000,
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.topic_active_learning_retention_plan",
        fake_plan,
    )

    response = client.get(
        "/api/topic-review/active-learning-retention-plan"
        "?expected_candidate_count_per_day=5000000"
        "&hot_retention_days=14"
        "&cold_retention_days=180"
        "&average_candidate_row_bytes=192"
        "&review_completion_rate=0.35"
        "&shard_count=1024"
    )

    assert response.status_code == 200
    assert response.json() == {
        "profile": "river-label-studio-inspired-topic-active-learning-retention-plan-v1",
        "estimated_hot_candidate_row_count": 70_000_000,
    }


def test_topic_review_active_learning_retention_plan_endpoint_rejects_invalid_inputs() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/api/topic-review/active-learning-retention-plan?hot_retention_days=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "hot_retention_days must be >= 1"}


def test_topic_review_active_learning_aging_pressure_plan_endpoint_returns_plan(monkeypatch) -> None:
    client = TestClient(app)

    def fake_plan(**kwargs):
        assert kwargs == {
            "expected_candidate_count_per_day": 5_000_000,
            "review_capacity_per_day": 1_500_000,
            "hot_retention_days": 14,
            "target_backlog_days": 7,
            "average_candidate_row_bytes": 192,
            "shard_count": 1024,
        }
        return {
            "profile": "river-label-studio-inspired-topic-active-learning-aging-pressure-plan-v1",
            "pressure_status": "over_capacity",
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.topic_active_learning_aging_pressure_plan",
        fake_plan,
    )

    response = client.get(
        "/api/topic-review/active-learning-aging-pressure-plan"
        "?expected_candidate_count_per_day=5000000"
        "&review_capacity_per_day=1500000"
        "&hot_retention_days=14"
        "&target_backlog_days=7"
        "&average_candidate_row_bytes=192"
        "&shard_count=1024"
    )

    assert response.status_code == 200
    assert response.json() == {
        "profile": "river-label-studio-inspired-topic-active-learning-aging-pressure-plan-v1",
        "pressure_status": "over_capacity",
    }


def test_topic_review_active_learning_aging_pressure_plan_endpoint_rejects_invalid_inputs() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/api/topic-review/active-learning-aging-pressure-plan?review_capacity_per_day=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "review_capacity_per_day must be >= 1"}


def test_topic_review_frontier_shard_capacity_plan_endpoint_returns_plan(monkeypatch) -> None:
    client = TestClient(app)

    def fake_plan(**kwargs):
        assert kwargs == {
            "expected_frontier_url_count": 1_000_000_000,
            "ready_queue_fraction": 0.05,
            "average_ready_row_bytes": 160,
            "shard_count": 4096,
            "worker_count": 512,
            "target_rows_per_worker": 100_000,
        }
        return {
            "profile": "ubicrawler-rendezvous-cassandra-inspired-frontier-shard-capacity-plan-v1",
            "estimated_ready_queue_row_count": 50_000_000,
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.frontier_shard_capacity_plan",
        fake_plan,
    )

    response = client.get(
        "/api/topic-review/frontier-shard-capacity-plan"
        "?expected_frontier_url_count=1000000000"
        "&ready_queue_fraction=0.05"
        "&average_ready_row_bytes=160"
        "&shard_count=4096"
        "&worker_count=512"
        "&target_rows_per_worker=100000"
    )

    assert response.status_code == 200
    assert response.json() == {
        "profile": "ubicrawler-rendezvous-cassandra-inspired-frontier-shard-capacity-plan-v1",
        "estimated_ready_queue_row_count": 50_000_000,
    }


def test_topic_review_frontier_shard_capacity_plan_endpoint_rejects_invalid_inputs() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/api/topic-review/frontier-shard-capacity-plan?ready_queue_fraction=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "ready_queue_fraction must be > 0 and <= 1"}


def test_topic_review_label_endpoint_returns_serialized_row(monkeypatch) -> None:
    client = TestClient(app)

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_review_service.record_page_label",
        lambda db, *, url_id, label, reviewer, evidence: SimpleNamespace(
            id=5,
            url_id=url_id,
            label=label,
        ),
    )

    response = client.post(
        "/api/topic-review/labels",
        json={"url_id": 11, "label": "strong", "reviewer": "alice"},
    )

    assert response.status_code == 200
    assert response.json() == {"id": 5, "url_id": 11, "label": "strong"}


def test_topic_review_label_endpoint_rejects_invalid_label() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post("/api/topic-review/labels", json={"url_id": 11, "label": "unknown"})

    assert response.status_code == 400
    assert response.json() == {"detail": "invalid label"}


def test_topic_review_label_endpoint_rejects_missing_url_id() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post("/api/topic-review/labels", json={"label": "strong"})

    assert response.status_code == 400
    assert response.json() == {"detail": "url_id must be an integer"}


def test_topic_review_term_candidates_endpoint_returns_items(monkeypatch) -> None:
    client = TestClient(app)

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_review_service.list_term_candidates",
        lambda db, limit=50: [{"term": "福沢祐巳", "score": 9}],
    )

    response = client.get("/api/topic-review/term-candidates")

    assert response.status_code == 200
    assert response.json() == {"items": [{"term": "福沢祐巳", "score": 9}]}


def test_topic_review_term_candidate_decision_endpoint_returns_updated_candidate(monkeypatch) -> None:
    client = TestClient(app)

    def fake_decision(db, *, candidate_id, status, reviewer):
        assert candidate_id == 9
        assert status == TopicTermApprovalStatus.APPROVED
        assert reviewer == "alice"
        return SimpleNamespace(id=9, term="福沢祐巳", status=status)

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_review_service.record_term_candidate_decision",
        fake_decision,
    )

    response = client.post(
        "/api/topic-review/term-candidates/9/decision",
        json={"status": "approved", "reviewer": "alice"},
    )

    assert response.status_code == 200
    assert response.json() == {"id": 9, "term": "福沢祐巳", "status": "approved"}


def test_topic_review_term_candidate_decision_rejects_invalid_status() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post("/api/topic-review/term-candidates/9/decision", json={"status": "maybe"})

    assert response.status_code == 400
    assert response.json() == {"detail": "invalid status"}


def test_topic_review_term_candidate_decision_returns_404_for_missing_candidate(monkeypatch) -> None:
    client = TestClient(app, raise_server_exceptions=False)

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_review_service.record_term_candidate_decision",
        lambda db, *, candidate_id, status, reviewer: None,
    )

    response = client.post("/api/topic-review/term-candidates/9/decision", json={"status": "rejected"})

    assert response.status_code == 404
    assert response.json() == {"detail": "term candidate not found"}


def test_topic_review_term_candidate_mine_endpoint_returns_mined_candidates(monkeypatch) -> None:
    client = TestClient(app)

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_review_service.mine_term_candidates",
        lambda db, limit=50: [{"id": 9, "term": "福沢祐巳", "status": "pending", "limit": limit}],
    )

    response = client.post("/api/topic-review/term-candidates/mine", json={"limit": 10})

    assert response.status_code == 200
    assert response.json() == {"items": [{"id": 9, "term": "福沢祐巳", "status": "pending", "limit": 10}]}


def test_topic_review_term_candidate_mine_rejects_invalid_limit() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post("/api/topic-review/term-candidates/mine", json={"limit": "abc"})

    assert response.status_code == 400
    assert response.json() == {"detail": "limit must be an integer"}


def test_topic_review_training_examples_export_endpoint_returns_items(monkeypatch) -> None:
    client = TestClient(app)

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_review_service.export_training_examples",
        lambda db, limit=100: [{"url_id": 11, "label": TopicPageLabel.STRONG.value, "limit": limit}],
    )

    response = client.post("/api/topic-review/training-examples/export", json={"limit": 25})

    assert response.status_code == 200
    assert response.json() == {"items": [{"url_id": 11, "label": "strong", "limit": 25}]}


def test_topic_review_training_examples_export_rejects_invalid_limit() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post("/api/topic-review/training-examples/export", json={"limit": "abc"})

    assert response.status_code == 400
    assert response.json() == {"detail": "limit must be an integer"}


def test_topic_review_training_examples_snapshot_endpoint_returns_versioned_report(monkeypatch) -> None:
    client = TestClient(app)

    def fake_snapshot(db, *, limit=100, scorer_version=None):
        return {
            "scorer_version": scorer_version,
            "evaluation_report": {"example_count": 2, "limit": limit},
            "examples": [{"url_id": 11, "label": "strong"}],
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_review_service.create_training_dataset_snapshot",
        fake_snapshot,
    )

    response = client.post(
        "/api/topic-review/training-examples/snapshot",
        json={"limit": 25, "scorer_version": "topic-link-rule-v2"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "scorer_version": "topic-link-rule-v2",
        "evaluation_report": {"example_count": 2, "limit": 25},
        "examples": [{"url_id": 11, "label": "strong"}],
    }


def test_topic_review_training_examples_snapshot_rejects_invalid_limit() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post("/api/topic-review/training-examples/snapshot", json={"limit": "abc"})

    assert response.status_code == 400
    assert response.json() == {"detail": "limit must be an integer"}


def test_topic_review_learning_runs_create_delegates_to_topic_learning_service(monkeypatch) -> None:
    client = TestClient(app)

    def fake_create(db, *, limit, auto_activate, base_scorer_version):
        assert limit == 25
        assert auto_activate is False
        assert base_scorer_version == "topic-link-rule-v1"
        return {
            "id": 7,
            "status": "rejected",
            "base_scorer_version": base_scorer_version,
            "auto_activation_decision": {"activated": False},
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.create_learning_run",
        fake_create,
    )

    response = client.post(
        "/api/topic-review/learning-runs",
        json={"limit": 25, "auto_activate": False, "base_scorer_version": "topic-link-rule-v1"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "id": 7,
        "status": "rejected",
        "base_scorer_version": "topic-link-rule-v1",
        "auto_activation_decision": {"activated": False},
    }


def test_topic_review_learning_runs_create_rejects_string_auto_activate() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post("/api/topic-review/learning-runs", json={"auto_activate": "false"})

    assert response.status_code == 400
    assert response.json() == {"detail": "auto_activate must be a boolean"}


def test_topic_review_scorer_versions_endpoint_returns_items_from_topic_learning_service(monkeypatch) -> None:
    client = TestClient(app)

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.list_scorer_versions",
        lambda db, limit=50: [{"id": 3, "version": "topic-link-rule-v2", "status": "active", "limit": limit}],
    )

    response = client.get("/api/topic-review/scorer-versions")

    assert response.status_code == 200
    assert response.json() == {"items": [{"id": 3, "version": "topic-link-rule-v2", "status": "active", "limit": 50}]}


def test_topic_review_scorer_deployment_profile_endpoint_returns_profile(monkeypatch) -> None:
    client = TestClient(app)

    def fake_profile(db, *, limit):
        assert limit == 12
        return {
            "profile": "mlflow-vespa-inspired-topic-scorer-deployment-profile-v1",
            "active_scorer_version": "topic-link-rule-v2",
            "deployment_profile_count": 1,
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.scorer_deployment_profile",
        fake_profile,
    )

    response = client.get("/api/topic-review/scorer-deployment-profile?limit=12")

    assert response.status_code == 200
    assert response.json() == {
        "profile": "mlflow-vespa-inspired-topic-scorer-deployment-profile-v1",
        "active_scorer_version": "topic-link-rule-v2",
        "deployment_profile_count": 1,
    }


def test_topic_review_scorer_maintenance_profile_delegates_to_topic_learning_service(monkeypatch) -> None:
    client = TestClient(app)

    def fake_profile(db, *, limit):
        assert limit == 25
        return {
            "profile": "evidently-river-inspired-topic-scorer-maintenance-profile-v1",
            "active_scorer_version": "topic-link-rule-v1",
            "recommended_action": {"action": "none"},
        }

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.topic_scorer_maintenance_profile",
        fake_profile,
    )

    response = client.get("/api/topic-review/scorer-maintenance-profile?limit=25")

    assert response.status_code == 200
    assert response.json() == {
        "profile": "evidently-river-inspired-topic-scorer-maintenance-profile-v1",
        "active_scorer_version": "topic-link-rule-v1",
        "recommended_action": {"action": "none"},
    }


def test_topic_review_scorer_version_activate_delegates_to_topic_learning_service(monkeypatch) -> None:
    client = TestClient(app)

    def fake_activate(db, *, scorer_version_id, reviewer):
        assert scorer_version_id == 5
        assert reviewer == "alice"
        return {"id": 5, "version": "topic-link-rule-v2", "status": "active"}

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.activate_scorer_version",
        fake_activate,
    )

    response = client.post("/api/topic-review/scorer-versions/5/activate", json={"reviewer": "alice"})

    assert response.status_code == 200
    assert response.json() == {"id": 5, "version": "topic-link-rule-v2", "status": "active"}


def test_topic_review_scorer_version_activate_returns_404_for_missing_version(monkeypatch) -> None:
    client = TestClient(app, raise_server_exceptions=False)

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.activate_scorer_version",
        lambda db, *, scorer_version_id, reviewer: None,
    )

    response = client.post("/api/topic-review/scorer-versions/5/activate", json={"reviewer": "alice"})

    assert response.status_code == 404
    assert response.json() == {"detail": "scorer version not found"}


def test_topic_review_branch_yield_metrics_endpoint_returns_items_from_topic_learning_service(monkeypatch) -> None:
    client = TestClient(app)

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.list_branch_yield_metrics",
        lambda db, limit=50: [{"id": 4, "scope_type": "host", "yield_score": 80, "limit": limit}],
    )

    response = client.get("/api/topic-review/branch-yield-metrics")

    assert response.status_code == 200
    assert response.json() == {"items": [{"id": 4, "scope_type": "host", "yield_score": 80, "limit": 50}]}


def test_topic_review_topic_link_arc_stream_endpoint_delegates_to_graph_helper(monkeypatch) -> None:
    client = TestClient(app)

    def fake_arc_stream(db, *, limit, after_source_url_id, after_target_url_id):
        assert limit == 2500
        assert after_source_url_id == 10
        assert after_target_url_id == 20
        return {
            "profile": "webgraph-inspired-topic-link-arc-stream-v1",
            "source": "topic_link_edges",
            "ordering": "source_url_id,target_url_id",
            "limit": 2500,
            "truncated": False,
            "next_cursor": None,
            "arcs": [{"source_url_id": 10, "target_url_id": 21, "observation_count": 3}],
        }

    monkeypatch.setattr("webarchiver.api.routes_topic_review.build_topic_link_arc_stream", fake_arc_stream)

    response = client.get(
        "/api/topic-review/topic-link-arc-stream"
        "?limit=2500&after_source_url_id=10&after_target_url_id=20"
    )

    assert response.status_code == 200
    assert response.json() == {
        "profile": "webgraph-inspired-topic-link-arc-stream-v1",
        "source": "topic_link_edges",
        "ordering": "source_url_id,target_url_id",
        "limit": 2500,
        "truncated": False,
        "next_cursor": None,
        "arcs": [{"source_url_id": 10, "target_url_id": 21, "observation_count": 3}],
    }
    assert "https://" not in response.text


def test_topic_review_topic_graph_feature_snapshot_endpoint_delegates_to_graph_helper(monkeypatch) -> None:
    client = TestClient(app)

    def fake_snapshot(db, *, limit):
        assert limit == 250
        return {
            "profile": "graphx-inspired-topic-link-graph-feature-snapshot-v1",
            "edge_count": 2,
        }

    monkeypatch.setattr("webarchiver.api.routes_topic_review.build_topic_graph_feature_snapshot", fake_snapshot)

    response = client.get("/api/topic-review/topic-graph-feature-snapshot?limit=250")

    assert response.status_code == 200
    assert response.json() == {
        "profile": "graphx-inspired-topic-link-graph-feature-snapshot-v1",
        "edge_count": 2,
    }


def test_topic_review_topic_graph_host_domain_feature_profile_endpoint_delegates_to_graph_helper(monkeypatch) -> None:
    client = TestClient(app)

    def fake_profile(db, *, limit):
        assert limit == 250
        return {
            "profile": "commoncrawl-inspired-topic-link-host-domain-feature-profile-v1",
            "host_vertex_count": 2,
        }

    monkeypatch.setattr("webarchiver.api.routes_topic_review.build_topic_graph_host_domain_feature_profile", fake_profile)

    response = client.get("/api/topic-review/topic-graph-host-domain-feature-profile?limit=250")

    assert response.status_code == 200
    assert response.json() == {
        "profile": "commoncrawl-inspired-topic-link-host-domain-feature-profile-v1",
        "host_vertex_count": 2,
    }


def test_topic_review_topic_link_arc_stream_rejects_partial_cursor() -> None:
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/api/topic-review/topic-link-arc-stream?after_source_url_id=10")

    assert response.status_code == 400
    assert response.json() == {"detail": "after_source_url_id and after_target_url_id must be provided together"}


def test_topic_review_topic_link_graph_compression_capacity_plan_returns_capacity_descriptor(monkeypatch) -> None:
    client = TestClient(app)

    captured: dict[str, object] = {}

    def fake_plan(**kwargs):
        captured.update(kwargs)
        return {"profile": "webgraph-inspired-topic-link-graph-compression-capacity-plan-v1"}

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_link_graph_compression_capacity_plan",
        fake_plan,
    )

    response = client.get(
        "/api/topic-review/topic-link-graph-compression-capacity-plan"
        "?expected_url_id_count=1000000&expected_arc_count=100000000"
        "&naive_row_bytes=64&varint_arc_bytes=6&webgraph_arc_bits=4"
        "&vertex_index_row_bytes=16&shard_count=32"
    )

    assert response.status_code == 200
    assert response.json() == {
        "profile": "webgraph-inspired-topic-link-graph-compression-capacity-plan-v1"
    }
    assert captured == {
        "expected_url_id_count": 1_000_000,
        "expected_arc_count": 100_000_000,
        "naive_row_bytes": 64,
        "varint_arc_bytes": 6,
        "webgraph_arc_bits": 4,
        "vertex_index_row_bytes": 16,
        "shard_count": 32,
    }


def test_topic_review_topic_link_graph_compression_capacity_plan_rejects_invalid_inputs(monkeypatch) -> None:
    client = TestClient(app, raise_server_exceptions=False)

    def fake_plan(**kwargs):
        raise ValueError("expected_arc_count must be >= expected_url_id_count")

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_link_graph_compression_capacity_plan",
        fake_plan,
    )

    response = client.get(
        "/api/topic-review/topic-link-graph-compression-capacity-plan"
        "?expected_url_id_count=200000000&expected_arc_count=100000000"
    )

    assert response.status_code == 400
    assert response.json() == {
        "detail": "expected_arc_count must be >= expected_url_id_count"
    }


def test_topic_review_branch_yield_metrics_recompute_delegates_to_topic_learning_service(monkeypatch) -> None:
    client = TestClient(app)

    def fake_recompute(db, *, scorer_version):
        assert scorer_version == "topic-link-rule-v1"
        return {"metric_count": 3, "scorer_version": scorer_version}

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.recompute_branch_yield_metrics",
        fake_recompute,
    )

    response = client.post(
        "/api/topic-review/branch-yield-metrics/recompute",
        json={"scorer_version": "topic-link-rule-v1"},
    )

    assert response.status_code == 200
    assert response.json() == {"metric_count": 3, "scorer_version": "topic-link-rule-v1"}
