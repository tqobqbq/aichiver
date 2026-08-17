from __future__ import annotations

from collections.abc import Iterable
from threading import Event, Thread
import time

import pytest

from webarchiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from webarchiver.route_packages.gates import (
    GLOBAL_EXECUTION_GATE,
    DataTransactionFence,
    ExecutionGateQuarantine,
    GateBackendError,
    GateKey,
    GateMode,
    InProcessGateBackend,
)
from webarchiver.route_packages.routing import (
    ExecutionGateController,
    RouteAdmissionController,
    RouteDecision,
    RouteReason,
    RouteState,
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


def test_global_shared_is_acquired_before_selection_and_state_reads() -> None:
    events: list[str] = []
    backend = _RecordingBackend(events)
    reader = _Reader([_state(), _state()], events)

    with _controller(reader, backend).selection_scope() as selection:
        assert selection.can_select
        events.append("select")
        with selection.admit(11) as admission:
            assert admission.decision is RouteDecision.RUN

    assert events == [
        "gate:global_execution:None",
        "select",
        "read:11",
        "gate:package_generation:7",
        "read:11",
    ]


def test_stable_active_current_runs_and_holds_both_shared_leases() -> None:
    backend = InProcessGateBackend()
    reader = _Reader([_state(), _state()])

    with _controller(reader, backend).selection_scope() as selection:
        with selection.admit(11) as admission:
            assert admission.should_run
            assert admission.state is not None
            assert admission.state.runtime_snapshot == "snapshot:release-a"
            assert not admission.scheduler_cursor_should_advance
            assert (
                backend.acquire_exclusive(
                    GateKey.package_generation(7), timeout=0
                )
                is None
            )
            assert (
                backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0)
                is None
            )
        package_exclusive = backend.acquire_exclusive(
            GateKey.package_generation(7), timeout=0
        )
        assert package_exclusive is not None
        package_exclusive.release()

    global_exclusive = backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0)
    assert global_exclusive is not None
    global_exclusive.release()


def test_default_package_zero_is_a_real_current_target_not_a_fallback() -> None:
    backend = _RecordingBackend()
    reader = _Reader([_state(current=0), _state(current=0)])

    with _controller(reader, backend).selection_scope() as selection:
        with selection.admit(11) as admission:
            assert admission.decision is RouteDecision.RUN
            assert admission.package_id == 0

    package_gate_events = [event for event in backend.events if "package_generation" in event]
    assert package_gate_events == ["gate:package_generation:0"]


@pytest.mark.parametrize(
    ("apex_id", "package_id"),
    (
        (SIGNED_INT32_MIN, SIGNED_INT32_MIN),
        (-1, -1),
        (SIGNED_INT32_MAX, SIGNED_INT32_MAX),
    ),
)
def test_route_accepts_complete_signed_database_identities(
    apex_id: int,
    package_id: int,
) -> None:
    backend = _RecordingBackend()
    state = _state(apex_id=apex_id, current=package_id)
    reader = _Reader([state, state])

    with _controller(reader, backend).selection_scope() as selection:
        with selection.admit(apex_id) as admission:
            assert admission.decision is RouteDecision.RUN
            assert admission.package_id == package_id

    assert f"gate:package_generation:{package_id}" in backend.events


def test_route_accepts_negative_pending_package_but_not_default_zero() -> None:
    negative = _state(pending=SIGNED_INT32_MIN, waiting=True)
    zero = _state(pending=0, waiting=True)

    with _controller(_Reader([negative])).selection_scope() as selection:
        admission = selection.admit(negative.apex_id)
        assert admission.reason is RouteReason.APEX_WAITING

    with _controller(_Reader([zero])).selection_scope() as selection:
        admission = selection.admit(zero.apex_id)
        assert admission.reason is RouteReason.INVALID_STATE


