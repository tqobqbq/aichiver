"""PostgreSQL adapter for the pure-ID trusted package frontier.

The coordinator owns only selection, disposable-worker dispatch, recovery
readback, and the lossable completion prefix. Package routing and all package
effects happen in the worker's root transaction.
"""

from __future__ import annotations

from dataclasses import dataclass
import time
from threading import RLock
from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from site_package_sdk import ProcessUrlResult
from aichiver.application.execution.coordination.leadership import CoordinatorLeadership
from aichiver.db.enums import ApexDomainStatus
from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    SiteAiPackage,
    SweepState,
)
from aichiver.site_ai.extensions.frontier import (
    FrontierCandidate,
    FrontierCoordinatorState,
    FrontierSelection,
    ProcessingReadback,
    ProcessingRecoveryAction,
    RolloverRecoveryAction,
    SweepRollover,
    SweepStateReadback,
    build_sweep_rollover,
    classify_processing_readback,
    classify_rollover_readback,
)
from aichiver.site_ai.runtime.protocol.codec import (
    decode_operation_result,
    encode_operation_envelope,
)
from aichiver.site_ai.runtime.protocol.contracts import OperationKind
from aichiver.site_ai.runtime.protocol.operations import (
    OperationEnvelope,
    ProcessUrlOperation,
)
from aichiver.site_ai.runtime.ports import (
    OperationExecutor,
    ProcessUrlRolloverFence,
    RemoteOperationFailure,
)
from aichiver.time import decode_project_second, encode_project_second


class FrontierCoordinationBlocked(RuntimeError):
    """The coordinator retained its live state but cannot dispatch safely."""


@dataclass(frozen=True, slots=True)
class _PendingRecovery:
    selection: FrontierSelection
    failure: str
    package_failure: bool


