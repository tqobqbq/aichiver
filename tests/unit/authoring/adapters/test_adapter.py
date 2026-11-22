from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import weakref
from pathlib import Path

import pytest

from aichiver.authoring.adapters import cli, codex_cli
from aichiver.authoring.generation.terminal import ControlEnvelope, DiscoveryEnvelope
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
            json.dumps({"action": "submit", "reason": "ready", "bind_apexes": []}) if final is None else final,
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(argv, returncode, stdout, stderr)

    return run


def test_model_capacity_event_is_recoverable_without_stderr(tmp_path, monkeypatch):
    failed = '\n'.join(json.dumps(event) for event in [
        {"type": "turn.started"},
        {"type": "error", "message": "Selected model is at capacity. Please try a different model."},
        {"type": "turn.failed", "error": {"message": "Selected model is at capacity. Please try a different model."}},
    ])
    monkeypatch.setattr(cli, "run_process_tree", _completed([], stdout=failed, returncode=1))
    with pytest.raises(LLMError) as raised:
        create_llm_adapter("codex", _context(tmp_path)).run(LLMRequest(
            tmp_path, "task", ControlEnvelope, LLMConfig("codex", "m", "max"), float("inf"),
        ))
    assert raised.value.metrics.failure_category == "provider_unavailable"
    assert raised.value.recoverable and raised.value.retryable


@pytest.mark.parametrize("raw", ['  {"action":"submit","reason":"ready","bind_apexes":[]}\n', '{"action":'])
def test_raw_final_response_is_recorded_before_validation_and_workspace_cleanup(tmp_path, monkeypatch, raw):
    responses = []
    context = _context(tmp_path)
    context.on_response = responses.append
    monkeypatch.setattr(cli, "run_process_tree", _completed([], final=raw))
    turn = LLMRequest(tmp_path, "task", ControlEnvelope, LLMConfig("codex", "m", "max"), float("inf"))
    if raw.endswith(':'):
        with pytest.raises(LLMError):
            create_llm_adapter("codex", context).run(turn)
    else:
        create_llm_adapter("codex", context).run(turn)
    assert len(responses) == 1 and responses[0]["raw_response"] == raw
    assert responses[0]["session_id"] == "thread-1" and responses[0]["read_error"] is None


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
            response_model=ControlEnvelope,
            config=LLMConfig("codex", "gpt-5.6-luna", "max"),
        )
    )
    second = adapter.run(
        LLMRequest(
            workspace=tmp_path / "candidate",
            prompt="repair",
            deadline=10**9,
            continuation=first.continuation,
            response_model=ControlEnvelope,
            config=LLMConfig("codex", "gpt-5.6-luna", "max"),
        )
    )
    fresh, resumed = (call["argv"] for call in calls)
    assert "--ephemeral" not in fresh and "--ephemeral" not in resumed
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
    assert first.value.model_dump() == second.value.model_dump() == {"action": "submit", "reason": "ready", "bind_apexes": []}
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


_SKIP = {"action": "skip", "package_id": None, "apex_id": None, "reason": "no subject value"}


def test_discovery_requests_the_discovery_envelope(tmp_path: Path, monkeypatch):
    calls: list[dict[str, object]] = []
    final = json.dumps(_SKIP)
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
            response_model=DiscoveryEnvelope,
            config=LLMConfig("codex", "gpt-5.6-luna", "max"),
        )
    )

    assert result.value.model_dump() == _SKIP
    assert schemas == [DiscoveryEnvelope.model_json_schema()]


def test_codex_events_are_decoded_once_for_sessions_and_metrics(tmp_path: Path, monkeypatch):
    calls, decoded = [], []
    decode = cli.strict_json_loads

    def record(raw):
        decoded.append(raw)
        return decode(raw)

    monkeypatch.setattr(cli, "strict_json_loads", record)
    monkeypatch.setattr(cli, "run_process_tree", _completed(calls))
    result = create_llm_adapter("codex", _context(tmp_path)).run(LLMRequest(
        workspace=tmp_path,
        prompt="author",
        deadline=time.monotonic() + 30,
        response_model=ControlEnvelope,
        config=LLMConfig("codex", "fixed-model", "low"),
    ))

    assert len(decoded) == len(_EVENTS)
    assert result.continuation == "thread-1"
    assert result.metrics.input_tokens == 40


