from __future__ import annotations

from threading import Event, Thread

import pytest

from aichiver.execution_gates.admission import (
    ExecutionGateController,
    RouteDecision,
    RouteReason,
    RouteState,
)
from aichiver.execution_gates.gates import (
    GLOBAL_EXECUTION_GATE,
    ExecutionGateQuarantine,
    GateKey,
    InProcessGateBackend,
)

from tests.unit.execution_gates.support import (
    _FailingBackend,
    _Reader,
    _controller,
    _state,
)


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
