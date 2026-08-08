"""Task-local proof that project database access owns the global gate."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Protocol


class ExecutionFence(Protocol):
    """Proof that a project-database operation still owns its execution gate."""

    def assert_active(self) -> None: ...

    def quarantine(self, cause: BaseException | None = None) -> None: ...


class ExecutionScope(ExecutionFence, Protocol):
    """An execution fence that may also be bound for nested Session creation."""

    @property
    def can_execute(self) -> bool: ...


class ExecutionScopeRequired(RuntimeError):
    """A project Session was requested outside the global execution gate."""


_CURRENT_SCOPE: ContextVar[ExecutionScope | None] = ContextVar(
    "webarchiver_project_db_execution_scope",
    default=None,
)


@contextmanager
def bind_execution_scope(scope: ExecutionScope) -> Iterator[ExecutionScope]:
    """Make one already-acquired scope visible to Session construction.

    Binding never acquires a second lease.  It only carries the caller's
    existing proof across the small seam between admission and SessionLocal.
    """

    if not getattr(scope, "can_execute", False):
        raise ExecutionScopeRequired("global execution scope is not runnable")
    token = _CURRENT_SCOPE.set(scope)
    try:
        yield scope
    finally:
        _CURRENT_SCOPE.reset(token)


def current_execution_scope() -> ExecutionScope:
    """Return the bound scope or fail before a project Session can exist."""

    scope = _CURRENT_SCOPE.get()
    if scope is None:
        raise ExecutionScopeRequired(
            "project database access requires a global execution scope"
        )
    if not scope.can_execute:
        raise ExecutionScopeRequired("global execution scope is no longer runnable")
    return scope


__all__ = [
    "ExecutionFence",
    "ExecutionScope",
    "ExecutionScopeRequired",
    "bind_execution_scope",
    "current_execution_scope",
]
