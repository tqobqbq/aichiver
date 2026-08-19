"""Database-backed, leakage-audited inputs for workflow generation."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from types import SimpleNamespace

from sqlalchemy.orm import Session

from aichiver.db.models import ApexDomain, ProxyEndpoint
from aichiver.site_ai.authoring.inputs import AuthoringTopicContext

from .errors import AgentWorkflowAdapterError


SessionScope = Callable[[], AbstractContextManager[Session]]


@dataclass(frozen=True, slots=True)
class AuthoringInputs:
    """Separated model input and host-only leakage-audit material."""

    apex: SimpleNamespace
    model_context: dict[str, object]
    sensitive_audit_values: dict[str, object]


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
        proxies = [
            str(row[0])
            for row in (
                db.query(ProxyEndpoint.proxy_url)
                .order_by(ProxyEndpoint.id.asc())
                .all()
            )
            if isinstance(row[0], str) and row[0]
        ]
        database_url = _database_url_audit_value(db)
        detached = SimpleNamespace(
            id=int(apex.id),
            apex_hostname=str(apex.apex_hostname),
        )
    sensitive_audit_values: dict[str, object] = {}
    if database_url:
        sensitive_audit_values["AICHIVER_DATABASE_URL"] = database_url
    sensitive_audit_values.update(
        {
            f"AICHIVER_PROXY_URL_{index}": value
            for index, value in enumerate(proxies)
        }
    )
    return AuthoringInputs(
        apex=detached,
        model_context={"subject_term": topic_context.subject_term},
        sensitive_audit_values=sensitive_audit_values,
    )


def _database_url_audit_value(db: Session) -> str:
    """Render the physical DB URL solely for exact-literal leakage checks."""

    bind = db.get_bind()
    url = getattr(bind, "url", None)
    if url is None:
        url = getattr(getattr(bind, "engine", None), "url", None)
    render = getattr(url, "render_as_string", None)
    return render(hide_password=False) if callable(render) else str(url or "")


__all__ = ["AuthoringInputs", "SessionScope", "load_authoring_inputs"]
