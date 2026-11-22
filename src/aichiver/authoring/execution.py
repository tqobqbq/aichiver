"""Bridge application-owned evidence and cgroups to migagent's live scene runner."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, replace
from tempfile import TemporaryDirectory
from time import monotonic

from migagent import AdapterResult, AgentRequest, Configuration, ErrorInfo, Profile, Runner

from aichiver.authoring.execution_policy import ExecutionPolicy, Scene
from aichiver.authoring.llm import (
    AdapterContext, AdapterFactory, LLMConfig, LLMError, LLMRequest,
    LLMResult, TurnMetrics, create_llm_adapter,
)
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


class _HostFailure(Exception):
    """A host failure must escape provider retry and fallback."""


class _LivePolicy:
    def __init__(self, read_policy: Callable[[], ExecutionPolicy], scene: Scene):
        self.read_policy = read_policy
        self.scene = scene
        self.retry_limit = 0

    def read(self) -> Configuration:
        configuration = self.read_policy().agent_configuration()
        self.retry_limit = configuration.scenes[self.scene.value].retry.max_retries
        return configuration


class _AuthoringTurn:
    """One host invocation, possibly spanning several migagent attempts."""

    def __init__(self, adapter_factory, policy, request, context, on_attempt):
        self.adapter_factory = adapter_factory
        self.policy = policy
        self.request = request
        self.context = context
        self.on_attempt = on_attempt
        self.measurements: list[TurnMetrics] = []
        self.result: LLMResult | None = None

    def record(self, event):
        if self.context.on_event is not None:
            self.context.on_event({"executor_attempt": len(self.measurements) + 1, **event})

    def observe_retry(self, event):
        if event["event"] == "retry_scheduled" and self.context.on_event is not None:
            metrics = self.measurements[-1]
            self.context.on_event({
                "event": "llm_retry_scheduled", "executor_attempt": len(self.measurements),
                "profile_id": event["profile_id"], "retry": event["retry"],
                "max_retries": self.policy.retry_limit, "delay_seconds": event["delay_seconds"],
                "failure_category": metrics.failure_category, "timed_out": metrics.timed_out,
            })

    def run(self, request, profile, *, run_dir, session_id, fork, cancel_event, environment, on_event):
        try:
            return self._attempt(request, profile, session_id, on_event)
        except (OSError, ValueError, RuntimeError) as exc:
            raise _HostFailure from exc

    def _attempt(self, request, profile, session_id, on_event):
        config = LLMConfig(profile.adapter, profile.model, profile.effort, profile.executable, tuple(profile.extra_args))
        turn = replace(
            self.request, prompt=request.prompt, workspace=request.cwd, config=config, continuation=session_id,
            deadline=min(self.request.deadline, monotonic() + profile.timeout_seconds),
        )
        self.record({
            "event": "llm_profile_started", "scene": request.scene,
            "profile_id": profile.id, "profile_name": profile.name, "adapter": config.adapter,
            "model": config.model, "resumed": session_id is not None,
        })
        if not self.measurements and self.request.session_mode == "resume" and session_id is None:
            self.record({
                "event": "conversation_context_reset", "scene": request.scene,
                "reason": "provider_changed" if self.request.continuation else "session_unavailable",
                "adapter": config.adapter, "model": config.model,
            })

        def remember(identity):
            if identity:
                on_event({"event": "provider_session", "session_id": identity})
            if self.context.on_session is not None:
                self.context.on_session(identity)

        def response(output):
            self.context.on_response({
                "executor_attempt": len(self.measurements) + 1, "profile_id": profile.id,
                "config": asdict(config), "phase": "task", **output,
            })

        context = replace(
            self.context, on_session=remember, on_event=self.record,
            on_response=response if self.context.on_response is not None else None,
        )
        if self.on_attempt is not None:
            self.on_attempt(turn)
        try:
            self.result = self.adapter_factory(profile.adapter, context).run(turn)
        except (AuthoringProcessCancelled, LLMError) as exc:
            metrics = getattr(exc, "metrics", None)
            cancelled = isinstance(exc, AuthoringProcessCancelled)
            if cancelled and metrics is None:
                return AdapterResult(status="cancelled", error=ErrorInfo(category="cancelled", message=str(exc)))
            metrics = metrics or TurnMetrics(
                config.adapter, config.model, config.effort, 0.0, usage_status="unavailable",
            )
            if not cancelled:
                self.record({
                    "event": "llm_profile_failed", "scene": request.scene, "profile_id": profile.id,
                    "failure_category": metrics.failure_category, "timed_out": metrics.timed_out,
                })
            self.measurements.append(metrics)
            category = "timeout" if metrics.timed_out else metrics.failure_category or "execution"
            return AdapterResult(
                status="cancelled" if cancelled else "failed", elapsed_seconds=metrics.elapsed_seconds,
                error=ErrorInfo(category="cancelled" if cancelled else category, message=str(exc)),
                usage=metrics.as_dict(),
            )
        self.measurements.append(self.result.metrics)
        value = self.result.value
        return AdapterResult(
            status="succeeded", session_id=self.result.continuation,
            structured_output=value.model_dump(mode="json") if hasattr(value, "model_dump") else value,
            usage=self.result.metrics.as_dict(), elapsed_seconds=self.result.metrics.elapsed_seconds,
        )


class SceneExecutor:
    def __init__(
        self, policy: Callable[[], ExecutionPolicy], *, adapter_factory: AdapterFactory = create_llm_adapter,
    ):
        self.policy = policy
        self.adapter_factory = adapter_factory

    def run(
        self, scene: Scene, request: LLMRequest, context: AdapterContext, *,
        previous_config: LLMConfig | None = None, interrupted: bool = False,
        on_attempt: Callable[[LLMRequest], None] | None = None, stateless: bool = False,
    ) -> LLMResult:
        started = monotonic()
        remaining = request.deadline - started
        if context.cancel_event.is_set():
            raise AuthoringProcessCancelled("LLM invocation was cancelled")
        if remaining <= 0:
            raise TimeoutError("LLM invocation deadline expired")
        previous = Profile(
            id="previous", name="previous", adapter=previous_config.adapter, model=previous_config.model,
            effort=previous_config.effort, command=previous_config.command, extra_args=list(previous_config.extra_args),
        ) if previous_config is not None else None
        session = request.continuation if previous is not None and not stateless else None
        mode = "resume" if interrupted and session else request.session_mode
        agent_request = AgentRequest(
            prompt=request.prompt, resume_prompt=request.resume_prompt, cwd=request.workspace, scene=scene.value,
            output_mode="json", output_schema=request.schema, previous_profile=previous, session_id=session,
            session_mode=mode if session else "new", ephemeral=stateless,
            timeout_seconds=remaining if math.isfinite(remaining) else None,
        )
        policy = _LivePolicy(self.policy, scene)
        invocation = _AuthoringTurn(self.adapter_factory, policy, request, context, on_attempt)

        # Business jobs already persist the full audit and own admission/recovery.
        # Keep the runner's per-invocation scratch files outside the model workspace.
        with TemporaryDirectory(prefix="aichiver-migagent-") as scratch:
            runner = Runner(policy, scratch, adapter_factory=lambda _: invocation)
            try:
                result = runner.run(agent_request, cancel_event=context.cancel_event, on_event=invocation.observe_retry)
            except _HostFailure as exc:
                raise exc.__cause__
        metrics = combined_metrics(invocation.measurements, started) if invocation.measurements else None
        if result.status == "succeeded":
            assert invocation.result is not None
            return replace(invocation.result, metrics=metrics)
        if result.status == "cancelled":
            cancelled = AuthoringProcessCancelled(result.error.message)
            cancelled.metrics = metrics
            raise cancelled
        if result.error.category == "timeout":
            if metrics is None:
                raise TimeoutError(result.error.message)
            metrics = replace(metrics, timed_out=True)
        raise LLMError(result.error.message, metrics=metrics)
