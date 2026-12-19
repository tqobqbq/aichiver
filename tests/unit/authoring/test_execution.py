from shlex import split
from types import SimpleNamespace

import pytest
from migagent import (
    DEFAULT_REGISTRY,
    AdapterResult,
    AgentRequest,
    BaseHook,
    CallOverride,
    ErrorInfo,
    UpstreamPolicy,
    default_profile,
    preview_call,
)
from pydantic import ValidationError

from aichiver.authoring.execution import SceneExecutor, aichiver_adapter_options
from aichiver.authoring.execution_policy import (
    ExecutionPolicy,
    Scene,
    default_execution_policy,
)
from aichiver.authoring.llm import (
    AdapterContext,
    AuthoringProcessCancelled,
    LLMError,
)
from tests.helpers.llm import ObjectOutput, fake_retry_clock


@pytest.fixture(autouse=True)
def backoff(monkeypatch):
    return fake_retry_clock(monkeypatch)


def policy_with_fallback(*, upstream_enabled: bool = False):
    policy = default_execution_policy(upstream=UpstreamPolicy(enabled=upstream_enabled))
    policy.configuration.profiles.append(
        default_profile("claude").model_copy(
            update={"id": "second", "model": "fallback-model"}
        )
    )
    policy.configuration.scenes[Scene.INITIAL_GENERATION.value].profiles.append("second")
    return policy


def request(tmp_path, scene=Scene.INITIAL_GENERATION, *, model=ObjectOutput, prompt="original task", **changes):
    return AgentRequest(
        cwd=tmp_path, scene=scene.value, scope_path=[scene.scope], prompt=prompt,
        output_mode="json", output_schema=model.model_json_schema(), **changes,
    )


def make_factory(handler):
    class FakeAdapter:
        def run(
            self,
            req,
            profile,
            *,
            run_dir,
            session_id=None,
            fork=False,
            cancel_event,
            environment=None,
            on_event=None,
        ):
            del run_dir, fork, cancel_event, environment
            return handler(req, profile, session_id, on_event)

    return lambda _name: FakeAdapter()


def ok(output=None, *, session_id=None, input_tokens=0, cached_input_tokens=0, usage_status="complete"):
    return AdapterResult(
        status="succeeded",
        session_id=session_id,
        structured_output={} if output is None else output,
        usage={"input_tokens": input_tokens, "cached_input_tokens": cached_input_tokens},
        usage_status=usage_status,
        elapsed_seconds=0.1,
    )


def fail(category, message="failed", *, input_tokens=0, cached_input_tokens=0, usage_status="complete"):
    return AdapterResult(
        status="failed",
        error=ErrorInfo(category=category, message=message),
        usage={"input_tokens": input_tokens, "cached_input_tokens": cached_input_tokens},
        usage_status=usage_status,
        elapsed_seconds=0.1,
    )


@pytest.mark.parametrize(("explicit", "scene_mode", "expected"), [
    ("resume", "new", "previous-thread"),
    ("new", "resume", None),
])
def test_explicit_conversation_intent_overrides_the_scene_default(tmp_path, explicit, scene_mode, expected):
    policy, calls = default_execution_policy(), []
    policy.configuration.scenes[Scene.MANUAL_REPAIR.value].session_mode = scene_mode

    def handler(req, profile, session_id, on_event):
        calls.append((req, profile, session_id))
        return ok()

    prof = policy.configuration.profiles[0]
    SceneExecutor(lambda: policy, adapter_factory=make_factory(handler)).run(
        ObjectOutput,
        request(tmp_path, Scene.MANUAL_REPAIR, session_id="previous-thread", session_mode=explicit, previous_profile=prof),
        AdapterContext(environment={}),
    )
    assert calls[0][2] == expected


def test_unavailable_provider_context_is_reported_when_continuing(tmp_path):
    events = []
    policy = default_execution_policy()
    SceneExecutor(lambda: policy, adapter_factory=make_factory(lambda *_: ok())).run(
        ObjectOutput,
        request(tmp_path, Scene.MANUAL_REPAIR, session_mode="resume"),
        AdapterContext(environment={}, on_event=events.append),
    )
    reset = next(event for event in events if event["event"] == "session_reset")
    assert reset["reason"] == "session_unavailable"


