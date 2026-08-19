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
def test_stage_notice_helper_preserves_payload_result_and_is_error() -> None:
    original_payload = {
        "status": "ok",
        "items": [{"kind": "kept", "value": None}],
    }
    response = {
        "jsonrpc": "2.0",
        "id": 7,
        "result": {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(original_payload),
                    "annotations": {"audience": ["assistant"]},
                }
            ],
            "isError": False,
            "structuredContent": {"preserved": True},
        },
    }

    noticed = budget_module._with_authoring_stage_notice(response)

    assert noticed is not response
    assert _payload(response) == original_payload
    assert isinstance(noticed, dict)
    noticed_result = noticed["result"]
    assert isinstance(noticed_result, dict)
    assert noticed_result["isError"] is False
    assert noticed_result["structuredContent"] == {"preserved": True}
    noticed_content = noticed_result["content"]
    assert isinstance(noticed_content, list)
    assert noticed_content[0]["annotations"] == {"audience": ["assistant"]}
    noticed_payload = _payload(noticed)
    assert next(iter(noticed_payload)) == "authoring_stage_notice"
    notice = noticed_payload.pop("authoring_stage_notice")
    assert noticed_payload == original_payload
    assert notice == budget_module._AUTHORING_STAGE_NOTICE
    assert notice == AUTHORING_STAGE_NOTICE_POLICY
    assert not any(character.isdigit() for character in notice)
    assert "example.test" not in notice
    assert "http" not in notice.casefold()


def test_progress_cadence_precedes_broad_discovery_closure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 31):
            assert (
                _payload(
                    forward_request_from_env(
                        _request("list_draft_files", {}, request_id)
                    )
                )["status"]
                == "ok"
            )
        for request_id in range(31, 41):
            assert (
                _payload(
                    forward_request_from_env(_request("read_notes", {}, request_id))
                )["status"]
                == "ok"
            )

        progress = _payload(forward_request_from_env(_request("read_notes", {}, 41)))
        assert progress["stage"] == "progress_required"
        assert "candidate draft mutation" in progress["message"]

        router = package / "router.py"
        source = router.read_bytes()
        mutated = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": sha256(source).hexdigest(),
                                "replacements": [
                                    {
                                        "old": "    return object()\n",
                                        "new": "    return {'status': 'ok'}\n",
                                    }
                                ],
                            }
                        ]
                    },
                    42,
                )
            )
        )
        assert mutated["status"] == "ok"

        broad = _payload(forward_request_from_env(_request("read_notes", {}, 43)))
        assert broad["stage"] == "broad_discovery_closed"
        guide = _payload(
            forward_request_from_env(
                _request("read_generation_guide", {"topic": "package"}, 44)
            )
        )
        assert guide["status"] == "ok"


def test_count_stage_notice_uses_capped_envelope_and_emits_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        tool_call_limit=160,
    )
    assert broker._tool_call_limit == 160
    assert broker._stage_limit == budget_module._AUTHORING_STAGE_MAX_CALLS == 100

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 61):
            payload = _payload(
                forward_request_from_env(_request("list_draft_files", {}, request_id))
            )
            assert "authoring_stage_notice" not in payload
        first_notice = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 61))
        )
        later_success = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 62))
        )

    assert first_notice["authoring_stage_notice"] == (
        budget_module._AUTHORING_STAGE_NOTICE
    )
    assert "authoring_stage_notice" not in later_success


def test_count_stage_leaves_notice_read_patch_validate_runway(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        tool_call_limit=160,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 61):
            assert (
                _payload(
                    forward_request_from_env(
                        _request("list_draft_files", {}, request_id)
                    )
                )["status"]
                == "ok"
            )

        noticed = _payload(
            forward_request_from_env(
                _request(
                    "read_draft_files",
                    {"files": [{"path": "router.py", "line": 1}]},
                    61,
                )
            )
        )
        assert noticed["authoring_stage_notice"] == (
            budget_module._AUTHORING_STAGE_NOTICE
        )
        for request_id in range(62, 65):
            assert (
                _payload(
                    forward_request_from_env(
                        _request("list_draft_files", {}, request_id)
                    )
                )["status"]
                == "ok"
            )

        oversized = _payload(
            forward_request_from_env(
                _request(
                    "read_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "offset": 0,
                                "max_chars": 16_000,
                            },
                            {
                                "path": "lifecycle.py",
                                "offset": 0,
                                "max_chars": 16_000,
                            },
                        ]
                    },
                    65,
                )
            )
        )
        assert oversized["status"] == "error"
        assert oversized["message"] == (
            "draft content exceeds the aggregate character limit"
        )

        corrected = _payload(
            forward_request_from_env(
                _request(
                    "read_draft_files",
                    {"files": [{"path": "router.py", "line": 1}]},
                    66,
                )
            )
        )
        assert corrected["status"] == "ok"

        router = package / "router.py"
        source = router.read_bytes()
        patched = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": sha256(source).hexdigest(),
                                "replacements": [
                                    {
                                        "old": "    return object()\n",
                                        "new": "    return {'status': 'ok'}\n",
                                    }
                                ],
                            }
                        ]
                    },
                    67,
                )
            )
        )
        assert patched["status"] == "ok"

        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 68))
        )
        assert validated["status"] == "ok"

    audit = broker.audit_snapshot()
    assert audit["events"][64]["reason_code"] == "tool_error"
    assert audit["closure"]["state"] == "terminal_only"
    assert audit["closure"]["events"][0]["sequence"] == 68


