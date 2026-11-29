"""Bridge aichiver cgroup containment, durable FileRunStore and Pydantic contracts to migagent."""

from __future__ import annotations

import random
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from migagent import (
    AdapterOptions,
    AgentRequest,
    AttemptAdapter,
    AttemptInfo,
    BaseHook,
    CapacityController,
    CapacityPool,
    CgroupContainment,
    Configuration,
    FileRunStore,
    Hook,
    HostError,
    MemoryRunStore,
    RunAwaitingHuman,
    Runner,
    RunStore,
    SessionRef,
    StorageMode,
    UpstreamPolicy,
)
from pydantic import BaseModel

from aichiver.authoring.conversations import event_blocks
from aichiver.authoring.execution_policy import ExecutionPolicy
from aichiver.authoring.llm import (
    AdapterContext,
    AuthoringProcessCancelled,
    LLMError,
    LLMResult,
)
from aichiver.infra.process.resources import (
    authoring_cgroup_containment,
    authoring_cgroup_owner,
)


def aichiver_cgroup_containment() -> CgroupContainment:
    """Host cgroup v2 containment policy delegating completely to migagent.cgroup."""

    def resolve_root(context: Mapping[str, Any] | None) -> Path | None:
        adapter_ctx: AdapterContext | None = (context or {}).get("adapter_context")
        return None if adapter_ctx is None else adapter_ctx.authoring_cgroup_root

    def resolve_owner(context: Mapping[str, Any] | None) -> str:
        adapter_ctx: AdapterContext | None = (context or {}).get("adapter_context")
        pkg = None if adapter_ctx is None else adapter_ctx.package_id
        return authoring_cgroup_owner(pkg)

    return authoring_cgroup_containment(resolve_root, owner_fn=resolve_owner)


def aichiver_adapter_options() -> AdapterOptions:
    """Host containment, environment stripping and shell proxy policy for migagent."""
    return AdapterOptions(
        containment=aichiver_cgroup_containment(),
        env_exclude_prefixes=("AICHIVER_",),
        shell_env_exclude=("*_PROXY",),
        strict_json_events=True,
    )


class _AttemptHook(BaseHook):
    name = "aichiver_attempt"
    description = "Notifies the active turn before each provider attempt starts."

    def before_attempt(self, attempt: AttemptInfo) -> None:
        callback = (attempt.context or {}).get("on_attempt")
        if callback is not None:
            callback(attempt)


