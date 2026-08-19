from __future__ import annotations

import json
import os

import pytest

from aichiver.site_ai.authoring.agents.codex import stream_budget, turn
from aichiver.site_ai.authoring.agents.codex import errors
from aichiver.site_ai.authoring.agents.codex.errors import CodexAgentTurnError
from aichiver.site_ai.authoring.agents.codex.turn import codex_agent_turn
from aichiver.site_ai.authoring.agents.lease import control_envelope_schema
from tests.unit.site_ai.authoring.agents.codex.support import (
    _append_unified_exec_rollout,
    _streaming_run,
    _write_safe_rollout,
)


def test_codex_stream_tool_event_limit_accepts_projector_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        stream_budget.SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS_ENV,
        "256",
    )

    status = stream_budget.site_ai_codex_stream_budget_status()

    assert status["configured"] is True
    assert status["limits"]["completed_tool_calls"] == 256


@pytest.mark.parametrize("raw_limit", ["257", "true", "9" * 1000])
def test_codex_stream_tool_event_limit_rejects_unprojectable_values_without_echo(
    monkeypatch: pytest.MonkeyPatch,
    raw_limit: str,
) -> None:
    monkeypatch.setenv(
        stream_budget.SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS_ENV,
        raw_limit,
    )

    status = stream_budget.site_ai_codex_stream_budget_status()

    assert status["configured"] is False
    assert "completed_tool_calls" in status["invalid_fields"]
    assert "completed_tool_calls" not in status["limits"]
    assert raw_limit not in str(status)
    with pytest.raises(
        CodexAgentTurnError,
        match="stream budget is not ready: completed_tool_calls",
    ) as captured:
        stream_budget._validated_stream_budget()
    assert raw_limit not in str(captured.value)


def test_stream_watchdog_counts_failed_unified_exec_before_mcp_dispatch(
    monkeypatch,
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-failed-exec-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    monkeypatch.setenv(
        stream_budget.SITE_AI_CODEX_STREAM_MAX_EXEC_ATTEMPTS_ENV,
        "4",
    )
    for index in range(3):
        _append_unified_exec_rollout(rollout, f"failed-{index}")

    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        stream_budget.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )
    watchdog.begin_attempt(session_id)
    snapshot = watchdog.snapshot()

    assert snapshot["observed"]["exec_attempts"] == 3
    assert snapshot["observed"]["completed_tool_calls"] == 0
    assert snapshot["exec_attempt_budget"] == {
        "profile": "aichiver-codex-exec-attempt-budget-v1",
        "observer_attached": True,
        "scan_complete": True,
        "scan_error": None,
        "limit": 4,
        "observed": 3,
        "exhausted": False,
    }
    watchdog.checkpoint()
    persisted = (
        codex_home / stream_budget.SITE_AI_CODEX_STREAM_BUDGET_STATE
    ).read_text(encoding="utf-8")
    assert "failed-0" not in persisted
    assert "host-visible code" not in persisted


