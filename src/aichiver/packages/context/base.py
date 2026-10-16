"""Operation-local context values bound to one root database session."""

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
    """SQL text or statements executed in the operation's root transaction."""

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

    Every capability is bound to the one root transaction and scratch
    directory created for this call.
    """

    db: DatabaseSession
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


__all__ = ["DatabaseSession", "DirectOperationContext"]
