"""One execution path for live scene selection and narrowly classified failover."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from time import monotonic

from aichiver.authoring.execution_policy import ExecutionPolicy, Scene
from aichiver.authoring.llm import (
    FALLBACK_CATEGORIES,
    AdapterContext,
    AdapterFactory,
    LLMConfig,
    LLMError,
    LLMRequest,
    LLMResult,
    TurnMetrics,
    create_llm_adapter,
)
from aichiver.authoring.shared_conversations import SharedPrefix
from aichiver.infra.process.tree import AuthoringProcessCancelled


def combined_metrics(turns: list[TurnMetrics], started: float) -> TurnMetrics:
    tools: Counter[str] = Counter()
    for turn in turns:
        tools.update(turn.tool_name_counts)
    statuses = {turn.usage_status for turn in turns}
    return replace(
        turns[-1],
        elapsed_seconds=monotonic() - started,
        input_tokens=sum(turn.input_tokens for turn in turns),
        cached_input_tokens=sum(turn.cached_input_tokens for turn in turns),
        output_tokens=sum(turn.output_tokens for turn in turns),
        reasoning_output_tokens=sum(turn.reasoning_output_tokens for turn in turns),
        tool_call_count=sum(turn.tool_call_count for turn in turns),
        tool_name_counts=dict(tools),
        attempt_count=sum(turn.attempt_count for turn in turns),
        model_invoked=any(turn.model_invoked for turn in turns),
        usage_status="complete"
        if statuses == {"complete"}
        else "unavailable"
        if statuses == {"unavailable"}
        else "partial",
    )


class SceneExecutor:
    def __init__(
        self,
        policy: Callable[[], ExecutionPolicy],
        *,
        adapter_factory: AdapterFactory = create_llm_adapter,
    ):
        self.policy = policy
        self.adapter_factory = adapter_factory

    def run(
        self,
        scene: Scene,
        request: LLMRequest,
        context: AdapterContext,
        *,
        previous_config: LLMConfig | None = None,
        interrupted: bool = False,
        on_attempt: Callable[[LLMRequest], None] | None = None,
        shared_prefix: SharedPrefix | None = None,
    ) -> LLMResult:
        started = monotonic()
        attempted: set[str] = set()
        measurements: list[TurnMetrics] = []
        continuation = request.continuation
        last_error: LLMError | None = None
        while True:
            if context.cancel_event.is_set():
                cancelled = AuthoringProcessCancelled("LLM invocation was cancelled")
                if measurements:
                    cancelled.metrics = combined_metrics(measurements, started)
                raise cancelled
            # Re-read even between fallback attempts: an in-flight task's next
            # provider invocation uses the latest saved configuration.
            policy = self.policy()
            rule = policy.scenes[scene]
            profiles = {profile.id: profile for profile in policy.profiles}
            profile = next(
                (profiles[key] for key in rule.profiles if key not in attempted), None
            )
            if profile is None:
                assert last_error is not None
                raise last_error
            attempted.add(profile.id)
            config = profile.llm_config()
            resume = (
                shared_prefix is None
                and (interrupted or rule.session_mode == "resume")
                and continuation is not None
                and previous_config is not None
                and config.can_resume(previous_config)
            )
            turn = replace(
                request,
                config=config,
                deadline=min(request.deadline, monotonic() + profile.timeout_seconds),
                continuation=continuation if resume else None,
                fork_from=request.fork_from if shared_prefix is None else None,
                # A continued conversation already holds the full instructions.
                prompt=request.resume_prompt if resume and request.resume_prompt is not None else request.prompt,
            )
            if turn.deadline <= monotonic():
                raise TimeoutError("LLM invocation deadline expired")
            if shared_prefix is None and continuation is not None and not resume:
                turn = replace(
                    turn,
                    prompt=turn.prompt
                    + (
                        "\n\nThis is a new provider conversation continuing the supplied task. "
                        "Inspect the current workspace and supplied evidence, preserve completed work, "
                        "and continue from the files' actual state. Earlier conversation history is unavailable."
                    ),
                )
            continuation = turn.continuation
            previous_config = config

            def remember(identity: str | None) -> None:
                nonlocal continuation
                continuation = identity
                if context.on_session is not None:
                    context.on_session(identity)

            attempt_context = replace(context, on_session=remember)
            try:
                if shared_prefix is not None:
                    turn, initialization = shared_prefix.prepare(turn, attempt_context, self.adapter_factory)
                    if initialization is not None:
                        measurements.append(initialization)
                # Audit the final request, after session selection and any prompt changes.
                if on_attempt is not None:
                    on_attempt(turn)
                if context.on_event is not None:
                    context.on_event(
                        {
                            "event": "llm_profile_started",
                            "scene": scene.value,
                            "profile_id": profile.id,
                            "profile_name": profile.name,
                            "adapter": config.adapter,
                            "model": config.model,
                            "resumed": resume,
                        }
                    )
                result = self.adapter_factory(config.adapter, attempt_context).run(turn)
            except AuthoringProcessCancelled as exc:
                metrics = getattr(exc, "metrics", None)
                if metrics is not None:
                    measurements.append(metrics)
                if measurements:
                    exc.metrics = combined_metrics(measurements, started)
                raise
            except LLMError as exc:
                if exc.metrics is not None:
                    measurements.append(exc.metrics)
                    exc.metrics = combined_metrics(measurements, started)
                category = None if exc.metrics is None else exc.metrics.failure_category
                if context.on_event is not None:
                    context.on_event(
                        {
                            "event": "llm_profile_failed",
                            "scene": scene.value,
                            "profile_id": profile.id,
                            "failure_category": category,
                        }
                    )
                if category not in FALLBACK_CATEGORIES or exc.metrics.timed_out:
                    raise
                last_error = exc
                continue
            measurements.append(result.metrics)
            return replace(result, metrics=combined_metrics(measurements, started))
