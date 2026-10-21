from dataclasses import replace
from time import monotonic
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from aichiver.api.authoring.llm_config import command_preview
from aichiver.authoring.execution import FALLBACK_CATEGORIES, SceneExecutor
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
            {},
            LLMConfig("codex", "old", "max"),
            monotonic() + 60,
        ),
        **changes,
    )


@pytest.mark.parametrize(
    "category",
    [
        *sorted(FALLBACK_CATEGORIES),
        "authentication",
        "invalid_encrypted_content",
        "invalid_json",
        None,
    ],
)
def test_only_the_four_configured_failure_categories_advance(category, tmp_path):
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
    if category in FALLBACK_CATEGORIES:
        result = executor.run(Scene.INITIAL_GENERATION, request(tmp_path), context)
        assert [turn.config.adapter for turn in calls] == ["codex", "claude"]
        assert result.metrics.input_tokens == 12
        assert result.metrics.attempt_count == 2
    else:
        with pytest.raises(LLMError):
            executor.run(Scene.INITIAL_GENERATION, request(tmp_path), context)
        assert len(calls) == 1


def test_timeout_never_advances_even_if_provider_reported_a_rate_limit(tmp_path):
    policy, calls = policy_with_fallback(), []

    def factory(adapter, context):
        def run(turn):
            calls.append(turn)
            raise LLMError(
                "timeout",
                metrics=TurnMetrics(
                    adapter,
                    turn.config.model,
                    turn.config.effort,
                    1,
                    timed_out=True,
                    failure_category="rate_limit",
                ),
            )

        return SimpleNamespace(run=run)

    with pytest.raises(LLMError):
        SceneExecutor(lambda: policy, adapter_factory=factory).run(
            Scene.INITIAL_GENERATION, request(tmp_path), AdapterContext({})
        )
    assert len(calls) == 1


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
                failure_category="usage_limit",
            )
            if len(calls) == 1:
                raise LLMError("quota", metrics=metrics)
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
                    "quota",
                    metrics=TurnMetrics(
                        adapter,
                        turn.config.model,
                        turn.config.effort,
                        0.1,
                        failure_category="usage_limit",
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
                raise LLMError("quota", metrics=TurnMetrics(
                    adapter, turn.config.model, turn.config.effort, 0.0, failure_category="usage_limit",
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
    assert "new provider conversation" in sent[1].prompt