@pytest.mark.parametrize(
    "apex_id",
    (True, SIGNED_INT32_MIN - 1, SIGNED_INT32_MAX + 1),
)
def test_route_rejects_non_database_apex_identity(apex_id: object) -> None:
    with _controller(_Reader([])).selection_scope() as selection:
        with pytest.raises(ValueError, match="apex_id"):
            selection.admit(apex_id)  # type: ignore[arg-type]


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


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        (_state(waiting=True), RouteReason.APEX_WAITING),
        (_state(waiting=True, pending=8), RouteReason.APEX_WAITING),
        (_state(status="updating"), RouteReason.PACKAGE_NOT_ACTIVE),
        (_state(revision=None), RouteReason.SNAPSHOT_UNAVAILABLE),
    ],
)
def test_reliably_unavailable_current_is_cancelled_without_package_gate(
    state: RouteState[str],
    reason: RouteReason,
) -> None:
    events: list[str] = []
    backend = _RecordingBackend(events)
    reader = _Reader([state], events)

    with _controller(reader, backend).selection_scope() as selection:
        admission = selection.admit(11)
        assert admission.decision is RouteDecision.CANCELLED
        assert admission.reason is reason
        assert admission.package_id == 7
        assert admission.scheduler_cursor_should_advance

    assert events == ["gate:global_execution:None", "read:11"]


def test_unknown_package_status_is_indeterminate_and_does_not_advance() -> None:
    backend = _RecordingBackend()
    reader = _Reader([_state(status="unexpected")])

    with _controller(reader, backend).selection_scope() as selection:
        admission = selection.admit(11)

    assert admission.decision is RouteDecision.INDETERMINATE
    assert admission.reason is RouteReason.INVALID_STATE
    assert not admission.scheduler_cursor_should_advance


def test_global_exclusive_is_maintenance_before_selection_and_never_advances() -> None:
    backend = InProcessGateBackend()
    exclusive = backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0)
    assert exclusive is not None
    reader = _Reader([_state()])

    with _controller(reader, backend).selection_scope() as selection:
        assert selection.decision is RouteDecision.MAINTENANCE
        assert selection.reason is RouteReason.GLOBAL_GATE_BUSY
        assert not selection.can_select
        assert not selection.scheduler_cursor_should_advance
        with pytest.raises(RuntimeError, match="global selection is unavailable"):
            selection.admit(11)

    assert reader.calls == 0
    exclusive.release()


def test_cancelled_route_keeps_global_shared_through_cursor_settlement_scope() -> None:
    backend = InProcessGateBackend()
    reader = _Reader([_state(waiting=True)])

    with _controller(reader, backend).selection_scope() as selection:
        admission = selection.admit(11)
        assert admission.scheduler_cursor_should_advance
        assert backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0) is None

    exclusive = backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0)
    assert exclusive is not None
    exclusive.release()


def test_global_gate_error_is_indeterminate_not_maintenance() -> None:
    reader = _Reader([_state()])

    with _controller(reader, _FailingBackend()).selection_scope() as selection:
        assert selection.decision is RouteDecision.INDETERMINATE
        assert selection.reason is RouteReason.GLOBAL_GATE_FAILED
        assert not selection.can_select
        assert not selection.scheduler_cursor_should_advance

    assert reader.calls == 0


def test_execution_scope_holds_global_shared_until_exit() -> None:
    backend = InProcessGateBackend()

    with ExecutionGateController(
        backend,
        quarantine=ExecutionGateQuarantine(),
    ).execution_scope() as execution:
        assert execution.can_execute
        execution.assert_active()
        assert backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0) is None

    exclusive = backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0)
    assert exclusive is not None
    exclusive.release()