@pytest.mark.parametrize(
    ("returncode", "stderr", "final", "message", "category"),
    (
        (1, "ERROR: rate limit reached", None, "exited with status 1", "rate_limit"),
        (1, "boom", None, "exited with status 1", None),
        (0, "", "not json", "no valid final message", "invalid_output"),
        (0, "", '{"action":"refuse","reason":"cannot finish","bind_apexes":["example.com"]}', "no valid final message", "invalid_output"),
        (1, "model_not_found", None, "exited with status 1", "model_unavailable"),
        (1, "model_not_found: authentication failed", None, "exited with status 1", "authentication"),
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
                response_model=ControlEnvelope,
                config=LLMConfig("codex", "gpt-5.6-luna", "max"),
            )
        )

    assert raised.value.metrics.input_tokens == 40
    assert raised.value.metrics.failure_category == category
    if category == "invalid_output":
        assert not raised.value.recoverable


@pytest.mark.parametrize("valid", [True, False])
def test_a_page_label_is_one_exec_turn_with_the_typed_contract(tmp_path, monkeypatch, valid):
    from aichiver.authoring.execution import SceneExecutor
    from aichiver.authoring.execution_policy import Scene, default_execution_policy
    from aichiver.crawl.learning.providers import PageLabelOutput

    calls = []
    value = {"direct": "strong", "discovery": "useful" if valid else "not-a-label"}

    def run(argv, **options):
        assert argv[1] == "exec" and "resume" not in argv
        assert json.loads(Path(argv[argv.index("--output-schema") + 1]).read_text()) == PageLabelOutput.model_json_schema()
        return _completed(calls, final=json.dumps(value))(argv, **options)

    monkeypatch.setattr(cli, "run_process_tree", run)
    executor = SceneExecutor(default_execution_policy)
    request = LLMRequest(tmp_path, "page", PageLabelOutput, None, time.monotonic() + 30)
    if valid:
        result = executor.run(Scene.AUTO_LABELS, request, _context(tmp_path))
        assert result.value.direct.value == "strong"
    else:
        with pytest.raises(LLMError) as failed:
            executor.run(Scene.AUTO_LABELS, request, _context(tmp_path))
        assert failed.value.metrics.failure_category == "invalid_output"
        assert not failed.value.recoverable
    assert len(calls) == 1


def test_invalid_json_after_a_provider_error_is_still_a_terminal_protocol_error(tmp_path, monkeypatch):
    failed = json.dumps({"type": "turn.failed", "error": {"code": "rate_limit"}}) + "\nnot-json\n"
    monkeypatch.setattr(cli, "run_process_tree", _completed([], stdout=failed, returncode=1))
    with pytest.raises(LLMError) as raised:
        create_llm_adapter("codex", _context(tmp_path)).run(LLMRequest(
            workspace=tmp_path, prompt="task", deadline=time.monotonic() + 60,
            response_model=ControlEnvelope, config=LLMConfig("codex", "model", "max"),
        ))
    assert raised.value.metrics.failure_category == "invalid_output"
    assert not raised.value.recoverable


def test_schema_rejection_in_json_events_is_visible_without_stderr(tmp_path, monkeypatch):
    failed = json.dumps({
        "type": "turn.failed",
        "error": {"message": json.dumps({"error": {
            "code": "invalid_json_schema",
            "message": "Invalid schema for response_format: uniqueItems is not permitted.",
        }})},
    }) + "\n"
    calls = []
    monkeypatch.setattr(cli, "run_process_tree", _completed(calls, stdout=failed, returncode=1))
    with pytest.raises(LLMError, match=r"status 1 \(invalid_schema\)") as raised:
        create_llm_adapter("codex", _context(tmp_path)).run(LLMRequest(
            workspace=tmp_path, prompt="label", deadline=time.monotonic() + 60,
            response_model=ControlEnvelope, config=LLMConfig("codex", "model", "max"),
        ))
    assert raised.value.metrics.failure_category == "invalid_schema"
    assert not raised.value.recoverable
    assert len(calls) == 1


