"""Fail-closed route admission over global and per-package execution gates."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from threading import Condition
from typing import Generic, Protocol, Self, TypeVar

from webarchiver.integer_limits import (
    validate_nonzero_signed_int32,
    validate_signed_int32,
)
from webarchiver.route_packages.execution_context import bind_execution_scope
from webarchiver.route_packages.gates import (
    GLOBAL_EXECUTION_GATE,
    ExecutionGateQuarantine,
    GateBackend,
    GateBackendError,
    GateKey,
    GateLease,
)


RuntimeSnapshotT_co = TypeVar("RuntimeSnapshotT_co", covariant=True)
QuarantineLeases = Callable[[GateLease | None, BaseException | None], None]


class RouteDecision(StrEnum):
    RUN = "run"
    CANCELLED = "cancelled"
    MAINTENANCE = "maintenance"
    INDETERMINATE = "indeterminate"


class RouteReason(StrEnum):
    READY = "ready"
    GLOBAL_GATE_BUSY = "global_gate_busy"
    GLOBAL_GATE_FAILED = "global_gate_failed"
    EXECUTION_QUARANTINED = "execution_quarantined"
    STATE_READ_FAILED = "state_read_failed"
    INVALID_STATE = "invalid_state"
    APEX_WAITING = "apex_waiting"
    PACKAGE_NOT_ACTIVE = "package_not_active"
    SNAPSHOT_UNAVAILABLE = "snapshot_unavailable"
    PACKAGE_GATE_BUSY = "package_gate_busy"
    PACKAGE_GATE_FAILED = "package_gate_failed"
    CURRENT_CHANGED = "current_changed"
    SNAPSHOT_CHANGED = "snapshot_changed"


@dataclass(frozen=True, slots=True)
class RouteState(Generic[RuntimeSnapshotT_co]):
    """One complete, reliable read of the current route.

    Pending identity is observed only to prove the waiting invariant; it is
    never a routing target or fallback. ``runtime_revision`` is a stable
    identity covering the immutable snapshot and its pinned effective limits.
    """

    apex_id: int
    current_package_id: int
    pending_package_id: int | None
    waiting: bool
    package_status: str
    runtime_revision: str | None
    runtime_snapshot: RuntimeSnapshotT_co | None


class RouteStateReader(Protocol[RuntimeSnapshotT_co]):
    def read(self, apex_id: int) -> RouteState[RuntimeSnapshotT_co]: ...


class GlobalExecutionScope:
    """One fail-closed shared lease around project database work.

    Enter this scope before opening the operation's data session.  A busy
    global gate is ordinary maintenance; a control-lane error is
    indeterminate.  Neither state authorizes database-dependent work.
    """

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
        """Prove that this entered scope still owns its global shared lease."""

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
        """Keep the global lease owned while a borrowed selection is open."""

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
        """Irreversibly retain this scope's global lease after uncertainty."""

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
            quarantine.poison_and_hold(
                cause,
                *additional_leases,
                global_lease,
            )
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
        else:
            return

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


class ExecutionGateController:
    """Create global shared scopes for non-routing project operations."""

    def __init__(
        self,
        backend: GateBackend,
        *,
        quarantine: ExecutionGateQuarantine,
    ) -> None:
        self._backend = backend
        self._quarantine = quarantine

    def execution_scope(self) -> GlobalExecutionScope:
        return GlobalExecutionScope(self._backend, self._quarantine)


