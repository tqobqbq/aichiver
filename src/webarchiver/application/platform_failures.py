"""Classification for platform-owned persistence and consistency failures."""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy.exc import SQLAlchemyError

from webarchiver.capture.global_politeness import RateLimitUnavailable
from webarchiver.capture.persistence import (
    CaptureIdentityMismatchError,
    CapturePersistenceError,
)
from webarchiver.db.session import SavepointSettlementError
from webarchiver.script_runtime.binding import ScriptRecordPersistenceError
from webarchiver.site_ai.errors import SiteAiPlatformPersistenceError
from webarchiver.site_ai.governance_locks import SiteAiGovernanceConflict
from webarchiver.site_ai.records import RecordViewPersistenceError
from webarchiver.storage.shared import ArtifactReuseIntegrityError
from webarchiver.worker.contracts import WorkerExecutionOutcomeUnknown


_NON_DURABLE_PLATFORM_FAILURE_TYPES = (
    SQLAlchemyError,
    OSError,
    ArtifactReuseIntegrityError,
    RecordViewPersistenceError,
    ScriptRecordPersistenceError,
    CaptureIdentityMismatchError,
    CapturePersistenceError,
    RateLimitUnavailable,
    SiteAiPlatformPersistenceError,
    SiteAiGovernanceConflict,
    SavepointSettlementError,
    WorkerExecutionOutcomeUnknown,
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
        if current.__context__ is not None:
            pending.append(current.__context__)
        if current.__cause__ is not None:
            pending.append(current.__cause__)


def is_non_durable_platform_failure(exc: BaseException) -> bool:
    """Return whether URL settlement is unsafe after ``exc``.

    Typed persistence/consistency failures, SQLAlchemy transaction failures,
    and operating-system storage failures qualify. Authored assertions,
    validation errors and script commit violations deliberately remain outside
    this policy.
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