def test_timeout_and_cancellation_keep_partial_measurements(tmp_path: Path, monkeypatch):
    def timed_out(argv, **kwargs):
        for line in _STDOUT.splitlines(keepends=True):
            kwargs["stdout_line_observer"](line)
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"], stderr="")

    monkeypatch.setattr(cli, "run_process_tree", timed_out)
    adapter = create_llm_adapter("codex", _context(tmp_path))
    with pytest.raises(LLMError, match="timed out") as raised:
        adapter.run(
            LLMRequest(
                workspace=tmp_path,
                prompt="author",
                deadline=10**9,
                response_model=ControlEnvelope,
                config=LLMConfig("codex", "gpt-5.6-luna", "max"),
            )
        )
    assert raised.value.metrics.timed_out is True
    assert raised.value.metrics.tool_call_count == 2

    def cancelled(argv, **kwargs):
        for line in _STDOUT.splitlines(keepends=True):
            kwargs["stdout_line_observer"](line)
        error = AuthoringProcessCancelled("authoring command was cancelled")
        raise error

    monkeypatch.setattr(cli, "run_process_tree", cancelled)
    with pytest.raises(AuthoringProcessCancelled) as stopped:
        adapter.run(
            LLMRequest(
                workspace=tmp_path,
                prompt="author",
                deadline=10**9,
                response_model=ControlEnvelope,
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
                response_model=ControlEnvelope,
                config=LLMConfig("codex", "gpt-5.6-luna", "max"),
            )
        )


@pytest.mark.parametrize("final", ['{"label":"weak"}', '{"label":3}', "[]"])
def test_structured_call_passes_custom_schema_and_checks_process_output(tmp_path, monkeypatch, final):
    calls = []
    from pydantic import BaseModel, ConfigDict

    class LabelOutput(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        label: str

    output_schema = LabelOutput.model_json_schema()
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
        response_model=LabelOutput,
        config=LLMConfig("codex", "fixed-model", "low"),
        deadline=10**9,
    )
    if final == '{"label":"weak"}':
        assert adapter.run(LLMRequest(**arguments)).value.model_dump() == {"label": "weak"}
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


def test_encrypted_history_failure_stops_and_keeps_partial_cost_and_work(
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
    with pytest.raises(LLMError) as caught:
        create_llm_adapter("codex", context).run(LLMRequest(
            workspace=workspace, prompt="Original project task", deadline=time.monotonic() + 5400,
            continuation="damaged", response_model=ControlEnvelope,
            config=LLMConfig("codex", "gpt-6-luna", "max"),
        ))
    assert len(calls) == 1
    assert "resume" in calls[0]["argv"]
    assert draft.read_text() == "completed work"
    assert caught.value.metrics.input_tokens == 60
    assert caught.value.metrics.cached_input_tokens == 50
    assert caught.value.metrics.output_tokens == 7
    assert caught.value.metrics.failure_category == "invalid_encrypted_content"
    assert caught.value.recoverable is False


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
                response_model=ControlEnvelope,
                config=LLMConfig("codex", "gpt-6-luna", "max"),
            )
        )
    assert len(calls) == 1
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
                response_model=ControlEnvelope,
                config=LLMConfig("codex", "gpt-6-luna", "max"),
            )
        )
    assert len(calls) == 0


def test_rollout_usage_reads_only_the_latest_counter_and_skips_truncated_tail(tmp_path, monkeypatch):
    _rollout(tmp_path, "session", input_tokens=10)
    _rollout(tmp_path, "session", input_tokens=17, output_tokens=3)
    paths = codex_cli._rollout_paths({"CODEX_HOME": str(tmp_path)}, "session")
    with paths[0].open("a") as stream:
        stream.write(json.dumps({"type": "response_item", "payload": "x" * 20000}) + "\n")
        stream.write('{"type":"event_msg","payload":{"type":"token_count"')
    decoded = []
    original = json.loads

    def record(line):
        decoded.append(line)
        return original(line)

    monkeypatch.setattr(codex_cli.json, "loads", record)
    assert codex_cli._rollout_usage(paths) == {"input_tokens": 17, "output_tokens": 3}
    # Only the incomplete token event and latest valid counter are decoded;
    # the long message and earlier counters are not parsed.
    assert len(decoded) == 2


