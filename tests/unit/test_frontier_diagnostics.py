from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from webarchiver.api import routes_frontier
from webarchiver.api.routes_frontier import (
    create_crawl_job,
    diagnose_frontier,
    finish_crawl_job,
    frontier_attempts,
    frontier_attempt_cold_export_artifact_fixity_profile,
    host_politeness_token_bucket_plan,
    host_priority_bucket_plan,
    frontier_crawl_trap_pressure_profile,
    frontier_decision_audits,
    frontier_page,
    frontier_host_budgets,
    frontier_cardinality_observation_profile,
    frontier_generate_readiness_profile,
    frontier_host_pacing_profile,
    frontier_jobs,
    frontier_lease_health_profile,
    frontier_learning_events,
    frontier_leases,
    export_frontier_attempt_cold_export_artifact,
    export_frontier_attempt_full_fidelity_cold_export_artifact,
    record_frontier_attempt_cold_export_manifest,
    record_frontier_attempt_cold_export_artifact_fixity,
    frontier_attempt_hot_row_delete_candidate_profile,
    record_frontier_attempt_hot_row_delete_candidates,
    execute_frontier_attempt_hot_row_deletes,
    frontier_attempt_cold_restore_verification_profile,
    frontier_attempt_full_fidelity_cold_restore_verification_profile,
    restore_frontier_attempts_from_full_fidelity_cold_export,
    frontier_attempt_cold_restore_plan,
    frontier_ready_queue_claim,
    frontier_ready_queue_claim_next,
    frontier_checkpoint_recovery_readiness_profile,
    frontier_ready_queue_claim_pressure_profile,
    frontier_ready_queue_single_sql_claim_plan,
    frontier_ready_queue_worker_commit_profile,
    frontier_ready_queue_lag_alert_profile,
    frontier_ready_queue_lag_runbook_profile,
    frontier_ready_queue_lag_prometheus_metrics,
    frontier_ready_queue_lag_prometheus_alert_rules,
    frontier_ready_queue_lag_webhook_payload_profile,
    frontier_ready_queue_lag_notification_enqueue_preview,
    frontier_ready_queue_lag_notification_enqueue,
    frontier_ready_queue_lag_notification_queue_profile,
    claim_next_frontier_ready_queue_lag_notification,
    record_frontier_ready_queue_lag_notification_delivery_result,
    reclaim_expired_frontier_ready_queue_lag_notification_claims,
    frontier_ready_queue_lag_notification_worker_tick,
    frontier_ready_queue_lag_profile,
    frontier_ready_queue_claim_preview,
    frontier_ready_queue_reconcile,
    frontier_ready_queue_run_next,
    frontier_ready_queue_sync,
    frontier_adaptive_refetch_status_profile,
    frontier_service_contract_plan,
    frontier_scope_profile,
    acquire_frontier_worker_lease,
    frontier_worker_lease_liveness_profile,
    frontier_worker_lease_liveness_alert_profile,
    frontier_worker_lease_liveness_runbook_profile,
    frontier_worker_lease_liveness_prometheus_metrics,
    frontier_worker_lease_liveness_prometheus_alert_rules,
    frontier_worker_lease_liveness_webhook_payload_profile,
    frontier_worker_lease_liveness_notification_enqueue_preview,
    frontier_worker_lease_liveness_notification_enqueue,
    frontier_worker_lease_liveness_notification_queue_profile,
    claim_next_frontier_worker_lease_liveness_notification,
    record_frontier_worker_lease_liveness_notification_delivery_result,
    reclaim_expired_frontier_worker_lease_liveness_notification_claims,
    frontier_worker_lease_liveness_notification_worker_tick,
    renew_frontier_lease,
    renew_frontier_worker_lease,
    frontier_topic_calibration_drift_profile,
    url_opic_cash_capacity_plan,
    frontier_url_seen_observation_profile,
    frontier_url_seen_filter_key,
    frontier_worker_lease_plan,
    frontier_worker_rebalance_plan,
    frontier_worker_tick,
    list_frontier,
    pause_crawl_job,
    retire_frontier,
    retry_frontier,
    revisit_frontier,
    resume_crawl_job,
    run_next_frontier,
    sitemap_refresh_capacity_plan,
    suppress_frontier,
    update_host_budget_policy,
    url_attempt_retention_plan,
    url_cardinality_sketch_plan,
    url_checkpoint_recovery_plan,
    url_citus_distribution_plan,
    url_hot_queue_storage_plan,
    url_ready_bucket_scan_plan,
    url_refetch_due_window_plan,
    url_seen_filter_plan,
    url_state_log_compaction_plan,
    url_tiered_seen_filter_plan,
)
from webarchiver.application.frontier import FrontierRunner
from webarchiver.db.models import FrontierAttempt, TopicFrontierState, Url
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
                frontier_lease_id INTEGER,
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


def test_frontier_routes_exist() -> None:
    assert callable(list_frontier)
    assert callable(getattr(routes_frontier, "frontier_summary", None))
    assert callable(frontier_jobs)
    assert callable(create_crawl_job)
    assert callable(pause_crawl_job)
    assert callable(resume_crawl_job)
    assert callable(finish_crawl_job)
    assert callable(frontier_attempts)
    assert callable(frontier_host_budgets)
    assert callable(frontier_cardinality_observation_profile)
    assert callable(frontier_scope_profile)
    assert callable(frontier_crawl_trap_pressure_profile)
    assert callable(frontier_generate_readiness_profile)
    assert callable(frontier_url_seen_observation_profile)
    assert callable(frontier_worker_rebalance_plan)
    assert callable(frontier_worker_lease_plan)
    assert callable(frontier_worker_tick)
    assert callable(frontier_service_contract_plan)
    assert callable(host_politeness_token_bucket_plan)
    assert callable(frontier_learning_events)
    assert callable(frontier_topic_calibration_drift_profile)
    assert callable(frontier_page)
    assert callable(frontier_url_seen_filter_key)
    assert callable(url_seen_filter_plan)
    assert callable(url_tiered_seen_filter_plan)
    assert callable(getattr(routes_frontier, "next_frontier_decision", None))
    assert callable(frontier_decision_audits)
    assert callable(frontier_leases)
    assert callable(frontier_lease_health_profile)
    assert callable(getattr(routes_frontier, "expire_stale_frontier_leases", None))
    assert callable(acquire_frontier_worker_lease)
    assert callable(frontier_worker_lease_liveness_profile)
    assert callable(renew_frontier_worker_lease)
    assert callable(url_hot_queue_storage_plan)
    assert callable(url_citus_distribution_plan)
    assert callable(host_priority_bucket_plan)
    assert callable(url_attempt_retention_plan)
    assert callable(url_state_log_compaction_plan)
    assert callable(url_checkpoint_recovery_plan)
    assert callable(frontier_checkpoint_recovery_readiness_profile)
    assert callable(url_ready_bucket_scan_plan)
    assert callable(url_refetch_due_window_plan)
    assert callable(url_opic_cash_capacity_plan)
    assert callable(frontier_ready_queue_lag_profile)
    assert callable(frontier_ready_queue_worker_commit_profile)
    assert callable(frontier_ready_queue_reconcile)
    assert callable(frontier_adaptive_refetch_status_profile)
    assert callable(diagnose_frontier)
    assert callable(run_next_frontier)
    assert callable(retry_frontier)
    assert callable(revisit_frontier)
    assert callable(retire_frontier)
    assert callable(suppress_frontier)
    assert callable(update_host_budget_policy)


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


def test_frontier_ready_queue_lag_notification_enqueue_preview_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-enqueue-preview-v1",
        "enqueue_recommended": True,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_lag_notification_enqueue_preview",
        return_value=expected,
    ) as mock_preview:
        result = frontier_ready_queue_lag_notification_enqueue_preview(
            target_key="ops-primary",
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
    mock_preview.assert_called_once_with(
        db,
        target_key="ops-primary",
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


def test_frontier_ready_queue_lag_notification_enqueue_preview_route_maps_value_error_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_lag_notification_enqueue_preview",
        side_effect=ValueError("target_key must be a low-cardinality token"),
    ):
        try:
            frontier_ready_queue_lag_notification_enqueue_preview(
                target_key="https://alerts.example.test/frontier-ready-queue",
                db=db,
            )
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "target_key must be a low-cardinality token"
        else:  # pragma: no cover - defensive assertion clarity
            raise AssertionError("expected HTTPException")


def test_frontier_ready_queue_lag_notification_enqueue_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-enqueue-v1",
        "enqueue_result": "enqueued",
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_lag_notification_enqueue",
        return_value=expected,
    ) as mock_enqueue:
        result = frontier_ready_queue_lag_notification_enqueue(
            target_key="ops-primary",
            limit=25,
            shard_id=7,
            min_status="critical",
            max_attempts=4,
            ready_row_sample_count_warning_threshold=2,
            ready_row_sample_count_critical_threshold=10,
            oldest_ready_lag_warning_seconds=120,
            oldest_ready_lag_critical_seconds=600,
            ready_row_sample_truncated_warning_threshold=1,
            ready_row_sample_truncated_critical_threshold=1,
            db=db,
        )

    assert result == expected
    mock_enqueue.assert_called_once_with(
        db,
        target_key="ops-primary",
        limit=25,
        shard_id=7,
        min_status="critical",
        max_attempts=4,
        ready_row_sample_count_warning_threshold=2,
        ready_row_sample_count_critical_threshold=10,
        oldest_ready_lag_warning_seconds=120,
        oldest_ready_lag_critical_seconds=600,
        ready_row_sample_truncated_warning_threshold=1,
        ready_row_sample_truncated_critical_threshold=1,
    )


def test_frontier_ready_queue_lag_notification_enqueue_route_maps_value_error_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_lag_notification_enqueue",
        side_effect=ValueError("max_attempts must be between 1 and 10"),
    ):
        try:
            frontier_ready_queue_lag_notification_enqueue(max_attempts=0, db=db)
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "max_attempts must be between 1 and 10"
        else:  # pragma: no cover - defensive assertion clarity
            raise AssertionError("expected HTTPException")


def test_frontier_ready_queue_lag_notification_queue_profile_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-queue-profile-v1",
        "notification_count": 2,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_lag_notification_queue_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_ready_queue_lag_notification_queue_profile(
            limit=25,
            target_key="ops-primary",
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        target_key="ops-primary",
    )


def test_frontier_ready_queue_lag_notification_queue_profile_route_maps_value_error_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_lag_notification_queue_profile",
        side_effect=ValueError("limit must be between 1 and 10000"),
    ):
        try:
            frontier_ready_queue_lag_notification_queue_profile(limit=0, db=db)
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "limit must be between 1 and 10000"
        else:  # pragma: no cover - defensive assertion clarity
            raise AssertionError("expected HTTPException")


def test_claim_next_frontier_ready_queue_lag_notification_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-claim-next-v1",
        "claim_next_result": "claimed",
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.claim_next_frontier_ready_queue_lag_notification",
        return_value=expected,
    ) as mock_claim:
        result = claim_next_frontier_ready_queue_lag_notification(
            worker_id="frontier-lag-notifier-a",
            target_key="ops-primary",
            visibility_timeout_seconds=120,
            db=db,
        )

    assert result == expected
    mock_claim.assert_called_once_with(
        db,
        worker_id="frontier-lag-notifier-a",
        target_key="ops-primary",
        visibility_timeout_seconds=120,
    )


def test_claim_next_frontier_ready_queue_lag_notification_route_maps_value_error_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.claim_next_frontier_ready_queue_lag_notification",
        side_effect=ValueError("visibility_timeout_seconds must be between 1 and 3600"),
    ):
        try:
            claim_next_frontier_ready_queue_lag_notification(
                worker_id="frontier-lag-notifier-a",
                visibility_timeout_seconds=0,
                db=db,
            )
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "visibility_timeout_seconds must be between 1 and 3600"
        else:  # pragma: no cover - defensive assertion clarity
            raise AssertionError("expected HTTPException")


