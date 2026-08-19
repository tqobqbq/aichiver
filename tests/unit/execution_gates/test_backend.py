from __future__ import annotations

from threading import Event, Thread
import time

import pytest

from aichiver.execution_gates.gates import (
    GLOBAL_EXECUTION_GATE,
    DataTransactionFence,
    GateKey,
    GateMode,
    InProcessGateBackend,
)
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN


def test_gate_keys_and_fence_sorting_cover_the_signed_int32_namespace() -> None:
    package_ids = (SIGNED_INT32_MIN, -1, 0, 1, SIGNED_INT32_MAX)

    assert tuple(GateKey.package_generation(value).package_id for value in package_ids) == (
        package_ids
    )
    fence = DataTransactionFence.package_write(reversed(package_ids))
    assert fence.package_modes == tuple(
        (package_id, GateMode.EXCLUSIVE) for package_id in package_ids
    )

    for package_id in (SIGNED_INT32_MIN, -1, 1, SIGNED_INT32_MAX):
        assert DataTransactionFence.activation(package_id).package_modes == (
            (package_id, GateMode.EXCLUSIVE),
        )
    with pytest.raises(ValueError, match="activation package id"):
        DataTransactionFence.activation(0)


@pytest.mark.parametrize(
    "package_id",
    (True, SIGNED_INT32_MIN - 1, SIGNED_INT32_MAX + 1),
)
def test_gate_key_rejects_non_database_package_identity(package_id: object) -> None:
    with pytest.raises(ValueError, match="package id"):
        GateKey.package_generation(package_id)  # type: ignore[arg-type]


def test_in_process_backend_supports_multiple_readers_and_exclusive_fencing() -> None:
    backend = InProcessGateBackend()
    key = GateKey.package_generation(0)

    first = backend.try_acquire_shared(key)
    second = backend.try_acquire_shared(key)
    assert first is not None and second is not None
    assert backend.acquire_exclusive(key, timeout=0) is None

    first.release()
    second.release()
    exclusive = backend.acquire_exclusive(key, timeout=0)
    assert exclusive is not None
    assert backend.try_acquire_shared(key) is None
    exclusive.release()
    shared = backend.try_acquire_shared(key)
    assert shared is not None
    shared.release()


def test_in_process_backend_blocks_new_readers_while_writer_waits() -> None:
    backend = InProcessGateBackend()
    held_reader = backend.try_acquire_shared(GLOBAL_EXECUTION_GATE)
    assert held_reader is not None
    writer_started = Event()
    writer_acquired = Event()
    writer_finished = Event()

    def acquire_writer() -> None:
        writer_started.set()
        lease = backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=1)
        if lease is None:
            writer_finished.set()
            return
        writer_acquired.set()
        lease.release()
        writer_finished.set()

    thread = Thread(target=acquire_writer)
    thread.start()
    assert writer_started.wait(1)

    deadline = time.monotonic() + 1
    while True:
        later_reader = backend.try_acquire_shared(GLOBAL_EXECUTION_GATE)
        if later_reader is None:
            break
        later_reader.release()
        if time.monotonic() >= deadline:
            pytest.fail("waiting writer never fenced new shared leases")

    held_reader.release()
    assert writer_acquired.wait(1)
    assert writer_finished.wait(1)
    thread.join(timeout=1)
    assert not thread.is_alive()
 