class FrontierRunner:
    """Select and execute URL operations through disposable trusted workers."""

    def __init__(
        self,
        *,
        operation_executor: OperationExecutor,
        rollover_fence: ProcessUrlRolloverFence,
        leadership: CoordinatorLeadership | None = None,
        batch_size: int = 100,
        flush_every: int = 1_024,
        flush_interval_seconds: float = 30.0,
        min_sweep_interval_seconds: float = 0.0,
    ) -> None:
        if isinstance(batch_size, bool) or not isinstance(batch_size, int):
            raise TypeError("batch_size must be an integer")
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        if isinstance(flush_every, bool) or not isinstance(flush_every, int):
            raise TypeError("flush_every must be an integer")
        if flush_every < 1:
            raise ValueError("flush_every must be positive")
        if flush_interval_seconds <= 0:
            raise ValueError("flush_interval_seconds must be positive")
        if min_sweep_interval_seconds < 0:
            raise ValueError("min_sweep_interval_seconds must be non-negative")
        if not callable(getattr(operation_executor, "execute", None)):
            raise TypeError("operation_executor must define execute(envelope)")
        if not callable(rollover_fence):
            raise TypeError("rollover_fence must be callable")
        self.operation_executor = operation_executor
        self.rollover_fence = rollover_fence
        if leadership is not None and not isinstance(leadership, CoordinatorLeadership):
            raise TypeError("leadership must implement CoordinatorLeadership")
        self.leadership = leadership
        self.batch_size = batch_size
        self.flush_every = flush_every
        self.flush_interval_seconds = float(flush_interval_seconds)
        self.min_sweep_interval_seconds = float(min_sweep_interval_seconds)
        self._lock = RLock()
        self._state: FrontierCoordinatorState | None = None
        self._pending: dict[int, _PendingRecovery] = {}
        self._pending_rollover: SweepRollover | None = None
        self._coordination_error: str | None = None
        self._settled_since_flush = 0
        self._last_flush_monotonic = time.monotonic()
        self._sweep_started_monotonic = self._last_flush_monotonic

    @property
    def pending_recovery_count(self) -> int:
        with self._lock:
            return len(self._pending)

    def runtime_frontier_queue_status(self) -> dict[str, object]:
        with self._lock:
            state = self._state
            return {
                "profile": "trusted-frontier-status-v1",
                "source": "process_local_memory",
                "loaded": state is not None,
                "sweep_started_at": (None if state is None else state.sweep_started_at),
                "fixed_tail": None if state is None else state.fixed_tail,
                "scan_cursor": None if state is None else state.scan_cursor,
                "safe_cursor": None if state is None else state.safe_cursor,
                "durable_cursor": None if state is None else state.durable_cursor,
                "queue_size": 0 if state is None else len(state.queue_ids),
                "in_flight_count": 0 if state is None else len(state.in_flight_ids),
                "pending_recovery_count": len(self._pending),
                "rollover_tail_pending": self._pending_rollover is not None,
                "coordination_blocked": self._coordination_error is not None,
                "settled_since_flush": self._settled_since_flush,
                "batch_size": self.batch_size,
                "flush_every": self.flush_every,
                "flush_interval_seconds": self.flush_interval_seconds,
                "min_sweep_interval_seconds": self.min_sweep_interval_seconds,
            }

    def reserve_next(
        self,
        db: Session,
        *,
        now_monotonic: float | None = None,
    ) -> FrontierSelection | None:
        """Reserve the next ID-ordered selection without executing package code."""

        _session(db)
        now = time.monotonic() if now_monotonic is None else float(now_monotonic)
        if now < 0:
            raise ValueError("now_monotonic must be non-negative")
        with self._lock:
            self._require_coordination_healthy()
            self._assert_leader()
            state = self._ensure_state(db, now_monotonic=now)
            if self._pending_rollover is not None:
                self._finish_committed_rollover(
                    db,
                    state,
                    now_monotonic=now,
                )
                return None
            selection = state.dispatch_next()
            if selection is not None:
                return selection
            self._scan(db, state, now_monotonic=now)
            selection = state.dispatch_next()
            if selection is not None:
                return selection
            if (
                state.scan_cursor == state.fixed_tail
                and not state.queue_ids
                and not state.in_flight_ids
            ):
                self._flush_locked(db, force=True)
            if not state.can_rollover:
                return None
            if now - self._sweep_started_monotonic < self.min_sweep_interval_seconds:
                return None
            self._rollover(db, state, now_monotonic=now)
            return None

    def execute(
        self,
        db: Session,
        selection: FrontierSelection,
    ) -> dict[str, object]:
        """Execute one exact selection and classify its durable outcome."""

        _session(db)
        if not isinstance(selection, FrontierSelection):
            raise TypeError("selection must be FrontierSelection")
        self._assert_leader()
        operation = ProcessUrlOperation(selection)
        envelope = encode_operation_envelope(
            OperationEnvelope(operation, trace_id=uuid4().hex)
        )
        try:
            raw_result = self.operation_executor.execute(envelope)
            result = decode_operation_result(
                raw_result,
                expected_operation=OperationKind.PROCESS_URL,
            )
            if type(result) is not ProcessUrlResult:
                raise TypeError("process worker returned the wrong result type")
        except Exception as failure:
            return self._recover_failure(db, selection, failure)
        except BaseException as failure:
            self._remember_pending(selection, failure, package_failure=False)
            raise

        with self._lock:
            state = self._require_state_selection(selection)
            if result.outcome == "deferred":
                state.defer(
                    selection,
                    retry_after_seconds=int(result.retry_after_seconds),
                    now_monotonic=time.monotonic(),
                )
                status = "deferred"
            else:
                state.settle(selection)
                status = result.outcome
            self._settled_since_flush += 1
            self._flush_locked(db)
        payload: dict[str, object] = {
            "profile": "trusted-frontier-result-v1",
            "url_id": selection.url_id,
            "status": status,
        }
        if result.reason_code is not None:
            payload["reason_code"] = result.reason_code
        if result.retry_after_seconds is not None:
            payload["retry_after_seconds"] = result.retry_after_seconds
        return payload

    def run_next(self, db: Session) -> dict[str, object] | None:
        """Recover one uncertain dispatch, otherwise execute the next URL."""

        recovered = self.recover_pending(db)
        if recovered is not None and recovered["status"] != "recovery_blocked":
            return recovered
        selection = self.reserve_next(db)
        if selection is None:
            return recovered
        return self.execute(db, selection)

    def recover_pending(self, db: Session) -> dict[str, object] | None:
        _session(db)
        with self._lock:
            self._assert_leader()
            pending = next(iter(sorted(self._pending.values(), key=_pending_url)), None)
        if pending is None:
            return None
        return self._apply_recovery(
            db,
            pending.selection,
            failure=pending.failure,
            package_failure=pending.package_failure,
            worker_dispatched=False,
        )

    def readback(
        self,
        db: Session,
        selection: FrontierSelection,
    ) -> ProcessingReadback:
        _session(db)
        if not isinstance(selection, FrontierSelection):
            raise TypeError("selection must be FrontierSelection")
        db.rollback()
        row = db.execute(
            select(
                GetUrlState.last_processing_attempted_at,
                GetUrlState.suppression_reason,
                ApexDomain.status,
                ApexDomain.site_ai_package_waiting,
                SiteAiPackage.is_active,
            )
            .select_from(GetUrl)
            .join(GetUrlState, GetUrlState.url_id == GetUrl.id)
            .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .join(SiteAiPackage, SiteAiPackage.id == ApexDomain.site_ai_package_id)
            .where(GetUrl.id == selection.url_id)
        ).one_or_none()
        if row is None:
            return ProcessingReadback(None, None, hard_eligible=False)
        return ProcessingReadback(
            _project_second_or_none(row.last_processing_attempted_at),
            row.suppression_reason,
            hard_eligible=(
                row.status == ApexDomainStatus.ACTIVE
                and row.site_ai_package_waiting is False
                and row.is_active is True
            ),
        )

    def flush(self, db: Session) -> int:
        _session(db)
        with self._lock:
            self._require_coordination_healthy()
            self._assert_leader()
            if self._state is None:
                return 0
            return self._flush_locked(db, force=True)

    def _recover_failure(
        self,
        db: Session,
        selection: FrontierSelection,
        failure: Exception,
    ) -> dict[str, object]:
        return self._apply_recovery(
            db,
            selection,
            failure=_bounded_failure(failure),
            package_failure=_is_package_failure(failure),
            worker_dispatched=True,
        )

    def _apply_recovery(
        self,
        db: Session,
        selection: FrontierSelection,
        *,
        failure: str,
        package_failure: bool,
        worker_dispatched: bool,
    ) -> dict[str, object]:
        self._assert_leader()
        try:
            readback: ProcessingReadback | None = self.readback(db, selection)
        except Exception:
            readback = None
        decision = classify_processing_readback(selection, readback)
        action = decision.action
        with self._lock:
            state = self._require_state_selection(selection)
            if action in {
                ProcessingRecoveryAction.SETTLED,
                ProcessingRecoveryAction.EXCLUDED,
            }:
                state.settle(selection)
                self._pending.pop(selection.url_id, None)
                self._settled_since_flush += 1
                self._flush_locked(db)
                status = (
                    "failed"
                    if package_failure and action is ProcessingRecoveryAction.SETTLED
                    else (
                        "settled_after_recovery"
                        if action is ProcessingRecoveryAction.SETTLED
                        else "excluded_after_recovery"
                    )
                )
            elif action in {
                ProcessingRecoveryAction.RETRY_SAME_BASELINE,
                ProcessingRecoveryAction.RETRY_REFRESHED_BASELINE,
            }:
                state.requeue(selection, refreshed=decision.selection)
                self._pending.pop(selection.url_id, None)
                status = "retry_pending"
            else:
                self._pending[selection.url_id] = _PendingRecovery(
                    selection,
                    failure,
                    package_failure,
                )
                status = "recovery_blocked"
        return {
            "profile": "trusted-frontier-result-v1",
            "url_id": selection.url_id,
            "status": status,
            "worker_dispatched": worker_dispatched,
            "error": failure,
        }

    def _remember_pending(
        self,
        selection: FrontierSelection,
        failure: BaseException,
        *,
        package_failure: bool,
    ) -> None:
        with self._lock:
            self._require_state_selection(selection)
            self._pending[selection.url_id] = _PendingRecovery(
                selection,
                _bounded_failure(failure),
                package_failure,
            )

    def _ensure_state(
        self,
        db: Session,
        *,
        now_monotonic: float,
    ) -> FrontierCoordinatorState:
        current = self._state
        if current is not None:
            return current
        db.rollback()
        row = db.get(SweepState, 1, populate_existing=True)
        if row is None or row.sweep_started_at is None:
            started_at = _database_project_second(db)
            if row is None:
                row = SweepState(id=1, cursor=0)
                db.add(row)
            row.cursor = 0
            row.sweep_started_at = decode_project_second(started_at)
            db.commit()
            cursor = 0
        else:
            cursor = _cursor(row.cursor)
            started_at = encode_project_second(row.sweep_started_at)
            db.rollback()
        maximum = db.scalar(select(func.max(GetUrl.id)))
        fixed_tail = max(cursor, 0 if maximum is None else int(maximum))
        db.rollback()
        current = FrontierCoordinatorState(
            durable_cursor=cursor,
            sweep_started_at=started_at,
            fixed_tail=fixed_tail,
        )
        self._state = current
        self._sweep_started_monotonic = now_monotonic
        self._last_flush_monotonic = now_monotonic
        return current

    def _scan(
        self,
        db: Session,
        state: FrontierCoordinatorState,
        *,
        now_monotonic: float,
    ) -> None:
        if state.scan_cursor >= state.fixed_tail:
            return
        rows = db.execute(
            select(
                GetUrl.id,
                GetUrlState.last_processing_attempted_at,
                GetUrlState.suppression_reason,
            )
            .join(GetUrlState, GetUrlState.url_id == GetUrl.id)
            .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .join(SiteAiPackage, SiteAiPackage.id == ApexDomain.site_ai_package_id)
            .where(
                GetUrl.id > state.scan_cursor,
                GetUrl.id <= state.fixed_tail,
                GetUrlState.suppression_reason.is_(None),
                ApexDomain.status == ApexDomainStatus.ACTIVE,
                ApexDomain.site_ai_package_waiting.is_(False),
                SiteAiPackage.is_active.is_(True),
                (GetUrlState.last_processing_attempted_at.is_(None))
                | (
                    GetUrlState.last_processing_attempted_at
                    < decode_project_second(state.sweep_started_at)
                ),
            )
            .order_by(GetUrl.id.asc())
            .limit(self.batch_size)
        ).all()
        candidates = tuple(
            FrontierCandidate(
                url_id=int(row.id),
                last_processing_attempted_at=_project_second_or_none(
                    row.last_processing_attempted_at
                ),
                suppression_reason=row.suppression_reason,
            )
            for row in rows
        )
        scanned_through = (
            int(rows[-1].id) if len(rows) == self.batch_size else state.fixed_tail
        )
        state.observe_scan(
            candidates,
            scanned_through=scanned_through,
            now_monotonic=now_monotonic,
        )
        db.rollback()

    def _flush_locked(self, db: Session, *, force: bool = False) -> int:
        self._require_coordination_healthy()
        state = self._state
        if state is None or state.safe_cursor <= state.durable_cursor:
            return 0
        now = time.monotonic()
        if not force and (
            self._settled_since_flush < self.flush_every
            and now - self._last_flush_monotonic < self.flush_interval_seconds
        ):
            return 0
        self._assert_leader()
        db.rollback()
        target = state.safe_cursor
        expected_cursor = state.durable_cursor
        result = db.execute(
            text(
                "UPDATE sweep_state SET cursor = :target"
                " WHERE id = 1"
                " AND cursor = :expected_cursor"
                " AND sweep_started_at = :sweep_started_at"
            ),
            {
                "target": target,
                "expected_cursor": expected_cursor,
                "sweep_started_at": state.sweep_started_at,
            },
        )
        if result.rowcount != 1:
            db.rollback()
            readback = _sweep_readback(db)
            if _cursor_commit_visible(
                readback,
                sweep_started_at=state.sweep_started_at,
                cursor=target,
            ):
                pass
            elif _cursor_commit_visible(
                readback,
                sweep_started_at=state.sweep_started_at,
                cursor=expected_cursor,
            ):
                raise RuntimeError(
                    "frontier cursor update was not applied; retry flush"
                )
            else:
                self._block_coordination("durable cursor changed unexpectedly")
                raise FrontierCoordinationBlocked(
                    "durable frontier cursor changed unexpectedly"
                )
        else:
            try:
                db.commit()
            except BaseException as failure:
                readback = _sweep_readback(db)
                if not _cursor_commit_visible(
                    readback,
                    sweep_started_at=state.sweep_started_at,
                    cursor=target,
                ):
                    if _cursor_commit_visible(
                        readback,
                        sweep_started_at=state.sweep_started_at,
                        cursor=expected_cursor,
                    ):
                        raise RuntimeError(
                            "frontier cursor COMMIT was not applied; retry flush"
                        ) from failure
                    self._block_coordination("cursor COMMIT outcome is indeterminate")
                    raise FrontierCoordinationBlocked(
                        "frontier cursor COMMIT outcome is indeterminate"
                    ) from failure
        state.acknowledge_cursor_persisted(
            target,
            sweep_started_at=state.sweep_started_at,
        )
        completed = self._settled_since_flush
        self._settled_since_flush = 0
        self._last_flush_monotonic = now
        return completed

    def _rollover(
        self,
        db: Session,
        state: FrontierCoordinatorState,
        *,
        now_monotonic: float,
    ) -> None:
        self._assert_leader()
        db.rollback()
        self.rollover_fence(db)
        self._assert_leader()
        rollover = build_sweep_rollover(
            expected_cursor=state.durable_cursor,
            expected_sweep_started_at=state.sweep_started_at,
            database_now=_database_project_second(db),
        )
        result = db.execute(
            text(
                "UPDATE sweep_state SET"
                " cursor = :new_cursor,"
                " sweep_started_at = :new_sweep_started_at"
                " WHERE id = 1"
                " AND cursor = :expected_cursor"
                " AND sweep_started_at = :expected_sweep_started_at"
            ),
            {
                "new_cursor": rollover.new_cursor,
                "new_sweep_started_at": rollover.new_sweep_started_at,
                "expected_cursor": rollover.expected_cursor,
                "expected_sweep_started_at": rollover.expected_sweep_started_at,
            },
        )
        if result.rowcount != 1:
            db.rollback()
            readback = _sweep_readback(db)
            action = classify_rollover_readback(rollover, readback)
            if action is not RolloverRecoveryAction.COMMITTED:
                if action in {
                    RolloverRecoveryAction.CONFLICT,
                    RolloverRecoveryAction.BLOCKED,
                }:
                    self._block_coordination(f"rollover readback is {action.value}")
                    raise FrontierCoordinationBlocked(
                        f"frontier rollover outcome: {action.value}"
                    )
                raise RuntimeError(f"frontier rollover outcome: {action.value}")
        else:
            try:
                db.commit()
            except BaseException as failure:
                readback = _sweep_readback(db)
                action = classify_rollover_readback(rollover, readback)
                if action is not RolloverRecoveryAction.COMMITTED:
                    if action in {
                        RolloverRecoveryAction.CONFLICT,
                        RolloverRecoveryAction.BLOCKED,
                    }:
                        self._block_coordination(
                            f"rollover COMMIT readback is {action.value}"
                        )
                        raise FrontierCoordinationBlocked(
                            f"frontier rollover COMMIT outcome: {action.value}"
                        ) from failure
                    raise RuntimeError(
                        f"frontier rollover COMMIT outcome: {action.value}"
                    ) from failure
        self._pending_rollover = rollover
        self._finish_committed_rollover(
            db,
            state,
            now_monotonic=now_monotonic,
        )

    def _finish_committed_rollover(
        self,
        db: Session,
        state: FrontierCoordinatorState,
        *,
        now_monotonic: float,
    ) -> None:
        rollover = self._pending_rollover
        if rollover is None:
            raise RuntimeError("frontier has no committed rollover to finish")
        if (
            state.durable_cursor != rollover.expected_cursor
            or state.sweep_started_at != rollover.expected_sweep_started_at
        ):
            self._block_coordination("committed rollover does not match live state")
            raise FrontierCoordinationBlocked(
                "committed frontier rollover does not match live state"
            )
        try:
            maximum = db.scalar(select(func.max(GetUrl.id)))
            next_tail = 0 if maximum is None else int(maximum)
            db.rollback()
        except BaseException as failure:
            try:
                db.rollback()
            except BaseException as rollback_failure:
                failure.add_note(
                    f"fixed-tail read rollback also failed: {rollback_failure}"
                )
            raise
        state.start_next_sweep(
            sweep_started_at=rollover.new_sweep_started_at,
            fixed_tail=next_tail,
        )
        self._pending_rollover = None
        self._sweep_started_monotonic = now_monotonic
        self._last_flush_monotonic = now_monotonic

    def _require_state_selection(
        self,
        selection: FrontierSelection,
    ) -> FrontierCoordinatorState:
        state = self._state
        if state is None or selection.url_id not in state.in_flight_ids:
            raise RuntimeError("selection is stale or foreign to this coordinator")
        return state

    def _assert_leader(self) -> None:
        if self.leadership is not None:
            self.leadership.assert_held()

    def _block_coordination(self, reason: str) -> None:
        if self._coordination_error is None:
            self._coordination_error = reason

    def _require_coordination_healthy(self) -> None:
        if self._coordination_error is not None:
            raise FrontierCoordinationBlocked(
                "frontier coordination is blocked; restart after durable readback"
            )


