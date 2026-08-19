"""Run package-owned periodic tasks through the trusted operation worker.

This module deliberately knows nothing about ``router.py`` or apex package
bindings.  A plan names its owner package and one stable ``periodic.TASKS``
key.  The worker re-reads that exact plan baseline, pins the current package
snapshot, invokes the task, and settles the task effects with the schedule
version/token CAS in one root transaction.
"""

from __future__ import annotations

from dataclasses import dataclass
from threading import RLock
from typing import Literal
from uuid import uuid4

from sqlalchemy.orm import Session

from aichiver.application.execution.coordination.leadership import CoordinatorLeadership
from aichiver.application.execution.periodic.scheduler import PeriodicScheduler
from aichiver.site_ai.extensions.periodic import (
    PeriodicPlanReadback,
    PeriodicRecoveryAction,
    PeriodicSelection,
    classify_periodic_readback,
)
from aichiver.site_ai.runtime.protocol.codec import (
    decode_operation_result,
    encode_operation_envelope,
)
from aichiver.site_ai.runtime.protocol.contracts import OperationKind
from aichiver.site_ai.runtime.protocol.operations import (
    OperationEnvelope,
    PeriodicOperation,
)
from aichiver.site_ai.runtime.protocol.results import PeriodicResult
from aichiver.site_ai.runtime.ports import (
    OperationExecutor,
    RemoteOperationFailure,
)


PeriodicTaskStatus = Literal[
    "committed",
    "stale",
    "failed",
    "settled_after_recovery",
    "retry_pending",
    "recovery_blocked",
]


@dataclass(frozen=True, slots=True)
class PeriodicTaskOutcome:
    plan_id: int
    site_ai_package_id: int
    apex_domain_id: int | None
    task_name: str
    status: PeriodicTaskStatus
    worker_dispatched: bool
    error: str | None = None

    def __post_init__(self) -> None:
        if self.status not in {
            "committed",
            "stale",
            "failed",
            "settled_after_recovery",
            "retry_pending",
            "recovery_blocked",
        }:
            raise ValueError("unsupported periodic task status")
        if type(self.worker_dispatched) is not bool:
            raise TypeError("worker_dispatched must be a boolean")


@dataclass(frozen=True, slots=True)
class _Dispatch:
    selection: PeriodicSelection
    trace_id: str


@dataclass(frozen=True, slots=True)
class _PendingRecovery:
    dispatch: _Dispatch
    mode: Literal["readback", "retry"]
    failure: str
    package_failure: bool