def test_record_frontier_ready_queue_lag_notification_delivery_result_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-delivery-record-v1",
        "delivery_result": "sent",
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.record_frontier_ready_queue_lag_notification_delivery_result",
        return_value=expected,
    ) as mock_record:
        result = record_frontier_ready_queue_lag_notification_delivery_result(
            901,
            {
                "delivery_result": "sent",
                "http_status": 202,
                "error_kind": "none",
                "retry_delay_seconds": 120,
                "worker_id": "frontier-lag-notifier-a",
                "claim_token": "claim-token",
            },
            db=db,
        )

    assert result == expected
    mock_record.assert_called_once_with(
        db,
        notification_id=901,
        delivery_result="sent",
        http_status=202,
        error_kind="none",
        retry_delay_seconds=120,
        worker_id="frontier-lag-notifier-a",
        claim_token="claim-token",
    )


def test_record_frontier_ready_queue_lag_notification_delivery_result_route_maps_value_error_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.record_frontier_ready_queue_lag_notification_delivery_result",
        side_effect=ValueError("notification not found"),
    ):
        try:
            record_frontier_ready_queue_lag_notification_delivery_result(
                901,
                {"delivery_result": "sent"},
                db=db,
            )
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "notification not found"
        else:  # pragma: no cover - defensive assertion clarity
            raise AssertionError("expected HTTPException")


def test_reclaim_expired_frontier_ready_queue_lag_notification_claims_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-expired-claim-reclaim-v1",
        "reclaimed_count": 1,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.reclaim_expired_frontier_ready_queue_lag_notification_claims",
        return_value=expected,
    ) as mock_reclaim:
        result = reclaim_expired_frontier_ready_queue_lag_notification_claims(
            {
                "limit": 25,
                "retry_delay_seconds": 120,
            },
            db=db,
        )

    assert result == expected
    mock_reclaim.assert_called_once_with(
        db,
        limit=25,
        retry_delay_seconds=120,
    )


def test_reclaim_expired_frontier_ready_queue_lag_notification_claims_route_maps_value_error_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.reclaim_expired_frontier_ready_queue_lag_notification_claims",
        side_effect=ValueError("retry_delay_seconds must be between 0 and 86400"),
    ):
        try:
            reclaim_expired_frontier_ready_queue_lag_notification_claims(
                {"retry_delay_seconds": -1},
                db=db,
            )
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "retry_delay_seconds must be between 0 and 86400"
        else:  # pragma: no cover - defensive assertion clarity
            raise AssertionError("expected HTTPException")


def test_frontier_ready_queue_lag_notification_worker_tick_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "nats-jetstream-inspired-frontier-ready-queue-lag-notification-worker-tick-v1",
        "worker_tick_result": "dry_run_retry_scheduled",
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_lag_notification_worker_tick",
        return_value=expected,
    ) as mock_tick:
        result = frontier_ready_queue_lag_notification_worker_tick(
            {
                "worker_id": "frontier-lag-notifier-a",
                "target_key": "ops-primary",
                "visibility_timeout_seconds": 120,
                "retry_delay_seconds": 45,
                "dry_run": True,
            },
            db=db,
        )

    assert result == expected
    mock_tick.assert_called_once_with(
        db,
        worker_id="frontier-lag-notifier-a",
        target_key="ops-primary",
        visibility_timeout_seconds=120,
        retry_delay_seconds=45,
        dry_run=True,
    )


def test_frontier_ready_queue_lag_notification_worker_tick_route_maps_value_error_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_lag_notification_worker_tick",
        side_effect=ValueError("frontier ready queue lag notification worker only supports dry_run=True"),
    ):
        try:
            frontier_ready_queue_lag_notification_worker_tick(
                {
                    "worker_id": "frontier-lag-notifier-a",
                    "dry_run": False,
                },
                db=db,
            )
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "frontier ready queue lag notification worker only supports dry_run=True"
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


def test_frontier_ready_queue_single_sql_claim_plan_route_delegates_to_runner() -> None:
    expected = {
        "profile": "pgmq-inspired-ready-queue-single-sql-claim-plan-v1",
        "estimated_claim_state_gibibytes": 7.153,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_ready_queue_single_sql_claim_plan",
        return_value=expected,
    ) as mock_plan:
        result = frontier_ready_queue_single_sql_claim_plan(
            expected_ready_row_count=50_000_000,
            expected_claims_per_second=100_000,
            visibility_timeout_seconds=300,
            average_claim_row_bytes=256,
            shard_count=4096,
            worker_count=512,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_ready_row_count=50_000_000,
        expected_claims_per_second=100_000,
        visibility_timeout_seconds=300,
        average_claim_row_bytes=256,
        shard_count=4096,
        worker_count=512,
    )


def test_frontier_ready_queue_single_sql_claim_plan_route_rejects_invalid_request() -> None:
    try:
        frontier_ready_queue_single_sql_claim_plan(expected_ready_row_count=0)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "expected_ready_row_count must be >= 1"
    else:
        raise AssertionError("expected HTTPException")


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


def test_url_seen_filter_plan_returns_compact_capacity_diagnostic() -> None:
    result = url_seen_filter_plan(
        expected_url_count=1_000_000_000,
        false_positive_rate=0.01,
        shard_count=1024,
    )

    assert result["profile"] == "redisbloom-rocksdb-inspired-url-seen-filter-plan-v1"
    assert result["expected_url_count"] == 1_000_000_000
    assert result["false_positive_rate"] == 0.01
    assert result["byte_count"] == 1_198_132_298
    assert result["gibibytes"] == 1.116
    assert result["per_shard"]["expected_url_count"] == 976_563
    assert result["per_shard"]["byte_count"] == 1_170_052
    assert result["limitations"] == [
        "capacity_plan_only",
        "not_url_seen_store",
        "not_runtime_membership_check",
        "false_positive_possible",
        "not_content_seen_fingerprint",
    ]


def test_frontier_tiered_seen_filter_plan_splits_hot_bloom_from_sealed_static_filters() -> None:
    result = frontier_tiered_seen_filter_plan(
        expected_url_count=1_000_000_000,
        hot_mutable_url_count=50_000_000,
        false_positive_rate=0.01,
        shard_count=1024,
        sealed_segment_count=256,
    )

    assert result["profile"] == "ribbon-xor-inspired-frontier-tiered-seen-filter-plan-v1"
    assert result["source"] == "scheduler.url_identity.frontier_tiered_seen_filter_plan"
    assert result["membership_model"] == "hot_mutable_bloom_plus_cold_static_filters"
    assert result["expected_url_count"] == 1_000_000_000
    assert result["hot_mutable_url_count"] == 50_000_000
    assert result["cold_sealed_url_count"] == 950_000_000
    assert result["hash_function_count"] == 7
    assert result["theoretical_lower_bound_bits_per_key"] == 6.644
    assert result["baseline_all_mutable_bloom"]["byte_count"] == 1_198_132_298
    assert result["baseline_all_mutable_bloom"]["shard"]["expected_item_count"] == 976_563
    assert result["hot_mutable_filter"]["byte_count"] == 59_906_615
    assert result["hot_mutable_filter"]["shard"]["expected_item_count"] == 48_829
    ribbon = result["sealed_static_filter_candidates"][0]
    assert ribbon["filter_kind"] == "rocksdb_ribbon"
    assert ribbon["byte_count"] == 830_904_749
    assert ribbon["sealed_segment"]["expected_item_count"] == 3_710_938
    assert ribbon["temporary_construction_memory_hint_bits_per_key"] == 230
    assert result["sealed_static_filter_candidates"][1]["filter_kind"] == "xor"
    assert result["sealed_static_filter_candidates"][2]["filter_kind"] == "binary_fuse"
    assert result["recommended_tier"] == {
        "model": "hot_mutable_bloom_plus_sealed_ribbon_segments",
        "hot_fraction": 0.05,
        "sealed_segment_count": 256,
        "total_byte_count": 890_811_364,
        "gibibytes": 0.83,
        "bytes_saved_vs_all_mutable_bloom": 307_320_934,
        "gibibytes_saved_vs_all_mutable_bloom": 0.286,
        "relative_byte_saving": 0.2565,
        "lifecycle": "append_to_hot_mutable_filter_then_seal_checkpointed_segments_as_static_filters",
    }
    assert result["false_positive_budget"] == {
        "per_million_candidate_urls": 10_000,
        "per_billion_candidate_urls": 10_000_000,
        "requires_authoritative_digest_verification_before_permanent_drop": True,
    }
    assert result["dedupe_boundaries"]["authoritative_store_required"] is True
    assert result["dedupe_boundaries"]["content_seen_fingerprint_separate"] is True
    assert result["limitations"] == [
        "capacity_plan_only",
        "not_url_seen_store",
        "not_runtime_membership_check",
        "not_filter_builder",
        "not_sealed_segment_writer",
        "false_positive_possible",
        "static_filters_require_rebuild_for_new_keys",
        "not_content_seen_fingerprint",
        "raw_urls_not_returned",
    ]


def test_url_tiered_seen_filter_plan_returns_compact_capacity_diagnostic() -> None:
    result = url_tiered_seen_filter_plan(
        expected_url_count=1_000_000_000,
        hot_mutable_url_count=50_000_000,
        false_positive_rate=0.01,
        shard_count=1024,
        sealed_segment_count=256,
    )

    assert result["profile"] == "ribbon-xor-inspired-frontier-tiered-seen-filter-plan-v1"
    assert result["recommended_tier"]["total_byte_count"] == 890_811_364
    assert result["baseline_all_mutable_bloom"]["byte_count"] == 1_198_132_298
    assert result["hot_mutable_filter"]["supports_insertions"] is True
    assert result["sealed_static_filter_candidates"][0]["supports_insertions_after_build"] is False
    assert result["limitations"][-1] == "raw_urls_not_returned"


def test_url_tiered_seen_filter_plan_rejects_invalid_request() -> None:
    try:
        url_tiered_seen_filter_plan(expected_url_count=10, hot_mutable_url_count=11)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "hot_mutable_url_count must be <= expected_url_count"
    else:
        raise AssertionError("expected HTTPException")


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


def test_url_cardinality_sketch_plan_returns_compact_capacity_diagnostic() -> None:
    result = url_cardinality_sketch_plan(
        expected_url_count=1_000_000_000,
        relative_standard_error=0.01,
        shard_count=1024,
    )

    assert result["profile"] == "datasketches-redis-inspired-frontier-cardinality-sketch-plan-v1"
    assert result["expected_url_count"] == 1_000_000_000
    assert result["relative_standard_error"] == 0.01
    assert result["recommended_lg_k"] == 14
    assert result["total"]["datasketches_hll_4_bytes"] == 8_388_608
    assert result["total"]["redis_hyperloglog_bytes"] == 12_582_912
    assert result["limitations"] == [
        "capacity_plan_only",
        "not_runtime_counter",
        "approximate_estimate",
        "not_url_seen_store",
        "not_deduplication_decision",
    ]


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


def test_frontier_worker_rebalance_plan_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "rendezvous-ubicrawler-inspired-frontier-worker-rebalance-plan-v1",
        "sampled_url_count": 4,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_worker_rebalance_plan",
        return_value=expected,
    ) as mock_plan:
        result = frontier_worker_rebalance_plan(
            current_worker_ids="worker-a, worker-b",
            next_worker_ids="worker-a,worker-b,worker-c",
            current_ring_version="workers-2026-05-19",
            next_ring_version="workers-2026-05-20",
            replica_count=3,
            limit=250,
            db=db,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        db,
        limit=250,
        current_worker_ids=["worker-a", "worker-b"],
        next_worker_ids=["worker-a", "worker-b", "worker-c"],
        current_ring_version="workers-2026-05-19",
        next_ring_version="workers-2026-05-20",
        replica_count=3,
    )


