from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from webarchiver.api import routes_frontier
from webarchiver.api.routes_frontier import acquire_frontier_worker_lease, create_crawl_job, diagnose_frontier, execute_frontier_attempt_hot_row_deletes, export_frontier_attempt_cold_export_artifact, export_frontier_attempt_full_fidelity_cold_export_artifact, finish_crawl_job, frontier_adaptive_refetch_status_profile, frontier_attempt_cold_export_artifact_fixity_profile, frontier_attempt_cold_restore_verification_profile, frontier_attempt_decision_evidence, frontier_attempt_full_fidelity_cold_restore_verification_profile, frontier_attempt_hot_row_delete_candidate_profile, frontier_attempts, frontier_cardinality_observation_profile, frontier_checkpoint_recovery_readiness_profile, frontier_crawl_trap_pressure_profile, frontier_generate_readiness_profile, frontier_host_budgets, frontier_host_pacing_profile, frontier_jobs, frontier_learning_events, frontier_page, frontier_ready_queue_claim, frontier_ready_queue_claim_marker_health_profile, frontier_ready_queue_claim_markers, frontier_ready_queue_claim_next, frontier_ready_queue_claim_pressure_profile, frontier_ready_queue_claim_preview, frontier_ready_queue_lag_alert_profile, frontier_ready_queue_lag_profile, frontier_ready_queue_lag_prometheus_alert_rules, frontier_ready_queue_lag_prometheus_metrics, frontier_ready_queue_lag_runbook_profile, frontier_ready_queue_lag_webhook_payload_profile, frontier_ready_queue_reconcile, frontier_ready_queue_run_next, frontier_ready_queue_sync, frontier_ready_queue_worker_commit_profile, frontier_scope_profile, frontier_topic_calibration_drift_profile, frontier_url_seen_filter_key, frontier_url_seen_observation_profile, frontier_worker_lease_liveness_alert_profile, frontier_worker_lease_liveness_profile, frontier_worker_lease_liveness_prometheus_alert_rules, frontier_worker_lease_liveness_prometheus_metrics, frontier_worker_lease_liveness_runbook_profile, frontier_worker_lease_liveness_webhook_payload_profile, frontier_worker_tick, list_frontier, pause_crawl_job, record_frontier_attempt_cold_export_artifact_fixity, record_frontier_attempt_cold_export_manifest, record_frontier_attempt_hot_row_delete_candidates, renew_frontier_ready_queue_claim_marker, renew_frontier_worker_lease, restore_frontier_attempts_from_full_fidelity_cold_export, resume_crawl_job, retire_frontier, retry_frontier, revisit_frontier, run_next_frontier, suppress_frontier, update_host_budget_policy
from webarchiver.application.frontier import FrontierRunner
from webarchiver.db.models import FrontierAttempt, FrontierReadyQueue, TopicFrontierState, Url
from webarchiver.scheduler.url_identity import (
    frontier_citus_distribution_plan,
    frontier_checkpoint_recovery_plan,
    frontier_host_politeness_token_bucket_plan,
    frontier_host_priority_bucket_plan,
    frontier_opic_cash_capacity_plan,
    frontier_ready_bucket_scan_plan,
    frontier_refetch_due_window_plan,
    frontier_ready_row_key,
    frontier_state_log_compaction_plan,
    frontier_tiered_seen_filter_plan,
    frontier_topic_velocity_recrawl_plan,
    frontier_exploration_bandit_plan,
    frontier_system_storage_envelope_summary,
)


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


_EMPTY_FRONTIER_STATE_FIELDS = {
    "retry_after": None,
    "revisit_after": None,
    "last_selected_at": None,
    "selected_count": 0,
    "success_count": 0,
    "failure_count": 0,
}


def _projected_item(
    *,
    frontier_id: int,
    url: str,
    status: str,
    priority: int,
    reason_tags: tuple[str, ...],
    should_render: bool,
    attempt_count: int,
    next_eligible_at: datetime | None = None,
    eligible_by_domain: bool = True,
    suppression_hint: str | None = None,
    topic_hit_score: int = 0,
    topic_uncertainty_score: int = 100,
    topic_breakdown: dict[str, int] | None = None,
    frontier_state=None,
):
    return SimpleNamespace(
        frontier_id=frontier_id,
        url=SimpleNamespace(
            id=frontier_id,
            original_url=url,
            last_capture_id=None,
            last_http_status=None,
            last_error_kind=None,
            consecutive_failures=attempt_count,
            last_attempted_at=None,
            last_success_at=None,
        ),
        full_domain=SimpleNamespace(id=6, subdomain="www"),
        apex_domain=SimpleNamespace(
            apex_hostname="example.com",
            success_count=2,
            failure_count=1,
            crawl_count=3,
            cooldown_until=next_eligible_at,
        ),
        hints=SimpleNamespace(
            priority_hint=priority,
            should_render_hint=should_render,
            reason_tags=reason_tags,
            suppression_hint=suppression_hint,
        ),
        status=status,
        eligible_by_domain=eligible_by_domain,
        next_eligible_at=next_eligible_at,
        attempt_count=attempt_count,
        topic_hit_score=topic_hit_score,
        topic_uncertainty_score=topic_uncertainty_score,
        topic_breakdown=topic_breakdown,
        frontier_state=frontier_state,
    )


def test_list_frontier_returns_runtime_projection_items_without_durable_frontier() -> None:
    db = MagicMock()
    projected = _projected_item(
        frontier_id=3,
        url="https://example.com/article",
        status="queued",
        priority=50,
        reason_tags=("content", "new-candidate"),
        should_render=False,
        attempt_count=0,
        topic_hit_score=71,
        topic_uncertainty_score=22,
        topic_breakdown={"anchor_match": 40},
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.project_frontier",
        return_value=[projected],
    ) as mock_project:
        result = list_frontier(db=db)

    assert result == {
        "items": [
            {
                "id": 3,
                "url_id": 3,
                "status": "queued",
                "depth": 0,
                "suggested_priority": 50,
                "reason": "content,new-candidate",
                "should_render": False,
                "suppression_hint": None,
                "next_eligible_at": None,
                "attempt_count": 0,
                "topic_hit_score": 71,
                "topic_uncertainty_score": 22,
                "topic_breakdown": {"anchor_match": 40},
                **_EMPTY_FRONTIER_STATE_FIELDS,
            }
        ]
    }
    mock_project.assert_called_once_with(db, limit=500, include_suppressed=False)


def test_frontier_page_returns_keyset_projection_payload() -> None:
    db = MagicMock()
    expected = {
        "profile": "frontera-inspired-keyset-frontier-page-v1",
        "source": "runtime_frontier_projection",
        "ordering": "url_id_keyset",
        "after_url_id": 20,
        "limit": 2,
        "include_suppressed": True,
        "partition_count": 64,
        "include_locality_key": True,
        "include_ready_key": True,
        "ready_bucket_seconds": 300,
        "worker_assignment": {
            "profile": "ubicrawler-inspired-frontier-worker-assignment-page-v1",
            "worker_count": 2,
            "ring_version": "workers-2026-05-19",
        },
        "truncated": True,
        "has_more": True,
        "next_cursor": 24,
        "items": [
            {
                "frontier_id": 22,
                "url_id": 22,
                "url": "https://example.com/a",
                "status": "queued",
                "suggested_priority": 45,
                "frontier_partition": {"partition_id": 7, "partition_count": 64},
                "frontier_worker_assignment": {
                    "profile": "ubicrawler-inspired-frontier-worker-assignment-v1",
                    "assigned_worker_id": "worker-a",
                },
                "frontier_ready_row_key": {
                    "profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1",
                    "storage_model": "compact_hot_queue_ready_row",
                },
                "frontier_locality_key": {
                    "profile": "mercator-inspired-host-locality-url-key-v1",
                    "host_hash_prefix": "a379a6f6eeafb9a5",
                },
            },
            {
                "frontier_id": 24,
                "url_id": 24,
                "url": "https://example.com/b",
                "status": "suppressed",
                "suggested_priority": 5,
            },
        ],
        "limitations": ["url_id_order_not_priority_order", "bounded_page_only", "not_live_selection_order"],
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.project_frontier_page",
        return_value=expected,
    ) as mock_page:
        result = frontier_page(
            after_url_id=20,
            limit=2,
            include_suppressed=True,
            partition_count=64,
            include_locality_key=True,
            include_ready_key=True,
            ready_bucket_seconds=300,
            worker_ids="worker-a,worker-b",
            ring_version="workers-2026-05-19",
            replica_count=3,
            db=db,
        )

    assert result == expected
    mock_page.assert_called_once_with(
        db,
        after_url_id=20,
        limit=2,
        include_suppressed=True,
        partition_count=64,
        include_locality_key=True,
        include_ready_key=True,
        ready_bucket_seconds=300,
        worker_ids=["worker-a", "worker-b"],
        ring_version="workers-2026-05-19",
        replica_count=3,
    )


def test_frontier_ready_row_key_compacts_ready_queue_identity_without_raw_url() -> None:
    ready_at = datetime(2026, 5, 20, 12, 4, 59, tzinfo=UTC)

    result = frontier_ready_row_key(
        "HTTPS://Example.COM/a/?utm_source=x&b=2",
        url_id=123,
        frontier_state_id=456,
        next_eligible_at=ready_at,
        priority=80,
        status="queued",
        eligible_by_domain=True,
        suppression_hint=None,
        should_render=True,
        partition_count=1024,
        ready_bucket_seconds=300,
    )

    assert result == {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1",
        "source": "scheduler.url_identity.frontier_ready_row_key",
        "storage_model": "compact_hot_queue_ready_row",
        "canonicalization_source": "scheduler.url_identity.canonical_frontier_key",
        "partition_key": {"shard_id": 421, "ready_bucket": 1_779_278_400},
        "clustering_key": {"next_eligible_at_ms": 1_779_278_699_000, "priority_desc": -80, "url_id": 123},
        "value_shape": {
            "frontier_state_id": 456,
            "url_digest64": "39bd791a2952a315",
            "host_hash64": "a379a6f6eeafb9a5",
            "score_pack32": 80,
            "flags16": 13,
        },
        "ready_at_source": "next_eligible_at",
        "raw_url_persisted": False,
        "limitations": [
            "diagnostic_key_only",
            "not_new_durable_queue",
            "not_runtime_storage_engine",
            "not_worker_lease",
            "not_raw_url_store",
        ],
    }


def test_frontier_ready_queue_sync_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-sync-v1",
        "synced_count": 2,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.sync_frontier_ready_queue",
        return_value=expected,
    ) as mock_sync:
        result = frontier_ready_queue_sync(
            limit=200,
            partition_count=128,
            ready_bucket_seconds=300,
            db=db,
        )

    assert result == expected
    mock_sync.assert_called_once_with(
        db,
        limit=200,
        partition_count=128,
        ready_bucket_seconds=300,
    )


def test_frontier_ready_queue_claim_preview_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-preview-v1",
        "ready_row_count": 1,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_claim_preview",
        return_value=expected,
    ) as mock_preview:
        result = frontier_ready_queue_claim_preview(limit=25, shard_id=7, db=db)

    assert result == expected
    mock_preview.assert_called_once_with(db, limit=25, shard_id=7)


def test_frontier_ready_queue_lag_profile_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-profile-v1",
        "ready_row_sample_count": 2,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_lag_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_ready_queue_lag_profile(limit=25, shard_id=7, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25, shard_id=7)


def test_frontier_ready_queue_lag_alert_profile_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-alert-profile-v1",
        "alert_status": "warning",
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_lag_alert_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_ready_queue_lag_alert_profile(
            limit=25,
            shard_id=7,
            ready_row_sample_count_warning_threshold=2,
            ready_row_sample_count_critical_threshold=10,
            oldest_ready_lag_warning_seconds=120,
            oldest_ready_lag_critical_seconds=600,
            ready_row_sample_truncated_warning_threshold=1,
            ready_row_sample_truncated_critical_threshold=1,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        shard_id=7,
        ready_row_sample_count_warning_threshold=2,
        ready_row_sample_count_critical_threshold=10,
        oldest_ready_lag_warning_seconds=120,
        oldest_ready_lag_critical_seconds=600,
        ready_row_sample_truncated_warning_threshold=1,
        ready_row_sample_truncated_critical_threshold=1,
    )


