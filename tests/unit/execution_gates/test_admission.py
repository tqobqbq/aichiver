from __future__ import annotations

import pytest

from aichiver.execution_gates.admission import (
    RouteDecision,
    RouteReason,
    RouteState,
)
from aichiver.execution_gates.gates import (
    GLOBAL_EXECUTION_GATE,
    GateKey,
    InProcessGateBackend,
)
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN

from tests.unit.execution_gates.support import (
    _Reader,
    _RecordingBackend,
    _controller,
    _state,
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
