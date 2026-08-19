from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from aichiver.site_ai.authoring.agents.codex import permissions, telemetry, turn
from aichiver.site_ai.authoring.agents.codex.errors import CodexAgentTurnError
from aichiver.site_ai.authoring.agents.codex.policy import (
    SITE_AI_CODEX_DEFAULT_MODEL,
    SITE_AI_CODEX_DEFAULT_REASONING_EFFORT,
)
from aichiver.site_ai.authoring.agents.codex.turn import codex_agent_turn
from aichiver.site_ai.authoring.agents.lease import control_envelope_schema
from aichiver.site_ai.authoring.tools.catalog import (
    BUILD_DIRECT_TOOL_NAMES,
    BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
)
from tests.unit.site_ai.authoring.agents.codex.support import (
    _fake_run_factory,
    _valid_build_finish_envelope,
)


def test_launch_config_summary_tracks_exact_tool_names_and_rejects_unknown_profile(
    monkeypatch,
) -> None:
    kwargs = {
        "model": SITE_AI_CODEX_DEFAULT_MODEL,
        "reasoning_effort": SITE_AI_CODEX_DEFAULT_REASONING_EFFORT,
        "profile": None,
        "overrides": [],
        "mcp_env": None,
        "mcp_runtime_sha256": None,
        "sandbox": "read-only",
    }
    original = telemetry._launch_config_summary(
        **kwargs,
        capability_profile="fresh_authoring",
    )
    renamed_surface = (
        *BUILD_DIRECT_TOOL_NAMES[:-1],
        BUILD_DIRECT_TOOL_NAMES[-1] + "_renamed",
    )
    assert len(renamed_surface) == len(BUILD_DIRECT_TOOL_NAMES)
    monkeypatch.setattr(permissions, "BUILD_DIRECT_TOOL_NAMES", renamed_surface)

    renamed = telemetry._launch_config_summary(
        **kwargs,
        capability_profile="fresh_authoring",
    )

    assert renamed != original
    with pytest.raises(CodexAgentTurnError, match="capability profile is invalid"):
        telemetry._launch_config_summary(
            **kwargs,
            capability_profile="unknown",
        )


def test_codex_agent_turn_keeps_prompt_and_schema_metrics_on_invalid_envelope(
    monkeypatch,
    tmp_path,
) -> None:
    captured: dict = {}
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _fake_run_factory(
            captured,
            {
                "phase": "build",
                "action": "finish",
                "reason": "done",
                "payload_json": "{}",
            },
        ),
    )

    with pytest.raises(CodexAgentTurnError, match="invalid control envelope") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="author exactly",
            output_schema=control_envelope_schema(),
        )

    metrics = raised.value.metrics
    assert metrics["prompt_chars"] == len("author exactly")
    assert "prompt_sha256" not in metrics
    assert metrics["output_schema_bytes"] > 0
    assert "output_schema_sha256" not in metrics
    assert metrics["final_message_bytes"] > 0
    assert "final_message_sha256" not in metrics


@pytest.mark.parametrize("returncode", [0, 9])
def test_codex_agent_turn_never_exposes_raw_stderr_in_failures(
    monkeypatch,
    tmp_path,
    returncode: int,
) -> None:
    secret = "private-proxy.invalid:54321/private/repository"

    def fake_run(
        _argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        return SimpleNamespace(
            returncode=returncode,
            stdout="",
            stderr=f"network failure contained {secret}",
        )

    monkeypatch.setattr(turn, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError) as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="build autonomously",
            output_schema=control_envelope_schema(),
        )

    assert secret not in str(raised.value)
    assert secret not in json.dumps(raised.value.metrics, ensure_ascii=False)
    assert "stderr_categories=network" in str(raised.value)


@pytest.mark.parametrize(
    ("stderr", "expected"),
    (
        (
            "required MCP server aichiver failed to start: Permission denied",
            ["mcp_startup_failure", "required_mcp_unavailable", "permission_denied"],
        ),
        (
            "MCP transport closed: connect failed: Operation not permitted",
            ["mcp_transport_closed", "operation_not_permitted"],
        ),
        (
            "ModuleNotFoundError: No module named 'aichiver'",
            ["python_import_failure"],
        ),
        (
            "ImportError: cannot import name 'RequestBody' from 'aichiver.db.models'",
            ["python_import_failure"],
        ),
    ),
)
def test_stderr_telemetry_keeps_only_bounded_diagnostic_codes(
    stderr,
    expected,
) -> None:
    metrics = telemetry._stderr_telemetry(stderr)

    assert metrics["stderr_diagnostic_codes"] == expected
    assert stderr not in json.dumps(metrics)


