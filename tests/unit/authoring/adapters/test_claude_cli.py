from __future__ import annotations

import json
import subprocess
import time
import weakref
from dataclasses import replace

import pytest

from aichiver.authoring.adapters import claude_cli, cli
from aichiver.authoring.generation.terminal import control_envelope_schema
from aichiver.authoring.llm import AdapterContext, LLMConfig, LLMError, LLMRequest, create_llm_adapter
from aichiver.infra.process.tree import AuthoringProcessCancelled


_ASSISTANT = {
    "type": "assistant",
    "parent_tool_use_id": None,
    "message": {
        "id": "message-1",
        "role": "assistant",
        "content": [{"type": "tool_use", "id": "tool-1", "name": "Bash", "input": {}}],
        "usage": {
            "input_tokens": 10,
            "cache_creation_input_tokens": 5,
            "cache_read_input_tokens": 30,
            "output_tokens": 1,
        },
    },
}
_RESULT = {
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "session_id": "claude-session",
    "duration_api_ms": 12,
    "result": "display text is not the structured result",
    "structured_output": {"action": "submit", "reason": "ready", "bind_apexes": []},
    "usage": {
        "input_tokens": 10,
        "cache_creation_input_tokens": 5,
        "cache_read_input_tokens": 30,
        "output_tokens": 12,
    },
    # A resumed invocation can include large totals from earlier turns here.
    "modelUsage": {"sonnet": {"inputTokens": 100000, "outputTokens": 200000}},
    "total_cost_usd": 99,
}
_EVENTS = [
    {"type": "system", "subtype": "init", "session_id": "claude-session"},
    _ASSISTANT,
    _ASSISTANT,
    _RESULT,
]


def _stdout(events):
    return "".join(json.dumps(event) + "\n" for event in events)


@pytest.fixture
def turn(tmp_path):
    return LLMRequest(
        workspace=tmp_path,
        prompt="Keep $(shell syntax) and `backticks` as prompt text.\n中文",
        schema=control_envelope_schema(),
        config=LLMConfig("claude", "sonnet", "high"),
        deadline=time.monotonic() + 30,
    )


def _adapter(tmp_path, monkeypatch, events=_EVENTS, *, returncode=0, stderr=""):
    calls, audit, sessions = [], [], []
    context = AdapterContext(
        {"AICHIVER_TEST_LOCAL_CONTEXT": "kept"},
        tmp_path / "cgroup",
        17,
        on_event=audit.append,
        on_session=sessions.append,
    )

    def run(argv, **kwargs):
        calls.append({"argv": argv, **kwargs})
        for line in _stdout(events).splitlines(keepends=True):
            kwargs["stdout_line_observer"](line)
        return subprocess.CompletedProcess(argv, returncode, _stdout(events), stderr)

    monkeypatch.setattr(cli, "run_process_tree", run)
    return create_llm_adapter("claude", context), context, calls, audit, sessions


def test_claude_uses_local_settings_stdin_schema_and_explicit_session(turn, tmp_path, monkeypatch):
    adapter, context, calls, audit, sessions = _adapter(tmp_path, monkeypatch)
    monkeypatch.setenv("AICHIVER_TEST_INHERITED", "inherited")
    first = adapter.run(turn)
    repair = adapter.run(replace(turn, prompt="repair", continuation=first.continuation))

    fresh, resumed = (call["argv"] for call in calls)
    assert fresh[:5] == ["claude1", "--print", "--verbose", "--output-format", "stream-json"]
    assert "--safe-mode" in fresh
    assert json.loads(fresh[fresh.index("--settings") + 1]) == {"ultracode": False}
    assert fresh[fresh.index("--model") + 1] == "sonnet"
    assert fresh[fresh.index("--effort") + 1] == "high"
    assert json.loads(fresh[fresh.index("--json-schema") + 1]) == turn.schema
    assert "--resume" not in fresh
    assert resumed[-2:] == ["--resume", "claude-session"]
    assert not {"--bare", "--dangerously-skip-permissions", "--no-session-persistence"} & set(
        fresh
    )
    assert calls[0]["input"] == turn.prompt and turn.prompt not in fresh
    assert calls[0]["cwd"] == str(turn.workspace)
    assert "AICHIVER_TEST_INHERITED" not in calls[0]["env"]
    assert calls[0]["env"]["AICHIVER_TEST_LOCAL_CONTEXT"] == "kept"
    assert calls[0]["package_id"] == 17 and calls[0]["authoring_cgroup_root"] == context.authoring_cgroup_root
    assert calls[0]["cancel_event"] is context.cancel_event
    assert first.value == repair.value == _RESULT["structured_output"]
    assert first.continuation == repair.continuation == "claude-session"
    assert sessions == ["claude-session"] and audit == _EVENTS * 2
    assert first.metrics.input_tokens == repair.metrics.input_tokens == 45
    assert repair.metrics.cached_input_tokens == 30
    assert repair.metrics.output_tokens == 12
    assert repair.metrics.tool_name_counts == {"Bash": 1}
    assert repair.metrics.usage_status == "complete"