def test_frontier_ready_queue_lag_alert_profile_route_maps_value_error_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_lag_alert_profile",
        side_effect=ValueError("bad threshold"),
    ):
        try:
            frontier_ready_queue_lag_alert_profile(db=db)
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "bad threshold"
        else:  # pragma: no cover - defensive assertion clarity
            raise AssertionError("expected HTTPException")


def test_frontier_ready_queue_lag_runbook_profile_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-runbook-profile-v1",
        "runbook_status": "critical",
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_lag_runbook_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_ready_queue_lag_runbook_profile(
            limit=25,
            shard_id=7,
            ready_row_sample_count_warning_threshold=2,
            ready_row_sample_count_critical_threshold=10,
            oldest_ready_lag_warning_seconds=120,
            oldest_ready_lag_critical_seconds=600,
            ready_row_sample_truncated_warning_threshold=1,
            ready_row_sample_truncated_critical_threshold=1,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        shard_id=7,
        ready_row_sample_count_warning_threshold=2,
        ready_row_sample_count_critical_threshold=10,
        oldest_ready_lag_warning_seconds=120,
        oldest_ready_lag_critical_seconds=600,
        ready_row_sample_truncated_warning_threshold=1,
        ready_row_sample_truncated_critical_threshold=1,
    )


def test_frontier_ready_queue_lag_runbook_profile_route_maps_value_error_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_lag_runbook_profile",
        side_effect=ValueError("bad threshold"),
    ):
        try:
            frontier_ready_queue_lag_runbook_profile(db=db)
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "bad threshold"
        else:  # pragma: no cover - defensive assertion clarity
            raise AssertionError("expected HTTPException")


def test_frontier_ready_queue_lag_prometheus_metrics_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-prometheus-metrics-v1",
        "content_type": "text/plain; version=0.0.4",
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_lag_prometheus_metrics",
        return_value=expected,
    ) as mock_metrics:
        result = frontier_ready_queue_lag_prometheus_metrics(
            limit=25,
            shard_id=7,
            ready_row_sample_count_warning_threshold=2,
            ready_row_sample_count_critical_threshold=10,
            oldest_ready_lag_warning_seconds=120,
            oldest_ready_lag_critical_seconds=600,
            ready_row_sample_truncated_warning_threshold=1,
            ready_row_sample_truncated_critical_threshold=1,
            db=db,
        )

    assert result == expected
    mock_metrics.assert_called_once_with(
        db,
        limit=25,
        shard_id=7,
        ready_row_sample_count_warning_threshold=2,
        ready_row_sample_count_critical_threshold=10,
        oldest_ready_lag_warning_seconds=120,
        oldest_ready_lag_critical_seconds=600,
        ready_row_sample_truncated_warning_threshold=1,
        ready_row_sample_truncated_critical_threshold=1,
    )


def test_frontier_ready_queue_lag_prometheus_metrics_route_maps_value_error_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_lag_prometheus_metrics",
        side_effect=ValueError("bad threshold"),
    ):
        try:
            frontier_ready_queue_lag_prometheus_metrics(db=db)
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "bad threshold"
        else:  # pragma: no cover - defensive assertion clarity
            raise AssertionError("expected HTTPException")


def test_frontier_ready_queue_lag_prometheus_alert_rules_route_delegates() -> None:
    expected = {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-prometheus-alert-rules-v1",
        "text": "groups: []\n",
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_lag_prometheus_alert_rules",
        return_value=expected,
    ) as mock_rules:
        result = frontier_ready_queue_lag_prometheus_alert_rules()

    mock_rules.assert_called_once_with()
    assert result is expected


def test_frontier_ready_queue_lag_webhook_payload_profile_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-webhook-payload-profile-v1",
        "delivery_recommended": True,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_lag_webhook_payload_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_ready_queue_lag_webhook_payload_profile(
            limit=25,
            shard_id=7,
            min_status="critical",
            ready_row_sample_count_warning_threshold=2,
            ready_row_sample_count_critical_threshold=10,
            oldest_ready_lag_warning_seconds=120,
            oldest_ready_lag_critical_seconds=600,
            ready_row_sample_truncated_warning_threshold=1,
            ready_row_sample_truncated_critical_threshold=1,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        shard_id=7,
        min_status="critical",
        ready_row_sample_count_warning_threshold=2,
        ready_row_sample_count_critical_threshold=10,
        oldest_ready_lag_warning_seconds=120,
        oldest_ready_lag_critical_seconds=600,
        ready_row_sample_truncated_warning_threshold=1,
        ready_row_sample_truncated_critical_threshold=1,
    )


def test_frontier_ready_queue_lag_webhook_payload_profile_route_maps_value_error_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_lag_webhook_payload_profile",
        side_effect=ValueError("min_status must be warning or critical"),
    ):
        try:
            frontier_ready_queue_lag_webhook_payload_profile(min_status="ok", db=db)
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "min_status must be warning or critical"
        else:  # pragma: no cover - defensive assertion clarity
            raise AssertionError("expected HTTPException")


def test_frontier_ready_queue_claim_pressure_profile_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "solid-queue-pgmq-inspired-frontier-ready-queue-claim-pressure-profile-v1",
        "sampled_count": 2,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_claim_pressure_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_ready_queue_claim_pressure_profile(
            limit=25,
            shard_id=7,
            worker_id=" worker-a ",
            worker_lease_generation=4,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        shard_id=7,
        worker_id="worker-a",
        worker_lease_generation=4,
    )


def test_frontier_ready_queue_worker_commit_profile_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "sidekiq-temporal-inspired-frontier-worker-commit-profile-v1",
        "claimed_ready_row_sample_count": 2,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_worker_commit_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_ready_queue_worker_commit_profile(
            limit=25,
            attempt_limit=30,
            shard_id=7,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25, attempt_limit=30, shard_id=7)


def test_frontier_ready_queue_worker_commit_profile_route_returns_validation_errors() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_worker_commit_profile",
        side_effect=ValueError("limit must be >= 1"),
    ):
        try:
            frontier_ready_queue_worker_commit_profile(limit=0, attempt_limit=30, shard_id=7, db=db)
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "limit must be >= 1"
        else:
            raise AssertionError("expected HTTPException")


def test_frontier_checkpoint_recovery_readiness_profile_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "flink-delta-inspired-frontier-checkpoint-recovery-readiness-profile-v1",
        "checkpoint_state_sample_count": 2,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_checkpoint_recovery_readiness_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_checkpoint_recovery_readiness_profile(
            limit=25,
            attempt_limit=30,
            shard_id=7,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25, attempt_limit=30, shard_id=7)


def test_frontier_checkpoint_recovery_readiness_profile_route_returns_validation_errors() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_checkpoint_recovery_readiness_profile",
        side_effect=ValueError("limit must be >= 1"),
    ):
        try:
            frontier_checkpoint_recovery_readiness_profile(limit=0, attempt_limit=30, shard_id=7, db=db)
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "limit must be >= 1"
        else:
            raise AssertionError("expected HTTPException")


def test_frontier_ready_queue_reconcile_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "kafka-inspired-frontier-ready-queue-reconciliation-v1",
        "mutated_row_count": 2,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.reconcile_frontier_ready_queue",
        return_value=expected,
    ) as mock_reconcile:
        result = frontier_ready_queue_reconcile(limit=25, shard_id=7, db=db)

    assert result == expected
    mock_reconcile.assert_called_once_with(db, limit=25, shard_id=7)


def test_frontier_ready_queue_claim_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-v1",
        "status": "claimed",
        "ready_queue_id": 5,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.claim_frontier_ready_queue_item",
        return_value=expected,
    ) as mock_claim:
        result = frontier_ready_queue_claim(
            ready_queue_id=5,
            payload={
                "crawl_job_id": 30,
                "worker_id": "worker-a",
                "worker_lease_generation": 4,
            },
            db=db,
        )

    assert result == expected
    mock_claim.assert_called_once_with(
        db,
        ready_queue_id=5,
        crawl_job_id=30,
        worker_id="worker-a",
        worker_lease_generation=4,
    )


def test_frontier_ready_queue_claim_next_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-claim-next-v1",
        "status": "claimed",
        "ready_queue_id": 5,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.claim_next_frontier_ready_queue_item",
        return_value=expected,
    ) as mock_claim_next:
        result = frontier_ready_queue_claim_next(
            limit=25,
            shard_id=7,
            payload={
                "crawl_job_id": 30,
                "worker_id": "worker-a",
                "worker_lease_generation": 4,
            },
            db=db,
        )

    assert result == expected
    mock_claim_next.assert_called_once_with(
        db,
        limit=25,
        shard_id=7,
        crawl_job_id=30,
        worker_id="worker-a",
        worker_lease_generation=4,
    )


def test_frontier_ready_queue_run_next_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-run-next-v1",
        "status": "captured",
        "ready_queue_id": 5,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.run_next_from_frontier_ready_queue",
        return_value=expected,
    ) as mock_run_next:
        result = frontier_ready_queue_run_next(
            ready_queue_id=5,
            payload={
                "crawl_job_id": 30,
                "worker_id": "worker-a",
                "worker_lease_generation": 4,
            },
            db=db,
        )

    assert result == expected
    mock_run_next.assert_called_once_with(
        db,
        ready_queue_id=5,
        crawl_job_id=30,
        worker_id="worker-a",
        worker_lease_generation=4,
    )


def test_frontier_url_seen_filter_key_route_returns_compact_key_without_raw_url() -> None:
    result = frontier_url_seen_filter_key(
        url="https://Example.com/thread/1/?utm_source=newsletter#comments",
        shard_count=1024,
    )

    assert result["profile"] == "redisbloom-rocksdb-inspired-url-seen-filter-key-v1"
    assert result["source"] == "scheduler.url_identity.frontier_url_seen_filter_key"
    assert result["raw_url_persisted"] is False
    assert result["shard_count"] == 1024
    assert result["filter_key"].startswith("frontier-seen:shard=")
    assert "Example.com" not in repr(result)
    assert "thread/1" not in repr(result)


def test_frontier_cardinality_observation_profile_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "datasketches-inspired-frontier-cardinality-observation-profile-v1",
        "projected_url_count": 4,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_cardinality_observation_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_cardinality_observation_profile(limit=250, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=250)


def test_frontier_scope_profile_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {"profile": "heritrix-inspired-frontier-scope-profile-v1"}

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_scope_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_scope_profile(limit=250, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=250)


def test_frontier_crawl_trap_pressure_profile_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {"profile": "bubing-heritrix-inspired-frontier-crawl-trap-pressure-profile-v1"}

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_crawl_trap_pressure_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_crawl_trap_pressure_profile(limit=250, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=250)


def test_frontier_generate_readiness_profile_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {"profile": "nutch-inspired-frontier-generate-readiness-profile-v1"}

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_generate_readiness_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_generate_readiness_profile(limit=250, top_n=20, min_topic_score=50, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=250, top_n=20, min_topic_score=50)


