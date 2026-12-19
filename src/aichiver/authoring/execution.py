"""Bridge aichiver cgroup containment, durable FileRunStore and Pydantic contracts to migagent."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from migagent import (
    AdapterOptions,
    AgentRequest,
    AttemptAdapter,
    BaseHook,
    CapacityController,
    CapacityPool,
    CgroupContainment,
    FileRunStore,
    Hook,
    HostError,
    MemoryRunStore,
    RunResult,
    Runner,
    RunStore,
    StorageMode,
)
from pydantic import BaseModel

from aichiver.authoring.conversations import event_blocks
from aichiver.authoring.execution_policy import ExecutionPolicy
from aichiver.authoring.llm import (
    AdapterContext,
    AuthoringProcessCancelled,
    LLMError,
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
    ) -> None:
        self.policy = policy
        self._adapter_factory = adapter_factory
        self._adapter_options = adapter_options or aichiver_adapter_options()
        self._storage_mode = storage_mode
        if capacity is None and capacity_root is not None:
            capacity = CapacityPool(Path(capacity_root))
        if run_store is None and run_root is None:
            run_store = MemoryRunStore(retain_finished=True, event_projector=event_blocks)
        self.runner = Runner(
            lambda: self.policy().configuration,
            run_root=run_root,
            run_store=run_store,
            event_projector=event_blocks,
            adapter_options=self._adapter_options,
            adapter_factory=adapter_factory,
            capacity=capacity,
            storage_mode=storage_mode,
            hooks=hooks,
        )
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
            adapter_options=self._adapter_options,
            hooks=self.runner.hooks,
            capacity=self.runner.capacity,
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
        hooks: Sequence[Hook | BaseHook] = (),
        run_id: str | None = None,
    ) -> RunResult:
        if context.cancel_event.is_set():
            raise AuthoringProcessCancelled("LLM invocation was cancelled")
        runtime_context = {
            "adapter_context": context,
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
                hooks=hooks,
                response_model=response_model,
            )
        except HostError as exc:
            if exc.__cause__ is not None:
                raise exc.__cause__
            raise LLMError(str(exc)) from exc
        if result.status == "succeeded":
            return result
        metrics = result.metrics()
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
