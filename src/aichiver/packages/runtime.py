"""The application's package runtime: one resident Cell per package, bounded concurrent calls."""
from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
import logging
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Condition, Event, RLock
import time
import traceback
from uuid import uuid4

from sqlalchemy.orm import Session

from site_package_sdk import PeriodicResult, ProcessUrlResult

from aichiver.capture.politeness.contracts import RateLimitDeferred
from aichiver.integer_limits import SIGNED_INT32_MAX
from aichiver.packages.cell import CURRENT_CANCELLATION, Cell, RunCancellation
from aichiver.packages.contract import check_package_structure
from aichiver.packages.contracts import (
    CONTROL_FAILURES, CallDeferred, CallObservations, CancellationSignal, HostProcessingError,
    Invocation, PackageCallCancelled, PackageCallTimedOut, PackageCallCycle, PackageDraining,
    PackageRevisionChanged, PackageRuntimeError, RouteState, ValidationReport,
)
from aichiver.packages.source.contracts import RuntimeSnapshot
from aichiver.packages.diagnostics import RuntimeDiagnostics
from aichiver.packages.failures import RuntimeFailureCategory, classify_runtime_failure, validation_error
from aichiver.packages.template import TemplateProcess

SourceResolver = Callable[[int], RuntimeSnapshot]
EnvironmentFactory = Callable[[RuntimeSnapshot, "PackageRuntime"], object]
FailureHandler = Callable[[RuntimeSnapshot, Invocation, Exception], None]
_CALL_STACK: ContextVar[tuple[int, ...]] = ContextVar("aichiver_package_call_stack", default=())
_LOG = logging.getLogger(__name__)
# Read-only entries neither wait behind nor block their package's other calls.
_READS = frozenset({("router", "render"), ("admission", "can_admit_url"), ("frontend", "read")})


def _kind(entry: str, function_name: str) -> str:
    if (entry, function_name) in _READS:
        return "read"
    return "parallel" if (entry, function_name) == ("router", "process_url") else "exclusive"


@dataclass(eq=False)
class _Run:
    """One accepted call: a writer waits in its package FIFO, a read starts at once."""

    run_id: str
    package_id: int
    entry: str
    control: RunCancellation
    function_name: str = ""
    url: str | None = None
    kind: str = "exclusive"
    accepted_at: float = field(default_factory=time.monotonic)
    started_at: float | None = None
    state: str = "queued"
    cell: Cell | None = None
    finished: Event = field(default_factory=Event)
    failures: list[BaseException] = field(default_factory=list)
    cleanup_error: BaseException | None = None
    deferred: CallDeferred | None = None

    def status(self) -> dict[str, object]:
        cell = self.cell
        now = time.monotonic()
        return {
            "run_id": self.run_id, "package_id": self.package_id, "entry": self.entry,
            "function_name": self.function_name, "url": self.url,
            "state": self.state,
            "queue_seconds": (now if self.started_at is None else self.started_at) - self.accepted_at,
            "execution_seconds": None if self.started_at is None else now - self.started_at,
            "revision": None if cell is None else cell.snapshot.revision,
            "pid": None if cell is None else cell.pid,
        }


@dataclass(eq=False)
class _Package:
    queue: deque[_Run] = field(default_factory=deque)
    running: set[_Run] = field(default_factory=set)
    starting: _Run | None = None
    cell: Cell | None = None
    blocked: bool = False

    @property
    def empty(self) -> bool:
        return self.cell is None and not self.running and not self.queue and not self.blocked

    def writers(self) -> list[_Run]:
        return [run for run in self.running if run.kind != "read"]


