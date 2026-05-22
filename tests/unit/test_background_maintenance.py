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
        **overrides,
    })
    return BackgroundMaintenanceService(
        frontier_runner=runner,
        topic_learning_service=topic_learning_service,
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
        await asyncio.sleep(0.05)
        await service.stop()

    asyncio.run(run())

    assert topic_learning.recompute_branch_yield_metrics.call_count >= 1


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
    monkeypatch.setenv("WEBARCHIVER_BACKGROUND_MAINTENANCE_ADVISORY_LOCKS_ENABLED", "true")

    service = build_default_background_maintenance_service()

    assert service.config.frontier_worker_tick_interval_seconds == 2.5
    assert service.config.branch_yield_recompute_interval_seconds == 17.5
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
