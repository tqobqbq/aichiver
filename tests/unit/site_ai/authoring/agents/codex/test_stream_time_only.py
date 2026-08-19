from __future__ import annotations

import json
from pathlib import Path

import pytest

from aichiver.site_ai.authoring.agents.codex import stream_budget, turn
from aichiver.site_ai.authoring.agents.codex.errors import CodexAgentTurnError
from aichiver.site_ai.authoring.agents.codex.turn import codex_agent_turn
from aichiver.site_ai.authoring.agents.lease import control_envelope_schema
from tests.unit.site_ai.authoring.agents.codex.support import (
    _append_token_usage_rollout,
    _append_unified_exec_rollout,
    _streaming_run,
    _write_safe_rollout,
)


def test_codex_stream_tool_budget_persists_across_host_validation_resume(
    monkeypatch,
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-stream-resume-home"
    codex_home.mkdir()
    _write_safe_rollout(codex_home, session_id)
    monkeypatch.setenv(
        stream_budget.SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS_ENV,
        "2",
    )
    envelope = {
        "action": "finish",
        "reason": "one",
        "payload_json": "{}",
    }
    first_events = [
        {"type": "thread.started", "thread_id": session_id},
        {
            "type": "item.completed",
            "item": {"id": "tool-1", "type": "mcp_tool_call", "name": "one"},
        },
    ]
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _streaming_run(first_events, envelope=envelope),
    )
    first = codex_agent_turn(
        phase="build",
        sandbox="read-only",
        cwd=tmp_path,
        resume_session=None,
        prompt="explore",
        output_schema=control_envelope_schema(),
        codex_home=codex_home,
    )
    assert first.metrics["stream_budget"]["observed"]["completed_tool_calls"] == 1

    second_events = [
        {"type": "thread.started", "thread_id": session_id},
        {
            "type": "item.completed",
            "item": {"id": "tool-2", "type": "mcp_tool_call", "name": "two"},
        },
    ]
    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _streaming_run(second_events),
    )
    with pytest.raises(CodexAgentTurnError) as raised:
        codex_agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=tmp_path,
            resume_session=session_id,
            prompt="continue",
            output_schema=control_envelope_schema(),
            codex_home=codex_home,
        )

    budget = raised.value.metrics["stream_budget"]
    assert budget["exhausted_limit"] == "completed_tool_calls"
    assert budget["observed"]["completed_tool_calls"] == 2
    persisted = (
        codex_home / stream_budget.SITE_AI_CODEX_STREAM_BUDGET_STATE
    ).read_text(encoding="utf-8")
    assert session_id not in persisted


def test_time_only_stream_watchdog_keeps_usage_as_telemetry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv(
        "AICHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    monkeypatch.setenv(
        stream_budget.SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS_ENV,
        "1",
    )
    monkeypatch.setenv(
        stream_budget.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        "not-a-timeout",
    )
    status = stream_budget.site_ai_codex_stream_budget_status()
    assert status["configured"] is True
    assert status["enforcement_mode"] == "telemetry_only"
    assert status["substantive_progress_timeout_seconds"] is None
    assert status["idle_after_progress_timeout_seconds"] is None

    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        status,
        codex_home=codex_home,
    )
    watchdog.begin_attempt(None)
    watchdog.mark_observer_attached()
    for index in range(3):
        watchdog.observe(
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": f"tool-{index}",
                        "type": "mcp_tool_call",
                    },
                }
            )
        )
    watchdog.poll()
    snapshot = watchdog.snapshot()
    assert snapshot["observed"]["completed_tool_calls"] == 3
    assert snapshot["exhausted"] is False
    assert snapshot["stop_reason"] == "within_budget"
    assert snapshot["exec_attempt_budget"]["limit"] is None
    for index in range(
        stream_budget.SITE_AI_CODEX_STREAM_MAX_TRACKED_EXEC_ATTEMPTS + 1
    ):
        watchdog._record_exec_attempt(
            "a" * 64,
            {"call_id": f"exec-{index}"},
            enforce=True,
        )
    truncated = watchdog.snapshot()
    assert truncated["exhausted"] is False
    assert truncated["stop_reason"] == "telemetry_incomplete"
    assert truncated["exec_attempt_budget"]["telemetry_truncated"] is True
    assert not (codex_home / stream_budget.SITE_AI_CODEX_STREAM_BUDGET_STATE).exists()