class SceneExecutor:
    """Long-lived migagent Runner facade sharing one CapacityPool and durable FileRunStore."""

    def __init__(
        self,
        policy: Callable[[], ExecutionPolicy],
        *,
        run_root: str | Path | None = None,
        run_store: RunStore | None = None,
        storage_mode: StorageMode = "native_ref",
        adapter_factory: Callable[[str], AttemptAdapter] | None = None,
        adapter_options: AdapterOptions | None = None,
        hooks: Sequence[Hook | BaseHook] = (),
        capacity: CapacityController | None = None,
        capacity_root: str | Path | None = None,
        upstream: UpstreamPolicy | None = None,
        wait_retry: Callable[[threading.Event, float], Any] | None = None,
        sleep: Callable[[threading.Event, float], Any] | None = None,
        clock: Callable[[], float] | None = None,
        rng: random.Random | None = None,
    ):
        if sleep is not None and wait_retry is not None:
            raise ValueError("pass either wait_retry or sleep, not both")
        self.policy = policy
        self.adapter_options = adapter_options or aichiver_adapter_options()
        self._adapter_factory = adapter_factory
        self._extra_hooks = tuple(hooks)
        self._upstream = upstream
        self._storage_mode: StorageMode = storage_mode

        def read_config() -> Configuration:
            cfg = self.policy().configuration
            return cfg.model_copy(update={"upstream": upstream}) if upstream is not None else cfg

        resolved_capacity = (
            capacity
            if capacity is not None
            else (
                CapacityPool(Path(capacity_root), clock=clock, rng=rng)
                if capacity_root is not None
                else None
            )
        )
        resolved_store: RunStore = (
            run_store
            if run_store is not None
            else (
                FileRunStore(run_root, event_projector=event_blocks, storage_mode=storage_mode)
                if run_root is not None
                else MemoryRunStore(retain_finished=True, max_retained=200, event_projector=event_blocks)
            )
        )
        runner_kwargs: dict[str, Any] = {
            "run_store": resolved_store,
            "adapter_factory": adapter_factory,
            "adapter_options": self.adapter_options,
            "capacity": resolved_capacity,
            "hooks": [_AttemptHook(), *hooks],
            "storage_mode": storage_mode,
        }
        resolved_sleep = sleep if sleep is not None else wait_retry
        if resolved_sleep is not None:
            runner_kwargs["sleep"] = resolved_sleep
        if clock is not None:
            runner_kwargs["clock"] = clock
        if rng is not None:
            runner_kwargs["rng"] = rng
        self.runner = Runner(read_config, **runner_kwargs)
        self.capacity = self.runner.capacity

    def bind_run_root(
        self,
        run_root: str | Path,
        *,
        storage_mode: StorageMode | None = None,
    ) -> FileRunStore:
        """Ensure the underlying Runner uses a durable FileRunStore at ``run_root``."""
        target = Path(run_root).expanduser().resolve()
        mode = self._storage_mode if storage_mode is None else storage_mode
        if (
            isinstance(self.runner.run_store, FileRunStore)
            and self.runner.run_store.run_root == target
            and self.runner.storage_mode == mode
        ):
            return self.runner.run_store
        return self.runner.bind_run_root(target, storage_mode=mode, event_projector=event_blocks)

    def fork(self) -> SceneExecutor:
        """Create a sibling SceneExecutor sharing policy, run store, and capacity with independent close() drain."""
        return SceneExecutor(
            self.policy,
            run_store=self.runner.run_store,
            storage_mode=self.runner.storage_mode,
            adapter_factory=self._adapter_factory,
            adapter_options=self.adapter_options,
            hooks=self._extra_hooks,
            capacity=self.runner.capacity,
            upstream=self._upstream,
            sleep=None if self.runner.wait_retry is threading.Event.wait else self.runner.wait_retry,
            clock=self.runner.clock,
            rng=self.runner.rng,
        )

    def close(self, timeout: float | None = None, *, cancel_running: bool = False) -> bool:
        """Prevent new runs on this executor's Runner and wait for active runs to finish."""
        return self.runner.close(timeout=timeout, cancel_running=cancel_running)

    def run(
        self,
        response_model: type[BaseModel],
        request: AgentRequest,
        context: AdapterContext,
        *,
        on_attempt: Callable[[AttemptInfo], None] | None = None,
        run_id: str | None = None,
        session_ref: SessionRef | None = None,
        fallback_to_new: bool | None = None,
    ) -> LLMResult:
        if context.cancel_event.is_set():
            raise AuthoringProcessCancelled("LLM invocation was cancelled")
        runtime_context = {
            "adapter_context": context,
            "on_attempt": on_attempt,
            "scene": request.scene,
            "package_id": context.package_id,
        }
        try:
            result = self.runner.run(
                request,
                run_id=run_id,
                cancel_event=context.cancel_event,
                on_event=context.on_event,
                environment=context.environment,
                context=runtime_context,
                response_model=response_model,
                session_ref=session_ref,
                fallback_to_new=fallback_to_new,
            )
        except RunAwaitingHuman:
            raise
        except HostError as exc:
            if exc.__cause__ is not None:
                raise exc.__cause__
            raise LLMError(str(exc)) from exc
        metrics = result.metrics()
        if result.status == "succeeded":
            last_session_id = result.attempts[-1].session_id if result.attempts else None
            return LLMResult(
                value=result.validated_output,
                metrics=metrics,
                continuation=result.session_id or (last_session_id if request.ephemeral else None),
                run_id=result.run_id,
                session_ref=result.session_ref,
            )
        if result.status == "cancelled":
            raise AuthoringProcessCancelled(
                result.error.message if result.error else "LLM invocation cancelled",
                metrics=metrics,
            )
        if result.timed_out and metrics is None:
            raise TimeoutError(result.error.message if result.error else "LLM invocation deadline expired")
        raise LLMError(
            result.error.message if result.error else "LLM invocation failed",
            metrics=metrics,
            retryable=result.is_retryable,
        )


__all__ = [
    "SceneExecutor",
    "aichiver_adapter_options",
    "aichiver_cgroup_containment",
]
