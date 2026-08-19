from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from aichiver.db.session import SessionLocal
from aichiver.execution_gates.context import bind_execution_scope
from aichiver.execution_gates.admission import (
    GlobalExecutionScope,
    RouteDecision,
)

DbSession = Session


async def global_execution_scope(
    request: Request,
) -> AsyncIterator[GlobalExecutionScope]:
    """Acquire the shared project-DB gate before any data Session exists."""

    runtime = getattr(request.app.state, "runtime_manager", None)
    if runtime is None or not callable(getattr(runtime, "require_execution", None)):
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
        scope = await run_in_threadpool(context.__enter__)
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
        await run_in_threadpool(context.__exit__, None, None, None)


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