def test_time_only_resumed_watchdog_reports_only_invocation_delta(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv(
        "AICHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path / "codex-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    _append_token_usage_rollout(
        rollout,
        input_tokens=90,
        cached_input_tokens=0,
        output_tokens=10,
    )
    _append_unified_exec_rollout(rollout, "previous-invocation")
    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        stream_budget.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )

    watchdog.begin_attempt(session_id)
    _append_token_usage_rollout(
        rollout,
        input_tokens=135,
        cached_input_tokens=0,
        output_tokens=15,
    )
    _append_unified_exec_rollout(rollout, "current-invocation")
    watchdog.observe(
        json.dumps(
            {
                "type": "item.completed",
                "item": {"id": "current-tool", "type": "mcp_tool_call"},
            }
        )
    )
    watchdog.refresh()

    snapshot = watchdog.snapshot()
    assert snapshot["usage_accounting_complete"] is True
    assert snapshot["observed"] == {
        "completed_tool_calls": 1,
        "exec_attempts": 1,
        "cumulative_total_tokens": 50,
        "uncached_input_plus_output_tokens": 50,
    }
    assert snapshot["exec_attempt_budget"]["observed"] == 1


def test_time_only_internal_resume_does_not_reset_invocation_baseline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv(
        "AICHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path / "codex-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    _append_token_usage_rollout(
        rollout,
        input_tokens=90,
        cached_input_tokens=0,
        output_tokens=10,
    )
    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        stream_budget.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )

    watchdog.begin_attempt(session_id)
    _append_token_usage_rollout(
        rollout,
        input_tokens=135,
        cached_input_tokens=0,
        output_tokens=15,
    )
    watchdog.refresh()
    assert watchdog.snapshot()["observed"]["cumulative_total_tokens"] == 50

    watchdog.begin_attempt(session_id)
    assert watchdog.snapshot()["observed"]["cumulative_total_tokens"] == 50
    _append_token_usage_rollout(
        rollout,
        input_tokens=162,
        cached_input_tokens=0,
        output_tokens=18,
    )
    watchdog.refresh()
    assert watchdog.snapshot()["observed"]["cumulative_total_tokens"] == 80


def test_time_only_fresh_watchdog_reports_full_invocation_usage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv(
        "AICHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path / "codex-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    _append_token_usage_rollout(
        rollout,
        input_tokens=90,
        cached_input_tokens=0,
        output_tokens=10,
    )
    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        stream_budget.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )

    watchdog.begin_attempt(None)
    watchdog.observe(json.dumps({"type": "thread.started", "thread_id": session_id}))

    snapshot = watchdog.snapshot()
    assert snapshot["usage_accounting_complete"] is True
    assert snapshot["observed"]["cumulative_total_tokens"] == 100
    assert snapshot["observed"]["uncached_input_plus_output_tokens"] == 100


def test_time_only_watchdog_fails_closed_on_non_monotonic_usage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv(
        "AICHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path / "codex-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    _append_token_usage_rollout(
        rollout,
        input_tokens=90,
        cached_input_tokens=0,
        output_tokens=10,
    )
    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        stream_budget.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )

    watchdog.begin_attempt(session_id)
    _append_token_usage_rollout(
        rollout,
        input_tokens=80,
        cached_input_tokens=0,
        output_tokens=10,
    )
    watchdog.refresh()

    snapshot = watchdog.snapshot()
    assert snapshot["usage_accounting_complete"] is False
    assert snapshot["usage_accounting_error"] == "non_monotonic"
    assert snapshot["observed"]["cumulative_total_tokens"] == 0
    assert snapshot["exhausted"] is False
    assert snapshot["stop_reason"] == "telemetry_incomplete"


@pytest.mark.parametrize(
    "usage",
    (
        {"input_tokens": 10, "output_tokens": 1},
        {
            "input_tokens": 10,
            "cached_input_tokens": 0,
            "output_tokens": -1,
        },
    ),
    ids=("incomplete", "negative"),
)
def test_time_only_watchdog_fails_closed_on_invalid_usage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    usage: dict[str, int],
) -> None:
    monkeypatch.setenv(
        "AICHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path / "codex-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    with rollout.open("a", encoding="utf-8") as stream:
        stream.write(
            json.dumps(
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {"total_token_usage": usage},
                    },
                },
                separators=(",", ":"),
            )
            + "\n"
        )
    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        stream_budget.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )

    watchdog.begin_attempt(session_id)

    snapshot = watchdog.snapshot()
    assert snapshot["usage_accounting_complete"] is False
    assert snapshot["usage_accounting_error"] == "invalid"
    assert snapshot["stop_reason"] == "telemetry_incomplete"


def test_two_time_only_outer_invocations_do_not_repeat_session_usage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv(
        "AICHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path / "codex-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    _append_token_usage_rollout(
        rollout,
        input_tokens=90,
        cached_input_tokens=0,
        output_tokens=10,
    )
    status = stream_budget.site_ai_codex_stream_budget_status()

    fresh = stream_budget._CodexStreamBudgetWatchdog(
        status,
        codex_home=codex_home,
    )
    fresh.begin_attempt(None)
    fresh.observe(json.dumps({"type": "thread.started", "thread_id": session_id}))
    first_total = fresh.snapshot()["observed"]["cumulative_total_tokens"]

    resumed = stream_budget._CodexStreamBudgetWatchdog(
        status,
        codex_home=codex_home,
    )
    resumed.begin_attempt(session_id)
    _append_token_usage_rollout(
        rollout,
        input_tokens=135,
        cached_input_tokens=0,
        output_tokens=15,
    )
    resumed.refresh()
    second_total = resumed.snapshot()["observed"]["cumulative_total_tokens"]

    assert (first_total, second_total) == (100, 50)
    assert first_total + second_total == 150
