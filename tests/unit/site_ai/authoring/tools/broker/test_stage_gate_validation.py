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
def test_successful_validation_blocks_conflict_recovery_without_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )
    old_source = (package / "router.py").read_text(encoding="utf-8")
    replacement = "    return {'status': 'closed'}\n"

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        listed = _payload(forward_request_from_env(_request("list_draft_files", {}, 1)))
        router = next(item for item in listed["items"] if item["path"] == "router.py")
        first_validation = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 2))
        )
        assert first_validation["status"] == "ok"
        dispatched = list(database_scopes)
        conflict = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": router["sha256"],
                                "replacements": [
                                    {
                                        "old": "PRIVATE_NONMATCHING_SENTINEL",
                                        "new": replacement,
                                    }
                                ],
                            }
                        ]
                    },
                    3,
                )
            )
        )
        assert conflict["stage"] == "terminal_required"
        for request_id, (name, arguments) in enumerate(
            (
                (
                    "read_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "symbol": "run",
                                "context_lines": 1,
                            }
                        ]
                    },
                ),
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
                                        "new": replacement,
                                    }
                                ],
                            }
                        ]
                    },
                ),
                ("validate_candidate", {}),
            ),
            start=4,
        ):
            blocked = _payload(
                forward_request_from_env(_request(name, arguments, request_id))
            )
            assert blocked["stage"] == "terminal_required"
        assert database_scopes == dispatched
        assert (package / "router.py").read_text(encoding="utf-8") == old_source

    closure = broker.audit_snapshot()["closure"]
    assert closure["state"] == "terminal_only"
    assert [event["transition"] for event in closure["events"]] == [
        "first_validation_succeeded",
    ]
    assert [event["sequence"] for event in closure["events"]] == [2]
    assert closure["events"][0]["candidate_digest"] == first_validation["digest"]
    rendered = json.dumps(closure, sort_keys=True)
    for forbidden in (
        "router.py",
        "PRIVATE_NONMATCHING_SENTINEL",
        replacement,
        old_source,
        str(package.resolve()),
    ):
        assert forbidden not in rendered


def test_successful_validation_blocks_conflict_and_every_followup_read(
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
        listed = _payload(forward_request_from_env(_request("list_draft_files", {}, 1)))
        router = next(item for item in listed["items"] if item["path"] == "router.py")
        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 2))
        )
        assert validated["status"] == "ok"
        dispatched = list(database_scopes)
        conflict = _payload(
            forward_request_from_env(
                _request(
                    "patch_draft_files",
                    {
                        "files": [
                            {
                                "path": "router.py",
                                "expected_sha256": router["sha256"],
                                "replacements": [
                                    {"old": "absent fragment", "new": "unused"}
                                ],
                            }
                        ]
                    },
                    3,
                )
            )
        )
        assert conflict["stage"] == "terminal_required"
        first_read = _payload(
            forward_request_from_env(
                _request(
                    "read_draft_files",
                    {"files": [{"path": "router.py", "line": 1}]},
                    4,
                )
            )
        )
        assert first_read["stage"] == "terminal_required"
        blocked = _payload(
            forward_request_from_env(
                _request(
                    "read_draft_files",
                    {"files": [{"path": "router.py", "symbol": "run"}]},
                    5,
                )
            )
        )
        assert blocked["stage"] == "terminal_required"
        assert database_scopes == dispatched
        corrected_patch = _payload(
            forward_request_from_env(_request("patch_draft_files", {"files": []}, 6))
        )
        assert corrected_patch["stage"] == "terminal_required"
        assert database_scopes == dispatched


def test_successful_validation_blocks_schema_retry_before_argument_dispatch(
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
        listed = _payload(forward_request_from_env(_request("list_draft_files", {}, 1)))
        router = next(item for item in listed["items"] if item["path"] == "router.py")
        first = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 2))
        )
        assert first["status"] == "ok"
        dispatched = list(database_scopes)
        invalid = _payload(
            forward_request_from_env(
                _request("patch_draft_files", {"wrong": "shape"}, 3)
            )
        )
        assert invalid["stage"] == "terminal_required"
        patched = _payload(
            forward_request_from_env(
                _request(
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
                    4,
                )
            )
        )
        assert patched["stage"] == "terminal_required"
        second = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 5))
        )
        assert second["stage"] == "terminal_required"
        assert database_scopes == dispatched

    closure = broker.audit_snapshot()["closure"]
    assert [event["transition"] for event in closure["events"]] == [
        "first_validation_succeeded",
    ]


def test_validation_revision_locks_immediately_after_static_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
        capability_profile=VALIDATION_REVISION_CAPABILITY_PROFILE,
    )
    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 1))
        )
        assert validated["status"] == "ok"
        dispatched = list(database_scopes)
        for request_id, tool_name in enumerate(
            ("read_draft_files", "patch_draft_files", "validate_candidate"),
            start=2,
        ):
            blocked = _payload(
                forward_request_from_env(_request(tool_name, {}, request_id))
            )
            assert blocked["stage"] == "terminal_required"
        assert database_scopes == dispatched

    closure = broker.audit_snapshot()["closure"]
    assert closure["state"] == "terminal_only"
    assert closure["events"] == [
        {
            "sequence": 1,
            "transition": "first_validation_succeeded",
            "candidate_digest": validated["digest"],
        }
    ]


def test_validated_digest_is_exposed_only_after_sealed_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        assert broker.sealed_validated_candidate_digest() is None
        validated = _payload(
            forward_request_from_env(_request("validate_candidate", {}, 1))
        )
        assert validated["status"] == "ok"
        assert broker.sealed_validated_candidate_digest() is None

    assert broker.sealed_validated_candidate_digest() == validated["digest"]