def test_claude_forks_the_fixed_base_and_returns_only_the_child_identity(turn, tmp_path, monkeypatch):
    adapter, _, calls, _, sessions = _adapter(tmp_path, monkeypatch)
    outcome = adapter.run(replace(turn, fork_from='shared-base'))
    assert calls[0]['argv'][-3:] == ['--resume', 'shared-base', '--fork-session']
    assert outcome.continuation == 'claude-session'
    assert sessions == ['claude-session']
    assert outcome.metrics.input_tokens == 45 and outcome.metrics.cached_input_tokens == 30


@pytest.mark.parametrize('identity', [None, 'shared-base'])
def test_fork_requires_a_distinct_child_identity(turn, tmp_path, monkeypatch, identity):
    events = [*_EVENTS[1:]] if identity is None else [
        {'type': 'system', 'subtype': 'init', 'session_id': identity}, *_EVENTS[1:],
    ]
    adapter, *_ = _adapter(tmp_path, monkeypatch, events)
    with pytest.raises(LLMError) as caught:
        adapter.run(replace(turn, fork_from='shared-base'))
    assert caught.value.metrics.failure_category == 'invalid_output'


@pytest.mark.parametrize(
    "result",
    [
        {**_RESULT, "structured_output": {"action": "finish", "reason": "wrong", "bind_apexes": []}},
        {**_RESULT, "structured_output": {"action": "submit", "reason": " \t\n", "bind_apexes": []}},
        {**_RESULT, "structured_output": {"action": "submit", "reason": "ready", "bind_apexes": [], "extra": True}},
        {**_RESULT, "structured_output": []},
        {key: value for key, value in _RESULT.items() if key != "structured_output"},
        {**_RESULT, "subtype": "error_during_execution", "is_error": True},
    ],
)
def test_missing_invalid_or_failed_structured_result_is_never_success(turn, tmp_path, monkeypatch, result):
    adapter, *_ = _adapter(tmp_path, monkeypatch, [*_EVENTS[:-1], result])
    with pytest.raises(LLMError, match="no valid final message"):
        adapter.run(turn)


@pytest.mark.parametrize(
    ("code", "message", "category"),
    [
        (1, "authentication_failed", "authentication"),
        (1, "rate_limit", "rate_limit"),
        (1, "billing_error: credit balance too low", "usage_limit"),
        (0, "overloaded", "provider_unavailable"),
    ],
)
def test_provider_failures_keep_usage_and_shared_recovery_classification(
    turn, tmp_path, monkeypatch, code, message, category
):
    error = {**_RESULT, "subtype": "error_during_execution", "is_error": True, "errors": [message]}
    adapter, *_ = _adapter(tmp_path, monkeypatch, [*_EVENTS[:-1], error], returncode=code)
    with pytest.raises(LLMError) as caught:
        adapter.run(turn)
    assert caught.value.recoverable is (category != "authentication")
    assert caught.value.metrics.failure_category == category
    assert caught.value.metrics.input_tokens == 45


@pytest.mark.parametrize("cancelled", [False, True])
def test_interruption_retains_partial_measurements_without_duplicate_tools(
    turn, tmp_path, monkeypatch, cancelled
):
    adapter, *_ = _adapter(tmp_path, monkeypatch)

    def interrupted(argv, **kwargs):
        for line in _stdout(_EVENTS[:-1]).splitlines(keepends=True):
            kwargs["stdout_line_observer"](line)
        if cancelled:
            raise AuthoringProcessCancelled("cancelled")
        raise subprocess.TimeoutExpired(argv, 1)

    monkeypatch.setattr(cli, "run_process_tree", interrupted)
    with pytest.raises(AuthoringProcessCancelled if cancelled else LLMError) as caught:
        adapter.run(turn)
    metrics = caught.value.metrics
    assert metrics.input_tokens == 45 and metrics.cached_input_tokens == 30
    assert metrics.output_tokens == 0 and metrics.usage_status == "partial"
    assert metrics.tool_call_count == 1 and metrics.timed_out is not cancelled


