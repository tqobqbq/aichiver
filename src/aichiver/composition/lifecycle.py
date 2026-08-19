from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from threading import RLock
from typing import Generic, TypeVar

from aichiver.composition.status import PlaneName, RuntimeStatus, safe_error_kind


RuntimeT = TypeVar("RuntimeT")
Builder = Callable[[], RuntimeT]
Validator = Callable[[RuntimeT], None]
Prepare = Callable[[RuntimeT], Awaitable[None]]
Closer = Callable[[RuntimeT], Awaitable[None]]


class RuntimeUnavailable(RuntimeError):
    pass


class RuntimeLifecycle(Generic[RuntimeT]):
    """Cancellation-safe owner for one independently available runtime slot."""

    def __init__(
        self,
        *,
        plane: PlaneName,
        builder: Builder[RuntimeT],
        validator: Validator[RuntimeT] | None = None,
        prepare: Prepare[RuntimeT] | None = None,
        closer: Closer[RuntimeT] | None = None,
    ) -> None:
        if not callable(builder):
            raise TypeError("runtime builder must be callable")
        self._plane = plane
        self._builder = builder
        self._validator = validator
        self._prepare = prepare
        self._closer = closer or _close_in_thread
        self._lock = RLock()
        self._runtime: RuntimeT | None = None
        self._state = "new"
        self._error_kind: str | None = None

    async def start(self) -> None:
        with self._lock:
            if self._state == "ready":
                return
            if self._state == "building":
                raise RuntimeError(f"{self._plane} startup is already in progress")
            if self._state == "stopping":
                raise RuntimeError(f"{self._plane} shutdown is already in progress")
            if self._runtime is not None:
                raise RuntimeError(f"previous {self._plane} runtime has not stopped")
            self._state = "building"
            self._error_kind = None

        runtime: RuntimeT | None = None
        prepare_task: asyncio.Task[None] | None = None
        build_task = asyncio.create_task(asyncio.to_thread(self._builder))
        try:
            runtime = await _shield_to_completion(build_task)
            if self._validator is not None:
                self._validator(runtime)
            if self._prepare is not None:
                prepare_task = asyncio.create_task(self._prepare(runtime))
                await _shield_to_completion(prepare_task)
        except asyncio.CancelledError as cancellation:
            if runtime is None:
                try:
                    runtime = await settle_cancelled_task(build_task)
                except BaseException as completion_error:
                    cancellation.add_note(
                        "runtime build after cancellation failed with "
                        f"{type(completion_error).__name__}"
                    )
            if prepare_task is not None:
                try:
                    await settle_cancelled_task(prepare_task)
                except BaseException as completion_error:
                    cancellation.add_note(
                        "runtime prepare after cancellation failed with "
                        f"{type(completion_error).__name__}"
                    )
            await self._record_start_failure(cancellation, runtime)
            raise
        except Exception as error:
            await self._record_start_failure(error, runtime)
            return
        except BaseException as error:
            await self._record_start_failure(error, runtime)
            raise

        with self._lock:
            self._runtime = runtime
            self._state = "ready"
            self._error_kind = None

    async def stop(self) -> None:
        with self._lock:
            if self._state == "building":
                raise RuntimeError(f"{self._plane} startup is still in progress")
            if self._state == "stopping":
                raise RuntimeError(f"{self._plane} shutdown is already in progress")
            runtime = self._runtime
            self._state = "stopping" if runtime is not None else "stopped"
        if runtime is not None:
            close_task = asyncio.create_task(self._closer(runtime))
            try:
                await _shield_to_completion(close_task)
            except asyncio.CancelledError as cancellation:
                close_error: BaseException | None = None
                try:
                    await settle_cancelled_task(close_task)
                except BaseException as completion_error:
                    close_error = completion_error
                    cancellation.add_note(
                        "runtime close after cancellation failed with "
                        f"{type(completion_error).__name__}"
                    )
                with self._lock:
                    self._runtime = runtime if close_error is not None else None
                    self._state = (
                        "unavailable" if close_error is not None else "stopped"
                    )
                    self._error_kind = safe_error_kind(close_error)
                raise
            except BaseException as error:
                with self._lock:
                    self._runtime = runtime
                    self._state = "unavailable"
                    self._error_kind = safe_error_kind(error)
                raise
        with self._lock:
            self._runtime = None
            self._state = "stopped"
            self._error_kind = None

    def require(self) -> RuntimeT:
        with self._lock:
            runtime = self._runtime
            state = self._state
        if runtime is None or state != "ready":
            raise RuntimeUnavailable(f"{self._plane} runtime is unavailable")
        return runtime

    def status_snapshot(self) -> RuntimeStatus:
        with self._lock:
            runtime = self._runtime
            state = self._state
            error_kind = self._error_kind
        available = runtime is not None and state == "ready"
        return RuntimeStatus(
            plane=self._plane,
            state=state,
            available=available,
            ready=available,
            error_kind=error_kind,
        )

    async def _record_start_failure(
        self,
        error: BaseException,
        runtime: RuntimeT | None,
    ) -> None:
        if runtime is not None:
            try:
                await self._closer(runtime)
            except BaseException as close_failure:
                error.add_note(
                    "runtime cleanup after startup failure also failed: "
                    f"{type(close_failure).__name__}"
                )
        with self._lock:
            self._runtime = None
            self._state = "unavailable"
            self._error_kind = safe_error_kind(error)


async def _shield_to_completion(task: asyncio.Task[RuntimeT]) -> RuntimeT:
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if task.done():
            return task.result()
        raise


async def settle_cancelled_task(task: asyncio.Task[RuntimeT]) -> RuntimeT:
    """Await a shielded operation despite repeated caller cancellation."""

    while True:
        if task.done():
            return task.result()
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.done():
                return task.result()


async def _close_in_thread(runtime: object) -> None:
    close = getattr(runtime, "close", None)
    if not callable(close):
        raise TypeError("runtime must define close()")
    await asyncio.to_thread(close)


def close_runtime(runtime: object | None) -> None:
    if runtime is None:
        return
    close = getattr(runtime, "close", None)
    if callable(close):
        close()


__all__ = [
    "RuntimeLifecycle",
    "RuntimeUnavailable",
    "close_runtime",
    "settle_cancelled_task",
]
