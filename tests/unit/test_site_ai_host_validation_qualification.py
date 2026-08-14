from __future__ import annotations

import os
from threading import Lock, Thread, current_thread

import pytest

from webarchiver.site_ai.db_broker import BackendEndProof, TransactionState
from webarchiver.site_ai.db_broker_transaction import BrokeredTransaction, BrokerPhase
from webarchiver.site_ai.host_validation_qualification import (
    ProductionQualificationController,
    ProductionQualificationUnavailable,
    QualificationPlanProbeEvidence,
)
from webarchiver.site_ai.helper_rpc import InvocationHelperBroker
from webarchiver.site_ai.invocation_supervisor import (
    InvocationSettlementProof,
    LinuxInvocation,
)


_DIGEST = "a" * 64
_URLS = (
    "https://example.test/one",
    "https://example.test/two",
    "https://example.test/three",
)
_IDENTITIES = (
    (11, "refresh-one", 3600),
    (12, "refresh-two", 3600),
    (13, "refresh-three", 3600),
)


def _controller() -> ProductionQualificationController:
    return ProductionQualificationController(
        expected_candidate_digest=_DIGEST,
        expected_apex_domain_id=7,
        expected_entry_urls=_URLS,
        plan_scheduler=lambda _checkpoint, identities: identities[:3],
        evidence_observer=lambda _transaction, _invocation, _evidence: None,
        slice_wall_seconds=15.0,
    )


@pytest.mark.parametrize(
    "urls",
    (_URLS[:2], (*_URLS[:2], _URLS[1])),
)
def test_private_controller_rejects_non_exact_target_shape(
    urls: tuple[str, ...],
) -> None:
    with pytest.raises(ValueError, match="controller is invalid"):
        ProductionQualificationController(
            expected_candidate_digest=_DIGEST,
            expected_apex_domain_id=7,
            expected_entry_urls=urls,
            plan_scheduler=lambda _checkpoint, identities: identities,
            evidence_observer=lambda _transaction, _invocation, _evidence: None,
            slice_wall_seconds=15.0,
        )


def test_private_controller_binds_digest_apex_targets_and_neutral_checkpoints() -> (
    None
):
    controller = _controller()
    controller.bind(
        candidate_digest=_DIGEST,
        apex_domain_id=7,
        required_target_urls=_URLS,
    )

    assert controller.schedule_plan_routes("before_trial", _IDENTITIES) == (
        _IDENTITIES
    )
    assert controller.schedule_plan_routes("after_trial", _IDENTITIES) == _IDENTITIES
    with pytest.raises(ProductionQualificationUnavailable):
        controller.schedule_plan_routes("after_trial", _IDENTITIES)
    with pytest.raises(ProductionQualificationUnavailable):
        controller.claim_proof()

    controller.abort()


def test_private_controller_rejects_repeated_plan_or_entrypoint_schedule() -> None:
    for scheduled in (
        (_IDENTITIES[0],) * 3,
        (
            _IDENTITIES[0],
            (12, _IDENTITIES[0][1], 3600),
            _IDENTITIES[2],
        ),
    ):
        controller = ProductionQualificationController(
            expected_candidate_digest=_DIGEST,
            expected_apex_domain_id=7,
            expected_entry_urls=_URLS,
            plan_scheduler=lambda _checkpoint, _identities, value=scheduled: value,
            evidence_observer=lambda _transaction, _invocation, _evidence: None,
            slice_wall_seconds=15.0,
        )
        controller.bind(
            candidate_digest=_DIGEST,
            apex_domain_id=7,
            required_target_urls=_URLS,
        )
        identities = (*_IDENTITIES, scheduled[1])
        with pytest.raises(ProductionQualificationUnavailable):
            controller.schedule_plan_routes("before_trial", identities)
        controller.abort()
    with pytest.raises(ProductionQualificationUnavailable):
        controller.validation_returned()


def test_private_controller_fails_closed_on_binding_mismatch() -> None:
    controller = _controller()
    with pytest.raises(ProductionQualificationUnavailable):
        controller.bind(
            candidate_digest="b" * 64,
            apex_domain_id=7,
            required_target_urls=_URLS,
        )
    controller.abort()


def test_wrong_close_disarms_the_exact_active_helper_slice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller = _controller()
    controller.bind(
        candidate_digest=_DIGEST,
        apex_domain_id=7,
        required_target_urls=_URLS,
    )
    invocation = object.__new__(LinuxInvocation)
    invocation._host_command_deadline = 123.0
    invocation._helper = object.__new__(InvocationHelperBroker)
    controller._active = (invocation, "before_trial_1", _IDENTITIES[0])
    finished: list[str] = []
    monkeypatch.setattr(
        InvocationHelperBroker,
        "finish_host_command_slice",
        lambda _self, *, phase: finished.append(phase),
    )

    with pytest.raises(ProductionQualificationUnavailable):
        controller.close_plan_route(object(), phase="wrong")

    assert invocation._host_command_deadline is None
    assert controller._active is None
    assert controller._aborted
    assert finished == ["before_trial_1"]