def test_url_hot_queue_storage_plan_returns_compact_storage_diagnostic() -> None:
    result = url_hot_queue_storage_plan(
        expected_active_url_count=1_000_000_000,
        expected_attempt_count=1_000_000_000_000,
        shard_count=1024,
    )

    assert result["profile"] == "cassandra-rocksdb-inspired-frontier-hot-queue-storage-plan-v1"
    assert result["storage_model"] == "compact_hot_queue_plus_append_only_attempt_log"
    assert result["expected_active_url_count"] == 1_000_000_000
    assert result["expected_attempt_count"] == 1_000_000_000_000
    assert result["shard_count"] == 1024
    assert result["hot_queue"]["estimated_row_bytes"] == 96
    assert result["hot_queue"]["estimated_bytes"] == 96_000_000_000
    assert result["hot_queue"]["gibibytes"] == 89.407
    assert result["hot_queue"]["per_shard"]["expected_active_url_count"] == 976_563
    assert result["hot_queue"]["per_shard"]["estimated_bytes"] == 93_750_048
    assert result["attempt_log"]["estimated_row_bytes"] == 64
    assert result["attempt_log"]["estimated_bytes"] == 64_000_000_000_000
    assert result["attempt_log"]["tebibytes"] == 58.208
    assert result["ready_row_key"] == {
        "partition_key": ["shard_id", "ready_bucket"],
        "clustering_columns": ["next_eligible_at_ms", "priority_desc", "url_id"],
        "estimated_key_bytes": 32,
    }
    assert result["limitations"] == [
        "capacity_plan_only",
        "not_new_durable_queue",
        "not_runtime_storage_engine",
        "not_attempt_retention_policy",
        "not_raw_url_store",
    ]


def test_url_hot_queue_storage_plan_rejects_invalid_request() -> None:
    try:
        url_hot_queue_storage_plan(expected_active_url_count=0, expected_attempt_count=1, shard_count=1)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "expected_active_url_count must be >= 1"
    else:
        raise AssertionError("expected HTTPException")


def test_frontier_citus_distribution_plan_maps_hot_tables_to_colocated_host_hash() -> None:
    result = frontier_citus_distribution_plan(
        expected_url_count=1_000_000_000,
        expected_attempt_count=100_000_000_000,
        shard_count=1024,
        worker_count=32,
    )

    assert result["profile"] == "citus-inspired-frontier-distribution-plan-v1"
    assert result["source"] == "scheduler.url_identity.frontier_citus_distribution_plan"
    assert result["distribution_model"] == "citus_co_located_frontier_hot_tables_by_host_hash"
    assert result["primary_distribution_column"] == "host_hash_prefix"
    assert result["distributed_tables"] == [
        {
            "table": "urls",
            "distribution_column": "host_hash_prefix",
            "distribution_reason": "host_locality_for_frontier_claim_and_politeness",
            "colocation_group": "frontier_host_locality",
            "estimated_rows": 1_000_000_000,
        },
        {
            "table": "topic_frontier_states",
            "distribution_column": "host_hash_prefix",
            "distribution_reason": "co_locate_url_state_with_ready_queue_and_attempts",
            "colocation_group": "frontier_host_locality",
            "estimated_rows": 1_000_000_000,
        },
        {
            "table": "frontier_ready_queue",
            "distribution_column": "host_hash_prefix",
            "distribution_reason": "claim_ready_rows_next_to_host_budget_and_url_state",
            "colocation_group": "frontier_host_locality",
            "estimated_rows": 1_000_000_000,
        },
        {
            "table": "frontier_attempts",
            "distribution_column": "host_hash_prefix",
            "distribution_reason": "commit_attempts_next_to_url_state_and_worker_claim",
            "colocation_group": "frontier_host_locality",
            "estimated_rows": 100_000_000_000,
        },
    ]
    assert result["reference_table_candidates"] == [
        "topic_scorer_versions",
        "frontier_strategy_versions",
        "route_packages",
        "domain_route_packages",
        "codebooks",
    ]
    assert result["colocation_groups"] == [
        {
            "name": "frontier_host_locality",
            "distribution_column": "host_hash_prefix",
            "tables": ["urls", "topic_frontier_states", "frontier_ready_queue", "frontier_attempts"],
            "local_transaction_goal": "frontier_claim_attempt_commit_without_cross_shard_2pc",
        }
    ]
    assert result["per_shard"] == {"estimated_url_rows": 976_563, "estimated_attempt_rows": 97_656_250}
    assert result["per_worker"] == {
        "estimated_shard_count": 32,
        "estimated_url_rows": 31_250_000,
        "estimated_attempt_rows": 3_125_000_000,
    }
    assert result["query_routing_requirements"] == {
        "frontier_claim_queries_must_include": ["host_hash_prefix", "shard_id"],
        "host_budget_queries_must_include": ["host_hash_prefix", "apex_domain_id"],
        "cross_host_analytics_must_use": "bounded_aggregate_or_materialized_rollup",
        "avoid_broadcast_join": True,
    }
    assert result["rebalance_contract"] == {
        "physical_rebalance_reference": "citus_rebalance_table_shards",
        "logical_worker_rebalance_reference": "frontier_worker_rebalance_plan",
        "hot_host_escape_hatch": "isolate_large_host_to_dedicated_shard_after_review",
    }
    assert result["id_generation_policy"] == {
        "future_hot_tables_should_avoid_bigserial": True,
        "candidate_generators": ["snowflake", "xid", "citus_distributed_sequence"],
    }
    assert result["limitations"] == [
        "capacity_plan_only",
        "not_citus_extension_install",
        "not_distributed_table_migration",
        "not_shard_rebalance_operation",
        "not_application_id_generator",
        "not_cross_shard_foreign_key_validation",
        "not_runtime_query_router",
        "raw_urls_not_returned",
    ]


def test_url_citus_distribution_plan_rejects_invalid_request() -> None:
    try:
        url_citus_distribution_plan(expected_url_count=0, expected_attempt_count=1, shard_count=1, worker_count=1)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "expected_url_count must be >= 1"
    else:
        raise AssertionError("expected HTTPException")


def test_frontier_worker_lease_plan_returns_kubernetes_inspired_compact_shape() -> None:
    result = frontier_worker_lease_plan(
        worker_count=200,
        shard_count=1024,
        host_partition_count=8192,
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
    )

    assert result["profile"] == "kubernetes-inspired-frontier-worker-lease-plan-v1"
    assert result["source"] == "scheduler.url_identity.frontier_worker_lease_plan"
    assert result["coordination_model"] == "worker_shard_lease_with_attempt_embedded_claim_markers"
    assert result["worker_count"] == 200
    assert result["shard_count"] == 1024
    assert result["host_partition_count"] == 8192
    assert result["worker_lease_count"] == 1024
    assert result["estimated_heartbeat_writes_per_second"] == 103
    assert result["lease_record_shape"] == {
        "key": ["shard_id"],
        "value": [
            "worker_id",
            "lease_generation",
            "acquired_at",
            "renewed_at",
            "expires_at",
            "lease_duration_seconds",
            "transition_count",
            "worker_set_hash",
        ],
    }
    assert result["ready_queue_claim_evidence"] == {
        "fields": ["worker_id", "worker_lease_generation", "frontier_lease_id", "frontier_attempt_id"],
        "heartbeat_history_persisted_in_hot_row": False,
    }
    assert result["per_attempt_claim_boundary"] == {
        "table": None,
        "purpose": "url_attempt_visibility_and_result_commit_evidence_embedded_in_attempts_and_ready_queue_claims",
        "removed_table": "frontier_leases",
        "not_replaced_by_worker_lease": True,
    }
    assert result["reclaim_model"]["expired_worker_generation_action"] == "scan_owned_ready_rows_then_validate_attempt_claim_markers"
    assert result["reclaim_model"]["late_result_guard"] == ["frontier_lease_id", "frontier_attempt_id"]
    assert result["limitations"] == [
        "capacity_plan_only",
        "not_runtime_worker_loop",
        "not_worker_liveness_probe",
        "not_frontier_claim",
        "not_exactly_once_commit",
    ]


def test_frontier_worker_lease_plan_rejects_invalid_request() -> None:
    try:
        frontier_worker_lease_plan(worker_count=0, shard_count=1024)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "worker_count must be >= 1"
    else:
        raise AssertionError("expected HTTPException")


def test_frontier_service_contract_plan_sizes_urlfrontier_geturls_seturls_boundary() -> None:
    result = frontier_service_contract_plan(
        expected_fetches_per_second=1000,
        worker_count=10,
        get_urls_batch_size=50,
        average_discovered_urls_per_fetch=3,
        average_get_url_entry_bytes=100,
        average_set_url_event_bytes=80,
        shard_count=8,
    )

    assert result["profile"] == "urlfrontier-inspired-frontier-service-contract-plan-v1"
    assert result["source"] == "scheduler.url_identity.frontier_service_contract_plan"
    assert result["contract_model"] == "frontier_service_pull_geturls_push_seturls"
    assert result["external_reference"] == "crawler_commons_url_frontier_grpc_geturls_seturls"
    assert result["estimated_get_urls_requests_per_second"] == 20
    assert result["estimated_result_events_per_second"] == 1000
    assert result["estimated_discovery_events_per_second"] == 3000
    assert result["estimated_set_urls_events_per_second"] == 4000
    assert result["estimated_get_urls_response_bytes_per_second"] == 100_000
    assert result["estimated_set_urls_request_bytes_per_second"] == 320_000
    assert result["estimated_contract_bytes_per_second"] == 420_000
    assert result["estimated_contract_tebibytes_per_day"] == 0.033
    assert result["per_worker"] == {
        "estimated_fetches_per_second": 100.0,
        "estimated_get_urls_requests_per_second": 2.0,
    }
    assert result["per_shard"] == {
        "estimated_fetches_per_second": 125,
        "estimated_set_urls_events_per_second": 500,
    }
    assert result["operation_contracts"]["get_urls"]["urlfrontier_operation"] == "GetURLs"
    assert result["operation_contracts"]["set_urls"]["urlfrontier_operation"] == "SetURLs"
    assert "POST /api/frontier/worker-tick" in result["operation_contracts"]["get_urls"]["webarchiver_current_boundary"]
    assert "frontier_result_commit" in result["operation_contracts"]["set_urls"]["webarchiver_current_boundary"]
    assert result["raw_url_policy"] == {
        "diagnostic_raw_urls_returned": False,
        "future_runtime_geturls_requires_fetch_url_on_authenticated_worker_channel": True,
        "seturls_diagnostic_uses_digest_or_url_id": True,
    }
    assert result["limitations"] == [
        "capacity_plan_only",
        "contract_plan_only",
        "not_grpc_service",
        "not_urlfrontier_implementation",
        "not_batch_geturls_runtime",
        "not_seturls_ingest_runtime",
        "not_frontier_backend_replacement",
        "not_worker_auth_protocol",
        "raw_urls_not_returned",
    ]


def test_frontier_service_contract_plan_rejects_invalid_request() -> None:
    try:
        frontier_service_contract_plan(expected_fetches_per_second=0)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "expected_fetches_per_second must be >= 1"
    else:
        raise AssertionError("expected HTTPException")


def test_frontier_ready_bucket_scan_plan_estimates_per_bucket_scan_pressure() -> None:
    result = frontier_ready_bucket_scan_plan(
        expected_active_url_count=1_000_000_000,
        ready_window_seconds=86_400,
        ready_bucket_seconds=300,
        shard_count=1024,
        target_page_size=1000,
    )

    assert result["profile"] == "bigtable-cassandra-inspired-frontier-ready-bucket-scan-plan-v1"
    assert result["source"] == "scheduler.url_identity.frontier_ready_bucket_scan_plan"
    assert result["scan_model"] == "bounded_ready_bucket_shard_scan"
    assert result["expected_active_url_count"] == 1_000_000_000
    assert result["ready_window_seconds"] == 86_400
    assert result["ready_bucket_seconds"] == 300
    assert result["ready_bucket_count"] == 288
    assert result["shard_count"] == 1024
    assert result["target_page_size"] == 1000
    assert result["expected_rows_per_ready_bucket_total"] == 3_472_223
    assert result["expected_rows_per_ready_bucket_per_shard"] == 3_391
    assert result["estimated_pages_per_ready_bucket_per_shard"] == 4
    assert result["estimated_bytes_per_ready_bucket_per_shard"] == 325_536
    assert result["scan_pressure"]["status"] == "bounded"
    assert result["scan_pressure"]["reason"] == "estimated_pages_within_target"
    assert result["raw_url_persisted"] is False
    assert result["limitations"] == [
        "capacity_plan_only",
        "uniform_distribution_assumption",
        "not_runtime_queue_scan",
        "not_hotspot_detector",
        "not_worker_lease",
    ]


