"""Test doubles shared by execution-gate unit tests."""

from __future__ import annotations

from collections.abc import Iterable

from aichiver.execution_gates.admission import (
    RouteAdmissionController,
    RouteState,
)
from aichiver.execution_gates.gates import (
    ExecutionGateQuarantine,
    GateBackendError,
    GateKey,
    InProcessGateBackend,
)


def _state(
    *,
    apex_id: int = 11,
    current: int = 7,
    pending: int | None = None,
    waiting: bool = False,
    status: str = "active",
    revision: str | None = "release-a",
) -> RouteState[str]:
    return RouteState(
        apex_id=apex_id,
        current_package_id=current,
        pending_package_id=pending,
        waiting=waiting,
        package_status=status,
        runtime_revision=revision,
        runtime_snapshot=f"snapshot:{revision}" if revision is not None else None,
    )


class _Reader:
    def __init__(self, states: Iterable[RouteState[str] | Exception], events=None) -> None:
        self._states = iter(states)
        self.events = events if events is not None else []
        self.calls = 0

    def read(self, apex_id: int) -> RouteState[str]:
        self.calls += 1
        self.events.append(f"read:{apex_id}")
        value = next(self._states)
        if isinstance(value, Exception):
            raise value
        return value


class _RecordingBackend(InProcessGateBackend):
    def __init__(self, events=None) -> None:
        super().__init__()
        self.events = events if events is not None else []

    def try_acquire_shared(self, key):
        self.events.append(f"gate:{key.kind}:{key.package_id}")
        return super().try_acquire_shared(key)


class _FailingBackend:
    def try_acquire_shared(self, key):
        raise ConnectionError("database unavailable")

    def acquire_exclusive(self, key, *, timeout=None):
        raise ConnectionError("database unavailable")


class _FaultLease:
    def __init__(self, backend, delegate) -> None:
        self.backend = backend
        self.delegate = delegate

    @property
    def key(self):
        return self.delegate.key

    @property
    def mode(self):
        return self.delegate.mode

    @property
    def released(self):
        return self.delegate.released

    @property
    def fencing_token(self):
        return self.delegate.fencing_token

    @property
    def fence(self):
        return self.delegate.fence

    @property
    def backend_pid(self):
        return self.delegate.backend_pid

    def assert_held(self) -> None:
        if self.key in self.backend.fail_assert:
            raise GateBackendError("injected gate proof failure")
        self.delegate.assert_held()

    def release(self) -> None:
        self.backend.release_attempts.append(self.key)
        if self.key in self.backend.fail_release:
            raise GateBackendError("injected gate release failure")
        self.delegate.release()

    def __enter__(self):
        self.assert_held()
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.release()


class _FaultBackend(InProcessGateBackend):
    def __init__(self) -> None:
        super().__init__()
        self.fail_assert: set[GateKey] = set()
        self.fail_release: set[GateKey] = set()
        self.release_attempts: list[GateKey] = []
        self.shared_acquisitions = 0

    def try_acquire_shared(self, key):
        self.shared_acquisitions += 1
        lease = super().try_acquire_shared(key)
        return None if lease is None else _FaultLease(self, lease)


def _controller(reader, backend=None, quarantine=None):
    return RouteAdmissionController(
        backend=backend or InProcessGateBackend(),
        reader=reader,
        quarantine=quarantine or ExecutionGateQuarantine(),
    )

