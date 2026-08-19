"""Capability models and shared broker error types."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
import os
from pathlib import Path

from sqlalchemy.orm import Session

from aichiver.site_ai.authoring.mcp.runtime import (
    BROKER_SOCKET_ENV,
    BROKER_TOKEN_ENV,
)


SessionScope = Callable[[], AbstractContextManager[Session]]


class AuthoringToolBrokerError(RuntimeError):
    """The authoring capability endpoint could not be established or trusted."""

@dataclass(frozen=True, slots=True)
class AuthoringToolCapability:
    socket_path: Path
    token: str

    def environment(self) -> dict[str, str]:
        return {
            BROKER_SOCKET_ENV: os.fspath(self.socket_path),
            BROKER_TOKEN_ENV: self.token,
        }

@dataclass(frozen=True, slots=True)
class _AuthoringStageTool:
    effective_name: str
    draft: bool
    post_discovery: bool
    finish: bool
    mutation: bool

@dataclass(frozen=True, slots=True)
class _ClosureTree:
    digest: str
    entries: tuple[tuple[str, int, str], ...]

@dataclass(frozen=True, slots=True)
class _AuthoringStageAdmission:
    kind: str