def test_frontier_generate_readiness_profile_summarizes_due_topn_without_raw_urls() -> None:
    now = datetime.now(UTC)
    high = _projected_item(
        frontier_id=1,
        url="https://example.com/high",
        status="queued",
        priority=80,
        reason_tags=("seed",),
        should_render=False,
        attempt_count=0,
        topic_hit_score=80,
    )
    second = _projected_item(
        frontier_id=2,
        url="https://example.com/second",
        status="retry",
        priority=70,
        reason_tags=("retry",),
        should_render=True,
        attempt_count=1,
        topic_hit_score=60,
    )
    low_topic = _projected_item(
        frontier_id=3,
        url="https://example.com/low",
        status="queued",
        priority=90,
        reason_tags=("seed",),
        should_render=False,
        attempt_count=0,
        topic_hit_score=10,
    )
    future = _projected_item(
        frontier_id=4,
        url="https://example.com/future",
        status="queued",
        priority=95,
        reason_tags=("frontier-next-eligible",),
        should_render=False,
        attempt_count=0,
        next_eligible_at=now + timedelta(minutes=10),
        topic_hit_score=90,
    )
    suppressed = _projected_item(
        frontier_id=5,
        url="https://example.com/suppressed",
        status="suppressed",
        priority=100,
        reason_tags=("robots-disallowed",),
        should_render=False,
        attempt_count=0,
        suppression_hint="robots-disallowed",
        topic_hit_score=100,
    )
    runner = FrontierRunner()
    runner.project_frontier = MagicMock(return_value=[high, second, low_topic, future, suppressed])

    result = runner.frontier_generate_readiness_profile(
        MagicMock(),
        limit=5,
        top_n=1,
        min_topic_score=50,
    )

    assert result["profile"] == "nutch-inspired-frontier-generate-readiness-profile-v1"
    assert result["eligible_candidate_count"] == 2
    assert result["fetchlist_candidate_count"] == 1
    assert result["fetchlist_truncated"] is True
    assert result["skip_reason_counts"] == {
        "below_min_topic_score": 1,
        "future_next_eligible_at": 1,
        "status_suppressed": 1,
    }
    assert result["fetchlist_candidates"][0]["url_id"] == 1
    assert "canonical_hash_prefix" in result["fetchlist_candidates"][0]
    assert "https://example.com" not in repr(result)


def test_frontier_url_seen_observation_profile_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "redisbloom-rocksdb-inspired-url-seen-observation-profile-v1",
        "projected_url_count": 4,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_url_seen_observation_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_url_seen_observation_profile(limit=250, false_positive_rate=0.02, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=250, false_positive_rate=0.02)


def test_frontier_adaptive_refetch_status_profile_summarizes_bounded_due_state_without_urls() -> None:
    now = datetime(2026, 5, 22, 12, 0, tzinfo=UTC)
    rows = [
        SimpleNamespace(
            id=5,
            crawl_status="revisit",
            next_eligible_at=now - timedelta(hours=2),
            retry_after=None,
            revisit_after=now - timedelta(hours=2),
            last_selected_at=now - timedelta(days=7, hours=2),
            selected_count=3,
            success_count=2,
            failure_count=0,
            last_content_signature="a" * 64,
        ),
        SimpleNamespace(
            id=4,
            crawl_status="retry",
            next_eligible_at=now + timedelta(minutes=20),
            retry_after=now + timedelta(minutes=20),
            revisit_after=None,
            last_selected_at=now - timedelta(hours=1),
            selected_count=1,
            success_count=0,
            failure_count=1,
            last_content_signature=None,
        ),
        SimpleNamespace(
            id=3,
            crawl_status="queued",
            next_eligible_at=None,
            retry_after=None,
            revisit_after=None,
            last_selected_at=None,
            selected_count=0,
            success_count=0,
            failure_count=0,
            last_content_signature=None,
        ),
        SimpleNamespace(
            id=2,
            crawl_status="suppressed",
            next_eligible_at=now - timedelta(days=2),
            retry_after=None,
            revisit_after=None,
            last_selected_at=None,
            selected_count=4,
            success_count=1,
            failure_count=3,
            last_content_signature="b" * 64,
        ),
        SimpleNamespace(id=1, crawl_status="revisit"),
    ]
    query = MagicMock()
    query.order_by.return_value.limit.return_value.all.return_value = rows
    db = MagicMock()
    db.query.return_value = query

    result = FrontierRunner().frontier_adaptive_refetch_status_profile(db, limit=4, now=now)

    assert result == {
        "profile": "nutch-stormcrawler-inspired-frontier-adaptive-refetch-status-profile-v1",
        "source": "topic_frontier_states_refetch_metadata",
        "sample_limit": 4,
        "sampled_state_count": 4,
        "sample_truncated": True,
        "status_counts": {"queued": 1, "retry": 1, "revisit": 1, "suppressed": 1},
        "due_now_count": 2,
        "waiting_count": 1,
        "retry_waiting_count": 1,
        "revisit_waiting_count": 0,
        "stale_due_count": 1,
        "due_reason_counts": {"no_due_timestamp": 1, "revisit_after_due": 1},
        "waiting_reason_counts": {"retry_after_future": 1},
        "overdue_bucket_counts": {"1h-1d": 1},
        "future_wait_bucket_counts": {"5m-1h": 1},
        "revisit_hint_counts": {"normal": 1},
        "adaptive_refetch_evidence": {
            "last_content_signature_count": 2,
            "interval_evidence_count": 2,
            "selected_count_total": 8,
            "success_count_total": 3,
            "failure_count_total": 4,
        },
        "adaptive_refetch_policy": {
            "reference_model": "nutch_adaptive_fetchschedule_and_stormcrawler_next_fetch_date",
            "current_due_field": "topic_frontier_states.next_eligible_at",
            "fallback_due_fields": ["topic_frontier_states.retry_after", "topic_frontier_states.revisit_after"],
            "content_change_signal": "topic_frontier_states.last_content_signature",
            "interval_policy_source": "FrontierStrategyDescriptor.refetch_policy",
            "status_stream_field": "crawl_status",
            "raw_urls_returned": False,
        },
        "limitations": [
            "read_only_profile",
            "bounded_recent_frontier_states_only",
            "not_full_due_window_scan",
            "not_adaptive_fetchschedule_runtime",
            "not_status_stream_runtime",
            "not_ready_queue_mutation",
            "not_http_validator",
            "not_content_change_detector",
            "not_frontier_claim",
            "not_worker_lease",
            "raw_urls_not_returned",
            "payload_bytes_not_read",
        ],
    }
    query.order_by.return_value.limit.assert_called_once_with(5)
    assert "https://" not in str(result)


def test_frontier_adaptive_refetch_status_profile_rejects_invalid_limit_without_querying() -> None:
    db = MagicMock()

    for invalid_limit in (0, True, "100"):
        try:
            FrontierRunner().frontier_adaptive_refetch_status_profile(db, limit=invalid_limit)
        except ValueError as exc:
            assert str(exc) == "limit must be >= 1"
        else:
            raise AssertionError("expected ValueError")

    db.query.assert_not_called()


def test_frontier_adaptive_refetch_status_profile_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {"profile": "nutch-stormcrawler-inspired-frontier-adaptive-refetch-status-profile-v1"}

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_adaptive_refetch_status_profile",
        return_value=expected,
    ) as profile:
        result = frontier_adaptive_refetch_status_profile(limit=50, db=db)

    assert result == expected
    profile.assert_called_once_with(db, limit=50)


def test_frontier_adaptive_refetch_status_profile_route_rejects_invalid_limit() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_adaptive_refetch_status_profile",
        side_effect=ValueError("limit must be <= 10000"),
    ):
        try:
            frontier_adaptive_refetch_status_profile(limit=10001, db=db)
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "limit must be <= 10000"
        else:
            raise AssertionError("expected HTTPException")


def test_frontier_system_storage_envelope_summary_aggregates_five_independent_layers() -> None:
    result = frontier_system_storage_envelope_summary(
        expected_url_count=1_000_000,
        expected_arc_count=100_000_000,
        expected_topic_site_pair_count=10_000,
        expected_frontier_decision_count_per_day=1_000_000,
        expected_topic_frontier_state_row_bytes=256,
        expected_frontier_ready_queue_row_bytes=192,
        naive_arc_row_bytes=64,
        varint_arc_bytes=6,
        webgraph_arc_bits=4,
        vertex_index_row_bytes=16,
        topic_velocity_history_row_bytes=64,
        logged_bandit_row_bytes=96,
        arm_reward_history_row_bytes=64,
        bandit_arm_count=6,
        bandit_window_days=7,
        shard_count=32,
    )

    assert result["profile"] == "webarchiver-frontier-system-storage-envelope-summary-v1"
    assert result["source"] == "scheduler.url_identity.frontier_system_storage_envelope_summary"
    assert result["summary_model"] == (
        "five_independent_layers_url_state_link_graph_topic_velocity_logged_bandit_attempt_retention_each_with_own_baseline"
    )

    layers = {layer["layer"]: layer for layer in result["layers"]}
    assert set(layers.keys()) == {
        "a_url_state",
        "b_link_graph",
        "c_topic_velocity_history",
        "d_logged_bandit",
        "e_attempt_retention_pointer",
    }

    layer_a = layers["a_url_state"]
    assert layer_a["topic_frontier_state_bytes"] == 256_000_000
    assert layer_a["ready_queue_hot_bytes"] == 192_000_000
    assert layer_a["total_bytes"] == 448_000_000

    layer_b = layers["b_link_graph"]
    assert layer_b["default_representation"] == "varint_delta_arc_stream"
    assert layer_b["naive_total_bytes"] == 6_400_000_000
    assert layer_b["varint_total_bytes"] == 600_000_000
    assert layer_b["webgraph_bv_total_bytes"] == 50_000_000
    assert layer_b["vertex_index_total_bytes"] == 16_000_000
    assert layer_b["after_default_representation_total_bytes"] == 616_000_000
    assert layer_b["vs_naive_savings_bytes"] == 6_400_000_000 - 600_000_000

    layer_c = layers["c_topic_velocity_history"]
    assert layer_c["row_bytes"] == 64
    assert layer_c["row_count"] == 10_000
    assert layer_c["total_bytes"] == 640_000

    layer_d = layers["d_logged_bandit"]
    assert layer_d["bandit_window_days"] == 7
    assert layer_d["decision_bytes"] == 1_000_000 * 96 * 7
    assert layer_d["arm_reward_bytes"] == 6 * 7 * 32 * 64
    assert layer_d["total_bytes"] == layer_d["decision_bytes"] + layer_d["arm_reward_bytes"]

    layer_e = layers["e_attempt_retention_pointer"]
    assert layer_e["size_kind"] == "reported_pointer_only_no_re_computation"
    assert "frontier_attempt_retention_plan" in layer_e["underlying_plan_profiles"]
    assert layer_e["note"].startswith("attempt retention is sized")

    aggregate = result["aggregate"]
    assert aggregate["total_bytes"] == (
        layer_a["total_bytes"]
        + layer_b["after_default_representation_total_bytes"]
        + layer_c["total_bytes"]
        + layer_d["total_bytes"]
    )
    assert aggregate["aggregation_kind"] == "sum_of_layer_totals_excluding_attempt_retention_pointer"
    assert aggregate["bytes_per_shard"] > 0

    contract = result["envelope_contract"]
    assert contract["raw_warc_remains_capture_side_anchor"] is True
    assert contract["frontier_subsystem_storage_is_separate_from_capture_subsystem_storage"] is True
    assert contract["link_graph_default_representation_is_varint_delta_arc_stream_not_webgraph_bv"] is True
    assert contract["webgraph_bv_remains_cold_tier_only"] is True
    assert contract["logged_bandit_layer_is_bounded_to_bandit_window_days_not_project_horizon"] is True
    assert contract["attempt_retention_is_pointer_only_summary_does_not_double_count"] is True
    assert contract["operator_should_review_each_underlying_plan_for_full_contract"] is True
    assert contract["no_runtime_storage_decision_taken_by_this_summary"] is True

    complement = result["complement_with"]
    assert complement["capture_system_storage_envelope_summary"].endswith(
        "must_not_be_summed_with_capture_summary_arithmetically"
    )
    assert complement["topic_link_graph_compression_capacity_plan"] == "layer_b_per_representation_breakdown"
    assert complement["frontier_topic_velocity_recrawl_plan"] == "layer_c_velocity_band_decision_log_detail"
    assert complement["frontier_exploration_bandit_plan"] == "layer_d_arm_reward_schedule_and_propensity_contract"

    limitations = result["limitations"]
    assert "summary_only" in limitations
    assert "no_runtime_storage_decision" in limitations
    assert "independent_layers_treated_additively_not_overlap_modeled" in limitations
    assert "attempt_retention_layer_is_a_pointer_only_size_not_included_in_aggregate" in limitations
    assert "not_replacement_for_individual_capacity_plans" in limitations
    assert "not_replacement_for_capture_system_storage_envelope_summary" in limitations
    assert "raw_urls_not_returned" in limitations
    assert "raw_arcs_not_returned" in limitations
    assert "raw_topic_text_not_returned" in limitations
    assert "raw_arm_definition_not_returned" in limitations
    assert "raw_reward_signal_not_returned" in limitations


