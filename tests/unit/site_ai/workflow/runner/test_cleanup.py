from __future__ import annotations

import asyncio
from contextlib import contextmanager
from threading import RLock
from types import SimpleNamespace

import pytest

from aichiver.site_ai.workflow.runner.models import (
    CoordinationCommitOutcomeUnknown,
    ReconcileCycleReport,
    ReconcileFailure,
    ReconcileReport,
    StorageReconcileFailure,
    StorageReconcileReport,
)
from aichiver.site_ai.workflow.runner.reconciler import WorkflowReconciler
from aichiver.site_ai.workflow.runner.runner import WorkflowRunner


def test_coordination_commit_error_is_never_reported_as_a_clean_rollback() -> None:
    class Session:
        def commit(self) -> None:
            raise ConnectionError("commit acknowledgment lost")

    @contextmanager
    def session_scope():
        yield Session()

    runner = object.__new__(WorkflowRunner)
    runner._coordination_lock = RLock()
    runner.session_scope = session_scope
    runner.store_factory = lambda session: object()

    with pytest.raises(CoordinationCommitOutcomeUnknown):
        runner._write(lambda store: "result")


class _Runner:
    def __init__(self) -> None:
        self.events: list[str] = []

    def reconcile(self):
        self.events.append("workflow")
        return ReconcileReport(visited=(1,), progressed=(1,), failures=())

    def reconcile_storage(self):
        self.events.append("storage")
        return StorageReconcileReport(
            scanned_packages=(1,),
            orphan_updating_packages=(),
            removed_orphan_refs=(),
            removed_orphan_exports=(),
            removed_orphan_workspaces=(),
            restored_current_exports=(),
            failures=(),
        )


def test_reconciler_orders_delete_workflow_storage_and_maintenance() -> None:
    runner = _Runner()
    deletion = SimpleNamespace(
        reconcile=lambda: runner.events.append("delete") or SimpleNamespace(failures=())
    )
    reconciler = WorkflowReconciler(
        runner,  # type: ignore[arg-type]
        deletion_reconciler=deletion,
        maintenance=lambda: runner.events.append("maintenance") or "done",
    )

    report = reconciler.reconcile_once()

    assert runner.events == ["delete", "workflow", "storage", "maintenance"]
    assert report.maintenance == "done"
    assert report.failures == ()


def test_reconciler_has_idempotent_async_start_and_stop() -> None:
    reconciler = WorkflowReconciler(_Runner(), interval_seconds=0.01)  # type: ignore[arg-type]

    async def exercise() -> None:
        first = reconciler.start()
        assert reconciler.start() is first
        await asyncio.sleep(0)
        await reconciler.stop()
        await reconciler.stop()

    asyncio.run(exercise())


def test_reconcile_cycle_report_aggregates_owned_failures() -> None:
    workflow_failure = ReconcileFailure(1, RuntimeError("workflow"))
    storage_failure = StorageReconcileFailure("package:1", RuntimeError("storage"))
    deletion_failure = object()
    report = ReconcileCycleReport(
        deletions=SimpleNamespace(failures=(deletion_failure,)),
        workflows=ReconcileReport((), (), (workflow_failure,)),
        storage=StorageReconcileReport(
            scanned_packages=(),
            orphan_updating_packages=(),
            removed_orphan_refs=(),
            removed_orphan_exports=(),
            removed_orphan_workspaces=(),
            restored_current_exports=(),
            failures=(storage_failure,),
        ),
        maintenance=None,
        maintenance_error=None,
    )

    assert report.failures == (
        deletion_failure,
        workflow_failure,
        storage_failure,
    )