class PeriodicTaskRunner:
    """Execute and recover one exact periodic operation at a time.

    A failed or lost worker result is never translated into a blind retry.
    Readback consults only the selected plan row.  If PostgreSQL is unreadable,
    the exact reservation remains in memory and later polls continue recovery.
    """

    def __init__(
        self,
        *,
        operation_executor: OperationExecutor,
        scheduler: PeriodicScheduler | None = None,
        leadership: CoordinatorLeadership | None = None,
    ) -> None:
        self.scheduler = scheduler or PeriodicScheduler()
        if not callable(getattr(operation_executor, "execute", None)):
            raise TypeError("operation_executor must define execute(envelope)")
        self.operation_executor = operation_executor
        if leadership is not None and not isinstance(leadership, CoordinatorLeadership):
            raise TypeError("leadership must implement CoordinatorLeadership")
        self.leadership = leadership
        self._lock = RLock()
        self._pending: dict[int, _PendingRecovery] = {}
        self._claimed_pending: set[int] = set()

    @property
    def pending_recovery_count(self) -> int:
        with self._lock:
            return len(self._pending)

    @property
    def has_pending_recovery(self) -> bool:
        return self.pending_recovery_count > 0

    def run_next_due(
        self,
        db: Session,
        *,
        database_now: int | None = None,
        exclude_ids: set[int] | frozenset[int] = frozenset(),
    ) -> PeriodicTaskOutcome | None:
        """Recover one prior dispatch or launch the next due plan."""

        if self.leadership is not None:
            self.leadership.assert_held()

        pending = self._claim_pending()
        if pending is not None:
            return self._resume_pending(db, pending)

        selection = self.scheduler.reserve_next(
            db,
            database_now=database_now,
            exclude_ids=exclude_ids,
        )
        if selection is None:
            return None
        return self._execute_dispatch(
            db,
            _Dispatch(selection=selection, trace_id=uuid4().hex),
        )

    def _execute_dispatch(
        self,
        db: Session,
        dispatch: _Dispatch,
    ) -> PeriodicTaskOutcome:
        operation = PeriodicOperation(dispatch.selection)
        envelope = encode_operation_envelope(
            OperationEnvelope(operation, trace_id=dispatch.trace_id)
        )
        try:
            raw_result = self.operation_executor.execute(envelope)
            result = decode_operation_result(
                raw_result,
                expected_operation=OperationKind.PERIODIC,
            )
            if type(result) is not PeriodicResult:
                raise TypeError("periodic worker returned the wrong result type")
        except Exception as failure:
            return self._recover_failed_dispatch(db, dispatch, failure)
        except BaseException:
            # The process is terminating or the caller explicitly interrupted
            # it.  Preserve the selection for restart/readback and propagate.
            self._store_pending(
                _PendingRecovery(
                    dispatch=dispatch,
                    mode="readback",
                    failure="periodic execution interrupted",
                    package_failure=False,
                )
            )
            raise

        self.scheduler.release(dispatch.selection)
        return _outcome(
            dispatch.selection,
            status="committed" if result.outcome == "committed" else "stale",
            worker_dispatched=True,
        )

    def _recover_failed_dispatch(
        self,
        db: Session,
        dispatch: _Dispatch,
        failure: Exception,
    ) -> PeriodicTaskOutcome:
        if self.leadership is not None:
            self.leadership.assert_held()
        rendered = _bounded_error(failure)
        package_failure = _is_package_failure(failure)
        action = self._readback_action(db, dispatch.selection)
        if action is PeriodicRecoveryAction.BLOCKED:
            self._store_pending(
                _PendingRecovery(
                    dispatch=dispatch,
                    mode="readback",
                    failure=rendered,
                    package_failure=package_failure,
                )
            )
            return _outcome(
                dispatch.selection,
                status="recovery_blocked",
                worker_dispatched=True,
                error=rendered,
            )
        if action is PeriodicRecoveryAction.RETRY:
            self._store_pending(
                _PendingRecovery(
                    dispatch=dispatch,
                    mode="retry",
                    failure=rendered,
                    package_failure=package_failure,
                )
            )
            return _outcome(
                dispatch.selection,
                status="retry_pending",
                worker_dispatched=True,
                error=rendered,
            )

        self.scheduler.release(dispatch.selection)
        if action is PeriodicRecoveryAction.COMMITTED:
            return _outcome(
                dispatch.selection,
                status="failed" if package_failure else "settled_after_recovery",
                worker_dispatched=True,
                error=rendered if package_failure else None,
            )
        return _outcome(
            dispatch.selection,
            status="stale",
            worker_dispatched=True,
            error=rendered,
        )

    def _resume_pending(
        self,
        db: Session,
        pending: _PendingRecovery,
    ) -> PeriodicTaskOutcome | None:
        selection = pending.dispatch.selection
        if pending.mode == "retry":
            self._finish_pending(selection.plan_id)
            return self._execute_dispatch(db, pending.dispatch)

        try:
            action = self._readback_action(db, selection)
        except BaseException:
            self._unclaim_pending(selection.plan_id)
            raise
        if action is PeriodicRecoveryAction.BLOCKED:
            self._unclaim_pending(selection.plan_id)
            return None
        if action is PeriodicRecoveryAction.RETRY:
            self._finish_pending(selection.plan_id)
            return self._execute_dispatch(db, pending.dispatch)

        self._finish_pending(selection.plan_id)
        self.scheduler.release(selection)
        if action is PeriodicRecoveryAction.COMMITTED:
            return _outcome(
                selection,
                status=(
                    "failed" if pending.package_failure else "settled_after_recovery"
                ),
                worker_dispatched=False,
                error=pending.failure if pending.package_failure else None,
            )
        return _outcome(
            selection,
            status="stale",
            worker_dispatched=False,
            error=pending.failure,
        )

    def _readback_action(
        self,
        db: Session,
        selection: PeriodicSelection,
    ) -> PeriodicRecoveryAction:
        try:
            current = self.scheduler.readback(db, selection)
        except Exception:
            readback = None
        else:
            readback = PeriodicPlanReadback(current)
        return classify_periodic_readback(selection, readback)

    def _claim_pending(self) -> _PendingRecovery | None:
        with self._lock:
            for plan_id in sorted(self._pending):
                if plan_id in self._claimed_pending:
                    continue
                self._claimed_pending.add(plan_id)
                return self._pending[plan_id]
        return None

    def _store_pending(self, pending: _PendingRecovery) -> None:
        plan_id = pending.dispatch.selection.plan_id
        with self._lock:
            current = self._pending.get(plan_id)
            if current is not None and current.dispatch != pending.dispatch:
                raise RuntimeError(
                    "periodic recovery collided with another reservation"
                )
            self._pending[plan_id] = pending
            self._claimed_pending.discard(plan_id)

    def _unclaim_pending(self, plan_id: int) -> None:
        with self._lock:
            self._claimed_pending.discard(plan_id)

    def _finish_pending(self, plan_id: int) -> None:
        with self._lock:
            self._pending.pop(plan_id, None)
            self._claimed_pending.discard(plan_id)


def _outcome(
    selection: PeriodicSelection,
    *,
    status: PeriodicTaskStatus,
    worker_dispatched: bool,
    error: str | None = None,
) -> PeriodicTaskOutcome:
    return PeriodicTaskOutcome(
        plan_id=selection.plan_id,
        site_ai_package_id=selection.site_ai_package_id,
        apex_domain_id=selection.apex_domain_id,
        task_name=selection.task_name,
        status=status,
        worker_dispatched=worker_dispatched,
        error=error,
    )


def _bounded_error(failure: BaseException) -> str:
    return f"{type(failure).__name__}: {failure}"[:500]


def _is_package_failure(failure: BaseException) -> bool:
    if not isinstance(failure, RemoteOperationFailure):
        return False
    return failure.error_kind not in {
        "FailureSettlementError",
        "OperationSelectionConflict",
        "PeriodicCommitOutcomeUnknown",
        "RollbackOutcomeUnknown",
        "TransactionOutcomeUnknown",
    }


__all__ = [
    "PeriodicTaskOutcome",
    "PeriodicTaskRunner",
    "PeriodicTaskStatus",
]
