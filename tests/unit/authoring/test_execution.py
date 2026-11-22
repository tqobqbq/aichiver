from dataclasses import replace
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from aichiver.api.authoring.llm_config import command_preview
from aichiver.authoring.execution import SceneExecutor
from aichiver.authoring.execution_policy import (
    ExecutionPolicy,
    Scene,
    default_execution_policy,
    default_profile,
)
from aichiver.authoring.llm import (
    AdapterContext,
    LLMConfig,
    LLMError,
    LLMRequest,
    LLMResult,
    TurnMetrics,
)
from aichiver.infra.process.tree import AuthoringProcessCancelled
from tests.helpers.llm import ObjectOutput, fake_retry_clock


@pytest.fixture(autouse=True)
def backoff(monkeypatch):
    return fake_retry_clock(monkeypatch)


def policy_with_fallback():
    policy = default_execution_policy()
    policy.profiles.append(
        default_profile("claude").model_copy(
            update={"id": "second", "name": "备用", "model": "fallback-model"}
        )
    )
    policy.scenes[Scene.INITIAL_GENERATION].profiles.append("second")
    return policy


def request(tmp_path, **changes):
    return replace(
        LLMRequest(
            tmp_path,
            "original task",
            ObjectOutput,
            LLMConfig("codex", "old", "max"),
            float("inf"),
        ),
        **changes,
    )


@pytest.mark.parametrize(("explicit", "scene_mode", "expected"), [
    ("resume", "new", "previous-thread"),
    ("new", "resume", None),
])
def test_explicit_conversation_intent_overrides_the_scene_default(tmp_path, explicit, scene_mode, expected):
    policy, calls = default_execution_policy(), []
    policy.scenes[Scene.MANUAL_REPAIR].session_mode = scene_mode

    def factory(adapter, context):
        def run(turn):
            calls.append(turn)
            return LLMResult(ObjectOutput.model_validate({}), TurnMetrics(adapter, turn.config.model, "high", 0.1))
        return SimpleNamespace(run=run)

    config = policy.profiles[0].llm_config()
    SceneExecutor(lambda: policy, adapter_factory=factory).run(
        Scene.MANUAL_REPAIR,
        request(tmp_path, config=config, continuation="previous-thread", session_mode=explicit),
        AdapterContext(environment={}), previous_config=config,
    )

    assert calls[0].continuation == expected


def test_unavailable_provider_context_is_reported_when_continuing(tmp_path):
    events = []
    policy = default_execution_policy()

    def factory(adapter, context):
        return SimpleNamespace(run=lambda turn: LLMResult(
            ObjectOutput.model_validate({}), TurnMetrics(adapter, turn.config.model, "high", 0.1),
        ))

    SceneExecutor(lambda: policy, adapter_factory=factory).run(
        Scene.MANUAL_REPAIR, request(tmp_path, session_mode="resume"),
        AdapterContext(environment={}, on_event=events.append),
    )

    reset = next(event for event in events if event["event"] == "conversation_context_reset")
    assert reset["reason"] == "session_unavailable"


@pytest.mark.parametrize(
    "category",
    [
        "authentication",
        "invalid_encrypted_content",
        "invalid_json",
        "invalid_output",
        "execution",
        "unrecognized",
        None,
    ],
)
def test_nonretryable_failure_advances_immediately(category, tmp_path, backoff):
    policy, calls = policy_with_fallback(), []
    workspace_file = tmp_path / "completed.py"

    def factory(adapter, context):
        def run(turn):
            calls.append(turn)
            if len(calls) == 1:
                workspace_file.write_text("completed work")
                context.on_session("partial-thread")
                raise LLMError(
                    "failed",
                    metrics=TurnMetrics(
                        adapter,
                        turn.config.model,
                        turn.config.effort,
                        0.1,
                        input_tokens=7,
                        failure_category=category,
                    ),
                )
            assert workspace_file.read_text() == "completed work"
            assert turn.continuation is None
            assert "original task" in turn.prompt
            return LLMResult(
                {"action": "submit"},
                TurnMetrics(
                    adapter, turn.config.model, turn.config.effort, 0.1, input_tokens=5
                ),
            )

        return SimpleNamespace(run=run)

    executor = SceneExecutor(lambda: policy, adapter_factory=factory)
    context = AdapterContext({}, authoring_cgroup_root=tmp_path)
    result = executor.run(Scene.INITIAL_GENERATION, request(tmp_path), context)
    assert [turn.config.adapter for turn in calls] == ["codex", "claude"]
    assert result.metrics.input_tokens == 12
    assert result.metrics.attempt_count == 2
    assert backoff[1] == []