class PackageRuntime:
    def __init__(self, source_resolver: SourceResolver, *, environment_factory: EnvironmentFactory,
                 pycache: Path | None = None, cell_target: int = 16,
                 startup_timeout: float = 30.0, shutdown_timeout: float = 5.0,
                 default_timeout: float | None = 1200.0, lifecycle_timeout: float = 300.0,
                 failure_handler: FailureHandler | None = None,
                 diagnostics_path: Path | None = None,
                 route_reader: Callable[[Invocation], RouteState] | None = None):
        self._source_resolver = source_resolver
        self._environment_factory = environment_factory
        self._failure_handler = failure_handler
        self._diagnostics = RuntimeDiagnostics(diagnostics_path)
        self._route_reader = route_reader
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
             timeout: float | None = None, deadline_monotonic: float | None = None, expected_revision: str | None = None,
             observations: CallObservations | None = None) -> object:
        """Run a read at once or queue a writer in FIFO.

        timeout budgets execution; deadline_monotonic bounds the whole call.
        """
        seconds = self._default_timeout if timeout is None else timeout
        stack = _CALL_STACK.get()
        if package_id in stack:
            raise PackageCallCycle(f"cross-package call cycle: {(*stack, package_id)}")
        control = RunCancellation(CURRENT_CANCELLATION.get())
        control.deadline = deadline_monotonic
        invocation = Invocation(package_id, entry, function_name, kwargs, url=url, deadline=control.deadline)
        control.raise_if_cancelled()
        run = _Run(uuid4().hex, package_id, entry, control, function_name=function_name, url=url,
                   kind=_kind(entry, function_name))
        with self._condition:
            self._require_open()
            slot = self._packages.setdefault(package_id, _Package())
            # While a drain waits for writers, reads may still use the old Cell.
            if slot.blocked and not (run.kind == "read" and slot.writers()):
                return CallDeferred("waiting" if slot.running else "modifying")
            if run.kind != "read":
                slot.queue.append(run)
            self._idle.pop(package_id, None)
            self.runs[run.run_id] = run
        with self._tracked(run, lambda: self._finish(slot, run)):
            deferred = self._wait_turn(slot, run, invocation)
            if deferred is not None:
                return deferred
            if seconds is not None:
                execution_deadline = run.started_at + seconds
                control.deadline = (execution_deadline if deadline_monotonic is None else
                                    min(execution_deadline, deadline_monotonic))
            invocation = replace(invocation, deadline=control.deadline)
            return self._execute(slot, run, invocation, expected_revision, observations or CallObservations())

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
    def drain(self, package_id: int, *, on_wait: Callable[[], None] | None = None) -> Iterator[None]:
        """Fence new calls, discard queued calls, finish the running call and retire."""
        if package_id in _CALL_STACK.get():
            raise PackageCallCycle("cannot drain a package in the current call stack")
        with self._condition:
            self._require_open()
            slot = self._packages.setdefault(package_id, _Package())
            if slot.blocked:
                raise PackageDraining(f"package {package_id} is already draining")
            slot.blocked = True
            for run in slot.queue:
                run.deferred = CallDeferred("waiting")
            self._condition.notify_all()
            self._idle.pop(package_id, None)
            waiting = bool(slot.running)
        try:
            if waiting and on_wait is not None:
                on_wait()
            with self._condition:
                self._condition.wait_for(lambda: not slot.running and not slot.queue)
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
                 cancellation: CancellationSignal | None = None, retain: bool = False) -> ValidationReport:
        """Check structure/imports and run prepare → trial; retain only in a private snapshot."""
        started = time.monotonic()
        scope = "snapshot_lifecycle_commit" if retain else "rollback_lifecycle"
        observations = CallObservations(validation_phase="structure")
        try:
            check_package_structure(snapshot.source)
            observations.validation_phase = "imports"
            self._lifecycle(snapshot, "preview" if retain else "validate", deadline_monotonic=deadline_monotonic,
                            cancellation=cancellation, observations=observations)
        except Exception as failure:
            failure.validation_report = ValidationReport(
                time.monotonic() - started, dict(observations.sdk_calls),
                phase=observations.validation_phase, stages=observations.validation_stages,
                error=validation_error(failure, snapshot.source),
                validation_scope=scope,
            )
            raise
        return ValidationReport(
            time.monotonic() - started, dict(observations.sdk_calls), stages=observations.validation_stages,
            validation_scope=scope,
        )

    def prepare(self, snapshot: RuntimeSnapshot, *, before_commit: Callable[[Session], None] | None = None,
                deadline_monotonic: float | None = None, trial: bool = False,
                observations: CallObservations | None = None) -> None:
        """Run an exact source's prepare, then its host callback, in one root transaction."""
        # Review sandboxes retain trial data in their disposable database. Normal
        # validation and publication keep their existing rollback/prepare contract.
        self._lifecycle(snapshot, "preview" if trial else "prepare", before_commit=before_commit,
                        deadline_monotonic=deadline_monotonic, cancellation=None, observations=observations)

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

    def busy_packages(self) -> set[int]:
        """Packages whose write queue/concurrency is currently saturated."""
        busy: set[int] = set()
        with self._condition:
            for package_id, slot in self._packages.items():
                if slot.blocked or slot.starting is not None:
                    busy.add(package_id)
                    continue
                writers = slot.writers()
                if any(run.kind != "parallel" for run in writers) or any(
                    run.kind != "parallel" for run in slot.queue
                ):
                    busy.add(package_id)
                    continue
                limit = slot.cell.concurrency if slot.cell is not None and slot.cell.alive else (8 if package_id == 0 else 1)
                if len(writers) + len(slot.queue) >= limit:
                    busy.add(package_id)
        return busy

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

    def _route_state(self, invocation: Invocation) -> RouteState:
        return "ready" if self._route_reader is None else self._route_reader(invocation)

    def _wait_turn(self, slot: _Package, run: _Run, invocation: Invocation) -> CallDeferred | None:
        with self._condition:
            while not self._take_turn(slot, run):
                if run.deferred is not None:
                    return run.deferred
                self._condition.wait(0.25)
        # Route once the call holds its turn, so a queued call sees the latest
        # state. No DB transaction or runtime lock spans script I/O.
        state = self._route_state(invocation)
        if state == "ready" or run.kind == "read" and state == "waiting":
            return None
        return CallDeferred(state)

    def _take_turn(self, slot: _Package, run: _Run) -> bool:
        """Start ``run`` when its kind allows; only a call alone may (re)start the Cell."""
        run.control.raise_if_cancelled()
        if run.deferred is not None or slot.starting is not None:
            return False
        writers = slot.writers()
        if run.kind == "read":
            if slot.blocked and not writers:
                run.deferred = CallDeferred("modifying")
                return False
        elif slot.queue[0] is not run or writers and not (
            run.kind == "parallel" and all(other.kind == "parallel" for other in writers)
            and len(writers) < slot.cell.concurrency
        ):
            return False
        if slot.cell is None or not slot.cell.alive:
            if slot.running:
                return False
            slot.starting = run
        if run.kind != "read":
            slot.queue.popleft()
        slot.running.add(run)
        run.started_at = time.monotonic()
        run.state = "running"
        return True

    def _execute(self, slot: _Package, run: _Run, invocation: Invocation,
                 expected_revision: str | None, observations: CallObservations) -> object:
        # Activation and deletion drain the package, which retires its Cell, so
        # a running Cell's revision is current. Resolve source only to start one;
        # its database and export I/O must not hold the runtime lock.
        starting = slot.starting is run
        try:
            snapshot = self._source_resolver(run.package_id) if starting else slot.cell.snapshot
        except CONTROL_FAILURES:
            raise
        except Exception as failure:
            observations.host_failure = True
            raise HostProcessingError(f"host source resolution failed: {type(failure).__name__}: {failure}") from failure
        run.control.raise_if_cancelled()
        if expected_revision is not None and snapshot.revision != expected_revision:
            raise PackageRevisionChanged("package current source changed before the call")
        try:
            if starting:
                stale, slot.cell = slot.cell, None
                if stale is not None:
                    self._retire(stale, run)
                cell = self._start(snapshot, run)
                with self._condition:
                    slot.cell, slot.starting = cell, None
                    self._condition.notify_all()
            run.cell = slot.cell
            return self._run_on(run.cell, snapshot, invocation, run, observations)
        except RateLimitDeferred as deferred:
            # The operation has rolled back its unfinished stage; earlier commits
            # survive. Quota denial is scheduling control even if a script did not catch it.
            delay = max(1, math.ceil(deferred.retry_after_seconds))
            if invocation.entry == "periodic":
                return PeriodicResult.deferred("rate_limited", retry_after_seconds=min(SIGNED_INT32_MAX, delay))
            if (invocation.entry, invocation.function_name) == ("router", "process_url"):
                return ProcessUrlResult.deferred("rate_limited", retry_after_seconds=min(86_400, delay))
            raise
        except CONTROL_FAILURES:
            raise
        except HostProcessingError:
            observations.host_failure = True
            _LOG.exception(
                "host operation failed package_context=%s entry=%s url=%s phases=%s",
                snapshot.package_id, invocation.entry, invocation.url, observations.host_phases,
            )
            raise
        except Exception as failure:
            # Only diagnose an unhandled task failure, after its outer transaction
            # exits. A nested admission error propagates to that task (or to
            # lifecycle validation); reporting it here could lock its parent's rows.
            # Persist the pause before releasing the outer task's FIFO slot.
            if run.cell is not None and run.cell.exit_diagnostic is not None:
                failure.exit_diagnostic = run.cell.exit_diagnostic
            if (self._failure_handler is not None and len(_CALL_STACK.get()) == 1
                    and classify_runtime_failure(failure) in {RuntimeFailureCategory.UNKNOWN, RuntimeFailureCategory.CRASH}):
                self._failure_handler(snapshot, invocation, failure)
            raise

    def _lifecycle(self, snapshot: RuntimeSnapshot, function_name: str, *,
                   deadline_monotonic: float | None, cancellation: CancellationSignal | None,
                   observations: CallObservations | None = None,
                   before_commit: Callable[[Session], None] | None = None) -> None:
        control = RunCancellation(cancellation if cancellation is not None else CURRENT_CANCELLATION.get())
        deadline = time.monotonic() + self._lifecycle_timeout
        control.deadline = deadline if deadline_monotonic is None else min(deadline, deadline_monotonic)
        control.raise_if_cancelled()
        invocation = Invocation(snapshot.package_id, "lifecycle", function_name, deadline=control.deadline)
        run = _Run(uuid4().hex, snapshot.package_id, "lifecycle", control,
                   function_name=function_name, state="running")
        run.started_at = run.accepted_at
        with self._condition:
            self._require_open()
            self.runs[run.run_id] = run
        with self._tracked(run, lambda: self._finish_lifecycle(run)):
            self._run_on(self._start(snapshot, run), snapshot, invocation, run,
                         observations or CallObservations(), before_commit=before_commit)

    @contextmanager
    def _tracked(self, run: _Run, finish: Callable[[], BaseException | None]) -> Iterator[None]:
        token = _CALL_STACK.set((*_CALL_STACK.get(), run.package_id))
        try:
            yield
        except BaseException as failure:
            self._diagnostics({
                "event": "call_exit", **run.status(),
                "category": classify_runtime_failure(failure).value,
                "type": type(failure).__name__, "message": str(failure),
                "failure_owner": getattr(failure, "failure_owner", None),
                "host_phases": getattr(failure, "host_phases", None),
                "traceback": "".join(traceback.format_exception(failure)),
                "process": None if run.cell is None else run.cell.exit_diagnostic,
            })
            cleanup = finish()
            if cleanup is not None:
                failure.add_note(str(cleanup))
            raise
        finally:
            _CALL_STACK.reset(token)
        cleanup = finish()
        if cleanup is not None:
            raise cleanup

    def _start(self, snapshot: RuntimeSnapshot, run: _Run) -> Cell:
        cell = Cell(
            snapshot, template=self._template, pycache=self._pycache,
            startup_timeout=self._startup_timeout, shutdown_timeout=self._shutdown_timeout,
            diagnostics=self._diagnostics,
        )
        run.cell = cell
        try:
            cell.start(run.control)
        except BaseException as failure:
            cell._terminate(failure)
            self._retire(cell, run)
            run.cell = None
            raise
        return cell

    def _run_on(self, cell: Cell, snapshot: RuntimeSnapshot, invocation: Invocation,
                run: _Run, observations: CallObservations, *,
                before_commit: Callable[[Session], None] | None = None) -> object:
        try:
            environment = self._environment_factory(snapshot, self)
        except Exception as failure:
            observations.host_failure = True
            raise HostProcessingError(f"host environment setup failed: {type(failure).__name__}: {failure}") from failure
        token = CURRENT_CANCELLATION.set(run.control)
        try:
            observations.started = True
            return cell.run(invocation, environment, run.control, observations, before_commit=before_commit)
        except CONTROL_FAILURES:
            raise
        except Exception as failure:
            if not observations.package_returned and isinstance(failure, (PackageRuntimeError, RateLimitDeferred)):
                raise
            observations.host_failure = True
            if isinstance(failure, PackageCallTimedOut):
                failure.failure_owner = "host"
                failure.host_phases = observations.host_phases
                raise
            raise HostProcessingError(
                f"host post-processing failed: {type(failure).__name__}: {failure}"
            ) from failure
        finally:
            CURRENT_CANCELLATION.reset(token)

    def _finish(self, slot: _Package, run: _Run) -> BaseException | None:
        retire: list[Cell] = []
        with self._condition:
            if run in slot.queue:
                slot.queue.remove(run)
            if run in slot.running:
                slot.running.remove(run)
                if slot.starting is run:
                    slot.starting = None
                if slot.blocked:
                    for queued in slot.queue:
                        queued.deferred = CallDeferred("modifying")
                if not slot.running and slot.cell is not None and not slot.cell.alive:
                    retire.append(slot.cell)
                    slot.cell = None
            self.runs.pop(run.run_id, None)
            if slot.cell is not None and not slot.running and not slot.queue and not slot.blocked:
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

    def _finish_lifecycle(self, run: _Run) -> BaseException | None:
        if run.cell is not None:
            self._retire(run.cell, run)
        with self._condition:
            self.runs.pop(run.run_id, None)
        return self._settle(run)

    def _settle(self, run: _Run) -> BaseException | None:
        if run.failures:
            run.cleanup_error = BaseExceptionGroup("package call cleanup failed", run.failures)
            self._diagnostics({
                "event": "cleanup_error", **run.status(), "category": "host_error",
                "traceback": "".join(traceback.format_exception(run.cleanup_error)),
            })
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
            cell.wake()
        with self._condition:
            self._condition.notify_all()

    def _require_open(self) -> None:
        if self._closed:
            raise PackageCallCancelled("PackageRuntime is closed")


__all__ = ["PackageRuntime", "SourceResolver"]
