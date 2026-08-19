from __future__ import annotations

from tests.unit.site_ai.authoring.tools.broker.support import (
    AuthoringToolBrokerError,
    Path,
    VALIDATION_REVISION_CAPABILITY_PROFILE,
    _assert_terminal_next_action,
    _payload,
    _request,
    _stage_test_broker,
    broker_module,
    forward_request_from_env,
    json,
    project_sealed_authoring_audit,
    pytest,
    replace,
    sha256,
    stage_gate_module,
)
def test_closure_gate_self_validation_replays_transition_and_digest_chain(
    tmp_path: Path,
) -> None:
    digest_0 = "a" * 64
    digest_1 = "b" * 64
    malformed_event_lists = [
        [
            {
                "sequence": 1,
                "transition": "repair_mutation_succeeded",
                "before_digest": digest_0,
                "after_digest": digest_1,
                "changed_file_count": 1,
            }
        ],
        [
            {
                "sequence": 1,
                "transition": "repairable_static_validation_failed",
            },
            {
                "sequence": 2,
                "transition": "repair_revalidation_succeeded",
                "candidate_digest": digest_1,
            },
        ],
        [
            {
                "sequence": 1,
                "transition": "repairable_static_validation_failed",
            },
            {
                "sequence": 2,
                "transition": "repair_mutation_succeeded",
                "before_digest": digest_0,
                "after_digest": digest_1,
                "changed_file_count": 1,
            },
            {
                "sequence": 3,
                "transition": "repair_mutation_no_delta",
                "before_digest": digest_1,
                "after_digest": digest_1,
                "changed_file_count": 0,
            },
        ],
        [
            {
                "sequence": 1,
                "transition": "repairable_static_validation_failed",
            },
            {
                "sequence": 2,
                "transition": "repair_mutation_succeeded",
                "before_digest": digest_0,
                "after_digest": digest_1,
                "changed_file_count": 1,
            },
            {
                "sequence": 3,
                "transition": "repair_revalidation_succeeded",
                "candidate_digest": digest_0,
            },
        ],
        [
            {
                "sequence": 1,
                "transition": "first_validation_succeeded",
                "candidate_digest": digest_0,
            },
            {
                "sequence": 2,
                "transition": "validation_failed_terminal",
            },
        ],
    ]

    for events in malformed_event_lists:
        gate = stage_gate_module._AuthoringClosureGate(
            package_path=tmp_path,
            validation_revision=False,
        )
        gate._events = events
        gate._state = "terminal_only"
        with pytest.raises(AuthoringToolBrokerError, match="audit is invalid"):
            gate.snapshot()


