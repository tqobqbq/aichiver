"""Global execution scope and its task-local data-access proof."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from threading import Condition
from typing import Self

from aichiver.execution_gates.gates.contracts import (
    GateBackend,
    GateBackendError,
    GateLease,
)
from aichiver.execution_gates.gates.models import GLOBAL_EXECUTION_GATE
from aichiver.execution_gates.gates.quarantine import ExecutionGateQuarantine
from aichiver.execution_gates.models import RouteDecision, RouteReason


class GlobalExecutionScope:
    """One fail-closed shared lease around project database work."""

    def __init__(
        self,
        backend: GateBackend,
        quarantine: ExecutionGateQuarantine,
    ) -> None:
        self._backend = backend
        self._quarantine = quarantine
        self._global_lease: GateLease | None = None
        self._decision: RouteDecision | None = None
        self._reason: RouteReason | None = None
        self._entered = False
        self._closed = False
        self._quarantined = False
        self._pins = 0
        self._condition = Condition()

    @property
    def decision(self) -> RouteDecision | None:
        with self._condition:
            return self._decision

    @property
    def reason(self) -> RouteReason | None:
        with self._condition:
            return self._reason

    @property
    def can_execute(self) -> bool:
        with self._condition:
            locally_active = (
                self._entered
                and not self._closed
                and not self._quarantined
                and self._decision is None
                and self._global_lease is not None
            )
        return locally_active and not self._quarantine.poisoned

    @property
    def quarantined(self) -> bool:
        with self._condition:
            return self._quarantined

    def assert_active(self) -> None:
        if self._quarantine.poisoned:
            raise RuntimeError("global execution is quarantined")
        with self._condition:
            pinned_before_proof = self._pins != 0
            lease = self._require_active_unlocked(
                allow_closing_pin=pinned_before_proof
            )
            self._pins += 1
        try:
            lease.assert_held()
        except BaseException as failure:
            if isinstance(failure, GateBackendError):
                try:
                    self._quarantine_with(self._quarantine, cause=failure)
                except BaseException as quarantine_failure:
                    failure.add_note(
                        "gate quarantine also failed: "
                        f"{quarantine_failure!r}"
                    )
            with self._condition:
                self._pins -= 1
                self._condition.notify_all()
            raise
        quarantine_clear = not self._quarantine.poisoned
        with self._condition:
            still_active = (
                quarantine_clear
                and self._entered
                and (not self._closed or pinned_before_proof)
                and not self._quarantined
                and self._decision is None
                and self._global_lease is lease
            )
            self._pins -= 1
            self._condition.notify_all()
        if not still_active:
            raise RuntimeError("global execution scope is not active")

    def _require_active_unlocked(
        self,
        *,
        allow_closing_pin: bool = False,
    ) -> GateLease:
        if (
            not self._entered
            or (self._closed and not allow_closing_pin)
            or self._quarantined
            or self._decision is not None
            or self._global_lease is None
        ):
            raise RuntimeError("global execution scope is not active")
        return self._global_lease

    @contextmanager
    def _pin(self) -> Iterator[None]:
        if self._quarantine.poisoned:
            raise RuntimeError("global execution is quarantined")
        with self._condition:
            lease = self._require_active_unlocked()
            self._pins += 1
        try:
            try:
                lease.assert_held()
            except GateBackendError as failure:
                self._quarantine_with(self._quarantine, cause=failure)
                raise
            if self._quarantine.poisoned:
                raise RuntimeError("global execution is quarantined")
            with self._condition:
                if self._require_active_unlocked() is not lease:
                    raise RuntimeError("global execution scope lease changed")
            yield
        finally:
            with self._condition:
                self._pins -= 1
                self._condition.notify_all()

    def quarantine(self, cause: BaseException | None = None) -> None:
        self._quarantine_with(self._quarantine, cause=cause)

    def _quarantine_with(
        self,
        quarantine: ExecutionGateQuarantine,
        *additional_leases: GateLease,
        cause: BaseException | None = None,
    ) -> None:
        with self._condition:
            global_lease = self._global_lease
            if global_lease is None:
                self._quarantined = True
            else:
                self._pins += 1
        if global_lease is None:
            quarantine.poison_and_hold(cause, *additional_leases)
            return
        try:
            quarantine.poison_and_hold(cause, *additional_leases, global_lease)
        except BaseException:
            with self._condition:
                self._pins -= 1
                self._condition.notify_all()
            raise
        else:
            with self._condition:
                lease_changed = (
                    self._global_lease is not global_lease
                    and self._global_lease is not None
                )
                if self._global_lease is global_lease:
                    self._global_lease = None
                self._quarantined = True
                self._pins -= 1
                self._condition.notify_all()
            if lease_changed:
                raise RuntimeError("global execution scope lease changed")

    def _assert_backend(self, backend: GateBackend) -> None:
        if self._backend is not backend:
            raise ValueError("execution scope belongs to a different gate backend")

    def _assert_quarantine(self, quarantine: ExecutionGateQuarantine) -> None:
        if self._quarantine is not quarantine:
            raise ValueError("execution scope belongs to a different quarantine")

    def close(self) -> None:
        with self._condition:
            if self._closed:
                return
            self._closed = True
            while self._pins:
                self._condition.wait()
            lease = self._global_lease
            self._global_lease = None
        if lease is None:
            return
        try:
            lease.release()
        except BaseException as failure:
            self._quarantine.poison_and_hold(failure, lease)
            with self._condition:
                if self._global_lease is lease:
                    self._global_lease = None
                self._quarantined = True
            raise

    def __enter__(self) -> Self:
        poisoned = self._quarantine.poisoned
        with self._condition:
            if self._entered or self._closed:
                raise RuntimeError("execution scope cannot be entered twice")
            self._entered = True
            if poisoned:
                self._decision = RouteDecision.MAINTENANCE
                self._reason = RouteReason.EXECUTION_QUARANTINED
                self._quarantined = True
                return self
            self._pins += 1
        try:
            lease = self._backend.try_acquire_shared(GLOBAL_EXECUTION_GATE)
        except Exception:
            with self._condition:
                self._decision = RouteDecision.INDETERMINATE
                self._reason = RouteReason.GLOBAL_GATE_FAILED
                self._pins -= 1
                self._condition.notify_all()
        else:
            poisoned = self._quarantine.poisoned
            if poisoned and lease is not None:
                self._quarantine.hold(lease)
            with self._condition:
                if poisoned:
                    self._decision = RouteDecision.MAINTENANCE
                    self._reason = RouteReason.EXECUTION_QUARANTINED
                    self._quarantined = True
                else:
                    self._global_lease = lease
                if not poisoned and lease is None:
                    self._decision = RouteDecision.MAINTENANCE
                    self._reason = RouteReason.GLOBAL_GATE_BUSY
                self._pins -= 1
                self._condition.notify_all()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()
__all__ = ["GlobalExecutionScope"]
