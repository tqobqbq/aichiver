from __future__ import annotations

from collections.abc import Iterator

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from webarchiver.db.session import SessionLocal
from webarchiver.route_packages.execution_context import bind_execution_scope
from webarchiver.route_packages.routing import (
    GlobalExecutionScope,
    RouteDecision,
)


DbSession = Session


def global_execution_scope(request: Request) -> Iterator[GlobalExecutionScope]:
    """Acquire the shared project-DB gate before any data Session exists."""

    runtime = getattr(request.app.state, "site_ai_runtime", None)
    if runtime is None:
        raise HTTPException(status_code=503, detail="execution boundary unavailable")
    try:
        execution = runtime.require_execution()
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="execution boundary unavailable",
        ) from exc
    try:
        context = execution.execution_scope()
        scope = context.__enter__()
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail="database gate indeterminate",
        ) from exc
    try:
        if not scope.can_execute:
            detail = (
                "database maintenance"
                if scope.decision is RouteDecision.MAINTENANCE
                else "database gate indeterminate"
            )
            raise HTTPException(status_code=503, detail=detail)
        with bind_execution_scope(scope):
            request.state.global_execution_scope = scope
            yield scope
    finally:
        context.__exit__(None, None, None)


def db_session(
    scope: GlobalExecutionScope = Depends(global_execution_scope),
) -> Iterator[Session]:
    """Open and close the request Session wholly inside the global lease."""

    try:
        session = SessionLocal(execution_scope=scope)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    try:
        yield session
        try:
            scope.assert_active()
        except Exception as exc:
            quarantine = getattr(scope, "quarantine", None)
            if callable(quarantine):
                quarantine(exc)
            raise HTTPException(
                status_code=503,
                detail="database gate became indeterminate",
            ) from exc
    finally:
        session.close()


__all__ = ["DbSession", "db_session", "global_execution_scope"]