def test_execution_scope_reports_exclusive_conflict_as_maintenance() -> None:
    backend = InProcessGateBackend()
    exclusive = backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0)
    assert exclusive is not None
    executed = False

    with ExecutionGateController(
        backend,
        quarantine=ExecutionGateQuarantine(),
    ).execution_scope() as execution:
        if execution.can_execute:
            executed = True
        assert execution.decision is RouteDecision.MAINTENANCE
        assert execution.reason is RouteReason.GLOBAL_GATE_BUSY
        with pytest.raises(RuntimeError, match="not active"):
            execution.assert_active()

    assert executed is False
    exclusive.release()


def test_execution_scope_reports_backend_failure_as_indeterminate() -> None:
    with ExecutionGateController(
        _FailingBackend(),
        quarantine=ExecutionGateQuarantine(),
    ).execution_scope() as execution:
        assert execution.can_execute is False
        assert execution.decision is RouteDecision.INDETERMINATE
        assert execution.reason is RouteReason.GLOBAL_GATE_FAILED
        with pytest.raises(RuntimeError, match="not active"):
            execution.assert_active()


def test_quarantine_is_monotonic_when_lease_proof_fails() -> None:
    backend = _FaultBackend()
    lease = backend.try_acquire_shared(GLOBAL_EXECUTION_GATE)
    assert lease is not None
    backend.fail_assert.add(GLOBAL_EXECUTION_GATE)
    quarantine = ExecutionGateQuarantine()

    quarantine.hold(lease)

    snapshot = quarantine.snapshot()
    assert snapshot.poisoned
    assert snapshot.cause_type is None
    assert snapshot.retained_leases == 1
    assert snapshot.unverified_leases == 1


def test_global_release_failure_poison_blocks_every_new_scope() -> None:
    backend = _FaultBackend()
    backend.fail_release.add(GLOBAL_EXECUTION_GATE)
    quarantine = ExecutionGateQuarantine()
    controller = ExecutionGateController(backend, quarantine=quarantine)
    scope = controller.execution_scope()
    scope.__enter__()

    with pytest.raises(GateBackendError, match="release failure"):
        scope.close()

    snapshot = quarantine.snapshot()
    assert snapshot.poisoned
    assert snapshot.cause_type == "GateBackendError"
    assert snapshot.retained_leases == 1
    acquisitions = backend.shared_acquisitions
    with controller.execution_scope() as blocked:
        assert blocked.decision is RouteDecision.MAINTENANCE
        assert blocked.reason is RouteReason.EXECUTION_QUARANTINED
    assert backend.shared_acquisitions == acquisitions


def test_package_release_failure_quarantines_package_and_global() -> None:
    backend = _FaultBackend()
    package_key = GateKey.package_generation(7)
    backend.fail_release.add(package_key)
    quarantine = ExecutionGateQuarantine()
    controller = _controller(
        _Reader([_state(), _state()]),
        backend,
        quarantine,
    )
    selection = controller.selection_scope()
    selection.__enter__()
    assert selection.admit(11).should_run

    with pytest.raises(BaseExceptionGroup) as failure:
        selection.close()

    assert any(
        isinstance(item, GateBackendError) for item in failure.value.exceptions
    )
    snapshot = quarantine.snapshot()
    assert snapshot.poisoned
    assert snapshot.cause_type == "GateBackendError"
    assert snapshot.retained_leases == 2
    assert backend.release_attempts == [package_key]
    assert backend.acquire_exclusive(package_key, timeout=0) is None
    assert backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0) is None

    with controller.selection_scope() as blocked:
        assert blocked.decision is RouteDecision.MAINTENANCE
        assert blocked.reason is RouteReason.EXECUTION_QUARANTINED


@pytest.mark.parametrize(
    "second",
    (
        _state(waiting=True),
        _state(current=8),
        _state(pending=8),
    ),
)
def test_pre_admission_package_release_failure_also_quarantines_global(
    second: RouteState[str],
) -> None:
    backend = _FaultBackend()
    backend.fail_release.add(GateKey.package_generation(7))
    quarantine = ExecutionGateQuarantine()
    selection = _controller(
        _Reader([_state(), second]),
        backend,
        quarantine,
    ).selection_scope()
    selection.__enter__()

    with pytest.raises(GateBackendError, match="release failure"):
        selection.admit(11)

    assert quarantine.poisoned
    assert quarantine.held_count == 2
    assert backend.release_attempts == [GateKey.package_generation(7)]
    assert selection.can_select is False
    selection.close()
    assert backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0) is None