@pytest.mark.parametrize(
    "category",
    [
        "authentication",
        "invalid_encrypted_content",
        "invalid_json",
        "output_invalid",
        "process_error",
        "unrecognized",
    ],
)
def test_nonretryable_failure_advances_immediately(category, tmp_path, backoff):
    policy, calls = policy_with_fallback(), []
    workspace_file = tmp_path / "completed.py"

    def handler(req, profile, session_id, on_event):
        calls.append((req, profile, session_id))
        if len(calls) == 1:
            workspace_file.write_text("completed work")
            on_event({"event": "provider_session", "session_id": "partial-thread"})
            return fail(category, input_tokens=7)
        assert workspace_file.read_text() == "completed work"
        assert session_id is None
        assert "original task" in req.prompt
        return ok({"action": "submit"}, input_tokens=5)

    executor = SceneExecutor(lambda: policy, adapter_factory=make_factory(handler))
    result = executor.run(
        ObjectOutput,
        request(tmp_path),
        AdapterContext({}, authoring_cgroup_root=tmp_path),
    )
    assert [profile.adapter for _, profile, _ in calls] == ["codex", "claude"]
    assert result.metrics().input_tokens == 12
    assert result.metrics().attempt_count == 2
    assert backoff[1] == []


@pytest.mark.parametrize("category", [
    "rate_limit",
    "provider_unavailable",
    "usage_limit",
    "model_unavailable",
    "timeout",
])
@pytest.mark.parametrize("candidate_count", [1, 3])
def test_retryable_failure_exhausts_each_candidate_before_advancing(
    tmp_path, backoff, category, candidate_count,
):
    policy, calls, events = default_execution_policy(upstream=UpstreamPolicy(enabled=False)), [], []
    candidates = [policy.configuration.profiles[0]]
    for number in range(1, candidate_count):
        candidate = default_profile().model_copy(update={"id": f"candidate-{number}", "model": f"model-{number}"})
        policy.configuration.profiles.append(candidate)
        candidates.append(candidate)
    policy.configuration.scenes[Scene.INITIAL_GENERATION.value].profiles = [
        profile.id for profile in candidates
    ]

    def handler(req, profile, session_id, on_event):
        calls.append((req, profile, session_id))
        return fail(category, f"failed {profile.model}", input_tokens=7)

    with pytest.raises(LLMError) as raised:
        SceneExecutor(lambda: policy, adapter_factory=make_factory(handler)).run(
            ObjectOutput, request(tmp_path), AdapterContext({}, on_event=events.append)
        )
    assert [profile.model for _, profile, _ in calls] == [
        profile.model for profile in candidates for _ in range(11)
    ]
    assert backoff[1] == [60 * 1.5 ** i for i in range(10)] * candidate_count
    scheduled = [event for event in events if event["event"] == "retry_scheduled"]
    assert [(event["profile_id"], event["retry"]) for event in scheduled] == [
        (profile.id, retry) for profile in candidates for retry in range(1, 11)
    ]
    assert raised.value.metrics.attempt_count == 11 * candidate_count
    assert raised.value.metrics.input_tokens == 77 * candidate_count
    assert str(raised.value) == f"failed {candidates[-1].model}"
    assert raised.value.retryable


@pytest.mark.parametrize("category", [
    "rate_limit",
    "provider_unavailable",
    "usage_limit",
    "model_unavailable",
    "timeout",
])
def test_retry_resumes_partial_work_and_combines_usage_once(tmp_path, backoff, category):
    policy, calls = policy_with_fallback(), []
    policy.configuration.scenes[Scene.INITIAL_GENERATION.value].session_mode = "new"

    def handler(req, profile, session_id, on_event):
        calls.append((req, profile, session_id))
        if len(calls) == 1:
            on_event({"event": "provider_session", "session_id": "partial"})
            (tmp_path / "work").write_text("keep")
            return fail(category, "capacity", input_tokens=7, cached_input_tokens=3, usage_status="partial")
        assert session_id == "partial"
        assert (tmp_path / "work").read_text() == "keep"
        return ok(session_id="partial", input_tokens=5)

    result = SceneExecutor(lambda: policy, adapter_factory=make_factory(handler)).run(
        ObjectOutput, request(tmp_path), AdapterContext({}),
    )
    assert result.metrics().input_tokens == 12 and result.metrics().cached_input_tokens == 3
    assert result.metrics().attempt_count == 2 and result.metrics().usage_status == "partial"
    assert [profile.adapter for _, profile, _ in calls] == ["codex", "codex"]
    assert backoff[1] == [60]


