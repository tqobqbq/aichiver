from __future__ import annotations

import asyncio
import gc
import weakref
from threading import Event
from types import SimpleNamespace

import pytest

from webarchiver.api.runtime import (
    SiteAiRuntimeManager,
    SiteAiRuntimeUnavailable,
)
from webarchiver.route_packages.gates import (
    ExecutionGateQuarantine,
    GateKey,
    InProcessGateBackend,
)
from webarchiver.site_ai.runtime_dependencies import (
    ProductionRuntimeLimitsInvalid,
    ProductionRuntimeQuarantined,
)


class _Reconciler:
    def __init__(
        self,
        *,
        failures=(),
        error: Exception | None = None,
        report=None,
    ) -> None:
        self.failures = tuple(failures)
        self.error = error
        self.report = report
        self.last_report = None
        self.last_error = None
        self.started = 0
        self.stopped = 0
        self._task = None

    def reconcile_once(self):
        if self.error is not None:
            raise self.error
        if self.report is not None:
            return self.report
        return SimpleNamespace(failures=self.failures)

    def start(self) -> None:
        self.started += 1

    async def stop(self) -> None:
        self.stopped += 1


def _components(reconciler: _Reconciler):
    execution = SimpleNamespace(
        quarantine=SimpleNamespace(poisoned=False),
    )
    return SimpleNamespace(
        execution=execution,
        runner=object(),
        reconciler=reconciler,
        frontier_runner=object(),
        plan_runner=object(),
        archive_service=object(),
        console_service=object(),
    )


def test_runtime_build_failure_is_value_free_and_fail_closed() -> None:
    secret = "postgresql://user:do-not-print@example.invalid/db"

    def fail():
        raise RuntimeError(secret)

    manager = SiteAiRuntimeManager(fail)
    asyncio.run(manager.start())

    snapshot = manager.status_snapshot()
    assert snapshot["available"] is False
    assert snapshot["error_kind"] == "RuntimeError"
    assert secret not in repr(snapshot)
    with pytest.raises(SiteAiRuntimeUnavailable):
        manager.require_execution()


def test_invalid_persisted_limits_have_a_specific_readiness_failure() -> None:
    def fail() -> None:
        raise ProductionRuntimeLimitsInvalid(
            "runtime setting site_ai_runtime_pids must be a positive integer"
        )

    manager = SiteAiRuntimeManager(fail)

    asyncio.run(manager.start())

    snapshot = manager.status_snapshot()
    assert snapshot["available"] is False
    assert snapshot["ready"] is False
    assert snapshot["error_kind"] == "ProductionRuntimeLimitsInvalid"


def test_poisoned_startup_boundary_is_retained_and_cannot_retry() -> None:
    backend = InProcessGateBackend()
    calls = 0
    quarantine_ref: weakref.ReferenceType[ExecutionGateQuarantine] | None = None

    def fail():
        nonlocal calls, quarantine_ref
        calls += 1
        quarantine = ExecutionGateQuarantine()
        lease = backend.acquire_exclusive(GateKey.package_generation(7))
        assert lease is not None
        quarantine.poison(ConnectionError("sensitive database detail"))
        quarantine.hold(lease)
        quarantine_ref = weakref.ref(quarantine)
        raise ProductionRuntimeQuarantined(quarantine)

    manager = SiteAiRuntimeManager(fail)
    asyncio.run(manager.start())
    gc.collect()

    assert quarantine_ref is not None
    assert quarantine_ref() is not None
    snapshot = manager.status_snapshot()
    assert snapshot["available"] is False
    assert snapshot["ready"] is False
    assert snapshot["quarantined"] is True
    assert snapshot["quarantine"] == {
        "poisoned": True,
        "cause_type": "ConnectionError",
        "retained_leases": 1,
        "unverified_leases": 0,
    }
    assert "sensitive database detail" not in repr(snapshot)

    asyncio.run(manager.start())
    assert calls == 1
    with pytest.raises(SiteAiRuntimeUnavailable):
        manager.require_execution()


def test_reconciler_start_failure_retains_runtime_owned_quarantine() -> None:
    quarantine = ExecutionGateQuarantine()
    calls = 0

    class FailingReconciler(_Reconciler):
        def start(self) -> None:
            quarantine.poison(OSError("sensitive cleanup detail"))
            raise RuntimeError("sensitive startup detail")

    components = _components(FailingReconciler())
    components.execution.quarantine = quarantine

    def build():
        nonlocal calls
        calls += 1
        return components

    manager = SiteAiRuntimeManager(build)
    asyncio.run(manager.start())

    snapshot = manager.status_snapshot()
    assert snapshot["state"] == "unavailable"
    assert snapshot["quarantined"] is True
    assert snapshot["quarantine"]["cause_type"] == "OSError"
    assert "sensitive" not in repr(snapshot)

    asyncio.run(manager.start())
    assert calls == 1