def test_frontier_system_storage_envelope_summary_rejects_invalid_inputs() -> None:
    invalid_kwargs = [
        {"expected_url_count": 0},
        {"expected_arc_count": 0},
        {"expected_arc_count": 100, "expected_url_count": 1000},
        {"expected_topic_site_pair_count": 0},
        {"expected_frontier_decision_count_per_day": 0},
        {"expected_topic_frontier_state_row_bytes": 0},
        {"expected_frontier_ready_queue_row_bytes": 0},
        {"naive_arc_row_bytes": 0},
        {"varint_arc_bytes": 0},
        {"webgraph_arc_bits": 0},
        {"vertex_index_row_bytes": 0},
        {"topic_velocity_history_row_bytes": 0},
        {"logged_bandit_row_bytes": 0},
        {"arm_reward_history_row_bytes": 0},
        {"bandit_arm_count": 1},
        {"bandit_window_days": 0},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            frontier_system_storage_envelope_summary(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_frontier_system_storage_envelope_summary_route_delegates_to_helper(monkeypatch) -> None:
    expected = {"profile": "webarchiver-frontier-system-storage-envelope-summary-v1"}

    captured: dict[str, object] = {}

    def fake_plan(**kwargs):
        captured.update(kwargs)
        return expected

    monkeypatch.setattr(
        "webarchiver.api.routes_frontier.frontier_system_storage_envelope_summary",
        fake_plan,
    )

    result = routes_frontier.url_frontier_system_storage_envelope_summary(
        expected_url_count=1_000_000_000,
        expected_arc_count=100_000_000_000,
        expected_topic_site_pair_count=10_000_000,
        expected_frontier_decision_count_per_day=1_000_000_000,
        expected_topic_frontier_state_row_bytes=256,
        expected_frontier_ready_queue_row_bytes=192,
        naive_arc_row_bytes=64,
        varint_arc_bytes=6,
        webgraph_arc_bits=4,
        vertex_index_row_bytes=16,
        topic_velocity_history_row_bytes=64,
        logged_bandit_row_bytes=96,
        arm_reward_history_row_bytes=64,
        bandit_arm_count=6,
        bandit_window_days=7,
        shard_count=1024,
    )

    assert result == expected
    assert captured["expected_url_count"] == 1_000_000_000
    assert captured["bandit_arm_count"] == 6
    assert captured["bandit_window_days"] == 7


def test_list_frontier_includes_suppression_hint_field() -> None:
    db = MagicMock()
    projected = _projected_item(
        frontier_id=31,
        url="https://example.com/asset.js",
        status="suppressed",
        priority=5,
        reason_tags=("asset",),
        should_render=False,
        attempt_count=0,
        suppression_hint="non-html-asset",
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.project_frontier",
        return_value=[projected],
    ):
        result = list_frontier(db=db)

    assert result["items"] == [
        {
            "id": 31,
            "url_id": 31,
            "status": "suppressed",
            "depth": 0,
            "suggested_priority": 5,
            "reason": "asset",
            "should_render": False,
            "suppression_hint": "non-html-asset",
            "next_eligible_at": None,
            "attempt_count": 0,
            "topic_hit_score": 0,
            "topic_uncertainty_score": 100,
            "topic_breakdown": {},
            **_EMPTY_FRONTIER_STATE_FIELDS,
        }
    ]


def test_frontier_summary_aggregates_runtime_projection_for_operator_control_plane() -> None:
    db = MagicMock()
    frontier_summary = getattr(routes_frontier, "frontier_summary", None)
    assert callable(frontier_summary)
    quota_release = datetime.now(UTC) + timedelta(minutes=2)
    cooldown_release = datetime.now(UTC) + timedelta(minutes=5)
    projected = [
        _projected_item(
            frontier_id=1,
            url="https://example.com/new",
            status="queued",
            priority=50,
            reason_tags=("content",),
            should_render=False,
            attempt_count=0,
        ),
        _projected_item(
            frontier_id=2,
            url="https://example.com/retry",
            status="retry",
            priority=80,
            reason_tags=("retry-candidate",),
            should_render=True,
            attempt_count=2,
        ),
        _projected_item(
            frontier_id=3,
            url="https://example.com/cooldown",
            status="blocked",
            priority=20,
            reason_tags=("content",),
            should_render=False,
            attempt_count=1,
            next_eligible_at=cooldown_release,
            eligible_by_domain=False,
        ),
        _projected_item(
            frontier_id=4,
            url="https://example.com/quota",
            status="blocked",
            priority=20,
            reason_tags=("content", "domain-quota-window"),
            should_render=False,
            attempt_count=1,
            next_eligible_at=quota_release,
            eligible_by_domain=False,
            suppression_hint="domain-quota-window",
        ),
        _projected_item(
            frontier_id=5,
            url="https://example.com/asset.png",
            status="suppressed",
            priority=1,
            reason_tags=("asset",),
            should_render=False,
            attempt_count=0,
            suppression_hint="non-html-asset",
        ),
    ]

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.project_frontier",
        return_value=projected,
    ) as mock_project:
        result = frontier_summary(db=db)

    assert result == {
        "total_count": 5,
        "eligible_count": 2,
        "blocked_count": 2,
        "suppressed_count": 1,
        "quota_blocked_count": 1,
        "next_eligible_at": quota_release.isoformat(),
        "status_counts": {
            "queued": 1,
            "retry": 1,
            "revisit": 0,
            "blocked": 2,
            "suppressed": 1,
        },
    }
    mock_project.assert_called_once_with(db, limit=500, include_suppressed=True)


def test_next_frontier_decision_returns_runner_decision_payload() -> None:
    db = MagicMock()
    expected = {
        "status": "selected",
        "reason": "selected",
        "selected": {"frontier_id": 4, "url": "https://example.com/page"},
        "counts": {"total": 1, "eligible": 1, "blocked": 0, "suppressed": 0},
        "next_eligible_at": None,
    }
    next_frontier_decision = getattr(routes_frontier, "next_frontier_decision", None)
    assert callable(next_frontier_decision)

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.next_decision",
        return_value=expected,
    ) as mock_decision:
        result = next_frontier_decision(db=db)

    assert result == expected
    mock_decision.assert_called_once_with(db)


def test_frontier_attempt_decision_evidence_returns_recent_embedded_attempt_decisions() -> None:
    created_at = datetime(2026, 5, 12, 9, 30, tzinfo=UTC)
    row = FrontierAttempt(
        id=10,
        crawl_job_id=1,
        url_id=4,
        status="captured",
        result_json={
            "frontier_decision_audit": {
                "decision_kind": "run_next",
                "status": "captured",
                "reason": "selected",
                "selected_url_id": 4,
                "selected_url": "https://example.com/page",
                "selected_status": "queued",
                "decision_json": {"selected": {"frontier_id": 4}},
                "counts_json": {"total": 1, "eligible": 1, "blocked": 0, "suppressed": 0},
                "result_json": {"capture_id": 44, "capture_kind": "get"},
            }
        },
        created_at=created_at,
    )
    query = MagicMock()
    query.order_by.return_value.limit.return_value.all.return_value = [row]
    db = MagicMock()
    db.query.return_value = query

    result = frontier_attempt_decision_evidence(db=db)

    assert result == {
        "items": [
                {
                    "id": 10,
                    "frontier_attempt_id": 10,
                    "decision_kind": "run_next",
                    "status": "captured",
                    "reason": "selected",
                    "selected_url_id": 4,
                    "selected_status": "queued",
                    "decision": {"selected": {"frontier_id": 4}},
                    "counts": {"total": 1, "eligible": 1, "blocked": 0, "suppressed": 0},
                    "result": {"capture_id": 44, "capture_kind": "get"},
                    "created_at": "2026-05-12T09:30:00+00:00",
                    "source": "frontier_attempts.result_json.frontier_decision_audit",
                }
            ]
        }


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
                url_id=4,
                status="captured",
                selected_priority=90,
                selected_topic_score=70,
                selected_uncertainty_score=10,
                selected_frontier_status="queued",
                decision_reason="selected",
                result_json={
                    "frontier_decision_audit": {
                        "decision_kind": "run_next",
                        "status": "captured",
                        "reason": "selected",
                        "selected_url_id": 4,
                        "selected_url": "https://example.com/page",
                        "selected_status": "queued",
                        "decision_json": {"selected": {"frontier_id": 4}},
                        "counts_json": {"eligible": 1},
                        "result_json": {"capture_id": 44},
                    }
                },
            )
        )
        db.commit()

        result = frontier_attempt_decision_evidence(db=db)

        assert result["items"] == [
            {
                "id": 1,
                "frontier_attempt_id": 1,
                "created_at": result["items"][0]["created_at"],
                "decision_kind": "run_next",
                "status": "captured",
                "reason": "selected",
                "selected_url_id": 4,
                "selected_status": "queued",
                "decision": {"selected": {"frontier_id": 4}},
                "counts": {"eligible": 1},
                "result": {"capture_id": 44},
                "source": "frontier_attempts.result_json.frontier_decision_audit",
            }
        ]
    finally:
        db.close()
        engine.dispose()


def test_frontier_ready_queue_claim_markers_returns_recent_claim_markers() -> None:
    created_at = datetime(2026, 5, 12, 9, 30, tzinfo=UTC)
    expires_at = datetime(2026, 5, 12, 9, 40, tzinfo=UTC)
    row = FrontierReadyQueue(
        id=12,
        url_id=4,
        crawl_status="claimed",
        row_key_json={
            "claim": {
                "claim_marker_id": 12,
                "status": "claimed",
                "claim_expires_at": expires_at.isoformat(),
                "claimed_at": created_at.isoformat(),
                "claim_renewal": {"status": "renewed"},
            }
        },
    )
    query = MagicMock()
    query.filter.return_value.order_by.return_value.limit.return_value.all.return_value = [row]
    db = MagicMock()
    db.query.return_value = query

    result = frontier_ready_queue_claim_markers(db=db)

    assert result == {
        "items": [
            {
                "claim_marker_id": 12,
                "ready_queue_id": 12,
                "url_id": 4,
                "status": "claimed",
                "claim_expires_at": "2026-05-12T09:40:00+00:00",
                "claimed_at": "2026-05-12T09:30:00+00:00",
                "frontier_attempt_id": None,
                "claim_token_hash_prefix": None,
                "renewal": {"status": "renewed"},
                "source": "frontier_ready_queue.row_key_json.claim",
            }
        ]
    }


def test_frontier_attempts_returns_recent_attempt_facts() -> None:
    db = MagicMock()
    started_at = datetime(2026, 5, 16, 10, 0, tzinfo=UTC)
    finished_at = datetime(2026, 5, 16, 10, 1, tzinfo=UTC)
    row = SimpleNamespace(
        id=3,
        crawl_job_id=7,
        url_id=11,
        topic_frontier_state_id=13,
        claim_marker_id=17,
        status="captured",
        selected_priority=80,
        selected_topic_score=70,
        selected_uncertainty_score=20,
        selected_frontier_status="queued",
        decision_reason="content,topic-hit",
        host_budget_snapshot_json={"host_budget_state_id": 5},
        result_json={"capture_id": 42},
        error_kind=None,
        error_message=None,
        started_at=started_at,
        finished_at=finished_at,
        created_at=started_at,
        updated_at=finished_at,
    )
    query = MagicMock()
    query.order_by.return_value.limit.return_value.all.return_value = [row]
    db.query.return_value = query

    result = frontier_attempts(db=db)

    assert result["items"][0] == {
        "id": 3,
        "crawl_job_id": 7,
        "url_id": 11,
        "topic_frontier_state_id": 13,
        "claim_marker_id": 17,
        "status": "captured",
        "selected_priority": 80,
        "selected_topic_score": 70,
        "selected_uncertainty_score": 20,
        "selected_frontier_status": "queued",
        "decision_reason": "content,topic-hit",
        "host_budget_snapshot": {"host_budget_state_id": 5},
        "result": {"capture_id": 42},
        "error_kind": None,
        "error_message": None,
        "started_at": "2026-05-16T10:00:00+00:00",
        "finished_at": "2026-05-16T10:01:00+00:00",
        "created_at": "2026-05-16T10:00:00+00:00",
        "updated_at": "2026-05-16T10:01:00+00:00",
    }


