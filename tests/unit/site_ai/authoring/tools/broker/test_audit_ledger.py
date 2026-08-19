from __future__ import annotations

from tests.unit.site_ai.authoring.tools.broker.support import (
    AUTHORING_CLOSURE_AUDIT_PROFILE,
    AuthoringToolBroker,
    AuthoringToolBrokerError,
    Event,
    Path,
    ThreadPoolExecutor,
    VALIDATION_REVISION_CAPABILITY_PROFILE,
    _payload,
    _request,
    _stage_test_broker,
    audit_module,
    budget_module,
    forward_request_from_env,
    json,
    project_sealed_authoring_audit,
    pytest,
    sha256,
    tool_live_fetch,
)
def test_live_audit_snapshot_waits_for_atomic_closure_and_ledger_transition(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    completion_started = Event()
    release_completion = Event()
    snapshot_finished = Event()
    real_complete = audit_module._AuthoringToolUsageLedger.complete

    def pausing_complete(
        ledger: object,
        ticket: int,
        *,
        failed: bool,
        reason_code: str | None = None,
    ) -> None:
        if ticket == 1 and not completion_started.is_set():
            completion_started.set()
            assert release_completion.wait(2.0)
        real_complete(  # type: ignore[arg-type]
            ledger,
            ticket,
            failed=failed,
            reason_code=reason_code,
        )

    monkeypatch.setattr(
        audit_module._AuthoringToolUsageLedger,
        "complete",
        pausing_complete,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)

        def snapshot() -> dict[str, object]:
            try:
                return broker.audit_snapshot()
            finally:
                snapshot_finished.set()

        with ThreadPoolExecutor(max_workers=2) as executor:
            request_future = executor.submit(
                forward_request_from_env,
                _request("validate_candidate", {}, 1),
            )
            assert completion_started.wait(2.0)
            snapshot_future = executor.submit(snapshot)
            snapshot_was_atomic = not snapshot_finished.wait(0.05)
            release_completion.set()
            assert _payload(request_future.result(timeout=2.0))["status"] == "ok"
            audit = snapshot_future.result(timeout=2.0)

        assert snapshot_was_atomic
        assert [event["sequence"] for event in audit["events"]] == [1]
        assert [event["sequence"] for event in audit["closure"]["events"]] == [1]


def test_authoring_tool_usage_reservation_is_atomic_and_seals_strictly() -> None:
    ledger = audit_module._AuthoringToolUsageLedger(
        limit=11,
        usage_binding="parallel-ledger",
    )

    def reserve_and_complete(_index: int) -> bool:
        ticket = ledger.admit()
        if ticket is None:
            return False
        ledger.complete(ticket, failed=True)
        return True

    with ThreadPoolExecutor(max_workers=32) as executor:
        admitted = list(executor.map(reserve_and_complete, range(64)))

    active = ledger.snapshot()
    assert sum(admitted) == 11
    assert active["state"] == "active"
    assert active["attempted_tool_calls"] == 64
    assert active["accepted_tool_calls"] == 11
    assert active["completed_tool_calls"] == 11
    assert active["failed_tool_calls"] == 11
    assert active["in_flight_tool_calls"] == 0
    assert active["rejected_tool_calls"] == 53
    sealed = ledger.seal()
    assert sealed["state"] == "sealed"
    assert sealed["accepted_tool_calls"] == sealed["completed_tool_calls"]
    with pytest.raises(AuthoringToolBrokerError, match="already sealed"):
        ledger.admit()


def test_atomic_admission_cannot_seal_nonterminal_budget_suffix_at_projector() -> None:
    ledger = audit_module._AuthoringToolUsageLedger(
        limit=160,
        usage_binding="bounded-parallel-ledger",
    )

    def admit_and_complete(_index: int) -> str:
        try:
            ticket = ledger.admit()
        except audit_module._AuthoringToolAuditEventLimitExceeded:
            return "transport_closed"
        if ticket is None:
            return "budget_rejected"
        ledger.complete(
            ticket,
            failed=True,
            reason_code="authoring_stage_draft_required",
        )
        return "accepted"

    with ThreadPoolExecutor(max_workers=64) as executor:
        outcomes = list(executor.map(admit_and_complete, range(320)))

    assert outcomes.count("accepted") == 160
    assert outcomes.count("budget_rejected") == 96
    assert outcomes.count("transport_closed") == 64
    usage = ledger.seal()
    audit = ledger.audit_snapshot()
    audit["closure"] = {
        "profile": AUTHORING_CLOSURE_AUDIT_PROFILE,
        "lifetime_state": "sealed",
        "state": "open",
        "events": [],
    }
    assert usage["attempted_tool_calls"] == 256
    assert usage["accepted_tool_calls"] == 160
    assert usage["rejected_tool_calls"] == 96
    assert len(audit["events"]) == 256
    assert [event["sequence"] for event in audit["events"]] == list(range(1, 257))
    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding="bounded-parallel-ledger",
            expected_limit=160,
        )
        is None
    )


