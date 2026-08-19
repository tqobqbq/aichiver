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
def test_wall_terminal_boundary_blocks_whitespace_validate_and_projects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        wall_time_limit_seconds=100.0,
        stage_clock=lambda: now[0],
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        now[0] = 80.0
        terminal = _payload(
            forward_request_from_env(_request("validate_candidate ", {}, 1))
        )
        too_late = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 2))
        )

    assert terminal["stage"] == "terminal_required"
    assert too_late["stage"] == "terminal_required"
    assert database_scopes == []
    assert broker.audit_snapshot()["closure"]["state"] == "terminal_only"
    assert [event["reason_code"] for event in broker.audit_snapshot()["events"]] == [
        "authoring_stage_terminal_required",
        "authoring_stage_terminal_required",
    ]
    assert broker.audit_snapshot()["closure"]["events"] == []
    assert (
        project_sealed_authoring_audit(
            broker.audit_snapshot(),
            sealed_usage=broker.usage_snapshot(),
            expected_binding="stage-budget-test",
            expected_limit=160,
        )
        is not None
    )


def test_charged_stage_guard_requires_a_successful_fresh_mutation_after_20_calls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, database_scopes = _stage_test_broker(tmp_path, monkeypatch)

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 21):
            assert (
                _payload(
                    forward_request_from_env(_request("read_notes", {}, request_id))
                )["status"]
                == "ok"
            )

        blocked = _payload(forward_request_from_env(_request("read_notes", {}, 21)))
        assert blocked["error"] == budget_module._STAGE_BUDGET_ERROR
        assert blocked["stage"] == "draft_required"
        assert database_scopes.count("open") == 20
        blocked_contract_read = _payload(
            forward_request_from_env(
                _request(
                    "read_generation_guide",
                    {"topic": "package"},
                    22,
                )
            )
        )
        assert blocked_contract_read["stage"] == "draft_required"
        assert database_scopes.count("open") == 20

        invalid_mutation = _payload(
            forward_request_from_env(_request("write_draft_files", {"files": []}, 23))
        )
        assert invalid_mutation["error"] == "invalid_tool_arguments"
        assert database_scopes.count("open") == 21
        still_blocked = _payload(
            forward_request_from_env(_request("read_notes", {}, 24))
        )
        assert still_blocked["stage"] == "draft_required"
        assert database_scopes.count("open") == 21

        written = _payload(
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "content": "def route(ctx, url):\n    return object()\n",
                            }
                        ]
                    },
                    25,
                )
            )
        )
        assert written["status"] == "ok"
        assert (package / "router.py").is_file()
        missing_lifecycle = _payload(
            forward_request_from_env(_request("read_notes", {}, 26))
        )
        assert missing_lifecycle["stage"] == "draft_required"
        lifecycle = _payload(
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {
                        "files": [
                            {
                                "path": "lifecycle.py",
                                "content": (
                                    "def prepare(ctx):\n    return None\n"
                                    "def trial(ctx):\n    return None\n"
                                ),
                            }
                        ]
                    },
                    27,
                )
            )
        )
        assert lifecycle["status"] == "ok"
        assert (
            _payload(forward_request_from_env(_request("read_notes", {}, 28)))["status"]
            == "ok"
        )
        assert database_scopes.count("open") == 24
        usage = broker.usage_snapshot()
        assert usage["accepted_tool_calls"] == 28
        assert usage["failed_tool_calls"] == 5
        assert usage["rejected_tool_calls"] == 0

    assert broker.usage_snapshot()["state"] == "sealed"


def test_existing_draft_reaches_40_discovery_50_finish_and_70_validation_boundaries(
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
        for request_id in range(1, 36):
            assert (
                _payload(
                    forward_request_from_env(
                        _request("list_draft_files", {}, request_id)
                    )
                )["status"]
                == "ok"
            )
        for request_id in range(36, 41):
            assert (
                _payload(
                    forward_request_from_env(_request("read_notes", {}, request_id))
                )["status"]
                == "ok"
            )

        closure_due = _payload(forward_request_from_env(_request("read_notes", {}, 41)))
        assert closure_due["stage"] == "broad_discovery_closed"
        assert database_scopes.count("open") == 40

        guide = _payload(
            forward_request_from_env(
                _request(
                    "read_generation_guide",
                    {"topic": "package"},
                    42,
                )
            )
        )
        assert guide["status"] == "ok"
        for request_id in range(43, 51):
            assert (
                _payload(
                    forward_request_from_env(
                        _request("list_draft_files", {}, request_id)
                    )
                )["status"]
                == "ok"
            )
        finish_due = _payload(
            forward_request_from_env(
                _request(
                    "read_generation_guide",
                    {"topic": "package"},
                    51,
                )
            )
        )
        assert finish_due["stage"] == "finish_required"
        for request_id in range(52, 71):
            assert (
                _payload(
                    forward_request_from_env(
                        _request("list_draft_files", {}, request_id)
                    )
                )["status"]
                == "ok"
            )
        validation_due = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 71))
        )
        assert validation_due["stage"] == "validation_required"
        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 72))
        )
        assert validated["status"] == "ok"
        assert database_scopes.count("open") == 69
        usage = broker.usage_snapshot()
        assert usage["accepted_tool_calls"] == 72
        assert usage["failed_tool_calls"] == 3
        assert usage["rejected_tool_calls"] == 0


