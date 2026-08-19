from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from aichiver.site_ai.authoring.agents.codex import turn
from aichiver.site_ai.authoring.agents.codex.errors import CodexAgentTurnError
from aichiver.site_ai.authoring.agents.codex.policy import (
    SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT,
)
from aichiver.site_ai.authoring.agents.codex.turn import codex_agent_turn
from aichiver.site_ai.authoring.agents.lease import control_envelope_schema
from tests.unit.site_ai.authoring.agents.codex.support import (
    _valid_build_finish_envelope,
)


def test_codex_agent_turn_can_continue_same_session_after_tool_progress_without_envelope(
    monkeypatch,
    tmp_path,
) -> None:
    captured: list[dict[str, object]] = []

    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        captured.append({"argv": argv, "input": input})
        out = Path(argv[argv.index("--output-last-message") + 1])
        if len(captured) >= 3:
            out.write_text(
                json.dumps(
                    {
                        "action": "finish",
                        "reason": "completed after continuation",
                        "payload_json": "{}",
                    }
                ),
                encoding="utf-8",
            )
            return SimpleNamespace(
                returncode=0,
                stdout="",
                stderr="",
            )
        return SimpleNamespace(
            returncode=1,
            stdout=(
                '{"type":"thread.started","thread_id":"sess-9"}\n'
                '{"type":"turn.started"}\n'
                f'{{"type":"item.completed","item":{{"id":"tool-{len(captured)}","type":"mcp_tool_call","name":"inspect_apex_evidence"}}}}\n'
            ),
            stderr="",
        )

    monkeypatch.setattr(turn, "run_process_tree", fake_run)

    result = codex_agent_turn(
        phase="build",
        sandbox="workspace-write",
        cwd=tmp_path,
        resume_session=None,
        prompt="build autonomously",
        output_schema=control_envelope_schema(),
        allow_incomplete_resume=True,
    )

    assert result.envelope.action == "finish"
    assert len(captured) == 3
    assert captured[0]["argv"][-1] == "-"
    assert captured[0]["argv"][-3:] != ["resume", "sess-9", "-"]
    for continuation in captured[1:]:
        resume_argv = continuation["argv"]
        assert resume_argv[-3:] == ["resume", "sess-9", "-"]
        assert "-p" not in resume_argv
        assert "Continue the same autonomous session" in str(continuation["input"])
        assert "action=continue with payload_json exactly '{}'" in str(
            continuation["input"]
        )
    assert result.session_id == "sess-9"
    assert result.metrics["same_session_continuation_count"] == 2
    assert (
        result.metrics["same_session_continuation_limit"]
        == SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT
    )
    assert result.metrics["same_session_continuation_stop_reason"] == "envelope_emitted"


def test_codex_internal_continuations_share_one_absolute_deadline(
    monkeypatch,
    tmp_path,
) -> None:
    now = 0.0
    captured_timeouts: list[float | None] = []

    monkeypatch.setattr(turn.time, "monotonic", lambda: now)

    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        nonlocal now
        captured_timeouts.append(timeout)
        now += 3.0
        out = Path(argv[argv.index("--output-last-message") + 1])
        if len(captured_timeouts) == 3:
            out.write_text(
                json.dumps(_valid_build_finish_envelope("within deadline")),
                encoding="utf-8",
            )
        return SimpleNamespace(
            returncode=0,
            stdout=(
                '{"type":"thread.started","thread_id":"sess-deadline"}\n'
                '{"type":"turn.started"}\n'
                f'{{"type":"item.completed","item":{{"id":"tool-{len(captured_timeouts)}",'
                '"type":"mcp_tool_call","name":"inspect_apex_evidence"}}\n'
            ),
            stderr="",
        )

    monkeypatch.setattr(turn, "run_process_tree", fake_run)
    result = codex_agent_turn(
        phase="build",
        sandbox="workspace-write",
        cwd=tmp_path,
        resume_session=None,
        prompt="build",
        output_schema=control_envelope_schema(),
        timeout=10.0,
        deadline_monotonic=10.0,
        allow_incomplete_resume=True,
    )

    assert captured_timeouts == [10.0, 7.0, 4.0]
    assert [attempt["timeout_seconds"] for attempt in result.metrics["attempts"]] == [
        10.0,
        7.0,
        4.0,
    ]
    assert result.envelope.action == "finish"
    assert result.metrics["timeout_scope"] == ("shared_autonomous_session_deadline")
    assert result.metrics["deadline_remaining_seconds"] == 1.0
    assert result.metrics["deadline_exhausted"] is False


