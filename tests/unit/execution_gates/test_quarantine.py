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
    GateBackendError,
    GateKey,
    InProcessGateBackend,
)

from tests.unit.execution_gates.support import (
    _FaultBackend,
    _Reader,
    _controller,
    _state,
)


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