def test_attempt_aggregation_counts_value_free_stderr_diagnostics() -> None:
    metrics = telemetry._aggregate_attempts(
        [
            {"stderr_diagnostic_codes": ["required_mcp_unavailable"]},
            {
                "stderr_diagnostic_codes": [
                    "required_mcp_unavailable",
                    "python_import_failure",
                ]
            },
        ]
    )

    assert metrics["stderr_diagnostic_code_counts"] == {
        "python_import_failure": 1,
        "required_mcp_unavailable": 2,
    }


@pytest.mark.parametrize(
    ("latest_usage", "expected_usage", "expected_model_invoked"),
    (
        (
            {
                "input_tokens": 100,
                "cached_input_tokens": 80,
                "output_tokens": 10,
                "reasoning_output_tokens": 2,
                "total_tokens": 110,
            },
            {
                "input_tokens": 0,
                "cached_input_tokens": 0,
                "output_tokens": 0,
                "reasoning_output_tokens": 0,
                "uncached_input_tokens": 0,
                "total_tokens": 0,
            },
            False,
        ),
        (
            {
                "input_tokens": 120,
                "cached_input_tokens": 90,
                "output_tokens": 15,
                "reasoning_output_tokens": 3,
                "total_tokens": 135,
            },
            {
                "input_tokens": 20,
                "cached_input_tokens": 10,
                "output_tokens": 5,
                "reasoning_output_tokens": 1,
                "uncached_input_tokens": 10,
                "total_tokens": 25,
            },
            True,
        ),
    ),
)
def test_resumed_turn_accounts_only_usage_after_its_cumulative_baseline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    latest_usage: dict[str, int],
    expected_usage: dict[str, int],
    expected_model_invoked: bool,
) -> None:
    baseline_usage = {
        "input_tokens": 100,
        "cached_input_tokens": 80,
        "output_tokens": 10,
        "reasoning_output_tokens": 2,
        "total_tokens": 110,
    }
    observed_usage = iter((baseline_usage, latest_usage))

    monkeypatch.setattr(
        telemetry,
        "codex_session_token_usage",
        lambda *_args, **_kwargs: next(observed_usage),
    )
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="required MCP server aichiver failed",
        ),
    )

    with pytest.raises(CodexAgentTurnError, match="failed") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session="00000000-0000-0000-0000-000000000001",
            prompt="continue",
            output_schema=control_envelope_schema(),
        )

    assert raised.value.metrics["usage"] == expected_usage
    assert raised.value.metrics["usage_accounting_complete"] is True
    assert raised.value.metrics["model_invoked"] is expected_model_invoked


def test_required_mcp_retry_rejects_permission_or_provider_evidence() -> None:
    baseline = {
        "returncode": 1,
        "stdout_present": False,
        "stdout_bytes": 0,
        "codex_session_store_scan_complete": True,
        "codex_session_store_changed": False,
        "event_count": 0,
        "tool_call_count": 0,
        "completed_item_count": 0,
        "filesystem_boundary_violation_count": 0,
        "usage": {},
        "stderr_category_counts": {"mcp": 1},
    }

    assert (
        telemetry._retryable_required_mcp_startup_failure(
            {
                **baseline,
                "stderr_diagnostic_codes": [
                    "required_mcp_unavailable",
                    "permission_denied",
                ],
            },
            session_id=None,
            final="",
        )
        is False
    )
    for nonempty_stdout in ("{", "startup diagnostic"):
        assert (
            telemetry._retryable_required_mcp_startup_failure(
                {
                    **baseline,
                    "stdout_present": True,
                    "stdout_bytes": len(nonempty_stdout.encode("utf-8")),
                    "stderr_diagnostic_codes": ["required_mcp_unavailable"],
                },
                session_id=None,
                final="",
            )
            is False
        )
    assert (
        telemetry._retryable_required_mcp_startup_failure(
            {
                **baseline,
                "stderr_category_counts": {"mcp": 1, "session": 1},
                "stderr_diagnostic_codes": ["required_mcp_unavailable"],
            },
            session_id=None,
            final="",
        )
        is True
    )
    for provider_category in ("model", "network", "schema"):
        assert (
            telemetry._retryable_required_mcp_startup_failure(
                {
                    **baseline,
                    "stderr_category_counts": {"mcp": 1, provider_category: 1},
                    "stderr_diagnostic_codes": ["required_mcp_unavailable"],
                },
                session_id=None,
                final="",
            )
            is False
        )
    assert (
        telemetry._retryable_required_mcp_startup_failure(
            {
                **baseline,
                "event_count": 1,
                "stderr_diagnostic_codes": ["required_mcp_unavailable"],
            },
            session_id=None,
            final="",
        )
        is False
    )