def test_stream_watchdog_keeps_parallel_exec_separate_from_nested_mcp_calls(
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-parallel-exec-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    _append_unified_exec_rollout(rollout, "parallel", failed=False)
    with rollout.open("a", encoding="utf-8") as stream:
        for index in range(8):
            stream.write(
                json.dumps(
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "mcp_tool_call_end",
                            "invocation": {"tool": f"tool-{index}"},
                            "result": {"Ok": {"status": "ok"}},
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

    assert watchdog.snapshot()["observed"] == {
        "completed_tool_calls": 0,
        "exec_attempts": 1,
        "cumulative_total_tokens": 0,
        "uncached_input_plus_output_tokens": 0,
    }


def test_stream_watchdog_reconciles_exec_tail_and_resume_deduplicates(
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-exec-tail-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    configuration = stream_budget.site_ai_codex_stream_budget_status()
    first = stream_budget._CodexStreamBudgetWatchdog(
        configuration,
        codex_home=codex_home,
    )
    first.begin_attempt(session_id)
    _append_unified_exec_rollout(rollout, "tail")
    first.reconcile_terminated_attempt(session_id)
    first.checkpoint()
    assert first.snapshot()["observed"]["exec_attempts"] == 1

    resumed = stream_budget._CodexStreamBudgetWatchdog(
        configuration,
        codex_home=codex_home,
    )
    resumed.begin_attempt(session_id)
    assert resumed.snapshot()["observed"]["exec_attempts"] == 1


def test_stream_watchdog_fails_closed_on_malformed_rollout(tmp_path) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-bad-exec-rollout-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    with rollout.open("ab") as stream:
        stream.write(b"{malformed}\n")
    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        stream_budget.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )

    with pytest.raises(
        errors._CodexStreamBudgetExceeded,
        match="exec_attempt_observation",
    ):
        watchdog.begin_attempt(session_id)

    snapshot = watchdog.snapshot()
    assert snapshot["exec_attempt_budget"]["scan_complete"] is False
    assert snapshot["exec_attempt_budget"]["scan_error"] == "malformed"
    assert snapshot["stop_reason"] == "usage_unavailable"


def test_stream_watchdog_fails_closed_when_terminal_rollout_is_missing(
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-missing-rollout-home"
    codex_home.mkdir()
    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        stream_budget.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )

    watchdog.begin_attempt(session_id)
    with pytest.raises(
        errors._CodexStreamBudgetExceeded,
        match="exec_attempt_observation",
    ):
        watchdog.refresh()

    snapshot = watchdog.snapshot()
    assert snapshot["exec_attempt_budget"]["scan_complete"] is False
    assert snapshot["exec_attempt_budget"]["scan_error"] == "missing"
    assert snapshot["exhausted_limit"] == "exec_attempt_observation"
    assert snapshot["stop_reason"] == "usage_unavailable"


def test_stream_watchdog_fails_closed_when_terminal_rollout_disappears(
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-removed-rollout-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        stream_budget.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )

    watchdog.begin_attempt(session_id)
    rollout.unlink()
    watchdog.reconcile_terminated_attempt(session_id)

    snapshot = watchdog.snapshot()
    assert snapshot["exec_attempt_budget"]["scan_complete"] is False
    assert snapshot["exec_attempt_budget"]["scan_error"] == "missing"
    assert snapshot["exhausted_limit"] == "exec_attempt_observation"
    assert snapshot["stop_reason"] == "usage_unavailable"


def test_stream_watchdog_fails_closed_on_same_size_rollout_replacement(
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-replaced-rollout-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        stream_budget.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )
    watchdog.begin_attempt(session_id)

    original = rollout.read_text(encoding="utf-8")
    replacement = rollout.with_name("replacement.jsonl")
    replacement.write_text(
        original.replace('"working"', '"changed"'),
        encoding="utf-8",
    )
    assert replacement.stat().st_size == rollout.stat().st_size
    os.replace(replacement, rollout)

    with pytest.raises(
        errors._CodexStreamBudgetExceeded,
        match="exec_attempt_observation",
    ):
        watchdog.refresh()

    snapshot = watchdog.snapshot()
    assert snapshot["exec_attempt_budget"]["scan_complete"] is False
    assert snapshot["exec_attempt_budget"]["scan_error"] == "truncated"
    assert snapshot["stop_reason"] == "usage_unavailable"


def test_stream_watchdog_fails_closed_on_symlinked_sessions_root(
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-symlink-home"
    outside_home = tmp_path.parent / f".{tmp_path.name}-outside-home"
    _write_safe_rollout(outside_home, session_id)
    codex_home.mkdir()
    (codex_home / "sessions").symlink_to(
        outside_home / "sessions",
        target_is_directory=True,
    )
    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        stream_budget.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )

    watchdog.begin_attempt(session_id)
    with pytest.raises(
        errors._CodexStreamBudgetExceeded,
        match="exec_attempt_observation",
    ):
        watchdog.refresh()

    snapshot = watchdog.snapshot()
    assert snapshot["exec_attempt_budget"]["scan_complete"] is False
    assert snapshot["exec_attempt_budget"]["scan_error"] == "missing"
    assert snapshot["stop_reason"] == "usage_unavailable"


def test_codex_agent_turn_stream_watchdog_stops_at_completed_tool_limit(
    monkeypatch,
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-stream-tool-home"
    codex_home.mkdir()
    rollout = _write_safe_rollout(codex_home, session_id)
    monkeypatch.setenv(
        stream_budget.SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS_ENV,
        "2",
    )
    events = [
        {"type": "thread.started", "thread_id": session_id},
        {
            "type": "item.completed",
            "item": {"id": "tool-1", "type": "mcp_tool_call", "name": "one"},
        },
        {
            "type": "item.completed",
            "item": {"id": "tool-1", "type": "mcp_tool_call", "name": "one"},
        },
        {
            "type": "item.completed",
            "item": {"id": "tool-2", "type": "mcp_tool_call", "name": "two"},
        },
    ]

    def append_terminated_tail(index: int) -> None:
        if index == 3:
            _append_unified_exec_rollout(rollout, "budget-tail")

    monkeypatch.setattr(
        turn,
        "run_process_tree",
        _streaming_run(events, before_event=append_terminated_tail),
    )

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

    metrics = raised.value.metrics
    assert raised.value.budget_exhausted is True
    assert raised.value.inconclusive is True
    assert raised.value.timed_out is False
    assert metrics["budget_exhausted"] is True
    assert metrics["inconclusive"] is True
    assert metrics["quality_failure"] is False
    assert metrics["evaluation_classification"] == "inconclusive"
    assert metrics["stream_budget"]["observer_attached"] is True
    assert metrics["stream_budget"]["exhausted_limit"] == "completed_tool_calls"
    assert metrics["stream_budget"]["observed"]["completed_tool_calls"] == 2
    assert metrics["stream_budget"]["observed"]["exec_attempts"] == 1
    assert metrics["tool_call_count"] == 2


def test_stream_watchdog_counts_and_deduplicates_web_search_items(tmp_path) -> None:
    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        stream_budget.site_ai_codex_stream_budget_status(),
        codex_home=tmp_path,
    )
    watchdog.begin_attempt(None)
    events = [
        {
            "type": "item.completed",
            "item": {"id": "search-1", "type": "web_search"},
        },
        {
            "type": "item.completed",
            "item": {"id": "search-1", "type": "web_search"},
        },
        {
            "type": "item.completed",
            "item": {"id": "message-1", "type": "agent_message"},
        },
    ]

    for event in events:
        watchdog.observe(json.dumps(event))

    assert watchdog.snapshot()["observed"]["completed_tool_calls"] == 1