def test_borrowed_gate_proof_failure_is_indeterminate_and_quarantined() -> None:
    backend = _FaultBackend()
    quarantine = ExecutionGateQuarantine()
    outer = ExecutionGateController(
        backend,
        quarantine=quarantine,
    ).execution_scope()
    outer.__enter__()
    backend.fail_assert.add(GLOBAL_EXECUTION_GATE)
    selection = _controller(
        _Reader([]),
        backend,
        quarantine,
    ).selection_scope(global_scope=outer)

    with selection:
        assert selection.can_select is False
        assert selection.decision is RouteDecision.INDETERMINATE
        assert selection.reason is RouteReason.GLOBAL_GATE_FAILED

    assert quarantine.poisoned
    assert quarantine.unverified_count == 1
    assert quarantine.held_count == 1
    outer.close()


def test_package_gate_conflict_rereads_and_cancels_only_reliable_unavailability() -> None:
    backend = InProcessGateBackend()
    exclusive = backend.acquire_exclusive(
        GateKey.package_generation(7), timeout=0
    )
    assert exclusive is not None
    reader = _Reader([_state(), _state(waiting=True, status="updating")])

    with _controller(reader, backend).selection_scope() as selection:
        admission = selection.admit(11)
        assert admission.decision is RouteDecision.CANCELLED
        assert admission.reason is RouteReason.APEX_WAITING
        assert admission.scheduler_cursor_should_advance

    assert reader.calls == 2
    exclusive.release()


def test_unexplained_package_gate_conflict_is_indeterminate() -> None:
    backend = InProcessGateBackend()
    exclusive = backend.acquire_exclusive(
        GateKey.package_generation(7), timeout=0
    )
    assert exclusive is not None
    reader = _Reader([_state(), _state()])

    with _controller(reader, backend).selection_scope() as selection:
        admission = selection.admit(11)
        assert admission.decision is RouteDecision.INDETERMINATE
        assert admission.reason is RouteReason.PACKAGE_GATE_BUSY
        assert not admission.scheduler_cursor_should_advance

    exclusive.release()


def test_second_read_failure_is_indeterminate_and_releases_package_gate() -> None:
    backend = InProcessGateBackend()
    reader = _Reader([_state(), ConnectionError("database unavailable")])

    with _controller(reader, backend).selection_scope() as selection:
        admission = selection.admit(11)
        assert admission.decision is RouteDecision.INDETERMINATE
        assert admission.reason is RouteReason.STATE_READ_FAILED
        assert not admission.scheduler_cursor_should_advance
        package_exclusive = backend.acquire_exclusive(
            GateKey.package_generation(7), timeout=0
        )
        assert package_exclusive is not None
        package_exclusive.release()


def test_status_change_after_package_gate_is_cancelled() -> None:
    backend = InProcessGateBackend()
    reader = _Reader([_state(), _state(status="updating")])

    with _controller(reader, backend).selection_scope() as selection:
        admission = selection.admit(11)
        assert admission.decision is RouteDecision.CANCELLED
        assert admission.reason is RouteReason.PACKAGE_NOT_ACTIVE
        assert admission.scheduler_cursor_should_advance
        package_exclusive = backend.acquire_exclusive(
            GateKey.package_generation(7), timeout=0
        )
        assert package_exclusive is not None
        package_exclusive.release()


