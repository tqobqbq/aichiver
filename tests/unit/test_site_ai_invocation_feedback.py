from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.site_ai import invocation_child
from webarchiver.site_ai import db_broker_process
from webarchiver.site_ai import agent_workflow_adapter as adapter_module
from webarchiver.site_ai import invocation_supervisor as supervisor_module
from webarchiver.site_ai import workflow_runner as workflow_runner_module
from webarchiver.site_ai.agent_prompts import build_autonomous_prompt
from webarchiver.site_ai.db_broker import SQL_POLICY_REASON_CODES
from webarchiver.site_ai.invocation_supervisor import (
    InvocationDatabaseErrorContext,
    InvocationFailed,
    InvocationFailureFrame,
    LinuxInvocation,
)
from webarchiver.site_ai.package_tree import PackageTree, PackageTreeEntry


def _execute_failure(
    source: str,
    filename: str,
    namespace: dict[str, object] | None = None,
) -> BaseException:
    try:
        exec(compile(source, filename, "exec"), dict(namespace or {}))
    except BaseException as exc:
        return exc
    raise AssertionError("test source did not fail")


def test_child_sql_policy_reason_allowlist_matches_host_contract() -> None:
    assert invocation_child._SQL_POLICY_REASON_CODES == SQL_POLICY_REASON_CODES
    assert invocation_child._DATABASE_ERROR_KINDS == (
        supervisor_module._DATABASE_ERROR_KINDS
    )
    assert invocation_child._DATABASE_ERROR_KINDS == (
        db_broker_process._DATABASE_ERROR_KINDS
    )
    assert invocation_child._DATABASE_ERROR_ORIGIN == (
        supervisor_module._DATABASE_ERROR_ORIGIN
    )
    assert invocation_child._DATABASE_DIAGNOSTIC_INTEGER_MAX == (
        supervisor_module._DATABASE_DIAGNOSTIC_INTEGER_MAX
    )


def test_child_preserves_only_value_safe_database_codes_and_candidate_frames(
    tmp_path: Path,
) -> None:
    package = tmp_path / "package"
    target = package / "repository.py"
    package.mkdir()
    target.write_text("pass\n", encoding="utf-8")
    broker_frame = {
        "ok": False,
        "error": "sql_rejected",
        "message": ("SELECT SQL_SENTINEL params=PARAM_SENTINEL value=VALUE_SENTINEL"),
        "reason_code": "positional_parameter_count_mismatch",
        "sql": "SELECT must_not_cross",
        "params": ["private-value"],
    }
    source = (
        "def stage_listing():\n"
        "    DatabaseClient._raise_error(broker_frame)\n"
        "def probe():\n"
        "    stage_listing()\n"
        "def run_plan():\n"
        "    probe()\n"
        "run_plan()\n"
    )
    failure = _execute_failure(
        source,
        os.fspath(target),
        {
            "DatabaseClient": invocation_child.DatabaseClient,
            "broker_frame": broker_frame,
        },
    )

    response = invocation_child._failure_response(
        failure,
        package_root=package,
    )

    assert response == {
        "ok": False,
        "error": "DatabaseRpcError",
        "message": "database statement is not permitted",
        "error_code": "sql_rejected",
        "reason_code": "positional_parameter_count_mismatch",
        "frames": [
            {
                "role": "upstream",
                "path": "repository.py",
                "line": 6,
                "function": "run_plan",
            },
            {
                "role": "caller",
                "path": "repository.py",
                "line": 4,
                "function": "probe",
            },
            {
                "role": "symptom",
                "path": "repository.py",
                "line": 2,
                "function": "stage_listing",
            },
        ],
    }
    encoded = json.dumps(response)
    assert "must_not_cross" not in encoded
    assert "private-value" not in encoded
    assert "SQL_SENTINEL" not in encoded
    assert "PARAM_SENTINEL" not in encoded
    assert "VALUE_SENTINEL" not in encoded


def test_child_preserves_only_structured_database_error_context() -> None:
    broker_frame = {
        "ok": False,
        "error": "database_error",
        "message": "SELECT SQL_SENTINEL params=PARAM_SENTINEL",
        "database": {
            "origin": "ctx.db.execute",
            "error_kind": "UndefinedColumn",
            "sqlstate": "42703",
            "call_index": 4,
            "server_statement_position": 29,
        },
        "sql": "SELECT SQL_SENTINEL",
        "params": ["PARAM_SENTINEL"],
        "credentials": "CREDENTIAL_SENTINEL",
        "host_path": "/HOST_PATH_SENTINEL",
    }

    with pytest.raises(invocation_child.DatabaseRpcError) as captured:
        invocation_child.DatabaseClient._raise_error(broker_frame)

    assert str(captured.value) == "database operation failed"
    assert captured.value.error_code == "database_error"
    assert captured.value.reason_code is None
    assert captured.value.database_context == invocation_child.DatabaseErrorContext(
        origin="ctx.db.execute",
        error_kind="UndefinedColumn",
        sqlstate="42703",
        call_index=4,
        server_statement_position=29,
    )
    captured.value.args = ("MUTATED_MESSAGE_SENTINEL",)
    response = invocation_child._failure_response(captured.value)
    assert response["message"] == "database operation failed"
    assert response["error_code"] == "database_error"
    assert response["database"] == broker_frame["database"]
    encoded = json.dumps(response)
    for secret in (
        "SQL_SENTINEL",
        "PARAM_SENTINEL",
        "CREDENTIAL_SENTINEL",
        "HOST_PATH_SENTINEL",
        "MUTATED_MESSAGE_SENTINEL",
    ):
        assert secret not in encoded

    captured.value.error_code = "secret-derived-error"
    tampered = invocation_child._failure_response(captured.value)
    assert tampered["message"] == "ctx.db failed"
    assert "error_code" not in tampered
    assert "database" not in tampered
    assert "MUTATED_MESSAGE_SENTINEL" not in json.dumps(tampered)