def test_rollout_usage_skips_utf8_truncated_tail(tmp_path):
    _rollout(tmp_path, "session", input_tokens=17, output_tokens=3)
    paths = codex_cli._rollout_paths({"CODEX_HOME": str(tmp_path)}, "session")
    with paths[0].open("ab") as stream:
        stream.write(b'{"type":"event_msg","payload":{"type":"token_count","label":"')
        stream.write("中".encode("utf-8")[:2])

    assert codex_cli._rollout_usage(paths) == {"input_tokens": 17, "output_tokens": 3}


def test_resumed_attempt_locates_its_rollout_once_and_reports_usage_delta(tmp_path, monkeypatch):
    _rollout(tmp_path, "thread-1", input_tokens=100, output_tokens=10)
    context = _context(tmp_path)
    context.environment["CODEX_HOME"] = str(tmp_path)
    located = []
    locate = codex_cli._rollout_paths

    def record(environment, session):
        located.append(session)
        return locate(environment, session)

    def run(argv, **kwargs):
        _rollout(tmp_path, "thread-1", input_tokens=140, output_tokens=14)
        return _completed([])(argv, **kwargs)

    monkeypatch.setattr(codex_cli, "_rollout_paths", record)
    monkeypatch.setattr(cli, "run_process_tree", run)
    result = create_llm_adapter("codex", context).run(LLMRequest(
        workspace=tmp_path, prompt="continue", continuation="thread-1", deadline=time.monotonic() + 5,
        response_model=ControlEnvelope, config=LLMConfig("codex", "model", "low"),
    ))
    assert located == ["thread-1"]
    assert result.metrics.input_tokens == 40 and result.metrics.output_tokens == 4


def test_codex_collector_releases_command_event_payload(tmp_path):
    class Event(dict):
        pass

    request = LLMRequest(
        workspace=tmp_path, prompt="author", deadline=time.monotonic() + 5,
        response_model=ControlEnvelope, config=LLMConfig("codex", "model", "low"),
    )
    events = codex_cli._CodexEvents(request, time.monotonic())
    event = Event(type="item.completed", item={"type": "command_execution", "aggregated_output": "x" * 65536})
    reference = weakref.ref(event)
    events.consume(event)
    del event
    assert reference() is None
    assert events.metrics(False, None, None).tool_call_count == 1


def test_audit_error_still_drains_later_usage_without_retaining_stdout(tmp_path, monkeypatch):
    from aichiver.infra.process.tree import run_process_tree

    context = _context(tmp_path)
    audit = []

    def record(event):
        audit.append(event)
        if event.get("type") == "thread.started":
            raise OSError("audit write failed")

    context.on_event = record
    # The controlled subprocess emits one pipe write before sleeping. No CLI
    # or real cgroup is involved; run_process_tree still owns termination/drain.
    command = "import os,time; os.write(1," + repr(_STDOUT.encode()) + "); time.sleep(30)"

    def run(_argv, **kwargs):
        return run_process_tree(
            [sys.executable, "-u", "-c", command], input="", timeout=5, env=os.environ,
            stdout_line_observer=kwargs["stdout_line_observer"],
        )

    monkeypatch.setattr(cli, "run_process_tree", run)
    with pytest.raises(LLMError, match="CLI execution failed") as caught:
        create_llm_adapter("codex", context).run(LLMRequest(
            workspace=tmp_path, prompt="author", deadline=time.monotonic() + 5,
            response_model=ControlEnvelope, config=LLMConfig("codex", "model", "low"),
        ))
    assert caught.value.metrics.input_tokens == 40
    assert caught.value.metrics.tool_call_count == 2
    assert [event for event in audit if "type" in event] == list(_EVENTS)
    assert caught.value.__cause__.output == ""