def test_session_store_snapshot_detects_an_empty_session_directory(
    tmp_path: Path,
) -> None:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    before = telemetry._codex_session_store_snapshot(codex_home)

    (codex_home / "sessions" / "empty-session").mkdir(parents=True)
    after = telemetry._codex_session_store_snapshot(codex_home)

    assert before is None
    assert after is not None
    assert before != after


def test_codex_agent_turn_records_usage_without_tool_payloads(
    monkeypatch, tmp_path
) -> None:
    captured: dict = {}
    stdout = "\n".join(
        [
            '{"type":"thread.started","thread_id":"sess-8"}',
            '{"type":"item.started","item":{"id":"x","type":"mcp_tool_call","tool":"call_tool"}}',
            '{"type":"item.completed","item":{"id":"x","type":"mcp_tool_call","tool":"call_tool","arguments":{"name":"read_generation_guide","arguments":{"topic":"secret"}}}}',
            '{"type":"turn.completed","usage":{"input_tokens":100,"cached_input_tokens":40,"output_tokens":20,"reasoning_output_tokens":5}}',
        ]
    )
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _fake_run_factory(
            captured,
            _valid_build_finish_envelope("x"),
            session_event=stdout,
        ),
    )

    result = codex_agent_turn(
        phase="build",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
    )

    assert result.metrics["usage"] == {
        "cached_input_tokens": 40,
        "input_tokens": 100,
        "output_tokens": 20,
        "reasoning_output_tokens": 5,
        "uncached_input_tokens": 60,
        "total_tokens": 120,
    }
    assert result.metrics["completed_item_count"] == 1
    assert result.metrics["completed_item_type_counts"] == {"mcp_tool_call": 1}
    assert result.metrics["completed_agent_message_item_count"] == 0
    assert result.metrics["tool_call_count"] == 1
    assert result.metrics["tool_name_counts"] == {"read_generation_guide": 1}
    assert "prompt_sha256" not in result.metrics
    assert "launch_config_fingerprint_sha256" not in result.metrics
    assert result.metrics["launch_config"]["model"] == SITE_AI_CODEX_DEFAULT_MODEL
    assert "model_response_count" not in result.metrics
    assert "secret" not in json.dumps(result.metrics)


def test_codex_agent_turn_parses_stringified_meta_tool_arguments(
    monkeypatch, tmp_path
) -> None:
    captured: dict = {}
    stdout = "\n".join(
        [
            '{"type":"thread.started","thread_id":"sess-9"}',
            '{"type":"item.completed","item":{"id":"x","type":"mcp_tool_call","tool":"call_tool",'
            '"arguments":"{\\"name\\":\\"read_generation_guide\\",\\"arguments\\":{\\"topic\\":\\"index\\"}}"}}',
            '{"type":"turn.completed","usage":{"input_tokens":1,"output_tokens":1}}',
        ]
    )
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _fake_run_factory(
            captured,
            _valid_build_finish_envelope("x"),
            session_event=stdout,
        ),
    )

    result = codex_agent_turn(
        phase="build",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
    )

    assert result.metrics["tool_name_counts"] == {"read_generation_guide": 1}


def test_codex_agent_turn_records_direct_build_evidence_tool(
    monkeypatch, tmp_path
) -> None:
    captured: dict = {}
    stdout = "\n".join(
        [
            '{"type":"thread.started","thread_id":"sess-10"}',
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "x",
                        "type": "mcp_tool_call",
                        "tool": BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
                        "arguments": {},
                        "result": {"isError": False},
                    },
                }
            ),
            '{"type":"turn.completed","usage":{"input_tokens":1,"output_tokens":1}}',
        ]
    )
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _fake_run_factory(
            captured,
            _valid_build_finish_envelope("x"),
            session_event=stdout,
        ),
    )

    result = codex_agent_turn(
        phase="build",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
    )

    assert result.metrics["tool_call_count"] == 1
    assert result.metrics["tool_name_counts"] == {BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME: 1}
    assert result.metrics["tool_error_name_counts"] == {}