def _database_project_second(db: Session) -> int:
    value = db.scalar(text("SELECT public.aichiver_project_second(clock_timestamp())"))
    if isinstance(value, bool) or not isinstance(value, int):
        raise RuntimeError("database project-second clock returned an invalid value")
    return value


def _sweep_readback(db: Session) -> SweepStateReadback | None:
    try:
        db.rollback()
        row = db.execute(
            select(SweepState.cursor, SweepState.sweep_started_at).where(
                SweepState.id == 1
            )
        ).one_or_none()
    except Exception:
        return None
    if row is None or row.sweep_started_at is None:
        return None
    return SweepStateReadback(
        cursor=_cursor(row.cursor),
        sweep_started_at=encode_project_second(row.sweep_started_at),
    )


def _cursor_commit_visible(
    readback: SweepStateReadback | None,
    *,
    sweep_started_at: int,
    cursor: int,
) -> bool:
    return (
        readback is not None
        and readback.sweep_started_at == sweep_started_at
        and readback.cursor == cursor
    )


def _project_second_or_none(value: object) -> int | None:
    return None if value is None else encode_project_second(value)  # type: ignore[arg-type]


def _cursor(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RuntimeError("durable frontier cursor is invalid")
    return value


def _session(value: object) -> Session:
    if not isinstance(value, Session):
        raise TypeError("frontier requires a SQLAlchemy Session")
    return value


def _bounded_failure(failure: BaseException) -> str:
    return f"{type(failure).__name__}: {failure}"[:500]


def _is_package_failure(failure: BaseException) -> bool:
    if not isinstance(failure, RemoteOperationFailure):
        return False
    return failure.error_kind not in {
        "FailureSettlementError",
        "OperationSelectionConflict",
        "ProcessUrlCommitOutcomeUnknown",
        "RollbackOutcomeUnknown",
        "TransactionOutcomeUnknown",
        "ProcessUrlSweepExpired",
    }


def _pending_url(pending: _PendingRecovery) -> int:
    return pending.selection.url_id


__all__ = [
    "FrontierCoordinationBlocked",
    "FrontierRunner",
]
