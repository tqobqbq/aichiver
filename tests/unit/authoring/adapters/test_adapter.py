from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

from aichiver.authoring.adapters import cli, codex_cli
from aichiver.authoring.generation.terminal import control_envelope_schema, discovery_envelope_schema
from aichiver.authoring.llm import (
    AdapterContext,
    LLMConfig,
    LLMError,
    LLMRequest,
    TurnMetrics,
    create_llm_adapter,
)
from aichiver.infra.process.tree import AuthoringProcessCancelled

_EVENTS = (
    {"type": "thread.started", "thread_id": "thread-1"},
    {"type": "turn.started"},
    {"type": "item.completed", "item": {"id": "1", "type": "command_execution"}},
    {"type": "item.completed", "item": {"id": "2", "type": "web_search"}},
    {"type": "item.completed", "item": {"id": "3", "type": "agent_message"}},
    {
        "type": "turn.completed",
        "usage": {"input_tokens": 40, "cached_input_tokens": 30, "output_tokens": 4},
    },
)
_STDOUT = "".join(json.dumps(event) + "\n" for event in _EVENTS)


def _context(tmp_path: Path, events: list[object] | None = None) -> AdapterContext:
    return AdapterContext(
        {"AICHIVER_DATABASE_URL": "postgresql://localhost/example"},
        tmp_path / "cgroup",
        17,
        None if events is None else events.append,
    )


def _completed(calls: list[dict[str, object]], *, returncode=0, stdout=_STDOUT, stderr="", final=None):
    def run(argv, **kwargs):
        calls.append({"argv": argv, **kwargs})
        for line in stdout.splitlines(keepends=True):
            kwargs["stdout_line_observer"](line)
        message = Path(argv[argv.index("--output-last-message") + 1])
        message.write_text(
            json.dumps({"action": "submit", "reason": "ready"}) if final is None else final,
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(argv, returncode, stdout, stderr)

    return run


def test_turn_runs_the_local_codex_command_and_resumes_its_session(tmp_path: Path, monkeypatch):
    calls: list[dict[str, object]] = []
    events: list[object] = []
    monkeypatch.setattr(cli, "run_process_tree", _completed(calls))
    monkeypatch.setenv("AICHIVER_TEST_INHERITED", "kept")
    context = _context(tmp_path, events)
    adapter = create_llm_adapter("codex", context)

    first = adapter.run(
        LLMRequest(
            workspace=tmp_path / "candidate",
            prompt="author",
            deadline=10**9,
            schema=control_envelope_schema(),
            config=LLMConfig("codex", "gpt-5.6-luna", "max"),
        )
    )
    second = adapter.run(
        LLMRequest(
            workspace=tmp_path / "candidate",
            prompt="repair",
            deadline=10**9,
            continuation=first.continuation,
            schema=control_envelope_schema(),
            config=LLMConfig("codex", "gpt-5.6-luna", "max"),
        )
    )
    adapter.close()

    fresh, resumed = (call["argv"] for call in calls)
    assert fresh[:2] == ["codex", "exec"] and "resume" not in fresh
    assert fresh[fresh.index("--model") + 1] == "gpt-5.6-luna"
    assert 'model_reasoning_effort="max"' in fresh
    assert 'shell_environment_policy.exclude=["*_PROXY"]' in fresh
    assert fresh[-1] == "-"
    assert resumed[:3] == ["codex", "exec", "resume"] and resumed[-2:] == ["thread-1", "-"]
    assert calls[0]["input"] == "author" and calls[1]["input"] == "repair"
    assert calls[0]["cwd"] == str(tmp_path / "candidate")
    assert calls[0]["env"]["AICHIVER_DATABASE_URL"] == "postgresql://localhost/example"
    assert "AICHIVER_TEST_INHERITED" not in calls[0]["env"]
    assert calls[0]["package_id"] == 17
    assert calls[0]["authoring_cgroup_root"] == tmp_path / "cgroup"
    assert calls[0]["cancel_event"] is context.cancel_event
    assert first.value == second.value == {"action": "submit", "reason": "ready"}
    assert first.continuation == second.continuation == "thread-1"
    assert first.metrics == TurnMetrics(
        "codex",
        "gpt-5.6-luna",
        "max",
        first.metrics.elapsed_seconds,
        input_tokens=40,
        cached_input_tokens=30,
        output_tokens=4,
        tool_call_count=2,
        tool_name_counts={"command_execution": 1, "web_search": 1},
        model_invoked=True,
    )
    assert [event for event in events if "type" in event] == [*_EVENTS, *_EVENTS]
    recorded = [event for event in events if event.get("event") == "codex_attempt_completed"]
    assert len(recorded) == 2
    assert all(event["metrics"]["usage_status"] == "complete" for event in recorded)


def test_discovery_requests_the_discovery_envelope(tmp_path: Path, monkeypatch):
    calls: list[dict[str, object]] = []
    final = json.dumps({"action": "skip", "reason": "none"})
    monkeypatch.setattr(cli, "run_process_tree", _completed(calls, final=final))
    schemas: list[object] = []
    original = codex_cli.codex_argv

    def capture(**kwargs):
        schemas.append(json.loads(kwargs["schema"].read_text(encoding="utf-8")))
        return original(**kwargs)

    monkeypatch.setattr(codex_cli, "codex_argv", capture)
    context = _context(tmp_path)
    context.package_id = None

    result = create_llm_adapter("codex", context).run(
        LLMRequest(
            workspace=tmp_path,
            prompt="choose",
            deadline=10**9,
            schema=discovery_envelope_schema(),
            config=LLMConfig("codex", "gpt-5.6-luna", "max"),
        )
    )

    assert result.value == {"action": "skip", "reason": "none"}
    assert schemas == [discovery_envelope_schema()]


@pytest.mark.parametrize(
    ("returncode", "stderr", "final", "message", "category"),
    (
        (1, "ERROR: rate limit reached", None, "exited with status 1", "rate_limit"),
        (1, "boom", None, "exited with status 1", None),
        (0, "", "not json", "no valid final message", None),
    ),
)
def test_failed_turns_raise_with_their_measurements(
    tmp_path: Path, monkeypatch, returncode, stderr, final, message, category
):
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        cli,
        "run_process_tree",
        _completed(calls, returncode=returncode, stderr=stderr, final=final),
    )

    with pytest.raises(LLMError, match=message) as raised:
        create_llm_adapter("codex", _context(tmp_path)).run(
            LLMRequest(
                workspace=tmp_path,
                prompt="author",
                deadline=10**9,
                schema=control_envelope_schema(),
                config=LLMConfig("codex", "gpt-5.6-luna", "max"),
            )
        )

    assert raised.value.metrics.input_tokens == 40
    assert raised.value.metrics.failure_category == category


