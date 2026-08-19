from __future__ import annotations

from enum import Enum

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from aichiver.db.models import SweepState
from aichiver.site_ai.runtime.protocol.operations import (
    ActivationPrepareOperation,
    ProcessUrlOperation,
    ValidationOperation,
)
from aichiver.time import encode_project_second

_ACTIVATION_BACKEND_LOCK_CLASS = 1_463_897_540
_VALIDATION_BACKEND_LOCK_CLASS = 1_463_897_541
_PROCESS_URL_SWEEP_LOCK_CLASS = 1_463_897_542
_PROCESS_URL_SWEEP_LOCK_ID = 1


class ProcessUrlSweepExpired(RuntimeError):
    """The worker's frozen sweep is no longer the durable current sweep."""


def hold_process_url_sweep_fence(
    session: Session,
    operation: ProcessUrlOperation,
) -> None:
    """Fence one process transaction against rollover and reject stale sweeps."""

    _backend_fence_session(session, "process_url")
    if type(operation) is not ProcessUrlOperation:
        raise TypeError("operation must be ProcessUrlOperation")
    if not _is_postgresql(session):
        return
    session.execute(
        text("SELECT pg_advisory_xact_lock_shared(:class_id, :lock_id)"),
        {
            "class_id": _PROCESS_URL_SWEEP_LOCK_CLASS,
            "lock_id": _PROCESS_URL_SWEEP_LOCK_ID,
        },
    )
    started_at = session.scalar(
        select(SweepState.sweep_started_at).where(SweepState.id == 1)
    )
    if (
        started_at is None
        or encode_project_second(started_at) != operation.selection.sweep_started_at
    ):
        raise ProcessUrlSweepExpired(
            "process URL selection belongs to an expired sweep"
        )


def hold_process_url_rollover_fence(session: Session) -> None:
    """Wait until old process transactions drain and fence delayed workers."""

    _backend_fence_session(session, "frontier rollover")
    if not _is_postgresql(session):
        return
    session.execute(
        text("SELECT pg_advisory_xact_lock(:class_id, :lock_id)"),
        {
            "class_id": _PROCESS_URL_SWEEP_LOCK_CLASS,
            "lock_id": _PROCESS_URL_SWEEP_LOCK_ID,
        },
    )


def hold_activation_backend_fence(
    session: Session,
    operation: ActivationPrepareOperation,
) -> None:
    """Hold a session lock until the disposable activation worker exits."""

    _activation_session(session)
    if type(operation) is not ActivationPrepareOperation:
        raise TypeError("operation must be ActivationPrepareOperation")
    if session.get_bind().dialect.name != "postgresql":
        return
    session.execute(
        text("SELECT pg_advisory_lock(:class_id, :package_id)"),
        {
            "class_id": _ACTIVATION_BACKEND_LOCK_CLASS,
            "package_id": operation.package_id,
        },
    )


def activation_backend_terminated(
    session: Session,
    operation: ActivationPrepareOperation,
) -> bool:
    """Prove that no earlier activation root backend still owns its fence."""

    _activation_session(session)
    if type(operation) is not ActivationPrepareOperation:
        raise TypeError("operation must be ActivationPrepareOperation")
    if session.get_bind().dialect.name != "postgresql":
        return True
    parameters = {
        "class_id": _ACTIVATION_BACKEND_LOCK_CLASS,
        "package_id": operation.package_id,
    }
    acquired = session.scalar(
        text("SELECT pg_try_advisory_lock(:class_id, :package_id)"),
        parameters,
    )
    if acquired is not True:
        return False
    released = session.scalar(
        text("SELECT pg_advisory_unlock(:class_id, :package_id)"),
        parameters,
    )
    if released is not True:
        raise RuntimeError("activation backend fence release was not confirmed")
    return True


def hold_validation_backend_fence(
    session: Session,
    operation: ValidationOperation,
) -> None:
    """Hold a session lock until the disposable validation worker exits."""

    _backend_fence_session(session, "validation")
    if type(operation) is not ValidationOperation:
        raise TypeError("operation must be ValidationOperation")
    if session.get_bind().dialect.name != "postgresql":
        return
    session.execute(
        text("SELECT pg_advisory_lock(:class_id, :candidate_id)"),
        {
            "class_id": _VALIDATION_BACKEND_LOCK_CLASS,
            "candidate_id": operation.candidate_id,
        },
    )


def validation_backend_terminated(
    session: Session,
    operation: ValidationOperation,
) -> bool:
    """Prove that no earlier validation root backend still owns its fence."""

    _backend_fence_session(session, "validation")
    if type(operation) is not ValidationOperation:
        raise TypeError("operation must be ValidationOperation")
    if session.get_bind().dialect.name != "postgresql":
        return True
    parameters = {
        "class_id": _VALIDATION_BACKEND_LOCK_CLASS,
        "candidate_id": operation.candidate_id,
    }
    acquired = session.scalar(
        text("SELECT pg_try_advisory_lock(:class_id, :candidate_id)"),
        parameters,
    )
    if acquired is not True:
        return False
    released = session.scalar(
        text("SELECT pg_advisory_unlock(:class_id, :candidate_id)"),
        parameters,
    )
    if released is not True:
        raise RuntimeError("validation backend fence release was not confirmed")
    return True


class RenderRecoveryAction(str, Enum):
    FAIL_REQUEST_NO_RETRY = "fail_request_no_retry"


class FrontendActionRecoveryAction(str, Enum):
    INDETERMINATE_NO_RETRY = "indeterminate_no_retry"


def classify_render_recovery() -> RenderRecoveryAction:
    return RenderRecoveryAction.FAIL_REQUEST_NO_RETRY


def classify_frontend_action_recovery() -> FrontendActionRecoveryAction:
    return FrontendActionRecoveryAction.INDETERMINATE_NO_RETRY


def _activation_session(value: object) -> Session:
    return _backend_fence_session(value, "activation")


def _backend_fence_session(value: object, operation: str) -> Session:
    if not isinstance(value, Session):
        raise TypeError(f"{operation} backend fence requires a SQLAlchemy Session")
    return value


def _is_postgresql(session: Session) -> bool:
    bind = session.bind
    return bind is not None and bind.dialect.name == "postgresql"


__all__ = [
    "FrontendActionRecoveryAction",
    "ProcessUrlSweepExpired",
    "RenderRecoveryAction",
    "activation_backend_terminated",
    "classify_frontend_action_recovery",
    "classify_render_recovery",
    "hold_activation_backend_fence",
    "hold_process_url_rollover_fence",
    "hold_process_url_sweep_fence",
    "hold_validation_backend_fence",
    "validation_backend_terminated",
]