@pytest.mark.parametrize(
    ("states", "reason"),
    [
        ([_state(current=7), _state(current=8)], RouteReason.CURRENT_CHANGED),
        (
            [_state(revision="release-a"), _state(revision="release-b")],
            RouteReason.SNAPSHOT_CHANGED,
        ),
    ],
)
def test_active_route_race_is_indeterminate_without_fallback(
    states: list[RouteState[str]],
    reason: RouteReason,
) -> None:
    backend = _RecordingBackend()
    reader = _Reader(states)

    with _controller(reader, backend).selection_scope() as selection:
        admission = selection.admit(11)
        assert admission.decision is RouteDecision.INDETERMINATE
        assert admission.reason is reason
        assert not admission.scheduler_cursor_should_advance

    package_gate_events = [event for event in backend.events if "package_generation" in event]
    assert package_gate_events == ["gate:package_generation:7"]


def test_malformed_or_unreadable_state_is_indeterminate() -> None:
    malformed = RouteState(
        apex_id=11,
        current_package_id=True,
        pending_package_id=None,
        waiting=False,
        package_status="active",
        runtime_revision="release-a",
        runtime_snapshot="snapshot",
    )

    for first in (
        malformed,
        _state(pending=8),
        ConnectionError("database unavailable"),
    ):
        reader = _Reader([first])
        with _controller(reader).selection_scope() as selection:
            admission = selection.admit(11)
            assert admission.decision is RouteDecision.INDETERMINATE
            assert not admission.should_run
            assert not admission.scheduler_cursor_should_advance


def test_selection_scope_releases_unclosed_package_admissions_before_global() -> None:
    backend = InProcessGateBackend()
    reader = _Reader([_state(), _state()])

    with _controller(reader, backend).selection_scope() as selection:
        admission = selection.admit(11)
        assert admission.should_run

    assert admission.released
    package_exclusive = backend.acquire_exclusive(
        GateKey.package_generation(7), timeout=0
    )
    global_exclusive = backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0)
    assert package_exclusive is not None
    assert global_exclusive is not None
    package_exclusive.release()
    global_exclusive.release()


def test_selection_scope_releases_package_before_global() -> None:
    events: list[str] = []

    class Lease:
        def __init__(self, delegate, label: str) -> None:
            self.delegate = delegate
            self.label = label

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

        def assert_held(self):
            self.delegate.assert_held()

        def release(self):
            if not self.delegate.released:
                events.append(f"release:{self.label}")
            self.delegate.release()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            self.release()

    class Backend(InProcessGateBackend):
        def try_acquire_shared(self, key):
            lease = super().try_acquire_shared(key)
            if lease is None:
                return None
            label = "global" if key == GLOBAL_EXECUTION_GATE else "package"
            return Lease(lease, label)

    backend = Backend()
    reader = _Reader([_state(), _state()])

    with _controller(reader, backend).selection_scope() as selection:
        assert selection.admit(11).should_run

    assert events == ["release:package", "release:global"]


def test_admission_execution_frame_pins_selection_until_work_finishes() -> None:
    backend = InProcessGateBackend()
    selection = _controller(
        _Reader([_state(), _state()]),
        backend,
    ).selection_scope()
    selection.__enter__()
    admission = selection.admit(11)
    executing = Event()
    finish = Event()
    closed = Event()
    failures: list[BaseException] = []

    def execute() -> None:
        try:
            with admission.execution_frame():
                executing.set()
                if not finish.wait(1):
                    raise TimeoutError("test execution frame did not finish")
        except BaseException as exc:
            failures.append(exc)

    def close_selection() -> None:
        try:
            selection.close()
        except BaseException as exc:
            failures.append(exc)
        finally:
            closed.set()

    execution_thread = Thread(target=execute)
    execution_thread.start()
    assert executing.wait(1)
    close_thread = Thread(target=close_selection)
    close_thread.start()

    assert not closed.wait(0.05)
    assert (
        backend.acquire_exclusive(GateKey.package_generation(7), timeout=0)
        is None
    )
    assert backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0) is None

    finish.set()
    execution_thread.join(timeout=1)
    close_thread.join(timeout=1)
    assert closed.is_set()
    assert failures == []


