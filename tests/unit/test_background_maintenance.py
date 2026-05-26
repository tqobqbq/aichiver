"""Tests for the FastAPI background maintenance service.

A long-running web archiver cannot rely on operators hitting maintenance
endpoints by hand. Stale frontier leases need to be reclaimed so worker
crashes don't permanently hold ``HostBudgetState.in_flight_count`` capacity,
and the ready queue needs periodic projection sync as new URLs land. This
test suite pins the contract for the in-process background loop that drives
those tasks.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import ANY, MagicMock

import pytest
from sqlalchemy import text

from webarchiver.api.background_maintenance import (
    BackgroundMaintenanceConfig,
    BackgroundMaintenanceService,
    BackgroundWorkerTickAssignment,
)
from webarchiver.db.session import build_session_factory


def _make_service(
    *,
    frontier_runner: MagicMock | None = None,
    topic_learning_service: MagicMock | None = None,
    generated_site_crawler_service: MagicMock | None = None,
    generated_script_run_service: MagicMock | None = None,
    search_index_coverage_repair_fn: MagicMock | None = None,
    search_index_work_item_reclaim_fn: MagicMock | None = None,
    search_index_worker_lease_expire_stale_fn: MagicMock | None = None,
    search_index_worker_fleet_recommendation_record_fn: MagicMock | None = None,
    search_index_worker_fleet_target_record_fn: MagicMock | None = None,
    search_index_worker_fleet_target_reclaim_fn: MagicMock | None = None,
    **overrides,
) -> BackgroundMaintenanceService:
    runner = frontier_runner or MagicMock()
    session = MagicMock()
    session_factory = MagicMock(return_value=session)
    config = BackgroundMaintenanceConfig(**{
        "enabled": True,
        "lease_reclaim_interval_seconds": 0.01,
        "lease_reclaim_batch_size": 50,
        "ready_queue_sync_interval_seconds": 0.01,
        "ready_queue_sync_batch_size": 75,
        "frontier_worker_tick_interval_seconds": 0.01,
        "frontier_attempt_cold_export_manifest_interval_seconds": 0.01,
        "frontier_attempt_cold_export_artifact_interval_seconds": 0.01,
        **overrides,
    })
    return BackgroundMaintenanceService(
        frontier_runner=runner,
        topic_learning_service=topic_learning_service,
        generated_site_crawler_service=generated_site_crawler_service,
        generated_script_run_service=generated_script_run_service,
        search_index_coverage_repair_fn=search_index_coverage_repair_fn or MagicMock(),
        search_index_work_item_reclaim_fn=search_index_work_item_reclaim_fn or MagicMock(),
        search_index_worker_lease_expire_stale_fn=search_index_worker_lease_expire_stale_fn or MagicMock(),
        search_index_worker_fleet_recommendation_record_fn=(
            search_index_worker_fleet_recommendation_record_fn or MagicMock()
        ),
        search_index_worker_fleet_target_record_fn=search_index_worker_fleet_target_record_fn or MagicMock(),
        search_index_worker_fleet_target_reclaim_fn=search_index_worker_fleet_target_reclaim_fn or MagicMock(),
        session_factory=session_factory,
        config=config,
    )


def test_tick_lease_reclaim_calls_expire_stale_leases_and_closes_session() -> None:
    runner = MagicMock()
    service = _make_service(frontier_runner=runner)

    service.tick_lease_reclaim()

    runner.expire_stale_leases.assert_called_once()
    session = service._session_factory.return_value
    session.close.assert_called_once()
    args, kwargs = runner.expire_stale_leases.call_args
    assert args[0] is session
    assert kwargs == {"limit": 50}


def test_tick_lease_reclaim_swallows_exceptions_and_closes_session() -> None:
    """A transient DB error must not crash the background loop."""

    runner = MagicMock()
    runner.expire_stale_leases.side_effect = RuntimeError("transient db hiccup")
    service = _make_service(frontier_runner=runner)

    # Must not raise.
    service.tick_lease_reclaim()

    session = service._session_factory.return_value
    session.close.assert_called_once()


def test_tick_lease_reclaim_records_last_error_on_failure() -> None:
    runner = MagicMock()
    runner.expire_stale_leases.side_effect = RuntimeError("planned failure")
    service = _make_service(frontier_runner=runner)

    service.tick_lease_reclaim()

    snapshot = service.status_snapshot()
    assert snapshot["lease_reclaim"]["last_error"] == "RuntimeError: planned failure"
    assert snapshot["lease_reclaim"]["tick_count"] == 1
    session = service._session_factory.return_value
    session.rollback.assert_called_once()


def test_tick_lease_reclaim_records_session_factory_error_without_raising() -> None:
    runner = MagicMock()
    session_factory = MagicMock(side_effect=RuntimeError("pool exhausted"))
    service = BackgroundMaintenanceService(
        frontier_runner=runner,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True),
    )

    service.tick_lease_reclaim()

    runner.expire_stale_leases.assert_not_called()
    snapshot = service.status_snapshot()
    assert snapshot["lease_reclaim"]["last_error"] == "RuntimeError: pool exhausted"
    assert snapshot["lease_reclaim"]["tick_count"] == 1


def test_tick_lease_reclaim_skips_when_advisory_lock_is_busy() -> None:
    runner = MagicMock()
    lock_result = MagicMock()
    lock_result.scalar_one.return_value = False
    session = MagicMock()
    session.execute.return_value = lock_result
    session_factory = MagicMock(return_value=session)
    service = BackgroundMaintenanceService(
        frontier_runner=runner,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True, advisory_locks_enabled=True),
    )

    service.tick_lease_reclaim()

    runner.expire_stale_leases.assert_not_called()
    session.close.assert_called_once()
    session.rollback.assert_called_once()
    lock_sql = str(session.execute.call_args.args[0])
    assert "pg_try_advisory_xact_lock" in lock_sql
    snapshot = service.status_snapshot()["lease_reclaim"]
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None
    assert snapshot["advisory_lock"]["enabled"] is True
    assert snapshot["advisory_lock"]["skipped_count"] == 1
    assert snapshot["advisory_lock"]["last_acquired"] is False
    assert snapshot["advisory_lock"]["last_key"] == "background-maintenance:lease-reclaim"


def test_tick_lease_reclaim_releases_acquired_advisory_lock() -> None:
    runner = MagicMock()
    lock_result = MagicMock()
    lock_result.scalar_one.return_value = True
    lock_session = MagicMock()
    lock_session.execute.return_value = lock_result
    work_session = MagicMock()
    session_factory = MagicMock(side_effect=[lock_session, work_session])
    service = BackgroundMaintenanceService(
        frontier_runner=runner,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True, advisory_locks_enabled=True),
    )

    service.tick_lease_reclaim()

    runner.expire_stale_leases.assert_called_once_with(work_session, limit=100)
    assert lock_session.execute.call_count == 1
    lock_sql = str(lock_session.execute.call_args.args[0])
    assert "pg_try_advisory_xact_lock" in lock_sql
    lock_session.rollback.assert_called_once()
    lock_session.close.assert_called_once()
    work_session.close.assert_called_once()
    snapshot = service.status_snapshot()["lease_reclaim"]
    assert snapshot["advisory_lock"]["last_acquired"] is True
    assert snapshot["advisory_lock"]["skipped_count"] == 0


def test_tick_lease_reclaim_releases_transaction_advisory_lock_after_work_failure() -> None:
    runner = MagicMock()
    runner.expire_stale_leases.side_effect = RuntimeError("reclaim failed")
    lock_result = MagicMock()
    lock_result.scalar_one.return_value = True
    lock_session = MagicMock()
    lock_session.execute.return_value = lock_result
    work_session = MagicMock()
    session_factory = MagicMock(side_effect=[lock_session, work_session])
    service = BackgroundMaintenanceService(
        frontier_runner=runner,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True, advisory_locks_enabled=True),
    )

    service.tick_lease_reclaim()

    work_session.rollback.assert_called_once()
    work_session.close.assert_called_once()
    lock_session.execute.assert_called_once_with(ANY, {"lock_id": ANY})
    lock_sql = str(lock_session.execute.call_args.args[0])
    assert "pg_try_advisory_xact_lock" in lock_sql
    lock_session.rollback.assert_called_once()
    lock_session.close.assert_called_once()
    snapshot = service.status_snapshot()["lease_reclaim"]
    assert snapshot["last_error"] == "RuntimeError: reclaim failed"
    assert snapshot["advisory_lock"]["last_acquired"] is True


def test_tick_ready_queue_sync_calls_sync_frontier_ready_queue_and_closes_session() -> None:
    runner = MagicMock()
    service = _make_service(frontier_runner=runner)

    service.tick_ready_queue_sync()

    runner.sync_frontier_ready_queue.assert_called_once()
    session = service._session_factory.return_value
    session.close.assert_called_once()
    args, kwargs = runner.sync_frontier_ready_queue.call_args
    assert args[0] is session
    assert kwargs == {"limit": 75}
    session.commit.assert_called_once()


def test_tick_ready_queue_sync_records_last_error_on_failure() -> None:
    runner = MagicMock()
    runner.sync_frontier_ready_queue.side_effect = RuntimeError("sync failed")
    service = _make_service(frontier_runner=runner)

    service.tick_ready_queue_sync()

    snapshot = service.status_snapshot()
    assert snapshot["ready_queue_sync"]["last_error"] == "RuntimeError: sync failed"
    assert snapshot["ready_queue_sync"]["tick_count"] == 1
    session = service._session_factory.return_value
    session.rollback.assert_called_once()
    session.commit.assert_not_called()
    session.close.assert_called_once()


def test_tick_ready_queue_sync_records_session_factory_error_without_raising() -> None:
    runner = MagicMock()
    session_factory = MagicMock(side_effect=RuntimeError("pool exhausted"))
    service = BackgroundMaintenanceService(
        frontier_runner=runner,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True),
    )

    service.tick_ready_queue_sync()

    runner.sync_frontier_ready_queue.assert_not_called()
    snapshot = service.status_snapshot()
    assert snapshot["ready_queue_sync"]["last_error"] == "RuntimeError: pool exhausted"
    assert snapshot["ready_queue_sync"]["tick_count"] == 1


def test_tick_ready_queue_sync_skips_when_advisory_lock_is_busy() -> None:
    runner = MagicMock()
    lock_result = MagicMock()
    lock_result.scalar_one.return_value = False
    session = MagicMock()
    session.execute.return_value = lock_result
    session_factory = MagicMock(return_value=session)
    service = BackgroundMaintenanceService(
        frontier_runner=runner,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True, advisory_locks_enabled=True),
    )

    service.tick_ready_queue_sync()

    runner.sync_frontier_ready_queue.assert_not_called()
    session.commit.assert_not_called()
    session.close.assert_called_once()
    snapshot = service.status_snapshot()["ready_queue_sync"]
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None
    assert snapshot["advisory_lock"]["enabled"] is True
    assert snapshot["advisory_lock"]["skipped_count"] == 1
    assert snapshot["advisory_lock"]["last_acquired"] is False
    assert snapshot["advisory_lock"]["last_key"] == "background-maintenance:ready-queue-sync"


def test_tick_branch_yield_recompute_calls_topic_learning_service_and_closes_session() -> None:
    topic_learning = MagicMock()
    service = _make_service(topic_learning_service=topic_learning)

    service.tick_branch_yield_recompute()

    topic_learning.recompute_branch_yield_metrics.assert_called_once()
    session = service._session_factory.return_value
    topic_learning.recompute_branch_yield_metrics.assert_called_once_with(session)
    session.close.assert_called_once()
    snapshot = service.status_snapshot()["branch_yield_recompute"]
    assert snapshot["status"] == "active"
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None


def test_tick_branch_yield_recompute_is_noop_without_topic_learning_service() -> None:
    service = _make_service(topic_learning_service=None)

    service.tick_branch_yield_recompute()

    service._session_factory.assert_not_called()
    snapshot = service.status_snapshot()["branch_yield_recompute"]
    assert snapshot["status"] == "disabled"
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None


def test_tick_branch_yield_recompute_records_last_error_on_failure() -> None:
    topic_learning = MagicMock()
    topic_learning.recompute_branch_yield_metrics.side_effect = RuntimeError("branch yield failed")
    service = _make_service(topic_learning_service=topic_learning)

    service.tick_branch_yield_recompute()

    snapshot = service.status_snapshot()["branch_yield_recompute"]
    assert snapshot["last_error"] == "RuntimeError: branch yield failed"
    assert snapshot["tick_count"] == 1
    session = service._session_factory.return_value
    session.rollback.assert_called_once()
    session.close.assert_called_once()


def test_tick_branch_yield_recompute_skips_when_advisory_lock_is_busy() -> None:
    topic_learning = MagicMock()
    lock_result = MagicMock()
    lock_result.scalar_one.return_value = False
    session = MagicMock()
    session.execute.return_value = lock_result
    session_factory = MagicMock(return_value=session)
    service = BackgroundMaintenanceService(
        frontier_runner=MagicMock(),
        topic_learning_service=topic_learning,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True, advisory_locks_enabled=True),
    )

    service.tick_branch_yield_recompute()

    topic_learning.recompute_branch_yield_metrics.assert_not_called()
    session.close.assert_called_once()
    session.rollback.assert_called_once()
    snapshot = service.status_snapshot()["branch_yield_recompute"]
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None
    assert snapshot["advisory_lock"]["enabled"] is True
    assert snapshot["advisory_lock"]["skipped_count"] == 1
    assert snapshot["advisory_lock"]["last_acquired"] is False
    assert snapshot["advisory_lock"]["last_key"] == "background-maintenance:branch-yield-recompute"


def test_tick_generated_site_crawler_schedule_enqueue_calls_service_and_closes_session() -> None:
    site_crawlers = MagicMock()
    service = _make_service(
        generated_site_crawler_service=site_crawlers,
        generated_site_crawler_schedule_enqueue_batch_size=25,
    )

    service.tick_generated_site_crawler_schedule_enqueue()

    session = service._session_factory.return_value
    site_crawlers.record_due_schedule_requests.assert_called_once_with(session, limit=25)
    session.close.assert_called_once()
    snapshot = service.status_snapshot()["generated_site_crawler_schedule_enqueue"]
    assert snapshot["status"] == "active"
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None


def test_tick_generated_site_crawler_schedule_enqueue_is_noop_without_service() -> None:
    service = _make_service(generated_site_crawler_service=None)

    service.tick_generated_site_crawler_schedule_enqueue()

    service._session_factory.assert_not_called()
    snapshot = service.status_snapshot()["generated_site_crawler_schedule_enqueue"]
    assert snapshot["status"] == "disabled"
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None


def test_tick_generated_site_crawler_schedule_enqueue_records_last_error_on_failure() -> None:
    site_crawlers = MagicMock()
    site_crawlers.record_due_schedule_requests.side_effect = RuntimeError("site schedule failed")
    service = _make_service(generated_site_crawler_service=site_crawlers)

    service.tick_generated_site_crawler_schedule_enqueue()

    snapshot = service.status_snapshot()["generated_site_crawler_schedule_enqueue"]
    assert snapshot["last_error"] == "RuntimeError: site schedule failed"
    assert snapshot["tick_count"] == 1
    session = service._session_factory.return_value
    session.rollback.assert_called_once()
    session.close.assert_called_once()


def test_tick_generated_site_crawler_schedule_enqueue_skips_when_advisory_lock_is_busy() -> None:
    site_crawlers = MagicMock()
    lock_result = MagicMock()
    lock_result.scalar_one.return_value = False
    session = MagicMock()
    session.execute.return_value = lock_result
    session_factory = MagicMock(return_value=session)
    service = BackgroundMaintenanceService(
        frontier_runner=MagicMock(),
        generated_site_crawler_service=site_crawlers,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True, advisory_locks_enabled=True),
    )

    service.tick_generated_site_crawler_schedule_enqueue()

    site_crawlers.record_due_schedule_requests.assert_not_called()
    session.close.assert_called_once()
    session.rollback.assert_called_once()
    snapshot = service.status_snapshot()["generated_site_crawler_schedule_enqueue"]
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None
    assert snapshot["advisory_lock"]["enabled"] is True
    assert snapshot["advisory_lock"]["skipped_count"] == 1
    assert snapshot["advisory_lock"]["last_acquired"] is False
    assert snapshot["advisory_lock"]["last_key"] == (
        "background-maintenance:generated-site-crawler-schedule-enqueue"
    )


def test_tick_generated_site_crawler_schedule_cursor_advance_calls_service_and_closes_session() -> None:
    site_crawlers = MagicMock()
    service = _make_service(
        generated_site_crawler_service=site_crawlers,
        generated_site_crawler_schedule_cursor_advance_batch_size=31,
    )

    service.tick_generated_site_crawler_schedule_cursor_advance()

    session = service._session_factory.return_value
    site_crawlers.advance_terminal_schedule_cursors.assert_called_once_with(session, limit=31)
    session.close.assert_called_once()
    snapshot = service.status_snapshot()["generated_site_crawler_schedule_cursor_advance"]
    assert snapshot["status"] == "active"
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None


def test_tick_generated_site_crawler_schedule_cursor_advance_is_noop_without_service() -> None:
    service = _make_service(generated_site_crawler_service=None)

    service.tick_generated_site_crawler_schedule_cursor_advance()

    service._session_factory.assert_not_called()
    snapshot = service.status_snapshot()["generated_site_crawler_schedule_cursor_advance"]
    assert snapshot["status"] == "disabled"
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None


def test_tick_generated_site_crawler_schedule_cursor_advance_records_last_error_on_failure() -> None:
    site_crawlers = MagicMock()
    site_crawlers.advance_terminal_schedule_cursors.side_effect = RuntimeError("cursor advance failed")
    service = _make_service(generated_site_crawler_service=site_crawlers)

    service.tick_generated_site_crawler_schedule_cursor_advance()

    snapshot = service.status_snapshot()["generated_site_crawler_schedule_cursor_advance"]
    assert snapshot["last_error"] == "RuntimeError: cursor advance failed"
    assert snapshot["tick_count"] == 1
    session = service._session_factory.return_value
    session.rollback.assert_called_once()
    session.close.assert_called_once()


def test_tick_generated_site_crawler_schedule_cursor_advance_skips_when_advisory_lock_is_busy() -> None:
    site_crawlers = MagicMock()
    lock_result = MagicMock()
    lock_result.scalar_one.return_value = False
    session = MagicMock()
    session.execute.return_value = lock_result
    session_factory = MagicMock(return_value=session)
    service = BackgroundMaintenanceService(
        frontier_runner=MagicMock(),
        generated_site_crawler_service=site_crawlers,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True, advisory_locks_enabled=True),
    )

    service.tick_generated_site_crawler_schedule_cursor_advance()

    site_crawlers.advance_terminal_schedule_cursors.assert_not_called()
    session.close.assert_called_once()
    session.rollback.assert_called_once()
    snapshot = service.status_snapshot()["generated_site_crawler_schedule_cursor_advance"]
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None
    assert snapshot["advisory_lock"]["enabled"] is True
    assert snapshot["advisory_lock"]["skipped_count"] == 1
    assert snapshot["advisory_lock"]["last_acquired"] is False
    assert snapshot["advisory_lock"]["last_key"] == (
        "background-maintenance:generated-site-crawler-schedule-cursor-advance"
    )


def test_tick_generated_crawler_automation_stale_reclaim_calls_service_and_closes_session() -> None:
    generated_runs = MagicMock()
    service = _make_service(
        generated_script_run_service=generated_runs,
        generated_crawler_automation_stale_reclaim_batch_size=29,
        generated_crawler_automation_stale_reclaim_max_stalled_count=7,
    )

    service.tick_generated_crawler_automation_stale_reclaim()

    session = service._session_factory.return_value
    generated_runs.reclaim_stale_generated_crawler_automation_requests.assert_called_once_with(
        session,
        limit=29,
        max_stalled_count=7,
    )
    session.close.assert_called_once()
    snapshot = service.status_snapshot()["generated_crawler_automation_stale_reclaim"]
    assert snapshot["status"] == "active"
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None


def test_tick_generated_crawler_automation_stale_reclaim_is_noop_without_service() -> None:
    service = _make_service(generated_script_run_service=None)

    service.tick_generated_crawler_automation_stale_reclaim()

    service._session_factory.assert_not_called()
    snapshot = service.status_snapshot()["generated_crawler_automation_stale_reclaim"]
    assert snapshot["status"] == "disabled"
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None


def test_tick_generated_crawler_automation_stale_reclaim_records_last_error_on_failure() -> None:
    generated_runs = MagicMock()
    generated_runs.reclaim_stale_generated_crawler_automation_requests.side_effect = RuntimeError("reclaim failed")
    service = _make_service(generated_script_run_service=generated_runs)

    service.tick_generated_crawler_automation_stale_reclaim()

    snapshot = service.status_snapshot()["generated_crawler_automation_stale_reclaim"]
    assert snapshot["last_error"] == "RuntimeError: reclaim failed"
    assert snapshot["tick_count"] == 1
    session = service._session_factory.return_value
    session.rollback.assert_called_once()
    session.close.assert_called_once()


def test_tick_generated_crawler_automation_stale_reclaim_skips_when_advisory_lock_is_busy() -> None:
    generated_runs = MagicMock()
    lock_result = MagicMock()
    lock_result.scalar_one.return_value = False
    session = MagicMock()
    session.execute.return_value = lock_result
    session_factory = MagicMock(return_value=session)
    service = BackgroundMaintenanceService(
        frontier_runner=MagicMock(),
        generated_script_run_service=generated_runs,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True, advisory_locks_enabled=True),
    )

    service.tick_generated_crawler_automation_stale_reclaim()

    generated_runs.reclaim_stale_generated_crawler_automation_requests.assert_not_called()
    session.close.assert_called_once()
    session.rollback.assert_called_once()
    snapshot = service.status_snapshot()["generated_crawler_automation_stale_reclaim"]
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None
    assert snapshot["advisory_lock"]["enabled"] is True
    assert snapshot["advisory_lock"]["skipped_count"] == 1
    assert snapshot["advisory_lock"]["last_acquired"] is False
    assert snapshot["advisory_lock"]["last_key"] == (
        "background-maintenance:generated-crawler-automation-stale-reclaim"
    )


def test_tick_search_index_coverage_repair_enqueues_missing_documents_and_commits() -> None:
    repair = MagicMock(return_value={"profile": "search-index-coverage-repair-enqueue-sweep-v1"})
    service = _make_service(
        search_index_coverage_repair_fn=repair,
        search_index_coverage_repair_batch_size=31,
    )

    service.tick_search_index_coverage_repair()

    session = service._session_factory.return_value
    repair.assert_called_once_with(session, limit=31, source="background_maintenance_coverage_repair")
    session.commit.assert_called_once()
    session.close.assert_called_once()
    snapshot = service.status_snapshot()["search_index_coverage_repair"]
    assert snapshot["status"] == "active"
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None


def test_tick_search_index_coverage_repair_records_last_error_on_failure() -> None:
    repair = MagicMock(side_effect=RuntimeError("repair failed"))
    service = _make_service(search_index_coverage_repair_fn=repair)

    service.tick_search_index_coverage_repair()

    snapshot = service.status_snapshot()["search_index_coverage_repair"]
    assert snapshot["last_error"] == "RuntimeError: repair failed"
    assert snapshot["tick_count"] == 1
    session = service._session_factory.return_value
    session.rollback.assert_called_once()
    session.commit.assert_not_called()
    session.close.assert_called_once()


def test_tick_search_index_coverage_repair_skips_when_advisory_lock_is_busy() -> None:
    repair = MagicMock()
    lock_result = MagicMock()
    lock_result.scalar_one.return_value = False
    session = MagicMock()
    session.execute.return_value = lock_result
    session_factory = MagicMock(return_value=session)
    service = BackgroundMaintenanceService(
        frontier_runner=MagicMock(),
        search_index_coverage_repair_fn=repair,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True, advisory_locks_enabled=True),
    )

    service.tick_search_index_coverage_repair()

    repair.assert_not_called()
    session.close.assert_called_once()
    session.rollback.assert_called_once()
    snapshot = service.status_snapshot()["search_index_coverage_repair"]
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None
    assert snapshot["advisory_lock"]["enabled"] is True
    assert snapshot["advisory_lock"]["skipped_count"] == 1
    assert snapshot["advisory_lock"]["last_acquired"] is False
    assert snapshot["advisory_lock"]["last_key"] == "background-maintenance:search-index-coverage-repair"


def test_tick_search_index_work_item_reclaim_reclaims_expired_claims_and_commits() -> None:
    reclaim = MagicMock(return_value={"profile": "search-index-work-item-expired-claim-reclaim-v1"})
    service = _make_service(
        search_index_work_item_reclaim_fn=reclaim,
        search_index_work_item_reclaim_batch_size=31,
        search_index_work_item_reclaim_retry_delay_seconds=60,
    )

    service.tick_search_index_work_item_reclaim()

    session = service._session_factory.return_value
    reclaim.assert_called_once_with(session, limit=31, retry_delay_seconds=60)
    session.commit.assert_called_once()
    session.close.assert_called_once()
    snapshot = service.status_snapshot()["search_index_work_item_reclaim"]
    assert snapshot["status"] == "active"
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None


def test_tick_search_index_work_item_reclaim_records_last_error_on_failure() -> None:
    reclaim = MagicMock(side_effect=RuntimeError("reclaim failed"))
    service = _make_service(search_index_work_item_reclaim_fn=reclaim)

    service.tick_search_index_work_item_reclaim()

    snapshot = service.status_snapshot()["search_index_work_item_reclaim"]
    assert snapshot["last_error"] == "RuntimeError: reclaim failed"
    assert snapshot["tick_count"] == 1
    session = service._session_factory.return_value
    session.rollback.assert_called_once()
    session.commit.assert_not_called()
    session.close.assert_called_once()


def test_tick_search_index_work_item_reclaim_skips_when_advisory_lock_is_busy() -> None:
    reclaim = MagicMock()
    lock_result = MagicMock()
    lock_result.scalar_one.return_value = False
    session = MagicMock()
    session.execute.return_value = lock_result
    session_factory = MagicMock(return_value=session)
    service = BackgroundMaintenanceService(
        frontier_runner=MagicMock(),
        search_index_work_item_reclaim_fn=reclaim,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True, advisory_locks_enabled=True),
    )

    service.tick_search_index_work_item_reclaim()

    reclaim.assert_not_called()
    session.close.assert_called_once()
    session.rollback.assert_called_once()
    snapshot = service.status_snapshot()["search_index_work_item_reclaim"]
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None
    assert snapshot["advisory_lock"]["enabled"] is True
    assert snapshot["advisory_lock"]["skipped_count"] == 1
    assert snapshot["advisory_lock"]["last_acquired"] is False
    assert snapshot["advisory_lock"]["last_key"] == "background-maintenance:search-index-work-item-reclaim"


def test_tick_search_index_worker_lease_expire_stale_marks_expired_leases_and_commits() -> None:
    expire = MagicMock(return_value={"profile": "search-index-worker-lease-expire-stale-v1"})
    service = _make_service(
        search_index_worker_lease_expire_stale_fn=expire,
        search_index_worker_lease_expire_stale_batch_size=31,
    )

    service.tick_search_index_worker_lease_expire_stale()

    session = service._session_factory.return_value
    expire.assert_called_once_with(session, limit=31)
    session.commit.assert_called_once()
    session.close.assert_called_once()
    snapshot = service.status_snapshot()["search_index_worker_lease_expire_stale"]
    assert snapshot["status"] == "active"
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None


def test_tick_search_index_worker_lease_expire_stale_records_last_error_on_failure() -> None:
    expire = MagicMock(side_effect=RuntimeError("expire failed"))
    service = _make_service(search_index_worker_lease_expire_stale_fn=expire)

    service.tick_search_index_worker_lease_expire_stale()

    snapshot = service.status_snapshot()["search_index_worker_lease_expire_stale"]
    assert snapshot["last_error"] == "RuntimeError: expire failed"
    assert snapshot["tick_count"] == 1
    session = service._session_factory.return_value
    session.rollback.assert_called_once()
    session.commit.assert_not_called()
    session.close.assert_called_once()


def test_tick_search_index_worker_lease_expire_stale_skips_when_advisory_lock_is_busy() -> None:
    expire = MagicMock()
    lock_result = MagicMock()
    lock_result.scalar_one.return_value = False
    session = MagicMock()
    session.execute.return_value = lock_result
    session_factory = MagicMock(return_value=session)
    service = BackgroundMaintenanceService(
        frontier_runner=MagicMock(),
        search_index_worker_lease_expire_stale_fn=expire,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True, advisory_locks_enabled=True),
    )

    service.tick_search_index_worker_lease_expire_stale()

    expire.assert_not_called()
    session.close.assert_called_once()
    session.rollback.assert_called_once()
    snapshot = service.status_snapshot()["search_index_worker_lease_expire_stale"]
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None
    assert snapshot["advisory_lock"]["enabled"] is True
    assert snapshot["advisory_lock"]["skipped_count"] == 1
    assert snapshot["advisory_lock"]["last_acquired"] is False
    assert snapshot["advisory_lock"]["last_key"] == "background-maintenance:search-index-worker-lease-expire-stale"


def test_tick_generated_payload_worker_lease_expire_stale_marks_expired_leases_and_commits() -> None:
    site_crawlers = MagicMock()
    service = _make_service(
        generated_site_crawler_service=site_crawlers,
        generated_payload_worker_lease_expire_stale_batch_size=37,
    )

    service.tick_generated_payload_worker_lease_expire_stale()

    session = service._session_factory.return_value
    site_crawlers.expire_stale_payload_extraction_worker_leases.assert_called_once_with(session, limit=37)
    session.commit.assert_called_once()
    session.close.assert_called_once()
    snapshot = service.status_snapshot()["generated_payload_worker_lease_expire_stale"]
    assert snapshot["status"] == "active"
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None


def test_tick_generated_payload_worker_lease_expire_stale_records_last_error_on_failure() -> None:
    site_crawlers = MagicMock()
    site_crawlers.expire_stale_payload_extraction_worker_leases.side_effect = RuntimeError("expire failed")
    service = _make_service(generated_site_crawler_service=site_crawlers)

    service.tick_generated_payload_worker_lease_expire_stale()

    snapshot = service.status_snapshot()["generated_payload_worker_lease_expire_stale"]
    assert snapshot["last_error"] == "RuntimeError: expire failed"
    assert snapshot["tick_count"] == 1
    session = service._session_factory.return_value
    session.rollback.assert_called_once()
    session.commit.assert_not_called()
    session.close.assert_called_once()


def test_tick_generated_payload_worker_lease_expire_stale_skips_when_advisory_lock_is_busy() -> None:
    site_crawlers = MagicMock()
    lock_result = MagicMock()
    lock_result.scalar_one.return_value = False
    session = MagicMock()
    session.execute.return_value = lock_result
    session_factory = MagicMock(return_value=session)
    service = BackgroundMaintenanceService(
        frontier_runner=MagicMock(),
        generated_site_crawler_service=site_crawlers,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True, advisory_locks_enabled=True),
    )

    service.tick_generated_payload_worker_lease_expire_stale()

    site_crawlers.expire_stale_payload_extraction_worker_leases.assert_not_called()
    session.close.assert_called_once()
    session.rollback.assert_called_once()
    snapshot = service.status_snapshot()["generated_payload_worker_lease_expire_stale"]
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None
    assert snapshot["advisory_lock"]["enabled"] is True
    assert snapshot["advisory_lock"]["skipped_count"] == 1
    assert snapshot["advisory_lock"]["last_acquired"] is False
    assert snapshot["advisory_lock"]["last_key"] == (
        "background-maintenance:generated-payload-worker-lease-expire-stale"
    )


def test_tick_generated_payload_work_item_reclaim_reclaims_expired_claims_and_commits() -> None:
    site_crawlers = MagicMock()
    service = _make_service(
        generated_site_crawler_service=site_crawlers,
        generated_payload_work_item_reclaim_batch_size=41,
        generated_payload_work_item_reclaim_retry_delay_seconds=90,
    )

    service.tick_generated_payload_work_item_reclaim()

    session = service._session_factory.return_value
    site_crawlers.reclaim_expired_payload_extraction_work_items.assert_called_once_with(
        session,
        limit=41,
        retry_delay_seconds=90,
    )
    session.commit.assert_called_once()
    session.close.assert_called_once()
    snapshot = service.status_snapshot()["generated_payload_work_item_reclaim"]
    assert snapshot["status"] == "active"
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None


def test_tick_generated_payload_work_item_reclaim_is_noop_without_service() -> None:
    service = _make_service(generated_site_crawler_service=None)

    service.tick_generated_payload_work_item_reclaim()

    service._session_factory.assert_not_called()
    snapshot = service.status_snapshot()["generated_payload_work_item_reclaim"]
    assert snapshot["status"] == "disabled"
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None


def test_tick_generated_payload_work_item_reclaim_records_last_error_on_failure() -> None:
    site_crawlers = MagicMock()
    site_crawlers.reclaim_expired_payload_extraction_work_items.side_effect = RuntimeError("reclaim failed")
    service = _make_service(generated_site_crawler_service=site_crawlers)

    service.tick_generated_payload_work_item_reclaim()

    snapshot = service.status_snapshot()["generated_payload_work_item_reclaim"]
    assert snapshot["last_error"] == "RuntimeError: reclaim failed"
    assert snapshot["tick_count"] == 1
    session = service._session_factory.return_value
    session.rollback.assert_called_once()
    session.commit.assert_not_called()
    session.close.assert_called_once()


def test_tick_generated_payload_work_item_reclaim_skips_when_advisory_lock_is_busy() -> None:
    site_crawlers = MagicMock()
    lock_result = MagicMock()
    lock_result.scalar_one.return_value = False
    session = MagicMock()
    session.execute.return_value = lock_result
    session_factory = MagicMock(return_value=session)
    service = BackgroundMaintenanceService(
        frontier_runner=MagicMock(),
        generated_site_crawler_service=site_crawlers,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True, advisory_locks_enabled=True),
    )

    service.tick_generated_payload_work_item_reclaim()

    site_crawlers.reclaim_expired_payload_extraction_work_items.assert_not_called()
    session.close.assert_called_once()
    session.rollback.assert_called_once()
    snapshot = service.status_snapshot()["generated_payload_work_item_reclaim"]
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None
    assert snapshot["advisory_lock"]["enabled"] is True
    assert snapshot["advisory_lock"]["skipped_count"] == 1
    assert snapshot["advisory_lock"]["last_acquired"] is False
    assert snapshot["advisory_lock"]["last_key"] == (
        "background-maintenance:generated-payload-work-item-reclaim"
    )


def test_tick_generated_payload_quality_notification_reclaim_reclaims_expired_claims_and_commits() -> None:
    site_crawlers = MagicMock()
    service = _make_service(
        generated_site_crawler_service=site_crawlers,
        generated_payload_quality_notification_reclaim_batch_size=42,
        generated_payload_quality_notification_reclaim_retry_delay_seconds=91,
    )

    service.tick_generated_payload_quality_notification_reclaim()

    session = service._session_factory.return_value
    site_crawlers.reclaim_expired_payload_quality_alert_notification_claims.assert_called_once_with(
        session,
        limit=42,
        retry_delay_seconds=91,
    )
    session.commit.assert_called_once()
    session.close.assert_called_once()
    snapshot = service.status_snapshot()["generated_payload_quality_notification_reclaim"]
    assert snapshot["status"] == "active"
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None


def test_tick_generated_payload_quality_notification_reclaim_is_noop_without_service() -> None:
    service = _make_service(generated_site_crawler_service=None)

    service.tick_generated_payload_quality_notification_reclaim()

    service._session_factory.assert_not_called()
    snapshot = service.status_snapshot()["generated_payload_quality_notification_reclaim"]
    assert snapshot["status"] == "disabled"
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None


def test_tick_generated_payload_quality_notification_reclaim_records_last_error_on_failure() -> None:
    site_crawlers = MagicMock()
    site_crawlers.reclaim_expired_payload_quality_alert_notification_claims.side_effect = RuntimeError("reclaim failed")
    service = _make_service(generated_site_crawler_service=site_crawlers)

    service.tick_generated_payload_quality_notification_reclaim()

    snapshot = service.status_snapshot()["generated_payload_quality_notification_reclaim"]
    assert snapshot["last_error"] == "RuntimeError: reclaim failed"
    assert snapshot["tick_count"] == 1
    session = service._session_factory.return_value
    session.rollback.assert_called_once()
    session.commit.assert_not_called()
    session.close.assert_called_once()


def test_tick_generated_payload_quality_notification_reclaim_skips_when_advisory_lock_is_busy() -> None:
    site_crawlers = MagicMock()
    lock_result = MagicMock()
    lock_result.scalar_one.return_value = False
    session = MagicMock()
    session.execute.return_value = lock_result
    session_factory = MagicMock(return_value=session)
    service = BackgroundMaintenanceService(
        frontier_runner=MagicMock(),
        generated_site_crawler_service=site_crawlers,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True, advisory_locks_enabled=True),
    )

    service.tick_generated_payload_quality_notification_reclaim()

    site_crawlers.reclaim_expired_payload_quality_alert_notification_claims.assert_not_called()
    session.close.assert_called_once()
    session.rollback.assert_called_once()
    snapshot = service.status_snapshot()["generated_payload_quality_notification_reclaim"]
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None
    assert snapshot["advisory_lock"]["enabled"] is True
    assert snapshot["advisory_lock"]["skipped_count"] == 1
    assert snapshot["advisory_lock"]["last_acquired"] is False
    assert snapshot["advisory_lock"]["last_key"] == (
        "background-maintenance:generated-payload-quality-notification-reclaim"
    )


def test_tick_search_index_worker_fleet_recommendation_record_writes_recommendation_and_commits() -> None:
    record = MagicMock(return_value={"profile": "search-index-work-item-worker-fleet-recommendation-record-v1"})
    service = _make_service(
        search_index_worker_fleet_recommendation_record_fn=record,
        search_index_worker_fleet_recommendation_worker_group="primary",
        search_index_worker_fleet_recommendation_limit=31,
        search_index_worker_fleet_recommendation_expiring_soon_seconds=45,
        search_index_worker_fleet_recommendation_heartbeat_stale_after_seconds=90,
        search_index_worker_fleet_recommendation_target_ready_backlog_per_worker=25,
        search_index_worker_fleet_recommendation_max_recommended_worker_count=200,
        search_index_worker_fleet_recommendation_force_record=True,
    )

    service.tick_search_index_worker_fleet_recommendation_record()

    session = service._session_factory.return_value
    record.assert_called_once_with(
        session,
        worker_group="primary",
        limit=31,
        expiring_soon_seconds=45,
        heartbeat_stale_after_seconds=90,
        target_ready_backlog_per_worker=25,
        max_recommended_worker_count=200,
        force_record=True,
    )
    session.commit.assert_called_once()
    session.close.assert_called_once()
    snapshot = service.status_snapshot()["search_index_worker_fleet_recommendation_record"]
    assert snapshot["status"] == "active"
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None


def test_tick_search_index_worker_fleet_recommendation_record_records_last_error_on_failure() -> None:
    record = MagicMock(side_effect=RuntimeError("recommendation failed"))
    service = _make_service(search_index_worker_fleet_recommendation_record_fn=record)

    service.tick_search_index_worker_fleet_recommendation_record()

    snapshot = service.status_snapshot()["search_index_worker_fleet_recommendation_record"]
    assert snapshot["last_error"] == "RuntimeError: recommendation failed"
    assert snapshot["tick_count"] == 1
    session = service._session_factory.return_value
    session.rollback.assert_called_once()
    session.commit.assert_not_called()
    session.close.assert_called_once()


def test_tick_search_index_worker_fleet_recommendation_record_skips_when_advisory_lock_is_busy() -> None:
    record = MagicMock()
    lock_result = MagicMock()
    lock_result.scalar_one.return_value = False
    session = MagicMock()
    session.execute.return_value = lock_result
    session_factory = MagicMock(return_value=session)
    service = BackgroundMaintenanceService(
        frontier_runner=MagicMock(),
        search_index_worker_fleet_recommendation_record_fn=record,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True, advisory_locks_enabled=True),
    )

    service.tick_search_index_worker_fleet_recommendation_record()

    record.assert_not_called()
    session.close.assert_called_once()
    session.rollback.assert_called_once()
    snapshot = service.status_snapshot()["search_index_worker_fleet_recommendation_record"]
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None
    assert snapshot["advisory_lock"]["enabled"] is True
    assert snapshot["advisory_lock"]["skipped_count"] == 1
    assert snapshot["advisory_lock"]["last_acquired"] is False
    assert (
        snapshot["advisory_lock"]["last_key"]
        == "background-maintenance:search-index-worker-fleet-recommendation-record"
    )


def test_tick_search_index_worker_fleet_target_record_writes_target_and_commits() -> None:
    record = MagicMock(return_value={"profile": "search-index-worker-fleet-target-record-v1"})
    service = _make_service(
        search_index_worker_fleet_target_record_fn=record,
        search_index_worker_fleet_target_worker_group="primary",
        search_index_worker_fleet_target_recommendation_limit=31,
        search_index_worker_fleet_target_min_worker_count=1,
        search_index_worker_fleet_target_max_worker_count=200,
        search_index_worker_fleet_target_force_record=True,
    )

    service.tick_search_index_worker_fleet_target_record()

    session = service._session_factory.return_value
    record.assert_called_once_with(
        session,
        worker_group="primary",
        recommendation_limit=31,
        min_worker_count=1,
        max_worker_count=200,
        force_record=True,
    )
    session.commit.assert_called_once()
    session.close.assert_called_once()
    snapshot = service.status_snapshot()["search_index_worker_fleet_target_record"]
    assert snapshot["status"] == "active"
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None


def test_tick_search_index_worker_fleet_target_record_records_last_error_on_failure() -> None:
    record = MagicMock(side_effect=RuntimeError("target failed"))
    service = _make_service(search_index_worker_fleet_target_record_fn=record)

    service.tick_search_index_worker_fleet_target_record()

    snapshot = service.status_snapshot()["search_index_worker_fleet_target_record"]
    assert snapshot["last_error"] == "RuntimeError: target failed"
    assert snapshot["tick_count"] == 1
    session = service._session_factory.return_value
    session.rollback.assert_called_once()
    session.commit.assert_not_called()
    session.close.assert_called_once()


def test_tick_search_index_worker_fleet_target_record_skips_when_advisory_lock_is_busy() -> None:
    record = MagicMock()
    lock_result = MagicMock()
    lock_result.scalar_one.return_value = False
    session = MagicMock()
    session.execute.return_value = lock_result
    session_factory = MagicMock(return_value=session)
    service = BackgroundMaintenanceService(
        frontier_runner=MagicMock(),
        search_index_worker_fleet_target_record_fn=record,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True, advisory_locks_enabled=True),
    )

    service.tick_search_index_worker_fleet_target_record()

    record.assert_not_called()
    session.close.assert_called_once()
    session.rollback.assert_called_once()
    snapshot = service.status_snapshot()["search_index_worker_fleet_target_record"]
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None
    assert snapshot["advisory_lock"]["enabled"] is True
    assert snapshot["advisory_lock"]["skipped_count"] == 1
    assert snapshot["advisory_lock"]["last_acquired"] is False
    assert snapshot["advisory_lock"]["last_key"] == "background-maintenance:search-index-worker-fleet-target-record"


def test_tick_search_index_worker_fleet_target_reclaim_reclaims_expired_claims_and_commits() -> None:
    reclaim = MagicMock(return_value={"profile": "search-index-worker-fleet-target-expired-claim-reclaim-v1"})
    service = _make_service(
        search_index_worker_fleet_target_reclaim_fn=reclaim,
        search_index_worker_fleet_target_reclaim_batch_size=31,
        search_index_worker_fleet_target_reclaim_worker_group="primary",
    )

    service.tick_search_index_worker_fleet_target_reclaim()

    session = service._session_factory.return_value
    reclaim.assert_called_once_with(session, limit=31, worker_group="primary")
    session.commit.assert_called_once()
    session.close.assert_called_once()
    snapshot = service.status_snapshot()["search_index_worker_fleet_target_reclaim"]
    assert snapshot["status"] == "active"
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None


def test_tick_search_index_worker_fleet_target_reclaim_records_last_error_on_failure() -> None:
    reclaim = MagicMock(side_effect=RuntimeError("target reclaim failed"))
    service = _make_service(search_index_worker_fleet_target_reclaim_fn=reclaim)

    service.tick_search_index_worker_fleet_target_reclaim()

    snapshot = service.status_snapshot()["search_index_worker_fleet_target_reclaim"]
    assert snapshot["last_error"] == "RuntimeError: target reclaim failed"
    assert snapshot["tick_count"] == 1
    session = service._session_factory.return_value
    session.rollback.assert_called_once()
    session.commit.assert_not_called()
    session.close.assert_called_once()


def test_tick_search_index_worker_fleet_target_reclaim_skips_when_advisory_lock_is_busy() -> None:
    reclaim = MagicMock()
    lock_result = MagicMock()
    lock_result.scalar_one.return_value = False
    session = MagicMock()
    session.execute.return_value = lock_result
    session_factory = MagicMock(return_value=session)
    service = BackgroundMaintenanceService(
        frontier_runner=MagicMock(),
        search_index_worker_fleet_target_reclaim_fn=reclaim,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True, advisory_locks_enabled=True),
    )

    service.tick_search_index_worker_fleet_target_reclaim()

    reclaim.assert_not_called()
    session.close.assert_called_once()
    session.rollback.assert_called_once()
    snapshot = service.status_snapshot()["search_index_worker_fleet_target_reclaim"]
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None
    assert snapshot["advisory_lock"]["enabled"] is True
    assert snapshot["advisory_lock"]["skipped_count"] == 1
    assert snapshot["advisory_lock"]["last_acquired"] is False
    assert snapshot["advisory_lock"]["last_key"] == "background-maintenance:search-index-worker-fleet-target-reclaim"


def test_tick_frontier_attempt_cold_export_manifest_records_manifest_and_closes_session() -> None:
    runner = MagicMock()
    service = _make_service(
        frontier_runner=runner,
        frontier_attempt_cold_export_manifest_batch_size=31,
        frontier_attempt_cold_export_manifest_cutoff_age_seconds=3600,
    )

    before = datetime.now(UTC)
    service.tick_frontier_attempt_cold_export_manifest()
    after = datetime.now(UTC)

    session = service._session_factory.return_value
    runner.record_frontier_attempt_cold_export_manifest.assert_called_once()
    args, kwargs = runner.record_frontier_attempt_cold_export_manifest.call_args
    assert args[0] is session
    assert kwargs["limit"] == 31
    assert kwargs["partition_key"] is None
    expected_before = before - timedelta(seconds=3600)
    expected_after = after - timedelta(seconds=3600)
    assert expected_before <= kwargs["cutoff_before"] <= expected_after
    session.close.assert_called_once()
    snapshot = service.status_snapshot()["frontier_attempt_cold_export_manifest"]
    assert snapshot["status"] == "active"
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None


def test_tick_frontier_attempt_cold_export_manifest_records_last_error_on_failure() -> None:
    runner = MagicMock()
    runner.record_frontier_attempt_cold_export_manifest.side_effect = RuntimeError("manifest failed")
    service = _make_service(frontier_runner=runner)

    service.tick_frontier_attempt_cold_export_manifest()

    snapshot = service.status_snapshot()["frontier_attempt_cold_export_manifest"]
    assert snapshot["last_error"] == "RuntimeError: manifest failed"
    assert snapshot["tick_count"] == 1
    session = service._session_factory.return_value
    session.rollback.assert_called_once()
    session.close.assert_called_once()


def test_tick_frontier_attempt_cold_export_manifest_skips_when_advisory_lock_is_busy() -> None:
    runner = MagicMock()
    lock_result = MagicMock()
    lock_result.scalar_one.return_value = False
    session = MagicMock()
    session.execute.return_value = lock_result
    session_factory = MagicMock(return_value=session)
    service = BackgroundMaintenanceService(
        frontier_runner=runner,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True, advisory_locks_enabled=True),
    )

    service.tick_frontier_attempt_cold_export_manifest()

    runner.record_frontier_attempt_cold_export_manifest.assert_not_called()
    session.close.assert_called_once()
    session.rollback.assert_called_once()
    snapshot = service.status_snapshot()["frontier_attempt_cold_export_manifest"]
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None
    assert snapshot["advisory_lock"]["enabled"] is True
    assert snapshot["advisory_lock"]["skipped_count"] == 1
    assert snapshot["advisory_lock"]["last_acquired"] is False
    assert snapshot["advisory_lock"]["last_key"] == (
        "background-maintenance:frontier-attempt-cold-export-manifest"
    )


def test_tick_frontier_attempt_cold_export_artifact_exports_pending_manifests_and_closes_session() -> None:
    runner = MagicMock()
    service = _make_service(
        frontier_runner=runner,
        frontier_attempt_cold_export_artifact_batch_size=7,
    )

    service.tick_frontier_attempt_cold_export_artifact()

    session = service._session_factory.return_value
    runner.export_pending_frontier_attempt_cold_export_artifacts.assert_called_once_with(session, limit=7)
    session.close.assert_called_once()
    snapshot = service.status_snapshot()["frontier_attempt_cold_export_artifact"]
    assert snapshot["status"] == "active"
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None


def test_tick_frontier_attempt_cold_export_artifact_records_last_error_on_failure() -> None:
    runner = MagicMock()
    runner.export_pending_frontier_attempt_cold_export_artifacts.side_effect = RuntimeError("artifact failed")
    service = _make_service(frontier_runner=runner)

    service.tick_frontier_attempt_cold_export_artifact()

    snapshot = service.status_snapshot()["frontier_attempt_cold_export_artifact"]
    assert snapshot["last_error"] == "RuntimeError: artifact failed"
    assert snapshot["tick_count"] == 1
    session = service._session_factory.return_value
    session.rollback.assert_called_once()
    session.close.assert_called_once()


def test_tick_frontier_attempt_cold_export_artifact_skips_when_advisory_lock_is_busy() -> None:
    runner = MagicMock()
    lock_result = MagicMock()
    lock_result.scalar_one.return_value = False
    session = MagicMock()
    session.execute.return_value = lock_result
    session_factory = MagicMock(return_value=session)
    service = BackgroundMaintenanceService(
        frontier_runner=runner,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True, advisory_locks_enabled=True),
    )

    service.tick_frontier_attempt_cold_export_artifact()

    runner.export_pending_frontier_attempt_cold_export_artifacts.assert_not_called()
    session.close.assert_called_once()
    session.rollback.assert_called_once()
    snapshot = service.status_snapshot()["frontier_attempt_cold_export_artifact"]
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None
    assert snapshot["advisory_lock"]["enabled"] is True
    assert snapshot["advisory_lock"]["skipped_count"] == 1
    assert snapshot["advisory_lock"]["last_acquired"] is False
    assert snapshot["advisory_lock"]["last_key"] == (
        "background-maintenance:frontier-attempt-cold-export-artifact"
    )


def test_tick_frontier_worker_calls_worker_tick_for_configured_assignment_and_closes_session() -> None:
    runner = MagicMock()
    assignment = BackgroundWorkerTickAssignment(
        worker_id="worker-a",
        shard_id=7,
        worker_lease_generation=4,
        crawl_job_id=30,
    )
    service = _make_service(
        frontier_runner=runner,
        frontier_worker_tick_assignments=(assignment,),
    )

    service.tick_frontier_worker()

    session = service._session_factory.return_value
    runner.frontier_worker_tick.assert_called_once_with(
        session,
        worker_id="worker-a",
        shard_id=7,
        worker_lease_generation=4,
        crawl_job_id=30,
    )
    session.close.assert_called_once()
    assert service.status_snapshot()["frontier_worker_tick"]["tick_count"] == 1


def test_tick_frontier_worker_is_noop_without_configured_assignments() -> None:
    runner = MagicMock()
    service = _make_service(frontier_runner=runner)

    service.tick_frontier_worker()

    runner.frontier_worker_tick.assert_not_called()
    service._session_factory.assert_not_called()
    snapshot = service.status_snapshot()
    assert snapshot["frontier_worker_tick"]["assignment_count"] == 0
    assert snapshot["frontier_worker_tick"]["status"] == "disabled"
    assert snapshot["frontier_worker_tick"]["tick_count"] == 1


def test_status_snapshot_reports_frontier_worker_tick_active_only_when_assignments_exist() -> None:
    service_without_assignment = _make_service()
    service_with_assignment = _make_service(
        frontier_worker_tick_assignments=(
            BackgroundWorkerTickAssignment(worker_id="worker-a", shard_id=7, worker_lease_generation=4),
        ),
    )

    assert service_without_assignment.status_snapshot()["frontier_worker_tick"]["status"] == "disabled"
    assert service_with_assignment.status_snapshot()["frontier_worker_tick"]["status"] == "active"


def test_tick_frontier_worker_records_last_error_on_failure() -> None:
    runner = MagicMock()
    runner.frontier_worker_tick.side_effect = RuntimeError("worker tick failed")
    assignment = BackgroundWorkerTickAssignment(worker_id="worker-a", shard_id=7, worker_lease_generation=4)
    service = _make_service(
        frontier_runner=runner,
        frontier_worker_tick_assignments=(assignment,),
    )

    service.tick_frontier_worker()

    snapshot = service.status_snapshot()
    assert snapshot["frontier_worker_tick"]["last_error"] == "RuntimeError: worker tick failed"
    assert snapshot["frontier_worker_tick"]["tick_count"] == 1
    session = service._session_factory.return_value
    session.rollback.assert_called_once()
    session.close.assert_called_once()


def test_tick_frontier_worker_isolates_assignment_sessions_and_continues_after_failure() -> None:
    runner = MagicMock()
    runner.frontier_worker_tick.side_effect = [RuntimeError("worker-a failed"), {"status": "ran"}]
    first_session = MagicMock()
    second_session = MagicMock()
    session_factory = MagicMock(side_effect=[first_session, second_session])
    service = BackgroundMaintenanceService(
        frontier_runner=runner,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(
            enabled=True,
            frontier_worker_tick_assignments=(
                BackgroundWorkerTickAssignment(worker_id="worker-a", shard_id=7, worker_lease_generation=4),
                BackgroundWorkerTickAssignment(worker_id="worker-b", shard_id=8, worker_lease_generation=5),
            ),
        ),
    )

    service.tick_frontier_worker()

    assert session_factory.call_count == 2
    assert runner.frontier_worker_tick.call_count == 2
    runner.frontier_worker_tick.assert_any_call(
        first_session,
        worker_id="worker-a",
        shard_id=7,
        worker_lease_generation=4,
        crawl_job_id=None,
    )
    runner.frontier_worker_tick.assert_any_call(
        second_session,
        worker_id="worker-b",
        shard_id=8,
        worker_lease_generation=5,
        crawl_job_id=None,
    )
    first_session.rollback.assert_called_once()
    first_session.close.assert_called_once()
    second_session.rollback.assert_not_called()
    second_session.close.assert_called_once()
    snapshot = service.status_snapshot()["frontier_worker_tick"]
    assert snapshot["tick_count"] == 1
    assert snapshot["error_count"] == 1
    assert snapshot["last_error"] == "RuntimeError: worker-a failed"


def test_tick_frontier_worker_skips_busy_advisory_lock_assignment_and_continues() -> None:
    runner = MagicMock()
    busy_result = MagicMock()
    busy_result.scalar_one.return_value = False
    acquired_result = MagicMock()
    acquired_result.scalar_one.return_value = True
    busy_lock_session = MagicMock()
    busy_lock_session.execute.return_value = busy_result
    acquired_lock_session = MagicMock()
    acquired_lock_session.execute.return_value = acquired_result
    work_session = MagicMock()
    session_factory = MagicMock(side_effect=[busy_lock_session, acquired_lock_session, work_session])
    service = BackgroundMaintenanceService(
        frontier_runner=runner,
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(
            enabled=True,
            advisory_locks_enabled=True,
            frontier_worker_tick_assignments=(
                BackgroundWorkerTickAssignment(worker_id="worker-a", shard_id=7, worker_lease_generation=4),
                BackgroundWorkerTickAssignment(worker_id="worker-b", shard_id=8, worker_lease_generation=5),
            ),
        ),
    )

    service.tick_frontier_worker()

    assert session_factory.call_count == 3
    runner.frontier_worker_tick.assert_called_once_with(
        work_session,
        worker_id="worker-b",
        shard_id=8,
        worker_lease_generation=5,
        crawl_job_id=None,
    )
    busy_lock_sql = str(busy_lock_session.execute.call_args.args[0])
    acquired_lock_sql = str(acquired_lock_session.execute.call_args.args[0])
    assert "pg_try_advisory_xact_lock" in busy_lock_sql
    assert "pg_try_advisory_xact_lock" in acquired_lock_sql
    busy_lock_session.rollback.assert_called_once()
    acquired_lock_session.rollback.assert_called_once()
    busy_lock_session.close.assert_called_once()
    acquired_lock_session.close.assert_called_once()
    work_session.close.assert_called_once()
    snapshot = service.status_snapshot()["frontier_worker_tick"]
    assert snapshot["tick_count"] == 1
    assert snapshot["last_error"] is None
    assert snapshot["advisory_lock"]["enabled"] is True
    assert snapshot["advisory_lock"]["skipped_count"] == 1
    assert snapshot["advisory_lock"]["last_acquired"] is True
    assert snapshot["advisory_lock"]["last_key"] == "background-maintenance:frontier-worker:worker-b:8:5:"


def test_status_snapshot_reports_disabled_when_disabled() -> None:
    service = _make_service(enabled=False)
    snapshot = service.status_snapshot()
    assert snapshot["enabled"] is False
    assert snapshot["lease_reclaim"]["status"] == "disabled"
    assert snapshot["ready_queue_sync"]["status"] == "disabled"
    assert snapshot["branch_yield_recompute"]["status"] == "disabled"
    assert snapshot["generated_site_crawler_schedule_enqueue"]["status"] == "disabled"
    assert snapshot["generated_site_crawler_schedule_cursor_advance"]["status"] == "disabled"
    assert snapshot["generated_crawler_automation_stale_reclaim"]["status"] == "disabled"
    assert snapshot["generated_payload_worker_lease_expire_stale"]["status"] == "disabled"
    assert snapshot["generated_payload_work_item_reclaim"]["status"] == "disabled"
    assert snapshot["generated_payload_quality_notification_reclaim"]["status"] == "disabled"
    assert snapshot["search_index_coverage_repair"]["status"] == "disabled"
    assert snapshot["search_index_work_item_reclaim"]["status"] == "disabled"
    assert snapshot["search_index_worker_lease_expire_stale"]["status"] == "disabled"
    assert snapshot["search_index_worker_fleet_recommendation_record"]["status"] == "disabled"
    assert snapshot["search_index_worker_fleet_target_record"]["status"] == "disabled"
    assert snapshot["search_index_worker_fleet_target_reclaim"]["status"] == "disabled"
    assert snapshot["frontier_attempt_cold_export_manifest"]["status"] == "disabled"
    assert snapshot["frontier_attempt_cold_export_artifact"]["status"] == "disabled"
    assert snapshot["frontier_worker_tick"]["status"] == "disabled"


def test_disabled_service_start_is_a_noop() -> None:
    runner = MagicMock()
    service = _make_service(frontier_runner=runner, enabled=False)

    async def run() -> None:
        await service.start()
        await asyncio.sleep(0.02)
        await service.stop()

    asyncio.run(run())

    runner.expire_stale_leases.assert_not_called()


def test_enabled_service_loop_invokes_tick_until_stop_signal() -> None:
    runner = MagicMock()
    service = _make_service(frontier_runner=runner)

    async def run() -> None:
        await service.start()
        # Allow the loop to tick at least a couple of times.
        await asyncio.sleep(0.05)
        await service.stop()

    asyncio.run(run())

    assert runner.expire_stale_leases.call_count >= 1
    assert runner.sync_frontier_ready_queue.call_count >= 1
    runner.frontier_worker_tick.assert_not_called()


def test_enabled_service_loop_invokes_branch_yield_recompute_when_service_configured() -> None:
    topic_learning = MagicMock()
    service = _make_service(topic_learning_service=topic_learning)

    async def run() -> None:
        await service.start()
        await asyncio.sleep(0.1)
        await service.stop()

    asyncio.run(run())

    assert topic_learning.recompute_branch_yield_metrics.call_count >= 1


def test_enabled_service_loop_invokes_generated_site_crawler_schedule_enqueue_when_service_configured() -> None:
    site_crawlers = MagicMock()
    service = _make_service(
        generated_site_crawler_service=site_crawlers,
        generated_site_crawler_schedule_enqueue_interval_seconds=0.01,
        generated_site_crawler_schedule_cursor_advance_interval_seconds=0.01,
        generated_payload_worker_lease_expire_stale_interval_seconds=0.01,
        generated_payload_work_item_reclaim_interval_seconds=0.01,
        generated_payload_quality_notification_reclaim_interval_seconds=0.01,
    )

    async def run() -> None:
        await service.start()
        await asyncio.sleep(0.05)
        await service.stop()

    asyncio.run(run())

    assert site_crawlers.record_due_schedule_requests.call_count >= 1
    assert site_crawlers.advance_terminal_schedule_cursors.call_count >= 1
    assert site_crawlers.expire_stale_payload_extraction_worker_leases.call_count >= 1
    assert site_crawlers.reclaim_expired_payload_extraction_work_items.call_count >= 1
    assert site_crawlers.reclaim_expired_payload_quality_alert_notification_claims.call_count >= 1


def test_enabled_service_loop_invokes_generated_crawler_automation_stale_reclaim_when_service_configured() -> None:
    generated_runs = MagicMock()
    service = _make_service(
        generated_script_run_service=generated_runs,
        generated_crawler_automation_stale_reclaim_interval_seconds=0.01,
    )

    async def run() -> None:
        await service.start()
        await asyncio.sleep(0.05)
        await service.stop()

    asyncio.run(run())

    assert generated_runs.reclaim_stale_generated_crawler_automation_requests.call_count >= 1


def test_enabled_service_loop_invokes_search_index_coverage_repair() -> None:
    repair = MagicMock(return_value={"profile": "search-index-coverage-repair-enqueue-sweep-v1"})
    service = _make_service(
        search_index_coverage_repair_fn=repair,
        search_index_coverage_repair_interval_seconds=0.01,
    )

    async def run() -> None:
        await service.start()
        await asyncio.sleep(0.05)
        await service.stop()

    asyncio.run(run())

    assert repair.call_count >= 1


def test_enabled_service_loop_invokes_search_index_work_item_reclaim() -> None:
    reclaim = MagicMock(return_value={"profile": "search-index-work-item-expired-claim-reclaim-v1"})
    service = _make_service(
        search_index_work_item_reclaim_fn=reclaim,
        search_index_work_item_reclaim_interval_seconds=0.01,
    )

    async def run() -> None:
        await service.start()
        await asyncio.sleep(0.05)
        await service.stop()

    asyncio.run(run())

    assert reclaim.call_count >= 1


def test_enabled_service_loop_invokes_search_index_worker_lease_expire_stale() -> None:
    expire = MagicMock(return_value={"profile": "search-index-worker-lease-expire-stale-v1"})
    service = _make_service(
        search_index_worker_lease_expire_stale_fn=expire,
        search_index_worker_lease_expire_stale_interval_seconds=0.01,
    )

    async def run() -> None:
        await service.start()
        await asyncio.sleep(0.05)
        await service.stop()

    asyncio.run(run())

    assert expire.call_count >= 1


def test_enabled_service_loop_invokes_search_index_worker_fleet_recommendation_record() -> None:
    record = MagicMock(return_value={"profile": "search-index-work-item-worker-fleet-recommendation-record-v1"})
    service = _make_service(
        search_index_worker_fleet_recommendation_record_fn=record,
        search_index_worker_fleet_recommendation_interval_seconds=0.01,
    )

    async def run() -> None:
        await service.start()
        await asyncio.sleep(0.05)
        await service.stop()

    asyncio.run(run())

    assert record.call_count >= 1


def test_enabled_service_loop_invokes_search_index_worker_fleet_target_record() -> None:
    record = MagicMock(return_value={"profile": "search-index-worker-fleet-target-record-v1"})
    service = _make_service(
        search_index_worker_fleet_target_record_fn=record,
        search_index_worker_fleet_target_interval_seconds=0.01,
    )

    async def run() -> None:
        await service.start()
        await asyncio.sleep(0.05)
        await service.stop()

    asyncio.run(run())

    assert record.call_count >= 1


def test_enabled_service_loop_invokes_search_index_worker_fleet_target_reclaim() -> None:
    reclaim = MagicMock(return_value={"profile": "search-index-worker-fleet-target-expired-claim-reclaim-v1"})
    service = _make_service(
        search_index_worker_fleet_target_reclaim_fn=reclaim,
        search_index_worker_fleet_target_reclaim_interval_seconds=0.01,
    )

    async def run() -> None:
        await service.start()
        await asyncio.sleep(0.05)
        await service.stop()

    asyncio.run(run())

    assert reclaim.call_count >= 1


def test_enabled_service_loop_invokes_frontier_attempt_cold_export_manifest() -> None:
    runner = MagicMock()
    service = _make_service(frontier_runner=runner)

    async def run() -> None:
        await service.start()
        await asyncio.sleep(0.05)
        await service.stop()

    asyncio.run(run())

    assert runner.record_frontier_attempt_cold_export_manifest.call_count >= 1


def test_enabled_service_loop_invokes_frontier_attempt_cold_export_artifact() -> None:
    runner = MagicMock()
    service = _make_service(frontier_runner=runner)

    async def run() -> None:
        await service.start()
        await asyncio.sleep(0.05)
        await service.stop()

    asyncio.run(run())

    assert runner.export_pending_frontier_attempt_cold_export_artifacts.call_count >= 1


def test_enabled_service_loop_invokes_frontier_worker_tick_when_assignment_configured() -> None:
    runner = MagicMock()
    assignment = BackgroundWorkerTickAssignment(worker_id="worker-a", shard_id=7, worker_lease_generation=4)
    service = _make_service(
        frontier_runner=runner,
        frontier_worker_tick_assignments=(assignment,),
    )

    async def run() -> None:
        await service.start()
        await asyncio.sleep(0.05)
        await service.stop()

    asyncio.run(run())

    assert runner.frontier_worker_tick.call_count >= 1


def test_lifespan_helper_starts_and_stops_service() -> None:
    """``maintenance_lifespan`` must call ``start`` on entry and ``stop`` on exit."""

    from webarchiver.api.background_maintenance import maintenance_lifespan

    service = MagicMock()
    service.start = MagicMock(return_value=_noop_coroutine())
    service.stop = MagicMock(return_value=_noop_coroutine())

    async def run() -> None:
        async with maintenance_lifespan(service):
            pass

    asyncio.run(run())

    service.start.assert_called_once()
    service.stop.assert_called_once()


async def _noop_coroutine() -> None:
    return None


def test_background_maintenance_config_defaults_to_disabled() -> None:
    """The service must default to *disabled* so tests and one-off CLI runs are not
    surprised by background traffic."""

    config = BackgroundMaintenanceConfig()
    assert config.enabled is False
    assert config.lease_reclaim_interval_seconds > 0
    assert config.lease_reclaim_batch_size >= 1
    assert config.ready_queue_sync_interval_seconds > 0
    assert config.ready_queue_sync_batch_size >= 1
    assert config.branch_yield_recompute_interval_seconds > 0
    assert config.frontier_worker_tick_interval_seconds > 0
    assert config.frontier_worker_tick_assignments == ()
    assert config.generated_site_crawler_schedule_enqueue_interval_seconds > 0
    assert config.generated_site_crawler_schedule_enqueue_batch_size >= 1
    assert config.generated_site_crawler_schedule_cursor_advance_interval_seconds > 0
    assert config.generated_site_crawler_schedule_cursor_advance_batch_size >= 1
    assert config.generated_crawler_automation_stale_reclaim_interval_seconds > 0
    assert config.generated_crawler_automation_stale_reclaim_batch_size >= 1
    assert config.generated_crawler_automation_stale_reclaim_max_stalled_count >= 1
    assert config.generated_payload_worker_lease_expire_stale_interval_seconds > 0
    assert config.generated_payload_worker_lease_expire_stale_batch_size >= 1
    assert config.generated_payload_work_item_reclaim_interval_seconds > 0
    assert config.generated_payload_work_item_reclaim_batch_size >= 1
    assert config.generated_payload_work_item_reclaim_retry_delay_seconds >= 0
    assert config.generated_payload_quality_notification_reclaim_interval_seconds > 0
    assert config.generated_payload_quality_notification_reclaim_batch_size >= 1
    assert config.generated_payload_quality_notification_reclaim_retry_delay_seconds >= 0
    assert config.search_index_coverage_repair_interval_seconds > 0
    assert config.search_index_coverage_repair_batch_size >= 1
    assert config.search_index_work_item_reclaim_interval_seconds > 0
    assert config.search_index_work_item_reclaim_batch_size >= 1
    assert config.search_index_work_item_reclaim_retry_delay_seconds >= 0
    assert config.search_index_worker_lease_expire_stale_interval_seconds > 0
    assert config.search_index_worker_lease_expire_stale_batch_size >= 1
    assert config.search_index_worker_fleet_recommendation_interval_seconds > 0
    assert config.search_index_worker_fleet_recommendation_limit >= 1
    assert config.search_index_worker_fleet_recommendation_expiring_soon_seconds >= 0
    assert config.search_index_worker_fleet_recommendation_heartbeat_stale_after_seconds >= 1
    assert config.search_index_worker_fleet_recommendation_target_ready_backlog_per_worker >= 1
    assert config.search_index_worker_fleet_recommendation_max_recommended_worker_count >= 1
    assert config.search_index_worker_fleet_recommendation_worker_group
    assert config.search_index_worker_fleet_recommendation_force_record is False
    assert config.search_index_worker_fleet_target_interval_seconds > 0
    assert config.search_index_worker_fleet_target_recommendation_limit >= 1
    assert config.search_index_worker_fleet_target_min_worker_count >= 0
    assert config.search_index_worker_fleet_target_max_worker_count >= 1
    assert config.search_index_worker_fleet_target_worker_group
    assert config.search_index_worker_fleet_target_force_record is False
    assert config.search_index_worker_fleet_target_reclaim_interval_seconds > 0
    assert config.search_index_worker_fleet_target_reclaim_batch_size >= 1
    assert config.search_index_worker_fleet_target_reclaim_worker_group
    assert config.frontier_attempt_cold_export_manifest_interval_seconds > 0
    assert config.frontier_attempt_cold_export_manifest_batch_size >= 1
    assert config.frontier_attempt_cold_export_manifest_cutoff_age_seconds >= 1
    assert config.frontier_attempt_cold_export_artifact_interval_seconds > 0
    assert config.frontier_attempt_cold_export_artifact_batch_size >= 1
    assert config.advisory_locks_enabled is False


def test_background_worker_tick_assignment_rejects_invalid_values() -> None:
    with pytest.raises(ValueError, match="worker_id is required"):
        BackgroundWorkerTickAssignment(worker_id="", shard_id=7, worker_lease_generation=4)
    with pytest.raises(ValueError, match="shard_id must be >= 0"):
        BackgroundWorkerTickAssignment(worker_id="worker-a", shard_id=-1, worker_lease_generation=4)
    with pytest.raises(ValueError, match="worker_lease_generation must be >= 1"):
        BackgroundWorkerTickAssignment(worker_id="worker-a", shard_id=7, worker_lease_generation=0)


def test_build_default_background_maintenance_service_parses_worker_tick_assignments(monkeypatch) -> None:
    from webarchiver.api.background_maintenance import build_default_background_maintenance_service

    monkeypatch.setenv("WEBARCHIVER_BRANCH_YIELD_RECOMPUTE_INTERVAL_SECONDS", "17.5")
    monkeypatch.setenv("WEBARCHIVER_FRONTIER_WORKER_TICK_INTERVAL_SECONDS", "2.5")
    monkeypatch.setenv("WEBARCHIVER_FRONTIER_WORKER_TICK_ASSIGNMENTS", "worker-a:7:4,worker-b:8:5:30")
    monkeypatch.setenv("WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_ENQUEUE_INTERVAL_SECONDS", "19.5")
    monkeypatch.setenv("WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_ENQUEUE_BATCH_SIZE", "37")
    monkeypatch.setenv("WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCE_INTERVAL_SECONDS", "23.5")
    monkeypatch.setenv("WEBARCHIVER_GENERATED_SITE_CRAWLER_SCHEDULE_CURSOR_ADVANCE_BATCH_SIZE", "41")
    monkeypatch.setenv("WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_INTERVAL_SECONDS", "29.5")
    monkeypatch.setenv("WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_BATCH_SIZE", "43")
    monkeypatch.setenv("WEBARCHIVER_GENERATED_CRAWLER_AUTOMATION_STALE_RECLAIM_MAX_STALLED_COUNT", "9")
    monkeypatch.setenv("WEBARCHIVER_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS", "33.5")
    monkeypatch.setenv("WEBARCHIVER_GENERATED_PAYLOAD_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE", "45")
    monkeypatch.setenv("WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_INTERVAL_SECONDS", "34.5")
    monkeypatch.setenv("WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_BATCH_SIZE", "46")
    monkeypatch.setenv("WEBARCHIVER_GENERATED_PAYLOAD_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS", "62")
    monkeypatch.setenv("WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_INTERVAL_SECONDS", "35.5")
    monkeypatch.setenv("WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_BATCH_SIZE", "48")
    monkeypatch.setenv("WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_RETRY_DELAY_SECONDS", "64")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_INTERVAL_SECONDS", "31.5")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_BATCH_SIZE", "47")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_INTERVAL_SECONDS", "37.5")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_BATCH_SIZE", "53")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS", "61")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_INTERVAL_SECONDS", "39.5")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORKER_LEASE_EXPIRE_STALE_BATCH_SIZE", "57")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_INTERVAL_SECONDS", "44.5")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_LIMIT", "67")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_EXPIRING_SOON_SECONDS", "71")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_HEARTBEAT_STALE_AFTER_SECONDS", "73")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_TARGET_READY_BACKLOG_PER_WORKER", "79")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_MAX_RECOMMENDED_WORKER_COUNT", "83")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_WORKER_GROUP", "primary")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_RECOMMENDATION_FORCE_RECORD", "true")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_INTERVAL_SECONDS", "45.5")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECOMMENDATION_LIMIT", "69")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_MIN_WORKER_COUNT", "2")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_MAX_WORKER_COUNT", "85")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_WORKER_GROUP", "primary-target")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_FORCE_RECORD", "true")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_INTERVAL_SECONDS", "46.5")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_BATCH_SIZE", "89")
    monkeypatch.setenv("WEBARCHIVER_SEARCH_INDEX_WORKER_FLEET_TARGET_RECLAIM_WORKER_GROUP", "target-reclaim")
    monkeypatch.setenv("WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_MANIFEST_INTERVAL_SECONDS", "41.5")
    monkeypatch.setenv("WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_MANIFEST_BATCH_SIZE", "59")
    monkeypatch.setenv("WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_MANIFEST_CUTOFF_AGE_SECONDS", "7200")
    monkeypatch.setenv("WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_ARTIFACT_INTERVAL_SECONDS", "43.5")
    monkeypatch.setenv("WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_ARTIFACT_BATCH_SIZE", "11")
    monkeypatch.setenv("WEBARCHIVER_BACKGROUND_MAINTENANCE_ADVISORY_LOCKS_ENABLED", "true")

    service = build_default_background_maintenance_service()

    assert service.config.frontier_worker_tick_interval_seconds == 2.5
    assert service.config.branch_yield_recompute_interval_seconds == 17.5
    assert service.config.generated_site_crawler_schedule_enqueue_interval_seconds == 19.5
    assert service.config.generated_site_crawler_schedule_enqueue_batch_size == 37
    assert service.config.generated_site_crawler_schedule_cursor_advance_interval_seconds == 23.5
    assert service.config.generated_site_crawler_schedule_cursor_advance_batch_size == 41
    assert service.config.generated_crawler_automation_stale_reclaim_interval_seconds == 29.5
    assert service.config.generated_crawler_automation_stale_reclaim_batch_size == 43
    assert service.config.generated_crawler_automation_stale_reclaim_max_stalled_count == 9
    assert service.config.generated_payload_worker_lease_expire_stale_interval_seconds == 33.5
    assert service.config.generated_payload_worker_lease_expire_stale_batch_size == 45
    assert service.config.generated_payload_work_item_reclaim_interval_seconds == 34.5
    assert service.config.generated_payload_work_item_reclaim_batch_size == 46
    assert service.config.generated_payload_work_item_reclaim_retry_delay_seconds == 62
    assert service.config.generated_payload_quality_notification_reclaim_interval_seconds == 35.5
    assert service.config.generated_payload_quality_notification_reclaim_batch_size == 48
    assert service.config.generated_payload_quality_notification_reclaim_retry_delay_seconds == 64
    assert service.config.search_index_coverage_repair_interval_seconds == 31.5
    assert service.config.search_index_coverage_repair_batch_size == 47
    assert service.config.search_index_work_item_reclaim_interval_seconds == 37.5
    assert service.config.search_index_work_item_reclaim_batch_size == 53
    assert service.config.search_index_work_item_reclaim_retry_delay_seconds == 61
    assert service.config.search_index_worker_lease_expire_stale_interval_seconds == 39.5
    assert service.config.search_index_worker_lease_expire_stale_batch_size == 57
    assert service.config.search_index_worker_fleet_recommendation_interval_seconds == 44.5
    assert service.config.search_index_worker_fleet_recommendation_limit == 67
    assert service.config.search_index_worker_fleet_recommendation_expiring_soon_seconds == 71
    assert service.config.search_index_worker_fleet_recommendation_heartbeat_stale_after_seconds == 73
    assert service.config.search_index_worker_fleet_recommendation_target_ready_backlog_per_worker == 79
    assert service.config.search_index_worker_fleet_recommendation_max_recommended_worker_count == 83
    assert service.config.search_index_worker_fleet_recommendation_worker_group == "primary"
    assert service.config.search_index_worker_fleet_recommendation_force_record is True
    assert service.config.search_index_worker_fleet_target_interval_seconds == 45.5
    assert service.config.search_index_worker_fleet_target_recommendation_limit == 69
    assert service.config.search_index_worker_fleet_target_min_worker_count == 2
    assert service.config.search_index_worker_fleet_target_max_worker_count == 85
    assert service.config.search_index_worker_fleet_target_worker_group == "primary-target"
    assert service.config.search_index_worker_fleet_target_force_record is True
    assert service.config.search_index_worker_fleet_target_reclaim_interval_seconds == 46.5
    assert service.config.search_index_worker_fleet_target_reclaim_batch_size == 89
    assert service.config.search_index_worker_fleet_target_reclaim_worker_group == "target-reclaim"
    assert service.config.frontier_attempt_cold_export_manifest_interval_seconds == 41.5
    assert service.config.frontier_attempt_cold_export_manifest_batch_size == 59
    assert service.config.frontier_attempt_cold_export_manifest_cutoff_age_seconds == 7200
    assert service.config.frontier_attempt_cold_export_artifact_interval_seconds == 43.5
    assert service.config.frontier_attempt_cold_export_artifact_batch_size == 11
    assert service.config.frontier_worker_tick_assignments == (
        BackgroundWorkerTickAssignment(worker_id="worker-a", shard_id=7, worker_lease_generation=4),
        BackgroundWorkerTickAssignment(worker_id="worker-b", shard_id=8, worker_lease_generation=5, crawl_job_id=30),
    )
    assert service.config.advisory_locks_enabled is True


def test_background_maintenance_advisory_lock_uses_transaction_scope_in_postgres() -> None:
    postgres_url = os.environ.get("WEBARCHIVER_TEST_POSTGRES_URL")
    if not postgres_url:
        pytest.skip("set WEBARCHIVER_TEST_POSTGRES_URL to run PostgreSQL advisory lock integration test")

    engine, session_factory = build_session_factory(postgres_url)
    service = BackgroundMaintenanceService(
        frontier_runner=MagicMock(),
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True, advisory_locks_enabled=True),
    )
    lock_key = "background-maintenance:lease-reclaim"
    lock_id = service._advisory_lock_id(lock_key)
    observed: dict[str, bool] = {}

    class Runner:
        def expire_stale_leases(self, db, *, limit: int) -> None:
            observed["contender_acquired_while_tick_running"] = bool(
                db.execute(
                    text("SELECT pg_try_advisory_xact_lock(:lock_id)"),
                    {"lock_id": lock_id},
                ).scalar_one()
            )

    service = BackgroundMaintenanceService(
        frontier_runner=Runner(),
        session_factory=session_factory,
        config=BackgroundMaintenanceConfig(enabled=True, advisory_locks_enabled=True),
    )

    try:
        service.tick_lease_reclaim()
        with session_factory() as db:
            observed["acquired_after_tick"] = bool(
                db.execute(
                    text("SELECT pg_try_advisory_xact_lock(:lock_id)"),
                    {"lock_id": lock_id},
                ).scalar_one()
            )
    finally:
        engine.dispose()

    assert observed == {
        "contender_acquired_while_tick_running": False,
        "acquired_after_tick": True,
    }