def test_cancelled_start_settles_builder_and_retains_late_quarantine() -> None:
    entered = Event()
    finish = Event()

    def build():
        quarantine = ExecutionGateQuarantine()
        entered.set()
        assert finish.wait(timeout=2)
        quarantine.poison(ConnectionError("sensitive late failure"))
        raise ProductionRuntimeQuarantined(quarantine)

    manager = SiteAiRuntimeManager(build)

    async def exercise() -> None:
        startup = asyncio.create_task(manager.start())
        while not entered.is_set():
            await asyncio.sleep(0)
        startup.cancel()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await startup

    asyncio.run(exercise())

    snapshot = manager.status_snapshot()
    assert snapshot["state"] == "unavailable"
    assert snapshot["quarantined"] is True
    assert snapshot["quarantine"]["cause_type"] == "ConnectionError"
    assert "sensitive" not in repr(snapshot)


def test_cancelled_reconciliation_settles_thread_before_losing_runtime() -> None:
    entered = Event()
    finish = Event()
    quarantine = ExecutionGateQuarantine()

    class BlockingReconciler(_Reconciler):
        def reconcile_once(self):
            entered.set()
            assert finish.wait(timeout=2)
            quarantine.poison(OSError("sensitive reconcile failure"))
            return SimpleNamespace(failures=())

    components = _components(BlockingReconciler())
    components.execution.quarantine = quarantine
    manager = SiteAiRuntimeManager(lambda: components)

    async def exercise() -> None:
        startup = asyncio.create_task(manager.start())
        while not entered.is_set():
            await asyncio.sleep(0)
        startup.cancel()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await startup

    asyncio.run(exercise())

    snapshot = manager.status_snapshot()
    assert snapshot["state"] == "unavailable"
    assert snapshot["quarantined"] is True
    assert components.reconciler.started == 0


def test_cancelled_stop_keeps_runtime_visible_and_fail_closed() -> None:
    quarantine = ExecutionGateQuarantine()
    stop_entered = Event()

    class BlockingStopReconciler(_Reconciler):
        async def stop(self) -> None:
            quarantine.poison(OSError("sensitive stop failure"))
            stop_entered.set()
            await asyncio.Future()

    components = _components(BlockingStopReconciler())
    components.execution.quarantine = quarantine
    manager = SiteAiRuntimeManager(lambda: components)

    async def exercise() -> None:
        await manager.start()
        shutdown = asyncio.create_task(manager.stop())
        while not stop_entered.is_set():
            await asyncio.sleep(0)
        stopping = manager.status_snapshot()
        assert stopping["state"] == "stopping"
        assert stopping["quarantined"] is True
        shutdown.cancel()
        with pytest.raises(asyncio.CancelledError):
            await shutdown

    asyncio.run(exercise())

    snapshot = manager.status_snapshot()
    assert snapshot["state"] == "unavailable"
    assert snapshot["available"] is False
    assert snapshot["quarantined"] is True
    with pytest.raises(SiteAiRuntimeUnavailable):
        manager.require_runtime()


def test_runtime_starts_and_stops_one_reconciler() -> None:
    reconciler = _Reconciler()
    components = _components(reconciler)
    manager = SiteAiRuntimeManager(lambda: components)

    async def exercise() -> None:
        await manager.start()
        assert manager.require_execution() is components.execution
        assert manager.status_snapshot()["ready"] is True
        await manager.stop()

    asyncio.run(exercise())
    assert reconciler.started == 1
    assert reconciler.stopped == 1


def test_reconciler_failure_keeps_recovery_running_but_blocks_db_entry() -> None:
    reconciler = _Reconciler(failures=(object(),))
    manager = SiteAiRuntimeManager(lambda: _components(reconciler))
    asyncio.run(manager.start())

    snapshot = manager.status_snapshot()
    assert snapshot["available"] is True
    assert snapshot["ready"] is False
    assert snapshot["reconciler"]["failure_count"] == 1
    assert reconciler.started == 1
    with pytest.raises(SiteAiRuntimeUnavailable):
        manager.require_execution()

    asyncio.run(manager.stop())


def test_runtime_counts_failures_from_every_reconcile_component() -> None:
    from webarchiver.site_ai.workflow_runner import (
        ReconcileCycleReport,
        ReconcileFailure,
        ReconcileReport,
        StorageReconcileFailure,
        StorageReconcileReport,
    )

    report = ReconcileCycleReport(
        deletions=SimpleNamespace(failures=(object(),)),
        workflows=ReconcileReport(
            visited=(),
            progressed=(),
            failures=(ReconcileFailure(1, RuntimeError("workflow")),),
        ),
        storage=StorageReconcileReport(
            scanned_packages=(),
            orphan_updating_packages=(),
            removed_orphan_refs=(),
            removed_orphan_releases=(),
            removed_orphan_runtime_packages=(),
            removed_orphan_candidate_jobs=(),
            repaired_runtime_pointers=(),
            failures=(StorageReconcileFailure("package:1", RuntimeError("storage")),),
        ),
        maintenance=None,
        maintenance_error=None,
    )
    manager = SiteAiRuntimeManager(
        lambda: _components(_Reconciler(report=report))
    )
    asyncio.run(manager.start())

    snapshot = manager.status_snapshot()
    assert snapshot["ready"] is False
    assert snapshot["reconciler"]["failure_count"] == 3
    with pytest.raises(SiteAiRuntimeUnavailable):
        manager.require_execution()

    asyncio.run(manager.stop())