def test_timeout_and_cancellation_keep_partial_measurements(tmp_path: Path, monkeypatch):
    def timed_out(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"], output=_STDOUT, stderr="")

    monkeypatch.setattr(cli, "run_process_tree", timed_out)
    adapter = create_llm_adapter("codex", _context(tmp_path))
    with pytest.raises(LLMError, match="timed out") as raised:
        adapter.run(
            LLMRequest(
                workspace=tmp_path,
                prompt="author",
                deadline=10**9,
                schema=control_envelope_schema(),
                config=LLMConfig("codex", "gpt-5.6-luna", "max"),
            )
        )
    assert raised.value.metrics.timed_out is True
    assert raised.value.metrics.tool_call_count == 2

    def cancelled(argv, **kwargs):
        error = AuthoringProcessCancelled("authoring command was cancelled")
        error.output = _STDOUT
        raise error

    monkeypatch.setattr(cli, "run_process_tree", cancelled)
    with pytest.raises(AuthoringProcessCancelled) as stopped:
        adapter.run(
            LLMRequest(
                workspace=tmp_path,
                prompt="author",
                deadline=10**9,
                schema=control_envelope_schema(),
                config=LLMConfig("codex", "gpt-5.6-luna", "max"),
            )
        )
    assert stopped.value.metrics.output_tokens == 4


def test_authoring_cannot_bypass_process_containment(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(cli, "run_process_tree", pytest.fail)
    adapter = create_llm_adapter("codex", AdapterContext({}))
    with pytest.raises(LLMError, match="containment"):
        adapter.run(
            LLMRequest(
                workspace=tmp_path,
                prompt="write candidate",
                deadline=10**9,
                schema=control_envelope_schema(),
                config=LLMConfig("codex", "gpt-5.6-luna", "max"),
            )
        )


@pytest.mark.parametrize("final", ['{"label":"weak"}', '{"label":3}', "[]"])
def test_structured_call_passes_custom_schema_and_checks_process_output(tmp_path, monkeypatch, final):
    calls = []
    output_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["label"],
        "properties": {"label": {"type": "string"}},
    }
    completed = _completed(calls, final=final)

    def run(argv, **kwargs):
        assert json.loads(Path(argv[argv.index("--output-schema") + 1]).read_text()) == output_schema
        assert "resume" not in argv
        assert kwargs["package_id"] is None
        return completed(argv, **kwargs)

    monkeypatch.setattr(cli, "run_process_tree", run)
    adapter = create_llm_adapter("codex", AdapterContext({}, tmp_path / "cgroup"))
    arguments = dict(
        workspace=tmp_path,
        prompt="label this evidence",
        schema=output_schema,
        config=LLMConfig("codex", "fixed-model", "low"),
        deadline=10**9,
    )
    if final == '{"label":"weak"}':
        assert adapter.run(LLMRequest(**arguments)).value == {"label": "weak"}
    else:
        with pytest.raises(LLMError, match="no valid final message"):
            adapter.run(LLMRequest(**arguments))


def _rollout(home: Path, session: str, **usage: int) -> None:
    path = home / "sessions" / "2026" / f"rollout-date-{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(
            json.dumps(
                {
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {"total_token_usage": usage},
                    },
                }
            )
            + "\n"
        )