def test_helper_rechecks_lease_without_deadlocking_an_open_execution_frame() -> None:
    backend = InProcessGateBackend()
    selection = _controller(
        _Reader([_state(), _state()]),
        backend,
    ).selection_scope()
    selection.__enter__()
    admission = selection.admit(11)
    close_started = Event()
    closed = Event()
    helper_finished = Event()
    failures: list[BaseException] = []

    def close_selection() -> None:
        close_started.set()
        try:
            selection.close()
        except BaseException as failure:
            failures.append(failure)
        finally:
            closed.set()

    def helper() -> None:
        try:
            admission.assert_active()
        except BaseException as failure:
            failures.append(failure)
        finally:
            helper_finished.set()

    with admission.execution_frame():
        close_thread = Thread(target=close_selection)
        close_thread.start()
        assert close_started.wait(1)
        with selection._condition:
            assert selection._condition.wait_for(
                lambda: selection._closing,
                timeout=1,
            )
        assert not closed.is_set()

        helper_thread = Thread(target=helper)
        helper_thread.start()
        assert helper_finished.wait(1)
        assert not closed.is_set()

    close_thread.join(timeout=1)
    helper_thread.join(timeout=1)
    assert closed.is_set()
    assert failures == []


def test_quarantine_transfers_leases_without_waiting_for_execution_frame() -> None:
    backend = InProcessGateBackend()
    quarantine = ExecutionGateQuarantine()
    selection = _controller(
        _Reader([_state(), _state()]),
        backend,
        quarantine,
    ).selection_scope()
    selection.__enter__()
    admission = selection.admit(11)
    quarantined = Event()
    failures: list[BaseException] = []

    def quarantine_admission() -> None:
        try:
            admission.quarantine(RuntimeError("uncertain helper cleanup"))
        except BaseException as failure:
            failures.append(failure)
        finally:
            quarantined.set()

    with admission.execution_frame():
        thread = Thread(target=quarantine_admission)
        thread.start()
        assert quarantined.wait(1)
        assert admission.quarantined
        assert quarantine.held_count == 2
        assert (
            backend.acquire_exclusive(
                GateKey.package_generation(7), timeout=0
            )
            is None
        )
        assert backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0) is None

    thread.join(timeout=1)
    assert failures == []
    selection.close()


def test_quarantine_transfer_failure_retains_lease_for_retry() -> None:
    backend = InProcessGateBackend()
    quarantine = ExecutionGateQuarantine()
    selection = _controller(
        _Reader([_state(), _state()]),
        backend,
        quarantine,
    ).selection_scope()
    selection.__enter__()
    admission = selection.admit(11)
    transfer = admission._quarantine_leases
    assert transfer is not None
    calls = 0

    def flaky_transfer(lease, cause) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("injected quarantine transfer failure")
        transfer(lease, cause)

    admission._quarantine_leases = flaky_transfer

    with pytest.raises(RuntimeError, match="transfer failure"):
        admission.quarantine()

    assert admission.quarantined is False
    assert admission.released is False
    assert backend.acquire_exclusive(GateKey.package_generation(7), timeout=0) is None

    admission.quarantine()

    assert calls == 2
    assert admission.quarantined is True
    assert quarantine.held_count == 2
    selection.close()


