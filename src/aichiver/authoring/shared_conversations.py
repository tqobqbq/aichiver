"""Immutable shared conversations; every task forks its own child session."""

from __future__ import annotations

from concurrent.futures import Future, TimeoutError as FutureTimeout
from dataclasses import asdict, dataclass, replace
import hashlib
import json
from pathlib import Path
from threading import Lock
from time import monotonic

from aichiver.authoring.llm import (
    AdapterContext, AdapterFactory, LLMError, LLMRequest, TurnMetrics,
)
from aichiver.infra.process.tree import AuthoringProcessCancelled


@dataclass(frozen=True)
class _Base:
    session_id: str
    workspace: Path


class _InitializationFailed(Exception):
    def __init__(self, error: BaseException):
        self.cancelled = isinstance(error, AuthoringProcessCancelled)
        self.metrics = getattr(error, "metrics", None)

    def propagate(self) -> None:
        # Only the creator pays for initialization. Waiting calls still need
        # its failure category so their own fallback policy stays applicable.
        metrics = None if self.metrics is None else replace(
            self.metrics, elapsed_seconds=0.0, input_tokens=0, cached_input_tokens=0,
            output_tokens=0, reasoning_output_tokens=0, tool_call_count=0,
            tool_name_counts={}, model_invoked=False, attempt_count=0,
        )
        if self.cancelled:
            error = AuthoringProcessCancelled("shared conversation initialization was cancelled")
            error.metrics = metrics
            raise error
        raise LLMError("shared conversation initialization failed", metrics=metrics)


@dataclass(frozen=True)
class SharedPrefix:
    cache: SharedConversationCache
    prompt: str

    def prepare(
        self, request: LLMRequest, context: AdapterContext, adapter_factory: AdapterFactory,
    ) -> tuple[LLMRequest, TurnMetrics | None]:
        return self.cache._prepare(self.prompt, request, context, adapter_factory)


class SharedConversationCache:
    """One provider's bases, keyed by the exact prefix and effective CLI inputs.

    The caller owns the workspace root's lifetime and stops all tasks before
    removing it. Base conversations are never resumed or appended to here.
    """

    def __init__(self, workspace_root: Path):
        self.workspace_root = workspace_root.resolve()
        self._lock = Lock()
        self._bases: dict[str, Future[_Base]] = {}

    def prefix(self, prompt: str) -> SharedPrefix:
        return SharedPrefix(self, prompt)

    def _prepare(
        self, prompt: str, request: LLMRequest, context: AdapterContext,
        adapter_factory: AdapterFactory,
    ) -> tuple[LLMRequest, TurnMetrics | None]:
        identity = json.dumps({
            "prompt": prompt, "schema": dict(request.schema),
            "config": asdict(request.config), "environment": context.environment,
        }, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        key = hashlib.sha256(identity.encode()).hexdigest()
        with self._lock:
            future = self._bases.get(key)
            creator = future is None
            if creator:
                future = self._bases[key] = Future()
        metrics = None
        if creator:
            try:
                self._check_wait(request, context)
                workspace = self.workspace_root / key
                workspace.mkdir(parents=True, exist_ok=True)
                result = adapter_factory(request.config.adapter, replace(context, on_session=None)).run(
                    replace(request, workspace=workspace, prompt=prompt,
                            continuation=None, fork_from=None),
                )
                if not result.continuation:
                    raise LLMError("shared conversation has no session identity", metrics=replace(
                        result.metrics, failure_category="invalid_output",
                    ))
                base, metrics = _Base(result.continuation, workspace), result.metrics
                future.set_result(base)
            except BaseException as error:
                with self._lock:
                    future.set_exception(_InitializationFailed(error))
                    del self._bases[key]
                raise
        else:
            while True:
                self._check_wait(request, context)
                try:
                    base = future.result(timeout=min(0.1, request.deadline - monotonic()))
                    break
                except FutureTimeout:
                    continue
                except _InitializationFailed as failure:
                    failure.propagate()
        if context.on_event is not None:
            context.on_event({
                "event": "llm_shared_prefix", "key": key,
                "base_session_id": base.session_id, "created": creator,
                "initialization_metrics": None if metrics is None else metrics.as_dict(),
            })
        return replace(request, workspace=base.workspace, continuation=None,
                       fork_from=base.session_id), metrics

    @staticmethod
    def _check_wait(request: LLMRequest, context: AdapterContext) -> None:
        if context.cancel_event.is_set():
            raise AuthoringProcessCancelled("shared conversation wait was cancelled")
        if monotonic() >= request.deadline:
            raise LLMError("shared conversation wait timed out", metrics=TurnMetrics(
                request.config.adapter, request.config.model, request.config.effort,
                0.0, timed_out=True, attempt_count=0,
            ))
