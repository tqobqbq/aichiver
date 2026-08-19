from __future__ import annotations

import asyncio
from threading import Event

import pytest

from aichiver.composition.lifecycle import RuntimeLifecycle, RuntimeUnavailable


class _Runtime:
    def __init__(self) -> None:
        self.close_count = 0

    def close(self) -> None:
        self.close_count += 1


def test_lifecycle_builds_and_closes_one_owned_runtime_once() -> None:
    async def scenario() -> None:
        runtime = _Runtime()
        lifecycle = RuntimeLifecycle(plane="execution", builder=lambda: runtime)

        await lifecycle.start()
        await lifecycle.start()
        assert lifecycle.require() is runtime
        assert lifecycle.status_snapshot().ready is True

        await lifecycle.stop()
        await lifecycle.stop()
        assert runtime.close_count == 1
        assert lifecycle.status_snapshot().state == "stopped"

    asyncio.run(scenario())


def test_lifecycle_closes_a_runtime_when_prepare_fails() -> None:
    async def scenario() -> None:
        runtime = _Runtime()

        async def fail_prepare(_runtime: _Runtime) -> None:
            raise ValueError("prepare failed")

        lifecycle = RuntimeLifecycle(
            plane="governance",
            builder=lambda: runtime,
            prepare=fail_prepare,
        )

        await lifecycle.start()

        assert runtime.close_count == 1
        assert lifecycle.status_snapshot().state == "unavailable"
        assert lifecycle.status_snapshot().error_kind == "ValueError"
        with pytest.raises(RuntimeUnavailable):
            lifecycle.require()

    asyncio.run(scenario())


def test_cancelled_build_is_settled_and_cleaned_up() -> None:
    async def scenario() -> None:
        entered = Event()
        release = Event()
        runtime = _Runtime()

        def build() -> _Runtime:
            entered.set()
            release.wait(timeout=5)
            return runtime

        lifecycle = RuntimeLifecycle(plane="authoring", builder=build)
        task = asyncio.create_task(lifecycle.start())
        await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        release.set()

        with pytest.raises(asyncio.CancelledError):
            await task

        assert runtime.close_count == 1
        assert lifecycle.status_snapshot().state == "unavailable"

    asyncio.run(scenario())


def test_cancelled_prepare_is_settled_before_runtime_cleanup() -> None:
    async def scenario() -> None:
        entered = asyncio.Event()
        release = asyncio.Event()
        events: list[str] = []
        runtime = _Runtime()

        async def prepare(_runtime: _Runtime) -> None:
            events.append("prepare-start")
            entered.set()
            await release.wait()
            events.append("prepare-done")

        original_close = runtime.close

        def close() -> None:
            events.append("close")
            original_close()

        runtime.close = close  # type: ignore[method-assign]
        lifecycle = RuntimeLifecycle(
            plane="governance",
            builder=lambda: runtime,
            prepare=prepare,
        )
        task = asyncio.create_task(lifecycle.start())
        await entered.wait()
        task.cancel()
        release.set()

        with pytest.raises(asyncio.CancelledError):
            await task

        assert events == ["prepare-start", "prepare-done", "close"]
        assert runtime.close_count == 1
        assert lifecycle.status_snapshot().state == "unavailable"

    asyncio.run(scenario())


def test_cancelled_close_is_settled_before_stop_returns() -> None:
    async def scenario() -> None:
        entered = asyncio.Event()
        release = asyncio.Event()
        events: list[str] = []
        runtime = _Runtime()

        async def closer(_runtime: _Runtime) -> None:
            events.append("close-start")
            entered.set()
            await release.wait()
            events.append("close-done")
            _runtime.close()

        lifecycle = RuntimeLifecycle(
            plane="execution",
            builder=lambda: runtime,
            closer=closer,
        )
        await lifecycle.start()
        task = asyncio.create_task(lifecycle.stop())
        await entered.wait()
        task.cancel()
        release.set()

        with pytest.raises(asyncio.CancelledError):
            await task

        assert events == ["close-start", "close-done"]
        assert runtime.close_count == 1
        assert lifecycle.status_snapshot().state == "stopped"

        await lifecycle.stop()
        assert runtime.close_count == 1
        assert lifecycle.status_snapshot().state == "stopped"

    asyncio.run(scenario())
