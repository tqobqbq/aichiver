"""Host policy normalization for workflow-driven generation."""

from __future__ import annotations

import os
from pathlib import Path

from aichiver.site_ai.authoring.agents.codex.stream_budget import (
    site_ai_codex_stream_budget_status,
)
from aichiver.site_ai.workflow.feedback import (
    ValidationFeedbackError,
    loads_summary,
)
from aichiver.site_ai.workflow.state import (
    OP_CHANGE,
    OP_CREATE,
    OP_REPAIR,
    OP_REUSE,
)

from .constraints import PackageOperation
from .errors import AgentWorkflowAdapterError


def decode_validation_summary(value: str) -> dict[str, object]:
    """Keep host-authored validation feedback structured in TARGET CONTEXT."""

    try:
        return loads_summary(value)
    except (TypeError, ValueError, ValidationFeedbackError) as exc:
        raise AgentWorkflowAdapterError("validation feedback is invalid") from exc


def current_authoring_budget_limits() -> tuple[int, int]:
    status = site_ai_codex_stream_budget_status()
    limits = status.get("limits")
    values = (
        (
            limits.get("completed_tool_calls"),
            limits.get("uncached_input_plus_output_tokens"),
        )
        if type(limits) is dict
        else (None, None)
    )
    if status.get("configured") is not True or any(
        type(value) is not int or value <= 0 for value in values
    ):
        raise AgentWorkflowAdapterError("authoring stream budget is not configured")
    return int(values[0]), int(values[1])


def authoring_operation(operation: str) -> PackageOperation:
    if operation == OP_CREATE:
        return "create"
    if operation in {OP_REUSE, OP_CHANGE}:
        return "reuse"
    if operation == OP_REPAIR:
        return "repair"
    raise AgentWorkflowAdapterError(f"unsupported authoring operation: {operation!r}")


def absolute_path(value: str | Path) -> Path:
    return Path(os.path.abspath(os.fspath(Path(value).expanduser())))


__all__ = [
    "absolute_path",
    "authoring_operation",
    "current_authoring_budget_limits",
    "decode_validation_summary",
]
