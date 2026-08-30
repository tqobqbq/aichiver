"""Database-backed, leakage-audited inputs for workflow generation."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from types import SimpleNamespace

from sqlalchemy.orm import Session

from aichiver.db.models import ApexDomain
from aichiver.site_ai.authoring.inputs import AuthoringTopicContext

from .errors import AgentWorkflowAdapterError


SessionScope = Callable[[], AbstractContextManager[Session]]


@dataclass(frozen=True, slots=True)
class AuthoringInputs:
    """Target identity and prompt context loaded from the application DB."""

    apex: SimpleNamespace
    model_context: dict[str, object]


def load_authoring_inputs(
    sessions: SessionScope,
    topic_context: AuthoringTopicContext | None,
    apex_domain_id: int,
) -> AuthoringInputs:
    if topic_context is None:
        raise AgentWorkflowAdapterError("generation subject term is unavailable")
    with sessions() as db:
        apex = db.get(ApexDomain, apex_domain_id)
        if apex is None:
            raise AgentWorkflowAdapterError("generation apex is unavailable")
        detached = SimpleNamespace(
            id=int(apex.id),
            apex_hostname=str(apex.apex_hostname),
        )
    return AuthoringInputs(
        apex=detached,
        model_context={"subject_term": topic_context.subject_term},
    )


__all__ = ["AuthoringInputs", "SessionScope", "load_authoring_inputs"]
