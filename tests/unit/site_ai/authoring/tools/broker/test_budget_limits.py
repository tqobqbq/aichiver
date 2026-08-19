from __future__ import annotations

from tests.unit.site_ai.authoring.tools.broker.support import (
    AUTHORING_STAGE_NOTICE_POLICY,
    AuthoringToolBroker,
    AuthoringToolBrokerError,
    Path,
    SimpleNamespace,
    ThreadPoolExecutor,
    VALIDATION_REVISION_CAPABILITY_PROFILE,
    _assert_terminal_next_action,
    _failed_stage_response,
    _payload,
    _request,
    _stage_test_broker,
    _successful_stage_response,
    bind_execution_scope,
    broker_module,
    budget_module,
    capabilities_module,
    contextmanager,
    forward_request_from_env,
    json,
    project_sealed_authoring_audit,
    pytest,
    sha256,
)
def test_whitespace_validate_at_count_validation_boundary_has_no_transition(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 71):
            assert (
                _payload(
                    forward_request_from_env(
                        _request("list_draft_files", {}, request_id)
                    )
                )["status"]
                == "ok"
            )
        whitespace = _payload(
            forward_request_from_env(_request("validate_candidate ", {}, 71))
        )
        assert broker.audit_snapshot()["closure"]["events"] == []
        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 72))
        )

    assert whitespace["stage"] == "validation_required"
    assert validated["status"] == "ok"
    _assert_terminal_next_action(validated)
    assert database_scopes.count("open") == 71
    audit = broker.audit_snapshot()
    assert audit["events"][70] == {
        "sequence": 71,
        "tool_name": "unknown",
        "operation": "generic",
        "failed": True,
        "reason_code": "authoring_stage_validation_required",
    }
    assert [event["sequence"] for event in audit["closure"]["events"]] == [72]
    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=broker.usage_snapshot(),
            expected_binding="stage-budget-test",
            expected_limit=160,
        )
        is not None
    )


def test_broker_charges_failures_and_rejects_before_dispatch_at_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = tmp_path / "candidate"
    reference = tmp_path / "reference"
    package.mkdir()
    reference.mkdir()
    scope = SimpleNamespace(can_execute=True, assert_active=lambda: None)
    database_scopes: list[str] = []

    @contextmanager
    def sessions():
        database_scopes.append("open")
        with bind_execution_scope(scope):
            yield SimpleNamespace()
        database_scopes.append("close")

    monkeypatch.setattr(broker_module, "build_artifact_storage", object)
    monkeypatch.setattr(broker_module, "ArchiveService", object)
    broker = AuthoringToolBroker(
        session_scope=sessions,
        apex_domain_id=7,
        apex_hostname="example.test",
        candidate_knowledge_scope_id="job-test",
        package_path=package,
        reference_root=reference,
        tool_call_limit=3,
        usage_binding="failure-budget",
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)

        invalid = forward_request_from_env(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": [],
            }
        )
        assert invalid is not None
        assert invalid["error"]["code"] == -32602

        unknown = _payload(forward_request_from_env(_request("not_a_real_tool", {}, 2)))
        assert unknown["status"] == "error"

        dispatch_calls = 0

        def fail_dispatch(
            _request_value: object,
            *,
            live_response_cache: dict[str, object],
        ) -> None:
            nonlocal dispatch_calls
            assert isinstance(live_response_cache, dict)
            dispatch_calls += 1
            raise RuntimeError("synthetic host dispatch failure")

        monkeypatch.setattr(broker, "_dispatch", fail_dispatch)
        with pytest.raises(AuthoringToolBrokerError, match="invalid response"):
            forward_request_from_env(_request("read_draft_files", {}, 3))

        rejected = _payload(
            forward_request_from_env(_request("read_draft_files", {}, 4))
        )
        assert rejected == {
            "status": "error",
            "error": "authoring_tool_budget_exhausted",
        }
        assert dispatch_calls == 1
        assert database_scopes == ["open", "close"]
        live = broker.usage_snapshot()
        expected_live = {
            "state": "active",
            "attempted_tool_calls": 4,
            "accepted_tool_calls": 3,
            "completed_tool_calls": 3,
            "failed_tool_calls": 3,
            "in_flight_tool_calls": 0,
            "rejected_tool_calls": 1,
            "response_delivery_failures": 0,
            "exhausted": True,
        }
        assert {name: live[name] for name in expected_live} == expected_live

    sealed = broker.usage_snapshot()
    assert sealed["state"] == "sealed"
    assert sealed["accepted_tool_calls"] == sealed["completed_tool_calls"] == 3


@pytest.mark.parametrize(
    "wall_time_limit",
    (True, 0, -1, "100", float("nan"), float("inf"), float("-inf")),
)
def test_stage_budget_rejects_invalid_wall_time_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    wall_time_limit: object,
) -> None:
    with pytest.raises(ValueError, match="wall_time_limit_seconds"):
        _stage_test_broker(
            tmp_path,
            monkeypatch,
            wall_time_limit_seconds=wall_time_limit,
        )


def test_stage_budget_rejects_non_callable_clock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(TypeError, match="stage_clock must be callable"):
        _stage_test_broker(
            tmp_path,
            monkeypatch,
            stage_clock=object(),
        )
