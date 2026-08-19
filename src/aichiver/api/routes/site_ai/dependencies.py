from __future__ import annotations

import logging

from fastapi import HTTPException, Request, Response

from aichiver.site_ai.console.errors import (
    ConsoleConflict,
    ConsoleError,
    ConsoleInvalidRequest,
    ConsoleNotFound,
    ConsoleSnapshotUnavailable,
)
from aichiver.site_ai.console.service import SiteAiConsoleService


_LOG = logging.getLogger(__name__)


def disable_http_caching(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def console_service(request: Request) -> SiteAiConsoleService:
    try:
        return request.app.state.runtime_manager.require_governance().console
    except Exception as exc:
        _LOG.warning("Site-AI console service is unavailable", exc_info=True)
        raise HTTPException(
            status_code=503,
            detail="Site-AI workflow unavailable",
        ) from exc


def authoring_runtime(request: Request) -> object:
    try:
        return request.app.state.runtime_manager.require_authoring()
    except Exception as exc:
        _LOG.warning("Site-AI authoring runtime is unavailable", exc_info=True)
        raise HTTPException(
            status_code=503,
            detail="Site-AI package generation unavailable",
        ) from exc


def console_http_error(error: ConsoleError) -> HTTPException:
    if isinstance(error, ConsoleNotFound):
        return HTTPException(status_code=404, detail=str(error))
    if isinstance(error, ConsoleConflict):
        return HTTPException(status_code=409, detail=str(error))
    if isinstance(error, ConsoleInvalidRequest):
        return HTTPException(status_code=400, detail=str(error))
    if isinstance(error, ConsoleSnapshotUnavailable):
        _LOG.warning(
            "Site-AI %s snapshot is unavailable",
            error.kind,
            exc_info=True,
        )
        return HTTPException(
            status_code=409,
            detail=(
                f"Site-AI {error.kind} snapshot is unavailable or inconsistent"
            ),
        )
    raise TypeError(f"unsupported console error: {type(error).__name__}")


__all__ = [
    "authoring_runtime",
    "console_http_error",
    "console_service",
    "disable_http_caching",
]
