"""Shared execution of a local CLI with JSONL events and structured output."""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import replace

from pydantic import ValidationError

from aichiver.authoring.llm import (
    AdapterContext,
    LLMError,
    LLMRequest,
    LLMResult,
    TurnMetrics,
)
from aichiver.infra.process.tree import AuthoringProcessCancelled, run_process_tree
from aichiver.strict_json import strict_json_loads


def run_cli(
    request: LLMRequest,
    context: AdapterContext,
    argv: list[str],
    *,
    consume: Callable[[Mapping[str, object]], None],
    read_value: Callable[[], object],
    read_raw: Callable[[], object],
    measure: Callable[[bool, str | None], TurnMetrics],
    session_id: Callable[[Mapping[str, object]], str | None],
) -> LLMResult:
    """Contain, cancel, measure and validate one invocation for either CLI."""
    name = request.config.adapter
    if context.authoring_cgroup_root is None:
        raise LLMError("LLM calls require cgroup containment")
    if context.cancel_event.is_set():
        raise AuthoringProcessCancelled("LLM call was cancelled")
    if request.deadline <= time.monotonic():
        raise LLMError(f"{name} turn timed out", metrics=measure(True, None))
    continuation = request.continuation

    def observe(line: str) -> None:
        nonlocal continuation
        if not line.strip():
            return
        try:
            event = strict_json_loads(line)
            if not isinstance(event, dict):
                raise ValueError("event must be an object")
        except ValueError as exc:
            raise LLMError(f"{name} emitted an invalid JSON event") from exc
        consume(event)
        identity = session_id(event)
        if identity is not None and identity != continuation:
            continuation = identity
            if context.on_session is not None:
                context.on_session(identity)
        if context.on_event is not None:
            context.on_event(event)

    try:
        proc = run_process_tree(
            argv,
            input=request.prompt,
            timeout=max(0.0, request.deadline - time.monotonic()),
            # Application deployment/experiment controls are not generator
            # inputs. Capabilities explicitly supply the current data/tools;
            # native CLI authentication and transport still inherit normally.
            env={
                **{key: value for key, value in os.environ.items() if not key.startswith("AICHIVER_")},
                **context.environment,
            },
            cwd=str(request.workspace),
            stdout_line_observer=observe,
            package_id=context.package_id,
            authoring_cgroup_root=context.authoring_cgroup_root,
            cancel_event=context.cancel_event,
        )
    except AuthoringProcessCancelled as exc:
        exc.metrics = measure(False, None)
        raise
    except subprocess.TimeoutExpired as exc:
        raise LLMError(
            f"{name} turn timed out",
            metrics=measure(True, None),
        ) from exc
    except (OSError, LLMError) as exc:
        raise LLMError(
            f"{name} CLI execution failed: {type(exc).__name__}",
            metrics=replace(measure(False, str(exc)), failure_category=(
                "invalid_output" if isinstance(exc, LLMError) else "execution"
            )),
        ) from exc
    finally:
        # Capture the provider's final output before parsing/validation, including
        # malformed output and partial/error results from failed or cancelled calls.
        if context.on_response is not None:
            read_error = None
            try:
                raw = read_raw()
            except OSError as exc:
                raw, read_error = None, type(exc).__name__
            context.on_response({
                "raw_response": raw, "read_error": read_error,
                "session_id": continuation,
            })
    metrics = measure(False, proc.stderr if proc.returncode else None)
    if proc.returncode:
        category = f" ({metrics.failure_category})" if metrics.failure_category else ""
        raise LLMError(f"{name} exited with status {proc.returncode}{category}", metrics=metrics)
    try:
        value = request.response_model.model_validate(read_value())
    except (OSError, ValueError) as exc:
        if isinstance(exc, (OSError, ValidationError)) or metrics.failure_category is None:
            metrics = replace(metrics, failure_category="invalid_output")
        raise LLMError(f"{name} returned no valid final message", metrics=metrics) from exc
    return LLMResult(value=value, metrics=metrics, continuation=continuation)