@pytest.mark.parametrize(("category", "timed_out"), [
    ("rate_limit", False),
    ("provider_unavailable", False),
    ("usage_limit", False),
    ("model_unavailable", False),
    (None, True),
])
@pytest.mark.parametrize("candidate_count", [1, 3])
def test_retryable_failure_exhausts_each_candidate_before_advancing(
    tmp_path, backoff, category, timed_out, candidate_count,
):
    policy, calls, events = default_execution_policy(), [], []
    for number in range(1, candidate_count):
        policy.profiles.append(default_profile().model_copy(update={
            "id": f"candidate-{number}", "model": f"model-{number}",
        }))
    policy.scenes[Scene.INITIAL_GENERATION].profiles = [profile.id for profile in policy.profiles]

    def factory(adapter, context):
        def run(turn):
            calls.append(turn)
            raise LLMError(
                f"failed {turn.config.model}",
                metrics=TurnMetrics(
                    adapter,
                    turn.config.model,
                    turn.config.effort,
                    1,
                    input_tokens=7,
                    timed_out=timed_out,
                    failure_category=category,
                ),
            )

        return SimpleNamespace(run=run)

    with pytest.raises(LLMError) as raised:
        SceneExecutor(lambda: policy, adapter_factory=factory).run(
            Scene.INITIAL_GENERATION, request(tmp_path), AdapterContext({}, on_event=events.append)
        )
    assert [call.config.model for call in calls] == [
        profile.model for profile in policy.profiles for _ in range(11)
    ]
    assert backoff[1] == [60 * 1.5 ** i for i in range(10)] * candidate_count
    scheduled = [event for event in events if event["event"] == "llm_retry_scheduled"]
    assert [(event["profile_id"], event["retry"]) for event in scheduled] == [
        (profile.id, retry) for profile in policy.profiles for retry in range(1, 11)
    ]
    assert raised.value.metrics.attempt_count == 11 * candidate_count
    assert raised.value.metrics.input_tokens == 77 * candidate_count
    assert str(raised.value) == f"failed {policy.profiles[-1].model}"
    assert raised.value.recoverable


@pytest.mark.parametrize(("category", "timed_out"), [
    ("rate_limit", False),
    ("provider_unavailable", False),
    ("usage_limit", False),
    ("model_unavailable", False),
    (None, True),
])
def test_retry_resumes_partial_work_and_combines_usage_once(tmp_path, backoff, category, timed_out):
    policy, calls = policy_with_fallback(), []
    policy.scenes[Scene.INITIAL_GENERATION].session_mode = "new"

    def factory(adapter, context):
        def run(turn):
            calls.append(turn)
            if len(calls) == 1:
                context.on_session("partial")
                (tmp_path / "work").write_text("keep")
                raise LLMError("capacity", metrics=TurnMetrics(
                    adapter, "m", "max", 1, input_tokens=7, cached_input_tokens=3,
                    usage_status="partial", failure_category=category, timed_out=timed_out,
                ))
            assert turn.continuation == "partial"
            assert (tmp_path / "work").read_text() == "keep"
            return LLMResult({}, TurnMetrics(adapter, "m", "max", 1, input_tokens=5), "partial")
        return SimpleNamespace(run=run)

    result = SceneExecutor(lambda: policy, adapter_factory=factory).run(
        Scene.INITIAL_GENERATION, request(tmp_path), AdapterContext({}),
    )
    assert result.metrics.input_tokens == 12 and result.metrics.cached_input_tokens == 3
    assert result.metrics.attempt_count == 2 and result.metrics.usage_status == "partial"
    assert [turn.config.adapter for turn in calls] == ["codex", "codex"]
    assert backoff[1] == [60]


@pytest.mark.parametrize("category", ["authentication", "usage_limit"])
@pytest.mark.parametrize(("explicit", "scene_mode"), [("new", "resume"), (None, "new")])
def test_fallback_resumes_current_flow_regardless_of_entry_policy(
    tmp_path, category, explicit, scene_mode,
):
    policy, calls = default_execution_policy(), []
    first = policy.profiles[0]
    policy.profiles.append(first.model_copy(update={"id": "second", "model": "second-model", "effort": "low"}))
    policy.scenes[Scene.INITIAL_GENERATION].profiles.append("second")
    policy.scenes[Scene.INITIAL_GENERATION].session_mode = scene_mode

    def factory(adapter, context):
        def run(turn):
            calls.append(turn)
            if turn.config.model == first.model:
                context.on_session("current-flow")
                raise LLMError("failed", metrics=TurnMetrics(
                    adapter, turn.config.model, turn.config.effort, 0, failure_category=category,
                ))
            return LLMResult({}, TurnMetrics(adapter, turn.config.model, turn.config.effort, 0), "current-flow")
        return SimpleNamespace(run=run)

    result = SceneExecutor(lambda: policy, adapter_factory=factory).run(
        Scene.INITIAL_GENERATION,
        request(tmp_path, continuation="previous-flow", session_mode=explicit),
        AdapterContext({}), previous_config=first.llm_config(),
    )
    assert calls[0].continuation is None
    assert all(turn.continuation == "current-flow" for turn in calls[1:])
    assert calls[-1].config.model == "second-model"
    assert result.continuation == "current-flow"