@pytest.mark.parametrize(
    "failure_site",
    ["before_dispatch", "dispatch", "record_result"],
)
def test_repair_host_exception_aborts_closure_and_completes_ticket_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_site: str,
) -> None:
    broker, package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    router = package / "router.py"
    invalid_source = "def route(ctx, url):\n    return (\n"
    router.write_text(invalid_source, encoding="utf-8")
    expected_sha256 = sha256(router.read_bytes()).hexdigest()
    failed_calls: list[str] = []

    if failure_site == "dispatch":
        real_dispatch = broker._dispatch

        def failing_dispatch(
            request: object,
            *,
            live_response_cache: dict[str, object],
        ) -> dict[str, object] | None:
            if stage_gate_module._direct_tool_call_name(request) == "patch_draft_files":
                failed_calls.append(failure_site)
                raise RuntimeError("synthetic host dispatch failure")
            return real_dispatch(
                request,
                live_response_cache=live_response_cache,
            )

        monkeypatch.setattr(broker, "_dispatch", failing_dispatch)
    elif failure_site == "before_dispatch":
        real_before_dispatch = stage_gate_module._AuthoringClosureGate.before_dispatch

        def failing_before_dispatch(
            gate: object,
            request: object,
        ) -> None:
            if stage_gate_module._direct_tool_call_name(request) == "patch_draft_files":
                failed_calls.append(failure_site)
                raise RuntimeError("synthetic closure baseline failure")
            real_before_dispatch(gate, request)  # type: ignore[arg-type]

        monkeypatch.setattr(
            stage_gate_module._AuthoringClosureGate,
            "before_dispatch",
            failing_before_dispatch,
        )
    else:
        real_record_result = stage_gate_module._AuthoringClosureGate.record_result

        def failing_record_result(
            gate: object,
            sequence: int,
            request: object,
            response: object,
        ) -> object:
            if stage_gate_module._direct_tool_call_name(request) == "patch_draft_files":
                failed_calls.append(failure_site)
                raise RuntimeError("synthetic closure result failure")
            return real_record_result(  # type: ignore[arg-type]
                gate,
                sequence,
                request,
                response,
            )

        monkeypatch.setattr(
            stage_gate_module._AuthoringClosureGate,
            "record_result",
            failing_record_result,
        )

    patch_request = _request(
        "patch_draft_files",
        {
            "files": [
                {
                    "path": "router.py",
                    "expected_sha256": expected_sha256,
                    "replacements": [
                        {
                            "old": "    return (\n",
                            "new": "    return None\n",
                        }
                    ],
                }
            ]
        },
        2,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        first_validation = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 1))
        )
        assert first_validation["error"] == "validation_failed"
        with pytest.raises(AuthoringToolBrokerError, match="invalid response"):
            forward_request_from_env(patch_request)

        dispatched_after_failure = list(database_scopes)
        blocked = _payload(
            forward_request_from_env(_request("patch_draft_files", {"files": []}, 3))
        )
        assert blocked["stage"] == "terminal_required"
        assert database_scopes == dispatched_after_failure
        live_usage = broker.usage_snapshot()
        assert live_usage["completed_tool_calls"] == 3
        assert live_usage["in_flight_tool_calls"] == 0

    assert failed_calls == [failure_site]
    audit = broker.audit_snapshot()
    assert audit["state"] == "sealed"
    assert audit["events"][1]["reason_code"] == "broker_dispatch_error"
    assert audit["events"][2]["reason_code"] == "authoring_stage_terminal_required"
    assert audit["closure"]["state"] == "terminal_only"
    assert audit["closure"]["events"] == [
        {
            "sequence": 1,
            "transition": "repairable_static_validation_failed",
        }
    ]
    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=broker.usage_snapshot(),
            expected_binding="stage-budget-test",
            expected_limit=160,
        )
        is not None
    )
    assert broker.usage_snapshot()["completed_tool_calls"] == 3

    with broker.serve():
        pass


@pytest.mark.parametrize(
    ("field_name", "limit"),
    [
        ("max_files", 1),
        ("max_file_bytes", 8),
        ("max_total_bytes", 8),
    ],
)
def test_closure_capture_limits_abort_without_path_or_in_flight_ticket(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    field_name: str,
    limit: int,
) -> None:
    broker, package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    private_path = "PRIVATE_CLOSURE_LIMIT_SENTINEL.py"
    (package / private_path).write_text("x = 'bounded'\n", encoding="utf-8")
    monkeypatch.setattr(
        stage_gate_module,
        "_AUTHORING_CLOSURE_CAPTURE_LIMITS",
        replace(
            stage_gate_module._AUTHORING_CLOSURE_CAPTURE_LIMITS,
            **{field_name: limit},
        ),
    )
    with pytest.raises(AuthoringToolBrokerError) as captured:
        stage_gate_module._capture_closure_tree(package)
    assert str(captured.value) == stage_gate_module._AUTHORING_CLOSURE_LIMIT_ERROR
    assert private_path not in str(captured.value)

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        with pytest.raises(AuthoringToolBrokerError, match="invalid response"):
            forward_request_from_env(_request("validate_candidate", {}, 1))
        usage = broker.usage_snapshot()
        assert usage["completed_tool_calls"] == 1
        assert usage["failed_tool_calls"] == 1
        assert usage["in_flight_tool_calls"] == 0
        audit = broker.audit_snapshot()
        assert audit["events"][0]["reason_code"] == "broker_dispatch_error"
        assert audit["closure"]["state"] == "terminal_only"
        assert private_path not in json.dumps(audit, sort_keys=True)
