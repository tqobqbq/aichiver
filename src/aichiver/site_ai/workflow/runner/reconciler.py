"""Periodic workflow, deletion, storage, and repository reconciliation."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from aichiver.site_ai.workflow.runner.models import (
    DeleteReconciler,
    ReconcileCycleReport,
)
from aichiver.site_ai.workflow.runner.runner import WorkflowRunner


class WorkflowReconciler:
    """Small lifecycle wrapper suitable for an application lifespan task."""

    def __init__(
        self,
        runner: WorkflowRunner,
        *,
        deletion_reconciler: DeleteReconciler | None = None,
        maintenance: Callable[[], Any] | None = None,
        interval_seconds: float = 1.0,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("reconciler interval must be positive")
        self.runner = runner
        self.deletion_reconciler = deletion_reconciler
        if maintenance is not None and not callable(maintenance):
            raise TypeError("maintenance must be callable or None")
        self.maintenance = maintenance
        self.interval_seconds = float(interval_seconds)
        self.last_report: ReconcileCycleReport | None = None
        self.last_error: BaseException | None = None
        self._stop: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None

    def reconcile_once(self) -> ReconcileCycleReport:
        deletions = (
            None
            if self.deletion_reconciler is None
            else self.deletion_reconciler.reconcile()
        )
        workflows = self.runner.reconcile()
        storage = self.runner.reconcile_storage()
        preliminary = ReconcileCycleReport(
            deletions=deletions,
            workflows=workflows,
            storage=storage,
            maintenance=None,
            maintenance_error=None,
        )
        if preliminary.failures or self.maintenance is None:
            return preliminary
        try:
            maintenance = self.maintenance()
        except BaseException as exc:
            return ReconcileCycleReport(
                deletions=deletions,
                workflows=workflows,
                storage=storage,
                maintenance=None,
                maintenance_error=exc,
            )
        return ReconcileCycleReport(
            deletions=deletions,
            workflows=workflows,
            storage=storage,
            maintenance=maintenance,
            maintenance_error=None,
        )

    def start(self) -> asyncio.Task[None]:
        if self._task is not None and not self._task.done():
            return self._task
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(
            self.run(self._stop),
            name="site-ai-workflow-reconciler",
        )
        return self._task

    async def stop(self) -> None:
        task = self._task
        stop = self._stop
        if task is None or stop is None:
            return
        stop.set()
        await task
        self._task = None
        self._stop = None

    async def run(self, stop: asyncio.Event) -> None:
        """Reconcile until stopped; blocking workflow work stays off the loop."""

        while not stop.is_set():
            try:
                self.last_report = await asyncio.to_thread(self.reconcile_once)
                self.last_error = None
            except asyncio.CancelledError:
                raise
            except BaseException as exc:
                # DB/storage outages are fail-closed facts, not a reason to
                # permanently lose the startup reconciler.
                self.last_error = exc
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.interval_seconds)
            except TimeoutError:
                pass