def test_url_ready_bucket_scan_plan_returns_compact_capacity_diagnostic() -> None:
    result = url_ready_bucket_scan_plan(
        expected_active_url_count=1_000_000_000,
        ready_window_seconds=86_400,
        ready_bucket_seconds=300,
        shard_count=1024,
        target_page_size=1000,
    )

    assert result["profile"] == "bigtable-cassandra-inspired-frontier-ready-bucket-scan-plan-v1"
    assert result["expected_rows_per_ready_bucket_per_shard"] == 3_391
    assert result["estimated_pages_per_ready_bucket_per_shard"] == 4
    assert result["scan_pressure"]["status"] == "bounded"
    assert result["raw_url_persisted"] is False


def test_url_ready_bucket_scan_plan_rejects_invalid_request() -> None:
    try:
        url_ready_bucket_scan_plan(
            expected_active_url_count=1,
            ready_window_seconds=0,
            ready_bucket_seconds=300,
            shard_count=1,
            target_page_size=1000,
        )
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "ready_window_seconds must be >= 1"
    else:
        raise AssertionError("expected HTTPException")


def test_sitemap_refresh_capacity_plan_route_returns_compact_capacity_diagnostic() -> None:
    result = sitemap_refresh_capacity_plan(
        expected_site_count=10_000_000,
        average_root_sitemap_refs_per_site=2.0,
        average_child_sitemaps_per_index=8.0,
        average_url_entries_per_sitemap=5_000,
        refresh_interval_seconds=86_400,
        average_sitemap_fetch_bytes=65_536,
        average_refresh_row_bytes=192,
        shard_count=4096,
        max_index_depth=2,
    )

    assert result["profile"] == "crawler-commons-inspired-sitemap-refresh-capacity-plan-v1"
    assert result["source"] == "scheduler.sitemaps.sitemap_refresh_capacity_plan"
    assert result["estimated_total_sitemap_fetch_count"] == 180_000_000
    assert result["estimated_candidate_url_count_per_refresh"] == 800_000_000_000
    assert result["scheduler_contract"]["index_policy"] == "bounded_same_site_recursive_sitemap_index_refresh"
    assert result["refresh_row_shape"]["raw_candidate_urls_persisted"] is False
    assert "not_recursive_sitemap_runtime" in result["limitations"]
    assert "not_frontier_enqueue" in result["limitations"]


def test_sitemap_refresh_capacity_plan_route_rejects_invalid_request() -> None:
    try:
        sitemap_refresh_capacity_plan(expected_site_count=0)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "expected_site_count must be >= 1"
    else:
        raise AssertionError("expected HTTPException")


def test_frontier_refetch_due_window_plan_sizes_revisit_due_pressure() -> None:
    result = frontier_refetch_due_window_plan(
        expected_revisit_url_count=1_000_000_000,
        due_window_seconds=86_400,
        average_refetch_interval_seconds=604_800,
        ready_bucket_seconds=300,
        shard_count=1024,
        average_due_row_bytes=128,
        target_page_size=1000,
        expected_changed_rate=0.2,
    )

    assert result["profile"] == "nutch-stormcrawler-inspired-frontier-refetch-due-window-plan-v1"
    assert result["source"] == "scheduler.url_identity.frontier_refetch_due_window_plan"
    assert result["refetch_model"] == "crawldb_fetch_time_plus_ready_bucket_due_window"
    assert result["external_references"] == [
        "nutch_fetchschedule_shouldfetch_fetch_time_interval",
        "nutch_adaptive_fetchschedule_changed_notmodified_interval_adjustment",
        "stormcrawler_status_stream_next_fetch_date",
    ]
    assert result["estimated_due_url_count"] == 142_857_143
    assert result["estimated_due_url_fraction"] == 0.142857
    assert result["estimated_refetches_per_second"] == 1653.439
    assert result["estimated_due_index_bytes"] == 18_285_714_304
    assert result["estimated_due_index_gibibytes"] == 17.03
    assert result["estimated_changed_url_count"] == 28_571_428
    assert result["estimated_unchanged_url_count"] == 114_285_715
    assert result["ready_bucket_scan"] == {
        "estimated_due_rows_per_ready_bucket_total": 496_032,
        "estimated_due_rows_per_ready_bucket_per_shard": 485,
        "estimated_pages_per_ready_bucket_per_shard": 1,
        "scan_pressure": {
            "status": "bounded",
            "reason": "estimated_pages_within_target",
            "target_page_size": 1000,
        },
    }
    assert result["per_shard"] == {
        "estimated_due_url_count": 139_509,
        "estimated_due_index_bytes": 17_857_143,
        "estimated_due_index_mibibytes": 17.03,
        "estimated_refetches_per_second": 1.615,
    }
    assert result["adaptive_refetch_state"]["current_due_field"] == "topic_frontier_states.next_eligible_at"
    assert "http_304_not_modified" in result["adaptive_refetch_state"]["future_changed_signal_sources"]
    assert result["due_row_shape"]["raw_url_persisted"] is False
    assert result["runtime_mapping"]["current_tables"] == [
        "topic_frontier_states",
        "frontier_ready_queue",
        "frontier_attempts",
    ]
    assert result["limitations"] == [
        "capacity_plan_only",
        "not_adaptive_fetchschedule_runtime",
        "not_status_stream_runtime",
        "not_runtime_due_window_scanner",
        "not_ready_queue_mutation",
        "not_http_validator",
        "not_content_change_detector",
        "not_frontier_claim",
        "not_worker_lease",
        "raw_urls_not_returned",
        "payload_bytes_not_read",
    ]


def test_url_refetch_due_window_plan_returns_compact_capacity_diagnostic() -> None:
    result = url_refetch_due_window_plan(
        expected_revisit_url_count=1_000_000_000,
        due_window_seconds=86_400,
        average_refetch_interval_seconds=604_800,
        ready_bucket_seconds=300,
        shard_count=1024,
        average_due_row_bytes=128,
        target_page_size=1000,
        expected_changed_rate=0.2,
    )

    assert result["profile"] == "nutch-stormcrawler-inspired-frontier-refetch-due-window-plan-v1"
    assert result["estimated_due_url_count"] == 142_857_143
    assert result["ready_bucket_scan"]["estimated_due_rows_per_ready_bucket_per_shard"] == 485
    assert result["ready_bucket_scan"]["scan_pressure"]["status"] == "bounded"
    assert result["due_row_shape"]["raw_url_persisted"] is False


def test_url_refetch_due_window_plan_rejects_invalid_request() -> None:
    try:
        url_refetch_due_window_plan(expected_revisit_url_count=0)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "expected_revisit_url_count must be >= 1"
    else:
        raise AssertionError("expected HTTPException")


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


def test_frontier_topic_velocity_recrawl_plan_assigns_band_intervals_and_decision_log_size() -> None:
    result = frontier_topic_velocity_recrawl_plan(
        expected_topic_site_pair_count=1_000_000,
        velocity_observation_window_hours=168,
        high_band_fraction=0.05,
        medium_band_fraction=0.20,
        low_band_fraction=0.50,
        high_band_interval_hours=1,
        medium_band_interval_hours=6,
        low_band_interval_hours=24,
        stale_band_interval_hours=168,
        recrawl_decision_row_bytes=128,
        velocity_history_row_bytes=64,
        shard_count=32,
    )

    assert result["profile"] == "ache-crawl4ai-inspired-frontier-topic-velocity-recrawl-plan-v1"
    assert result["source"] == "scheduler.url_identity.frontier_topic_velocity_recrawl_plan"
    assert result["recrawl_model"] == "site_topic_pair_velocity_band_selects_recrawl_interval"
    assert "ache_focused_crawler_topic_relevance" in result["external_references"]
    assert "crawl4ai_topic_driven_crawl_window" in result["external_references"]
    assert result["expected_topic_site_pair_count"] == 1_000_000
    assert result["velocity_observation_window_hours"] == 168

    bands = result["bands"]
    assert bands["high"]["count"] == 50_000
    assert bands["high"]["interval_hours"] == 1
    assert bands["high"]["events_per_day"] == 1_200_000.0
    assert bands["high"]["selection_signal"] == (
        "topic_match_url_count_in_observation_window_above_high_threshold"
    )
    assert bands["medium"]["count"] == 200_000
    assert bands["medium"]["interval_hours"] == 6
    assert bands["medium"]["events_per_day"] == 800_000.0
    assert bands["low"]["count"] == 500_000
    assert bands["low"]["interval_hours"] == 24
    assert bands["low"]["events_per_day"] == 500_000.0
    assert bands["stale"]["count"] == 250_000
    assert bands["stale"]["interval_hours"] == 168
    assert bands["stale"]["fraction"] == 0.25

    assert result["total_recrawl_events_per_day"] == (
        bands["high"]["events_per_day"]
        + bands["medium"]["events_per_day"]
        + bands["low"]["events_per_day"]
        + bands["stale"]["events_per_day"]
    )

    decision_log = result["decision_log"]
    assert decision_log["row_bytes"] == 128
    assert decision_log["bytes_per_day"] > 0
    assert "site_id" in decision_log["row_shape"]
    assert "topic_id" in decision_log["row_shape"]
    assert "selected_band" in decision_log["row_shape"]
    assert "next_recrawl_at" in decision_log["row_shape"]
    assert "topic_velocity_signal_bucket" in decision_log["row_shape"]
    assert decision_log["raw_url_persisted"] is False
    assert decision_log["raw_topic_text_persisted"] is False

    velocity_history = result["velocity_history"]
    assert velocity_history["row_count"] == 1_000_000
    assert velocity_history["row_bytes"] == 64
    assert velocity_history["total_bytes"] == 64_000_000
    assert "topic_match_count_in_window" in velocity_history["row_shape"]
    assert "current_band" in velocity_history["row_shape"]
    assert velocity_history["observation_window_seconds"] == 604_800

    contract = result["topic_velocity_contract"]
    assert contract["additive_to_content_change_adaptive_refetch"] is True
    assert contract["band_chosen_per_site_topic_pair_not_per_url"] is True
    assert contract["band_change_does_not_recrawl_immediately_only_changes_next_interval"] is True
    assert contract["host_budget_and_robots_policy_still_apply"] is True
    assert contract["reviewer_can_pin_band_for_audit"] is True

    complement = result["complement_with"]
    assert complement["frontier_refetch_due_window_plan"].startswith(
        "content_change_adaptive_refetch_band_per_url_remains_orthogonal"
    )
    assert complement["saved_information_yield_plan"].startswith("high_band_pairs_drive_more_ai")
    assert complement["tier_readiness_plan"].startswith("high_band_pairs_more_likely_to_trigger")

    sharding = result["sharding"]
    assert sharding["shard_count"] == 32
    assert sharding["partition_key"] == "site_id_plus_topic_id_hash"

    limitations = result["limitations"]
    assert "capacity_plan_only" in limitations
    assert "not_runtime_band_selector" in limitations
    assert "not_runtime_recrawl_executor" in limitations
    assert "not_velocity_history_writer" in limitations
    assert "not_decision_log_writer" in limitations
    assert "not_topic_frontier_state_mutation" in limitations
    assert "not_replacement_for_content_change_adaptive_refetch" in limitations
    assert "raw_urls_not_returned" in limitations
    assert "raw_topic_text_not_returned" in limitations


