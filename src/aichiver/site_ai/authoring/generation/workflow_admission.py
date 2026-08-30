"""Host admission of one validated candidate workspace."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from .errors import AgentWorkflowAdapterError


def require_ready_candidate(
    result: Mapping[str, object],
    *,
    claim_workspace: Path,
) -> Path:
    raw_candidate_dir = result.get("candidate_dir")
    if not isinstance(raw_candidate_dir, str):
        raise AgentWorkflowAdapterError(
            "agent returned an invalid candidate workspace"
        )
    try:
        candidate_dir = Path(raw_candidate_dir).resolve(strict=True)
    except OSError as exc:
        raise AgentWorkflowAdapterError(
            "agent candidate workspace is unavailable"
        ) from exc
    if candidate_dir != claim_workspace:
        raise AgentWorkflowAdapterError(
            "agent returned a candidate outside the claim workspace"
        )
    validation = result.get("validation")
    if not isinstance(validation, Mapping) or validation.get("status") != "ok":
        raise AgentWorkflowAdapterError(
            "agent generation returned an invalid validation attestation"
        )
    return candidate_dir


__all__ = [
    "require_ready_candidate",
]