def test_codex_internal_continuation_stops_before_start_after_shared_deadline(
    monkeypatch,
    tmp_path,
) -> None:
    now = 0.0
    captured_timeouts: list[float | None] = []
    monkeypatch.setattr(turn.time, "monotonic", lambda: now)

    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        nonlocal now
        captured_timeouts.append(timeout)
        now += 6.0
        return SimpleNamespace(
            returncode=0,
            stdout=(
                '{"type":"thread.started","thread_id":"sess-deadline"}\n'
                '{"type":"turn.started"}\n'
                f'{{"type":"item.completed","item":{{"id":"tool-{len(captured_timeouts)}",'
                '"type":"mcp_tool_call","name":"inspect_apex_evidence"}}\n'
            ),
            stderr="",
        )

    monkeypatch.setattr(turn, "run_process_tree", fake_run)
    with pytest.raises(CodexAgentTurnError, match="timed out") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="build",
            output_schema=control_envelope_schema(),
            timeout=10.0,
            deadline_monotonic=10.0,
            allow_incomplete_resume=True,
        )

    assert captured_timeouts == [10.0, 4.0]
    assert raised.value.timed_out is True
    assert raised.value.metrics["timeout_scope"] == (
        "shared_autonomous_session_deadline"
    )
    assert raised.value.metrics["deadline_exhausted"] is True
    assert raised.value.metrics["deadline_remaining_seconds"] == 0.0


def test_codex_agent_turn_consumes_provider_continue_and_resumes_same_session(
    monkeypatch,
    tmp_path,
) -> None:
    captured: list[dict[str, object]] = []
    business_schema = control_envelope_schema()

    def fake_run(
        argv,
        *,
        input,
        timeout,
        env,
        cwd=None,
        stdout_line_observer=None,
    ):
        schema_path = Path(argv[argv.index("--output-schema") + 1])
        captured.append(
            {
                "argv": argv,
                "input": input,
                "schema": json.loads(schema_path.read_text(encoding="utf-8")),
            }
        )
        out = Path(argv[argv.index("--output-last-message") + 1])
        if len(captured) == 1:
            out.write_text(
                json.dumps(
                    {
                        "action": "continue",
                        "reason": "",
                        "payload_json": "{}",
                    }
                ),
                encoding="utf-8",
            )
            stdout = "\n".join(
                [
                    '{"type":"thread.started","thread_id":"sess-9"}',
                    '{"type":"item.completed","item":{"id":"tool-1","type":"mcp_tool_call","name":"validate_candidate","status":"completed"}}',
                ]
            )
        else:
            out.write_text(
                json.dumps(_valid_build_finish_envelope("validated")),
                encoding="utf-8",
            )
            stdout = ""
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr(turn, "run_process_tree", fake_run)

    result = codex_agent_turn(
        phase="build",
        sandbox="workspace-write",
        cwd=tmp_path,
        resume_session=None,
        prompt="build autonomously",
        output_schema=business_schema,
        allow_incomplete_resume=True,
    )

    assert result.envelope.action == "finish"
    assert len(captured) == 2
    assert captured[1]["argv"][-3:] == ["resume", "sess-9", "-"]
    assert business_schema["properties"]["action"]["enum"] == [
        "finish",
        "refuse",
    ]
    assert all(
        item["schema"]["properties"]["action"]["enum"]
        == ["continue", "finish", "refuse"]
        for item in captured
    )
    assert result.metrics["provider_continue_enabled"] is True
    assert result.metrics["provider_continue_count"] == 1
    assert result.metrics["same_session_continuation_count"] == 1


def test_refusal_is_a_terminal_business_envelope_not_provider_continuation() -> None:
    raw = json.dumps(
        {
            "action": "refuse",
            "reason": "no stable deterministic schema",
            "payload_json": "{}",
        }
    )
    provider_schema = turn._provider_output_schema(
        output_schema=control_envelope_schema(),
        allow_incomplete_resume=True,
    )

    assert provider_schema["properties"]["action"]["enum"] == [
        "continue",
        "finish",
        "refuse",
    ]
    assert turn._is_valid_control_envelope(raw) is True
    assert turn._is_provider_continue_envelope(raw) is False


def test_codex_agent_turn_provider_continue_without_tool_progress_fails_closed(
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
            json.dumps(
                {
                    "action": "continue",
                    "reason": "",
                    "payload_json": "{}",
                }
            ),
            encoding="utf-8",
        )
        return SimpleNamespace(
            returncode=0,
            stdout="\n".join(
                [
                    '{"type":"thread.started","thread_id":"sess-9"}',
                    '{"type":"item.completed","item":{"id":"message-1","type":"agent_message","text":"continue"}}',
                ]
            ),
            stderr="",
        )

    monkeypatch.setattr(turn, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError, match="invalid control envelope") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="build autonomously",
            output_schema=control_envelope_schema(),
            allow_incomplete_resume=True,
        )

    assert len(captured) == 1
    assert raised.value.metrics["provider_continue_count"] == 1
    assert (
        raised.value.metrics["same_session_continuation_stop_reason"]
        == "agent_message_without_envelope"
    )