def test_cli_events_are_decoded_once_for_callbacks_metrics_and_final_value(turn, tmp_path, monkeypatch):
    adapter, *_ = _adapter(tmp_path, monkeypatch)
    decoded = []
    decode = cli.strict_json_loads

    def record(raw):
        decoded.append(raw)
        return decode(raw)

    monkeypatch.setattr(cli, "strict_json_loads", record)
    result = adapter.run(turn)

    assert len(decoded) == len(_EVENTS)
    assert result.value == _RESULT["structured_output"]
    assert result.metrics.tool_call_count == 1


def test_interrupted_stream_does_not_reparse_observed_prefix(turn, tmp_path, monkeypatch):
    adapter, *_ = _adapter(tmp_path, monkeypatch)
    decoded = []
    decode = cli.strict_json_loads

    def record(raw):
        decoded.append(raw)
        return decode(raw)

    def interrupted(argv, **kwargs):
        for line in _stdout(_EVENTS[:-1]).splitlines(keepends=True):
            kwargs["stdout_line_observer"](line)
        # The process drain delivers the truncated tail, then timeout wins
        # over that parser error after the process and its pipes are reclaimed.
        with pytest.raises(LLMError, match="invalid JSON event"):
            kwargs["stdout_line_observer"]('{"type":')
        raise subprocess.TimeoutExpired(argv, 1)

    monkeypatch.setattr(cli, "strict_json_loads", record)
    monkeypatch.setattr(cli, "run_process_tree", interrupted)
    with pytest.raises(LLMError) as caught:
        adapter.run(turn)

    assert len(decoded) == len(_EVENTS)
    assert caught.value.metrics.input_tokens == 45
    assert caught.value.metrics.tool_call_count == 1


def test_recovered_api_retry_is_not_reported_as_a_failed_turn(turn, tmp_path, monkeypatch):
    events = [{"type": "system", "subtype": "api_retry", "error": "rate_limit"}, *_EVENTS]
    adapter, *_ = _adapter(tmp_path, monkeypatch, events)
    assert adapter.run(turn).metrics.failure_category is None


def test_zeroed_crash_counters_preserve_observed_input_usage(turn, tmp_path, monkeypatch):
    result = {
        **_RESULT,
        "subtype": "error_during_execution",
        "is_error": True,
        "usage": {"input_tokens": 0, "output_tokens": 0},
    }
    adapter, *_ = _adapter(tmp_path, monkeypatch, [*_EVENTS[:-1], result])
    with pytest.raises(LLMError) as caught:
        adapter.run(turn)
    assert caught.value.metrics.input_tokens == 45
    assert caught.value.metrics.usage_status == "partial"


def test_claude_requires_containment_and_does_not_launch_expired_or_cancelled_turns(
    turn, tmp_path, monkeypatch
):
    monkeypatch.setattr(cli, "run_process_tree", lambda *_args, **_kwargs: pytest.fail("must not spawn"))
    with pytest.raises(LLMError, match="containment"):
        create_llm_adapter("claude", AdapterContext({})).run(turn)
    context = AdapterContext({}, tmp_path / "cgroup")
    adapter = create_llm_adapter("claude", context)
    with pytest.raises(LLMError, match="timed out"):
        adapter.run(replace(turn, deadline=time.monotonic() - 1))
    context.cancel_event.set()
    with pytest.raises(AuthoringProcessCancelled):
        adapter.run(turn)


def test_claude_collector_releases_assistant_payload_but_keeps_deduplication(turn):
    class Event(dict):
        pass

    events = claude_cli._ClaudeEvents(turn)
    event = Event(_ASSISTANT)
    event["message"] = {**_ASSISTANT["message"], "content": [
        *_ASSISTANT["message"]["content"], {"type": "text", "text": "x" * 65536},
    ]}
    reference = weakref.ref(event)
    events.consume(event)
    events.consume(event)
    del event
    assert reference() is None
    metrics = events.metrics(False, None)
    assert metrics.input_tokens == 45 and metrics.tool_call_count == 1
    assert metrics.output_tokens == 0 and metrics.usage_status == "partial"


def test_subagent_tools_keep_usage_partial_and_terminal_ignores_session_totals(turn, tmp_path, monkeypatch):
    child = {**_ASSISTANT, "parent_tool_use_id": "parent", "message": {
        "id": "child", "usage": {"input_tokens": 900},
        "content": [{"type": "tool_use", "id": "child-tool", "name": "Read", "input": {}}],
    }}
    adapter, *_ = _adapter(tmp_path, monkeypatch, [*_EVENTS[:-1], child, child, _RESULT])
    result = adapter.run(turn)
    assert result.metrics.input_tokens == 45 and result.metrics.output_tokens == 12
    assert result.metrics.tool_name_counts == {"Bash": 1, "Read": 1}
    assert result.metrics.usage_status == "partial"