def test_record_frontier_attempt_cold_export_manifest_route_delegates_iso_cutoff() -> None:
    db = MagicMock()
    expected = {
        "profile": "frontier-attempt-cold-export-manifest-record-v1",
        "ledger_status": "inserted",
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.record_frontier_attempt_cold_export_manifest",
        return_value=expected,
    ) as mock_record:
        result = record_frontier_attempt_cold_export_manifest(
            {
                "cutoff_before": "2026-05-24T00:00:00Z",
                "limit": 500,
                "partition_key": "finished_day=2026-05-20",
            },
            db=db,
        )

    mock_record.assert_called_once_with(
        db,
        cutoff_before=datetime(2026, 5, 24, 0, 0, tzinfo=UTC),
        limit=500,
        partition_key="finished_day=2026-05-20",
    )
    assert result is expected


def test_record_frontier_attempt_cold_export_manifest_route_rejects_invalid_cutoff() -> None:
    db = MagicMock()

    try:
        record_frontier_attempt_cold_export_manifest({"cutoff_before": "not-a-date"}, db=db)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "cutoff_before must be an ISO datetime"
    else:
        raise AssertionError("expected HTTPException")


def test_export_frontier_attempt_cold_export_artifact_route_delegates_manifest_id_and_export_key() -> None:
    db = MagicMock()
    expected = {
        "profile": "frontier-attempt-cold-export-artifact-removed-v1",
        "ledger_status": "removed_ledger_error",
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.export_frontier_attempt_cold_export_artifact",
        return_value=expected,
    ) as mock_export:
        result = export_frontier_attempt_cold_export_artifact(
            {
                "manifest_id": 7,
                "export_key": "frontier-attempts-cold-export/finished_day=2026-05-20/digest",
            },
            db=db,
        )

    mock_export.assert_called_once_with(
        db,
        manifest_id=7,
        export_key="frontier-attempts-cold-export/finished_day=2026-05-20/digest",
    )
    assert result is expected


def test_export_frontier_attempt_cold_export_artifact_route_rejects_invalid_manifest_id() -> None:
    db = MagicMock()

    try:
        export_frontier_attempt_cold_export_artifact({"manifest_id": "7"}, db=db)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "manifest_id must be an integer"
    else:
        raise AssertionError("expected HTTPException")


def test_export_frontier_attempt_full_fidelity_cold_export_artifact_route_delegates_lookup() -> None:
    db = MagicMock()
    expected = {
        "profile": "frontier-attempt-full-fidelity-cold-export-artifact-removed-v1",
        "ledger_status": "removed_ledger_error",
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.export_frontier_attempt_full_fidelity_cold_export_artifact",
        return_value=expected,
    ) as mock_export:
        result = export_frontier_attempt_full_fidelity_cold_export_artifact(
            {
                "manifest_id": 7,
                "export_key": "frontier-attempts-cold-export/finished_day=2026-05-20/digest",
            },
            db=db,
        )

    mock_export.assert_called_once_with(
        db,
        manifest_id=7,
        export_key="frontier-attempts-cold-export/finished_day=2026-05-20/digest",
    )
    assert result is expected


def test_export_frontier_attempt_full_fidelity_cold_export_artifact_route_rejects_invalid_manifest_id() -> None:
    db = MagicMock()

    try:
        export_frontier_attempt_full_fidelity_cold_export_artifact({"manifest_id": "7"}, db=db)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "manifest_id must be an integer"
    else:
        raise AssertionError("expected HTTPException")


def test_frontier_attempt_cold_export_artifact_fixity_profile_route_delegates_limit() -> None:
    db = MagicMock()
    expected = {"profile": "frontier-attempt-cold-export-artifact-fixity-profile-v1"}

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_attempt_cold_export_artifact_fixity_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_attempt_cold_export_artifact_fixity_profile(limit=25, db=db)

    mock_profile.assert_called_once_with(db, limit=25)
    assert result is expected


def test_record_frontier_attempt_cold_export_artifact_fixity_route_delegates_limit() -> None:
    db = MagicMock()
    expected = {"profile": "frontier-attempt-cold-export-artifact-fixity-record-batch-v1"}

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.record_frontier_attempt_cold_export_artifact_fixity",
        return_value=expected,
    ) as mock_record:
        result = record_frontier_attempt_cold_export_artifact_fixity({"limit": 25}, db=db)

    mock_record.assert_called_once_with(db, limit=25)
    assert result is expected


def test_record_frontier_attempt_cold_export_artifact_fixity_route_rejects_invalid_limit_type() -> None:
    db = MagicMock()

    try:
        record_frontier_attempt_cold_export_artifact_fixity({"limit": "25"}, db=db)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "limit must be an integer"
    else:
        raise AssertionError("expected HTTPException")


def test_frontier_attempt_hot_row_delete_candidate_profile_route_delegates_limit() -> None:
    db = MagicMock()
    expected = {"profile": "frontier-attempt-hot-row-delete-candidate-profile-v1"}

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_attempt_hot_row_delete_candidate_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_attempt_hot_row_delete_candidate_profile(limit=25, db=db)

    mock_profile.assert_called_once_with(db, limit=25)
    assert result is expected


def test_record_frontier_attempt_hot_row_delete_candidates_route_delegates_limit() -> None:
    db = MagicMock()
    expected = {"profile": "frontier-attempt-hot-row-delete-candidate-record-batch-v1"}

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.record_frontier_attempt_hot_row_delete_candidates",
        return_value=expected,
    ) as mock_record:
        result = record_frontier_attempt_hot_row_delete_candidates({"limit": 25}, db=db)

    mock_record.assert_called_once_with(db, limit=25)
    assert result is expected


def test_record_frontier_attempt_hot_row_delete_candidates_route_rejects_invalid_limit_type() -> None:
    db = MagicMock()

    try:
        record_frontier_attempt_hot_row_delete_candidates({"limit": "25"}, db=db)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "limit must be an integer"
    else:
        raise AssertionError("expected HTTPException")


def test_execute_frontier_attempt_hot_row_deletes_route_delegates_limit() -> None:
    db = MagicMock()
    expected = {"profile": "frontier-attempt-hot-row-delete-execution-batch-v1"}

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.execute_frontier_attempt_hot_row_deletes",
        return_value=expected,
    ) as mock_execute:
        result = execute_frontier_attempt_hot_row_deletes({"limit": 25}, db=db)

    mock_execute.assert_called_once_with(db, limit=25)
    assert result is expected


def test_execute_frontier_attempt_hot_row_deletes_route_rejects_invalid_limit_type() -> None:
    db = MagicMock()

    try:
        execute_frontier_attempt_hot_row_deletes({"limit": "25"}, db=db)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "limit must be an integer"
    else:
        raise AssertionError("expected HTTPException")


def test_frontier_attempt_cold_restore_verification_profile_route_delegates_limit() -> None:
    db = MagicMock()
    expected = {"profile": "frontier-attempt-cold-restore-verification-profile-v1"}

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_attempt_cold_restore_verification_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_attempt_cold_restore_verification_profile(limit=25, db=db)

    mock_profile.assert_called_once_with(db, limit=25)
    assert result is expected


def test_frontier_attempt_full_fidelity_cold_restore_verification_profile_route_delegates_limit() -> None:
    db = MagicMock()
    expected = {"profile": "frontier-attempt-full-fidelity-cold-restore-verification-profile-v1"}

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_attempt_full_fidelity_cold_restore_verification_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_attempt_full_fidelity_cold_restore_verification_profile(limit=25, db=db)

    mock_profile.assert_called_once_with(db, limit=25)
    assert result is expected


def test_restore_frontier_attempts_from_full_fidelity_cold_export_route_delegates_limit() -> None:
    db = MagicMock()
    expected = {"profile": "frontier-attempt-full-fidelity-restore-execution-batch-v1"}

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.restore_frontier_attempts_from_full_fidelity_cold_export",
        return_value=expected,
    ) as mock_restore:
        result = restore_frontier_attempts_from_full_fidelity_cold_export({"limit": 25}, db=db)

    mock_restore.assert_called_once_with(db, limit=25)
    assert result is expected


def test_restore_frontier_attempts_from_full_fidelity_cold_export_route_rejects_invalid_limit_type() -> None:
    db = MagicMock()

    try:
        restore_frontier_attempts_from_full_fidelity_cold_export({"limit": "25"}, db=db)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "limit must be an integer"
    else:
        raise AssertionError("expected HTTPException")


def test_frontier_host_budgets_returns_recent_budget_states() -> None:
    db = MagicMock()
    cooldown = datetime(2026, 5, 16, 10, 5, tzinfo=UTC)
    row = SimpleNamespace(
        id=5,
        apex_domain_id=1,
        host_key="example.com",
        status="active",
        cooldown_until=cooldown,
        recent_success_count=2,
        recent_failure_count=1,
        crawl_count=3,
        in_flight_count=0,
        allowed_concurrency=1,
        rolling_latency_ms=None,
        rolling_yield_score=None,
        last_success_at=None,
        last_failure_at=None,
        last_policy_update_source="frontier_success",
        metadata_json={"note": "ok"},
        created_at=cooldown,
        updated_at=cooldown,
    )
    query = MagicMock()
    query.order_by.return_value.limit.return_value.all.return_value = [row]
    db.query.return_value = query

    result = frontier_host_budgets(db=db)

    assert result["items"][0]["id"] == 5
    assert result["items"][0]["host_key"] == "example.com"
    assert result["items"][0]["cooldown_until"] == "2026-05-16T10:05:00+00:00"
    assert result["items"][0]["metadata"] == {"note": "ok"}


def test_update_host_budget_policy_changes_runtime_limits() -> None:
    db = MagicMock()
    row = SimpleNamespace(
        id=5,
        apex_domain_id=1,
        host_key="example.com",
        status="active",
        cooldown_until=None,
        recent_success_count=0,
        recent_failure_count=0,
        crawl_count=0,
        in_flight_count=0,
        allowed_concurrency=1,
        rolling_latency_ms=None,
        rolling_yield_score=None,
        last_success_at=None,
        last_failure_at=None,
        last_policy_update_source=None,
        metadata_json=None,
        created_at=None,
        updated_at=None,
    )
    db.query.return_value.filter.return_value.one_or_none.return_value = row

    result = update_host_budget_policy(
        5,
        {"allowed_concurrency": 3, "status": "paused", "cooldown_until": "2026-05-16T11:30:00+00:00"},
        db=db,
    )

    assert row.allowed_concurrency == 3
    assert row.status == "paused"
    assert row.cooldown_until == datetime(2026, 5, 16, 11, 30, tzinfo=UTC)
    assert row.last_policy_update_source == "operator"
    assert result["allowed_concurrency"] == 3
    assert result["status"] == "paused"
    assert result["cooldown_until"] == "2026-05-16T11:30:00+00:00"
    db.commit.assert_called_once()


def test_frontier_learning_events_returns_recent_learning_events() -> None:
    db = MagicMock()
    created_at = datetime(2026, 5, 16, 10, 0, tzinfo=UTC)
    row = SimpleNamespace(
        id=9,
        event_type="frontier_attempt_success",
        source="auto",
        reviewed=False,
        reviewed_at=None,
        reviewer=None,
        review_status=None,
        review_note=None,
        url_id=11,
        topic_frontier_state_id=13,
        frontier_attempt_id=3,
        crawl_job_id=7,
        host_budget_state_id=5,
        scorer_version=None,
        policy_version=None,
        effective_at=created_at,
        supersedes_event_id=None,
        relates_to_event_id=None,
        before_json={"host_budget": {"crawl_count": 0}},
        after_json={"host_budget": {"crawl_count": 1}},
        evidence_json={"result": {"capture_id": 42}},
        created_at=created_at,
    )
    query = MagicMock()
    query.order_by.return_value.limit.return_value.all.return_value = [row]
    db.query.return_value = query

    result = frontier_learning_events(db=db)

    assert result["items"][0]["id"] == 9
    assert result["items"][0]["source"] == "auto"
    assert result["items"][0]["reviewed"] is False
    assert result["items"][0]["after"] == {"host_budget": {"crawl_count": 1}}


