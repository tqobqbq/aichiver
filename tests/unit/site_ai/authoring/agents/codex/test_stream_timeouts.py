from __future__ import annotations

import json

import pytest

from aichiver.site_ai.authoring.agents.codex import stream_budget
from aichiver.site_ai.authoring.agents.codex import errors
from aichiver.site_ai.authoring.agents.codex.errors import CodexAgentTurnError
from tests.unit.site_ai.authoring.agents.codex.support import (
    _write_safe_rollout,
)


def test_stream_watchdog_progress_timeout_defaults_are_stage_specific(
    monkeypatch,
) -> None:
    monkeypatch.delenv(
        stream_budget.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )
    monkeypatch.delenv(
        stream_budget.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )

    status = stream_budget.site_ai_codex_stream_budget_status()

    assert status["configured"] is True
    assert status["substantive_progress_timeout_seconds"] == 300.0
    assert status["idle_after_progress_timeout_seconds"] == 600.0
    assert status["substantive_progress_timeout_selection_source"] == "default"
    assert status["idle_after_progress_timeout_selection_source"] == "default"


def test_stream_watchdog_generic_progress_timeout_also_controls_idle(
    monkeypatch,
) -> None:
    monkeypatch.setenv(
        stream_budget.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        "17.5",
    )
    monkeypatch.delenv(
        stream_budget.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )

    status = stream_budget.site_ai_codex_stream_budget_status()

    assert status["substantive_progress_timeout_seconds"] == 17.5
    assert status["idle_after_progress_timeout_seconds"] == 17.5
    assert status["substantive_progress_timeout_selection_source"] == "environment"
    assert (
        status["idle_after_progress_timeout_selection_source"]
        == "generic_progress_environment"
    )


def test_stream_watchdog_idle_timeout_environment_overrides_generic_progress(
    monkeypatch,
) -> None:
    monkeypatch.setenv(
        stream_budget.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        "17.5",
    )
    monkeypatch.setenv(
        stream_budget.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        "29.25",
    )

    status = stream_budget.site_ai_codex_stream_budget_status()

    assert status["substantive_progress_timeout_seconds"] == 17.5
    assert status["idle_after_progress_timeout_seconds"] == 29.25
    assert status["substantive_progress_timeout_selection_source"] == "environment"
    assert status["idle_after_progress_timeout_selection_source"] == "environment"


def test_stream_watchdog_idle_only_environment_preserves_first_progress_default(
    monkeypatch,
) -> None:
    monkeypatch.delenv(
        stream_budget.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )
    monkeypatch.setenv(
        stream_budget.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        "29.25",
    )

    status = stream_budget.site_ai_codex_stream_budget_status()

    assert status["substantive_progress_timeout_seconds"] == 300.0
    assert status["idle_after_progress_timeout_seconds"] == 29.25
    assert status["substantive_progress_timeout_selection_source"] == "default"
    assert status["idle_after_progress_timeout_selection_source"] == "environment"


@pytest.mark.parametrize(
    "raw_timeout",
    ["0", "-1", "nan", "inf", "private-timeout-value"],
)
def test_stream_watchdog_rejects_invalid_idle_timeout_without_echo(
    monkeypatch,
    raw_timeout: str,
) -> None:
    monkeypatch.setenv(
        stream_budget.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        raw_timeout,
    )

    status = stream_budget.site_ai_codex_stream_budget_status()

    assert status["configured"] is False
    assert "idle_after_progress_timeout_seconds" in status["invalid_fields"]
    assert status["idle_after_progress_timeout_seconds"] == 0.0
    if raw_timeout == "private-timeout-value":
        assert raw_timeout not in str(status)
    with pytest.raises(
        CodexAgentTurnError,
        match="stream budget is not ready: idle_after_progress_timeout_seconds",
    ) as captured:
        stream_budget._validated_stream_budget()
    if raw_timeout == "private-timeout-value":
        assert raw_timeout not in str(captured.value)


def test_stream_watchdog_invalid_generic_timeout_invalidates_inherited_idle(
    monkeypatch,
) -> None:
    raw_timeout = "private-generic-timeout"
    monkeypatch.setenv(
        stream_budget.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        raw_timeout,
    )
    monkeypatch.delenv(
        stream_budget.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )

    status = stream_budget.site_ai_codex_stream_budget_status()

    assert status["configured"] is False
    assert status["substantive_progress_timeout_seconds"] == 0.0
    assert status["idle_after_progress_timeout_seconds"] == 0.0
    assert set(status["invalid_fields"]) >= {
        "substantive_progress_timeout_seconds",
        "idle_after_progress_timeout_seconds",
    }
    assert (
        status["idle_after_progress_timeout_selection_source"]
        == "generic_progress_environment"
    )
    assert raw_timeout not in str(status)
    with pytest.raises(
        CodexAgentTurnError,
        match=(
            "idle_after_progress_timeout_seconds, "
            "substantive_progress_timeout_seconds"
        ),
    ) as captured:
        stream_budget._validated_stream_budget()
    assert raw_timeout not in str(captured.value)


