from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from aichiver.site_ai.authoring.agents.codex import turn
from aichiver.site_ai.authoring.agents.codex.errors import CodexAgentTurnError
from aichiver.site_ai.authoring.agents.codex.turn import codex_agent_turn
from aichiver.site_ai.authoring.agents.lease import control_envelope_schema
from tests.unit.site_ai.authoring.agents.codex.support import (
    _valid_build_finish_envelope,
)


def test_codex_agent_turn_recovers_once_from_simulated_tool_text(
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
        if len(captured) == 2:
            out.write_text(
                json.dumps(_valid_build_finish_envelope("protocol recovered")),
                encoding="utf-8",
            )
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        message = {
            "type": "item.completed",
            "item": {
                "id": "message-1",
                "type": "agent_message",
                "text": "to=functions.exec code\nconst patch = 'not executed'; tools.apply_patch(patch)",
            },
        }
        return SimpleNamespace(
            returncode=0,
            stdout="\n".join(
                [
                    '{"type":"thread.started","thread_id":"sess-9"}',
                    json.dumps(message),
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
    assert captured[1]["argv"][-3:] == ["resume", "sess-9", "-"]
    assert str(captured[1]["input"]).startswith("PROTOCOL RECOVERY:")
    assert result.metrics["protocol_recovery_count"] == 1
    assert result.metrics["simulated_tool_call_message_count"] == 1
    assert result.metrics["same_session_continuation_stop_reason"] == "envelope_emitted"


def test_codex_agent_turn_stops_after_repeated_simulated_tool_text(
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
        simulated = "to=functions.exec code\ntools.exec_command({cmd:'false'})"
        out.write_text(simulated, encoding="utf-8")
        return SimpleNamespace(
            returncode=0,
            stdout="\n".join(
                [
                    '{"type":"thread.started","thread_id":"sess-9"}',
                    json.dumps(
                        {
                            "type": "item.completed",
                            "item": {
                                "id": f"message-{len(captured)}",
                                "type": "agent_message",
                                "text": simulated,
                            },
                        }
                    ),
                    json.dumps(
                        {
                            "type": "item.completed",
                            "item": {
                                "id": f"tool-{len(captured)}",
                                "type": "mcp_tool_call",
                                "name": "fetch_capture_summary",
                                "status": "completed",
                            },
                        }
                    ),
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

    assert len(captured) == 2
    assert raised.value.metrics["protocol_recovery_count"] == 1
    assert raised.value.metrics["invalid_envelope_recovery_count"] == 0
    assert raised.value.metrics["simulated_tool_call_message_count"] == 2
    assert (
        raised.value.metrics["same_session_continuation_stop_reason"]
        == "protocol_recovery_exhausted"
    )


def test_codex_agent_turn_recovers_once_from_invalid_nonempty_envelope(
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
        if len(captured) == 1:
            out.write_text("handoff summary, not an envelope", encoding="utf-8")
            return SimpleNamespace(
                returncode=0,
                stdout='{"type":"thread.started","thread_id":"sess-9"}\n',
                stderr="",
            )
        out.write_text(
            json.dumps(_valid_build_finish_envelope("schema recovered")),
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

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
    assert str(captured[1]["input"]).startswith("PROTOCOL RECOVERY:")
    assert result.metrics["invalid_envelope_recovery_count"] == 1
    assert result.metrics["same_session_continuation_stop_reason"] == "envelope_emitted"


def test_codex_agent_turn_stops_after_repeated_invalid_nonempty_envelope(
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
        out.write_text("still not a control envelope", encoding="utf-8")
        return SimpleNamespace(
            returncode=0,
            stdout="\n".join(
                [
                    '{"type":"thread.started","thread_id":"sess-9"}',
                    json.dumps(
                        {
                            "type": "item.completed",
                            "item": {
                                "id": f"tool-{len(captured)}",
                                "type": "mcp_tool_call",
                                "name": "validate_candidate",
                                "status": "completed",
                            },
                        }
                    ),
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

    assert len(captured) == 2
    assert raised.value.metrics["protocol_recovery_count"] == 0
    assert raised.value.metrics["invalid_envelope_recovery_count"] == 1
    assert (
        raised.value.metrics["same_session_continuation_stop_reason"]
        == "invalid_envelope_recovery_exhausted"
    )


def test_codex_agent_turn_stops_after_agent_message_without_tool_progress(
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
                    '{"type":"thread.started","thread_id":"sess-9"}',
                    '{"type":"item.completed","item":{"id":"message-1","type":"agent_message","text":"done"}}',
                ]
            ),
            stderr="",
        )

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

    assert len(captured) == 1
    assert raised.value.metrics["same_session_continuation_count"] == 0
    assert (
        raised.value.metrics["same_session_continuation_stop_reason"]
        == "agent_message_without_envelope"
    )


def test_codex_agent_turn_does_not_continue_without_a_persisted_session(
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
            stdout=(
                '{"type":"item.completed","item":{"id":"tool-1","type":"mcp_tool_call","name":"inspect_apex_evidence"}}\n'
            ),
            stderr="",
        )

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

    assert len(captured) == 1
    assert raised.value.metrics["same_session_continuation_count"] == 0
    assert (
        raised.value.metrics["same_session_continuation_stop_reason"]
        == "missing_session"
    )


def test_codex_agent_turn_rejects_a_changed_session_identity_during_continuation(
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
        session = "sess-9" if len(captured) == 1 else "sess-other"
        return SimpleNamespace(
            returncode=0,
            stdout=(
                f'{{"type":"thread.started","thread_id":"{session}"}}\n'
                f'{{"type":"item.completed","item":{{"id":"tool-{len(captured)}","type":"mcp_tool_call","name":"inspect_apex_evidence"}}}}\n'
            ),
            stderr="",
        )

    monkeypatch.setattr(turn, "run_process_tree", fake_run)

    with pytest.raises(CodexAgentTurnError, match="changed session identity") as raised:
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
    assert raised.value.metrics["session_identity_mismatch_count"] == 1
    assert (
        raised.value.metrics["same_session_continuation_stop_reason"]
        == "session_identity_mismatch"
    )