def test_authoring_tool_limit_256_completes_then_request_257_closes_gate() -> None:
    ledger = audit_module._AuthoringToolUsageLedger(
        limit=256,
        usage_binding="exact-projector-boundary",
    )
    for _index in range(256):
        ticket = ledger.admit()
        assert ticket is not None
        ledger.complete(
            ticket,
            failed=True,
            reason_code="authoring_stage_draft_required",
        )

    with pytest.raises(
        audit_module._AuthoringToolAuditEventLimitExceeded,
        match="audit event budget is exhausted",
    ):
        ledger.admit()

    sealed = ledger.seal()
    assert sealed["attempted_tool_calls"] == 256
    assert sealed["accepted_tool_calls"] == 256
    assert sealed["completed_tool_calls"] == 256
    assert sealed["rejected_tool_calls"] == 0
    assert sealed["in_flight_tool_calls"] == 0


def test_authoring_tool_usage_live_snapshot_reports_in_flight_call() -> None:
    ledger = audit_module._AuthoringToolUsageLedger(
        limit=2,
        usage_binding=None,
    )
    ticket = ledger.admit(tool_name="read_notes")
    assert ticket is not None
    assert ledger.snapshot()["in_flight_tool_calls"] == 1
    with pytest.raises(AuthoringToolBrokerError, match="calls in flight"):
        ledger.seal()
    ledger.complete(ticket, failed=False)
    assert ledger.seal()["state"] == "sealed"


def test_authoring_tool_usage_rejects_impossible_early_budget_rejection() -> None:
    ledger = audit_module._AuthoringToolUsageLedger(
        limit=2,
        usage_binding="impossible-rejection",
    )
    ledger._rejected = 1
    ledger._next_ticket = 2
    ledger._events[1] = audit_module._authoring_tool_audit_event(
        1,
        tool_name="unknown",
        reason_code="authoring_tool_budget_exhausted",
    )

    with pytest.raises(AuthoringToolBrokerError, match="ledger is invalid"):
        ledger.snapshot()


def test_broker_accepts_exact_projector_tool_event_limit(tmp_path: Path) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()

    broker = AuthoringToolBroker(
        session_scope=lambda: None,  # type: ignore[arg-type]
        apex_domain_id=7,
        apex_hostname="example.test",
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
        tool_call_limit=256,
    )

    assert broker._tool_call_limit == 256
    assert broker._stage_limit == budget_module._AUTHORING_STAGE_MAX_CALLS == 100


def test_time_only_ledger_samples_without_closing_tool_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "AICHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    ledger = audit_module._AuthoringToolUsageLedger(
        limit=1,
        usage_binding="time-only-ledger",
        time_only=True,
    )
    for _index in range(300):
        ticket = ledger.admit(tool_name="list_tools")
        assert ticket is not None
        ledger.complete(ticket, failed=False, reason_code="ok")
    usage = ledger.seal()
    audit = ledger.audit_snapshot()
    audit["closure"] = {
        "profile": AUTHORING_CLOSURE_AUDIT_PROFILE,
        "lifetime_state": "sealed",
        "state": "open",
        "events": [],
    }

    assert usage["attempted_tool_calls"] == 300
    assert usage["accepted_tool_calls"] == 300
    assert usage["limit"] is None
    assert usage["rejected_tool_calls"] == 0
    assert usage["exhausted"] is False
    assert len(audit["events"]) == 256
    assert [event["sequence"] for event in audit["events"][:2]] == [1, 2]
    assert [event["sequence"] for event in audit["events"][-2:]] == [299, 300]
    projection = project_sealed_authoring_audit(
        audit,
        sealed_usage=usage,
        expected_binding="time-only-ledger",
        expected_limit=1,
    )
    assert projection is not None
    assert projection["usage"]["accepted_tool_calls"] == 300
    assert projection["usage"]["limit"] is None