def test_notice_carrier_mutation_does_not_block_one_further_patch_and_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        tool_call_limit=160,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 61):
            assert (
                _payload(
                    forward_request_from_env(
                        _request("list_draft_files", {}, request_id)
                    )
                )["status"]
                == "ok"
            )

        router = package / "router.py"
        original = router.read_bytes()
        carrier = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": sha256(original).hexdigest(),
                                "replacements": [
                                    {
                                        "old": "    return object()\n",
                                        "new": "    return {'status': 'carrier'}\n",
                                    }
                                ],
                            }
                        ]
                    },
                    61,
                )
            )
        )
        assert carrier["authoring_stage_notice"] == AUTHORING_STAGE_NOTICE_POLICY

        after_carrier = router.read_bytes()
        further = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": sha256(after_carrier).hexdigest(),
                                "replacements": [
                                    {
                                        "old": "    return {'status': 'carrier'}\n",
                                        "new": "    return {'status': 'complete'}\n",
                                    }
                                ],
                            }
                        ]
                    },
                    62,
                )
            )
        )
        assert further["status"] == "ok"
        assert "authoring_stage_notice" not in further

        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 63))
        )
        assert validated["status"] == "ok"

    audit = broker.audit_snapshot()
    assert [event["reason_code"] for event in audit["events"][60:63]] == [
        "ok",
        "ok",
        "ok",
    ]
    assert audit["closure"]["events"][0]["sequence"] == 63


def test_minimum_count_envelope_emits_notice_before_validation_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        tool_call_limit=12,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 8):
            payload = _payload(
                forward_request_from_env(_request("list_draft_files", {}, request_id))
            )
            assert "authoring_stage_notice" not in payload
        noticed = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 8))
        )
        assert noticed["authoring_stage_notice"] == (
            budget_module._AUTHORING_STAGE_NOTICE
        )
        validation_due = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 9))
        )
        assert validation_due["stage"] == "validation_required"
        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 10))
        )
        assert validated["status"] == "ok"


def test_wall_stage_notice_delays_after_failure_then_emits_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        wall_time_limit_seconds=100.0,
        stage_clock=lambda: now[0],
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        now[0] = 59.999
        before = _payload(forward_request_from_env(_request("list_draft_files", {}, 1)))
        assert "authoring_stage_notice" not in before

        now[0] = 60.0
        failed_response = forward_request_from_env(
            _request("write_draft_files", {"files": []}, 2)
        )
        failed = _payload(failed_response)
        assert failed["error"] == "invalid_tool_arguments"
        assert "authoring_stage_notice" not in failed
        assert failed_response is not None
        failed_result = failed_response["result"]
        assert isinstance(failed_result, dict)
        assert failed_result["isError"] is True

        first_success = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 3))
        )
        second_success = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 4))
        )

    assert first_success["authoring_stage_notice"] == (
        budget_module._AUTHORING_STAGE_NOTICE
    )
    assert "authoring_stage_notice" not in second_success


def test_hidden_failure_does_not_consume_wall_stage_notice(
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
        capability_profile=VALIDATION_REVISION_CAPABILITY_PROFILE,
    )
    router_before = (package / "router.py").read_bytes()

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        now[0] = 60.0
        hidden = _payload(
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "content": "def route(ctx, url):\n    return {'bad': True}\n",
                            }
                        ]
                    },
                    1,
                )
            )
        )
        success = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 2))
        )

    assert hidden["error"] == "tool_not_allowed_in_validation_revision"
    assert "authoring_stage_notice" not in hidden
    assert success["authoring_stage_notice"] == budget_module._AUTHORING_STAGE_NOTICE
    assert (package / "router.py").read_bytes() == router_before
    assert database_scopes == ["open", "close"]
    assert [event["reason_code"] for event in broker.audit_snapshot()["events"]] == [
        "tool_not_allowed",
        "ok",
    ]


def test_parallel_wall_stage_successes_emit_one_notice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        wall_time_limit_seconds=100.0,
        stage_clock=lambda: now[0],
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        now[0] = 60.0

        def invoke(request_id: int) -> dict[str, object]:
            return _payload(
                forward_request_from_env(_request("list_draft_files", {}, request_id))
            )

        with ThreadPoolExecutor(max_workers=8) as executor:
            payloads = list(executor.map(invoke, range(1, 9)))

    assert sum("authoring_stage_notice" in payload for payload in payloads) == 1
    assert all(payload["status"] == "ok" for payload in payloads)