def test_abort_rejects_a_different_owner_thread() -> None:
    controller = _controller()
    failures: list[BaseException] = []

    def abort() -> None:
        try:
            controller.abort()
        except BaseException as exc:
            failures.append(exc)

    thread = Thread(target=abort)
    thread.start()
    thread.join()

    assert len(failures) == 1
    assert type(failures[0]) is ProductionQualificationUnavailable
    assert not controller._aborted
    controller.abort()


def _install_claim_candidate(
    controller: ProductionQualificationController,
    *,
    state: TransactionState = TransactionState.ROLLED_BACK,
    phase: BrokerPhase = BrokerPhase.TERMINAL,
    backend_absent: bool = True,
    backend_pid: int = 123,
    backend_start: object = "backend-start",
    cgroup_empty: bool = True,
    child_reaped: bool = True,
) -> QualificationPlanProbeEvidence:
    transaction = object.__new__(BrokeredTransaction)
    transaction._state_lock = Lock()
    transaction._state = state
    transaction._phase = phase
    transaction._backend_end_proof = BackendEndProof(
        backend_pid=backend_pid,
        terminate_requested=False,
        backend_absent=backend_absent,
        backend_start=backend_start,
    )
    invocation = object.__new__(LinuxInvocation)
    invocation._settlement = InvocationSettlementProof(
        cgroup_empty=cgroup_empty,
        child_reaped=child_reaped,
        broker_id="broker",
        db_backend_pid=123,
        helper_broker_id="helper",
        helper_backend_id="backend",
    )
    evidence = object.__new__(QualificationPlanProbeEvidence)
    for name, value in (
        ("transaction", transaction),
        ("invocation", invocation),
        ("owner_pid", os.getpid()),
        ("owner_thread", current_thread()),
        ("candidate_digest", _DIGEST),
        ("apex_domain_id", 7),
        ("entry_urls", _URLS),
        ("db_backend_pid", 123),
        ("db_backend_start", "backend-start"),
    ):
        object.__setattr__(evidence, name, value)
    controller._evidence = evidence
    controller._observed = True
    return evidence


def test_private_proof_is_claimable_once_only_after_exact_rollback_cleanup() -> None:
    controller = _controller()
    controller.bind(
        candidate_digest=_DIGEST,
        apex_domain_id=7,
        required_target_urls=_URLS,
    )
    evidence = _install_claim_candidate(controller)

    controller.validation_returned()
    assert controller.claim_proof() is evidence
    with pytest.raises(ProductionQualificationUnavailable):
        controller.claim_proof()


@pytest.mark.parametrize(
    (
        "state",
        "phase",
        "backend_absent",
        "backend_pid",
        "backend_start",
        "cgroup_empty",
        "child_reaped",
    ),
    (
        (TransactionState.OPEN, BrokerPhase.TERMINAL, True, 123, "backend-start", True, True),
        (TransactionState.ROLLED_BACK, BrokerPhase.MAINTENANCE, True, 123, "backend-start", True, True),
        (TransactionState.ROLLED_BACK, BrokerPhase.TERMINAL, False, 123, "backend-start", True, True),
        (TransactionState.ROLLED_BACK, BrokerPhase.TERMINAL, True, 124, "backend-start", True, True),
        (TransactionState.ROLLED_BACK, BrokerPhase.TERMINAL, True, 123, "changed", True, True),
        (TransactionState.ROLLED_BACK, BrokerPhase.TERMINAL, True, 123, "backend-start", False, True),
        (TransactionState.ROLLED_BACK, BrokerPhase.TERMINAL, True, 123, "backend-start", True, False),
    ),
)
def test_private_proof_rejects_incomplete_rollback_or_process_cleanup(
    state: TransactionState,
    phase: BrokerPhase,
    backend_absent: bool,
    backend_pid: int,
    backend_start: object,
    cgroup_empty: bool,
    child_reaped: bool,
) -> None:
    controller = _controller()
    controller.bind(
        candidate_digest=_DIGEST,
        apex_domain_id=7,
        required_target_urls=_URLS,
    )
    _install_claim_candidate(
        controller,
        state=state,
        phase=phase,
        backend_absent=backend_absent,
        backend_pid=backend_pid,
        backend_start=backend_start,
        cgroup_empty=cgroup_empty,
        child_reaped=child_reaped,
    )

    with pytest.raises(ProductionQualificationUnavailable):
        controller.validation_returned()
    with pytest.raises(ProductionQualificationUnavailable):
        controller.claim_proof()