def test_count_terminal_boundary_blocks_whitespace_validate_and_projects(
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
        for request_id in range(71, 81):
            validation_due = _payload(
                forward_request_from_env(_request("list_draft_files", {}, request_id))
            )
            assert validation_due["stage"] == "validation_required"
        terminal = _payload(
            forward_request_from_env(_request("validate_candidate ", {}, 81))
        )
        too_late = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 82))
        )

    assert terminal["stage"] == "terminal_required"
    assert too_late["stage"] == "terminal_required"
    assert database_scopes.count("open") == 70
    assert broker.audit_snapshot()["closure"]["state"] == "terminal_only"
    assert [
        event["reason_code"] for event in broker.audit_snapshot()["events"][-2:]
    ] == [
        "authoring_stage_terminal_required",
        "authoring_stage_terminal_required",
    ]
    assert broker.audit_snapshot()["closure"]["events"] == []
    assert (
        project_sealed_authoring_audit(
            broker.audit_snapshot(),
            sealed_usage=broker.usage_snapshot(),
            expected_binding="stage-budget-test",
            expected_limit=160,
        )
        is not None
    )


def test_call_tool_stage_classification_tracks_invocation_not_description() -> None:
    invoked = broker_module._authoring_stage_tool(
        _request(
            "call_tool",
            {"name": "merge_page_codecs", "arguments": {}},
            1,
        )
    )
    described = broker_module._authoring_stage_tool(
        _request("describe_tool", {"name": "merge_page_codecs"}, 2)
    )
    direct_bypass = broker_module._authoring_stage_tool(
        _request(
            "call_tool",
            {"name": "write_draft_files", "arguments": {}},
            3,
        )
    )
    whitespace_merge = broker_module._authoring_stage_tool(
        _request(
            "call_tool",
            {"name": "merge_page_codecs ", "arguments": {}},
            4,
        )
    )

    assert (
        invoked.effective_name,
        invoked.draft,
        invoked.post_discovery,
        invoked.finish,
        invoked.mutation,
    ) == (
        "merge_page_codecs",
        True,
        True,
        False,
        True,
    )
    assert (
        described.draft,
        described.post_discovery,
        described.finish,
        described.mutation,
    ) == (
        True,
        True,
        False,
        False,
    )
    assert (
        direct_bypass.draft,
        direct_bypass.post_discovery,
        direct_bypass.finish,
        direct_bypass.mutation,
    ) == (False, False, False, False)
    assert (
        whitespace_merge.effective_name,
        whitespace_merge.draft,
        whitespace_merge.post_discovery,
        whitespace_merge.finish,
        whitespace_merge.mutation,
    ) == ("call_tool", False, False, False, False)

    finish_direct = broker_module._authoring_stage_tool(
        _request("validate_candidate", {}, 5)
    )
    codec_direct = broker_module._authoring_stage_tool(
        _request("induce_page_codec", {}, 6)
    )
    assert (
        finish_direct.draft,
        finish_direct.post_discovery,
        finish_direct.finish,
        finish_direct.mutation,
    ) == (True, True, True, False)
    assert (
        codec_direct.draft,
        codec_direct.post_discovery,
        codec_direct.finish,
        codec_direct.mutation,
    ) == (True, True, False, True)


def test_parallel_mixed_stage_batch_cannot_block_a_fresh_draft_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, database_scopes = _stage_test_broker(tmp_path, monkeypatch)

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 21):
            assert (
                _payload(
                    forward_request_from_env(_request("read_notes", {}, request_id))
                )["status"]
                == "ok"
            )
        requests = [
            *(_request("read_notes", {}, request_id) for request_id in range(21, 25)),
            _request(
                "write_draft_files",
                {
                    "files": [
                        {
                            "path": "router.py",
                            "content": "def route(ctx, url):\n    return object()\n",
                        },
                        {
                            "path": "lifecycle.py",
                            "content": (
                                "def prepare(ctx):\n    return None\n"
                                "def trial(ctx):\n    return None\n"
                            ),
                        },
                    ]
                },
                25,
            ),
            *(_request("read_notes", {}, request_id) for request_id in range(26, 29)),
        ]

        def invoke(request: dict[str, object]) -> dict[str, object]:
            return _payload(forward_request_from_env(request))

        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(invoke, requests))

        assert results[4]["status"] == "ok"
        assert (package / "router.py").is_file()
        assert (package / "lifecycle.py").is_file()
        blocked_count = sum(
            result.get("error") == budget_module._STAGE_BUDGET_ERROR
            for result in results
        )
        assert all(
            result.get("status") == "ok"
            or result.get("error") == budget_module._STAGE_BUDGET_ERROR
            for result in results
        )
        assert (
            _payload(forward_request_from_env(_request("read_notes", {}, 29)))["status"]
            == "ok"
        )
        assert database_scopes.count("open") == 29 - blocked_count
        usage = broker.usage_snapshot()
        assert usage["accepted_tool_calls"] == 29
        assert usage["failed_tool_calls"] == blocked_count
        assert usage["in_flight_tool_calls"] == 0

    sealed = broker.usage_snapshot()
    assert sealed["state"] == "sealed"
    assert sealed["accepted_tool_calls"] == sealed["completed_tool_calls"]
