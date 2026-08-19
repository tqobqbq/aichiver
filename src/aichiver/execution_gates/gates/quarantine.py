"""Fail-closed retention for execution leases with uncertain cleanup."""

from __future__ import annotations

from dataclasses import dataclass
from threading import Lock
from typing import Callable

from aichiver.execution_gates.gates.contracts import GateLease


@dataclass(frozen=True, slots=True)
class ExecutionGateQuarantineSnapshot:
    poisoned: bool
    cause_type: str | None
    retained_leases: int
    unverified_leases: int


class ExecutionGateQuarantine:
    """Retain leases after backend cleanup can no longer be proved."""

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
        self._poison_locally(cause)
        self._ensure_durable(cause)

    def poison_and_hold(
        self,
        cause: BaseException | None,
        *leases: GateLease,
    ) -> None:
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


__all__ = ["ExecutionGateQuarantine", "ExecutionGateQuarantineSnapshot"]