def test_frontier_topic_velocity_recrawl_plan_rejects_invalid_inputs() -> None:
    invalid_kwargs = [
        {"expected_topic_site_pair_count": 0},
        {"velocity_observation_window_hours": 0},
        {"high_band_fraction": -0.1},
        {"medium_band_fraction": 1.5},
        {"low_band_fraction": 1.5},
        {"high_band_fraction": 0.6, "medium_band_fraction": 0.5},
        {"high_band_interval_hours": 0},
        {"medium_band_interval_hours": 0},
        {"low_band_interval_hours": 0},
        {"stale_band_interval_hours": 0},
        {"high_band_interval_hours": 100, "medium_band_interval_hours": 10},
        {"recrawl_decision_row_bytes": 0},
        {"velocity_history_row_bytes": 0},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            frontier_topic_velocity_recrawl_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_frontier_topic_velocity_recrawl_plan_route_delegates_to_helper(monkeypatch) -> None:
    expected = {"profile": "ache-crawl4ai-inspired-frontier-topic-velocity-recrawl-plan-v1"}

    captured: dict[str, object] = {}

    def fake_plan(**kwargs):
        captured.update(kwargs)
        return expected

    monkeypatch.setattr(
        "webarchiver.api.routes_frontier.frontier_topic_velocity_recrawl_plan",
        fake_plan,
    )

    result = routes_frontier.url_topic_velocity_recrawl_plan(
        expected_topic_site_pair_count=10_000_000,
        velocity_observation_window_hours=168,
        high_band_fraction=0.05,
        medium_band_fraction=0.20,
        low_band_fraction=0.50,
        high_band_interval_hours=1,
        medium_band_interval_hours=6,
        low_band_interval_hours=24,
        stale_band_interval_hours=168,
        recrawl_decision_row_bytes=128,
        velocity_history_row_bytes=64,
        shard_count=1024,
    )

    assert result == expected
    assert captured == {
        "expected_topic_site_pair_count": 10_000_000,
        "velocity_observation_window_hours": 168,
        "high_band_fraction": 0.05,
        "medium_band_fraction": 0.20,
        "low_band_fraction": 0.50,
        "high_band_interval_hours": 1,
        "medium_band_interval_hours": 6,
        "low_band_interval_hours": 24,
        "stale_band_interval_hours": 168,
        "recrawl_decision_row_bytes": 128,
        "velocity_history_row_bytes": 64,
        "shard_count": 1024,
    }


def test_frontier_topic_velocity_recrawl_plan_route_rejects_invalid_inputs(monkeypatch) -> None:
    def fake_plan(**_kwargs):
        raise ValueError("band intervals must be non-decreasing: high <= medium <= low <= stale")

    monkeypatch.setattr(
        "webarchiver.api.routes_frontier.frontier_topic_velocity_recrawl_plan",
        fake_plan,
    )

    try:
        routes_frontier.url_topic_velocity_recrawl_plan(
            high_band_interval_hours=100,
            medium_band_interval_hours=10,
        )
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail.startswith("band intervals must be non-decreasing")
    else:
        raise AssertionError("expected HTTPException")


def test_frontier_exploration_bandit_plan_sizes_logged_bandit_and_arm_reward_history() -> None:
    result = frontier_exploration_bandit_plan(
        expected_frontier_decision_count_per_day=1_000_000,
        exploration_arm_count=6,
        initial_exploration_rate=0.20,
        exploration_rate_decay_per_week=0.95,
        exploration_window_weeks=4,
        logged_bandit_row_bytes=96,
        arm_reward_history_row_bytes=64,
        shard_count=32,
    )

    assert result["profile"] == "open-bandit-vowpal-wabbit-inspired-frontier-exploration-bandit-plan-v1"
    assert result["source"] == "scheduler.url_identity.frontier_exploration_bandit_plan"
    assert result["bandit_model"] == (
        "epsilon_greedy_decaying_off_policy_logged_bandit_over_strategy_descriptor_arms"
    )
    assert "open_bandit_pipeline_action_cost_propensity_logged_feedback" in result["external_references"]
    assert "vowpal_wabbit_contextual_bandit_warm_start" in result["external_references"]
    assert result["expected_frontier_decision_count_per_day"] == 1_000_000
    assert result["exploration_arm_count"] == 6
    arm_kinds = result["exploration_arm_kinds"]
    assert "bfs_breadth_first" in arm_kinds
    assert "best_first_by_topic_score" in arm_kinds
    assert "best_first_by_branch_yield" in arm_kinds
    assert "best_first_by_opic_cash" in arm_kinds

    logged = result["logged_bandit_layer"]
    assert logged["row_bytes"] == 96
    assert logged["rows_per_day"] == 1_000_000
    assert logged["bytes_per_day"] == 96_000_000
    assert logged["bytes_per_week"] == 672_000_000
    assert "selected_arm_id" in logged["row_shape"]
    assert "propensity_bucket" in logged["row_shape"]
    assert "observed_reward_bucket" in logged["row_shape"]
    assert "context_bucket_topic_score_and_host_band" in logged["row_shape"]
    assert logged["raw_url_persisted"] is False
    assert logged["raw_arm_definition_persisted"] is False

    rewards = result["arm_reward_history"]
    assert rewards["row_bytes"] == 64
    assert rewards["rows_per_week"] == 6 * 7 * 32
    assert rewards["bytes_per_week"] == 6 * 7 * 32 * 64
    assert "arm_id" in rewards["row_shape"]
    assert "selected_count_bucket" in rewards["row_shape"]
    assert "average_reward_bucket" in rewards["row_shape"]
    assert "exploration_rate_bucket" in rewards["row_shape"]
    assert rewards["aggregation_kind"] == (
        "per_arm_per_day_per_shard_bucketed_counts_and_rewards"
    )

    schedule = result["exploration_rate_schedule"]
    assert len(schedule) == 4
    assert schedule[0]["week"] == 0
    assert schedule[0]["exploration_rate"] == 0.2
    assert schedule[1]["exploration_rate"] == round(0.2 * 0.95, 6)
    assert schedule[3]["exploration_rate"] == round(0.2 * 0.95**3, 6)
    assert all(0 <= entry["exploration_rate"] <= 1 for entry in schedule)
    assert all(
        round(entry["exploration_rate"] + entry["exploitation_rate"], 6) == 1
        for entry in schedule
    )

    contract = result["bandit_contract"]
    assert contract["exploration_is_epsilon_greedy_decaying_weekly"] is True
    assert contract["exploitation_is_top_arm_by_average_reward_within_context"] is True
    assert contract["promotion_to_new_default_strategy_descriptor_requires_reviewer_approval"] is True
    assert contract["off_policy_evaluation_uses_propensity_score"] is True
    assert contract["arm_set_is_versioned_no_destructive_arm_removal"] is True
    assert contract["reward_signal_combines_topic_yield_and_capture_acceptance_and_revisit_pressure"] is True
    assert contract["host_budget_and_robots_policy_still_apply_per_decision"] is True

    complement = result["complement_with"]
    assert complement["frontier_ranking_feedback_readiness_profile"].startswith(
        "ranking_feedback_observation_is_used_as_reward_signal"
    )
    assert complement["topic_velocity_recrawl_plan"].startswith(
        "topic_velocity_band_is_a_context_feature"
    )
    assert complement["frontier_opic_cash_capacity_plan"].endswith("best_first_by_opic_cash")
    assert complement["frontier_reward_training_snapshot_manifest_plan"].startswith(
        "manifest_plan_governs_exporting_this_logged_bandit"
    )

    sharding = result["sharding"]
    assert sharding["shard_count"] == 32
    assert sharding["partition_key"] == "decision_day_plus_shard_id"
    assert sharding["logged_bandit_bytes_per_shard_per_day"] > 0

    limitations = result["limitations"]
    assert "capacity_plan_only" in limitations
    assert "contract_plan_only" in limitations
    assert "not_runtime_arm_selector" in limitations
    assert "not_runtime_reward_writer" in limitations
    assert "not_runtime_policy_executor" in limitations
    assert "not_off_policy_evaluation_runtime" in limitations
    assert "not_strategy_descriptor_promotion_decision" in limitations
    assert "raw_urls_not_returned" in limitations
    assert "raw_arm_definition_not_returned" in limitations
    assert "raw_reward_signal_not_returned" in limitations
    assert "raw_context_features_not_returned" in limitations


def test_frontier_exploration_bandit_plan_rejects_invalid_inputs() -> None:
    invalid_kwargs = [
        {"expected_frontier_decision_count_per_day": 0},
        {"exploration_arm_count": 1},
        {"initial_exploration_rate": 0},
        {"initial_exploration_rate": 1.5},
        {"exploration_rate_decay_per_week": 0},
        {"exploration_rate_decay_per_week": 1.5},
        {"exploration_window_weeks": 0},
        {"logged_bandit_row_bytes": 0},
        {"arm_reward_history_row_bytes": 0},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            frontier_exploration_bandit_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_frontier_exploration_bandit_plan_route_delegates_to_helper(monkeypatch) -> None:
    expected = {"profile": "open-bandit-vowpal-wabbit-inspired-frontier-exploration-bandit-plan-v1"}

    captured: dict[str, object] = {}

    def fake_plan(**kwargs):
        captured.update(kwargs)
        return expected

    monkeypatch.setattr(
        "webarchiver.api.routes_frontier.frontier_exploration_bandit_plan",
        fake_plan,
    )

    result = routes_frontier.url_exploration_bandit_plan(
        expected_frontier_decision_count_per_day=1_000_000_000,
        exploration_arm_count=6,
        initial_exploration_rate=0.20,
        exploration_rate_decay_per_week=0.95,
        exploration_window_weeks=52,
        logged_bandit_row_bytes=96,
        arm_reward_history_row_bytes=64,
        shard_count=1024,
    )

    assert result == expected
    assert captured == {
        "expected_frontier_decision_count_per_day": 1_000_000_000,
        "exploration_arm_count": 6,
        "initial_exploration_rate": 0.20,
        "exploration_rate_decay_per_week": 0.95,
        "exploration_window_weeks": 52,
        "logged_bandit_row_bytes": 96,
        "arm_reward_history_row_bytes": 64,
        "shard_count": 1024,
    }


def test_frontier_exploration_bandit_plan_route_rejects_invalid_inputs(monkeypatch) -> None:
    def fake_plan(**_kwargs):
        raise ValueError("exploration_arm_count must be >= 2")

    monkeypatch.setattr(
        "webarchiver.api.routes_frontier.frontier_exploration_bandit_plan",
        fake_plan,
    )

    try:
        routes_frontier.url_exploration_bandit_plan(exploration_arm_count=1)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "exploration_arm_count must be >= 2"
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


def test_frontier_opic_cash_capacity_plan_sizes_compact_online_importance_state() -> None:
    result = frontier_opic_cash_capacity_plan(
        expected_url_count=1_000_000_000,
        expected_fetches_per_day=100_000_000,
        average_outlinks_per_fetch=40,
        average_cash_state_row_bytes=96,
        average_propagation_event_row_bytes=64,
        propagation_event_retention_days=3,
        cash_priority_bucket_count=64,
        shard_count=4096,
        target_updates_per_second_per_shard=500,
    )

    assert result == {
        "profile": "opic-nutch-inspired-frontier-cash-capacity-plan-v1",
        "source": "scheduler.url_identity.frontier_opic_cash_capacity_plan",
        "importance_model": "online_page_importance_cash_state_without_link_matrix",
        "external_references": [
            "opic_adaptive_online_page_importance_computation",
            "apache_nutch_opicscoringfilter",
        ],
        "expected_url_count": 1_000_000_000,
        "expected_fetches_per_day": 100_000_000,
        "average_outlinks_per_fetch": 40,
        "estimated_daily_propagation_event_count": 4_000_000_000,
        "propagation_event_retention_days": 3,
        "estimated_retained_propagation_event_count": 12_000_000_000,
        "cash_priority_bucket_count": 64,
        "estimated_priority_bucket_row_count": 262_144,
        "storage_estimate": {
            "average_cash_state_row_bytes": 96,
            "estimated_cash_state_bytes": 96_000_000_000,
            "average_propagation_event_row_bytes": 64,
            "estimated_propagation_event_bytes": 768_000_000_000,
            "average_priority_bucket_row_bytes": 64,
            "estimated_priority_bucket_bytes": 16_777_216,
            "estimated_total_bytes": 864_016_777_216,
            "estimated_total_gibibytes": 804.678,
        },
        "sharding": {
            "shard_count": 4096,
            "partition_key": "target_url_id_hash",
            "estimated_cash_state_rows_per_shard": 244_141,
            "estimated_propagation_events_per_shard_per_day": 976_563,
            "estimated_updates_per_second": 46_296.296,
            "estimated_updates_per_second_per_shard": 11.303,
            "target_updates_per_second_per_shard": 500,
            "update_pressure": {"status": "bounded", "reason": "estimated_updates_within_target"},
        },
        "cash_state_row_shape": {
            "keys": ["url_id", "opic_shard_id"],
            "values": [
                "opic_cash_fixed_point",
                "cash_bucket",
                "last_cash_update_day",
                "last_distributed_fetch_id",
                "incoming_update_count_bucket",
                "topic_score_bucket",
                "priority_score_bucket",
            ],
            "raw_url_persisted": False,
            "raw_page_text_persisted": False,
            "outlink_list_persisted": False,
        },
        "propagation_event_shape": {
            "keys": ["source_fetch_day", "target_url_id", "source_url_id_hash_prefix"],
            "values": [
                "distributed_cash_delta_fixed_point",
                "source_outlink_count_bucket",
                "source_topic_score_bucket",
                "source_capture_status_bucket",
            ],
            "raw_source_url_persisted": False,
            "raw_target_url_persisted": False,
            "anchor_text_persisted": False,
        },
        "scheduling_contract": {
            "importance_signal": "opic_cash_bucket_as_additive_priority_feature",
            "selection_boundary": "future_feature_only_before_manual_strategy_activation",
            "priority_integration": "manual_strategy_descriptor_weight_required",
            "topic_score_boundary": "opic_cash_never_overrides_topic_suppression_or_host_budget",
        },
        "runtime_mapping": {
            "current_sources": [
                "topic_link_edges",
                "topic_link_observations",
                "frontier_attempts",
                "topic_frontier_states",
                "frontier_ready_queue",
            ],
            "current_gaps": [
                "opic_cash_not_persisted",
                "outlink_cash_delta_not_materialized",
                "priority_formula_does_not_include_opic_cash",
                "no_adaptive_opic_window_runtime",
            ],
        },
        "limitations": [
            "capacity_plan_only",
            "contract_plan_only",
            "not_runtime_opic_scoring_filter",
            "not_cash_propagation_job",
            "not_priority_mutation",
            "not_full_link_matrix_store",
            "not_pagerank_batch_job",
            "not_frontier_claim",
            "not_crawler_execution",
            "not_strategy_activation",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
            "outlink_lists_not_returned",
        ],
    }


def test_url_opic_cash_capacity_plan_returns_compact_capacity_diagnostic() -> None:
    result = routes_frontier.url_opic_cash_capacity_plan(
        expected_url_count=1_000_000_000,
        expected_fetches_per_day=100_000_000,
        average_outlinks_per_fetch=40,
        average_cash_state_row_bytes=96,
        average_propagation_event_row_bytes=64,
        propagation_event_retention_days=3,
        cash_priority_bucket_count=64,
        shard_count=4096,
        target_updates_per_second_per_shard=500,
    )

    assert result["profile"] == "opic-nutch-inspired-frontier-cash-capacity-plan-v1"
    assert result["importance_model"] == "online_page_importance_cash_state_without_link_matrix"
    assert result["estimated_daily_propagation_event_count"] == 4_000_000_000
    assert result["sharding"]["estimated_updates_per_second_per_shard"] == 11.303
    assert result["cash_state_row_shape"]["raw_url_persisted"] is False
    assert result["propagation_event_shape"]["raw_target_url_persisted"] is False


def test_url_opic_cash_capacity_plan_rejects_invalid_request() -> None:
    try:
        routes_frontier.url_opic_cash_capacity_plan(expected_url_count=0)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "expected_url_count must be >= 1"
    else:
        raise AssertionError("expected HTTPException")


def test_frontier_host_priority_bucket_plan_estimates_compact_host_topic_priority_rows() -> None:
    result = frontier_host_priority_bucket_plan(
        expected_host_count=10_000_000,
        topic_bucket_count=16,
        priority_bucket_count=20,
        active_bucket_fraction=0.25,
        average_bucket_row_bytes=128,
        shard_count=4096,
    )

    assert result == {
        "profile": "ubicrawler-cassandra-inspired-host-priority-bucket-plan-v1",
        "source": "scheduler.url_identity.frontier_host_priority_bucket_plan",
        "bucket_model": "compact_host_topic_priority_bucket_index",
        "expected_host_count": 10_000_000,
        "topic_bucket_count": 16,
        "priority_bucket_count": 20,
        "candidate_bucket_count": 3_200_000_000,
        "active_bucket_fraction": 0.25,
        "estimated_active_bucket_count": 800_000_000,
        "average_bucket_row_bytes": 128,
        "estimated_bucket_bytes": 102_400_000_000,
        "estimated_bucket_gibibytes": 95.367,
        "sharding": {
            "shard_count": 4096,
            "partition_key": "host_hash_plus_topic_bucket",
            "estimated_rows_per_shard": 195_313,
            "estimated_bytes_per_shard": 25_000_064,
            "estimated_mibibytes_per_shard": 23.842,
        },
        "bucket_row_shape": {
            "keys": ["host_hash_prefix", "topic_bucket", "priority_bucket", "ready_bucket"],
            "values": [
                "estimated_url_count",
                "max_topic_score_bucket",
                "next_eligible_at_bucket",
                "host_budget_status",
            ],
            "raw_url_persisted": False,
            "raw_page_text_persisted": False,
        },
        "selection_boundaries": {
            "primary_scan": "host_topic_priority_bucket_then_ready_row_lookup",
            "host_budget_gate": "host_budget_status_checked_before_claim",
            "topic_gate": "topic_bucket_from_active_scorer_score_bucket",
            "fallback": "bounded_ready_bucket_scan_when_bucket_index_missing",
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_priority_queue",
            "not_runtime_queue_scan",
            "not_host_budget_update",
            "not_frontier_claim",
            "not_crawler_execution",
            "not_worker_lease",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
        ],
    }


def test_host_priority_bucket_plan_returns_compact_capacity_diagnostic() -> None:
    result = host_priority_bucket_plan(
        expected_host_count=10_000_000,
        topic_bucket_count=16,
        priority_bucket_count=20,
        active_bucket_fraction=0.25,
        average_bucket_row_bytes=128,
        shard_count=4096,
    )

    assert result["profile"] == "ubicrawler-cassandra-inspired-host-priority-bucket-plan-v1"
    assert result["bucket_model"] == "compact_host_topic_priority_bucket_index"
    assert result["estimated_active_bucket_count"] == 800_000_000
    assert result["sharding"]["estimated_rows_per_shard"] == 195_313
    assert result["bucket_row_shape"]["raw_url_persisted"] is False
    assert result["bucket_row_shape"]["raw_page_text_persisted"] is False


def test_host_priority_bucket_plan_rejects_invalid_request() -> None:
    try:
        host_priority_bucket_plan(expected_host_count=0)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "expected_host_count must be >= 1"
    else:
        raise AssertionError("expected HTTPException")


def test_frontier_host_politeness_token_bucket_plan_sizes_host_slot_state() -> None:
    result = frontier_host_politeness_token_bucket_plan(
        expected_active_host_count=1000,
        expected_fetches_per_second=200,
        target_concurrency_per_host=2.0,
        minimum_delay_ms=500,
        average_latency_ms=1000,
        max_tokens_per_host=3,
        average_state_row_bytes=100,
        shard_count=8,
        refill_interval_seconds=50,
    )

    assert result["profile"] == "scrapy-heritrix-bubing-inspired-host-politeness-token-bucket-plan-v1"
    assert result["source"] == "scheduler.url_identity.frontier_host_politeness_token_bucket_plan"
    assert result["pacing_model"] == "host_slot_token_bucket_with_lazy_refill"
    assert result["external_references"] == [
        "scrapy_autothrottle_download_slots",
        "heritrix_politeness_delay",
        "crawler4j_politeness_delay",
        "bubing_per_host_politeness_frontier",
        "mercator_front_back_queue_host_politeness",
    ]
    assert result["estimated_latency_limited_fetches_per_host_per_second"] == 2.0
    assert result["estimated_delay_limited_fetches_per_host_per_second"] == 2.0
    assert result["estimated_effective_fetches_per_host_per_second"] == 2.0
    assert result["estimated_required_concurrently_fetchable_hosts"] == 100
    assert result["estimated_required_host_coverage_fraction"] == 0.1
    assert result["estimated_host_state_bytes"] == 100_000
    assert result["estimated_token_debits_per_second"] == 200
    assert result["estimated_lazy_refill_evaluations_per_second"] == 200
    assert result["periodic_refill_anti_pattern"] == {
        "estimated_events_per_second_if_periodic": 20,
        "recommendation": "use_lazy_refill_on_claim_or_host_state_read",
    }
    assert result["estimated_claim_state_bytes_per_second"] == 40_000
    assert result["estimated_claim_state_tebibytes_per_day"] == 0.003
    assert result["per_shard"] == {
        "shard_count": 8,
        "estimated_host_state_rows": 125,
        "estimated_fetches_per_second": 25,
        "estimated_claim_state_bytes_per_second": 5000,
    }
    assert result["state_row_shape"]["raw_host_persisted"] is False
    assert result["state_row_shape"]["raw_url_persisted"] is False
    assert result["runtime_mapping"]["current_runtime_tables"] == [
        "host_budget_states",
        "apex_domains",
        "frontier_ready_queue",
    ]
    assert result["limitations"] == [
        "capacity_plan_only",
        "not_runtime_token_bucket",
        "not_autothrottle_controller",
        "not_host_budget_mutation",
        "not_ready_queue_claim_gate",
        "not_robots_fetcher",
        "not_worker_lease",
        "raw_hosts_not_returned",
        "raw_urls_not_returned",
    ]


def test_host_politeness_token_bucket_plan_returns_capacity_diagnostic() -> None:
    result = host_politeness_token_bucket_plan(
        expected_active_host_count=1000,
        expected_fetches_per_second=200,
        target_concurrency_per_host=2.0,
        minimum_delay_ms=500,
        average_latency_ms=1000,
        max_tokens_per_host=3,
        average_state_row_bytes=100,
        shard_count=8,
        refill_interval_seconds=50,
    )

    assert result["profile"] == "scrapy-heritrix-bubing-inspired-host-politeness-token-bucket-plan-v1"
    assert result["pacing_model"] == "host_slot_token_bucket_with_lazy_refill"
    assert result["estimated_required_concurrently_fetchable_hosts"] == 100
    assert result["per_shard"]["estimated_host_state_rows"] == 125
    assert result["state_row_shape"]["raw_host_persisted"] is False
    assert result["state_row_shape"]["raw_url_persisted"] is False


def test_host_politeness_token_bucket_plan_rejects_invalid_request() -> None:
    try:
        host_politeness_token_bucket_plan(expected_active_host_count=0)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "expected_active_host_count must be >= 1"
    else:
        raise AssertionError("expected HTTPException")


def test_url_attempt_retention_plan_splits_hot_rows_from_columnar_exports() -> None:
    result = url_attempt_retention_plan(
        expected_attempt_count=1_000_000_000_000,
        retention_horizon_days=365,
        hot_retention_days=14,
        shard_count=1024,
        audit_sample_rate=0.001,
    )

    assert result["profile"] == "parquet-iceberg-inspired-frontier-attempt-retention-plan-v1"
    assert result["retention_model"] == "hot_attempt_rows_plus_columnar_cold_exports"
    assert result["expected_attempt_count"] == 1_000_000_000_000
    assert result["daily_attempt_count"] == 2_739_726_028
    assert result["hot_retention_days"] == 14
    assert result["hot_attempt_rows"]["retained_attempt_count"] == 38_356_164_392
    assert result["hot_attempt_rows"]["estimated_row_bytes"] == 64
    assert result["hot_attempt_rows"]["estimated_bytes"] == 2_454_794_521_088
    assert result["hot_attempt_rows"]["tebibytes"] == 2.233
    assert result["cold_columnar_exports"]["estimated_columnar_row_bytes"] == 24
    assert result["cold_columnar_exports"]["estimated_bytes"] == 24_000_000_000_000
    assert result["cold_columnar_exports"]["tebibytes"] == 21.828
    assert result["cold_columnar_exports"]["partition_spec"] == ["attempt_day", "shard_id"]
    assert result["hot_attempt_compaction"] == {
        "profile": "scylladb-cassandra-inspired-hot-attempt-compaction-policy-v1",
        "storage_hint": "time_window_compaction_with_ttl",
        "time_window_days": 1,
        "ttl_days": 14,
        "estimated_active_time_windows": 14,
        "estimated_attempts_per_time_window": 2_739_726_028,
        "estimated_attempts_per_time_window_per_shard": 2_675_514,
        "partition_key": ["attempt_day", "shard_id"],
        "clustering_columns": ["attempted_at", "attempt_id"],
        "compaction_goal": "drop_expired_time_windows_without_row_by_row_delete",
    }
    assert result["timescaledb_hot_store"] == {
        "profile": "timescaledb-inspired-frontier-attempt-hot-store-plan-v1",
        "storage_hint": "hypertable_with_compressed_chunks",
        "hypertable": {
            "table": "frontier_attempts",
            "time_column": "created_at",
            "chunk_time_interval_days": 1,
            "estimated_active_chunk_count": 14,
            "estimated_attempts_per_chunk": 2_739_726_028,
        },
        "compression_policy": {
            "compress_after_days": 7,
            "estimated_uncompressed_chunk_count": 7,
            "estimated_compressed_chunk_count": 7,
            "assumed_compression_ratio": "10:1",
            "estimated_compressed_row_bytes": 7,
        },
        "retention_policy": {"drop_after_days": 14, "retention_boundary": "hot_attempt_rows_only"},
        "reorder_policy": {
            "index_hint": ["apex_domain_id", "created_at DESC"],
            "goal": "host_recent_attempts_sequential_read",
        },
        "estimated_hot_store_bytes_after_compression": 1_361_643_835_916,
        "estimated_hot_store_tebibytes_after_compression": 1.238,
        "extension_required": "timescaledb",
        "extension_installed_by_plan": False,
    }
    assert result["continuous_aggregate_plan"] == {
        "profile": "timescaledb-inspired-frontier-attempt-continuous-aggregate-plan-v1",
        "materialized_views": [
            {
                "name": "host_attempt_hourly_v1",
                "bucket": "1 hour",
                "group_by": ["hour", "apex_domain_id"],
                "metrics": ["attempt_count", "success_count", "failure_count", "mean_duration_ms"],
            },
            {
                "name": "topic_label_daily_v1",
                "bucket": "1 day",
                "group_by": ["day", "topic_label"],
                "metrics": ["attempt_count", "topic_hit_count", "saved_information_hit_count"],
            },
            {
                "name": "scorer_version_daily_kpi_v1",
                "bucket": "1 day",
                "group_by": ["day", "scorer_version"],
                "metrics": ["attempt_count", "topic_hit_rate", "capture_success_rate"],
            },
        ],
        "scorecard_query_model": "read_hourly_or_daily_buckets_instead_of_attempt_rows",
        "real_time_aggregate": True,
    }
    assert result["audit_sampling"]["sample_rate"] == 0.001
    assert result["audit_sampling"]["retained_audit_event_count"] == 1_000_000_000
    assert result["limitations"] == [
        "capacity_plan_only",
        "not_runtime_export_job",
        "not_runtime_compaction_policy",
        "not_timescaledb_extension_install",
        "not_hypertable_migration",
        "not_continuous_aggregate_creation",
        "not_retention_enforcement",
        "not_legal_hold_policy",
        "not_lossless_raw_audit_store",
    ]


def test_url_attempt_retention_plan_rejects_invalid_request() -> None:
    try:
        url_attempt_retention_plan(
            expected_attempt_count=1,
            retention_horizon_days=0,
            hot_retention_days=1,
            shard_count=1,
            audit_sample_rate=0.001,
        )
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "retention_horizon_days must be >= 1"
    else:
        raise AssertionError("expected HTTPException")


def test_frontier_state_log_compaction_plan_sizes_keyed_latest_state_without_raw_urls() -> None:
    result = frontier_state_log_compaction_plan(
        expected_frontier_url_count=1_000_000_000,
        expected_state_update_count=100_000_000_000,
        uncompacted_head_fraction=0.02,
        tombstone_fraction=0.05,
        shard_count=1024,
    )

    assert result["profile"] == "kafka-inspired-frontier-state-log-compaction-plan-v1"
    assert result["source"] == "scheduler.url_identity.frontier_state_log_compaction_plan"
    assert result["state_model"] == "keyed_compacted_latest_frontier_state_plus_uncompacted_update_head"
    assert result["expected_frontier_url_count"] == 1_000_000_000
    assert result["expected_state_update_count"] == 100_000_000_000
    assert result["latest_state_snapshot"]["estimated_row_bytes"] == 96
    assert result["latest_state_snapshot"]["estimated_bytes"] == 96_000_000_000
    assert result["latest_state_snapshot"]["gibibytes"] == 89.407
    assert result["uncompacted_update_head"]["retained_update_count"] == 2_000_000_000
    assert result["uncompacted_update_head"]["estimated_bytes"] == 128_000_000_000
    assert result["uncompacted_update_head"]["gibibytes"] == 119.209
    assert result["tombstones"]["estimated_tombstone_count"] == 50_000_000
    assert result["tombstones"]["estimated_bytes"] == 1_600_000_000
    assert result["partitioning"]["partition_key"] == "url_id_hash"
    assert result["partitioning"]["per_shard_frontier_url_count"] == 976_563
    assert result["compaction_policy"]["cleanup_policy"] == "compact"
    assert result["compaction_policy"]["key_fields"] == ["url_id"]
    assert result["raw_url_persisted"] is False
    assert result["limitations"] == [
        "capacity_plan_only",
        "not_runtime_log",
        "not_exactly_once_guarantee",
        "not_attempt_history_store",
        "not_raw_url_store",
    ]


def test_url_state_log_compaction_plan_returns_compact_capacity_diagnostic() -> None:
    result = url_state_log_compaction_plan(
        expected_frontier_url_count=1_000_000_000,
        expected_state_update_count=100_000_000_000,
        uncompacted_head_fraction=0.02,
        tombstone_fraction=0.05,
        shard_count=1024,
    )

    assert result["profile"] == "kafka-inspired-frontier-state-log-compaction-plan-v1"
    assert result["latest_state_snapshot"]["estimated_bytes"] == 96_000_000_000
    assert result["uncompacted_update_head"]["retained_update_count"] == 2_000_000_000
    assert result["tombstones"]["estimated_tombstone_count"] == 50_000_000
    assert result["raw_url_persisted"] is False


def test_frontier_checkpoint_recovery_plan_sizes_snapshot_and_replay_tail() -> None:
    result = frontier_checkpoint_recovery_plan(
        expected_frontier_url_count=1_000_000_000,
        expected_state_update_rate_per_second=1_000_000,
        checkpoint_interval_seconds=60,
        recovery_replay_seconds=300,
        shard_count=1024,
    )

    assert result["profile"] == "flink-kafka-inspired-frontier-checkpoint-recovery-plan-v1"
    assert result["source"] == "scheduler.url_identity.frontier_checkpoint_recovery_plan"
    assert result["recovery_model"] == "periodic_checkpoint_plus_bounded_replay_tail"
    assert result["expected_frontier_url_count"] == 1_000_000_000
    assert result["expected_state_update_rate_per_second"] == 1_000_000
    assert result["checkpoint_interval_seconds"] == 60
    assert result["recovery_replay_seconds"] == 300
    assert result["shard_count"] == 1024
    assert result["checkpoint_snapshot"]["estimated_row_bytes"] == 96
    assert result["checkpoint_snapshot"]["estimated_bytes"] == 96_000_000_000
    assert result["checkpoint_snapshot"]["gibibytes"] == 89.407
    assert result["checkpoint_snapshot"]["per_shard"]["frontier_url_count"] == 976_563
    assert result["checkpoint_delta"]["update_count_per_checkpoint"] == 60_000_000
    assert result["checkpoint_delta"]["estimated_bytes_per_checkpoint"] == 3_840_000_000
    assert result["checkpoint_delta"]["gibibytes_per_checkpoint"] == 3.576
    assert result["recovery_replay_tail"]["update_count"] == 300_000_000
    assert result["recovery_replay_tail"]["estimated_bytes"] == 19_200_000_000
    assert result["recovery_replay_tail"]["gibibytes"] == 17.881
    assert result["recovery_replay_tail"]["per_shard"]["update_count"] == 292_969
    assert result["recovery_replay_tail"]["per_shard"]["estimated_bytes"] == 18_750_016
    assert result["raw_url_persisted"] is False
    assert result["limitations"] == [
        "capacity_plan_only",
        "not_runtime_checkpoint",
        "not_worker_lease",
        "not_exactly_once_guarantee",
        "not_failure_detector",
        "not_raw_url_store",
    ]


def test_url_checkpoint_recovery_plan_returns_compact_capacity_diagnostic() -> None:
    result = url_checkpoint_recovery_plan(
        expected_frontier_url_count=1_000_000_000,
        expected_state_update_rate_per_second=1_000_000,
        checkpoint_interval_seconds=60,
        recovery_replay_seconds=300,
        shard_count=1024,
    )

    assert result["profile"] == "flink-kafka-inspired-frontier-checkpoint-recovery-plan-v1"
    assert result["checkpoint_snapshot"]["estimated_bytes"] == 96_000_000_000
    assert result["checkpoint_delta"]["update_count_per_checkpoint"] == 60_000_000
    assert result["recovery_replay_tail"]["update_count"] == 300_000_000
    assert result["raw_url_persisted"] is False


def test_url_checkpoint_recovery_plan_rejects_invalid_request() -> None:
    try:
        url_checkpoint_recovery_plan(
            expected_frontier_url_count=1,
            expected_state_update_rate_per_second=0,
            checkpoint_interval_seconds=60,
            recovery_replay_seconds=300,
            shard_count=1,
        )
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "expected_state_update_rate_per_second must be >= 1"
    else:
        raise AssertionError("expected HTTPException")


def test_url_state_log_compaction_plan_rejects_invalid_request() -> None:
    try:
        url_state_log_compaction_plan(
            expected_frontier_url_count=1,
            expected_state_update_count=1,
            uncompacted_head_fraction=1,
            tombstone_fraction=0.05,
            shard_count=1,
        )
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "uncompacted_head_fraction must be greater than 0 and less than 1"
    else:
        raise AssertionError("expected HTTPException")


def test_url_cardinality_sketch_plan_rejects_invalid_request() -> None:
    try:
        url_cardinality_sketch_plan(expected_url_count=1, relative_standard_error=1, shard_count=1)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "relative_standard_error must be greater than 0 and less than 1"
    else:
        raise AssertionError("expected HTTPException")


def test_url_seen_filter_plan_rejects_invalid_request() -> None:
    try:
        url_seen_filter_plan(expected_url_count=0, false_positive_rate=0.01, shard_count=1)
    except routes_frontier.HTTPException as exc:
        assert exc.status_code == 400
        assert exc.detail == "expected_url_count must be >= 1"
    else:
        raise AssertionError("expected HTTPException")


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


def test_frontier_decision_audits_returns_recent_persisted_decisions() -> None:
    created_at = datetime(2026, 5, 12, 9, 30, tzinfo=UTC)
    row = SimpleNamespace(
        id=10,
        decision_kind="run_next",
        status="captured",
        reason="selected",
        selected_url_id=4,
        selected_url="https://example.com/page",
        selected_status="queued",
        decision_json={"selected": {"frontier_id": 4}},
        counts_json={"total": 1, "eligible": 1, "blocked": 0, "suppressed": 0},
        result_json={"capture_id": 44, "capture_kind": "get"},
        created_at=created_at,
    )
    query = MagicMock()
    query.order_by.return_value.limit.return_value.all.return_value = [row]
    db = MagicMock()
    db.query.return_value = query

    result = frontier_decision_audits(db=db)

    assert result == {
        "items": [
            {
                "id": 10,
                "decision_kind": "run_next",
                "status": "captured",
                "reason": "selected",
                "selected_url_id": 4,
                "selected_url": "https://example.com/page",
                "selected_status": "queued",
                "decision": {"selected": {"frontier_id": 4}},
                "counts": {"total": 1, "eligible": 1, "blocked": 0, "suppressed": 0},
                "result": {"capture_id": 44, "capture_kind": "get"},
                "created_at": "2026-05-12T09:30:00+00:00",
            }
        ]
    }


def test_frontier_decision_audits_reads_embedded_attempt_audits_with_real_session() -> None:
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

        result = frontier_decision_audits(db=db)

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


def test_frontier_leases_returns_recent_persisted_leases() -> None:
    created_at = datetime(2026, 5, 12, 9, 30, tzinfo=UTC)
    finished_at = datetime(2026, 5, 12, 9, 31, tzinfo=UTC)
    expires_at = datetime(2026, 5, 12, 9, 40, tzinfo=UTC)
    row = SimpleNamespace(
        id=12,
        url_id=4,
        url="https://example.com/page",
        lease_token="abc123",
        status="completed",
        expires_at=expires_at,
        finished_at=finished_at,
        result_json={"capture_id": 44, "capture_kind": "get"},
        created_at=created_at,
    )
    query = MagicMock()
    query.order_by.return_value.limit.return_value.all.return_value = [row]
    db = MagicMock()
    db.query.return_value = query

    result = frontier_leases(db=db)

    assert result == {
        "items": [
            {
                "id": 12,
                "url_id": 4,
                "url": "https://example.com/page",
                "lease_token": "abc123",
                "status": "completed",
                "expires_at": "2026-05-12T09:40:00+00:00",
                "finished_at": "2026-05-12T09:31:00+00:00",
                "result": {"capture_id": 44, "capture_kind": "get"},
                "created_at": "2026-05-12T09:30:00+00:00",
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
        frontier_lease_id=17,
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
        "frontier_lease_id": 17,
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
        "profile": "frontier-attempt-cold-export-artifact-write-v1",
        "ledger_status": "artifact_exported",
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
        "profile": "frontier-attempt-full-fidelity-cold-export-artifact-write-v1",
        "ledger_status": "full_fidelity_artifact_exported",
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


def test_frontier_attempt_cold_restore_plan_route_delegates_limit() -> None:
    db = MagicMock()
    expected = {"profile": "frontier-attempt-cold-restore-plan-v1"}

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_attempt_cold_restore_plan",
        return_value=expected,
    ) as mock_plan:
        result = frontier_attempt_cold_restore_plan(limit=25, db=db)

    mock_plan.assert_called_once_with(db, limit=25)
    assert result is expected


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


def test_frontier_lease_health_profile_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "bullmq-sqs-inspired-frontier-lease-health-profile-v1",
        "sampled_lease_count": 3,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_lease_health_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_lease_health_profile(limit=25, db=db)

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


def test_expire_stale_frontier_leases_returns_marked_expired_leases() -> None:
    db = MagicMock()
    expire_stale_frontier_leases = getattr(routes_frontier, "expire_stale_frontier_leases", None)
    assert callable(expire_stale_frontier_leases)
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
        result_json={"status": "expired", "reason": "lease_expired"},
        created_at=created_at,
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.expire_stale_leases",
        return_value=[row],
    ) as mock_expire:
        result = expire_stale_frontier_leases(db=db)

    mock_expire.assert_called_once_with(db)
    assert result == {
        "expired_count": 1,
        "items": [
            {
                "id": 12,
                "url_id": 4,
                "url": "https://example.com/page",
                "lease_token": "expired-token",
                "status": "expired",
                "expires_at": "2026-05-12T09:50:00+00:00",
                "finished_at": "2026-05-12T10:00:00+00:00",
                "result": {"status": "expired", "reason": "lease_expired"},
                "created_at": "2026-05-12T09:40:00+00:00",
            }
        ],
    }


def test_renew_frontier_lease_route_delegates_with_token_and_serializes_lease() -> None:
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
        "webarchiver.api.routes_frontier.service.frontier_runner.renew_frontier_lease",
        return_value=row,
    ) as mock_renew:
        result = renew_frontier_lease(12, {"lease_token": "active-token"}, db=db)

    mock_renew.assert_called_once_with(db, lease_id=12, lease_token="active-token")
    assert result == {
        "id": 12,
        "url_id": 4,
        "url": "https://example.com/page",
        "lease_token": "active-token",
        "status": "claimed",
        "expires_at": "2026-05-12T10:10:00+00:00",
        "finished_at": None,
        "result": {"status": "renewed", "renewed_at": "2026-05-12T10:00:00+00:00"},
        "created_at": "2026-05-12T09:40:00+00:00",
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


def test_frontier_worker_lease_liveness_notification_enqueue_preview_route_delegates_thresholds() -> None:
    db = MagicMock()
    expected = {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-enqueue-preview-v1",
        "enqueue_recommended": True,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_worker_lease_liveness_notification_enqueue_preview",
        return_value=expected,
    ) as mock_profile:
        result = frontier_worker_lease_liveness_notification_enqueue_preview(
            target_key="ops-primary",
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
        target_key="ops-primary",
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


def test_frontier_worker_lease_liveness_notification_enqueue_route_delegates_thresholds() -> None:
    db = MagicMock()
    expected = {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-enqueue-v1",
        "enqueue_result": "enqueued",
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_worker_lease_liveness_notification_enqueue",
        return_value=expected,
    ) as mock_enqueue:
        result = frontier_worker_lease_liveness_notification_enqueue(
            target_key="ops-primary",
            limit=25,
            shard_id=3,
            min_status="critical",
            max_attempts=4,
            expiring_soon_warning_threshold=2,
            expiring_soon_critical_threshold=20,
            expired_active_warning_threshold=3,
            expired_active_critical_threshold=30,
            oldest_expired_active_age_warning_seconds=60,
            oldest_expired_active_age_critical_seconds=600,
            db=db,
        )

    mock_enqueue.assert_called_once_with(
        db,
        target_key="ops-primary",
        limit=25,
        shard_id=3,
        min_status="critical",
        max_attempts=4,
        expiring_soon_warning_threshold=2,
        expiring_soon_critical_threshold=20,
        expired_active_warning_threshold=3,
        expired_active_critical_threshold=30,
        oldest_expired_active_age_warning_seconds=60,
        oldest_expired_active_age_critical_seconds=600,
    )
    assert result is expected


def test_frontier_worker_lease_liveness_notification_queue_profile_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-queue-profile-v1",
        "notification_count": 1,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_worker_lease_liveness_notification_queue_profile",
        return_value=expected,
    ) as mock_profile:
        result = frontier_worker_lease_liveness_notification_queue_profile(
            limit=25,
            target_key="ops-primary",
            db=db,
        )

    mock_profile.assert_called_once_with(
        db,
        limit=25,
        target_key="ops-primary",
    )
    assert result is expected


def test_claim_next_frontier_worker_lease_liveness_notification_route_delegates_inputs() -> None:
    db = MagicMock()
    expected = {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-claim-next-v1",
        "claim_next_result": "claimed",
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.claim_next_frontier_worker_lease_liveness_notification",
        return_value=expected,
    ) as mock_claim:
        result = claim_next_frontier_worker_lease_liveness_notification(
            worker_id="liveness-notifier-a",
            target_key="ops-primary",
            visibility_timeout_seconds=120,
            db=db,
        )

    mock_claim.assert_called_once_with(
        db,
        worker_id="liveness-notifier-a",
        target_key="ops-primary",
        visibility_timeout_seconds=120,
    )
    assert result is expected


def test_claim_next_frontier_worker_lease_liveness_notification_route_rejects_invalid_request() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.claim_next_frontier_worker_lease_liveness_notification",
        side_effect=ValueError("visibility_timeout_seconds must be between 1 and 3600"),
    ):
        try:
            claim_next_frontier_worker_lease_liveness_notification(
                worker_id="liveness-notifier-a",
                visibility_timeout_seconds=0,
                db=db,
            )
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "visibility_timeout_seconds must be between 1 and 3600"
        else:
            raise AssertionError("expected HTTPException")


def test_record_frontier_worker_lease_liveness_notification_delivery_result_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-delivery-record-v1",
        "delivery_result": "sent",
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.record_frontier_worker_lease_liveness_notification_delivery_result",
        return_value=expected,
    ) as mock_record:
        result = record_frontier_worker_lease_liveness_notification_delivery_result(
            902,
            {
                "delivery_result": "sent",
                "http_status": 202,
                "error_kind": "none",
                "retry_delay_seconds": 120,
                "worker_id": "frontier-liveness-notifier-a",
                "claim_token": "claim-token",
            },
            db=db,
        )

    assert result == expected
    mock_record.assert_called_once_with(
        db,
        notification_id=902,
        delivery_result="sent",
        http_status=202,
        error_kind="none",
        retry_delay_seconds=120,
        worker_id="frontier-liveness-notifier-a",
        claim_token="claim-token",
    )


def test_record_frontier_worker_lease_liveness_notification_delivery_result_route_maps_value_error_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.record_frontier_worker_lease_liveness_notification_delivery_result",
        side_effect=ValueError("notification not found"),
    ):
        try:
            record_frontier_worker_lease_liveness_notification_delivery_result(
                902,
                {"delivery_result": "sent"},
                db=db,
            )
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "notification not found"
        else:
            raise AssertionError("expected HTTPException")