def test_codex_agent_turn_marks_protocol_level_tool_errors(
    monkeypatch, tmp_path
) -> None:
    captured: dict = {}
    stdout = "\n".join(
        [
            '{"type":"thread.started","thread_id":"sess-11"}',
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "x",
                        "type": "mcp_tool_call",
                        "tool": BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
                        "arguments": {},
                        "result": {"isError": True},
                    },
                }
            ),
            '{"type":"turn.completed","usage":{"input_tokens":1,"output_tokens":1}}',
        ]
    )
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _fake_run_factory(
            captured,
            _valid_build_finish_envelope("x"),
            session_event=stdout,
        ),
    )

    result = codex_agent_turn(
        phase="build",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
    )

    assert result.metrics["tool_name_counts"] == {BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME: 1}
    assert result.metrics["tool_error_name_counts"] == {
        BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME: 1
    }


def test_codex_attempt_aggregation_preserves_exact_completed_item_counts() -> None:
    attempts = [
        {
            "kind": "resume",
            "elapsed_seconds": 1.5,
            "event_count": 4,
            "event_type_counts": {"item.completed": 2, "turn.completed": 1},
            "completed_item_count": 2,
            "completed_item_type_counts": {
                "agent_message": 1,
                "mcp_tool_call": 1,
            },
            "completed_agent_message_item_count": 1,
            "tool_call_count": 1,
            "tool_name_counts": {"inspect_apex_evidence": 1},
            "tool_error_name_counts": {},
            "usage": {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12},
        },
        {
            "kind": "initial",
            "elapsed_seconds": 2.0,
            "event_count": 5,
            "event_type_counts": {"item.completed": 3, "turn.completed": 1},
            "completed_item_count": 3,
            "completed_item_type_counts": {
                "agent_message": 2,
                "file_change": 1,
            },
            "completed_agent_message_item_count": 2,
            "tool_call_count": 1,
            "tool_name_counts": {"file_change": 1},
            "tool_error_name_counts": {},
            "usage": {
                "cached_input_tokens": 4,
                "input_tokens": 20,
                "output_tokens": 3,
                "total_tokens": 23,
            },
        },
    ]

    metrics = telemetry._aggregate_attempts(attempts)

    assert metrics["event_count"] == 9
    assert metrics["event_type_counts"] == {
        "item.completed": 5,
        "turn.completed": 2,
    }
    assert metrics["completed_item_count"] == 5
    assert metrics["completed_item_type_counts"] == {
        "agent_message": 3,
        "file_change": 1,
        "mcp_tool_call": 1,
    }
    assert metrics["completed_agent_message_item_count"] == 3
    assert metrics["usage"] == {
        "cached_input_tokens": 4,
        "input_tokens": 30,
        "output_tokens": 5,
        "uncached_input_tokens": 26,
        "total_tokens": 35,
    }


def test_codex_attempt_aggregation_deduplicates_cumulative_session_usage() -> None:
    attempts = [
        {
            "_usage_session_group": 1,
            "usage": {
                "cached_input_tokens": 4,
                "input_tokens": 10,
                "output_tokens": 2,
                "total_tokens": 12,
            },
        },
        {
            "_usage_session_group": 1,
            "usage_scope": "session_cumulative",
            "usage": {
                "cached_input_tokens": 10,
                "input_tokens": 25,
                "output_tokens": 4,
                "total_tokens": 29,
            },
        },
        {
            "_usage_session_group": 2,
            "usage_scope": "session_cumulative",
            "usage": {
                "cached_input_tokens": 20,
                "input_tokens": 30,
                "output_tokens": 5,
                "total_tokens": 35,
            },
        },
    ]

    metrics = telemetry._aggregate_attempts(attempts)

    assert metrics["usage"] == {
        "cached_input_tokens": 30,
        "input_tokens": 55,
        "output_tokens": 9,
        "uncached_input_tokens": 25,
        "total_tokens": 64,
    }