def test_stream_watchdog_uses_300_seconds_before_first_progress(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.delenv(
        stream_budget.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )
    monkeypatch.delenv(
        stream_budget.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )
    now = [100.0]
    monkeypatch.setattr(stream_budget.time, "monotonic", lambda: now[0])
    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        stream_budget.site_ai_codex_stream_budget_status(),
        codex_home=tmp_path,
    )
    watchdog.begin_attempt(None)

    now[0] = 399.999
    watchdog.poll()
    now[0] = 400.0
    with pytest.raises(errors._CodexStreamProgressTimeout) as raised:
        watchdog.poll()

    assert raised.value.stage == "first_progress"
    assert raised.value.timeout_seconds == 300.0
    snapshot = watchdog.snapshot()
    assert snapshot["substantive_progress_timeout_seconds"] == 300.0
    assert snapshot["idle_after_progress_timeout_seconds"] == 600.0


def test_stream_watchdog_uses_600_seconds_after_progress(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.delenv(
        stream_budget.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )
    monkeypatch.delenv(
        stream_budget.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )
    now = [100.0]
    monkeypatch.setattr(stream_budget.time, "monotonic", lambda: now[0])
    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        stream_budget.site_ai_codex_stream_budget_status(),
        codex_home=tmp_path,
    )
    watchdog.begin_attempt(None)
    now[0] = 101.0
    watchdog.observe(
        json.dumps(
            {
                "type": "item.completed",
                "item": {"id": "message-1", "type": "agent_message"},
            }
        )
    )

    now[0] = 700.999
    watchdog.poll()
    now[0] = 701.0
    with pytest.raises(errors._CodexStreamProgressTimeout) as raised:
        watchdog.poll()

    assert raised.value.stage == "idle_after_progress"
    assert raised.value.timeout_seconds == 600.0
    snapshot = watchdog.snapshot()
    assert snapshot["progress_timeout_stage"] == "idle_after_progress"
    assert snapshot["substantive_progress_timeout_selection_source"] == "default"
    assert snapshot["idle_after_progress_timeout_selection_source"] == "default"


def test_stream_watchdog_stops_when_provider_makes_no_substantive_progress(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setenv(
        stream_budget.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        "1",
    )
    monkeypatch.delenv(
        stream_budget.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )
    configuration = stream_budget.site_ai_codex_stream_budget_status()
    assert configuration["configured"] is True
    assert configuration["substantive_progress_timeout_seconds"] == 1.0
    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        configuration,
        codex_home=tmp_path,
    )
    clock = iter((100.0, 102.0))
    monkeypatch.setattr(stream_budget.time, "monotonic", lambda: next(clock))

    watchdog.begin_attempt(None)
    with pytest.raises(errors._CodexStreamProgressTimeout) as raised:
        watchdog.poll()

    assert raised.value.stage == "first_progress"
    snapshot = watchdog.snapshot()
    assert snapshot["progress_timed_out"] is True
    assert snapshot["progress_timeout_stage"] == "first_progress"
    assert snapshot["stop_reason"] == "provider_stall"


def test_stream_watchdog_rechecks_concurrent_progress_before_stall(
    monkeypatch,
    tmp_path,
) -> None:
    monkeypatch.setenv(
        stream_budget.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        "1",
    )
    monkeypatch.delenv(
        stream_budget.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )
    now = [100.0]
    monkeypatch.setattr(stream_budget.time, "monotonic", lambda: now[0])
    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        stream_budget.site_ai_codex_stream_budget_status(),
        codex_home=tmp_path,
    )
    watchdog.begin_attempt(None)

    raced = False

    def racing_clock() -> float:
        nonlocal raced
        assert watchdog._progress_lock.acquire(blocking=False) is True
        watchdog._progress_lock.release()
        if not raced:
            raced = True
            now[0] = 101.5
            watchdog.observe(
                json.dumps(
                    {
                        "type": "item.completed",
                        "item": {"id": "message-race", "type": "agent_message"},
                    }
                )
            )
            return 102.0
        return now[0]

    monkeypatch.setattr(stream_budget.time, "monotonic", racing_clock)
    watchdog.poll()

    snapshot = watchdog.snapshot()
    assert raced is True
    assert snapshot["substantive_progress_seen"] is True
    assert snapshot["progress_timed_out"] is False


