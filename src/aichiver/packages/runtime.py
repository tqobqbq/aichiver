"""The application's package runtime: one resident Cell per package, calls in order."""
from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Condition, Event, RLock
import time
from uuid import uuid4

from aichiver.packages.cell import CURRENT_CANCELLATION, Cell, RunCancellation
from aichiver.packages.contracts import (
    CallObservations, CancellationSignal, Invocation, PackageCallCancelled,
    PackageCallCycle, PackageDraining, PackageRevisionChanged, PackageRuntimeError,
    PackageUnavailable,
)
from aichiver.packages.source.contracts import RuntimeSnapshot
from aichiver.packages.template import TemplateProcess

SourceResolver = Callable[[int], RuntimeSnapshot]
EnvironmentFactory = Callable[[RuntimeSnapshot, "PackageRuntime"], object]
FailureHandler = Callable[[RuntimeSnapshot, Invocation, Exception], None]
_CALL_STACK: ContextVar[tuple[int, ...]] = ContextVar("aichiver_package_call_stack", default=())
_POLL_SECONDS = 0.02
_LOG = logging.getLogger(__name__)


@dataclass(eq=False)
class _Run:
    """One accepted call: queued in its package FIFO, then running on a Cell."""

    run_id: str
    package_id: int
    entry: str
    control: RunCancellation
    state: str = "queued"
    cell: Cell | None = None
    finished: Event = field(default_factory=Event)
    failures: list[BaseException] = field(default_factory=list)
    cleanup_error: BaseException | None = None

    def status(self) -> dict[str, object]:
        cell = self.cell
        return {
            "run_id": self.run_id, "package_id": self.package_id, "entry": self.entry,
            "state": self.state,
            "revision": None if cell is None else cell.revision,
            "pid": None if cell is None else cell.pid,
        }


@dataclass(eq=False)
class _Package:
    queue: deque[_Run] = field(default_factory=deque)
    running: _Run | None = None
    cell: Cell | None = None
    blocked: bool = False

    @property
    def empty(self) -> bool:
        return self.cell is None and self.running is None and not self.queue and not self.blocked