def test_encrypted_history_failure_recovers_in_place_with_remaining_time_and_partial_cost(
    tmp_path: Path,
    monkeypatch,
):
    calls, events = [], []
    home, workspace = tmp_path / "home", tmp_path / "candidate"
    workspace.mkdir()
    draft = workspace / "site.py"
    draft.write_text("completed work", encoding="utf-8")
    _rollout(home, "damaged", input_tokens=100, cached_input_tokens=80, output_tokens=10)
    context = _context(tmp_path, events)
    context.environment["CODEX_HOME"] = str(home)
    failed_events = [
        {"type": "thread.started", "thread_id": "damaged"},
        {"type": "turn.started"},
        {"type": "item.completed", "item": {"type": "command_execution"}},
        {"type": "turn.failed", "error": {"code": "invalid_encrypted_content"}},
    ]
    failed = "".join(json.dumps(event) + "\n" for event in failed_events)

    def run(argv, **kwargs):
        assert draft.read_text() == "completed work"
        if not calls:
            _rollout(home, "damaged", input_tokens=160, cached_input_tokens=130, output_tokens=17)
            return _completed(calls, returncode=1, stdout=failed)(argv, **kwargs)
        return _completed(calls)(argv, **kwargs)

    monkeypatch.setattr(cli, "run_process_tree", run)
    result = create_llm_adapter("codex", context).run(
        LLMRequest(
            workspace=workspace,
            prompt="Original project task",
            deadline=time.monotonic() + 5400,
            continuation="damaged",
            schema=control_envelope_schema(),
            config=LLMConfig("codex", "gpt-6-luna", "max"),
        )
    )
    assert len(calls) == 2
    assert "resume" in calls[0]["argv"] and "resume" not in calls[1]["argv"]
    assert calls[0]["cwd"] == calls[1]["cwd"] == str(workspace)
    assert calls[0]["env"] == calls[1]["env"]
    assert calls[1]["timeout"] <= calls[0]["timeout"] <= 5400
    assert calls[1]["input"].startswith("Original project task\n\n")
    assert "same workspace" in calls[1]["input"]
    assert result.continuation == "thread-1"
    assert result.metrics.input_tokens == 100  # (160 - 100) + 40
    assert result.metrics.cached_input_tokens == 80
    assert result.metrics.output_tokens == 11
    assert result.metrics.usage_status == "partial"
    assert result.metrics.attempt_count == 2
    assert result.metrics.failure_category is None
    attempts = [event for event in events if event.get("event") == "codex_attempt_completed"]
    assert [event["status"] for event in attempts] == ["failed", "completed"]
    assert attempts[0]["metrics"]["input_tokens"] == 60
    assert attempts[0]["metrics"]["failure_category"] == "invalid_encrypted_content"
    assert attempts[1]["metrics"]["input_tokens"] == 40


@pytest.mark.parametrize("category", ["invalid_encrypted_content", "rate_limit"])
def test_provider_recovery_is_specific_and_does_not_loop(tmp_path: Path, monkeypatch, category):
    calls = []
    failed = (
        json.dumps(
            {"type": "turn.failed", "error": {"code": category, "message": category.replace("_", " ")}}
        )
        + "\n"
    )
    monkeypatch.setattr(cli, "run_process_tree", _completed(calls, returncode=1, stdout=failed))
    with pytest.raises(LLMError) as caught:
        create_llm_adapter("codex", _context(tmp_path)).run(
            LLMRequest(
                workspace=tmp_path,
                prompt="author",
                deadline=time.monotonic() + 5400,
                schema=control_envelope_schema(),
                config=LLMConfig("codex", "gpt-6-luna", "max"),
            )
        )
    assert len(calls) == (2 if category == "invalid_encrypted_content" else 1)
    assert caught.value.metrics.failure_category == category
    assert caught.value.metrics.usage_status == "unavailable"


def test_expired_turn_does_not_start_a_fresh_provider_session(tmp_path: Path, monkeypatch):
    calls = []
    failed = json.dumps({"type": "turn.failed", "error": {"code": "invalid_encrypted_content"}}) + "\n"
    monkeypatch.setattr(cli, "run_process_tree", _completed(calls, returncode=1, stdout=failed))
    with pytest.raises(LLMError):
        create_llm_adapter("codex", _context(tmp_path)).run(
            LLMRequest(
                workspace=tmp_path,
                prompt="author",
                deadline=time.monotonic() - 1,
                schema=control_envelope_schema(),
                config=LLMConfig("codex", "gpt-6-luna", "max"),
            )
        )
    assert len(calls) == 0
