"""Execution-gate contracts and a deterministic in-process implementation.

Production must inject a cross-process backend (for example PostgreSQL
advisory locks held by dedicated control connections).  The in-process
backend in this module is deliberately explicit: it is useful for unit tests
and single-process coordination, but is never selected as a production
fallback.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from enum import StrEnum
from threading import Condition, Lock
from typing import Callable, Mapping, Protocol, Self

from webarchiver.integer_limits import (
    validate_nonzero_signed_int32,
    validate_signed_int32,
)


class GateMode(StrEnum):
    SHARED = "shared"
    EXCLUSIVE = "exclusive"


class GateKind(StrEnum):
    GLOBAL_EXECUTION = "global_execution"
    PACKAGE_GENERATION = "package_generation"


class GateBackendError(RuntimeError):
    """A gate control-lane operation did not have a reliable outcome."""


@dataclass(frozen=True, slots=True)
class GateFence:
    epoch: int
    backend_pid: int

    def __post_init__(self) -> None:
        if (
            isinstance(self.epoch, bool)
            or not isinstance(self.epoch, int)
            or self.epoch <= 0
        ):
            raise ValueError("gate fence epoch must be a positive integer")
        if (
            isinstance(self.backend_pid, bool)
            or not isinstance(self.backend_pid, int)
            or self.backend_pid < 0
        ):
            raise ValueError("gate fence backend pid must be a non-negative integer")


@dataclass(frozen=True, slots=True)
class GateKey:
    """A collision-free logical gate identity."""

    kind: GateKind
    package_id: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, GateKind):
            raise TypeError("gate kind must be a GateKind")
        if self.kind is GateKind.GLOBAL_EXECUTION:
            if self.package_id is not None:
                raise ValueError("the global execution gate has no package id")
            return
        validate_signed_int32(
            self.package_id,
            label="package generation gate package id",
        )

    @classmethod
    def global_execution(cls) -> Self:
        return cls(GateKind.GLOBAL_EXECUTION)

    @classmethod
    def package_generation(cls, package_id: int) -> Self:
        return cls(GateKind.PACKAGE_GENERATION, package_id)


GLOBAL_EXECUTION_GATE = GateKey.global_execution()


@dataclass(frozen=True, slots=True)
class DataTransactionFence:
    """PostgreSQL transaction-lock plan for one project data transaction.

    Control gates coordinate admission and fairness on dedicated sessions.
    These fences live in an independent PostgreSQL advisory-lock namespace and
    stay attached to the data transaction until COMMIT or ROLLBACK.  Global is
    always acquired first, followed by package keys in ascending order.
    """

    global_mode: GateMode
    package_modes: tuple[tuple[int, GateMode], ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.global_mode, GateMode):
            raise TypeError("data transaction global mode must be a GateMode")
        previous: int | None = None
        for item in self.package_modes:
            if not isinstance(item, tuple) or len(item) != 2:
                raise TypeError("data transaction package fences must be pairs")
            package_id, mode = item
            GateKey.package_generation(package_id)
            if not isinstance(mode, GateMode):
                raise TypeError("data transaction package mode must be a GateMode")
            if previous is not None and package_id <= previous:
                raise ValueError(
                    "data transaction package fences must be unique and ordered"
                )
            previous = package_id

    @property
    def locks(self) -> tuple[tuple[GateKey, GateMode], ...]:
        return (
            (GLOBAL_EXECUTION_GATE, self.global_mode),
            *tuple(
                (GateKey.package_generation(package_id), mode)
                for package_id, mode in self.package_modes
            ),
        )

    @classmethod
    def project(cls) -> Self:
        return cls(GateMode.SHARED)

    @classmethod
    def router(cls, package_id: int) -> Self:
        GateKey.package_generation(package_id)
        return cls(GateMode.SHARED, ((package_id, GateMode.SHARED),))

    @classmethod
    def validation(cls) -> Self:
        return cls(GateMode.EXCLUSIVE)

    @classmethod
    def activation(cls, package_id: int) -> Self:
        validate_nonzero_signed_int32(
            package_id,
            label="activation package id",
        )
        return cls(GateMode.EXCLUSIVE, ((package_id, GateMode.EXCLUSIVE),))

    @classmethod
    def package_write(cls, package_ids: object) -> Self:
        if isinstance(package_ids, (str, bytes)):
            raise TypeError("package fence ids must be an iterable of integers")
        try:
            normalized = tuple(sorted(set(package_ids)))  # type: ignore[arg-type]
        except TypeError as exc:
            raise TypeError(
                "package fence ids must be an iterable of integers"
            ) from exc
        for package_id in normalized:
            GateKey.package_generation(package_id)
        return cls(
            GateMode.SHARED,
            tuple((package_id, GateMode.EXCLUSIVE) for package_id in normalized),
        )

    def as_wire(self) -> dict[str, object]:
        return {
            "global_mode": self.global_mode.value,
            "packages": [
                {"package_id": package_id, "mode": mode.value}
                for package_id, mode in self.package_modes
            ],
        }

    @classmethod
    def from_wire(cls, value: object) -> Self:
        if not isinstance(value, Mapping) or set(value) != {
            "global_mode",
            "packages",
        }:
            raise ValueError("data transaction fence payload is invalid")
        raw_packages = value["packages"]
        if not isinstance(raw_packages, list):
            raise ValueError("data transaction package fence payload is invalid")
        packages: list[tuple[int, GateMode]] = []
        try:
            global_mode = GateMode(value["global_mode"])
            for item in raw_packages:
                if not isinstance(item, Mapping) or set(item) != {
                    "package_id",
                    "mode",
                }:
                    raise ValueError
                package_id = item["package_id"]
                if isinstance(package_id, bool) or not isinstance(package_id, int):
                    raise ValueError
                packages.append((package_id, GateMode(item["mode"])))
        except (TypeError, ValueError) as exc:
            raise ValueError("data transaction fence payload is invalid") from exc
        return cls(global_mode, tuple(packages))


class GateLease(Protocol):
    """One acquired gate mode, released explicitly or as a context manager."""

    @property
    def key(self) -> GateKey: ...

    @property
    def mode(self) -> GateMode: ...

    @property
    def released(self) -> bool: ...

    @property
    def fencing_token(self) -> int | None:
        """Database-ordered token for an exclusive lease, if available."""

        ...

    @property
    def fence(self) -> GateFence | None: ...

    @property
    def backend_pid(self) -> int | None: ...

    def assert_held(self) -> None: ...

    def release(self) -> None: ...

    def __enter__(self) -> Self: ...

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None: ...


class GateBackend(Protocol):
    """Backend required by routing and lifecycle publication.

    ``None`` is a reliable observation that a conflicting lease exists.  A
    backend failure must raise; callers distinguish that indeterminate state
    from ordinary maintenance.
    """

    def try_acquire_shared(self, key: GateKey) -> GateLease | None: ...

    def acquire_exclusive(
        self,
        key: GateKey,
        *,
        timeout: float | None = None,
    ) -> GateLease | None: ...


@dataclass(frozen=True, slots=True)
class ExecutionGateQuarantineSnapshot:
    poisoned: bool
    cause_type: str | None
    retained_leases: int
    unverified_leases: int


class ExecutionGateQuarantine:
    """Retain leases after backend cleanup can no longer be proved.

    Quarantined leases deliberately have no in-process release path. A
    supervised restart must close the uncertain data backend and the gate
    control sessions before admitting project database work again.
    """

    def __init__(
        self,
        durable_poison: Callable[[BaseException | None], None] | None = None,
    ) -> None:
        if durable_poison is not None and not callable(durable_poison):
            raise TypeError("durable_poison must be callable")
        self._lock = Lock()
        self._durable_lock = Lock()
        self._durable_poison = durable_poison
        self._durably_poisoned = False
        self._poisoned = False
        self._cause_type: str | None = None
        self._leases: list[GateLease] = []
        self._unverified_lease_ids: set[int] = set()

    def poison(self, cause: BaseException | None = None) -> None:
        """Irreversibly fail closed even when no live lease can be proved."""

        self._poison_locally(cause)
        self._ensure_durable(cause)

    def poison_and_hold(
        self,
        cause: BaseException | None,
        *leases: GateLease,
    ) -> None:
        """Retain every uncertain lease before durable poison can fail."""

        unique = self._poison_locally(cause, *leases)
        failures: set[int] = set()
        for lease in unique:
            try:
                lease.assert_held()
            except BaseException:
                failures.add(id(lease))
        if failures:
            with self._lock:
                self._unverified_lease_ids.update(failures)
        self._ensure_durable(cause)

    def _poison_locally(
        self,
        cause: BaseException | None,
        *leases: GateLease,
    ) -> tuple[GateLease, ...]:
        unique: list[GateLease] = []
        for lease in leases:
            if all(existing is not lease for existing in unique):
                unique.append(lease)
        with self._lock:
            self._poisoned = True
            if cause is not None and self._cause_type is None:
                self._cause_type = type(cause).__name__
            for lease in unique:
                if all(existing is not lease for existing in self._leases):
                    self._leases.append(lease)
        return tuple(unique)

    def _ensure_durable(self, cause: BaseException | None) -> None:
        callback = self._durable_poison
        if callback is None:
            return
        with self._durable_lock:
            with self._lock:
                if self._durably_poisoned:
                    return
            callback(cause)
            with self._lock:
                self._durably_poisoned = True

    def hold(self, *leases: GateLease) -> None:
        """Poison first, then retain and best-effort verify every lease."""

        self.poison_and_hold(None, *leases)

    @property
    def poisoned(self) -> bool:
        with self._lock:
            return self._poisoned

    @property
    def cause_type(self) -> str | None:
        with self._lock:
            return self._cause_type

    @property
    def held_count(self) -> int:
        with self._lock:
            return len(self._leases)

    @property
    def unverified_count(self) -> int:
        with self._lock:
            return len(self._unverified_lease_ids)

    def snapshot(self) -> ExecutionGateQuarantineSnapshot:
        with self._lock:
            return ExecutionGateQuarantineSnapshot(
                poisoned=self._poisoned,
                cause_type=self._cause_type,
                retained_leases=len(self._leases),
                unverified_leases=len(self._unverified_lease_ids),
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
    """Writer-preferring shared/exclusive gates for tests and local ownership.

    This backend coordinates threads in exactly one Python process.  It is not
    crash-recoverable across processes and must not be installed implicitly by
    application wiring.
    """

    def __init__(self) -> None:
        self._condition = Condition()
        self._states: dict[GateKey, _GateState] = {}
        self._next_fencing_token = 1

    def try_acquire_shared(self, key: GateKey) -> GateLease | None:
        _require_gate_key(key)
        with self._condition:
            state = self._states.setdefault(key, _GateState())
            # Writer preference prevents a stream of new executions from
            # starving validation/publication once its exclusive wait starts.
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


__all__ = [
    "DataTransactionFence",
    "GLOBAL_EXECUTION_GATE",
    "ExecutionGateQuarantine",
    "ExecutionGateQuarantineSnapshot",
    "GateBackend",
    "GateBackendError",
    "GateFence",
    "GateKey",
    "GateKind",
    "GateLease",
    "GateMode",
    "InProcessGateBackend",
]
