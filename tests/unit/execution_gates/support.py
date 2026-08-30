"""Test doubles shared by execution-gate unit tests."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import math
from threading import Condition, Lock
import time
from typing import Self

from aichiver.execution_gates.admission import (
    RouteAdmissionController,
    RouteState,
)
from aichiver.execution_gates.gates import (
    ExecutionGateQuarantine,
    GateBackendError,
    GateFence,
    GateKey,
    GateLease,
    GateMode,
)


@dataclass(slots=True)
class _GateState:
    readers: int = 0
    writer: bool = False
    waiting_writers: int = 0


class _InProcessLease:
    def __init__(
        self,
        backend: InProcessGateBackend,
        key: GateKey,
        mode: GateMode,
        fencing_token: int | None = None,
    ) -> None:
        self._backend = backend
        self._key = key
        self._mode = mode
        self._fencing_token = fencing_token
        self._release_lock = Lock()
        self._released = False

    @property
    def key(self) -> GateKey:
        return self._key

    @property
    def mode(self) -> GateMode:
        return self._mode

    @property
    def released(self) -> bool:
        with self._release_lock:
            return self._released

    @property
    def fencing_token(self) -> int | None:
        return self._fencing_token

    @property
    def fence(self) -> GateFence | None:
        if self._fencing_token is None:
            return None
        return GateFence(self._fencing_token, 0)

    @property
    def backend_pid(self) -> int | None:
        return None

    def assert_held(self) -> None:
        if self.released:
            raise RuntimeError("execution gate lease has already been released")

    def release(self) -> None:
        with self._release_lock:
            if self._released:
                return
            self._released = True
        self._backend._release(self._key, self._mode)

    def __enter__(self) -> Self:
        if self.released:
            raise RuntimeError("cannot re-enter a released gate lease")
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.release()


class InProcessGateBackend:
    """Deterministic execution-gate fake for unit tests."""

    def __init__(self) -> None:
        self._condition = Condition()
        self._states: dict[GateKey, _GateState] = {}
        self._next_fencing_token = 1

    def try_acquire_shared(self, key: GateKey) -> GateLease | None:
        _require_gate_key(key)
        with self._condition:
            state = self._states.setdefault(key, _GateState())
            if state.writer or state.waiting_writers:
                self._discard_idle_state(key, state)
                return None
            state.readers += 1
            return _InProcessLease(self, key, GateMode.SHARED)

    def acquire_exclusive(
        self,
        key: GateKey,
        *,
        timeout: float | None = None,
    ) -> GateLease | None:
        _require_gate_key(key)
        if timeout is not None and (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout < 0
        ):
            raise ValueError("timeout must be finite, non-negative, or None")
        deadline = None if timeout is None else time.monotonic() + float(timeout)
        with self._condition:
            state = self._states.setdefault(key, _GateState())
            state.waiting_writers += 1
            try:
                while state.writer or state.readers:
                    if deadline is None:
                        self._condition.wait()
                        continue
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return None
                    self._condition.wait(remaining)
                state.writer = True
                token = self._next_fencing_token
                self._next_fencing_token += 1
                return _InProcessLease(
                    self,
                    key,
                    GateMode.EXCLUSIVE,
                    fencing_token=token,
                )
            finally:
                state.waiting_writers -= 1
                self._discard_idle_state(key, state)

    def _release(self, key: GateKey, mode: GateMode) -> None:
        with self._condition:
            state = self._states.get(key)
            if state is None:
                raise RuntimeError("gate lease state disappeared before release")
            if mode is GateMode.SHARED:
                if state.readers < 1:
                    raise RuntimeError("shared gate lease count underflow")
                state.readers -= 1
            else:
                if not state.writer:
                    raise RuntimeError("exclusive gate lease was not held")
                state.writer = False
            self._discard_idle_state(key, state)
            self._condition.notify_all()

    def _discard_idle_state(self, key: GateKey, state: _GateState) -> None:
        if not state.readers and not state.writer and not state.waiting_writers:
            self._states.pop(key, None)


def _require_gate_key(key: GateKey) -> None:
    if not isinstance(key, GateKey):
        raise TypeError("gate key must be a GateKey")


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