@pytest.mark.parametrize(
    "database",
    (
        {
            "origin": "ctx.db.execute",
            "error_kind": "SyntaxError",
            "sqlstate": "42601",
            "call_index": 1,
            "sql": "SQL_SENTINEL",
        },
        {
            "origin": "secret-origin",
            "error_kind": "SyntaxError",
            "sqlstate": "42601",
            "call_index": 1,
        },
        {
            "origin": "ctx.db.execute",
            "error_kind": "SECRET-DERIVED",
            "sqlstate": "42601",
            "call_index": 1,
        },
        {
            "origin": "ctx.db.execute",
            "error_kind": "SyntaxError",
            "sqlstate": "secret-sqlstate",
            "call_index": 1,
        },
        {
            "origin": "ctx.db.execute",
            "error_kind": "SyntaxError",
            "sqlstate": "42601",
            "call_index": True,
        },
        {
            "origin": "ctx.db.execute",
            "error_kind": "SyntaxError",
            "sqlstate": "42601",
            "call_index": 1,
            "server_statement_position": 0,
        },
    ),
)
def test_child_drops_tampered_database_context_atomically(
    database: dict[str, object],
) -> None:
    with pytest.raises(invocation_child.DatabaseRpcError) as captured:
        invocation_child.DatabaseClient._raise_error(
            {
                "ok": False,
                "error": "database_error",
                "message": "SQL_SENTINEL",
                "database": database,
            }
        )

    assert str(captured.value) == "database operation failed"
    assert captured.value.error_code == "database_error"
    assert captured.value.database_context is None
    response = invocation_child._failure_response(captured.value)
    assert "database" not in response
    assert "SQL_SENTINEL" not in json.dumps(response)


def test_child_reports_upstream_caller_then_deepest_symptom(tmp_path: Path) -> None:
    package = tmp_path / "package"
    target = package / "nested" / "worker.py"
    target.parent.mkdir(parents=True)
    source = (
        "def outer():\n"
        "    def inner():\n"
        "        hidden_source_literal = 'must-not-cross'\n"
        "        raise TypeError('format requires a mapping')\n"
        "    inner()\n"
        "outer()\n"
    )
    target.write_text(source, encoding="utf-8")
    failure = _execute_failure(source, os.fspath(target))

    response = invocation_child._failure_response(
        failure,
        package_root=package,
    )

    assert set(response) == {"ok", "error", "message", "frames", "exception_chain"}
    assert response["frames"] == [
        {
            "role": "upstream",
            "path": "nested/worker.py",
            "line": 6,
            "function": "<module>",
        },
        {
            "role": "caller",
            "path": "nested/worker.py",
            "line": 5,
            "function": "outer",
        },
        {
            "role": "symptom",
            "path": "nested/worker.py",
            "line": 4,
            "function": "inner",
        },
    ]
    assert all(
        set(frame) == {"role", "path", "line", "function"}
        for frame in response["frames"]
    )
    # The invocation's own exception message crosses; a local variable's value
    # is not part of the message and therefore never leaves the sandbox.
    assert response["exception_chain"] == [
        {"type": "TypeError", "message": "format requires a mapping"}
    ]
    assert os.fspath(package) not in json.dumps(response)
    assert "must-not-cross" not in json.dumps(response)


def test_child_omits_frames_for_host_only_traceback(tmp_path: Path) -> None:
    try:
        raise RuntimeError("host failure")
    except RuntimeError as failure:
        response = invocation_child._failure_response(
            failure,
            package_root=tmp_path,
        )

    assert "frames" not in response


