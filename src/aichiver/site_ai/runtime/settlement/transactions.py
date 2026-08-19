"""Root transaction outcomes and independent failure transactions."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager

from sqlalchemy import text
from sqlalchemy.orm import Session

from aichiver.db.session import commit_outcome_may_be_unknown
from aichiver.site_ai.runtime.settlement.errors import (
    ActivationCommitOutcomeUnknown,
    FailureSettlementError,
    FrontendActionOutcomeIndeterminate,
    OperationSelectionConflict,
    PeriodicCommitOutcomeUnknown,
    ProcessUrlCommitOutcomeUnknown,
    RollbackOutcomeUnknown,
    TransactionOutcomeUnknown,
)
from aichiver.time import validate_project_second


def read_database_project_second(session: Session) -> int:
    """Read one settlement timestamp from the authoritative database clock."""

    require_session(session)
    value = session.scalar(
        text("SELECT public.aichiver_project_second(clock_timestamp())")
    )
    return validate_project_second(value)


def require_none(value: object, label: str) -> None:
    if value is not None:
        raise TypeError(f"{label} must return None")


def rollback_root(session: Session, operation: str) -> None:
    try:
        session.rollback()
    except BaseException as failure:
        raise RollbackOutcomeUnknown(operation) from failure


def commit_root(session: Session, operation: str) -> None:
    try:
        session.flush()
    except BaseException:
        rollback_root(session, operation)
        raise
    try:
        session.commit()
    except BaseException as failure:
        if not commit_outcome_may_be_unknown(failure):
            try:
                session.rollback()
            except BaseException as rollback_failure:
                failure.add_note(
                    "root cleanup after rejected COMMIT also failed: "
                    f"{type(rollback_failure).__name__}: {rollback_failure}"
                )
            raise
        if operation == "process_url":
            error: TransactionOutcomeUnknown = ProcessUrlCommitOutcomeUnknown()
        elif operation == "periodic":
            error = PeriodicCommitOutcomeUnknown()
        elif operation == "activation_prepare":
            error = ActivationCommitOutcomeUnknown()
        elif operation == "frontend_action":
            error = FrontendActionOutcomeIndeterminate()
        else:
            error = TransactionOutcomeUnknown(
                operation,
                f"{operation} COMMIT outcome is unknown",
            )
        raise error from failure


def record_failure(
    *,
    operation: str,
    callback: object,
    selection: object,
    failure: BaseException,
) -> None:
    if not callable(callback):
        raise TypeError(f"{operation} failure settlement callback is not callable")
    try:
        result = callback(selection, failure)
        require_none(result, f"record_{operation}_failure")
    except BaseException as settlement_failure:
        error = FailureSettlementError(operation)
        error.add_note(f"original package failure: {type(failure).__name__}: {failure}")
        raise error from settlement_failure


def require_session(value: object) -> Session:
    if not isinstance(value, Session):
        raise TypeError("settlement requires a SQLAlchemy Session")
    return value


def require_one_row(result: object, label: str) -> None:
    if getattr(result, "rowcount", None) != 1:
        raise OperationSelectionConflict(
            f"{label} settlement no longer matches its frozen selection"
        )


@contextmanager
def independent_session(
    factory: Callable[[], Session],
) -> Iterator[Session]:
    session = factory()
    if not isinstance(session, Session):
        raise TypeError("session_factory must return a SQLAlchemy Session")
    try:
        yield session
    except BaseException:
        try:
            session.rollback()
        finally:
            session.close()
        raise
    else:
        session.close()


__all__ = [
    "commit_root",
    "independent_session",
    "read_database_project_second",
    "record_failure",
    "require_none",
    "require_one_row",
    "require_session",
    "rollback_root",
]
