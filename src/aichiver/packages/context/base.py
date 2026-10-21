"""Operation-local context values sharing a session managed by SDK stages."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import text
from sqlalchemy.orm import Session

from site_package_sdk import FetchedResponse

if TYPE_CHECKING:
    from aichiver.packages.cell import RunCancellation


class DatabaseSession:
    """SQL text or statements executed in the current host-managed stage."""

    __slots__ = ("_session",)

    def __init__(self, session: Session) -> None:
        self._session = session

    def execute(self, statement: object, parameters: object = None) -> object:
        return self._session.execute(_executable(statement), parameters)

    def scalar(self, statement: object, parameters: object = None) -> object:
        return self._session.scalar(_executable(statement), parameters)

    def scalars(self, statement: object, parameters: object = None) -> object:
        return self._session.scalars(_executable(statement), parameters)


def _executable(statement: object) -> object:
    return text(statement) if isinstance(statement, str) else statement


@dataclass(slots=True)
class DirectOperationContext:
    """The host side of one package call, used by the registered SDK functions.

    Capabilities share this call's session and scratch directory. SDK dispatch
    commits stages; validation and lifecycle prepare remain atomic.
    """

    db: DatabaseSession
    auth: object
    url_blacklist: object
    http: object
    browser: object
    archive: object
    learning: object
    urls: object
    periodic: object
    packages: object
    store_artifact: Callable[[bytes], int]
    scratch: Path
    resources: Path
    stage_fetch_observation: Callable[[FetchedResponse], None]
    stage_fetch_failure: Callable[[str, BaseException], None]
    cancellation: RunCancellation
    rate_limits: object | None = None
    stages: object | None = None


__all__ = ["DatabaseSession", "DirectOperationContext"]
