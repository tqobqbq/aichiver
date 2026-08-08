"""Deferred API composition over the single production Site-AI runtime.

Importing route modules must never touch PostgreSQL, Git, cgroups, or package
source.  The FastAPI lifespan builds those boundaries once and publishes the
result through ``app.state.site_ai_runtime``.  A failed build keeps liveness
available while every database-dependent dependency fails closed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from threading import RLock
from typing import Any, Protocol

from webarchiver.api.runtime_search import SearchService
from webarchiver.application.topic_review import TopicReviewService


class SiteAiRuntimeUnavailable(RuntimeError):
    """The production execution/workflow boundary is not ready."""


class SiteAiRuntimeComponents(Protocol):
    execution: Any
    runner: Any
    reconciler: Any
    frontier_runner: Any
    plan_runner: Any
    archive_service: Any
    console_service: Any


RuntimeBuilder = Callable[[], SiteAiRuntimeComponents]


class SiteAiRuntimeManager:
    """Thread-safe lifecycle and value-free health for one runtime instance."""

    def __init__(self, builder: RuntimeBuilder | None = None) -> None:
        self._builder = builder or _build_default_runtime
        self._lock = RLock()
        self._runtime: SiteAiRuntimeComponents | None = None
        self._failed_quarantine: object | None = None
        self._state = "new"
        self._error_kind: str | None = None

    async def start(self) -> None:
        with self._lock:
            if self._state == "ready":
                return
            if self._state == "building":
                raise RuntimeError("Site-AI runtime startup is already in progress")
            if self._state == "stopping":
                raise RuntimeError("Site-AI runtime shutdown is already in progress")
            if self._runtime is not None:
                raise RuntimeError("the previous Site-AI runtime has not stopped")
            if _quarantine_poisoned(self._failed_quarantine):
                self._state = "unavailable"
                self._error_kind = self._error_kind or "ExecutionBoundaryUnknown"
                return
            self._state = "building"
            self._error_kind = None
        runtime: SiteAiRuntimeComponents | None = None
        builder_task = asyncio.create_task(asyncio.to_thread(self._builder))
        try:
            try:
                runtime = await asyncio.shield(builder_task)
            except asyncio.CancelledError as cancellation:
                completion_error: BaseException | None = None
                try:
                    runtime = await _settle_cancelled_task(builder_task)
                except BaseException as exc:
                    completion_error = exc
                self._record_start_failure(
                    completion_error or cancellation,
                    runtime,
                )
                raise cancellation
            _validate_components(runtime)
            if _quarantine_poisoned(_runtime_quarantine(runtime)):
                raise SiteAiRuntimeUnavailable(
                    "Site-AI runtime was quarantined during startup"
                )
            # Reconcile once before publishing the runtime.  Individual saga
            # failures stay represented by the report and the recurring loop;
            # a failed reconciliation call means startup cannot prove storage
            # coordination and therefore remains unavailable.
            reconcile_task = asyncio.create_task(
                asyncio.to_thread(runtime.reconciler.reconcile_once)
            )
            try:
                report = await asyncio.shield(reconcile_task)
            except asyncio.CancelledError as cancellation:
                completion_error = None
                try:
                    report = await _settle_cancelled_task(reconcile_task)
                except BaseException as exc:
                    completion_error = exc
                    runtime.reconciler.last_error = exc
                else:
                    runtime.reconciler.last_report = report
                    runtime.reconciler.last_error = None
                self._record_start_failure(
                    completion_error or cancellation,
                    runtime,
                )
                raise cancellation
            except Exception as exc:
                runtime.reconciler.last_error = exc
            else:
                runtime.reconciler.last_report = report
                runtime.reconciler.last_error = None
            if _quarantine_poisoned(_runtime_quarantine(runtime)):
                raise SiteAiRuntimeUnavailable(
                    "Site-AI runtime was quarantined during reconciliation"
                )
            runtime.reconciler.start()
            if _quarantine_poisoned(_runtime_quarantine(runtime)):
                raise SiteAiRuntimeUnavailable(
                    "Site-AI runtime was quarantined while starting recovery"
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._record_start_failure(exc, runtime)
            return
        except BaseException as exc:
            self._record_start_failure(exc, runtime)
            raise
        with self._lock:
            self._runtime = runtime
            self._failed_quarantine = None
            self._state = "ready"
            self._error_kind = None

    async def stop(self) -> None:
        with self._lock:
            if self._state == "building":
                raise RuntimeError("Site-AI runtime startup is still in progress")
            if self._state == "stopping":
                raise RuntimeError("Site-AI runtime shutdown is already in progress")
            runtime = self._runtime
            self._state = "stopping" if runtime is not None else "stopped"
        if runtime is not None:
            try:
                await runtime.reconciler.stop()
            except BaseException as exc:
                with self._lock:
                    quarantine = _runtime_quarantine(runtime)
                    if _quarantine_poisoned(quarantine):
                        self._failed_quarantine = quarantine
                    self._runtime = runtime
                    self._state = "unavailable"
                    self._error_kind = _safe_error_kind(exc)
                raise
        with self._lock:
            quarantine = _runtime_quarantine(runtime)
            if _quarantine_poisoned(quarantine):
                self._failed_quarantine = quarantine
            self._runtime = None
            self._state = "stopped"

    def _record_start_failure(
        self,
        error: BaseException,
        runtime: SiteAiRuntimeComponents | None,
    ) -> None:
        failed_quarantine = _find_poisoned_quarantine(error, runtime)
        with self._lock:
            self._runtime = None
            if failed_quarantine is not None:
                # Quarantine owns uncertain gate leases/connections.  Keep a
                # process-lifetime strong reference and require a supervised
                # restart before constructing another boundary.
                self._failed_quarantine = failed_quarantine
            self._state = "unavailable"
            self._error_kind = _safe_error_kind(error)

    def require_runtime(self) -> SiteAiRuntimeComponents:
        with self._lock:
            runtime = self._runtime
            state = self._state
        if runtime is None or state != "ready":
            raise SiteAiRuntimeUnavailable("Site-AI runtime is unavailable")
        return runtime

    def require_execution(self) -> Any:
        runtime = self.require_runtime()
        if not _runtime_ready(runtime):
            raise SiteAiRuntimeUnavailable("Site-AI runtime is not ready")
        return runtime.execution

    def require_runner(self) -> Any:
        return self.require_runtime().runner

    def require_archive_service(self) -> Any:
        return self.require_runtime().archive_service

    def require_console_service(self) -> Any:
        return self.require_runtime().console_service

    def require_plan_runner(self) -> Any:
        return self.require_runtime().plan_runner

    def status_snapshot(self) -> dict[str, object]:
        with self._lock:
            runtime = self._runtime
            failed_quarantine = self._failed_quarantine
            state = self._state
            error_kind = self._error_kind
        snapshot: dict[str, object] = {
            "profile": "site-ai-production-runtime-v1",
            "state": state,
            "available": runtime is not None and state == "ready",
            "ready": runtime is not None
            and state == "ready"
            and _runtime_ready(runtime),
            "error_kind": error_kind,
        }
        quarantine = (
            _runtime_quarantine(runtime)
            if runtime is not None
            else failed_quarantine
        )
        quarantine_status = _quarantine_status(quarantine)
        snapshot["quarantined"] = quarantine_status["poisoned"]
        snapshot["quarantine"] = quarantine_status
        if runtime is None:
            snapshot["reconciler"] = {
                "running": False,
                "failure_count": 0,
                "error_kind": None,
            }
            return snapshot

        reconciler = runtime.reconciler
        report = getattr(reconciler, "last_report", None)
        task = getattr(reconciler, "_task", None)
        snapshot["reconciler"] = {
            "running": task is not None and not task.done(),
            "failure_count": len(tuple(getattr(report, "failures", ()))),
            "error_kind": _safe_error_kind(
                getattr(reconciler, "last_error", None)
            ),
        }
        return snapshot


async def _settle_cancelled_task(task: asyncio.Task[Any]) -> Any:
    """Wait for a shielded thread call despite repeated caller cancellation."""

    while True:
        if task.done():
            return task.result()
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.done():
                return task.result()


def _validate_components(runtime: object) -> None:
    if runtime is None:
        raise TypeError("runtime builder returned None")
    for name in (
        "execution",
        "runner",
        "reconciler",
        "frontier_runner",
        "plan_runner",
        "archive_service",
        "console_service",
    ):
        if getattr(runtime, name, None) is None:
            raise TypeError(f"runtime builder omitted {name}")
    for name in ("reconcile_once", "start", "stop"):
        if not callable(getattr(runtime.reconciler, name, None)):
            raise TypeError(f"runtime reconciler omitted {name}()")


def _safe_error_kind(error: object) -> str | None:
    if error is None:
        return None
    name = type(error).__name__
    return name if name.isidentifier() and len(name) <= 80 else "RuntimeError"


def _runtime_quarantine(runtime: object | None) -> object | None:
    if runtime is None:
        return None
    execution = getattr(runtime, "execution", None)
    return getattr(execution, "quarantine", None)


def _quarantine_poisoned(quarantine: object | None) -> bool:
    if quarantine is None:
        return False
    try:
        return getattr(quarantine, "poisoned", False) is True
    except Exception:
        return True


def _find_poisoned_quarantine(
    error: BaseException,
    runtime: object | None,
) -> object | None:
    candidates = [_runtime_quarantine(runtime)]
    pending = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        candidates.append(getattr(current, "quarantine", None))
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        if current.__context__ is not None:
            pending.append(current.__context__)
    return next(
        (
            quarantine
            for quarantine in candidates
            if _quarantine_poisoned(quarantine)
        ),
        None,
    )


def _quarantine_status(quarantine: object | None) -> dict[str, object]:
    state = quarantine
    snapshot = getattr(quarantine, "snapshot", None)
    if callable(snapshot):
        try:
            state = snapshot()
        except Exception:
            state = quarantine
    cause = getattr(state, "cause_type", None)
    return {
        "poisoned": _quarantine_poisoned(quarantine),
        "cause_type": (
            cause
            if isinstance(cause, str)
            and cause.isidentifier()
            and len(cause) <= 80
            else None
        ),
        "retained_leases": _safe_non_negative_int(
            getattr(state, "retained_leases", 0)
        ),
        "unverified_leases": _safe_non_negative_int(
            getattr(state, "unverified_leases", 0)
        ),
    }


def _safe_non_negative_int(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return 0


def _runtime_ready(runtime: SiteAiRuntimeComponents) -> bool:
    if _quarantine_poisoned(_runtime_quarantine(runtime)):
        return False
    reconciler = runtime.reconciler
    if getattr(reconciler, "last_error", None) is not None:
        return False
    report = getattr(reconciler, "last_report", None)
    return report is not None and not tuple(getattr(report, "failures", ()))


def _build_default_runtime() -> SiteAiRuntimeComponents:
    from webarchiver.site_ai.runtime_composition import (
        build_production_site_ai_runtime,
    )

    return build_production_site_ai_runtime()


# These services do not own the package execution boundary and are safe to
# construct at import time.
search_service = SearchService()
topic_review_service = TopicReviewService()


__all__ = [
    "RuntimeBuilder",
    "SiteAiRuntimeComponents",
    "SiteAiRuntimeManager",
    "SiteAiRuntimeUnavailable",
    "search_service",
    "topic_review_service",
]