def test_quarantine_can_poison_global_while_package_release_is_blocked() -> None:
    release_entered = Event()
    allow_release = Event()

    class Lease:
        def __init__(self, delegate) -> None:
            self.delegate = delegate

        def __getattr__(self, name):
            return getattr(self.delegate, name)

        def assert_held(self) -> None:
            self.delegate.assert_held()

        def release(self) -> None:
            if self.delegate.key == GateKey.package_generation(7):
                release_entered.set()
                assert allow_release.wait(1)
            self.delegate.release()

    class Backend(InProcessGateBackend):
        def try_acquire_shared(self, key):
            lease = super().try_acquire_shared(key)
            return None if lease is None else Lease(lease)

    backend = Backend()
    quarantine = ExecutionGateQuarantine()
    selection = _controller(
        _Reader([_state(), _state()]),
        backend,
        quarantine,
    ).selection_scope()
    selection.__enter__()
    admission = selection.admit(11)
    failures: list[BaseException] = []

    def release() -> None:
        try:
            admission.release()
        except BaseException as failure:
            failures.append(failure)

    thread = Thread(target=release)
    thread.start()
    assert release_entered.wait(1)

    admission.quarantine(RuntimeError("cleanup became uncertain"))

    assert admission.quarantined is True
    assert quarantine.held_count == 1
    assert backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0) is None

    allow_release.set()
    thread.join(timeout=1)
    assert thread.is_alive() is False
    assert failures == []
    package_exclusive = backend.acquire_exclusive(
        GateKey.package_generation(7), timeout=0
    )
    assert package_exclusive is not None
    package_exclusive.release()
    selection.close()


def test_close_waits_for_inflight_admission_and_releases_its_package_lease() -> None:
    second_read_started = Event()
    finish_read = Event()

    class Reader:
        calls = 0

        def read(self, _apex_id: int) -> RouteState[str]:
            self.calls += 1
            if self.calls == 2:
                second_read_started.set()
                assert finish_read.wait(1)
            return _state()

    backend = InProcessGateBackend()
    selection = _controller(Reader(), backend).selection_scope()
    selection.__enter__()
    admissions: list[object] = []

    def admit() -> None:
        admissions.append(selection.admit(11))

    admit_thread = Thread(target=admit)
    admit_thread.start()
    assert second_read_started.wait(1)
    close_thread = Thread(target=selection.close)
    close_thread.start()
    with selection._condition:
        assert selection._condition.wait_for(
            lambda: selection._closing,
            timeout=1,
        )
    assert close_thread.is_alive()

    finish_read.set()
    admit_thread.join(timeout=1)
    close_thread.join(timeout=1)

    assert len(admissions) == 1
    admission = admissions[0]
    assert getattr(admission, "released") is True
    package_exclusive = backend.acquire_exclusive(
        GateKey.package_generation(7), timeout=0
    )
    assert package_exclusive is not None
    package_exclusive.release()
    global_exclusive = backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0)
    assert global_exclusive is not None
    global_exclusive.release()


def test_borrowed_selection_pins_outer_global_scope_until_close() -> None:
    backend = InProcessGateBackend()
    quarantine = ExecutionGateQuarantine()
    outer = ExecutionGateController(
        backend,
        quarantine=quarantine,
    ).execution_scope()
    outer.__enter__()
    selection = _controller(
        _Reader([_state(), _state()]),
        backend,
        quarantine,
    ).selection_scope(global_scope=outer)
    selection.__enter__()
    admission = selection.admit(11)
    executing = Event()
    finish = Event()
    outer_closed = Event()

    def execute() -> None:
        with admission.execution_frame():
            executing.set()
            assert finish.wait(1)

    def close_outer() -> None:
        outer.close()
        outer_closed.set()

    execution_thread = Thread(target=execute)
    execution_thread.start()
    assert executing.wait(1)
    close_thread = Thread(target=close_outer)
    close_thread.start()

    assert not outer_closed.wait(0.05)
    with outer._condition:
        assert outer._condition.wait_for(lambda: outer._closed, timeout=1)
    admission.assert_active()
    assert backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0) is None

    finish.set()
    execution_thread.join(timeout=1)
    selection.close()
    close_thread.join(timeout=1)
    assert outer_closed.is_set()

    global_exclusive = backend.acquire_exclusive(GLOBAL_EXECUTION_GATE, timeout=0)
    assert global_exclusive is not None
    global_exclusive.release()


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
