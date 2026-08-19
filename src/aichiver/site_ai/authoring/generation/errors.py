"""Generation and workflow-adapter failures with sealed host evidence."""

from __future__ import annotations

from aichiver.site_ai.authoring.agents.failures import (
    generation_failure_projection_payload,
    trusted_generation_failure_projection,
)


class AgentGenerationError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        metrics: dict[str, object] | None = None,
        _generation_failure: object | None = None,
    ) -> None:
        self.metrics = dict(metrics) if metrics is not None else None
        self.__generation_failure = trusted_generation_failure_projection(
            _generation_failure
        )
        super().__init__(message)


class AgentWorkflowAdapterError(RuntimeError):
    """The model adapter could not establish a trustworthy workflow input."""


class TargetCatalogLimitExceeded(AgentWorkflowAdapterError):
    """The configured target catalog cannot represent every eligible package."""


def agent_generation_failure_projection(
    error: BaseException,
) -> dict[str, str] | None:
    """Read only the base error's private host seal and return fixed fields."""

    return generation_failure_projection_payload(agent_generation_failure_seal(error))


def agent_generation_failure_seal(error: BaseException) -> object | None:
    """Return the opaque seal for the next trusted in-process host boundary."""

    if not isinstance(error, AgentGenerationError):
        return None
    try:
        projection = object.__getattribute__(
            error,
            "_AgentGenerationError__generation_failure",
        )
    except (AttributeError, TypeError):
        return None
    return trusted_generation_failure_projection(projection)


def bind_agent_generation_failure(
    error: AgentGenerationError,
    projection: object | None,
) -> None:
    """Bind a trusted host seal while ignoring exception attribute hooks."""

    sealed = trusted_generation_failure_projection(projection)
    if sealed is not None:
        object.__setattr__(
            error,
            "_AgentGenerationError__generation_failure",
            sealed,
        )


__all__ = [
    "AgentGenerationError",
    "AgentWorkflowAdapterError",
    "TargetCatalogLimitExceeded",
    "agent_generation_failure_projection",
]