class PackageRuntime:
    def __init__(self, source_resolver: SourceResolver, *, environment_factory: EnvironmentFactory,
                 pycache: Path | None = None, cell_target: int = 16,
                 startup_timeout: float = 30.0, shutdown_timeout: float = 5.0,
                 default_timeout: float | None = 300.0, lifecycle_timeout: float = 300.0,
                 failure_handler: FailureHandler | None = None):
        self._source_resolver = source_resolver
        self._environment_factory = environment_factory
        self._failure_handler = failure_handler
        self._owned_pycache = TemporaryDirectory(prefix="aichiver-pycache-") if pycache is None else None
        self._pycache = Path(self._owned_pycache.name) if pycache is None else Path(pycache)
        self._cell_target = cell_target
        self._startup_timeout = startup_timeout
        self._shutdown_timeout = shutdown_timeout
        self._default_timeout = default_timeout
        self._lifecycle_timeout = lifecycle_timeout
        self._template = TemplateProcess()
        self._packages: dict[int, _Package] = {}
        # Packages whose Cell is idle, least recently used first.
        self._idle: OrderedDict[int, None] = OrderedDict()
        self.runs: dict[str, _Run] = {}
        self._condition = Condition(RLock())
        self._closed = False

    def call(self, package_id: int, entry: str, function_name: str,
             kwargs: Mapping[str, object], *, url: str | None = None,
             timeout: float | None = None, expected_revision: str | None = None,
             observations: CallObservations | None = None) -> object:
        """Queue one call in its package FIFO and run it on that package's Cell."""
        seconds = self._default_timeout if timeout is None else timeout
        stack = _CALL_STACK.get()
        if package_id in stack:
            raise PackageCallCycle(f"cross-package call cycle: {(*stack, package_id)}")
        control = RunCancellation(CURRENT_CANCELLATION.get())
        control.deadline = None if seconds is None else time.monotonic() + seconds
        invocation = Invocation(package_id, entry, function_name, kwargs, url=url, deadline=control.deadline)
        control.raise_if_cancelled()
        run = _Run(uuid4().hex, package_id, entry, control)
        with self._condition:
            self._require_open()
            slot = self._packages.setdefault(package_id, _Package())
            if slot.blocked:
                raise PackageDraining(f"package {package_id} is draining")
            slot.queue.append(run)
            self._idle.pop(package_id, None)
            self.runs[run.run_id] = run
        token = _CALL_STACK.set((*stack, package_id))
        try:
            self._wait_turn(slot, run)
            result = self._execute(slot, run, invocation, expected_revision, observations or CallObservations())
        except BaseException as failure:
            cleanup = self._finish(slot, run)
            if cleanup is not None:
                failure.add_note(str(cleanup))
            raise
        finally:
            _CALL_STACK.reset(token)
        cleanup = self._finish(slot, run)
        if cleanup is not None:
            raise cleanup
        return result

    def cancel(self, run_id: str) -> bool:
        """Stop one call and wait until its host resources have been reclaimed."""
        with self._condition:
            run = self.runs.get(run_id)
        if run is None:
            return False
        self._stop(run, PackageCallCancelled("package run was cancelled"))
        run.finished.wait()
        if run.cleanup_error is not None:
            raise run.cleanup_error
        return True

    @contextmanager
    def drain(self, package_id: int) -> Iterator[None]:
        """Refuse new calls, finish every accepted call, then retire the Cell."""
        if package_id in _CALL_STACK.get():
            raise PackageCallCycle("cannot drain a package in the current call stack")
        with self._condition:
            self._require_open()
            slot = self._packages.setdefault(package_id, _Package())
            if slot.blocked:
                raise PackageDraining(f"package {package_id} is already draining")
            slot.blocked = True
            self._idle.pop(package_id, None)
        try:
            with self._condition:
                self._condition.wait_for(lambda: slot.running is None and not slot.queue)
                cell, slot.cell = slot.cell, None
            if cell is not None:
                cell.close()
            yield
        finally:
            with self._condition:
                slot.blocked = False
                if slot.empty and self._packages.get(package_id) is slot:
                    del self._packages[package_id]
                self._condition.notify_all()

    def validate(self, snapshot: RuntimeSnapshot, *, deadline_monotonic: float | None = None,
                 cancellation: CancellationSignal | None = None) -> None:
        """Import every fixed entry of an exact source and run prepare → trial → ROLLBACK."""
        self._lifecycle(snapshot, "validate", commit=False, kwargs={},
                        deadline_monotonic=deadline_monotonic, cancellation=cancellation)

    def prepare(self, snapshot: RuntimeSnapshot, *, activation: Mapping[str, object] | None = None,
                deadline_monotonic: float | None = None) -> None:
        """Run an exact source's prepare and COMMIT it with the host activation facts."""
        self._lifecycle(snapshot, "prepare", commit=True, kwargs=activation or {},
                        deadline_monotonic=deadline_monotonic, cancellation=None)

    def close(self) -> None:
        with self._condition:
            if self._closed:
                return
            self._closed = True
            runs = tuple(self.runs.values())
        for run in runs:
            self._stop(run, PackageCallCancelled("package runtime is closing"))
        failures = []
        for run in runs:
            run.finished.wait()
            if run.cleanup_error is not None:
                failures.append(run.cleanup_error)
        with self._condition:
            cells = [slot.cell for slot in self._packages.values() if slot.cell is not None]
            self._packages.clear()
            self._idle.clear()
        for cell in cells:
            try:
                cell.close()
            except BaseException as failure:
                failures.append(failure)
        for close in (self._template.close, *(() if self._owned_pycache is None else (self._owned_pycache.cleanup,))):
            try:
                close()
            except BaseException as failure:
                failures.append(failure)
        if failures:
            raise BaseExceptionGroup("PackageRuntime close failed", failures)

    def status_snapshot(self) -> dict[str, object]:
        with self._condition:
            return {
                "closed": self._closed,
                "cell_target": self._cell_target,
                "active_count": len(self.runs),
                "blocked_package_ids": sorted(
                    package for package, slot in self._packages.items() if slot.blocked
                ),
                "runs": [run.status() for run in self.runs.values()],
                "cells": [
                    slot.cell.status() for slot in self._packages.values() if slot.cell is not None
                ],
            }

    def _wait_turn(self, slot: _Package, run: _Run) -> None:
        with self._condition:
            while slot.running is not None or slot.queue[0] is not run:
                run.control.raise_if_cancelled()
                self._condition.wait(_POLL_SECONDS)
            run.control.raise_if_cancelled()
            slot.queue.popleft()
            slot.running = run
            run.state = "running"

    def _execute(self, slot: _Package, run: _Run, invocation: Invocation,
                 expected_revision: str | None, observations: CallObservations) -> object:
        # Database and export I/O must not hold the runtime lock.
        snapshot = self._source_resolver(run.package_id)
        run.control.raise_if_cancelled()
        if expected_revision is not None and snapshot.revision != expected_revision:
            raise PackageRevisionChanged("package current source changed before the call")
        try:
            cell = slot.cell
            if cell is not None and (not cell.alive or cell.revision != snapshot.revision):
                slot.cell = None
                self._retire(cell, run)
                cell = None
            if cell is None:
                cell = self._start(snapshot, run)
                slot.cell = cell
            run.cell = cell
            return self._run_on(cell, snapshot, invocation, run, observations)
        except (PackageCallCancelled, PackageDraining, PackageUnavailable, PackageRevisionChanged):
            raise
        except Exception as failure:
            # Only diagnose an unhandled task failure, after its outer transaction
            # exits. A nested admission error propagates to that task (or to
            # lifecycle validation); reporting it here could lock its parent's rows.
            # Persist the pause before releasing the outer task's FIFO slot.
            if self._failure_handler is not None and len(_CALL_STACK.get()) == 1:
                self._failure_handler(snapshot, invocation, failure)
            raise

    def _lifecycle(self, snapshot: RuntimeSnapshot, function_name: str, *, commit: bool,
                   kwargs: Mapping[str, object], deadline_monotonic: float | None,
                   cancellation: CancellationSignal | None) -> None:
        control = RunCancellation(cancellation if cancellation is not None else CURRENT_CANCELLATION.get())
        deadline = time.monotonic() + self._lifecycle_timeout
        control.deadline = deadline if deadline_monotonic is None else min(deadline, deadline_monotonic)
        control.raise_if_cancelled()
        invocation = Invocation(
            snapshot.package_id, "lifecycle", function_name, kwargs,
            commit=commit, deadline=control.deadline,
        )
        run = _Run(uuid4().hex, snapshot.package_id, "lifecycle", control, state="running")
        with self._condition:
            self._require_open()
            self.runs[run.run_id] = run
        token = _CALL_STACK.set((*_CALL_STACK.get(), snapshot.package_id))
        cell = None
        try:
            cell = self._start(snapshot, run)
            run.cell = cell
            self._run_on(cell, snapshot, invocation, run, CallObservations())
        except BaseException as failure:
            cleanup = self._finish_lifecycle(run, cell)
            if cleanup is not None:
                failure.add_note(str(cleanup))
            raise
        finally:
            _CALL_STACK.reset(token)
        cleanup = self._finish_lifecycle(run, cell)
        if cleanup is not None:
            raise cleanup

    def _start(self, snapshot: RuntimeSnapshot, run: _Run) -> Cell:
        cell = Cell(
            snapshot, template=self._template, pycache=self._pycache,
            startup_timeout=self._startup_timeout, shutdown_timeout=self._shutdown_timeout,
        )
        run.cell = cell
        try:
            cell.start(run.control)
        except BaseException:
            self._retire(cell, run)
            run.cell = None
            raise
        return cell

    def _run_on(self, cell: Cell, snapshot: RuntimeSnapshot, invocation: Invocation,
                run: _Run, observations: CallObservations) -> object:
        environment = self._environment_factory(snapshot, self)
        token = CURRENT_CANCELLATION.set(run.control)
        try:
            return cell.run(invocation, environment, run.control, observations)
        finally:
            CURRENT_CANCELLATION.reset(token)

    def _finish(self, slot: _Package, run: _Run) -> BaseException | None:
        retire: list[Cell] = []
        with self._condition:
            if run in slot.queue:
                slot.queue.remove(run)
            if slot.running is run:
                slot.running = None
                if slot.cell is not None and not slot.cell.reusable:
                    retire.append(slot.cell)
                    slot.cell = None
            self.runs.pop(run.run_id, None)
            if slot.cell is not None and slot.running is None and not slot.queue and not slot.blocked:
                self._idle[run.package_id] = None
                self._idle.move_to_end(run.package_id)
            evicted = self._trim()
            if slot.empty and self._packages.get(run.package_id) is slot:
                del self._packages[run.package_id]
            self._condition.notify_all()
        for cell in retire:
            self._retire(cell, run)
        for cell in evicted:
            try:
                cell.close()
            except BaseException:
                _LOG.exception("retiring an idle package Cell failed")
        return self._settle(run)

    def _finish_lifecycle(self, run: _Run, cell: Cell | None) -> BaseException | None:
        if cell is not None:
            self._retire(cell, run)
        with self._condition:
            self.runs.pop(run.run_id, None)
            self._condition.notify_all()
        return self._settle(run)

    def _settle(self, run: _Run) -> BaseException | None:
        if run.failures:
            run.cleanup_error = BaseExceptionGroup("package call cleanup failed", run.failures)
        run.state = "finished" if run.cleanup_error is None else "cleanup_failed"
        run.finished.set()
        return run.cleanup_error

    def _trim(self) -> list[Cell]:
        """Retire idle Cells, least recently used first, down to the soft target."""
        live = sum(slot.cell is not None for slot in self._packages.values())
        evicted = []
        while live > self._cell_target and self._idle:
            package, _ = self._idle.popitem(last=False)
            slot = self._packages[package]
            evicted.append(slot.cell)
            slot.cell = None
            live -= 1
            if slot.empty:
                del self._packages[package]
        return evicted

    def _retire(self, cell: Cell, run: _Run) -> None:
        try:
            cell.close()
        except BaseException as failure:
            run.failures.append(failure)

    def _stop(self, run: _Run, failure: BaseException) -> None:
        run.control.stop(failure)
        cell = run.cell
        if cell is not None:
            cell.interrupt()
        with self._condition:
            self._condition.notify_all()

    def _require_open(self) -> None:
        if self._closed:
            raise PackageRuntimeError("PackageRuntime is closed")


__all__ = ["PackageRuntime", "SourceResolver"]
