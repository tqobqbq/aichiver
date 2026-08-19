from __future__ import annotations

import json

import pytest

from aichiver.site_ai.authoring.agents.codex import stream_budget, turn
from aichiver.site_ai.authoring.agents.codex import errors
from aichiver.site_ai.authoring.agents.codex.errors import CodexAgentTurnError
from aichiver.site_ai.authoring.agents.codex.turn import codex_agent_turn
from aichiver.site_ai.authoring.agents.lease import control_envelope_schema
from tests.unit.site_ai.authoring.agents.codex.support import (
    _streaming_run,
    _write_safe_rollout,
)


def test_provider_stall_reconciles_final_rollout_usage_before_reporting(
    monkeypatch,
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-stalled-usage-home"
    rollout = _write_safe_rollout(codex_home, session_id)

    def token_event(input_tokens, cached_input_tokens, output_tokens):
        return {
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {
                        "input_tokens": input_tokens,
                        "cached_input_tokens": cached_input_tokens,
                        "output_tokens": output_tokens,
                        "reasoning_output_tokens": 1,
                    }
                },
            },
        }

    with rollout.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(token_event(79_000, 51_456, 956)) + "\n")

    def stalled_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        assert stdout_line_observer is not None
        lines = [
            json.dumps({"type": "thread.started", "thread_id": session_id}) + "\n",
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"id": "message-1", "type": "agent_message"},
                }
            )
            + "\n",
        ]
        for line in lines:
            stdout_line_observer(line)
        with rollout.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(token_event(112_674, 76_800, 966)) + "\n")
        error = errors._CodexStreamProgressTimeout(
            "idle_after_progress",
            stream_budget.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS,
        )
        error.output = "".join(lines)
        error.stderr = ""
        raise error

    monkeypatch.setattr(turn, "run_process_tree", stalled_run)

    with pytest.raises(CodexAgentTurnError, match="provider stalled") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="build",
            output_schema=control_envelope_schema(),
            codex_home=codex_home,
        )

    metrics = raised.value.metrics
    assert metrics["progress_timeout_stage"] == "idle_after_progress"
    assert metrics["progress_timeout_seconds"] == 600.0
    assert metrics["attempts"][0]["progress_timeout_seconds"] == 600.0
    assert metrics["stream_budget"]["substantive_progress_timeout_seconds"] == 300.0
    assert metrics["stream_budget"]["idle_after_progress_timeout_seconds"] == 600.0
    assert metrics["usage"]["total_tokens"] == 113_640
    observed = metrics["stream_budget"]["observed"]
    assert observed["cumulative_total_tokens"] == 113_640
    assert observed["uncached_input_plus_output_tokens"] == 36_840


def test_stream_budget_does_not_treat_cli_file_change_path_as_model_visible(
    monkeypatch,
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-stream-file-home"
    codex_home.mkdir()
    _write_safe_rollout(codex_home, session_id)
    private_root = tmp_path.parent / "private-artifacts"
    monkeypatch.setenv("AICHIVER_LOCAL_ARTIFACT_ROOT", str(private_root))
    monkeypatch.setenv(
        stream_budget.SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS_ENV,
        "2",
    )
    events = [
        {"type": "thread.started", "thread_id": session_id},
        {
            "type": "item.completed",
            "item": {
                "id": "patch-1",
                "type": "file_change",
                "changes": [
                    {
                        "path": str(private_root / "secrets.json"),
                        "kind": "update",
                    }
                ],
            },
        },
        {
            "type": "item.completed",
            "item": {"id": "tool-2", "type": "mcp_tool_call", "name": "two"},
        },
    ]
    monkeypatch.setattr(turn, "run_process_tree", _streaming_run(events))

    with pytest.raises(CodexAgentTurnError, match="stream budget exhausted") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
            codex_home=codex_home,
        )

    assert raised.value.budget_exhausted is True
    audit = raised.value.metrics["model_visible_leakage_audit"]
    assert audit["passed"] is True
    assert audit["category_counts"] == {}


@pytest.mark.parametrize(
    ("limit_name", "limit_env", "limit_value", "expected_observed"),
    (
        (
            "cumulative_total_tokens",
            stream_budget.SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS_ENV,
            100,
            110,
        ),
        (
            "uncached_input_plus_output_tokens",
            stream_budget.SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS_ENV,
            30,
            30,
        ),
    ),
)
def test_codex_agent_turn_stream_watchdog_tails_isolated_rollout_token_count(
    monkeypatch,
    tmp_path,
    limit_name,
    limit_env,
    limit_value,
    expected_observed,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-{limit_name}-home"
    rollout = _write_safe_rollout(codex_home, session_id)

    def token_event(input_tokens, cached_input_tokens, output_tokens):
        return {
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {
                        "input_tokens": input_tokens,
                        "cached_input_tokens": cached_input_tokens,
                        "output_tokens": output_tokens,
                        "reasoning_output_tokens": 1,
                    }
                },
            },
        }

    with rollout.open("a", encoding="utf-8") as stream:
        stream.write(
            json.dumps(token_event(20, 15, 5), separators=(",", ":")) + "\n",
        )
    monkeypatch.setenv(limit_env, str(limit_value))
    if limit_name == "cumulative_total_tokens":
        monkeypatch.setenv(
            stream_budget.SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS_ENV,
            "1000",
        )
    else:
        monkeypatch.setenv(
            stream_budget.SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS_ENV,
            "1000",
        )

    def append_rollout(index):
        if index != 1:
            return
        with rollout.open("a", encoding="utf-8") as stream:
            stream.write(
                json.dumps(token_event(100, 80, 10), separators=(",", ":")) + "\n"
            )

    events = [
        {"type": "thread.started", "thread_id": session_id},
        {
            "type": "item.completed",
            "item": {"id": "message-1", "type": "agent_message", "text": "working"},
        },
    ]
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _streaming_run(events, before_event=append_rollout),
    )

    with pytest.raises(CodexAgentTurnError, match="stream budget exhausted") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=session_id,
            prompt="build",
            output_schema=control_envelope_schema(),
            codex_home=codex_home,
        )

    stream_metrics = raised.value.metrics["stream_budget"]
    assert stream_metrics["observer_attached"] is True
    assert stream_metrics["exhausted_limit"] == limit_name
    assert stream_metrics["observed"][limit_name] == expected_observed
    assert raised.value.metrics["usage"] == {
        "cached_input_tokens": 65,
        "input_tokens": 80,
        "output_tokens": 5,
        "reasoning_output_tokens": 0,
        "uncached_input_tokens": 15,
        "total_tokens": 85,
    }
