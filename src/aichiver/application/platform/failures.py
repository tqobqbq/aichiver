"""Classification for platform-owned persistence and consistency failures."""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy.exc import SQLAlchemyError

from aichiver.capture.politeness.postgres import RateLimitUnavailable
from aichiver.capture.persistence import (
    CaptureIdentityMismatchError,
    CapturePersistenceError,
)
from aichiver.db.session import SavepointSettlementError
from aichiver.execution_gates.gates import GateBackendError
from aichiver.site_ai.runtime.errors import SiteAiPlatformExecutionError
from aichiver.site_ai.source.errors import SiteAiPlatformPersistenceError


_NON_DURABLE_PLATFORM_FAILURE_TYPES = (
    SQLAlchemyError,
    CaptureIdentityMismatchError,
    CapturePersistenceError,
    RateLimitUnavailable,
    SiteAiPlatformExecutionError,
    SiteAiPlatformPersistenceError,
    SavepointSettlementError,
    GateBackendError,
)


def iter_exception_graph(exc: BaseException) -> Iterator[BaseException]:
    """Yield an exception, its groups, causes and contexts exactly once."""

    pending = [exc]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        if isinstance(current, BaseExceptionGroup):
            pending.extend(reversed(current.exceptions))
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        elif not current.__suppress_context__ and current.__context__ is not None:
            pending.append(current.__context__)


def is_non_durable_platform_failure(exc: BaseException) -> bool:
    """Return whether URL settlement is unsafe after ``exc``.

    Typed persistence/consistency failures and SQLAlchemy transaction failures
    qualify.  A raw ``OSError`` or an early protocol error does not: callers
    must classify the final transaction/capability outcome explicitly.
    """

    return any(
        isinstance(current, _NON_DURABLE_PLATFORM_FAILURE_TYPES)
        for current in iter_exception_graph(exc)
    )


def exception_graph_contains(
    exc: BaseException,
    exception_type: type[BaseException] | tuple[type[BaseException], ...],
) -> bool:
    return any(
        isinstance(current, exception_type)
        for current in iter_exception_graph(exc)
    )


__all__ = [
    "exception_graph_contains",
    "is_non_durable_platform_failure",
    "iter_exception_graph",
]
