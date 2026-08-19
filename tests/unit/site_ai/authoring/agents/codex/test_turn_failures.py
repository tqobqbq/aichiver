from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from aichiver.site_ai.authoring.agents.codex import turn
from aichiver.site_ai.authoring.agents.codex.errors import CodexAgentTurnError
from aichiver.site_ai.authoring.agents.codex.turn import codex_agent_turn
from aichiver.site_ai.authoring.agents.lease import control_envelope_schema
from tests.unit.site_ai.authoring.agents.codex.support import (
    _append_unified_exec_rollout,
    _valid_build_finish_envelope,
)


def test_codex_agent_turn_does_not_accept_failed_attempt_envelope(
    monkeypatch,
    tmp_path,
) -> None:
    captured: list[list[str]] = []

    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        captured.append(argv)
        out = Path(argv[argv.index("--output-last-message") + 1])
        out.write_text(
            json.dumps(_valid_build_finish_envelope("stale")),
            encoding="utf-8",
        )
        return SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="unknown configuration field `old_option`",
        )

    monkeypatch.setattr(turn, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError, match="failed") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=None,
            prompt="explore",
            output_schema=control_envelope_schema(),
        )

    assert len(captured) == 1
    assert raised.value.metrics["final_message_bytes"] > 0


def test_codex_agent_turn_does_not_retry_after_boundary_violation(
    monkeypatch,
    tmp_path,
) -> None:
    captured: list[list[str]] = []

    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        captured.append(argv)
        return SimpleNamespace(
            returncode=0,
            stdout="\n".join(
                [
                    '{"type":"thread.started","thread_id":"sess-7"}',
                    json.dumps(
                        {
                            "type": "item.completed",
                            "item": {
                                "id": "unsafe-command",
                                "type": "command_execution",
                                "command": "cat ../private-evaluation.json",
                            },
                        }
                    ),
                ]
            ),
            stderr="",
        )

    monkeypatch.setattr(turn, "run_process_tree", fake_run)

    with pytest.raises(
        CodexAgentTurnError, match="filesystem reference boundary"
    ) as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session="sess-7",
            prompt="continue",
            output_schema=control_envelope_schema(),
            allow_incomplete_resume=True,
        )

    assert len(captured) == 1
    assert raised.value.metrics["same_session_continuation_count"] == 0


def test_codex_agent_turn_wraps_timeout_with_partial_telemetry(
    monkeypatch, tmp_path
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-codex-home"
    rollout_dir = codex_home / "sessions" / "2026" / "07" / "21"
    rollout_dir.mkdir(parents=True)
    rollout_path = rollout_dir / f"rollout-2026-07-21T20-26-24-{session_id}.jsonl"
    rollout_path.write_text(
        "\n".join(
            (
                json.dumps(
                    {
                        "type": "response_item",
                        "payload": {"text": "private-session-prompt"},
                    }
                ),
                json.dumps(
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "info": {
                                "total_token_usage": {
                                    "input_tokens": 3779389,
                                    "cached_input_tokens": 3387136,
                                    "output_tokens": 20607,
                                    "reasoning_output_tokens": 12951,
                                    "total_tokens": 3799996,
                                }
                            },
                        },
                    }
                ),
            )
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    output = (
        f'{{"type":"thread.started","thread_id":"{session_id}"}}\n'
        '{"type":"turn.started"}\n'
    )

    def timeout_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        _append_unified_exec_rollout(rollout_path, "timeout-tail")
        raise subprocess.TimeoutExpired(argv, timeout, output=output)

    monkeypatch.setattr(turn, "run_process_tree", timeout_run)

    with pytest.raises(CodexAgentTurnError, match="timed out") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="author",
            output_schema=control_envelope_schema(),
            timeout=0.01,
            codex_home=codex_home,
        )

    metrics = raised.value.metrics
    assert metrics["model_invoked"] is True
    assert metrics["usage"] == {
        "cached_input_tokens": 3387136,
        "input_tokens": 3779389,
        "output_tokens": 20607,
        "reasoning_output_tokens": 12951,
        "uncached_input_tokens": 392253,
        "total_tokens": 3799996,
    }
    assert metrics["attempts"][0]["timed_out"] is True
    assert metrics["attempts"][0]["usage_source"] == "host_session_rollout"
    assert metrics["stream_budget"]["observed"]["exec_attempts"] == 1
    assert metrics["timed_out"] is True
    assert raised.value.timed_out is True
    assert metrics["unified_exec_enabled"] is True
    assert "output_schema_sha256" not in metrics
    encoded_metrics = json.dumps(metrics)
    assert session_id not in encoded_metrics
    assert str(codex_home) not in encoded_metrics
    assert "private-session-prompt" not in encoded_metrics
