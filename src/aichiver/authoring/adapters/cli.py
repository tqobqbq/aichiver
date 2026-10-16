"""Shared execution of a local CLI with JSONL events and structured output."""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Callable, Mapping

from jsonschema import ValidationError, validate

from aichiver.authoring.llm import AdapterContext, LLMError, LLMRequest, LLMResult, TurnMetrics
from aichiver.infra.process.tree import AuthoringProcessCancelled, run_process_tree
from aichiver.strict_json import strict_json_loads


def run_cli(
    request: LLMRequest,
    context: AdapterContext,
    argv: list[str],
    *,
    read_value: Callable[[str], object],
    measure: Callable[[object, bool, str | None], TurnMetrics],
    session_id: Callable[[Mapping[str, object]], str | None],
) -> LLMResult:
    """Contain, cancel, measure and validate one invocation for either CLI."""
    name = request.config.adapter
    if context.authoring_cgroup_root is None:
        raise LLMError("LLM calls require cgroup containment")
    if context.cancel_event.is_set():
        raise AuthoringProcessCancelled("LLM call was cancelled")
    if request.deadline <= time.monotonic():
        raise LLMError(f"{name} turn timed out", metrics=measure("", True, None))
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
        exc.metrics = measure(getattr(exc, "output", ""), False, None)
        raise
    except subprocess.TimeoutExpired as exc:
        raise LLMError(
            f"{name} turn timed out",
            metrics=measure(exc.output, True, None),
        ) from exc
    except (OSError, LLMError) as exc:
        raise LLMError(
            f"{name} CLI execution failed: {type(exc).__name__}",
            metrics=measure(getattr(exc, "output", ""), False, str(exc)),
        ) from exc
    metrics = measure(proc.stdout, False, proc.stderr if proc.returncode else None)
    if proc.returncode:
        raise LLMError(f"{name} exited with status {proc.returncode}", metrics=metrics)
    try:
        value = read_value(proc.stdout)
        if not isinstance(value, dict):
            raise ValueError("structured output must be an object")
        validate(value, dict(request.schema))
    except (OSError, ValueError, ValidationError) as exc:
        raise LLMError(f"{name} returned no valid final message", metrics=metrics) from exc
    return LLMResult(value=value, metrics=metrics, continuation=continuation)


def json_events(stdout: object) -> list[dict[str, object]]:
    """Read complete records, including the usable prefix of an interrupted stream."""
    if isinstance(stdout, bytes):
        stdout = stdout.decode("utf-8", errors="replace")
    events = []
    for line in str(stdout or "").splitlines():
        try:
            event = strict_json_loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events