@dataclass(slots=True)
class RouteAdmission(Generic[RuntimeSnapshotT_co]):
    decision: RouteDecision
    reason: RouteReason
    package_id: int | None = None
    state: RouteState[RuntimeSnapshotT_co] | None = None
    _package_lease: GateLease | None = field(default=None, repr=False)
    _on_release: Callable[[RouteAdmission[RuntimeSnapshotT_co]], None] | None = field(
        default=None,
        repr=False,
    )
    _assert_selection_active: Callable[[], None] | None = field(
        default=None,
        repr=False,
    )
    _quarantine_leases: QuarantineLeases | None = field(
        default=None,
        repr=False,
    )
    _released: bool = field(default=False, init=False, repr=False)
    _quarantined: bool = field(default=False, init=False, repr=False)
    _closing: bool = field(default=False, init=False, repr=False)
    _settling: bool = field(default=False, init=False, repr=False)
    _frame_pins: int = field(default=0, init=False, repr=False)
    _proof_pins: int = field(default=0, init=False, repr=False)
    _quarantine_requested: bool = field(default=False, init=False, repr=False)
    _quarantine_cause: BaseException | None = field(default=None, init=False, repr=False)
    _quarantine_attempts: int = field(default=0, init=False, repr=False)
    _release_quarantine: QuarantineLeases | None = field(
        default=None,
        init=False,
        repr=False,
    )
    _orphaned_lease: GateLease | None = field(default=None, init=False, repr=False)
    _condition: Condition = field(default_factory=Condition, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.decision is RouteDecision.RUN:
            if (
                self.state is None
                or self._package_lease is None
                or self._assert_selection_active is None
                or self._quarantine_leases is None
            ):
                raise ValueError(
                    "a runnable admission requires state and active execution leases"
                )
            if self.package_id != self.state.current_package_id:
                raise ValueError("runnable admission package does not match current")
        elif any(
            value is not None
            for value in (
                self._package_lease,
                self._assert_selection_active,
                self._quarantine_leases,
            )
        ):
            raise ValueError("only a runnable admission may retain execution leases")

    @property
    def should_run(self) -> bool:
        return self.decision is RouteDecision.RUN

    @property
    def scheduler_cursor_should_advance(self) -> bool:
        """Whether cancellation is eligible for durable cursor settlement.

        The caller must still commit the cursor update successfully while the
        surrounding global shared scope is held. This property never claims
        that settlement already happened.
        """

        return self.decision is RouteDecision.CANCELLED

    @property
    def released(self) -> bool:
        with self._condition:
            return self._released

    @property
    def quarantined(self) -> bool:
        with self._condition:
            return self._quarantined

    def assert_active(self) -> None:
        """Prove that both execution gates are still held without exposing them."""

        with self._condition:
            lease, assert_selection_active = self._active_lease_unlocked(
                allow_closing_frame=True
            )
            self._proof_pins += 1
        try:
            try:
                assert_selection_active()
                lease.assert_held()
            except GateBackendError as failure:
                self.quarantine(failure)
                raise
            with self._condition:
                if (
                    self._released
                    or self._quarantined
                    or self._package_lease is not lease
                    or self._assert_selection_active is not assert_selection_active
                ):
                    raise RuntimeError("route admission is no longer active")
        finally:
            with self._condition:
                self._proof_pins -= 1
                self._condition.notify_all()

    @contextmanager
    def execution_frame(self) -> Iterator[Self]:
        """Pin this admission until one synchronous package execution settles."""

        with self._condition:
            lease, assert_selection_active = self._active_lease_unlocked()
            self._frame_pins += 1
        try:
            try:
                assert_selection_active()
                lease.assert_held()
            except GateBackendError as failure:
                self.quarantine(failure)
                raise
            with self._condition:
                if (
                    self._released
                    or self._quarantined
                    or self._package_lease is not lease
                    or self._assert_selection_active is not assert_selection_active
                ):
                    raise RuntimeError("route admission is no longer active")
            yield self
        finally:
            with self._condition:
                self._frame_pins -= 1
                self._condition.notify_all()

    def _active_lease_unlocked(
        self,
        *,
        allow_closing_frame: bool = False,
    ) -> tuple[GateLease, Callable[[], None]]:
        if self.decision is not RouteDecision.RUN:
            raise RuntimeError("route admission is not runnable")
        if self._released:
            raise RuntimeError("route admission has already been released")
        if self._quarantined:
            raise RuntimeError("route admission is quarantined")
        if self._closing and not (allow_closing_frame and self._frame_pins):
            raise RuntimeError("route admission is closing")
        lease = self._package_lease
        assert_selection_active = self._assert_selection_active
        if lease is None or assert_selection_active is None:
            raise RuntimeError("route admission no longer owns its execution leases")
        return lease, assert_selection_active

    def quarantine(self, cause: BaseException | None = None) -> None:
        """Transfer the package and global leases into process quarantine."""

        with self._condition:
            while self._settling and not self._released:
                self._condition.wait()
            if self._quarantined:
                return
            if self.decision is not RouteDecision.RUN:
                raise RuntimeError("only a runnable admission can be quarantined")
            released = self._released
            lease = (
                None
                if released and self._settling
                else self._orphaned_lease if released else self._package_lease
            )
            quarantine = (
                self._release_quarantine if released else self._quarantine_leases
            )
            if lease is None or quarantine is None:
                if released and quarantine is not None:
                    # Normal release may already own the package lease I/O. The
                    # global lease can still be transferred immediately.
                    lease = None
                else:
                    raise RuntimeError(
                        "route admission no longer owns its execution leases"
                    )
            self._quarantine_requested = True
            if self._quarantine_cause is None:
                self._quarantine_cause = cause
            self._closing = True
            if released:
                self._quarantine_attempts += 1
                callback = None
            else:
                self._settling = True
                callback = self._on_release
        try:
            quarantine(lease, cause)
        except BaseException:
            with self._condition:
                if released:
                    self._quarantine_attempts -= 1
                else:
                    self._settling = False
                self._condition.notify_all()
            raise
        with self._condition:
            if released:
                self._quarantine_attempts -= 1
                self._orphaned_lease = None
            else:
                self._package_lease = None
                self._assert_selection_active = None
                self._quarantine_leases = None
                self._released = True
                self._settling = False
                self._on_release = None
            self._quarantined = True
            self._quarantine_requested = False
            self._release_quarantine = None
            self._condition.notify_all()
        if callback is not None:
            callback(self)

    def release(self) -> None:
        while True:
            retry_quarantine = False
            with self._condition:
                if self._released:
                    while self._settling:
                        self._condition.wait()
                    return
                if self._settling:
                    self._condition.wait()
                    continue
                if self._quarantine_requested:
                    retry_quarantine = True
                    quarantine_cause = self._quarantine_cause
                else:
                    self._closing = True
                    while (
                        self._frame_pins or self._proof_pins
                    ) and not self._released and not self._settling:
                        self._condition.wait()
                    if self._released or self._settling:
                        continue
                    if self._quarantine_requested:
                        continue
                    lease = self._package_lease
                    quarantine = self._quarantine_leases
                    callback, self._on_release = self._on_release, None
                    self._package_lease = None
                    self._assert_selection_active = None
                    self._quarantine_leases = None
                    self._orphaned_lease = lease
                    self._release_quarantine = quarantine
                    self._released = True
                    self._settling = True
                    self._condition.notify_all()
                    break
            if retry_quarantine:
                self.quarantine(quarantine_cause)
                return
        released_cleanly = False
        try:
            if lease is not None:
                lease.release()
            released_cleanly = True
        except BaseException as failure:
            if lease is not None and quarantine is not None:
                try:
                    quarantine(lease, failure)
                except BaseException as quarantine_failure:
                    failure.add_note(
                        "gate quarantine callback also failed: "
                        f"{quarantine_failure!r}"
                    )
                    with self._condition:
                        self._quarantine_requested = True
                        if self._quarantine_cause is None:
                            self._quarantine_cause = failure
                else:
                    with self._condition:
                        self._quarantined = True
                        self._quarantine_requested = False
            raise
        finally:
            with self._condition:
                while self._quarantine_attempts:
                    self._condition.wait()
                if released_cleanly or self._quarantined:
                    self._orphaned_lease = None
                if self._quarantined or not self._quarantine_requested:
                    self._release_quarantine = None
                self._settling = False
                self._condition.notify_all()
            if callback is not None:
                callback(self)

    def __enter__(self) -> Self:
        with self._condition:
            if self._released or self._closing:
                raise RuntimeError("cannot re-enter a released route admission")
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.release()


class RouteSelectionScope(
    GlobalExecutionScope,
    Generic[RuntimeSnapshotT_co],
):
    """Global shared scope that must be entered before scheduler selection."""

    def __init__(
        self,
        *,
        backend: GateBackend,
        reader: RouteStateReader[RuntimeSnapshotT_co],
        global_scope: GlobalExecutionScope | None = None,
        quarantine: ExecutionGateQuarantine,
    ) -> None:
        super().__init__(backend, quarantine)
        if global_scope is not None:
            global_scope._assert_backend(backend)
            global_scope._assert_quarantine(quarantine)
        self._reader = reader
        self._borrowed_global_scope = global_scope
        self._borrowed_pin: AbstractContextManager[None] | None = None
        self._quarantine = quarantine
        self._poisoned = False
        self._closing = False
        self._admit_pins = 0
        self._admissions: list[RouteAdmission[RuntimeSnapshotT_co]] = []

    @property
    def can_select(self) -> bool:
        with self._condition:
            if self._poisoned or self._closing:
                return False
        borrowed = self._borrowed_global_scope
        if borrowed is None:
            return self.can_execute
        if self._decision is not None:
            return False
        try:
            borrowed.assert_active()
        except GateBackendError as failure:
            self._mark_borrowed_global_failure(failure, quarantine=True)
            return False
        except RuntimeError as failure:
            self._mark_borrowed_global_failure(failure, quarantine=False)
            return False
        except Exception as failure:
            self._mark_borrowed_global_failure(failure, quarantine=True)
            return False
        return self._entered and not self._closed

    def assert_active(self) -> None:
        if self._poisoned:
            raise RuntimeError("route selection scope is quarantined")
        borrowed = self._borrowed_global_scope
        if borrowed is None:
            super().assert_active()
            return
        if not self._entered or self._closed:
            raise RuntimeError("borrowed route selection scope is not active")
        borrowed.assert_active()

    @property
    def scheduler_cursor_should_advance(self) -> bool:
        # A global gate conflict happens before selection and is maintenance,
        # never an apex cancellation.
        return False

    def admit(self, apex_id: int) -> RouteAdmission[RuntimeSnapshotT_co]:
        with self._condition:
            if not self._entered or self._closed or self._closing:
                raise RuntimeError(
                    "route admission requires an active selection scope"
                )
            if self._poisoned:
                raise RuntimeError("quarantined selection scope can only be closed")
            self._admit_pins += 1
        try:
            if not self.can_select:
                raise RuntimeError(
                    "routing cannot run when global selection is unavailable"
                )
            return self._admit(apex_id)
        finally:
            with self._condition:
                self._admit_pins -= 1
                self._condition.notify_all()

    def _admit(self, apex_id: int) -> RouteAdmission[RuntimeSnapshotT_co]:
        apex_id = validate_signed_int32(apex_id, label="apex_id")
        first = self._read_state(apex_id)
        if isinstance(first, RouteAdmission):
            return first
        malformed = _state_error(first, expected_apex_id=apex_id)
        if malformed is not None:
            return self._indeterminate(RouteReason.INVALID_STATE)
        cancellation = _cancellation_reason(first)
        if cancellation is not None:
            return RouteAdmission(
                RouteDecision.CANCELLED,
                cancellation,
                package_id=first.current_package_id,
            )

        package_key = GateKey.package_generation(first.current_package_id)
        if self._quarantine.poisoned:
            self._poisoned = True
            return RouteAdmission(
                RouteDecision.MAINTENANCE,
                RouteReason.EXECUTION_QUARANTINED,
            )
        try:
            package_lease = self._backend.try_acquire_shared(package_key)
        except Exception:
            return self._indeterminate(RouteReason.PACKAGE_GATE_FAILED)

        if package_lease is None:
            second = self._read_state(apex_id)
            if isinstance(second, RouteAdmission):
                return second
            if _state_error(second, expected_apex_id=apex_id) is not None:
                return self._indeterminate(RouteReason.INVALID_STATE)
            cancellation = _cancellation_reason(second)
            if cancellation is not None:
                return RouteAdmission(
                    RouteDecision.CANCELLED,
                    cancellation,
                    package_id=second.current_package_id,
                )
            return self._indeterminate(RouteReason.PACKAGE_GATE_BUSY)

        if self._quarantine.poisoned:
            self._quarantine_admission(package_lease)
            return RouteAdmission(
                RouteDecision.MAINTENANCE,
                RouteReason.EXECUTION_QUARANTINED,
            )

        owns_package_lease = True

        def release_package() -> None:
            nonlocal owns_package_lease
            owns_package_lease = False
            self._release_package_or_quarantine(package_lease)

        try:
            second = self._read_state(apex_id)
            if isinstance(second, RouteAdmission):
                release_package()
                return second
            if _state_error(second, expected_apex_id=apex_id) is not None:
                release_package()
                return self._indeterminate(RouteReason.INVALID_STATE)
            cancellation = _cancellation_reason(second)
            if cancellation is not None:
                release_package()
                return RouteAdmission(
                    RouteDecision.CANCELLED,
                    cancellation,
                    package_id=second.current_package_id,
                )
            if second.current_package_id != first.current_package_id:
                release_package()
                return self._indeterminate(RouteReason.CURRENT_CHANGED)
            if second.runtime_revision != first.runtime_revision:
                release_package()
                return self._indeterminate(RouteReason.SNAPSHOT_CHANGED)
        except BaseException:
            # This guard owns the lease until it has deliberately transferred
            # it into a runnable admission.
            if owns_package_lease:
                release_package()
            raise

        admission = RouteAdmission(
            RouteDecision.RUN,
            RouteReason.READY,
            package_id=second.current_package_id,
            state=second,
            _package_lease=package_lease,
            _on_release=self._forget_admission,
            _assert_selection_active=self.assert_active,
            _quarantine_leases=self._quarantine_admission,
        )
        with self._condition:
            self._admissions.append(admission)
        return admission

    def _read_state(
        self,
        apex_id: int,
    ) -> RouteState[RuntimeSnapshotT_co] | RouteAdmission[RuntimeSnapshotT_co]:
        try:
            owner = self._borrowed_global_scope or self
            with bind_execution_scope(owner):
                return self._reader.read(apex_id)
        except Exception:
            return self._indeterminate(RouteReason.STATE_READ_FAILED)

    @staticmethod
    def _indeterminate(
        reason: RouteReason,
    ) -> RouteAdmission[RuntimeSnapshotT_co]:
        return RouteAdmission(RouteDecision.INDETERMINATE, reason)

    def _forget_admission(self, admission: RouteAdmission[RuntimeSnapshotT_co]) -> None:
        with self._condition:
            try:
                self._admissions.remove(admission)
            except ValueError:
                pass

    def _quarantine_admission(
        self,
        package_lease: GateLease | None,
        cause: BaseException | None = None,
    ) -> None:
        owner = self._borrowed_global_scope or self
        owner._quarantine_with(
            self._quarantine,
            *((package_lease,) if package_lease is not None else ()),
            cause=cause,
        )
        self._poisoned = True

    def _release_package_or_quarantine(self, lease: GateLease) -> None:
        try:
            lease.release()
        except BaseException as failure:
            self._quarantine_admission(lease, failure)
            raise

    def close(self) -> None:
        with self._condition:
            if self._closed:
                return
            if self._closing:
                while not self._closed:
                    self._condition.wait()
                return
            self._closing = True
            while self._admit_pins:
                self._condition.wait()
            admissions = self._admissions.copy()
        failures: list[BaseException] = []
        # Release package frames before the global execution frame.
        for admission in reversed(admissions):
            try:
                admission.release()
            except BaseException as failure:
                failures.append(failure)
        if failures and not self._quarantine.poisoned:
            owner = self._borrowed_global_scope or self
            try:
                owner._quarantine_with(
                    self._quarantine,
                    cause=failures[0],
                )
                self._poisoned = True
            except BaseException as failure:
                failures.append(failure)
        with self._condition:
            self._admissions.clear()
        try:
            if self._borrowed_global_scope is None:
                try:
                    super().close()
                except BaseException as failure:
                    failures.append(failure)
            else:
                with self._condition:
                    self._closed = True
                pin, self._borrowed_pin = self._borrowed_pin, None
                if pin is not None:
                    try:
                        pin.__exit__(None, None, None)
                    except BaseException as failure:
                        failures.append(failure)
        finally:
            with self._condition:
                self._closing = False
                self._closed = True
                self._condition.notify_all()
        if failures:
            raise BaseExceptionGroup("route selection close failed", failures)

    def __enter__(self) -> Self:
        borrowed = self._borrowed_global_scope
        if borrowed is None:
            super().__enter__()
        else:
            if self._entered or self._closed:
                raise RuntimeError("selection scope cannot be entered twice")
            self._entered = True
            pin = borrowed._pin()
            try:
                pin.__enter__()
            except GateBackendError as failure:
                self._mark_borrowed_global_failure(failure, quarantine=True)
            except RuntimeError as failure:
                self._mark_borrowed_global_failure(failure, quarantine=False)
            except Exception as failure:
                self._mark_borrowed_global_failure(failure, quarantine=True)
            else:
                self._borrowed_pin = pin
        return self

    def _mark_gate_failure(self, failure: BaseException) -> None:
        owner = self._borrowed_global_scope or self
        owner._quarantine_with(self._quarantine, cause=failure)
        self._poisoned = True
        with self._condition:
            self._decision = RouteDecision.INDETERMINATE
            self._reason = RouteReason.GLOBAL_GATE_FAILED

    def _mark_borrowed_global_failure(
        self,
        failure: BaseException,
        *,
        quarantine: bool,
    ) -> None:
        borrowed = self._borrowed_global_scope
        decision = borrowed.decision if borrowed is not None else None
        reason = borrowed.reason if borrowed is not None else None
        if quarantine:
            self._mark_gate_failure(failure)
            return
        if self._quarantine.poisoned:
            decision = RouteDecision.MAINTENANCE
            reason = RouteReason.EXECUTION_QUARANTINED
        elif decision not in {
            RouteDecision.MAINTENANCE,
            RouteDecision.INDETERMINATE,
        }:
            decision = RouteDecision.INDETERMINATE
            reason = RouteReason.GLOBAL_GATE_FAILED
        elif reason is None:
            reason = (
                RouteReason.GLOBAL_GATE_BUSY
                if decision is RouteDecision.MAINTENANCE
                else RouteReason.GLOBAL_GATE_FAILED
            )
        with self._condition:
            self._decision = decision
            self._reason = reason


class RouteAdmissionController(Generic[RuntimeSnapshotT_co]):
    """Create global-before-selection routing scopes with injected I/O."""

    def __init__(
        self,
        *,
        backend: GateBackend,
        reader: RouteStateReader[RuntimeSnapshotT_co],
        quarantine: ExecutionGateQuarantine,
    ) -> None:
        self._backend = backend
        self._reader = reader
        self._quarantine = quarantine

    def selection_scope(
        self,
        *,
        global_scope: GlobalExecutionScope | None = None,
    ) -> RouteSelectionScope[RuntimeSnapshotT_co]:
        return RouteSelectionScope(
            backend=self._backend,
            reader=self._reader,
            global_scope=global_scope,
            quarantine=self._quarantine,
        )


def _state_error(
    state: object,
    *,
    expected_apex_id: int,
) -> RouteReason | None:
    if not isinstance(state, RouteState):
        return RouteReason.INVALID_STATE
    if (
        not isinstance(state.apex_id, int)
        or isinstance(state.apex_id, bool)
        or state.apex_id != expected_apex_id
    ):
        return RouteReason.INVALID_STATE
    if not _is_signed_int32(state.current_package_id):
        return RouteReason.INVALID_STATE
    if state.pending_package_id is not None and (
        not _is_nonzero_signed_int32(state.pending_package_id)
    ):
        return RouteReason.INVALID_STATE
    if not isinstance(state.waiting, bool):
        return RouteReason.INVALID_STATE
    if not state.waiting and state.pending_package_id is not None:
        return RouteReason.INVALID_STATE
    if state.package_status not in {"active", "updating"}:
        return RouteReason.INVALID_STATE
    if state.runtime_revision is not None and (
        not isinstance(state.runtime_revision, str) or not state.runtime_revision
    ):
        return RouteReason.INVALID_STATE
    if (state.runtime_revision is None) != (state.runtime_snapshot is None):
        return RouteReason.INVALID_STATE
    return None


def _is_signed_int32(value: object) -> bool:
    try:
        validate_signed_int32(value, label="database identity")
    except ValueError:
        return False
    return True


def _is_nonzero_signed_int32(value: object) -> bool:
    try:
        validate_nonzero_signed_int32(value, label="database identity")
    except ValueError:
        return False
    return True


def _cancellation_reason(state: RouteState[object]) -> RouteReason | None:
    if state.waiting:
        return RouteReason.APEX_WAITING
    if state.package_status != "active":
        return RouteReason.PACKAGE_NOT_ACTIVE
    if state.runtime_revision is None:
        return RouteReason.SNAPSHOT_UNAVAILABLE
    return None


__all__ = [
    "RouteAdmission",
    "RouteAdmissionController",
    "ExecutionGateController",
    "GlobalExecutionScope",
    "RouteDecision",
    "RouteReason",
    "RouteSelectionScope",
    "RouteState",
    "RouteStateReader",
]
