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
def test_whitespace_validate_is_hidden_ordinary_failure_with_projectable_audit(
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
        hidden = _payload(
            forward_request_from_env(_request("validate_candidate ", {}, 1))
        )

    assert hidden == {
        "status": "error",
        "error": "tool_not_allowed_in_fresh_authoring",
        "tool": "validate_candidate ",
    }
    assert database_scopes == []
    audit = broker.audit_snapshot()
    assert audit["events"] == [
        {
            "sequence": 1,
            "tool_name": "unknown",
            "operation": "generic",
            "failed": True,
            "reason_code": "tool_not_allowed",
        }
    ]
    assert audit["closure"]["state"] == "open"
    assert audit["closure"]["events"] == []
    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=broker.usage_snapshot(),
            expected_binding="stage-budget-test",
            expected_limit=160,
        )
        is not None
    )


def test_wall_validation_failure_allows_one_changed_repair_and_one_revalidation(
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
    first_invalid = "def route(ctx, url):\n    return (\n"
    second_invalid = "def route(ctx, url):\n    return [\n"
    (package / "router.py").write_text(first_invalid, encoding="utf-8")
    before_repair_digest = stage_gate_module._capture_closure_tree(package).digest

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
        assert (
            _payload(forward_request_from_env(_request("list_draft_files", {}, 2)))[
                "stage"
            ]
            == "validation_required"
        )
        first_validation = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 3))
        )
        assert first_validation["error"] == "validation_failed"
        assert "authoring_stage_terminal" not in first_validation
        dispatched_after_failure = list(database_scopes)

        repeated_validation = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 4))
        )
        assert repeated_validation["stage"] == "repair_required"
        assert database_scopes == dispatched_after_failure

        repaired = _payload(
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "content": second_invalid,
                                "expected_sha256": sha256(
                                    first_invalid.encode()
                                ).hexdigest(),
                            }
                        ]
                    },
                    5,
                )
            )
        )
        assert repaired["status"] == "ok"
        after_repair_digest = stage_gate_module._capture_closure_tree(package).digest
        dispatched_after_repair = list(database_scopes)

        intervening_read = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 6))
        )
        assert intervening_read["stage"] == "revalidation_required"
        assert database_scopes == dispatched_after_repair

        second_validation = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 7))
        )
        assert second_validation["error"] == "validation_failed"
        dispatched_after_revalidation = list(database_scopes)
        terminal = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 8))
        )
        assert terminal["stage"] == "terminal_required"
        assert database_scopes == dispatched_after_revalidation

    audit = broker.audit_snapshot()
    assert [event["reason_code"] for event in audit["events"]] == [
        "ok",
        "authoring_stage_validation_required",
        "tool_error",
        "authoring_stage_repair_required",
        "ok",
        "authoring_stage_revalidation_required",
        "tool_error",
        "authoring_stage_terminal_required",
    ]
    assert audit["closure"]["state"] == "terminal_only"
    assert audit["closure"]["events"] == [
        {
            "sequence": 3,
            "transition": "repairable_static_validation_failed",
        },
        {
            "sequence": 5,
            "transition": "repair_mutation_succeeded",
            "before_digest": before_repair_digest,
            "after_digest": after_repair_digest,
            "changed_file_count": 1,
        },
        {
            "sequence": 7,
            "transition": "repair_revalidation_failed",
        },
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


def test_count_validation_failure_repair_success_locks_after_one_revalidation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    (package / "router.py").write_text(
        "def route(ctx, url):\n    return (\n",
        encoding="utf-8",
    )
    before_repair_digest = stage_gate_module._capture_closure_tree(package).digest

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        for request_id in range(1, 66):
            assert (
                _payload(
                    forward_request_from_env(
                        _request("list_draft_files", {}, request_id)
                    )
                )["status"]
                == "ok"
            )

        first_validation = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 66))
        )
        assert first_validation["error"] == "validation_failed"
        repaired = _payload(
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
                                        "def route(ctx, url):\n" "    return (\n"
                                    ).encode()
                                ).hexdigest(),
                            }
                        ]
                    },
                    67,
                )
            )
        )
        assert repaired["status"] == "ok"
        revalidated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 68))
        )
        assert revalidated["status"] == "ok"
        _assert_terminal_next_action(revalidated)
        dispatched_after_revalidation = list(database_scopes)
        terminal = _payload(
            forward_request_from_env(_request("list_draft_files", {}, 69))
        )
        assert terminal["stage"] == "terminal_required"
        assert database_scopes == dispatched_after_revalidation

    audit = broker.audit_snapshot()
    assert audit["events"][65]["reason_code"] == "tool_error"
    assert audit["events"][68]["reason_code"] == ("authoring_stage_terminal_required")
    assert audit["closure"]["state"] == "terminal_only"
    assert audit["closure"]["events"] == [
        {
            "sequence": 66,
            "transition": "repairable_static_validation_failed",
        },
        {
            "sequence": 67,
            "transition": "repair_mutation_succeeded",
            "before_digest": before_repair_digest,
            "after_digest": revalidated["digest"],
            "changed_file_count": 1,
        },
        {
            "sequence": 68,
            "transition": "repair_revalidation_succeeded",
            "candidate_digest": revalidated["digest"],
        },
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


def test_disallowed_mutation_during_repair_exhausts_lane_without_dispatch_or_capture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        capability_profile=VALIDATION_REVISION_CAPABILITY_PROFILE,
    )
    (package / "router.py").write_text(
        "def route(ctx, url):\n    return (\n",
        encoding="utf-8",
    )
    captures: list[Path] = []
    capture_closure_tree = stage_gate_module._capture_closure_tree

    def record_capture(path: Path) -> object:
        captures.append(path)
        return capture_closure_tree(path)

    monkeypatch.setattr(broker_module, "_capture_closure_tree", record_capture)

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        validation = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 1))
        )
        assert validation["error"] == "validation_failed"
        captures_before_rejected_mutation = list(captures)
        rejected_mutation = _payload(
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
                    2,
                )
            )
        )
        too_late = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 3))
        )

    assert rejected_mutation["stage"] == "terminal_required"
    assert "single reserved repair mutation failed" in rejected_mutation["message"]
    assert too_late["stage"] == "terminal_required"
    assert captures == captures_before_rejected_mutation
    assert database_scopes == ["open", "close"]
    closure = broker.audit_snapshot()["closure"]
    assert closure["state"] == "terminal_only"
    assert [event["transition"] for event in closure["events"]] == [
        "repairable_static_validation_failed",
        "repair_mutation_failed",
    ]
    assert [event["reason_code"] for event in broker.audit_snapshot()["events"]] == [
        "tool_error",
        "authoring_stage_terminal_required",
        "authoring_stage_terminal_required",
    ]


