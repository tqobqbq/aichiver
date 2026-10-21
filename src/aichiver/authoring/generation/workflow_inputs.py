"""Database-backed, inputs for workflow generation."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass

from sqlalchemy.orm import Session

from aichiver.db.models import ApexDomain

from .errors import AuthoringError


SessionScope = Callable[[], AbstractContextManager[Session]]


@dataclass(frozen=True, slots=True)
class AuthoringInputs:
    """Target identity and prompt context loaded from the application DB."""

    apex_domain_id: int | None
    apex_hostname: str
    subject_term: str


def load_authoring_inputs(
    sessions: SessionScope,
    subject_term: str | None,
    apex_domain_id: int | None,
) -> AuthoringInputs:
    if subject_term is None:
        raise AuthoringError("generation subject term is unavailable")
    with sessions() as db:
        apex = db.get(ApexDomain, apex_domain_id) if apex_domain_id is not None else None
        return AuthoringInputs(
            apex_domain_id=None if apex is None else apex.id,
            apex_hostname="" if apex is None else apex.apex_hostname,
            subject_term=subject_term,
        )


__all__ = ["AuthoringInputs", "SessionScope", "load_authoring_inputs"]
