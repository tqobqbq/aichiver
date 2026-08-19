"""Deterministic in-process execution gates for tests and local ownership."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from threading import Condition, Lock
from typing import Self

from aichiver.execution_gates.gates.contracts import GateLease
from aichiver.execution_gates.gates.models import GateFence, GateKey, GateMode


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
    """Writer-preferring shared/exclusive gates within one Python process."""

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


__all__ = ["InProcessGateBackend"]