def test_frontier_topic_calibration_drift_profile_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "evidently-river-inspired-topic-calibration-drift-profile-v1",
        "counts": {"profiled_labels": 3},
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.topic_calibration_drift_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_topic_calibration_drift_profile(limit=25, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25)


def test_frontier_host_pacing_profile_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "scrapy-autothrottle-inspired-host-pacing-profile-v1",
        "projected_host_count": 3,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.host_pacing_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_host_pacing_profile(limit=25, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25)


def test_frontier_ready_queue_claim_marker_health_profile_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "bullmq-sqs-inspired-ready-queue-claim-marker-health-profile-v1",
        "sampled_claim_marker_count": 3,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_claim_marker_health_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_ready_queue_claim_marker_health_profile(limit=25, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25)


def test_frontier_jobs_returns_recent_crawl_jobs() -> None:
    db = MagicMock()
    created_at = datetime(2026, 5, 16, 10, 0, tzinfo=UTC)
    started_at = datetime(2026, 5, 16, 10, 1, tzinfo=UTC)
    row = SimpleNamespace(
        id=7,
        name="topic-run",
        status="active",
        topic="maria-sama",
        objective="find relevant pages",
        frontier_strategy="single-topic-best-first",
        scorer_version="scorer-v1",
        seed_urls_json=["https://example.com/start"],
        policy_snapshot_json={"max_depth": 2},
        started_at=started_at,
        paused_at=None,
        finished_at=None,
        stop_reason=None,
        created_at=created_at,
        updated_at=created_at,
    )
    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.list_crawl_jobs",
        return_value=[row],
    ) as mock_list:
        result = frontier_jobs(db=db)

    mock_list.assert_called_once_with(db, limit=50)
    assert result["items"] == [
        {
            "id": 7,
            "name": "topic-run",
            "status": "active",
            "topic": "maria-sama",
            "objective": "find relevant pages",
            "frontier_strategy": "single-topic-best-first",
            "scorer_version": "scorer-v1",
            "seed_urls": ["https://example.com/start"],
            "policy_snapshot": {"max_depth": 2},
            "started_at": "2026-05-16T10:01:00+00:00",
            "paused_at": None,
            "finished_at": None,
            "stop_reason": None,
            "created_at": "2026-05-16T10:00:00+00:00",
            "updated_at": "2026-05-16T10:00:00+00:00",
        }
    ]


def test_create_crawl_job_delegates_to_runner() -> None:
    db = MagicMock()
    row = SimpleNamespace(
        id=8,
        name="topic-run",
        status="active",
        topic=None,
        objective=None,
        frontier_strategy="single-topic-best-first",
        scorer_version=None,
        seed_urls_json=[],
        policy_snapshot_json=None,
        started_at=None,
        paused_at=None,
        finished_at=None,
        stop_reason=None,
        created_at=None,
        updated_at=None,
    )
    payload = {
        "name": "topic-run",
        "topic": "maria-sama",
        "objective": "find relevant pages",
        "seed_urls": ["https://example.com/start"],
    }
    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.create_crawl_job",
        return_value=row,
    ) as mock_create:
        result = create_crawl_job(payload, db=db)

    mock_create.assert_called_once_with(
        db,
        name="topic-run",
        topic="maria-sama",
        objective="find relevant pages",
        seed_urls=["https://example.com/start"],
    )
    assert result["id"] == 8
    assert result["name"] == "topic-run"


def test_pause_resume_and_finish_crawl_job_routes_delegate_to_runner() -> None:
    db = MagicMock()
    row = SimpleNamespace(
        id=9,
        name="topic-run",
        status="paused",
        topic=None,
        objective=None,
        frontier_strategy="single-topic-best-first",
        scorer_version=None,
        seed_urls_json=[],
        policy_snapshot_json=None,
        started_at=None,
        paused_at=None,
        finished_at=None,
        stop_reason=None,
        created_at=None,
        updated_at=None,
    )
    with patch("webarchiver.api.routes_frontier.service.frontier_runner.pause_crawl_job", return_value=row) as mock_pause:
        assert pause_crawl_job(9, db=db)["status"] == "paused"
    with patch("webarchiver.api.routes_frontier.service.frontier_runner.resume_crawl_job", return_value=row) as mock_resume:
        resume_crawl_job(9, db=db)
    with patch("webarchiver.api.routes_frontier.service.frontier_runner.finish_crawl_job", return_value=row) as mock_finish:
        finish_crawl_job(9, {"stop_reason": "operator"}, db=db)

    mock_pause.assert_called_once_with(db, 9)
    mock_resume.assert_called_once_with(db, 9)
    mock_finish.assert_called_once_with(db, 9, stop_reason="operator")


def test_reclaim_expired_frontier_ready_queue_claims_returns_marked_expired_claims() -> None:
    db = MagicMock()
    reclaim_expired_claims = getattr(routes_frontier, "reclaim_expired_frontier_ready_queue_claims", None)
    assert callable(reclaim_expired_claims)
    finished_at = datetime(2026, 5, 12, 10, 0, tzinfo=UTC)
    expires_at = datetime(2026, 5, 12, 9, 50, tzinfo=UTC)
    created_at = datetime(2026, 5, 12, 9, 40, tzinfo=UTC)
    row = SimpleNamespace(
        id=12,
        url_id=4,
        url="https://example.com/page",
        lease_token="expired-token",
        status="expired",
        expires_at=expires_at,
        finished_at=finished_at,
        result_json={"status": "expired", "reason": "claim_expired"},
        created_at=created_at,
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.reclaim_expired_ready_queue_claims",
        return_value=[row],
    ) as mock_expire:
        result = reclaim_expired_claims(db=db)

    mock_expire.assert_called_once_with(db)
    assert result == {
        "expired_claim_count": 1,
        "items": [
            {
                "claim_marker_id": 12,
                "url_id": 4,
                "status": "expired",
                "claim_expires_at": "2026-05-12T09:50:00+00:00",
                "finished_at": "2026-05-12T10:00:00+00:00",
                "result": {"status": "expired", "reason": "claim_expired"},
                "created_at": "2026-05-12T09:40:00+00:00",
                "source": "frontier_ready_queue.row_key_json.claim",
            }
        ],
    }


def test_renew_frontier_ready_queue_claim_marker_route_delegates_with_token_and_serializes_marker() -> None:
    db = MagicMock()
    renewed_at = datetime(2026, 5, 12, 10, 0, tzinfo=UTC)
    expires_at = datetime(2026, 5, 12, 10, 10, tzinfo=UTC)
    created_at = datetime(2026, 5, 12, 9, 40, tzinfo=UTC)
    row = SimpleNamespace(
        id=12,
        url_id=4,
        url="https://example.com/page",
        lease_token="active-token",
        status="claimed",
        expires_at=expires_at,
        finished_at=None,
        result_json={"status": "renewed", "renewed_at": renewed_at.isoformat()},
        created_at=created_at,
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.renew_ready_queue_claim_marker",
        return_value=row,
    ) as mock_renew:
        result = renew_frontier_ready_queue_claim_marker(12, {"claim_token": "active-token"}, db=db)

    mock_renew.assert_called_once_with(db, claim_marker_id=12, claim_token="active-token")
    assert result == {
        "claim_marker_id": 12,
        "url_id": 4,
        "status": "claimed",
        "claim_expires_at": "2026-05-12T10:10:00+00:00",
        "finished_at": None,
        "result": {"status": "renewed", "renewed_at": "2026-05-12T10:00:00+00:00"},
        "created_at": "2026-05-12T09:40:00+00:00",
        "source": "frontier_ready_queue.row_key_json.claim",
    }


def test_acquire_frontier_worker_lease_route_delegates_and_serializes_lease() -> None:
    db = MagicMock()
    now = datetime(2026, 5, 20, 18, 0, tzinfo=UTC)
    row = SimpleNamespace(
        id=7,
        worker_id="worker-a",
        shard_id=3,
        host_partition_id=9,
        lease_generation=4,
        status="active",
        acquired_at=now,
        renewed_at=now,
        expires_at=now + timedelta(seconds=30),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        transition_count=2,
        worker_set_hash="workers-hash",
        lease_json={"profile": "kubernetes-inspired-frontier-worker-lease-v1"},
        created_at=now,
        updated_at=now,
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.acquire_frontier_worker_lease",
        return_value=row,
    ) as mock_acquire:
        result = acquire_frontier_worker_lease(
            {
                "worker_id": "worker-a",
                "shard_id": 3,
                "host_partition_id": 9,
                "worker_set_hash": "workers-hash",
            },
            db=db,
        )

    mock_acquire.assert_called_once_with(
        db,
        worker_id="worker-a",
        shard_id=3,
        host_partition_id=9,
        worker_set_hash="workers-hash",
    )
    assert result["worker_id"] == "worker-a"
    assert result["shard_id"] == 3
    assert result["lease_generation"] == 4
    assert result["expires_at"] == "2026-05-20T18:00:30+00:00"
    assert result["lease"]["profile"] == "kubernetes-inspired-frontier-worker-lease-v1"


def test_acquire_frontier_worker_lease_route_strips_worker_identity() -> None:
    db = MagicMock()
    now = datetime(2026, 5, 20, 18, 0, tzinfo=UTC)
    row = SimpleNamespace(
        id=7,
        worker_id="worker-a",
        shard_id=3,
        host_partition_id=None,
        lease_generation=4,
        status="active",
        acquired_at=now,
        renewed_at=now,
        expires_at=now + timedelta(seconds=30),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        transition_count=2,
        worker_set_hash=None,
        lease_json={"profile": "kubernetes-inspired-frontier-worker-lease-v1"},
        created_at=now,
        updated_at=now,
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.acquire_frontier_worker_lease",
        return_value=row,
    ) as mock_acquire:
        acquire_frontier_worker_lease(
            {
                "worker_id": " worker-a ",
                "shard_id": 3,
            },
            db=db,
        )

    mock_acquire.assert_called_once_with(
        db,
        worker_id="worker-a",
        shard_id=3,
        host_partition_id=None,
        worker_set_hash=None,
    )


def test_frontier_worker_tick_route_rejects_blank_worker_identity() -> None:
    db = MagicMock()

    try:
        frontier_worker_tick(
            {
                "worker_id": "   ",
                "shard_id": 3,
                "worker_lease_generation": 4,
            },
            db=db,
        )
    except Exception as exc:
        assert getattr(exc, "status_code") == 400
        assert getattr(exc, "detail") == "worker_id is required"
    else:
        raise AssertionError("expected 400")


def test_renew_frontier_worker_lease_route_delegates_and_serializes_lease() -> None:
    db = MagicMock()
    now = datetime(2026, 5, 20, 18, 5, tzinfo=UTC)
    row = SimpleNamespace(
        id=7,
        worker_id="worker-a",
        shard_id=3,
        host_partition_id=None,
        lease_generation=4,
        status="active",
        acquired_at=now - timedelta(minutes=1),
        renewed_at=now,
        expires_at=now + timedelta(seconds=30),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        transition_count=2,
        worker_set_hash="workers-hash",
        lease_json={"status": "renewed"},
        created_at=now - timedelta(minutes=1),
        updated_at=now,
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.renew_frontier_worker_lease",
        return_value=row,
    ) as mock_renew:
        result = renew_frontier_worker_lease(
            3,
            {"worker_id": "worker-a", "lease_generation": 4},
            db=db,
        )

    mock_renew.assert_called_once_with(db, shard_id=3, worker_id="worker-a", lease_generation=4)
    assert result["worker_id"] == "worker-a"
    assert result["lease_generation"] == 4
    assert result["lease"] == {"status": "renewed"}