def test_stream_watchdog_redrains_rollout_at_timeout_decision_boundary(
    monkeypatch,
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-rollout-race-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    monkeypatch.setenv(
        stream_budget.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        "1",
    )
    monkeypatch.delenv(
        stream_budget.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )
    now = [100.0]
    monkeypatch.setattr(stream_budget.time, "monotonic", lambda: now[0])
    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        stream_budget.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )
    watchdog.begin_attempt(None)
    watchdog.observe(json.dumps({"type": "thread.started", "thread_id": session_id}))
    assert watchdog.snapshot()["rollout_activity_items"] == 1

    original_drain = watchdog._drain_rollout
    append_after_first_drain = [True]

    def racing_drain(
        raw_session: str,
        *,
        enforce: bool = True,
        final: bool = False,
    ) -> None:
        original_drain(raw_session, enforce=enforce, final=final)
        if not append_after_first_drain[0]:
            return
        append_after_first_drain[0] = False
        with rollout.open("a", encoding="utf-8") as stream:
            stream.write(
                json.dumps(
                    {
                        "type": "response_item",
                        "payload": {
                            "type": "reasoning",
                            "encrypted_content": "race-only-payload",
                        },
                    },
                    separators=(",", ":"),
                )
                + "\n"
            )

    monkeypatch.setattr(watchdog, "_drain_rollout", racing_drain)
    now[0] = 102.0

    watchdog.poll()

    snapshot = watchdog.snapshot()
    assert append_after_first_drain == [False]
    assert snapshot["rollout_activity_items"] == 2
    assert snapshot["substantive_progress_seen"] is True
    assert snapshot["progress_timed_out"] is False
    assert "race-only-payload" not in json.dumps(snapshot)


def test_stream_watchdog_progress_timestamp_never_moves_backwards(
    monkeypatch,
    tmp_path,
) -> None:
    now = [100.0]
    monkeypatch.setattr(stream_budget.time, "monotonic", lambda: now[0])
    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        stream_budget.site_ai_codex_stream_budget_status(),
        codex_home=tmp_path,
    )
    watchdog.begin_attempt(None)

    now[0] = 102.0
    watchdog._record_substantive_progress()
    now[0] = 101.0
    watchdog._record_substantive_progress()

    assert watchdog._last_substantive_progress_at == 102.0


def test_stream_watchdog_treats_new_rollout_reasoning_as_provider_activity(
    monkeypatch,
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-reasoning-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    monkeypatch.setenv(
        stream_budget.SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        "1",
    )
    monkeypatch.delenv(
        stream_budget.SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        raising=False,
    )
    now = [100.0]
    monkeypatch.setattr(stream_budget.time, "monotonic", lambda: now[0])
    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        stream_budget.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )

    watchdog.begin_attempt(None)
    watchdog.observe(json.dumps({"type": "thread.started", "thread_id": session_id}))
    now[0] = 100.9
    with rollout.open("a", encoding="utf-8") as stream:
        stream.write(
            json.dumps(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "reasoning",
                        "encrypted_content": "must-not-enter-metrics",
                    },
                },
                separators=(",", ":"),
            )
            + "\n"
        )

    watchdog.poll()
    now[0] = 101.8
    watchdog.poll()
    snapshot = watchdog.snapshot()
    assert snapshot["progress_timed_out"] is False
    assert snapshot["substantive_progress_seen"] is True
    assert snapshot["rollout_activity_items"] == 2
    assert "must-not-enter-metrics" not in json.dumps(snapshot)

    now[0] = 102.0
    with pytest.raises(errors._CodexStreamProgressTimeout) as raised:
        watchdog.poll()
    assert raised.value.stage == "idle_after_progress"


def test_stream_watchdog_does_not_treat_nonassistant_rollout_message_as_activity(
    monkeypatch,
    tmp_path,
) -> None:
    session_id = "019f865b-b3f6-7ea3-ac75-69d4df55ef57"
    codex_home = tmp_path.parent / f".{tmp_path.name}-user-message-home"
    rollout = _write_safe_rollout(codex_home, session_id)
    now = [100.0]
    monkeypatch.setattr(stream_budget.time, "monotonic", lambda: now[0])
    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        stream_budget.site_ai_codex_stream_budget_status(),
        codex_home=codex_home,
    )
    watchdog.begin_attempt(session_id)
    assert watchdog.snapshot()["rollout_activity_items"] == 1

    with rollout.open("a", encoding="utf-8") as stream:
        stream.write(
            json.dumps(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "ignored"}],
                    },
                },
                separators=(",", ":"),
            )
            + "\n"
        )
    watchdog.poll()

    assert watchdog.snapshot()["rollout_activity_items"] == 1
