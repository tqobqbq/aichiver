"""End-to-end tests of aichiver's host bridge over migagent's native CLI, TUI and HTTP adapters."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from migagent import AgentRequest, ProcessOutcome, UpstreamPolicy, default_profile
from migagent.agents import cli_transport

from aichiver.authoring.execution import SceneExecutor
from aichiver.authoring.execution_policy import Scene, default_execution_policy
from aichiver.authoring.generation.terminal import ControlEnvelope, DiscoveryEnvelope
from aichiver.authoring.llm import (
    AdapterContext,
    AuthoringProcessCancelled,
    LLMError,
)
from aichiver.crawl.learning.llm_labels import AUTO_LABELS_CALL
from aichiver.crawl.learning.providers import PageLabelOutput

_CODEX_EVENTS = (
    {"type": "thread.started", "thread_id": "thread-1"},
    {"type": "turn.started"},
    {"type": "item.completed", "item": {"id": "1", "type": "command_execution"}},
    {"type": "item.completed", "item": {"id": "2", "type": "web_search"}},
    {"type": "item.completed", "item": {"id": "3", "type": "agent_message"}},
    {"type": "turn.completed", "usage": {"input_tokens": 40, "cached_input_tokens": 30, "output_tokens": 4}},
)
_CODEX_STDOUT = "".join(json.dumps(event) + "\n" for event in _CODEX_EVENTS)

_CLAUDE_ASSISTANT = {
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
_CLAUDE_RESULT = {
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
}
_CLAUDE_EVENTS = [
    {"type": "system", "subtype": "init", "session_id": "claude-session"},
    _CLAUDE_ASSISTANT,
    _CLAUDE_ASSISTANT,
    _CLAUDE_RESULT,
]


def _context(tmp_path: Path, events: list[dict] | None = None) -> AdapterContext:
    return AdapterContext(
        {"AICHIVER_DATABASE_URL": "postgresql://localhost/example"},
        tmp_path / "cgroup",
        17,
        None if events is None else events.append,
    )


def _policy(adapter: str = "codex", *, max_retries: int = 0, **profile_updates):
    policy = default_execution_policy(upstream=UpstreamPolicy(enabled=False))
    prof = default_profile(adapter).model_copy(update=profile_updates)
    policy.configuration.profiles = [prof]
    for rule in policy.configuration.scenes.values():
        rule.profiles = [prof.id]
        rule.retry.max_retries = max_retries
    return policy


def _mock_cli_process(monkeypatch, handler):
    from migagent import cgroup as mig_cgroup

    created: list[tuple[Path, str | None, Path]] = []
    settled: list[Path] = []

    def fake_create(self, owner=None, *, root=None):
        resolved = Path(self._resolve_root(root))
        leaf = resolved / f"leaf-{len(created) + 1}"
        pkg = None if owner == "discovery" or owner is None else int(str(owner).removeprefix("p"))
        created.append((resolved, pkg, leaf))
        return SimpleNamespace(path=leaf, kill=lambda: None, settle=lambda **_kw: settled.append(leaf))

    def fake_run(argv, **kwargs):
        root, package_id, leaf = created[-1]
        assert argv[4].endswith("_cgroup_exec.py")
        assert argv[5] == str(leaf)
        assert kwargs.get("replace_env") is True
        assert callable(kwargs.get("on_terminate"))
        return handler(argv[7:], root=root, package_id=package_id, **kwargs)

    monkeypatch.setattr(mig_cgroup.CgroupContainment, "create", fake_create)
    monkeypatch.setattr(cli_transport, "run_process", fake_run)
    return created, settled


def _codex_proc(calls: list[dict[str, object]], *, returncode=0, stdout=_CODEX_STDOUT, final=None):
    def run(argv, *, root, package_id, on_line, environment=None, **_kwargs):
        calls.append({"argv": argv, "env": environment, "cgroup_root": root, "package_id": package_id})
        for line in stdout.splitlines():
            on_line("stdout", line)
        if "--output-last-message" in argv:
            message = Path(argv[argv.index("--output-last-message") + 1])
            message.write_text(
                json.dumps({"action": "submit", "reason": "ready", "bind_apexes": []}) if final is None else final,
                encoding="utf-8",
            )
        return ProcessOutcome(returncode, "succeeded" if returncode == 0 else "failed", 0.1)

    return run


def test_codex_runs_via_migagent_with_cgroup_env_strip_proxy_exclusion_and_resume(tmp_path, monkeypatch):
    calls, events = [], []
    created, settled = _mock_cli_process(monkeypatch, _codex_proc(calls))
    monkeypatch.setenv("AICHIVER_TEST_INHERITED", "should-be-stripped")

    policy = _policy("codex", model="gpt-5.6-luna", effort="max")
    policy.configuration.scenes[Scene.INITIAL_GENERATION.value].session_mode = "resume"
    executor = SceneExecutor(lambda: policy)
    ctx = _context(tmp_path, events)

    first = executor.run(
        ControlEnvelope,
        AgentRequest(
            cwd=tmp_path, prompt="author", scene=Scene.INITIAL_GENERATION.value, timeout_seconds=60,
            scope_path=[Scene.INITIAL_GENERATION.scope], output_mode="json", output_schema=ControlEnvelope.model_json_schema(),
        ),
        ctx,
    )
    second = executor.run(
        ControlEnvelope,
        AgentRequest(
            cwd=tmp_path, prompt="repair", scene=Scene.INITIAL_GENERATION.value, timeout_seconds=60,
            scope_path=[Scene.INITIAL_GENERATION.scope], output_mode="json", output_schema=ControlEnvelope.model_json_schema(),
            session_id=first.session_id, previous_profile=policy.configuration.profiles[0],
        ),
        ctx,
    )
    fresh, resumed = (call["argv"] for call in calls)
    assert fresh[:2] == ["codex", "exec"] and "resume" not in fresh
    assert "--ephemeral" not in fresh and "--ephemeral" not in resumed
    assert 'shell_environment_policy.exclude=["*_PROXY"]' in fresh
    assert 'model_reasoning_effort="max"' in fresh
    assert fresh[-1] == "-"
    assert resumed[:3] == ["codex", "exec", "resume"] and resumed[-2:] == ["thread-1", "-"]
    assert "AICHIVER_TEST_INHERITED" not in calls[0]["env"]
    assert calls[0]["env"]["AICHIVER_DATABASE_URL"] == "postgresql://localhost/example"
    assert calls[0]["package_id"] == 17
    assert calls[0]["cgroup_root"] == tmp_path / "cgroup"
    assert len(created) == len(settled) == 2
    assert first.validated_output.model_dump() == second.validated_output.model_dump() == {"action": "submit", "reason": "ready", "bind_apexes": []}
    assert first.session_id == second.session_id == "thread-1"
    assert first.metrics().input_tokens == 40
    assert first.metrics().cached_input_tokens == 30
    assert first.metrics().output_tokens == 4
    assert first.metrics().tool_call_count == 2
    assert first.metrics().tool_name_counts == {"command_execution": 1, "web_search": 1}
    assert first.metrics().model_invoked is True
    assert first.metrics().usage_status == "complete"
    finished = [event for event in events if event.get("event") == "attempt_finished"]
    assert len(finished) == 2 and finished[0]["session_id"] == "thread-1"


def test_claude_uses_configured_permissions_and_deduplicates_subagent_usage(tmp_path, monkeypatch):
    calls, events = [], []
    child = {
        **_CLAUDE_ASSISTANT,
        "parent_tool_use_id": "parent",
        "message": {
            "id": "child",
            "usage": {"input_tokens": 900},
            "content": [{"type": "tool_use", "id": "child-tool", "name": "Read", "input": {}}],
        },
    }
    stream = "".join(json.dumps(ev) + "\n" for ev in [*_CLAUDE_EVENTS[:-1], child, child, _CLAUDE_RESULT])

    def run(argv, *, root, package_id, on_line, environment=None, **_kwargs):
        calls.append({"argv": argv, "env": environment, "cgroup_root": root, "package_id": package_id})
        for line in stream.splitlines():
            on_line("stdout", line)
        return ProcessOutcome(0, "succeeded", 0.1)

    _mock_cli_process(monkeypatch, run)
    monkeypatch.setenv("AICHIVER_SECRET_LEAK", "strip-me")
    policy = _policy("claude", model="sonnet", effort="high")
    policy.configuration.profiles[0].extra_args = ["--permission-mode", "acceptEdits", "--settings", '{"ultracode":true}']
    executor = SceneExecutor(lambda: policy)
    result = executor.run(
        ControlEnvelope,
        AgentRequest(
            cwd=tmp_path, prompt="author", scene=Scene.INITIAL_GENERATION.value, timeout_seconds=60,
            scope_path=[Scene.INITIAL_GENERATION.scope], output_mode="json", output_schema=ControlEnvelope.model_json_schema(),
        ),
        _context(tmp_path, events),
    )
    argv = calls[0]["argv"]
    assert argv[0] == "claude1"
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits"
    assert json.loads(argv[argv.index("--settings") + 1]) == {"ultracode": True}
    assert "AICHIVER_SECRET_LEAK" not in calls[0]["env"]
    assert result.session_id == "claude-session"
    assert result.validated_output.model_dump() == _CLAUDE_RESULT["structured_output"]
    assert result.metrics().input_tokens == 45
    assert result.metrics().cached_input_tokens == 30
    assert result.metrics().output_tokens == 12
    assert result.metrics().tool_name_counts == {"Bash": 1, "Read": 1}
    assert result.metrics().usage_status == "partial"
    finished = [event for event in events if event.get("event") == "attempt_finished"]
    assert finished[0]["raw_response"]["subtype"] == "success"


@pytest.mark.parametrize(
    ("adapter", "stdout"),
    [
        (
            "antigravity",
            json.dumps({"event": "init", "conversation_id": "agy-1"})
            + "\n"
            + json.dumps({
                "event": "result",
                "result": {
                    "status": "SUCCESS",
                    "conversation_id": "agy-1",
                    "structured_output": {"action": "skip", "package_id": None, "apex_id": None, "reason": "no value"},
                    "usage": {"input_tokens": 20, "output_tokens": 5, "thinking_tokens": 3},
                },
            })
            + "\n",
        ),
        (
            "droid",
            json.dumps({
                "type": "completion",
                "session_id": "droid-1",
                "finalText": '{"action":"skip","package_id":null,"apex_id":null,"reason":"no value"}',
                "usage": {"input_tokens": 11, "output_tokens": 4},
            })
            + "\n",
        ),
    ],
)
def test_antigravity_and_droid_cli_adapters_run_inside_host_cgroup(tmp_path, monkeypatch, adapter, stdout):
    calls = []

    def run(argv, *, root, package_id, on_line, **_kwargs):
        calls.append({"argv": argv, "cgroup_root": root, "package_id": package_id})
        for line in stdout.splitlines():
            on_line("stdout", line)
        return ProcessOutcome(0, "succeeded", 0.1)

    _mock_cli_process(monkeypatch, run)
    policy = _policy(adapter)
    executor = SceneExecutor(lambda: policy)
    res = executor.run(
        DiscoveryEnvelope,
        AgentRequest(
            cwd=tmp_path, prompt="select", scene=Scene.DISCOVERY.value, timeout_seconds=60,
            scope_path=[Scene.DISCOVERY.scope], output_mode="json", output_schema=DiscoveryEnvelope.model_json_schema(),
        ),
        _context(tmp_path),
    )
    assert res.validated_output.action == "skip"
    assert calls[0]["cgroup_root"] == tmp_path / "cgroup"
    assert res.metrics().adapter == adapter
    assert res.metrics().input_tokens > 0


def test_http_adapter_runs_stateless_page_labeling_without_cgroup(tmp_path, monkeypatch):
    class FakeResponse:
        status_code = 200

        def __init__(self):
            self.headers: dict[str, str] = {}

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "status": "completed",
                "output_text": '{"direct":"strong","discovery":"useful"}',
                "usage": {"input_tokens": 50, "output_tokens": 8},
            }

    def send(**kwargs):
        from aichiver.crawl.learning.llm_labels import PAGE_LABEL_INSTRUCTIONS

        assert kwargs["json"]["instructions"] == PAGE_LABEL_INSTRUCTIONS
        schema_format = kwargs["json"]["text"]["format"]
        assert schema_format == {
            "type": "json_schema", "name": AUTO_LABELS_CALL.name, "strict": True,
            "schema": PageLabelOutput.model_json_schema(),
        }
        return FakeResponse()

    monkeypatch.setattr(requests, "request", send)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    policy = default_execution_policy(upstream=UpstreamPolicy(enabled=False))
    http_prof = default_profile("openai_responses").model_copy(update={"id": "http-label"})
    policy.configuration.profiles.append(http_prof)
    policy.configuration.scenes[Scene.AUTO_LABELS.value].profiles = ["http-label"]

    events = []
    executor = SceneExecutor(lambda: policy)
    res = executor.run(
        PageLabelOutput,
        AUTO_LABELS_CALL.build_request(
            policy.configuration, cwd=tmp_path, values={"payload": "label this"},
            scope_path=[Scene.AUTO_LABELS.scope], timeout_seconds=60,
        ),
        AdapterContext({}, authoring_cgroup_root=None, on_event=events.append),
    )
    assert res.validated_output.direct.value == "strong"
    assert res.validated_output.discovery.value == "useful"
    assert res.metrics().adapter == "openai_responses"
    assert res.metrics().input_tokens == 50
    assert res.metrics().output_tokens == 8
    finished = [event for event in events if event.get("event") == "attempt_finished"]
    assert finished[0]["raw_response"] == '{"direct":"strong","discovery":"useful"}'


def test_cli_containment_is_required_and_escapes_without_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_transport, "run_process", pytest.fail)
    policy = _policy("codex")
    policy.configuration.profiles.append(default_profile("claude").model_copy(update={"id": "backup"}))
    policy.configuration.scenes[Scene.INITIAL_GENERATION.value].profiles.append("backup")
    executor = SceneExecutor(lambda: policy)
    with pytest.raises(LLMError, match="containment"):
        executor.run(
            ControlEnvelope,
            AgentRequest(
                cwd=tmp_path, prompt="task", scene=Scene.INITIAL_GENERATION.value, timeout_seconds=60,
                scope_path=[Scene.INITIAL_GENERATION.scope], output_mode="json", output_schema=ControlEnvelope.model_json_schema(),
            ),
            AdapterContext({}, authoring_cgroup_root=None),
        )


def test_pydantic_validation_failure_records_raw_response_and_falls_back(tmp_path, monkeypatch):
    bad = '{"action":"refuse","reason":"cannot finish","bind_apexes":["example.com"]}'
    good = '{"action":"submit","reason":"ok","bind_apexes":[]}'
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        if argv[0] == "codex":
            return _codex_proc([], final=bad)(argv, **kwargs)
        stream = json.dumps({**_CLAUDE_RESULT, "structured_output": json.loads(good)}) + "\n"
        for line in stream.splitlines():
            kwargs["on_line"]("stdout", line)
        return ProcessOutcome(0, "succeeded", 0.1)

    _mock_cli_process(monkeypatch, run)
    policy = _policy("codex")
    policy.configuration.profiles.append(default_profile("claude").model_copy(update={"id": "backup"}))
    policy.configuration.scenes[Scene.INITIAL_GENERATION.value].profiles.append("backup")
    events = []
    result = SceneExecutor(lambda: policy).run(
        ControlEnvelope,
        AgentRequest(
            cwd=tmp_path, prompt="task", scene=Scene.INITIAL_GENERATION.value, timeout_seconds=60,
            scope_path=[Scene.INITIAL_GENERATION.scope], output_mode="json", output_schema=ControlEnvelope.model_json_schema(),
        ),
        _context(tmp_path, events=events),
    )
    assert len(calls) == 2
    assert result.validated_output.action == "submit"
    finished = [event for event in events if event.get("event") == "attempt_finished"]
    assert finished[0]["raw_response"] == bad
    assert finished[0]["error_category"] == "output_invalid"


def test_rollout_delta_recovers_partial_cost_on_encrypted_content_error(tmp_path, monkeypatch):
    home = tmp_path / "codex_home"
    rollout = home / "sessions" / "2026" / "rollout-date-damaged.jsonl"
    rollout.parent.mkdir(parents=True, exist_ok=True)

    def write_rollout(**usage):
        with rollout.open("a", encoding="utf-8") as stream:
            stream.write(
                json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": usage}}})
                + "\n"
            )

    write_rollout(input_tokens=100, cached_input_tokens=80, output_tokens=10)
    failed = "".join(
        json.dumps(ev) + "\n"
        for ev in (
            {"type": "thread.started", "thread_id": "damaged"},
            {"type": "turn.started"},
            {"type": "turn.failed", "error": {"code": "invalid_encrypted_content"}},
        )
    )

    def run(argv, **kwargs):
        write_rollout(input_tokens=160, cached_input_tokens=130, output_tokens=17)
        return _codex_proc([], returncode=1, stdout=failed)(argv, **kwargs)

    _mock_cli_process(monkeypatch, run)
    policy = _policy("codex")
    policy.configuration.scenes[Scene.VALIDATION_REPAIR.value].session_mode = "resume"
    ctx = _context(tmp_path)
    ctx.environment["CODEX_HOME"] = str(home)
    with pytest.raises(LLMError) as caught:
        SceneExecutor(lambda: policy).run(
            ControlEnvelope,
            AgentRequest(
                cwd=tmp_path, prompt="repair", scene=Scene.VALIDATION_REPAIR.value, timeout_seconds=60,
                scope_path=[Scene.VALIDATION_REPAIR.scope], output_mode="json", output_schema=ControlEnvelope.model_json_schema(),
                session_id="damaged", previous_profile=policy.configuration.profiles[0],
            ),
            ctx,
        )
    assert caught.value.metrics.failure_category == "invalid_encrypted_content"
    assert caught.value.retryable is False
    assert caught.value.metrics.input_tokens == 60
    assert caught.value.metrics.cached_input_tokens == 50
    assert caught.value.metrics.output_tokens == 7
    assert caught.value.metrics.usage_status == "partial"


def test_cancellation_and_timeout_preserve_partial_metrics(tmp_path, monkeypatch):
    def timed_out(argv, *, on_line, **_kwargs):
        del argv
        for line in _CODEX_STDOUT.splitlines():
            on_line("stdout", line)
        return ProcessOutcome(None, "timeout", 0.1)

    _mock_cli_process(monkeypatch, timed_out)
    policy = _policy("codex")
    with pytest.raises(LLMError, match="timed out") as raised:
        SceneExecutor(lambda: policy).run(
            ControlEnvelope,
            AgentRequest(
                cwd=tmp_path, prompt="task", scene=Scene.INITIAL_GENERATION.value, timeout_seconds=60,
                scope_path=[Scene.INITIAL_GENERATION.scope], output_mode="json", output_schema=ControlEnvelope.model_json_schema(),
            ),
            _context(tmp_path),
        )
    assert raised.value.metrics.timed_out is True
    assert raised.value.metrics.tool_call_count == 2

    def cancelled(argv, *, on_line, **_kwargs):
        del argv
        for line in _CODEX_STDOUT.splitlines():
            on_line("stdout", line)
        return ProcessOutcome(None, "cancelled", 0.1)

    _mock_cli_process(monkeypatch, cancelled)
    with pytest.raises(AuthoringProcessCancelled) as stopped:
        SceneExecutor(lambda: policy).run(
            ControlEnvelope,
            AgentRequest(
                cwd=tmp_path, prompt="task", scene=Scene.INITIAL_GENERATION.value, timeout_seconds=60,
                scope_path=[Scene.INITIAL_GENERATION.scope], output_mode="json", output_schema=ControlEnvelope.model_json_schema(),
            ),
            _context(tmp_path),
        )
    assert stopped.value.metrics.output_tokens == 4