def test_whitespace_mutations_do_not_consume_repair_before_exact_patch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    invalid = "def route(ctx, url):\n    return (\n"
    (package / "router.py").write_text(invalid, encoding="utf-8")

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        validation = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 1))
        )
        assert validation["error"] == "validation_failed"
        whitespace_write = _payload(
            forward_request_from_env(_request("write_draft_files ", {"files": []}, 2))
        )
        whitespace_patch = _payload(
            forward_request_from_env(_request("patch_draft_files ", {"files": []}, 3))
        )
        assert (package / "router.py").read_text(encoding="utf-8") == invalid
        patched = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": sha256(invalid.encode()).hexdigest(),
                                "replacements": [
                                    {
                                        "old": "    return (\n",
                                        "new": "    return None\n",
                                    }
                                ],
                            }
                        ]
                    },
                    4,
                )
            )
        )
        revalidated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 5))
        )

    assert whitespace_write["stage"] == "repair_required"
    assert whitespace_patch["stage"] == "repair_required"
    assert patched["status"] == "ok"
    assert revalidated["status"] == "ok"
    assert database_scopes.count("open") == 3
    audit = broker.audit_snapshot()
    assert [event["tool_name"] for event in audit["events"]] == [
        "validate_candidate",
        "unknown",
        "unknown",
        "patch_draft_files",
        "validate_candidate",
    ]
    assert [event["reason_code"] for event in audit["events"]] == [
        "tool_error",
        "authoring_stage_repair_required",
        "authoring_stage_repair_required",
        "ok",
        "ok",
    ]
    assert [event["sequence"] for event in audit["closure"]["events"]] == [
        1,
        4,
        5,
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


@pytest.mark.parametrize(
    ("repair_kind", "message_fragment"),
    (
        ("no_op", "did not change"),
        ("tool_failure", "mutation failed"),
    ),
)
def test_validation_repair_failed_or_no_op_write_consumes_single_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    repair_kind: str,
    message_fragment: str,
) -> None:
    now = [0.0]
    broker, package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        wall_time_limit_seconds=100.0,
        stage_clock=lambda: now[0],
    )
    invalid = "def route(ctx, url):\n    return (\n"
    (package / "router.py").write_text(invalid, encoding="utf-8")

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        now[0] = 70.0
        failed = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 1))
        )
        assert failed["error"] == "validation_failed"
        repair_file: dict[str, object] = {
            "path": "router.py",
            "content": invalid,
        }
        if repair_kind == "no_op":
            repair_file["expected_sha256"] = sha256(invalid.encode()).hexdigest()
        repair = _payload(
            forward_request_from_env(
                _request(
                    "write_draft_files",
                    {"files": [repair_file]},
                    2,
                )
            )
        )
        assert repair["stage"] == "terminal_required"
        assert message_fragment in repair["message"]
        dispatched_after_repair = list(database_scopes)
        blocked = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 3))
        )
        assert blocked["stage"] == "terminal_required"
        assert database_scopes == dispatched_after_repair

    audit = broker.audit_snapshot()
    assert [event["reason_code"] for event in audit["events"]] == [
        "tool_error",
        "authoring_stage_terminal_required",
        "authoring_stage_terminal_required",
    ]
    assert audit["closure"]["state"] == "terminal_only"
    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=broker.usage_snapshot(),
            expected_binding="stage-budget-test",
            expected_limit=160,
        )
        is not None
    )