@pytest.mark.parametrize("category", ["authentication", "usage_limit"])
@pytest.mark.parametrize(("explicit", "scene_mode"), [("new", "resume"), (None, "new")])
def test_fallback_resumes_current_flow_regardless_of_entry_policy(
    tmp_path, category, explicit, scene_mode,
):
    policy, calls = default_execution_policy(), []
    first = policy.configuration.profiles[0]
    policy.configuration.profiles.append(first.model_copy(update={
        "id": "second", "model": "second-model", "effort": "low", "upstream_key": "codex:second",
    }))
    policy.configuration.scenes[Scene.INITIAL_GENERATION.value].profiles.append("second")
    policy.configuration.scenes[Scene.INITIAL_GENERATION.value].session_mode = scene_mode

    def handler(req, profile, session_id, on_event):
        calls.append((req, profile, session_id))
        if profile.model == first.model:
            on_event({"event": "provider_session", "session_id": "current-flow"})
            return fail(category)
        return ok(session_id="current-flow")

    result = SceneExecutor(lambda: policy, adapter_factory=make_factory(handler)).run(
        ObjectOutput,
        request(tmp_path, Scene.INITIAL_GENERATION, session_id="previous-flow", session_mode=explicit),
        AdapterContext({}),
    )
    assert calls[0][2] is None
    assert all(session_id == "current-flow" for _, _, session_id in calls[1:])
    assert calls[-1][1].model == "second-model"
    assert result.session_id == "current-flow"


@pytest.mark.parametrize(("changes", "session"), [
    ({"command": "/other/codex"}, "partial"),
    ({"extra_args": ["--profile", "other"]}, "partial"),
    ({"adapter": "claude", "command": "claude1"}, "partial"),
    ({}, None),
])
def test_fallback_without_a_compatible_session_sends_full_context(tmp_path, changes, session):
    policy, calls = default_execution_policy(), []
    policy.configuration.profiles.append(policy.configuration.profiles[0].model_copy(update={"id": "second", **changes}))
    policy.configuration.scenes[Scene.INITIAL_GENERATION.value].profiles.append("second")

    def handler(req, profile, session_id, on_event):
        calls.append((req, profile, session_id))
        if len(calls) == 1:
            (tmp_path / "work").write_text("keep")
            if session:
                on_event({"event": "provider_session", "session_id": session})
            return fail("output_invalid", "invalid output")
        assert session_id is None and req.prompt.startswith("original task")
        assert (tmp_path / "work").read_text() == "keep"
        return ok()

    SceneExecutor(lambda: policy, adapter_factory=make_factory(handler)).run(
        ObjectOutput, request(tmp_path, Scene.INITIAL_GENERATION, system_prompt="SYS"), AdapterContext({}),
    )
    assert len(calls) == 2


def test_last_unclassified_failure_ends_without_losing_previous_usage(tmp_path, backoff):
    policy, calls = policy_with_fallback(), []

    def handler(req, profile, session_id, on_event):
        calls.append((req, profile, session_id))
        if len(calls) == 1:
            return fail("output_invalid", "invalid output", input_tokens=7)
        return fail("process_error", "unclassified failure", usage_status="unavailable")

    with pytest.raises(LLMError, match="unclassified failure") as caught:
        SceneExecutor(lambda: policy, adapter_factory=make_factory(handler)).run(
            ObjectOutput, request(tmp_path), AdapterContext({}),
        )
    assert len(calls) == 2 and backoff[1] == []
    assert caught.value.metrics.input_tokens == 7 and caught.value.metrics.attempt_count == 2
    assert caught.value.metrics.failure_category == "process_error" and not caught.value.metrics.timed_out
    assert caught.value.metrics.usage_status == "partial"


def test_persisted_scene_retry_settings_control_migagent_fallback(tmp_path, backoff):
    policy = policy_with_fallback()
    policy.configuration.scenes[Scene.INITIAL_GENERATION.value].retry.max_retries = 1
    policy.configuration.scenes[Scene.INITIAL_GENERATION.value].retry.initial_delay = 7
    saved = ExecutionPolicy.model_validate_json(policy.model_dump_json())
    calls = []

    def handler(req, profile, session_id, on_event):
        calls.append(profile.adapter)
        if profile.adapter == "codex":
            return fail("provider_unavailable", "capacity")
        return ok()

    result = SceneExecutor(lambda: saved, adapter_factory=make_factory(handler)).run(
        ObjectOutput, request(tmp_path), AdapterContext({}),
    )
    assert calls == ["codex", "codex", "claude"]
    assert backoff[1] == [7]
    assert result.metrics().attempt_count == 3


