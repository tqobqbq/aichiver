"""The resident scheduler and the control lock shared by operator actions."""

from __future__ import annotations

import logging
from collections.abc import Callable
from threading import Event, RLock, Thread
from typing import TYPE_CHECKING

from aichiver.infra.postgres_locks import CoordinatorLeadershipUnavailable
from aichiver.crawl.frontier.pool import CrawlPool

if TYPE_CHECKING:
    from aichiver.authoring.jobs import WorkflowService

_LOG = logging.getLogger(__name__)


class ResidentCoordinator:
    def __init__(
        self, pool: CrawlPool, workflow: WorkflowService, *,
        background_crawl_enabled: bool = True,
        runtime_failure_flush: Callable[[], object],
        runtime_failure_delay: Callable[[], float | None],
    ) -> None:
        self.pool = pool
        self.workflow = workflow
        self._background_crawl_enabled = background_crawl_enabled
        self._runtime_failure_delay = runtime_failure_delay
        self._runtime_failure_flush = runtime_failure_flush
        self.control_lock = RLock()
        self._stop = Event()
        self._thread: Thread | None = None
        self._workflow_thread: Thread | None = None
        self.error: str | None = None
        self.workflow_error: str | None = None

    @property
    def accepting(self) -> bool:
        return not self._stop.is_set()

    def start(self) -> None:
        if self._thread is not None or self._workflow_thread is not None or self._stop.is_set():
            raise RuntimeError("resident coordinator already started or stopped")
        self._thread = Thread(target=self._run, name="aichiver-coordinator", daemon=True)
        self._workflow_thread = Thread(
            target=self._run_workflow, name="aichiver-workflow", daemon=True,
        )
        self._thread.start()
        self._workflow_thread.start()

    def request_stop(self) -> None:
        """Stop new dispatch without waiting for accepted work to finish."""

        self._stop.set()
        self.workflow.wake()

    def stop(self) -> None:
        self.request_stop()
        for thread in (self._thread, self._workflow_thread):
            if thread is not None and thread.ident is not None:
                thread.join()
        self._thread = None
        self._workflow_thread = None

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.pool.crawl(
                    stop_requested=self._stop.is_set,
                    control_lock=self.control_lock,
                    background_crawl_enabled=self._background_crawl_enabled,
                )
                self.error = None
            except BaseException as failure:
                self._record_failure(failure, workflow=False)
            self._stop.wait(0.1 if self.error is None else 1.0)

    def _run_workflow(self) -> None:
        while not self._stop.is_set():
            try:
                self._runtime_failure_flush()
                self.workflow.reconcile()
                self.workflow_error = None
                delay = self._runtime_failure_delay()
            except BaseException as failure:
                self._record_failure(failure, workflow=True)
                self._stop.wait(1.0)
                continue
            if not self._stop.is_set():
                self.workflow.wait_for_work(delay)

    def _record_failure(self, failure: BaseException, *, workflow: bool) -> None:
        leadership_failure = _leadership_failure(failure)
        message = str(leadership_failure) if leadership_failure is not None else type(failure).__name__
        if workflow:
            self.workflow_error = message
        else:
            self.error = message
        if leadership_failure is not None or not isinstance(failure, Exception):
            self.request_stop()
            self.workflow.request_stop()
        _LOG.exception(
            "Coordinator leadership lost; scheduling stopped" if leadership_failure is not None
            else "Resident workflow failed" if workflow else "Coordinator iteration failed"
        )

    def status_snapshot(self) -> dict[str, object]:
        return {
            "accepting": self.accepting,
            "background_crawl_enabled": self._background_crawl_enabled,
            "running": self._thread is not None and self._thread.is_alive(),
            "error": self.error,
            "workflow_running": self._workflow_thread is not None and self._workflow_thread.is_alive(),
            "workflow_error": self.workflow_error,
            "frontier": self.pool.runner.status(),
        }


def _leadership_failure(failure: BaseException) -> CoordinatorLeadershipUnavailable | None:
    if isinstance(failure, CoordinatorLeadershipUnavailable):
        return failure
    if isinstance(failure, BaseExceptionGroup):
        for nested in failure.exceptions:
            found = _leadership_failure(nested)
            if found is not None:
                return found
    return None


__all__ = ["ResidentCoordinator"]