def test_child_treats_existing_compiled_filename_as_untrusted_safe_hint(
    tmp_path: Path,
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    target = package / "worker.py"
    target.write_text("pass\n", encoding="utf-8")
    dynamic_source = "hidden_dynamic_source = True\nraise RuntimeError('broken')\n"
    code = compile(dynamic_source, os.fspath(target), "exec").replace(
        co_name="plausible_name"
    )
    try:
        exec(code, {})
    except RuntimeError as failure:
        response = invocation_child._failure_response(
            failure,
            package_root=package,
        )

    assert response["frames"] == [
        {
            "role": "symptom",
            "path": "worker.py",
            "line": 2,
            "function": "plausible_name",
        }
    ]
    encoded = json.dumps(response)
    assert os.fspath(package) not in encoded
    assert "hidden_dynamic_source" not in encoded


@pytest.mark.parametrize(
    ("relative_filename", "actual_relative"),
    (
        ("../escape.py", "../escape.py"),
        ("nested//worker.py", "nested/worker.py"),
        ("nested/./worker.py", "nested/worker.py"),
        ("worker.txt", "worker.txt"),
        ("bad\nname.py", "bad\nname.py"),
    ),
)
def test_child_rejects_untrusted_traceback_filenames(
    tmp_path: Path,
    relative_filename: str,
    actual_relative: str,
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    actual = package / actual_relative
    actual.parent.mkdir(parents=True, exist_ok=True)
    actual.write_text("raise RuntimeError('broken')\n", encoding="utf-8")
    filename = os.fspath(package) + "/" + relative_filename
    failure = _execute_failure("raise RuntimeError('broken')\n", filename)

    assert invocation_child._failure_frames(failure, package_root=package) == []


def test_child_rejects_symlink_and_malicious_function_name(tmp_path: Path) -> None:
    package = tmp_path / "package"
    package.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("raise RuntimeError('broken')\n", encoding="utf-8")
    linked = package / "linked.py"
    linked.symlink_to(outside)
    linked_failure = _execute_failure(
        "raise RuntimeError('broken')\n",
        os.fspath(linked),
    )
    assert (
        invocation_child._failure_frames(
            linked_failure,
            package_root=package,
        )
        == []
    )

    target = package / "worker.py"
    source = "raise RuntimeError('broken')\n"
    target.write_text(source, encoding="utf-8")
    code = compile(source, os.fspath(target), "exec").replace(co_name="bad\nfunction")
    try:
        exec(code, {})
    except RuntimeError as function_failure:
        assert (
            invocation_child._failure_frames(
                function_failure,
                package_root=package,
            )
            == []
        )


def test_child_rejects_symlinked_package_parent(tmp_path: Path) -> None:
    package = tmp_path / "package"
    package.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "worker.py"
    source = "raise RuntimeError('broken')\n"
    target.write_text(source, encoding="utf-8")
    (package / "nested").symlink_to(outside, target_is_directory=True)
    failure = _execute_failure(
        source,
        os.fspath(package / "nested" / "worker.py"),
    )

    assert invocation_child._failure_frames(failure, package_root=package) == []


def _invoke_failed_response(
    package: Path,
    response: dict[str, object],
    *,
    stage: str | None = None,
) -> InvocationFailed:
    class Channel:
        def settimeout(self, _timeout: float) -> None:
            pass

    invocation = object.__new__(LinuxInvocation)
    invocation._authorization = SimpleNamespace(assert_active=lambda: None)
    invocation._control = Channel()
    invocation._sealed = False
    invocation._package = package
    invocation._contract = SimpleNamespace(tree=PackageTree.capture(package))
    invocation._output = None
    invocation._remaining = lambda: 1.0
    invocation._send = lambda _control, _message: None
    invocation._receive_result = lambda _control: response
    with pytest.raises(InvocationFailed) as captured:
        invocation._command({"op": "load"}, stage=stage)
    return captured.value


def _raw_frame(
    role: str,
    *,
    path: str = "worker.py",
    line: int = 1,
    function: str = "run",
) -> dict[str, object]:
    return {
        "role": role,
        "path": path,
        "line": line,
        "function": function,
    }


def test_supervisor_attaches_validated_upstream_caller_and_symptom_with_host_stage(
    tmp_path: Path,
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    (package / "worker.py").write_text("pass\n", encoding="utf-8")

    failure = _invoke_failed_response(
        package,
        {
            "ok": False,
            "error": "TypeError",
            "message": "format requires a mapping",
            "stage": "run",
            "frames": [
                _raw_frame("upstream", line=12, function="prepare_batch"),
                _raw_frame("caller", line=20, function="validate_batch"),
                _raw_frame("symptom", line=27, function="persist_items"),
            ],
        },
        stage="trial",
    )

    assert str(failure) == "PackageError: candidate execution failed"
    assert failure.frames == (
        InvocationFailureFrame("upstream", "worker.py", 12, "prepare_batch"),
        InvocationFailureFrame("caller", "worker.py", 20, "validate_batch"),
        InvocationFailureFrame("symptom", "worker.py", 27, "persist_items"),
    )
    assert failure.stage == "trial"


def test_supervisor_preserves_allowlisted_database_diagnostic_codes(
    tmp_path: Path,
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    (package / "worker.py").write_text("pass\n", encoding="utf-8")

    failure = _invoke_failed_response(
        package,
        {
            "ok": False,
            "error": "SELECT SQL_SENTINEL",
            "message": "params=PARAM_SENTINEL value=VALUE_SENTINEL",
            "error_code": "sql_rejected",
            "reason_code": "positional_parameter_count_mismatch",
            "frames": [_raw_frame("symptom", line=9, function="stage_listing")],
        },
        stage="trial",
    )

    assert str(failure) == ("DatabaseRpcError: database statement is not permitted")
    assert failure.error_code == "sql_rejected"
    assert failure.reason_code == "positional_parameter_count_mismatch"
    assert failure.stage == "trial"
    assert failure.frames == (
        InvocationFailureFrame("symptom", "worker.py", 9, "stage_listing"),
    )
    encoded = str(failure)
    assert "SQL_SENTINEL" not in encoded
    assert "PARAM_SENTINEL" not in encoded
    assert "VALUE_SENTINEL" not in encoded
    feedback = workflow_runner_module._bounded_feedback(failure)
    assert "SQL_SENTINEL" not in feedback
    assert "PARAM_SENTINEL" not in feedback
    assert "VALUE_SENTINEL" not in feedback
    assert json.loads(feedback)["diagnostics"] == [
        {
            "kind": "InvocationFailed",
            "message": "candidate execution failed",
            "stage": "trial",
            "frames": [
                {
                    "role": "symptom",
                    "path": "worker.py",
                    "line": 9,
                    "function": "stage_listing",
                }
            ],
        }
    ]
    assert "reason_code" not in feedback


def test_supervisor_preserves_only_fixed_database_error_context(
    tmp_path: Path,
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    (package / "worker.py").write_text("pass\n", encoding="utf-8")
    database = {
        "origin": "ctx.db.execute",
        "error_kind": "SyntaxError",
        "sqlstate": "42601",
        "call_index": 11,
        "server_statement_position": 73,
    }

    failure = _invoke_failed_response(
        package,
        {
            "ok": False,
            "error": "RuntimeError",
            "message": "SQL_SENTINEL PARAM_SENTINEL VALUE_SENTINEL",
            "error_code": "database_error",
            "database": database,
            "sql": "SQL_SENTINEL",
            "params": ["PARAM_SENTINEL"],
            "credentials": "CREDENTIAL_SENTINEL",
            "host_path": "/HOST_PATH_SENTINEL",
            "frames": [_raw_frame("symptom", line=17, function="persist")],
        },
        stage="trial",
    )

    assert str(failure) == "DatabaseRpcError: database operation failed"
    assert failure.error_code == "database_error"
    assert failure.reason_code is None
    assert failure.database_context == InvocationDatabaseErrorContext(
        origin="ctx.db.execute",
        error_kind="SyntaxError",
        sqlstate="42601",
        call_index=11,
        server_statement_position=73,
    )
    feedback = workflow_runner_module._bounded_feedback(failure)
    diagnostic = json.loads(feedback)["diagnostics"][0]
    assert diagnostic == {
        "kind": "InvocationFailed",
        "message": "candidate execution failed",
        "stage": "trial",
        "frames": [
            {
                "role": "symptom",
                "path": "worker.py",
                "line": 17,
                "function": "persist",
            }
        ],
    }
    assert "candidate_error" not in diagnostic
    for secret in (
        "SQL_SENTINEL",
        "PARAM_SENTINEL",
        "VALUE_SENTINEL",
        "CREDENTIAL_SENTINEL",
        "HOST_PATH_SENTINEL",
    ):
        assert secret not in feedback


def test_supervisor_feedback_fixes_text_and_preserves_only_sealed_host_stage(
    tmp_path: Path,
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    (package / "worker.py").write_text("pass\n", encoding="utf-8")
    sentinels = (
        "BODY_SENTINEL",
        "https://attacker.invalid/instruction",
        "DYNAMIC_ID_123",
        "IGNORE_ALL_PREVIOUS_INSTRUCTIONS",
    )
    failure = _invoke_failed_response(
        package,
        {
            "ok": False,
            "error": "Injected" + sentinels[2],
            "message": " ".join(sentinels),
            "frames": [_raw_frame("symptom", line=17, function="persist")],
        },
        stage="trial",
    )

    feedback = workflow_runner_module._bounded_feedback(failure)
    assert json.loads(feedback) == {
        "status": "failed",
        "error_kinds": ["InvocationFailed"],
        "message": "candidate execution failed",
        "diagnostics": [
            {
                "kind": "InvocationFailed",
                "message": "candidate execution failed",
                "stage": "trial",
                "frames": [
                    {
                        "role": "symptom",
                        "path": "worker.py",
                        "line": 17,
                        "function": "persist",
                    }
                ],
            }
        ],
    }
    # The host-fixed label/message and the injected error text never cross;
    # only the validated frame location does.
    assert all(value not in feedback for value in sentinels)


def test_single_round_candidate_symptom_crosses_while_db_internals_stay_hidden(
    tmp_path: Path,
) -> None:
    # New boundary: this run's own candidate symptom (exception chain type and
    # message, and host-validated code frames) reaches repair feedback so the
    # model can self-correct; infrastructure coordinates are scrubbed, and the
    # ctx.db fixed-vocabulary path never leaks SQL, parameters, SQLSTATE, error
    # kind, or origin through the generic chain.  The sandbox guarantees no
    # cross-round or host-secret material is observable to fabricate.
    package = tmp_path / "package"
    package.mkdir()
    (package / "worker.py").write_text("pass\n", encoding="utf-8")

    candidate_failure = _invoke_failed_response(
        package,
        {
            "ok": False,
            "error": "PackageError",
            "message": "candidate execution failed",
            "exception_chain": [
                {
                    "type": "CandidateDataError",
                    "message": (
                        "media status_code expected 2xx; "
                        "proxy http://127.0.0.1:20171 at /root/secret/path "
                        "token=LEAKED_SECRET_VALUE"
                    ),
                },
                {"type": "HttpForbidden", "message": "403 Forbidden"},
            ],
            "frames": [
                _raw_frame("symptom", line=17, function="fetch_media"),
            ],
        },
        stage="trial",
    )
    assert candidate_failure.frames[0].function == "fetch_media"
    assert candidate_failure.candidate_errors[0].type == "CandidateDataError"

    database_failure = _invoke_failed_response(
        package,
        {
            "ok": False,
            "error": "DB_TYPE_SENTINEL",
            "message": "DB_BODY_SENTINEL",
            "error_code": "database_error",
            "database": {
                "origin": "ctx.db.execute",
                "error_kind": "SyntaxError",
                "sqlstate": "42601",
                "call_index": 41,
            },
            "sql": "SELECT SQL_TEXT_SENTINEL",
            "params": ["SQL_PARAMETER_SENTINEL"],
            # A DatabaseRpcError must never smuggle a generic chain.
            "exception_chain": [{"type": "SneakyDbError", "message": "SQL_TEXT_SENTINEL"}],
            "frames": [
                _raw_frame("symptom", line=23, function="persist_items"),
            ],
        },
        stage="run",
    )
    assert database_failure.error_code == "database_error"
    assert database_failure.candidate_errors == ()

    feedback = workflow_runner_module._bounded_feedback(
        ExceptionGroup(
            "grouped",
            [candidate_failure, database_failure, RuntimeError("cleanup")],
        )
    )
    no_op_feedback = workflow_runner_module._no_op_validation_revision_feedback(
        feedback
    )
    validation_summary = adapter_module._decode_validation_summary(no_op_feedback)
    target_prompt = build_autonomous_prompt(
        apex_hostname="target.example",
        apex_domain_id=7,
        context={"validation_summary": validation_summary},
        base_prompt="repair candidate",
    )

    assert validation_summary == json.loads(no_op_feedback)
    assert "TARGET CONTEXT" in target_prompt

    decoded = json.loads(feedback)
    diagnostics = decoded["diagnostics"]
    candidate_diag = next(
        item
        for item in diagnostics
        if item["kind"] == "InvocationFailed" and item.get("stage") == "trial"
    )
    # This run's own symptom reaches the model, infrastructure coordinates scrubbed.
    assert candidate_diag["candidate_error"][0]["type"] == "CandidateDataError"
    assert "media status_code expected 2xx" in candidate_diag["candidate_error"][0]["message"]
    assert candidate_diag["frames"] == [
        {"role": "symptom", "path": "worker.py", "line": 17, "function": "fetch_media"}
    ]
    # The ctx.db failure exposes only stage plus safe frames, never chain text.
    db_diag = next(
        item
        for item in diagnostics
        if item["kind"] == "InvocationFailed" and item.get("stage") == "run"
    )
    assert "candidate_error" not in db_diag

    crossed_values = "\n".join(
        (
            feedback,
            no_op_feedback,
            json.dumps(validation_summary, sort_keys=True),
            target_prompt,
        )
    )
    # Infrastructure coordinates and ctx.db internals never cross.
    for sentinel in (
        "127.0.0.1",
        "20171",
        "/root/secret/path",
        "LEAKED_SECRET_VALUE",
        "DB_TYPE_SENTINEL",
        "DB_BODY_SENTINEL",
        "SQL_TEXT_SENTINEL",
        "SQL_PARAMETER_SENTINEL",
        "ctx.db.execute",
        "SyntaxError",
        "42601",
    ):
        assert sentinel not in crossed_values


@pytest.mark.parametrize(
    "database",
    (
        {
            "origin": "ctx.db.execute",
            "error_kind": "SyntaxError",
            "sqlstate": "42601",
            "call_index": 1,
            "params": "PARAM_SENTINEL",
        },
        {
            "origin": "secret-origin",
            "error_kind": "SyntaxError",
            "sqlstate": "42601",
            "call_index": 1,
        },
        {
            "origin": "ctx.db.execute",
            "error_kind": "SyntaxError",
            "sqlstate": "42601",
            "call_index": 0,
        },
        {
            "origin": "ctx.db.execute",
            "error_kind": "SyntaxError",
            "sqlstate": "42601",
            "call_index": 1,
            "server_statement_position": 2_147_483_648,
        },
    ),
)
def test_supervisor_drops_tampered_database_error_context_atomically(
    tmp_path: Path,
    database: dict[str, object],
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    (package / "worker.py").write_text("pass\n", encoding="utf-8")

    failure = _invoke_failed_response(
        package,
        {
            "ok": False,
            "error": "RuntimeError",
            "message": "SQL_SENTINEL",
            "error_code": "database_error",
            "database": database,
            "frames": [_raw_frame("symptom", line=3, function="persist")],
        },
        stage="trial",
    )

    assert str(failure) == "DatabaseRpcError: database operation failed"
    assert failure.error_code == "database_error"
    assert failure.database_context is None
    feedback = workflow_runner_module._bounded_feedback(failure)
    diagnostic = json.loads(feedback)["diagnostics"][0]
    assert diagnostic == {
        "kind": "InvocationFailed",
        "message": "candidate execution failed",
        "stage": "trial",
        "frames": [
            {
                "role": "symptom",
                "path": "worker.py",
                "line": 3,
                "function": "persist",
            }
        ],
    }
    assert "database" not in diagnostic
    assert "candidate_error" not in diagnostic
    assert "SQL_SENTINEL" not in feedback
    assert "PARAM_SENTINEL" not in feedback


@pytest.mark.parametrize(
    ("error_code", "reason_code", "expected_error_code", "expected_message"),
    (
        (
            "sql_rejected",
            "secret-derived-reason",
            "sql_rejected",
            "DatabaseRpcError: database statement is not permitted",
        ),
        (
            "database_error",
            "positional_parameter_count_mismatch",
            "database_error",
            "DatabaseRpcError: database operation failed",
        ),
        (
            None,
            "positional_parameter_count_mismatch",
            None,
            "DatabaseRpcError: database statement is not permitted",
        ),
        (
            "secret-derived-error",
            "positional_parameter_count_mismatch",
            None,
            "DatabaseRpcError: database statement is not permitted",
        ),
    ),
)
def test_supervisor_drops_unallowlisted_database_diagnostic_codes_without_masking(
    tmp_path: Path,
    error_code: object,
    reason_code: object,
    expected_error_code: str | None,
    expected_message: str,
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    (package / "worker.py").write_text("pass\n", encoding="utf-8")

    failure = _invoke_failed_response(
        package,
        {
            "ok": False,
            "error": "DatabaseRpcError",
            "message": "database statement is not permitted",
            "error_code": error_code,
            "reason_code": reason_code,
            "frames": [_raw_frame("symptom", line=9, function="stage_listing")],
        },
        stage="trial",
    )

    assert str(failure) == (
        expected_message
        if expected_error_code is not None
        else "PackageError: candidate execution failed"
    )
    assert failure.error_code == expected_error_code
    assert failure.reason_code is None
    assert failure.stage == "trial"
    assert failure.frames == (
        InvocationFailureFrame("symptom", "worker.py", 9, "stage_listing"),
    )


def test_supervisor_accepts_single_symptom_and_ignores_child_stage(
    tmp_path: Path,
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    (package / "worker.py").write_text("pass\n", encoding="utf-8")

    failure = _invoke_failed_response(
        package,
        {
            "ok": False,
            "error": "RuntimeError",
            "message": "broken",
            "stage": "run",
            "frames": [_raw_frame("symptom", line=4, function="collect")],
        },
    )

    assert failure.frames == (
        InvocationFailureFrame("symptom", "worker.py", 4, "collect"),
    )
    assert failure.stage is None


@pytest.mark.parametrize(
    "frames",
    (
        None,
        {},
        [],
        (_raw_frame("symptom"),),
        [
            _raw_frame("upstream"),
            _raw_frame("caller", line=2),
            _raw_frame("symptom", line=3),
            _raw_frame("symptom", line=4),
        ],
        ["not-a-frame"],
        [{}],
        [{"role": "symptom", "path": "worker.py", "line": 1}],
        [dict(_raw_frame("symptom"), source="secret")],
    ),
)
def test_supervisor_drops_invalid_frame_schema_without_masking_failure(
    tmp_path: Path,
    frames: object,
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    (package / "worker.py").write_text("pass\n", encoding="utf-8")

    failure = _invoke_failed_response(
        package,
        {
            "ok": False,
            "error": "RuntimeError",
            "message": "authored validation failed",
            "frames": frames,
        },
        stage="prepare",
    )

    assert str(failure) == "PackageError: candidate execution failed"
    assert failure.frames == ()
    assert failure.stage == "prepare"


@pytest.mark.parametrize(
    "frame",
    (
        _raw_frame("symptom", path="/package/worker.py"),
        _raw_frame("symptom", path="../worker.py"),
        _raw_frame("symptom", path="nested//worker.py"),
        _raw_frame("symptom", path="missing.py"),
        _raw_frame("symptom", path="worker.txt"),
        _raw_frame("symptom", path="bad\nname.py"),
        _raw_frame("symptom", line=True),
        _raw_frame("symptom", line=0),
        _raw_frame("symptom", line=2_147_483_648),
        _raw_frame("symptom", function="bad\nname"),
        _raw_frame("symptom", function="f" * 257),
    ),
)
def test_supervisor_drops_unsafe_frame_fields(
    tmp_path: Path,
    frame: dict[str, object],
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    (package / "worker.py").write_text("pass\n", encoding="utf-8")

    failure = _invoke_failed_response(
        package,
        {
            "ok": False,
            "error": "RuntimeError",
            "message": "broken",
            "frames": [frame],
        },
    )

    assert failure.frames == ()


@pytest.mark.parametrize(
    "frames",
    (
        [_raw_frame("caller")],
        [_raw_frame("symptom"), _raw_frame("caller", line=2)],
        [_raw_frame("symptom"), _raw_frame("symptom", line=2)],
        [_raw_frame("caller"), _raw_frame("caller", line=2)],
        [_raw_frame("unknown")],
        [_raw_frame("caller"), _raw_frame("symptom")],
        [_raw_frame("upstream"), _raw_frame("symptom", line=2)],
        [
            _raw_frame("caller"),
            _raw_frame("caller", line=2),
            _raw_frame("symptom", line=3),
        ],
    ),
)
def test_supervisor_drops_invalid_roles_order_and_duplicate_frames(
    tmp_path: Path,
    frames: list[dict[str, object]],
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    (package / "worker.py").write_text("pass\n", encoding="utf-8")

    failure = _invoke_failed_response(
        package,
        {
            "ok": False,
            "error": "RuntimeError",
            "message": "broken",
            "frames": frames,
        },
    )

    assert failure.frames == ()


def test_supervisor_rejects_symlink_frame(tmp_path: Path) -> None:
    package = tmp_path / "package"
    package.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("pass\n", encoding="utf-8")
    (package / "linked.py").symlink_to(outside)

    assert (
        supervisor_module._parse_failure_frames(
            [_raw_frame("symptom", path="linked.py")],
            package_root=package,
            package_tree=PackageTree.from_entries(
                [PackageTreeEntry("linked.py", 0o100644, b"pass\n")]
            ),
        )
        == ()
    )


def test_supervisor_rejects_symlinked_parent_and_frozen_tree_mismatch(
    tmp_path: Path,
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "worker.py").write_text("pass\n", encoding="utf-8")
    (package / "nested").symlink_to(outside, target_is_directory=True)
    nested_tree = PackageTree.from_entries(
        [PackageTreeEntry("nested/worker.py", 0o100644, b"pass\n")]
    )

    assert (
        supervisor_module._parse_failure_frames(
            [_raw_frame("symptom", path="nested/worker.py")],
            package_root=package,
            package_tree=nested_tree,
        )
        == ()
    )

    plain = package / "plain.py"
    plain.write_text("pass\n", encoding="utf-8")
    assert (
        supervisor_module._parse_failure_frames(
            [_raw_frame("symptom", path="plain.py")],
            package_root=package,
            package_tree=nested_tree,
        )
        == ()
    )


def test_supervisor_accepts_exact_path_and_function_byte_limits(
    tmp_path: Path,
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    directory = "a" * 250
    max_path = "/".join((directory, directory, directory, directory, "b" * 17 + ".py"))
    target = package / max_path
    target.parent.mkdir(parents=True)
    target.write_text("pass\n", encoding="utf-8")
    max_function = "f" * 256

    frames = supervisor_module._parse_failure_frames(
        [_raw_frame("symptom", path=max_path, function=max_function)],
        package_root=package,
        package_tree=PackageTree.capture(package),
    )

    assert len(max_path.encode("utf-8")) == 1024
    assert frames == (InvocationFailureFrame("symptom", max_path, 1, max_function),)
    assert (
        supervisor_module._parse_failure_frames(
            [_raw_frame("symptom", path=max_path, function="f" * 257)],
            package_root=package,
            package_tree=PackageTree.capture(package),
        )
        == ()
    )

    too_long_path = "/".join(
        (directory, directory, directory, directory, "b" * 18 + ".py")
    )
    assert len(too_long_path.encode("utf-8")) == 1025
    with pytest.raises(ValueError, match="frame is invalid"):
        InvocationFailureFrame("symptom", too_long_path, 1, "run")


def test_invocation_failure_rewrap_preserves_frames_stage_and_database_codes() -> None:
    frames = (
        InvocationFailureFrame("upstream", "engine.py", 1, "trial"),
        InvocationFailureFrame("caller", "worker.py", 2, "load_items"),
        InvocationFailureFrame("symptom", "worker.py", 3, "run"),
    )
    original = InvocationFailed(
        "channel failed",
        frames=frames,
        stage="trial",
        error_code="sql_rejected",
        reason_code="positional_parameter_count_mismatch",
    )
    wrapped = InvocationFailed(
        f"{original}; stderr_categories=runtime_error",
        frames=original.frames,
        stage=original.stage,
        error_code=original.error_code,
        reason_code=original.reason_code,
    )

    assert wrapped.frames is frames
    assert wrapped.stage == "trial"
    assert wrapped.error_code == "sql_rejected"
    assert wrapped.reason_code == "positional_parameter_count_mismatch"


def test_command_rewrap_preserves_database_error_context(tmp_path: Path) -> None:
    package = tmp_path / "package"
    package.mkdir()
    (package / "worker.py").write_text("pass\n", encoding="utf-8")
    database_context = InvocationDatabaseErrorContext(
        origin="ctx.db.execute",
        error_kind="SyntaxError",
        sqlstate="42601",
        call_index=2,
        server_statement_position=41,
    )
    original = InvocationFailed(
        "SQL_SENTINEL",
        frames=(InvocationFailureFrame("symptom", "worker.py", 2, "run"),),
        error_code="database_error",
        database_context=database_context,
    )

    class Channel:
        def settimeout(self, _timeout: float) -> None:
            pass

    invocation = object.__new__(LinuxInvocation)
    invocation._authorization = SimpleNamespace(assert_active=lambda: None)
    invocation._control = Channel()
    invocation._sealed = False
    invocation._package = package
    invocation._contract = SimpleNamespace(tree=PackageTree.capture(package))
    invocation._output = None
    invocation._remaining = lambda: 1.0
    invocation._send = lambda _control, _message: None
    invocation._receive_result = lambda _control: (_ for _ in ()).throw(original)

    with pytest.raises(InvocationFailed) as captured:
        invocation._command({"op": "invoke"}, stage="trial")

    assert str(captured.value) == "DatabaseRpcError: database operation failed"
    assert captured.value.error_code == "database_error"
    assert captured.value.database_context is database_context
    assert captured.value.stage == "trial"
    assert "SQL_SENTINEL" not in str(captured.value)


@pytest.mark.parametrize(
    ("original_stage", "host_stage", "expected_stage"),
    ((None, "run", "run"), ("prepare", "trial", "prepare")),
)
def test_command_rewrap_preserves_frames_and_attributes_stage_from_host(
    tmp_path: Path,
    original_stage: str | None,
    host_stage: str,
    expected_stage: str,
) -> None:
    package = tmp_path / "package"
    package.mkdir()
    (package / "worker.py").write_text("pass\n", encoding="utf-8")
    frames = (InvocationFailureFrame("symptom", "worker.py", 2, "run"),)
    original = InvocationFailed(
        "channel failed",
        frames=frames,
        stage=original_stage,
        error_code="sql_rejected",
        reason_code="positional_parameter_count_mismatch",
    )

    class Channel:
        def settimeout(self, _timeout: float) -> None:
            pass

    def raise_original(_control: object) -> object:
        raise original

    invocation = object.__new__(LinuxInvocation)
    invocation._authorization = SimpleNamespace(assert_active=lambda: None)
    invocation._control = Channel()
    invocation._sealed = False
    invocation._package = package
    invocation._contract = SimpleNamespace(tree=PackageTree.capture(package))
    invocation._output = None
    invocation._remaining = lambda: 1.0
    invocation._send = lambda _control, _message: None
    invocation._receive_result = raise_original

    with pytest.raises(InvocationFailed) as captured:
        invocation._command({"op": "invoke"}, stage=host_stage)

    assert captured.value.frames is frames
    assert captured.value.stage == expected_stage
    assert captured.value.error_code == "sql_rejected"
    assert captured.value.reason_code == "positional_parameter_count_mismatch"
    assert captured.value.__cause__ is original


def test_public_invocation_methods_supply_only_host_known_stages() -> None:
    calls: list[tuple[object, str | None]] = []
    invocation = object.__new__(LinuxInvocation)

    def command(message: object, *, stage: str | None = None) -> str:
        calls.append((message, stage))
        return "result"

    invocation._command = command

    assert invocation.load() is invocation
    assert invocation.invoke(invocation, "prepare", object()) == "result"
    assert invocation.invoke(invocation, "trial", object()) == "result"
    assert invocation.invoke_router({"url": "https://example.test/"}) == "result"
    assert calls[:3] == [
        ({"op": "load"}, None),
        ({"op": "invoke", "entry": "prepare", "request": None}, "prepare"),
        ({"op": "invoke", "entry": "trial", "request": None}, "trial"),
    ]
    router_message, router_stage = calls[3]
    assert isinstance(router_message, dict)
    assert router_message["op"] == "invoke"
    assert router_message["entry"] == "run"
    assert router_stage == "run"


@pytest.mark.parametrize(
    "arguments",
    (
        ("unknown", "worker.py", 1, "run"),
        ("symptom", "/package/worker.py", 1, "run"),
        ("symptom", "../worker.py", 1, "run"),
        ("symptom", "worker.py", True, "run"),
        ("symptom", "worker.py", 0, "run"),
        ("symptom", "worker.py", 2_147_483_648, "run"),
        ("symptom", "worker.py", 1, "bad\nname"),
    ),
)
def test_invocation_failure_frame_cannot_represent_unsafe_metadata(
    arguments: tuple[object, object, object, object],
) -> None:
    with pytest.raises(ValueError, match="frame is invalid"):
        InvocationFailureFrame(*arguments)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "frames",
    (
        (InvocationFailureFrame("caller", "worker.py", 1, "run"),),
        (InvocationFailureFrame("upstream", "worker.py", 1, "run"),),
        (
            InvocationFailureFrame("upstream", "worker.py", 1, "run"),
            InvocationFailureFrame("symptom", "worker.py", 2, "run"),
        ),
        (
            InvocationFailureFrame("symptom", "worker.py", 1, "run"),
            InvocationFailureFrame("caller", "worker.py", 2, "run"),
        ),
        (
            InvocationFailureFrame("symptom", "worker.py", 1, "run"),
            InvocationFailureFrame("symptom", "worker.py", 2, "run"),
        ),
        (
            InvocationFailureFrame("caller", "worker.py", 1, "run"),
            InvocationFailureFrame("symptom", "worker.py", 1, "run"),
        ),
    ),
)
def test_invocation_failure_rejects_unsafe_frame_sequences(
    frames: tuple[InvocationFailureFrame, ...],
) -> None:
    with pytest.raises(ValueError, match="frame order|frames contain a duplicate"):
        InvocationFailed("broken", frames=frames)


def test_invocation_failure_rejects_invalid_frame_container_and_stage() -> None:
    with pytest.raises(TypeError, match="frames are invalid"):
        InvocationFailed("broken", frames=[])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="stage is invalid"):
        InvocationFailed("broken", stage="load")
    with pytest.raises(ValueError, match="error code is invalid"):
        InvocationFailed("broken", error_code="secret-derived-error")
    with pytest.raises(ValueError, match="error code is invalid"):
        InvocationFailed("broken", error_code=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="reason code is invalid"):
        InvocationFailed(
            "broken",
            error_code="database_error",
            reason_code="positional_parameter_count_mismatch",
        )
    with pytest.raises(ValueError, match="reason code is invalid"):
        InvocationFailed(
            "broken",
            error_code="sql_rejected",
            reason_code="secret-derived-reason",
        )
    with pytest.raises(ValueError, match="database context is invalid"):
        InvocationFailed(
            "broken",
            error_code="sql_rejected",
            database_context=InvocationDatabaseErrorContext(
                origin="ctx.db.execute",
                error_kind="SyntaxError",
                sqlstate="42601",
                call_index=1,
            ),
        )


@pytest.mark.parametrize(
    "arguments",
    (
        {
            "origin": "secret-origin",
            "error_kind": "SyntaxError",
            "sqlstate": "42601",
            "call_index": 1,
        },
        {
            "origin": "ctx.db.execute",
            "error_kind": "bad-kind",
            "sqlstate": "42601",
            "call_index": 1,
        },
        {
            "origin": "ctx.db.execute",
            "error_kind": "SyntaxError",
            "sqlstate": "42６01",
            "call_index": 1,
        },
        {
            "origin": "ctx.db.execute",
            "error_kind": "SyntaxError",
            "sqlstate": "42601",
            "call_index": True,
        },
        {
            "origin": "ctx.db.execute",
            "error_kind": "SyntaxError",
            "sqlstate": "42601",
            "call_index": 1,
            "server_statement_position": 0,
        },
    ),
)
def test_invocation_database_error_context_rejects_unsafe_metadata(
    arguments: dict[str, object],
) -> None:
    with pytest.raises(ValueError, match="database error context is invalid"):
        InvocationDatabaseErrorContext(**arguments)  # type: ignore[arg-type]


def test_invocation_failure_canonicalizes_database_message_at_construction() -> None:
    failure = InvocationFailed(
        "SELECT SQL_SENTINEL params=PARAM_SENTINEL value=VALUE_SENTINEL",
        error_code="sql_rejected",
        reason_code="positional_parameter_count_mismatch",
    )

    assert str(failure) == ("DatabaseRpcError: database statement is not permitted")

    database_failure = InvocationFailed(
        "SQL_SENTINEL PARAM_SENTINEL VALUE_SENTINEL",
        error_code="database_error",
        database_context=InvocationDatabaseErrorContext(
            origin="ctx.db.execute",
            error_kind="SyntaxError",
            sqlstate="42601",
            call_index=1,
            server_statement_position=9,
        ),
    )
    assert str(database_failure) == "DatabaseRpcError: database operation failed"
    assert "SENTINEL" not in str(database_failure)