def test_frontier_worker_lease_liveness_profile_route_delegates_limit_and_shard() -> None:
    db = MagicMock()
    expected = {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-profile-v1",
        "source": "frontier_worker_leases",
        "sample_coverage": {"lease_limit": 25, "shard_id": 3},
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_worker_lease_liveness_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_worker_lease_liveness_profile(limit=25, shard_id=3, db=db)

    mock_profile.assert_called_once_with(db, limit=25, shard_id=3)
    assert result is expected


def test_frontier_worker_lease_liveness_alert_profile_route_delegates_thresholds() -> None:
    db = MagicMock()
    expected = {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-alert-profile-v1",
        "source": "frontier_worker_leases",
        "alert_status": "warning",
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_worker_lease_liveness_alert_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_worker_lease_liveness_alert_profile(
            limit=25,
            shard_id=3,
            expiring_soon_warning_threshold=2,
            expiring_soon_critical_threshold=20,
            expired_active_warning_threshold=3,
            expired_active_critical_threshold=30,
            oldest_expired_active_age_warning_seconds=60,
            oldest_expired_active_age_critical_seconds=600,
            db=db,
        )

    mock_profile.assert_called_once_with(
        db,
        limit=25,
        shard_id=3,
        expiring_soon_warning_threshold=2,
        expiring_soon_critical_threshold=20,
        expired_active_warning_threshold=3,
        expired_active_critical_threshold=30,
        oldest_expired_active_age_warning_seconds=60,
        oldest_expired_active_age_critical_seconds=600,
    )
    assert result is expected


def test_frontier_worker_lease_liveness_runbook_profile_route_delegates_thresholds() -> None:
    db = MagicMock()
    expected = {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-runbook-profile-v1",
        "source": "frontier_worker_lease_liveness_alert_profile",
        "runbook_status": "critical",
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_worker_lease_liveness_runbook_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_worker_lease_liveness_runbook_profile(
            limit=25,
            shard_id=3,
            expiring_soon_warning_threshold=2,
            expiring_soon_critical_threshold=20,
            expired_active_warning_threshold=3,
            expired_active_critical_threshold=30,
            oldest_expired_active_age_warning_seconds=60,
            oldest_expired_active_age_critical_seconds=600,
            db=db,
        )

    mock_profile.assert_called_once_with(
        db,
        limit=25,
        shard_id=3,
        expiring_soon_warning_threshold=2,
        expiring_soon_critical_threshold=20,
        expired_active_warning_threshold=3,
        expired_active_critical_threshold=30,
        oldest_expired_active_age_warning_seconds=60,
        oldest_expired_active_age_critical_seconds=600,
    )
    assert result is expected


def test_frontier_worker_lease_liveness_prometheus_metrics_route_delegates_thresholds() -> None:
    db = MagicMock()
    expected = {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-prometheus-metrics-v1",
        "text": "webarchiver_frontier_worker_lease_runbook_status 1\n",
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_worker_lease_liveness_prometheus_metrics",
        return_value=expected,
    ) as mock_profile:
        result = frontier_worker_lease_liveness_prometheus_metrics(
            limit=25,
            shard_id=3,
            expiring_soon_warning_threshold=2,
            expiring_soon_critical_threshold=20,
            expired_active_warning_threshold=3,
            expired_active_critical_threshold=30,
            oldest_expired_active_age_warning_seconds=60,
            oldest_expired_active_age_critical_seconds=600,
            db=db,
        )

    mock_profile.assert_called_once_with(
        db,
        limit=25,
        shard_id=3,
        expiring_soon_warning_threshold=2,
        expiring_soon_critical_threshold=20,
        expired_active_warning_threshold=3,
        expired_active_critical_threshold=30,
        oldest_expired_active_age_warning_seconds=60,
        oldest_expired_active_age_critical_seconds=600,
    )
    assert result is expected


def test_frontier_worker_lease_liveness_prometheus_alert_rules_route_delegates() -> None:
    expected = {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-prometheus-alert-rules-v1",
        "text": "groups: []\n",
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_worker_lease_liveness_prometheus_alert_rules",
        return_value=expected,
    ) as mock_rules:
        result = frontier_worker_lease_liveness_prometheus_alert_rules()

    mock_rules.assert_called_once_with()
    assert result is expected


def test_frontier_worker_lease_liveness_webhook_payload_profile_route_delegates_thresholds() -> None:
    db = MagicMock()
    expected = {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-webhook-payload-profile-v1",
        "delivery_recommended": True,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_worker_lease_liveness_webhook_payload_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_worker_lease_liveness_webhook_payload_profile(
            limit=25,
            shard_id=3,
            min_status="critical",
            expiring_soon_warning_threshold=2,
            expiring_soon_critical_threshold=20,
            expired_active_warning_threshold=3,
            expired_active_critical_threshold=30,
            oldest_expired_active_age_warning_seconds=60,
            oldest_expired_active_age_critical_seconds=600,
            db=db,
        )

    mock_profile.assert_called_once_with(
        db,
        limit=25,
        shard_id=3,
        min_status="critical",
        expiring_soon_warning_threshold=2,
        expiring_soon_critical_threshold=20,
        expired_active_warning_threshold=3,
        expired_active_critical_threshold=30,
        oldest_expired_active_age_warning_seconds=60,
        oldest_expired_active_age_critical_seconds=600,
    )
    assert result is expected


def test_frontier_worker_lease_liveness_profile_route_rejects_invalid_request() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_worker_lease_liveness_profile",
        side_effect=ValueError("limit must be <= 1000"),
    ):
        try:
            frontier_worker_lease_liveness_profile(limit=1001, db=db)
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "limit must be <= 1000"
        else:
            raise AssertionError("expected HTTPException")


def test_frontier_worker_lease_liveness_alert_profile_route_rejects_invalid_request() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_worker_lease_liveness_alert_profile",
        side_effect=ValueError("expired_active_warning_threshold must be <= expired_active_critical_threshold"),
    ):
        try:
            frontier_worker_lease_liveness_alert_profile(limit=25, db=db)
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "expired_active_warning_threshold must be <= expired_active_critical_threshold"
        else:
            raise AssertionError("expected HTTPException")


def test_frontier_worker_lease_liveness_runbook_profile_route_rejects_invalid_request() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_worker_lease_liveness_runbook_profile",
        side_effect=ValueError("oldest_expired_active_age_warning_seconds must be <= oldest_expired_active_age_critical_seconds"),
    ):
        try:
            frontier_worker_lease_liveness_runbook_profile(limit=25, db=db)
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == (
                "oldest_expired_active_age_warning_seconds must be <= "
                "oldest_expired_active_age_critical_seconds"
            )
        else:
            raise AssertionError("expected HTTPException")


def test_frontier_worker_lease_liveness_prometheus_metrics_route_rejects_invalid_request() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_worker_lease_liveness_prometheus_metrics",
        side_effect=ValueError("expiring_soon_warning_threshold must be <= expiring_soon_critical_threshold"),
    ):
        try:
            frontier_worker_lease_liveness_prometheus_metrics(limit=25, db=db)
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "expiring_soon_warning_threshold must be <= expiring_soon_critical_threshold"
        else:
            raise AssertionError("expected HTTPException")


def test_frontier_worker_lease_liveness_webhook_payload_profile_route_rejects_invalid_request() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_worker_lease_liveness_webhook_payload_profile",
        side_effect=ValueError("min_status must be warning or critical"),
    ):
        try:
            frontier_worker_lease_liveness_webhook_payload_profile(limit=25, min_status="ok", db=db)
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "min_status must be warning or critical"
        else:
            raise AssertionError("expected HTTPException")


def test_frontier_worker_tick_route_delegates_and_returns_tick_payload() -> None:
    db = MagicMock()
    tick_payload = {
        "profile": "kubernetes-inspired-frontier-worker-tick-v1",
        "status": "no_claimable_ready_queue_item",
        "worker_id": "worker-a",
        "shard_id": 3,
        "worker_lease_generation": 4,
        "run_next": None,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_worker_tick",
        return_value=tick_payload,
    ) as mock_tick:
        result = frontier_worker_tick(
            {
                "worker_id": "worker-a",
                "shard_id": 3,
                "worker_lease_generation": 4,
                "crawl_job_id": 30,
            },
            db=db,
        )

    mock_tick.assert_called_once_with(
        db,
        worker_id="worker-a",
        shard_id=3,
        worker_lease_generation=4,
        crawl_job_id=30,
    )
    assert result is tick_payload


def test_diagnose_frontier_returns_runtime_projection_payload_without_durable_frontier() -> None:
    db = MagicMock()
    projected = _projected_item(
        frontier_id=4,
        url="https://example.com/page",
        status="queued",
        priority=90,
        reason_tags=("content", "new-candidate"),
        should_render=True,
        attempt_count=1,
        topic_hit_score=63,
        topic_uncertainty_score=30,
        topic_breakdown={"path_match": 25},
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.get_frontier_item",
        return_value=projected,
    ) as mock_get_item, patch("webarchiver.api.routes_frontier.current_budget_score", return_value=77):
        result = diagnose_frontier(4, db=db)

    assert result == {
        "frontier_id": 4,
        "url": "https://example.com/page",
        "status": "queued",
        "eligible_by_time": True,
        "eligible_by_domain": True,
        "budget_score": 77,
        "domain": {
            "apex_hostname": "example.com",
            "success_count": 2,
            "failure_count": 1,
            "crawl_count": 3,
            "cooldown_until": None,
        },
        "full_domain": {
            "id": 6,
            "subdomain": "www",
        },
        "item": {
            "suggested_priority": 90,
            "reason": "content,new-candidate",
            "should_render": True,
            "suppression_hint": None,
            "attempt_count": 1,
            "next_eligible_at": None,
            "source_capture_kind": None,
            "source_capture_id": None,
            "topic_hit_score": 63,
            "topic_uncertainty_score": 30,
            "topic_breakdown": {"path_match": 25},
            **_EMPTY_FRONTIER_STATE_FIELDS,
        },
        "source_capture": {
            "script_id": None,
            "script_path": None,
            "final_url": None,
        },
    }
    mock_get_item.assert_called_once_with(db, 4)


def test_diagnose_frontier_includes_suppression_hint_field() -> None:
    db = MagicMock()
    projected = _projected_item(
        frontier_id=41,
        url="https://example.com/image.png",
        status="suppressed",
        priority=2,
        reason_tags=("asset",),
        should_render=False,
        attempt_count=0,
        suppression_hint="non-html-asset",
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.get_frontier_item",
        return_value=projected,
    ), patch("webarchiver.api.routes_frontier.current_budget_score", return_value=11):
        result = diagnose_frontier(41, db=db)

    assert result["item"] == {
        "suggested_priority": 2,
        "reason": "asset",
        "should_render": False,
        "suppression_hint": "non-html-asset",
        "attempt_count": 0,
        "next_eligible_at": None,
        "source_capture_kind": None,
        "source_capture_id": None,
        "topic_hit_score": 0,
        "topic_uncertainty_score": 100,
        "topic_breakdown": {},
        **_EMPTY_FRONTIER_STATE_FIELDS,
    }


def test_diagnose_frontier_returns_persisted_frontier_state_fields() -> None:
    db = MagicMock()
    retry_after = datetime(2026, 5, 14, 12, 0, tzinfo=UTC)
    next_eligible_at = datetime(2026, 5, 14, 12, 0, tzinfo=UTC)
    last_selected_at = datetime(2026, 5, 14, 11, 30, tzinfo=UTC)
    projected = _projected_item(
        frontier_id=44,
        url="https://example.com/retry",
        status="retry",
        priority=88,
        reason_tags=("content",),
        should_render=True,
        attempt_count=2,
        topic_hit_score=91,
        topic_uncertainty_score=12,
        topic_breakdown={"anchor_match": 44},
        frontier_state=SimpleNamespace(
            retry_after=retry_after,
            revisit_after=None,
            next_eligible_at=next_eligible_at,
            last_selected_at=last_selected_at,
            selected_count=3,
            success_count=1,
            failure_count=2,
        ),
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.get_frontier_item",
        return_value=projected,
    ), patch("webarchiver.api.routes_frontier.current_budget_score", return_value=19):
        result = diagnose_frontier(44, db=db)

    assert result["status"] == "retry"
    assert result["item"]["topic_hit_score"] == 91
    assert result["item"]["topic_uncertainty_score"] == 12
    assert result["item"]["topic_breakdown"] == {"anchor_match": 44}
    assert result["item"]["retry_after"] == "2026-05-14T12:00:00+00:00"
    assert result["item"]["revisit_after"] is None
    assert result["item"]["next_eligible_at"] == "2026-05-14T12:00:00+00:00"
    assert result["item"]["last_selected_at"] == "2026-05-14T11:30:00+00:00"
    assert result["item"]["selected_count"] == 3
    assert result["item"]["success_count"] == 1
    assert result["item"]["failure_count"] == 2


