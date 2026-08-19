"""Host-only inventory for model-visible leakage auditing."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from aichiver.site_ai.authoring.agents.run import AgentRun


def model_visibility_inputs(
    *,
    repo_root: str | Path,
    reference_root: Path,
    run: AgentRun,
    authoring_mcp_env: Mapping[str, str],
    forbidden_boundary_values: Mapping[str, object] | None,
) -> dict[str, object]:
    """Build the host-only inventory used to reject leaked literals.

    The returned mapping is consumed only by
    :func:`model_boundary_forbidden_values`.  It must never be added to a
    prompt, agent environment, event, metric, or exception.
    """

    values: dict[str, object] = {
        "AICHIVER_LLM_CLI_ROOT": str(repo_root),
        "AICHIVER_SITE_AI_AGENT_REFERENCE_ROOT": str(reference_root),
        "AICHIVER_SITE_AI_AUTHORING_RUN_ROOT": str(run.root),
        **{str(name): str(value) for name, value in authoring_mcp_env.items()},
    }
    values.update(
        {
            str(key): value
            for key, value in dict(forbidden_boundary_values or {}).items()
            if isinstance(key, str)
        }
    )
    return values




__all__ = ["model_visibility_inputs"]

