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
def test_wall_stage_guard_enters_draft_lane_at_exact_twenty_percent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    broker, package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        wall_time_limit_seconds=100.0,
        stage_clock=lambda: now[0],
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        now[0] = 19.999
        assert (
            _payload(forward_request_from_env(_request("read_notes", {}, 1)))["status"]
            == "ok"
        )
        dispatched_scopes = list(database_scopes)

        now[0] = 20.0
        blocked = _payload(forward_request_from_env(_request("read_notes", {}, 2)))
        assert blocked["error"] == budget_module._STAGE_BUDGET_ERROR
        assert blocked["stage"] == "draft_required"
        assert database_scopes == dispatched_scopes
        assert list(package.iterdir()) == []
        usage = broker.usage_snapshot()
        assert usage["accepted_tool_calls"] == 2
        assert usage["completed_tool_calls"] == 2
        assert usage["failed_tool_calls"] == 1
        assert usage["rejected_tool_calls"] == 0


def test_wall_stage_guard_closes_broad_discovery_at_exact_thirty_five_percent(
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
        now[0] = 34.999
        assert (
            _payload(forward_request_from_env(_request("read_notes", {}, 1)))["status"]
            == "ok"
        )
        dispatched_scopes = list(database_scopes)

        now[0] = 35.0
        blocked = _payload(forward_request_from_env(_request("read_notes", {}, 2)))
        assert blocked["error"] == budget_module._STAGE_BUDGET_ERROR
        assert blocked["stage"] == "broad_discovery_closed"
        assert "not authoring_stage_notice" in blocked["message"]
        assert "does not limit candidate mutations" in blocked["message"]
        assert database_scopes == dispatched_scopes

        closure = _payload(
            forward_request_from_env(
                _request("read_generation_guide", {"topic": "package"}, 3)
            )
        )
        assert closure["status"] == "ok"
        assert database_scopes == [*dispatched_scopes, "open", "close"]
        usage = broker.usage_snapshot()
        assert usage["accepted_tool_calls"] == 3
        assert usage["completed_tool_calls"] == 3
        assert usage["failed_tool_calls"] == 1


def test_exploration_cadence_requires_successful_draft_progress(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, database_scopes = _stage_test_broker(tmp_path, monkeypatch)
    real_dispatch = broker._dispatch

    def dispatch_with_empty_codec(
        request: object,
        *,
        live_response_cache: dict[str, object],
    ) -> dict[str, object] | None:
        params = request.get("params") if isinstance(request, dict) else None
        if isinstance(params, dict) and params.get("name") == "induce_page_codec":
            return {
                "jsonrpc": "2.0",
                "id": request.get("id"),
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps({"status": "ok"}),
                        }
                    ]
                },
            }
        return real_dispatch(
            request,
            live_response_cache=live_response_cache,
        )

    monkeypatch.setattr(broker, "_dispatch", dispatch_with_empty_codec)

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        skeleton = _payload(
            forward_request_from_env(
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
                    1,
                )
            )
        )
        assert skeleton["status"] == "ok"
        for request_id in range(2, 12):
            assert (
                _payload(
                    forward_request_from_env(_request("read_notes", {}, request_id))
                )["status"]
                == "ok"
            )

        blocked = _payload(forward_request_from_env(_request("read_notes", {}, 12)))
        assert blocked["stage"] == "progress_required"
        dispatched_before_progress = list(database_scopes)

        no_op_write = _payload(
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "content": (
                                    "def route(ctx, url):\n" "    return object()\n"
                                ),
                                "expected_sha256": sha256(
                                    (
                                        "def route(ctx, url):\n" "    return object()\n"
                                    ).encode()
                                ).hexdigest(),
                            }
                        ]
                    },
                    13,
                )
            )
        )
        assert no_op_write["status"] == "ok"
        assert (
            _payload(forward_request_from_env(_request("read_notes", {}, 14)))["stage"]
            == "progress_required"
        )

        empty_codec = _payload(
            forward_request_from_env(_request("induce_page_codec", {}, 15))
        )
        assert empty_codec["status"] == "ok"
        assert (
            _payload(forward_request_from_env(_request("read_notes", {}, 16)))["stage"]
            == "progress_required"
        )

        progressed = _payload(
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {
                        "files": [
                            {
                                "path": "engine.py",
                                "content": "VALUE = 1\n",
                            }
                        ]
                    },
                    17,
                )
            )
        )
        assert progressed["status"] == "ok"
        assert (package / "engine.py").read_text(encoding="utf-8") == "VALUE = 1\n"
        assert (
            _payload(forward_request_from_env(_request("read_notes", {}, 18)))["status"]
            == "ok"
        )
        assert len(database_scopes) == len(dispatched_before_progress) + 6