def test_deadline_during_backoff_keeps_recoverable_error_and_usage(tmp_path, backoff):
    calls = []

    def handler(req, profile, session_id, on_event):
        calls.append(profile)
        return fail("provider_unavailable", "capacity", input_tokens=7)

    with pytest.raises(LLMError, match="deadline") as raised:
        SceneExecutor(
            lambda: default_execution_policy(upstream=UpstreamPolicy(enabled=False)),
            adapter_factory=make_factory(handler),
        ).run(
            ObjectOutput, request(tmp_path, Scene.INITIAL_GENERATION, timeout_seconds=75), AdapterContext({}),
        )
    assert backoff[1] == [60, 15] and len(calls) == 2
    assert raised.value.metrics.input_tokens == 14 and raised.value.timed_out


def test_cancellation_interrupts_backoff_without_another_call(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    waiting, context, calls = Event(), AdapterContext({}), []

    def wait(cancel_event, seconds):
        waiting.set()
        assert cancel_event.wait(3)

    fake_retry_clock(monkeypatch, wait)

    def handler(req, profile, session_id, on_event):
        calls.append(profile)
        return fail("provider_unavailable", "capacity", input_tokens=7)

    with ThreadPoolExecutor(max_workers=1) as pool:
        call = pool.submit(
            SceneExecutor(default_execution_policy, adapter_factory=make_factory(handler)).run,
            ObjectOutput, request(tmp_path), context,
        )
        try:
            assert waiting.wait(3)
        finally:
            context.cancel_event.set()
        with pytest.raises(AuthoringProcessCancelled) as raised:
            call.result(timeout=3)
    assert len(calls) == 1 and raised.value.metrics.input_tokens == 7


def test_cancelling_a_fallback_keeps_usage_from_all_attempts(tmp_path):
    policy = policy_with_fallback()
    calls = []

    def handler(req, profile, session_id, on_event):
        calls.append(profile)
        if len(calls) == 1:
            return fail("authentication", "authentication failed", input_tokens=7)
        return AdapterResult(
            status="cancelled",
            error=ErrorInfo(category="cancelled", message="operator cancelled"),
            usage={"input_tokens": 4},
            model_invoked=True,
        )

    with pytest.raises(AuthoringProcessCancelled) as raised:
        SceneExecutor(lambda: policy, adapter_factory=make_factory(handler)).run(
            ObjectOutput, request(tmp_path), AdapterContext({})
        )
    assert raised.value.metrics.input_tokens == 11
    assert raised.value.metrics.attempt_count == 2


def test_next_fallback_and_next_call_read_the_latest_saved_profiles(tmp_path):
    policy, calls = policy_with_fallback(), []

    def handler(req, profile, session_id, on_event):
        calls.append(profile)
        if len(calls) == 1:
            policy.configuration.profiles[-1] = policy.configuration.profiles[-1].model_copy(
                update={"model": "edited-during-call"}
            )
            return fail("output_invalid", "invalid output")
        return ok()

    executor = SceneExecutor(lambda: policy, adapter_factory=make_factory(handler))
    executor.run(ObjectOutput, request(tmp_path), AdapterContext({}))
    assert calls[1].model == "edited-during-call"
    policy.configuration.scenes[Scene.INITIAL_GENERATION.value].profiles = ["second"]
    policy.configuration.profiles[-1] = policy.configuration.profiles[-1].model_copy(
        update={"effort": "low", "command": "/opt/claude-wrapper"}
    )
    executor.run(ObjectOutput, request(tmp_path), AdapterContext({}))
    assert calls[2].executable == "/opt/claude-wrapper"
    assert calls[2].effort == "low"


def test_retry_keeps_current_candidate_and_reads_its_latest_configuration(tmp_path, backoff):
    policy, calls = policy_with_fallback(), []

    def handler(req, profile, session_id, on_event):
        calls.append(profile)
        if len(calls) == 1:
            policy.configuration.profiles[0] = policy.configuration.profiles[0].model_copy(
                update={"model": "edited-during-call"}
            )
            policy.configuration.scenes[Scene.INITIAL_GENERATION.value].profiles.reverse()
            return fail("rate_limit", "rate limited")
        return ok()

    SceneExecutor(lambda: policy, adapter_factory=make_factory(handler)).run(
        ObjectOutput, request(tmp_path), AdapterContext({}),
    )
    assert [profile.adapter for profile in calls] == ["codex", "codex"]
    assert calls[1].model == "edited-during-call"
    assert backoff[1] == [60]


@pytest.mark.parametrize(
    "mode,adapter,command,expected",
    [
        ("resume", "codex", "codex", "previous"),
        ("new", "codex", "codex", None),
        ("resume", "claude", "claude1", "session_unavailable"),
        ("resume", "codex", "/other/codex", "session_unavailable"),
    ],
)
def test_session_policy_only_resumes_a_compatible_cli(
    mode, adapter, command, expected, tmp_path
):
    policy = default_execution_policy()
    policy.configuration.profiles[0] = default_profile(adapter).model_copy(
        update={"command": command, "model": "different-model"}
    )
    policy.configuration.scenes[Scene.INITIAL_GENERATION.value].session_mode = mode
    calls = []

    def handler(req, profile, session_id, on_event):
        calls.append(session_id)
        return ok()

    executor = SceneExecutor(lambda: policy, adapter_factory=make_factory(handler))
    req = request(
        tmp_path,
        Scene.INITIAL_GENERATION,
        session_id="previous",
        previous_profile=default_profile("codex", model="old", effort="high"),
    )
    if expected == "session_unavailable":
        with pytest.raises(LLMError, match="cannot send to the original session"):
            executor.run(ObjectOutput, req, AdapterContext({}))
        assert calls == []
    else:
        executor.run(ObjectOutput, req, AdapterContext({}))
        assert calls[0] == expected


@pytest.mark.parametrize(
    "edit",
    [
        "missing_scene",
        "missing_profile",
        "duplicate_profile",
        "protocol_override",
        "claude_output_format",
        "invalid_effort",
        "long_profile_id",
    ],
)
def test_policy_rejects_invalid_references_and_protocol_overrides(edit):
    payload = default_execution_policy().model_dump(mode="json")
    cfg = payload["configuration"]
    if edit == "missing_scene":
        del cfg["scenes"]["initial_generation"]
    elif edit == "missing_profile":
        cfg["scenes"]["discovery"]["profiles"] = ["deleted"]
    elif edit == "duplicate_profile":
        cfg["scenes"]["discovery"]["profiles"] = ["default", "default"]
    elif edit == "claude_output_format":
        claude = default_profile("claude", id="cl").model_dump(mode="json")
        claude["extra_args"] = ["--output-format", "text"]
        cfg["profiles"].append(claude)
    elif edit == "invalid_effort":
        cfg["profiles"][1]["effort"] = "high"  # skip cannot set effort
    elif edit == "long_profile_id":
        cfg["profiles"][0]["id"] = "x" * 121
    else:
        cfg["profiles"][0]["extra_args"] = ["--output-format=text"]
    with pytest.raises(ValidationError):
        ExecutionPolicy.model_validate(payload)


@pytest.mark.parametrize("adapter", ["codex", "claude"])
def test_preview_uses_actual_command_builders_and_keeps_arguments_literal(adapter, tmp_path):
    profile = default_profile(adapter).model_copy(
        update={
            "command": "/opt/my cli",
            "model": "$(literal)",
            "extra_args": ["--option", "value with spaces"],
        }
    )
    options = aichiver_adapter_options()
    fresh_cmd = preview_call(
        AgentRequest(prompt="hi", cwd=tmp_path, session_mode="new"),
        profile, "new", tmp_path / "preview", adapter_options=options,
    )["shell_command"]
    resumed_cmd = preview_call(
        AgentRequest(prompt="hi", cwd=tmp_path, session_mode="resume", session_id="{session_id}"),
        profile, "resume", tmp_path / "preview", adapter_options=options,
    )["shell_command"]
    fresh, resumed = split(fresh_cmd), split(resumed_cmd)
    assert fresh[0] == resumed[0] == "/opt/my cli"
    assert fresh[fresh.index("--model") + 1] == "$(literal)"
    assert "value with spaces" in fresh
    assert "{session_id}" not in fresh and "{session_id}" in resumed


@pytest.mark.parametrize(("session_mode", "expect_system"), [("resume", None), ("new", "SYS")])
def test_only_a_continued_provider_session_omits_matching_system_prompt(session_mode, expect_system, tmp_path):

    policy = default_execution_policy()
    policy.configuration.scenes[Scene.VALIDATION_REPAIR.value].session_mode = session_mode
    calls = []

    def handler(req, profile, session_id, on_event):
        calls.append((req, session_id))
        return ok({"action": "submit"}, session_id="thread")

    turn = request(
        tmp_path,
        session_id="thread",
        scene=Scene.VALIDATION_REPAIR,
        system_prompt="SYS",
        previous_profile=default_profile("codex", model="default", effort="max"),
    )
    SceneExecutor(lambda: policy, adapter_factory=make_factory(handler)).run(
        ObjectOutput, turn, AdapterContext(environment={}),
    )
    assert calls[0][0].system_prompt == expect_system
    assert calls[0][0].prompt == "original task"
    assert calls[0][1] == ("thread" if session_mode == "resume" else None)


def test_attempt_callback_observes_the_actual_delta_and_fallback_request(tmp_path):

    policy = policy_with_fallback()
    policy.configuration.scenes[Scene.INITIAL_GENERATION.value].session_mode = "resume"
    sent, recorded = [], []

    class RecordAttempt(BaseHook):
        def before_attempt(self, attempt):
            recorded.append(attempt)

    def handler(req, profile, session_id, on_event):
        assert recorded[-1].turn_request.prompt == req.prompt
        assert recorded[-1].turn_request.system_prompt == req.system_prompt
        assert recorded[-1].session_id == session_id
        sent.append((req.system_prompt, req.prompt, session_id))
        if profile.adapter == "codex":
            return fail("output_invalid", "invalid output")
        return ok()

    # A strict session send only runs on a profile that can resume the session and never falls back to claude.
    with pytest.raises(LLMError, match="invalid output"):
        SceneExecutor(lambda: policy, adapter_factory=make_factory(handler)).run(
            ObjectOutput,
            request(
                tmp_path,
                Scene.INITIAL_GENERATION,
                session_id="previous-thread",
                system_prompt="SYS",
                previous_profile=default_profile("codex", model="old", effort="max"),
            ),
            AdapterContext({}),
            hooks=[RecordAttempt()],
        )
    assert len(recorded) == len(sent) == 1
    assert sent[0] == (None, "original task", "previous-thread")

    # A new session still falls back across providers and before_attempt observes both attempts.
    sent.clear()
    recorded.clear()
    policy.configuration.scenes[Scene.INITIAL_GENERATION.value].session_mode = "new"
    SceneExecutor(lambda: policy, adapter_factory=make_factory(handler)).run(
        ObjectOutput,
        request(tmp_path, Scene.INITIAL_GENERATION, system_prompt="SYS"),
        AdapterContext({}),
        hooks=[RecordAttempt()],
    )
    assert len(recorded) == len(sent) == 2
    assert sent[0] == ("SYS", "original task", None)
    assert sent[1] == ("SYS", "original task", None)


def test_migagent_hooks_upstream_default_shared_pool_and_call_overrides(tmp_path, backoff):
    from aichiver.authoring.generation import prompts as authoring_prompts
    from aichiver.authoring.generation import target_catalog
    from aichiver.crawl.learning import llm_labels

    assert {
        "discovery",
        "initial_generation",
        "validation_repair",
        "activation_repair",
        "manual_repair",
        "runtime_diagnosis",
        "package_zero",
        "manual_labels",
        "auto_labels",
    } <= set(DEFAULT_REGISTRY)

    policy = policy_with_fallback(upstream_enabled=True)
    cfg = policy.configuration
    assert cfg.upstream.enabled is True
    assert cfg.concurrency.total is None
    assert cfg.concurrency.scopes == {"authoring": 5, "labeling": 5}

    http_prof = default_profile("openai_responses").model_copy(update={"id": "http-label"})
    policy_http = default_execution_policy()
    policy_http.configuration.profiles.append(http_prof)
    policy_http.configuration.scenes[Scene.AUTO_LABELS.value].profiles = ["http-label"]
    ExecutionPolicy.model_validate(policy_http.model_dump(mode="json"))
    bad_http = policy_http.model_copy(deep=True)
    bad_http.configuration.scenes[Scene.INITIAL_GENERATION.value].profiles = ["http-label"]
    with pytest.raises(ValidationError, match="HTTP profile"):
        ExecutionPolicy.model_validate(bad_http.model_dump(mode="json"))

    calls = []

    def fallback_handler(req, profile, session_id, on_event):
        calls.append(profile.adapter)
        if profile.adapter == "codex":
            return fail("rate_limit", "429")
        return ok()

    executor = SceneExecutor(
        lambda: policy,
        adapter_factory=make_factory(fallback_handler),
        capacity_root=tmp_path / "cap",
    )
    executor.run(ObjectOutput, request(tmp_path), AdapterContext({}))
    assert calls == ["codex", "claude"]
    snapshot = {item["upstream_key"]: item for item in executor.capacity.snapshot_upstreams(policy.configuration)}
    assert snapshot["codex:codex"]["state"] == "cooling"
    executor.run(ObjectOutput, request(tmp_path), AdapterContext({}))
    assert calls == ["codex", "claude", "claude"]
    executor.capacity.reset_upstream("codex:codex")
    assert {item["upstream_key"]: item for item in executor.capacity.snapshot_upstreams(policy.configuration)}["codex:codex"]["state"] == "healthy"

    policy_with_override = default_execution_policy()
    policy_with_override.configuration.calls["aichiver.authoring"] = CallOverride(
        editable={
            "role": "Custom operator role.",
            "validation_repair": "Custom validation repair rule.",
        }
    )
    policy_with_override.configuration.calls["discovery"] = CallOverride(
        system_editable={"instructions": "Custom discovery instructions."}
    )
    policy_with_override.configuration.calls["aichiver.page_label"] = CallOverride(
        editable={"instructions": "Shared label instructions."}
    )
    live_cfg = policy_with_override.configuration
    rendered_authoring = authoring_prompts.authoring_request(
        cwd=tmp_path,
        design_principles="P",
        task_context={"apex_domain": "a.test", "apex_domain_id": 1, "target_package_id": 2, "operation": "create"},
        policy=live_cfg,
    )
    assert rendered_authoring.metadata["migagent_call"]["name"] == "initial_generation"
    assert "\n\nCustom operator role.\n\n" in (rendered_authoring.system_prompt or "")
    rendered_validation = authoring_prompts.authoring_request(
        cwd=tmp_path,
        design_principles="P",
        task_context={"apex_domain": "a.test", "apex_domain_id": 1, "target_package_id": 2, "operation": "create"},
        validation_summary={"error": "boom"},
        policy=live_cfg,
    )
    assert rendered_validation.metadata["migagent_call"]["name"] == "validation_repair"
    assert "\n\nCustom operator role.\n\n" in (rendered_validation.system_prompt or "")
    assert rendered_validation.prompt.startswith("Custom validation repair rule.")
    rendered_p0 = authoring_prompts.authoring_request(
        cwd=tmp_path,
        design_principles="P",
        task_context={"apex_domain": "a.test", "apex_domain_id": 1, "target_package_id": 0, "operation": "repair"},
        validation_summary={"error": "boom"},
        policy=live_cfg,
    )
    assert rendered_p0.metadata["migagent_call"]["name"] == "package_zero"
    assert rendered_p0.prompt.startswith("Custom validation repair rule.")
    rendered_discovery = target_catalog.discovery_request(
        SimpleNamespace(instruction=None, resolution=None), "a.test", cwd=tmp_path,
        subject_term="t", design_principles="P", package_ids=[], policy=live_cfg,
    )
    assert (rendered_discovery.system_prompt or "").endswith("Custom discovery instructions.")
    assert llm_labels.MANUAL_LABELS_CALL.render(live_cfg, values={"payload": "{}"})["system_prompt"] == "Shared label instructions."
    assert llm_labels.MANUAL_LABELS_CALL.render(live_cfg, values={"payload": "{}"})["prompt"] == "{}"
    assert llm_labels.AUTO_LABELS_CALL.render(live_cfg, values={"payload": "{}"})["system_prompt"] == "Shared label instructions."
    assert llm_labels.AUTO_LABELS_CALL.render(live_cfg, values={"payload": "{}"})["prompt"] == "{}"

    hook_events: list[str] = []

    class RecordingHook:
        name = "test_hook"

        def prepare(self, req):
            hook_events.append(f"prepare:{req.scene}")
            return req.model_copy(update={"prompt": req.prompt + "\n[hook]"})

        def finish(self, req, res):
            hook_events.append(f"finish:{res.status}")

    seen: list[str] = []
    SceneExecutor(
        default_execution_policy,
        adapter_factory=make_factory(lambda req, *_: seen.append(req.prompt) or ok()),
        hooks=[RecordingHook()],
    ).run(ObjectOutput, request(tmp_path), AdapterContext({}))
    assert seen[0].endswith("\n[hook]")
    assert hook_events == ["prepare:initial_generation", "finish:succeeded"]


def test_tripped_upstream_zero_attempt_failure_remains_retryable(tmp_path):
    policy = default_execution_policy(
        upstream=UpstreamPolicy(
            enabled=True,
            max_consecutive_failures=1,
            initial_delay=10,
            max_delay=10,
        )
    )
    calls = []

    def handler(req, profile, session_id, on_event):
        calls.append(profile.id)
        return fail("rate_limit", "429")

    executor = SceneExecutor(
        lambda: policy,
        adapter_factory=make_factory(handler),
        capacity_root=tmp_path / "cap",
    )
    with pytest.raises(LLMError) as first:
        executor.run(ObjectOutput, request(tmp_path), AdapterContext({}))
    assert len(calls) == 1
    assert first.value.retryable is True

    with pytest.raises(LLMError, match="max consecutive failures") as second:
        executor.run(ObjectOutput, request(tmp_path), AdapterContext({}))
    assert len(calls) == 1
    assert second.value.metrics is None
    assert second.value.retryable is True


def test_scene_executor_supports_skip_default_output_without_invoking_an_adapter(tmp_path):
    from aichiver.authoring.generation.terminal import DiscoveryEnvelope

    # 1. Skip on discovery returns validated DiscoveryEnvelope with zero adapter calls.
    policy = default_execution_policy()
    policy.configuration.scenes[Scene.DISCOVERY.value].profiles = ["skip"]
    invoked = []
    executor = SceneExecutor(lambda: policy, adapter_factory=make_factory(lambda *a: invoked.append(a) or ok()))
    res = executor.run(
        DiscoveryEnvelope,
        request(tmp_path, Scene.DISCOVERY, model=DiscoveryEnvelope, prompt="select target"),
        AdapterContext({}),
    )
    assert invoked == []
    assert res.validated_output.action == "create"
    assert res.metrics().adapter == "skip"
    assert res.metrics().model_invoked is False


def test_bind_run_root_syncs_storage_mode_and_stdio_log_policy(tmp_path):
    executor = SceneExecutor(default_execution_policy)
    assert executor.runner.storage_mode == "full"
    assert executor.runner.adapter_options.persist_stdio_logs is None

    store = executor.bind_run_root(tmp_path / "runs")
    assert executor.runner.run_store is store
    assert executor.runner.run_root == (tmp_path / "runs").resolve()
    assert executor.runner.storage_mode == "native_ref"
    assert executor.runner.adapter_options.persist_stdio_logs is False

    full_store = executor.bind_run_root(tmp_path / "runs", storage_mode="full")
    assert executor.runner.run_store is full_store
    assert executor.runner.storage_mode == "full"
    assert executor.runner.adapter_options.persist_stdio_logs is None


def test_forked_executor_closes_and_drains_without_closing_parent_runner(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    started, release = Event(), Event()

    def handler(req, profile, session_id, on_event):
        del req, profile, session_id, on_event
        started.set()
        assert release.wait(3)
        return ok()

    parent = SceneExecutor(default_execution_policy, adapter_factory=make_factory(handler))
    child = parent.fork()
    assert child.runner is not parent.runner
    assert child.runner.run_store is parent.runner.run_store
    assert child.capacity is parent.capacity

    with ThreadPoolExecutor(max_workers=2) as pool:
        in_flight = pool.submit(child.run, ObjectOutput, request(tmp_path), AdapterContext({}))
        try:
            assert started.wait(3)
            closing = pool.submit(child.close, 5.0, cancel_running=True)
            assert not closing.done()
        finally:
            release.set()
        assert in_flight.result(timeout=3).validated_output.model_dump() == {}
        assert closing.result(timeout=3) is True

    with pytest.raises(RuntimeError, match="closed"):
        child.run(ObjectOutput, request(tmp_path), AdapterContext({}))
    assert parent.run(ObjectOutput, request(tmp_path), AdapterContext({})).validated_output.model_dump() == {}


@pytest.mark.parametrize("scene", [Scene.DISCOVERY, Scene.INITIAL_GENERATION, Scene.MANUAL_LABELS])
def test_scenes_cannot_route_to_the_human_adapter(scene):
    document = default_execution_policy().model_dump(mode="json")
    document["configuration"]["profiles"].append(default_profile("human", id="human").model_dump(mode="json"))
    document["configuration"]["scenes"][scene.value]["profiles"] = ["human"]
    with pytest.raises(ValidationError, match=f"{scene.value}: human profile 'human' is not allowed"):
        ExecutionPolicy.model_validate(document)


@pytest.mark.parametrize("scene", list(Scene))
def test_every_scene_starts_an_independent_session(scene):
    policy = default_execution_policy()
    assert policy.configuration.scenes[scene.value].session_mode == "new"
    document = policy.model_dump(mode="json")
    document["configuration"]["scenes"][scene.value]["session_mode"] = "resume"
    with pytest.raises(ValidationError, match="starts an independent session"):
        ExecutionPolicy.model_validate(document)