@pytest.mark.parametrize(("changes", "session"), [
    ({"command": "/other/codex"}, "partial"),
    ({"extra_args": ["--ephemeral"]}, "partial"),
    ({"adapter": "claude", "command": "claude1"}, "partial"),
    ({}, None),
])
def test_fallback_without_a_compatible_session_sends_full_context(tmp_path, changes, session):
    policy, calls = default_execution_policy(), []
    policy.profiles.append(policy.profiles[0].model_copy(update={"id": "second", **changes}))
    policy.scenes[Scene.INITIAL_GENERATION].profiles.append("second")

    def factory(adapter, context):
        def run(turn):
            calls.append(turn)
            if len(calls) == 1:
                (tmp_path / "work").write_text("keep")
                context.on_session(session)
                raise LLMError("invalid output", metrics=TurnMetrics(
                    adapter, turn.config.model, turn.config.effort, 0, failure_category="invalid_output",
                ))
            assert turn.continuation is None and turn.prompt.startswith("original task")
            assert (tmp_path / "work").read_text() == "keep"
            return LLMResult({}, TurnMetrics(adapter, turn.config.model, turn.config.effort, 0))
        return SimpleNamespace(run=run)

    SceneExecutor(lambda: policy, adapter_factory=factory).run(
        Scene.INITIAL_GENERATION, request(tmp_path, resume_prompt="delta"), AdapterContext({}),
    )
    assert len(calls) == 2


def test_last_unclassified_failure_ends_without_losing_previous_usage(tmp_path, backoff):
    policy, calls = policy_with_fallback(), []

    def factory(adapter, context):
        def run(turn):
            calls.append(turn)
            if len(calls) == 1:
                raise LLMError("invalid output", metrics=TurnMetrics(
                    adapter, turn.config.model, turn.config.effort, 0, input_tokens=7,
                    failure_category="invalid_output",
                ))
            raise LLMError("unclassified failure")
        return SimpleNamespace(run=run)

    with pytest.raises(LLMError, match="unclassified failure") as caught:
        SceneExecutor(lambda: policy, adapter_factory=factory).run(
            Scene.INITIAL_GENERATION, request(tmp_path), AdapterContext({}),
        )
    assert len(calls) == 2 and backoff[1] == []
    assert caught.value.metrics.input_tokens == 7 and caught.value.metrics.attempt_count == 2
    assert caught.value.metrics.failure_category is None and not caught.value.metrics.timed_out
    assert caught.value.metrics.usage_status == "partial"


def test_persisted_scene_retry_settings_control_migagent_fallback(tmp_path, backoff):
    policy = policy_with_fallback()
    policy.scenes[Scene.INITIAL_GENERATION].retry.max_retries = 1
    policy.scenes[Scene.INITIAL_GENERATION].retry.initial_delay = 7
    saved = ExecutionPolicy.model_validate_json(policy.model_dump_json())
    calls = []

    def factory(name, context):
        def run(turn):
            calls.append(name)
            metrics = TurnMetrics(name, turn.config.model, turn.config.effort, 0.0)
            if name == "codex":
                raise LLMError("capacity", metrics=replace(metrics, failure_category="provider_unavailable"))
            return LLMResult(ObjectOutput(), metrics)
        return SimpleNamespace(run=run)

    result = SceneExecutor(lambda: saved, adapter_factory=factory).run(
        Scene.INITIAL_GENERATION, request(tmp_path), AdapterContext({}),
    )
    assert calls == ["codex", "codex", "claude"]
    assert backoff[1] == [7]
    assert result.metrics.attempt_count == 3