def test_codex_agent_turn_provider_continue_requires_exact_empty_payload(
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
            json.dumps(
                {
                    "action": "continue",
                    "reason": "",
                    "payload_json": json.dumps({"unexpected": True}),
                }
            ),
            encoding="utf-8",
        )
        return SimpleNamespace(
            returncode=0,
            stdout=(
                '{"type":"thread.started","thread_id":"sess-9"}\n'
                '{"type":"item.completed","item":{"id":"message-1","type":"agent_message","text":"continue"}}\n'
            ),
            stderr="",
        )

    monkeypatch.setattr(turn, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError, match="invalid control envelope") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="build autonomously",
            output_schema=control_envelope_schema(),
            allow_incomplete_resume=True,
        )

    assert len(captured) == 1
    assert raised.value.metrics["provider_continue_count"] == 0
    assert (
        raised.value.metrics["same_session_continuation_stop_reason"]
        == "invalid_provider_continue"
    )


def test_codex_agent_turn_provider_continue_honors_continuation_limit(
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
            json.dumps(
                {
                    "action": "continue",
                    "reason": "",
                    "payload_json": "{}",
                }
            ),
            encoding="utf-8",
        )
        return SimpleNamespace(
            returncode=0,
            stdout=(
                '{"type":"thread.started","thread_id":"sess-9"}\n'
                f'{{"type":"item.completed","item":{{"id":"tool-{len(captured)}","type":"mcp_tool_call","name":"validate_candidate","status":"completed"}}}}\n'
            ),
            stderr="",
        )

    monkeypatch.setattr(turn, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError, match="invalid control envelope") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="build autonomously",
            output_schema=control_envelope_schema(),
            allow_incomplete_resume=True,
            incomplete_resume_limit=1,
        )

    assert len(captured) == 2
    assert captured[1][-3:] == ["resume", "sess-9", "-"]
    assert raised.value.metrics["provider_continue_count"] == 2
    assert raised.value.metrics["same_session_continuation_count"] == 1
    assert (
        raised.value.metrics["same_session_continuation_stop_reason"] == "limit_reached"
    )


def test_codex_agent_turn_stops_when_a_continuation_makes_no_new_tool_progress(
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
        if len(captured) == 1:
            stdout = (
                '{"type":"thread.started","thread_id":"sess-9"}\n'
                '{"type":"item.completed","item":{"id":"tool-1","type":"mcp_tool_call","name":"inspect_apex_evidence"}}\n'
            )
        else:
            stdout = (
                '{"type":"thread.started","thread_id":"sess-9"}\n'
                '{"type":"turn.failed","error":{"message":"provider ended"}}\n'
            )
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr(turn, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError, match="produced no envelope") as raised:
        codex_agent_turn(
            phase="build",
            sandbox="workspace-write",
            cwd=tmp_path,
            resume_session=None,
            prompt="build autonomously",
            output_schema=control_envelope_schema(),
            allow_incomplete_resume=True,
        )

    assert len(captured) == 2
    assert captured[1][-3:] == ["resume", "sess-9", "-"]
    assert raised.value.metrics["same_session_continuation_count"] == 1
    assert (
        raised.value.metrics["same_session_continuation_stop_reason"]
        == "no_substantive_progress"
    )


def test_codex_agent_turn_continues_after_tool_progress_with_an_agent_message(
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
        if len(captured) == 2:
            out.write_text(
                json.dumps(
                    {
                        "action": "finish",
                        "reason": "completed after continuation",
                        "payload_json": "{}",
                    }
                ),
                encoding="utf-8",
            )
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(
            returncode=0,
            stdout="\n".join(
                [
                    '{"type":"thread.started","thread_id":"sess-9"}',
                    '{"type":"item.completed","item":{"id":"tool-1","type":"mcp_tool_call","name":"inspect_apex_evidence"}}',
                    '{"type":"item.completed","item":{"id":"message-1","type":"agent_message","text":"done"}}',
                ]
            ),
            stderr="",
        )

    monkeypatch.setattr(turn, "run_process_tree", fake_run)

    result = codex_agent_turn(
        phase="build",
        sandbox="workspace-write",
        cwd=tmp_path,
        resume_session=None,
        prompt="build autonomously",
        output_schema=control_envelope_schema(),
        allow_incomplete_resume=True,
    )

    assert len(captured) == 2
    assert captured[1][-3:] == ["resume", "sess-9", "-"]
    assert result.metrics["same_session_continuation_count"] == 1
    assert result.metrics["same_session_continuation_stop_reason"] == "envelope_emitted"