def test_exploration_cadence_counts_a_hidden_failure_as_tenth_non_draft_call(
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
        for request_id in range(1, 10):
            assert (
                _payload(
                    forward_request_from_env(_request("read_notes", {}, request_id))
                )["status"]
                == "ok"
            )
        hidden = _payload(
            forward_request_from_env(_request("removed_hidden_tool", {}, 10))
        )
        assert hidden["error"] == "tool_not_allowed_in_fresh_authoring"
        blocked = _payload(forward_request_from_env(_request("read_notes", {}, 11)))

    assert blocked["stage"] == "progress_required"
    assert database_scopes.count("open") == 9
    assert broker.usage_snapshot()["failed_tool_calls"] == 2
    assert [
        event["reason_code"] for event in broker.audit_snapshot()["events"][-2:]
    ] == ["tool_not_allowed", "authoring_stage_progress_required"]


def test_fifty_percent_lane_locks_immediately_after_validation_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    broker, package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        wall_time_limit_seconds=100.0,
        stage_clock=lambda: now[0],
    )
    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        now[0] = 49.999
        assert (
            _payload(
                forward_request_from_env(
                    _request("read_generation_guide", {"topic": "package"}, 1)
                )
            )["status"]
            == "ok"
        )
        dispatched_scopes = list(database_scopes)

        now[0] = 50.0
        blocked_closure = _payload(
            forward_request_from_env(
                _request("read_generation_guide", {"topic": "package"}, 2)
            )
        )
        assert blocked_closure["error"] == budget_module._STAGE_BUDGET_ERROR
        assert blocked_closure["stage"] == "finish_required"
        assert database_scopes == dispatched_scopes

        listed = _payload(forward_request_from_env(_request("list_draft_files", {}, 3)))
        assert [item["path"] for item in listed["items"]] == [
            "lifecycle.py",
            "router.py",
        ]
        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 4))
        )
        assert validated["status"] == "ok"
        assert validated["validation_scope"] == "static"

        router = next(item for item in listed["items"] if item["path"] == "router.py")
        dispatched_at_terminal = list(database_scopes)
        terminal_calls = (
            ("read_notes", {}),
            ("list_draft_files", {}),
            ("validate_candidate", {}),
            (
                "patch_draft_files",
                {
                    "files": [
                        {
                            "path": "router.py",
                            "expected_sha256": router["sha256"],
                            "replacements": [
                                {
                                    "old": "    return object()\n",
                                    "new": "    return {'status': 'ok'}\n",
                                }
                            ],
                        }
                    ]
                },
            ),
        )
        for request_id, (name, arguments) in enumerate(terminal_calls, start=5):
            blocked = _payload(
                forward_request_from_env(_request(name, arguments, request_id))
            )
            assert blocked["error"] == budget_module._STAGE_BUDGET_ERROR
            assert blocked["stage"] == "terminal_required"
            assert "passed static validation and is sealed" in blocked["message"]
            assert "made no candidate byte change" in blocked["message"]
            assert "Return action=finish" in blocked["message"]
            assert "never refuse merely" in blocked["message"]

        assert database_scopes == dispatched_at_terminal
        assert "{'status': 'ok'}" not in (package / "router.py").read_text(
            encoding="utf-8"
        )
        usage = broker.usage_snapshot()
        expected_calls = 4 + len(terminal_calls)
        expected_failures = 1 + len(terminal_calls)
        assert usage["accepted_tool_calls"] == expected_calls
        assert usage["completed_tool_calls"] == expected_calls
        assert usage["failed_tool_calls"] == expected_failures
        assert usage["rejected_tool_calls"] == 0

    closure_audit = broker.audit_snapshot()["closure"]
    assert closure_audit == {
        "profile": "aichiver-authoring-closure-audit-v2",
        "lifetime_state": "sealed",
        "state": "terminal_only",
        "events": [
            {
                "sequence": 4,
                "transition": "first_validation_succeeded",
                "candidate_digest": validated["digest"],
            }
        ],
    }


def test_wall_validation_lane_starts_at_seventy_and_ends_at_eighty_percent(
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
        now[0] = 69.999
        assert (
            _payload(forward_request_from_env(_request("list_draft_files", {}, 1)))[
                "status"
            ]
            == "ok"
        )

        now[0] = 70.0
        blocked = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 2))
        )
        assert blocked["stage"] == "validation_required"
        dispatched_before_validation = list(database_scopes)

        now[0] = 80.0
        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 3))
        )
        assert validated["status"] == "ok"
        assert len(database_scopes) == len(dispatched_before_validation) + 2

        terminal = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 4))
        )
        assert terminal["stage"] == "terminal_required"
