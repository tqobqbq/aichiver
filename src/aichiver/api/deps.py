"""Request access to the one application resource graph."""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from aichiver.app import AppResources


def app_resources(request: Request) -> AppResources:
    resources = getattr(request.app.state, "resources", None)
    if resources is None:
        raise HTTPException(status_code=503, detail="application is unavailable")
    return resources


def db_session(request: Request) -> Iterator[Session]:
    with app_resources(request).session_factory() as session:
        yield session


__all__ = ["app_resources", "db_session"]