def test_reclaim_expired_frontier_worker_lease_liveness_notification_claims_route_delegates_inputs() -> None:
    db = MagicMock()
    expected = {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-expired-claim-reclaim-v1",
        "processed_count": 1,
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.reclaim_expired_frontier_worker_lease_liveness_notification_claims",
        return_value=expected,
    ) as mock_reclaim:
        result = reclaim_expired_frontier_worker_lease_liveness_notification_claims(
            {"limit": 25, "retry_delay_seconds": 120},
            db=db,
        )

    assert result == expected
    mock_reclaim.assert_called_once_with(
        db,
        limit=25,
        retry_delay_seconds=120,
    )


def test_reclaim_expired_frontier_worker_lease_liveness_notification_claims_route_maps_value_error_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.reclaim_expired_frontier_worker_lease_liveness_notification_claims",
        side_effect=ValueError("retry_delay_seconds must be between 0 and 86400"),
    ):
        try:
            reclaim_expired_frontier_worker_lease_liveness_notification_claims(
                {"retry_delay_seconds": -1},
                db=db,
            )
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "retry_delay_seconds must be between 0 and 86400"
        else:
            raise AssertionError("expected HTTPException")


def test_frontier_worker_lease_liveness_notification_worker_tick_route_delegates_to_runner() -> None:
    db = MagicMock()
    expected = {
        "profile": "kubernetes-inspired-frontier-worker-lease-liveness-notification-worker-tick-v1",
        "worker_tick_result": "dry_run_retry_scheduled",
    }

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_worker_lease_liveness_notification_worker_tick",
        return_value=expected,
    ) as mock_tick:
        result = frontier_worker_lease_liveness_notification_worker_tick(
            {
                "worker_id": "frontier-liveness-notifier-a",
                "target_key": "ops-primary",
                "visibility_timeout_seconds": 120,
                "retry_delay_seconds": 45,
                "dry_run": True,
            },
            db=db,
        )

    assert result == expected
    mock_tick.assert_called_once_with(
        db,
        worker_id="frontier-liveness-notifier-a",
        target_key="ops-primary",
        visibility_timeout_seconds=120,
        retry_delay_seconds=45,
        dry_run=True,
    )


def test_frontier_worker_lease_liveness_notification_worker_tick_route_maps_value_error_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_worker_lease_liveness_notification_worker_tick",
        side_effect=ValueError("frontier worker lease liveness notification worker only supports dry_run=True"),
    ):
        try:
            frontier_worker_lease_liveness_notification_worker_tick(
                {
                    "worker_id": "frontier-liveness-notifier-a",
                    "dry_run": False,
                },
                db=db,
            )
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "frontier worker lease liveness notification worker only supports dry_run=True"
        else:
            raise AssertionError("expected HTTPException")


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


def test_frontier_worker_lease_liveness_notification_enqueue_preview_route_rejects_invalid_request() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.frontier_worker_lease_liveness_notification_enqueue_preview",
        side_effect=ValueError("target_key must be a low-cardinality token"),
    ):
        try:
            frontier_worker_lease_liveness_notification_enqueue_preview(
                target_key="https://alerts.example.test/frontier",
                db=db,
            )
        except routes_frontier.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "target_key must be a low-cardinality token"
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