def test_deadline_during_backoff_keeps_recoverable_error_and_usage(tmp_path, backoff):
    calls = []
    def factory(adapter, context):
        def run(turn):
            calls.append(turn)
            raise LLMError("capacity", metrics=TurnMetrics(
                adapter, "m", "max", 0, input_tokens=7, failure_category="provider_unavailable",
            ))
        return SimpleNamespace(run=run)

    with pytest.raises(LLMError, match="deadline") as raised:
        SceneExecutor(default_execution_policy, adapter_factory=factory).run(
            Scene.INITIAL_GENERATION, request(tmp_path, deadline=backoff[0][0] + 75), AdapterContext({}),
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
    def factory(adapter, context):
        def run(turn):
            calls.append(turn)
            raise LLMError("capacity", metrics=TurnMetrics(
                adapter, "m", "max", 0, input_tokens=7, failure_category="provider_unavailable",
            ))
        return SimpleNamespace(run=run)

    with ThreadPoolExecutor(max_workers=1) as pool:
        call = pool.submit(SceneExecutor(default_execution_policy, adapter_factory=factory).run,
                           Scene.INITIAL_GENERATION, request(tmp_path), context)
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

    def factory(adapter, context):
        def run(turn):
            calls.append(turn)
            metrics = TurnMetrics(
                adapter,
                turn.config.model,
                turn.config.effort,
                0.1,
                input_tokens=7 if len(calls) == 1 else 4,
                failure_category="authentication",
            )
            if len(calls) == 1:
                raise LLMError("authentication failed", metrics=metrics)
            cancelled = AuthoringProcessCancelled("operator cancelled")
            cancelled.metrics = metrics
            raise cancelled

        return SimpleNamespace(run=run)

    with pytest.raises(AuthoringProcessCancelled) as raised:
        SceneExecutor(lambda: policy, adapter_factory=factory).run(
            Scene.INITIAL_GENERATION, request(tmp_path), AdapterContext({})
        )
    assert raised.value.metrics.input_tokens == 11
    assert raised.value.metrics.attempt_count == 2


def test_next_fallback_and_next_call_read_the_latest_saved_profiles(tmp_path):
    policy, calls = policy_with_fallback(), []

    def factory(adapter, context):
        def run(turn):
            calls.append(turn)
            if len(calls) == 1:
                policy.profiles[1] = policy.profiles[1].model_copy(
                    update={"model": "edited-during-call"}
                )
                raise LLMError(
                    "invalid output",
                    metrics=TurnMetrics(
                        adapter,
                        turn.config.model,
                        turn.config.effort,
                        0.1,
                        failure_category="invalid_output",
                    ),
                )
            return LLMResult(
                {}, TurnMetrics(adapter, turn.config.model, turn.config.effort, 0.1)
            )

        return SimpleNamespace(run=run)

    executor = SceneExecutor(lambda: policy, adapter_factory=factory)
    executor.run(Scene.INITIAL_GENERATION, request(tmp_path), AdapterContext({}))
    assert calls[1].config.model == "edited-during-call"
    policy.scenes[Scene.INITIAL_GENERATION].profiles = ["second"]
    policy.profiles[1] = policy.profiles[1].model_copy(
        update={"effort": "low", "command": "/opt/claude-wrapper"}
    )
    executor.run(Scene.INITIAL_GENERATION, request(tmp_path), AdapterContext({}))
    assert calls[2].config.executable == "/opt/claude-wrapper"
    assert calls[2].config.effort == "low"


def test_retry_keeps_current_candidate_and_reads_its_latest_configuration(tmp_path, backoff):
    policy, calls = policy_with_fallback(), []

    def factory(adapter, context):
        def run(turn):
            calls.append(turn)
            if len(calls) == 1:
                policy.profiles[0] = policy.profiles[0].model_copy(update={"model": "edited-during-call"})
                policy.scenes[Scene.INITIAL_GENERATION].profiles.reverse()
                raise LLMError("rate limited", metrics=TurnMetrics(
                    adapter, turn.config.model, turn.config.effort, 0, failure_category="rate_limit",
                ))
            return LLMResult({}, TurnMetrics(adapter, turn.config.model, turn.config.effort, 0))
        return SimpleNamespace(run=run)

    SceneExecutor(lambda: policy, adapter_factory=factory).run(
        Scene.INITIAL_GENERATION, request(tmp_path), AdapterContext({}),
    )
    assert [turn.config.adapter for turn in calls] == ["codex", "codex"]
    assert calls[1].config.model == "edited-during-call"
    assert backoff[1] == [60]


@pytest.mark.parametrize(
    "mode,adapter,command,expected",
    [
        ("resume", "codex", "codex", "previous"),
        ("new", "codex", "codex", None),
        ("resume", "claude", "claude1", None),
        ("resume", "codex", "/other/codex", None),
    ],
)
def test_session_policy_only_resumes_a_compatible_cli(
    mode, adapter, command, expected, tmp_path
):
    policy = default_execution_policy()
    policy.profiles[0] = default_profile(adapter).model_copy(
        update={"command": command, "model": "different-model"}
    )
    policy.scenes[Scene.INITIAL_GENERATION].session_mode = mode
    calls = []

    def factory(name, context):
        def run(turn):
            calls.append(turn)
            return LLMResult(
                {}, TurnMetrics(name, turn.config.model, turn.config.effort, 0.1)
            )

        return SimpleNamespace(run=run)

    SceneExecutor(lambda: policy, adapter_factory=factory).run(
        Scene.INITIAL_GENERATION,
        request(tmp_path, continuation="previous"),
        AdapterContext({}),
        previous_config=LLMConfig("codex", "old", "high"),
    )
    assert calls[0].continuation == expected


@pytest.mark.parametrize(
    "edit",
    ["missing_scene", "missing_profile", "duplicate_profile", "protocol_override"],
)
def test_policy_rejects_invalid_references_and_protocol_overrides(edit):
    payload = default_execution_policy().model_dump(mode="json")
    if edit == "missing_scene":
        del payload["scenes"]["review"]
    elif edit == "missing_profile":
        payload["scenes"]["discovery"]["profiles"] = ["deleted"]
    elif edit == "duplicate_profile":
        payload["scenes"]["discovery"]["profiles"] = ["default", "default"]
    else:
        payload["profiles"][0]["extra_args"] = ["--output-format=text"]
    with pytest.raises(ValidationError):
        ExecutionPolicy.model_validate(payload)


@pytest.mark.parametrize("adapter", ["codex", "claude"])
def test_preview_uses_actual_command_builders_and_keeps_arguments_literal(adapter):
    profile = default_profile(adapter).model_copy(
        update={
            "command": "/opt/my cli",
            "model": "$(literal)",
            "extra_args": ["--option", "value with spaces"],
        }
    )
    from shlex import split

    preview = command_preview(profile)
    fresh, resumed = split(preview["new"]), split(preview["resume"])
    assert fresh[0] == resumed[0] == "/opt/my cli"
    assert fresh[fresh.index("--model") + 1] == "$(literal)"
    assert "value with spaces" in fresh
    assert "{session_id}" not in fresh and "{session_id}" in resumed


@pytest.mark.parametrize(("session_mode", "expected"), [("resume", "delta"), ("new", "original task")])
def test_only_a_continued_provider_session_receives_the_delta_prompt(session_mode, expected, tmp_path):
    policy = default_execution_policy()
    policy.scenes[Scene.VALIDATION_REPAIR].session_mode = session_mode
    calls = []

    def factory(adapter, context):
        def run(turn):
            calls.append(turn)
            return LLMResult({"action": "submit"}, TurnMetrics(adapter, "m", "max", 0.0), "thread")
        return SimpleNamespace(run=run)

    turn = request(tmp_path, config=LLMConfig("codex", "default", "max"), continuation="thread",
                   resume_prompt="delta")
    SceneExecutor(lambda: policy, adapter_factory=factory).run(
        Scene.VALIDATION_REPAIR, turn, AdapterContext(environment={}),
        previous_config=LLMConfig("codex", "default", "max"),
    )
    assert calls[0].prompt.startswith(expected)
    assert calls[0].continuation == ("thread" if session_mode == "resume" else None)


def test_attempt_callback_observes_the_actual_delta_and_fallback_request(tmp_path):
    policy = policy_with_fallback()
    policy.scenes[Scene.INITIAL_GENERATION].session_mode = "resume"
    sent, recorded = [], []

    def factory(adapter, context):
        def run(turn):
            # The request must be recorded before the adapter runs, even if it fails.
            assert recorded[-1] is turn
            sent.append(turn)
            if adapter == "codex":
                raise LLMError("invalid output", metrics=TurnMetrics(
                    adapter, turn.config.model, turn.config.effort, 0.0, failure_category="invalid_output",
                ))
            return LLMResult({}, TurnMetrics(adapter, turn.config.model, turn.config.effort, 0.0))
        return SimpleNamespace(run=run)

    SceneExecutor(lambda: policy, adapter_factory=factory).run(
        Scene.INITIAL_GENERATION,
        request(tmp_path, continuation="previous-thread", resume_prompt="repair delta"),
        AdapterContext({}), previous_config=LLMConfig("codex", "old", "max"),
        on_attempt=recorded.append,
    )
    assert recorded == sent and len(sent) == 2
    assert sent[0].prompt == "repair delta" and sent[0].continuation == "previous-thread"
    assert sent[1].prompt.startswith("original task") and sent[1].continuation is None
    assert "Earlier provider conversation history is unavailable" in sent[1].prompt