def test_frontier_serializers_default_missing_topic_breakdown_to_empty_dict() -> None:
    db = MagicMock()
    projected = _projected_item(
        frontier_id=42,
        url="https://example.com/no-breakdown",
        status="queued",
        priority=15,
        reason_tags=("content",),
        should_render=False,
        attempt_count=0,
    )
    delattr(projected, "topic_breakdown")

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.project_frontier",
        return_value=[projected],
    ):
        list_result = list_frontier(db=db)
    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.get_frontier_item",
        return_value=projected,
    ), patch("webarchiver.api.routes_frontier.current_budget_score", return_value=11):
        diagnose_result = diagnose_frontier(42, db=db)

    assert list_result["items"][0]["topic_breakdown"] == {}
    assert diagnose_result["item"]["topic_breakdown"] == {}


def test_retry_frontier_returns_recomputed_runtime_status() -> None:
    url_row = Url(
        id=9,
        full_domain_id=1,
        scheme_code=1,
        method_code=1,
        path="/retry-me",
        original_url="https://example.com/retry-me",
        last_attempted_at=datetime.now(UTC),
        last_success_at=None,
        last_capture_id=None,
        last_http_status=500,
        last_error_kind="RuntimeError",
        consecutive_failures=2,
    )
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = url_row
    projected = _projected_item(
        frontier_id=9,
        url=url_row.original_url,
        status="revisit",
        priority=25,
        reason_tags=("content", "revisit-candidate"),
        should_render=True,
        attempt_count=0,
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.get_frontier_item",
        return_value=projected,
    ) as mock_get_item:
        result = retry_frontier(9, db=db)

    assert result == {"frontier_id": 9, "status": "revisit"}
    assert url_row.last_attempted_at is None
    assert url_row.last_http_status is None
    assert url_row.last_error_kind is None
    assert url_row.consecutive_failures == 0
    db.commit.assert_called_once()
    mock_get_item.assert_called_once_with(db, 9)


def test_retry_frontier_resets_persisted_frontier_state() -> None:
    url_row = Url(
        id=10,
        full_domain_id=1,
        scheme_code=1,
        method_code=1,
        path="/retry-state",
        original_url="https://example.com/retry-state",
        last_attempted_at=datetime.now(UTC),
        last_success_at=None,
        last_capture_id=None,
        last_http_status=500,
        last_error_kind="RuntimeError",
        consecutive_failures=2,
    )
    state = TopicFrontierState(
        id=20,
        url_id=10,
        crawl_status="retry",
        priority_score=50,
        topic_score=10,
        uncertainty_score=40,
        suppression_reason="temporary-error",
        retry_after=datetime(2026, 5, 14, 12, 0, tzinfo=UTC),
        revisit_after=datetime(2026, 5, 20, 12, 0, tzinfo=UTC),
        next_eligible_at=datetime(2026, 5, 14, 12, 0, tzinfo=UTC),
    )
    url_query = MagicMock()
    url_query.filter.return_value.one_or_none.return_value = url_row
    state_query = MagicMock()
    state_query.filter.return_value.one_or_none.return_value = state
    db = MagicMock()
    db.query.side_effect = [url_query, state_query]
    projected = _projected_item(
        frontier_id=10,
        url=url_row.original_url,
        status="queued",
        priority=50,
        reason_tags=("manual-retry",),
        should_render=True,
        attempt_count=0,
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.get_frontier_item",
        return_value=projected,
    ):
        result = retry_frontier(10, db=db)

    assert result == {"frontier_id": 10, "status": "queued"}
    assert state.crawl_status == "queued"
    assert state.suppression_reason is None
    assert state.retry_after is None
    assert state.revisit_after is None
    assert state.next_eligible_at is None
    db.commit.assert_called_once()


def test_revisit_frontier_marks_state_for_immediate_revisit() -> None:
    url_row = Url(id=11, full_domain_id=1, scheme_code=1, method_code=1, path="/page", original_url="https://example.com/page")
    state = TopicFrontierState(
        id=21,
        url_id=11,
        crawl_status="queued",
        priority_score=50,
        topic_score=10,
        uncertainty_score=40,
        retry_after=datetime(2026, 5, 14, 12, 0, tzinfo=UTC),
        next_eligible_at=datetime(2026, 5, 14, 12, 0, tzinfo=UTC),
    )
    url_query = MagicMock()
    url_query.filter.return_value.one_or_none.return_value = url_row
    state_query = MagicMock()
    state_query.filter.return_value.one_or_none.return_value = state
    db = MagicMock()
    db.query.side_effect = [url_query, state_query]

    result = revisit_frontier(11, db=db)

    assert result == {"frontier_id": 11, "status": "revisit", "suppression_reason": None}
    assert state.crawl_status == "revisit"
    assert state.retry_after is None
    assert state.revisit_after is None
    assert state.next_eligible_at is None
    assert state.suppression_reason is None
    db.commit.assert_called_once()


def test_retire_frontier_marks_state_retired() -> None:
    url_row = Url(id=12, full_domain_id=1, scheme_code=1, method_code=1, path="/old", original_url="https://example.com/old")
    state = TopicFrontierState(
        id=22,
        url_id=12,
        crawl_status="queued",
        priority_score=50,
        topic_score=10,
        uncertainty_score=40,
        next_eligible_at=datetime(2026, 5, 14, 12, 0, tzinfo=UTC),
    )
    url_query = MagicMock()
    url_query.filter.return_value.one_or_none.return_value = url_row
    state_query = MagicMock()
    state_query.filter.return_value.one_or_none.return_value = state
    db = MagicMock()
    db.query.side_effect = [url_query, state_query]

    result = retire_frontier(12, {"reason": "operator-retired"}, db=db)

    assert result == {"frontier_id": 12, "status": "retired", "suppression_reason": "operator-retired"}
    assert state.crawl_status == "retired"
    assert state.suppression_reason == "operator-retired"
    assert state.next_eligible_at is None
    db.commit.assert_called_once()


def test_suppress_frontier_marks_state_suppressed_with_reason() -> None:
    url_row = Url(id=13, full_domain_id=1, scheme_code=1, method_code=1, path="/calendar", original_url="https://example.com/calendar")
    state = TopicFrontierState(
        id=23,
        url_id=13,
        crawl_status="queued",
        priority_score=50,
        topic_score=10,
        uncertainty_score=40,
        next_eligible_at=datetime(2026, 5, 14, 12, 0, tzinfo=UTC),
    )
    url_query = MagicMock()
    url_query.filter.return_value.one_or_none.return_value = url_row
    state_query = MagicMock()
    state_query.filter.return_value.one_or_none.return_value = state
    db = MagicMock()
    db.query.side_effect = [url_query, state_query]

    result = suppress_frontier(13, {"reason": "calendar-trap"}, db=db)

    assert result == {"frontier_id": 13, "status": "suppressed", "suppression_reason": "calendar-trap"}
    assert state.crawl_status == "suppressed"
    assert state.suppression_reason == "calendar-trap"
    assert state.next_eligible_at is None
    db.commit.assert_called_once()


def test_run_next_frontier_calls_service_without_workspace_id() -> None:
    db = MagicMock()
    expected = {"capture_id": 5}

    with patch("webarchiver.api.routes_frontier.service.run_next_frontier", return_value=expected) as mock_run:
        result = run_next_frontier(db=db)

    assert result == expected
    mock_run.assert_called_once_with(db)


def test_run_next_frontier_passes_selected_proxy_id() -> None:
    db = MagicMock()
    expected = {"capture_id": 5}

    with patch("webarchiver.api.routes_frontier.service.run_next_frontier", return_value=expected) as mock_run:
        result = run_next_frontier({"proxy_id": 8}, db=db)

    assert result == expected
    mock_run.assert_called_once_with(db, proxy_id=8)


def test_run_next_frontier_passes_selected_crawl_job_id() -> None:
    db = MagicMock()
    expected = {"capture_id": 5}

    with patch("webarchiver.api.routes_frontier.service.run_next_frontier", return_value=expected) as mock_run:
        result = run_next_frontier({"crawl_job_id": 12}, db=db)

    assert result == expected
    mock_run.assert_called_once_with(db, crawl_job_id=12)


def test_run_next_frontier_passes_worker_lease_claim_fields() -> None:
    db = MagicMock()
    expected = {"capture_id": 5}

    with patch("webarchiver.api.routes_frontier.service.run_next_frontier", return_value=expected) as mock_run:
        result = run_next_frontier(
            {
                "crawl_job_id": 12,
                "worker_id": "worker-a",
                "worker_lease_generation": 4,
            },
            db=db,
        )

    assert result == expected
    mock_run.assert_called_once_with(
        db,
        crawl_job_id=12,
        worker_id="worker-a",
        worker_lease_generation=4,
    )


def test_run_next_frontier_rejects_unpaired_worker_lease_claim_fields() -> None:
    db = MagicMock()

    try:
        run_next_frontier({"worker_id": "worker-a"}, db=db)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert "worker_lease_generation" in str(exc.detail)
    else:
        raise AssertionError("expected HTTPException")


def test_run_next_frontier_maps_downstream_validation_errors_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.run_next_frontier",
        side_effect=ValueError("worker_lease_generation must be >= 1 when worker_id is provided"),
    ):
        try:
            run_next_frontier(db=db)
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert "worker_lease_generation" in str(exc.detail)
        else:
            raise AssertionError("expected HTTPException")


def test_run_next_frontier_keeps_proxy_lookup_errors_as_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.run_next_frontier",
        side_effect=ValueError("Proxy not found: 8"),
    ):
        try:
            run_next_frontier({"proxy_id": 8}, db=db)
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 404
            assert "Proxy not found" in str(exc.detail)
        else:
            raise AssertionError("expected HTTPException")


def test_frontier_ready_queue_claim_next_rejects_invalid_crawl_job_id_body() -> None:
    db = MagicMock()

    try:
        frontier_ready_queue_claim_next(payload={"crawl_job_id": "abc"}, db=db)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert "crawl_job_id" in str(exc.detail)
    else:
        raise AssertionError("expected HTTPException")


def test_frontier_ready_queue_claim_rejects_invalid_crawl_job_id_body() -> None:
    db = MagicMock()

    try:
        frontier_ready_queue_claim(ready_queue_id=5, payload={"crawl_job_id": "abc"}, db=db)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert "crawl_job_id" in str(exc.detail)
    else:
        raise AssertionError("expected HTTPException")


def test_frontier_ready_queue_run_next_rejects_invalid_crawl_job_id_body() -> None:
    db = MagicMock()

    try:
        frontier_ready_queue_run_next(ready_queue_id=5, payload={"crawl_job_id": "abc"}, db=db)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert "crawl_job_id" in str(exc.detail)
    else:
        raise AssertionError("expected HTTPException")


def test_diagnose_frontier_shows_domain_blocked_state() -> None:
    blocked_until = datetime.now(UTC) + timedelta(minutes=5)
    db = MagicMock()
    projected = _projected_item(
        frontier_id=5,
        url="https://example.com/blocked",
        status="blocked",
        priority=10,
        reason_tags=("other",),
        should_render=False,
        attempt_count=3,
        next_eligible_at=blocked_until,
        eligible_by_domain=False,
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.get_frontier_item",
        return_value=projected,
    ), patch("webarchiver.api.routes_frontier.current_budget_score", return_value=33):
        result = diagnose_frontier(5, db=db)

    assert result["status"] == "blocked"
    assert result["eligible_by_domain"] is False
    assert result["item"]["next_eligible_at"] == blocked_until.isoformat()
    assert result["budget_score"] == 33
