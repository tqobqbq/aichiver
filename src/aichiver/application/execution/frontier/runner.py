"""PostgreSQL adapter for the ascending-ID trusted package frontier.

The coordinator owns only selection, disposable-worker dispatch, recovery
readback, and the lossable completion prefix. Package routing and all package
effects happen in the worker's root transaction.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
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
    URGENCY_MAX,
    FrontierCandidate,
    FrontierCoordinatorState,
    FrontierSweepPolicy,
    FrontierSelection,
    FrontierUrgencyFacts,
    ProcessingReadback,
    ProcessingRecoveryAction,
    RolloverRecoveryAction,
    SweepRollover,
    SweepStateReadback,
    build_sweep_rollover,
    classify_processing_readback,
    classify_rollover_readback,
    pure_id_frontier_policy,
)
from aichiver.site_ai.extensions.fast_feedback import (
    FastFeedbackDispatch,
    FastFeedbackReleaseReason,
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
    FastFeedbackCoordinator,
    OperationExecutor,
    ProcessResultEnvelope,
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


@dataclass(frozen=True, slots=True)
class _FastSelection:
    dispatch: FastFeedbackDispatch
    selection: FrontierSelection


class _FastReleaseFinalization(str, Enum):
    CANCEL = "cancel"
    SETTLE = "settle"
    DEFER = "defer"


@dataclass(frozen=True, slots=True)
class _PendingFastRelease:
    selection: FrontierSelection
    reason: FastFeedbackReleaseReason
    finalization: _FastReleaseFinalization
    status: str
    failure: str
    worker_dispatched: bool
    retry_after_seconds: int | None = None


@dataclass(frozen=True, slots=True)
class _PendingFastTicketRelease:
    dispatch: FastFeedbackDispatch
    reason: FastFeedbackReleaseReason
    failure: str


class _FastReleaseIndeterminate(RuntimeError):
    """A coordinator release raised before ownership could be confirmed."""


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
        sweep_policy: FrontierSweepPolicy | None = None,
        fast_feedback: FastFeedbackCoordinator | None = None,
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
        self.sweep_policy = (
            sweep_policy
            if type(sweep_policy) is FrontierSweepPolicy
            else pure_id_frontier_policy()
        )
        self.fast_feedback = _fast_feedback_coordinator(fast_feedback)
        self._lock = RLock()
        self._state: FrontierCoordinatorState | None = None
        self._pending: dict[int, _PendingRecovery] = {}
        self._pending_rollover: SweepRollover | None = None
        self._fast_selections: dict[int, _FastSelection] = {}
        self._fast_retries: deque[FrontierSelection] = deque()
        self._pending_fast_releases: dict[int, _PendingFastRelease] = {}
        self._provisional_fast_dispatches: dict[int, FastFeedbackDispatch] = {}
        self._pending_fast_ticket_releases: dict[
            int,
            _PendingFastTicketRelease,
        ] = {}
        self._coordination_error: str | None = None
        self._closed = False
        self._fast_push_counts: dict[str, int] = {}
        self._fast_reserve_failures = 0
        self._fast_release_failures = 0
        self._settled_since_flush = 0
        self._last_flush_monotonic = time.monotonic()
        self._sweep_started_monotonic = self._last_flush_monotonic

    @property
    def pending_recovery_count(self) -> int:
        with self._lock:
            return (
                len(self._pending)
                + len(self._pending_fast_releases)
                + len(self._pending_fast_ticket_releases)
            )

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
                "threshold_round": None if state is None else state.threshold_round,
                "urgency_policy_version": (
                    None if state is None else state.urgency_policy_version
                ),
                "recovered_round": (
                    False if state is None else state.round_stats.recovered_round
                ),
                "ordinary_considered_count": (
                    0 if state is None else state.round_stats.considered_count
                ),
                "ordinary_selected_count": (
                    0 if state is None else state.round_stats.selected_count
                ),
                "queue_size": 0 if state is None else len(state.queue_ids),
                "in_flight_count": 0 if state is None else len(state.in_flight_ids),
                "fast_in_flight_count": (
                    len(self._fast_selections)
                    + len(self._provisional_fast_dispatches)
                ),
                "fast_provisional_count": len(self._provisional_fast_dispatches),
                "fast_retry_count": len(self._fast_retries),
                "fast_live_count": self._fast_live_count(),
                "fast_push_counts": dict(self._fast_push_counts),
                "fast_reserve_failures": self._fast_reserve_failures,
                "fast_release_failures": self._fast_release_failures,
                "pending_recovery_count": (
                    len(self._pending)
                    + len(self._pending_fast_releases)
                    + len(self._pending_fast_ticket_releases)
                ),
                "pending_fast_release_count": (
                    len(self._pending_fast_releases)
                    + len(self._pending_fast_ticket_releases)
                ),
                "pending_fast_ticket_release_count": len(
                    self._pending_fast_ticket_releases
                ),
                "rollover_finish_pending": self._pending_rollover is not None,
                "coordination_blocked": (
                    self._coordination_error is not None
                    or bool(self._pending_fast_releases)
                    or bool(self._pending_fast_ticket_releases)
                ),
                "settled_since_flush": self._settled_since_flush,
                "batch_size": self.batch_size,
                "flush_every": self.flush_every,
                "flush_interval_seconds": self.flush_interval_seconds,
                "min_sweep_interval_seconds": self.min_sweep_interval_seconds,
                "closed": self._closed,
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
            self._require_open()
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
            fast_selection = self._reserve_fast(
                db,
                state,
                now_monotonic=now,
            )
            if fast_selection is not None:
                return fast_selection
            selection = state.dispatch_next()
            if selection is not None:
                self._note_ordinary_dispatch()
                return selection
            self._scan(db, state, now_monotonic=now)
            fast_selection = self._reserve_fast(
                db,
                state,
                now_monotonic=now,
            )
            if fast_selection is not None:
                return fast_selection
            selection = state.dispatch_next()
            if selection is not None:
                self._note_ordinary_dispatch()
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
        with self._lock:
            self._require_open()
            self._require_coordination_healthy()
            is_fast = self._is_fast_selection(selection)
            self._require_state_selection(selection)
        try:
            self._assert_leader()
        except BaseException:
            if is_fast:
                with self._lock:
                    self._release_fast_selection(
                        selection,
                        FastFeedbackReleaseReason.ROUTE_CANCELLED,
                    )
            raise
        operation = ProcessUrlOperation(selection)
        envelope = encode_operation_envelope(
            OperationEnvelope(operation, trace_id=uuid4().hex)
        )
        try:
            raw_result = self.operation_executor.execute(envelope)
            (
                public_result,
                known_commit,
                page_observation,
                discoveries,
                summaries,
                summaries_complete,
            ) = _process_result_parts(raw_result)
            result = decode_operation_result(
                public_result,
                expected_operation=OperationKind.PROCESS_URL,
            )
            if type(result) is not ProcessUrlResult:
                raise TypeError("process worker returned the wrong result type")
            if known_commit != (result.outcome != "deferred"):
                raise RuntimeError(
                    "known COMMIT must exactly match a terminal process result"
                )
        except Exception as failure:
            return self._recover_failure(db, selection, failure)
        except BaseException as failure:
            self._remember_pending(selection, failure, package_failure=False)
            raise

        with self._lock:
            try:
                self._settle_learning_result(
                    selection,
                    result,
                    known_commit=known_commit,
                    page_observation=page_observation,
                    discoveries=discoveries,
                    summaries=summaries,
                    summaries_complete=summaries_complete,
                )
            except _FastReleaseIndeterminate as failure:
                self._park_fast_release(
                    selection,
                    reason=FastFeedbackReleaseReason.LEARNING_FAILURE,
                    finalization=(
                        _FastReleaseFinalization.DEFER
                        if result.outcome == "deferred"
                        else _FastReleaseFinalization.SETTLE
                    ),
                    status=result.outcome,
                    failure=failure,
                    worker_dispatched=True,
                    retry_after_seconds=result.retry_after_seconds,
                )
                return _recovery_payload(
                    selection,
                    status="recovery_blocked",
                    worker_dispatched=True,
                    failure=_bounded_failure(failure),
                )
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
            if is_fast:
                self._forget_fast_selection(selection)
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
            pending_release = next(
                iter(
                    sorted(
                        self._pending_fast_releases.values(),
                        key=lambda row: row.selection.url_id,
                    )
                ),
                None,
            )
            pending_ticket_release = next(
                iter(
                    sorted(
                        self._pending_fast_ticket_releases.values(),
                        key=lambda row: row.dispatch.url_id,
                    )
                ),
                None,
            )
            pending = next(iter(sorted(self._pending.values(), key=_pending_url)), None)
        if pending_ticket_release is not None:
            return self._recover_fast_ticket_release(pending_ticket_release)
        if pending_release is not None:
            return self._recover_fast_release(db, pending_release)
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
        return self._read_processing_readback(db, selection.url_id)

    def _read_processing_readback(
        self,
        db: Session,
        url_id: int,
    ) -> ProcessingReadback:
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
            .where(GetUrl.id == url_id)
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

    def close(self) -> None:
        """Release every lossable fast owner and reject further dispatch."""

        with self._lock:
            if self._closed:
                return
            self._block_coordination("frontier shutdown is in progress")
            coordinator = self.fast_feedback
            if coordinator is not None:
                try:
                    coordinator.clear_fast(
                        FastFeedbackReleaseReason.SHUTDOWN,
                        reopen=False,
                    )
                except Exception as failure:
                    self._fast_release_failures += 1
                    raise FrontierCoordinationBlocked(
                        "fast-feedback shutdown release is indeterminate"
                    ) from failure
            state = self._state
            if state is not None:
                for entry in tuple(self._fast_selections.values()):
                    try:
                        state.cancel_external(entry.selection)
                    except RuntimeError:
                        pass
            fast_ids = set(self._fast_selections)
            self._fast_selections.clear()
            self._fast_retries.clear()
            self._pending_fast_releases.clear()
            self._provisional_fast_dispatches.clear()
            self._pending_fast_ticket_releases.clear()
            for url_id in fast_ids:
                self._pending.pop(url_id, None)
            self._closed = True

    def _reserve_fast(
        self,
        db: Session,
        state: FrontierCoordinatorState,
        *,
        now_monotonic: float,
    ) -> FrontierSelection | None:
        ordinary_backlog = bool(state.queue_ids) or (
            state.scan_cursor < state.fixed_tail
        )
        while self._fast_retries:
            retry = self._fast_retries[0]
            entry = self._fast_selections.get(retry.url_id)
            if entry is None or entry.selection != retry:
                self._fast_retries.popleft()
                continue
            coordinator = self.fast_feedback
            if coordinator is None:  # pragma: no cover - ownership invariant.
                raise RuntimeError("fast-feedback retry lost its coordinator")
            try:
                permitted = coordinator.permit_fast_retry(
                    retry.url_id,
                    ordinary_backlog=ordinary_backlog,
                )
            except Exception:
                self._fast_reserve_failures += 1
                return None
            if not permitted:
                return None
            self._fast_retries.popleft()
            return retry

        coordinator = self.fast_feedback
        if coordinator is None:
            return None
        while True:
            try:
                dispatch = coordinator.reserve_fast(
                    ordinary_backlog=ordinary_backlog,
                    occupied_url_ids=self._occupied_url_ids(state),
                )
            except Exception:
                self._fast_reserve_failures += 1
                return None
            if dispatch is None:
                return None
            self._retain_provisional_fast_dispatch(dispatch)
            try:
                candidate = self._fast_candidate(db, state, dispatch)
            except Exception:
                self._release_provisional_fast_dispatch(
                    dispatch,
                    FastFeedbackReleaseReason.FAILURE,
                )
                return None
            except BaseException:
                self._release_provisional_fast_dispatch(
                    dispatch,
                    FastFeedbackReleaseReason.FAILURE,
                )
                raise
            if candidate is None:
                self._release_provisional_fast_dispatch(
                    dispatch,
                    FastFeedbackReleaseReason.EXCLUDED,
                )
                continue
            try:
                selection = state.dispatch_external(
                    candidate,
                    now_monotonic=now_monotonic,
                )
            except (RuntimeError, ValueError):
                self._release_provisional_fast_dispatch(
                    dispatch,
                    FastFeedbackReleaseReason.ROUTE_CANCELLED,
                )
                continue
            except BaseException:
                self._release_provisional_fast_dispatch(
                    dispatch,
                    FastFeedbackReleaseReason.ROUTE_CANCELLED,
                )
                raise
            if selection is None:
                self._release_provisional_fast_dispatch(
                    dispatch,
                    FastFeedbackReleaseReason.EXCLUDED,
                )
                continue
            self._fast_selections[selection.url_id] = _FastSelection(
                dispatch,
                selection,
            )
            self._forget_provisional_fast_dispatch(dispatch)
            return selection

    def _fast_candidate(
        self,
        db: Session,
        state: FrontierCoordinatorState,
        dispatch: FastFeedbackDispatch,
    ) -> FrontierCandidate | None:
        readback = self._read_processing_readback(db, dispatch.url_id)
        if (
            not readback.hard_eligible
            or readback.suppression_reason is not None
            or (
                readback.last_processing_attempted_at is not None
                and readback.last_processing_attempted_at
                >= state.sweep_started_at
            )
        ):
            return None
        return FrontierCandidate(
            url_id=dispatch.url_id,
            last_processing_attempted_at=(
                readback.last_processing_attempted_at
            ),
            suppression_reason=None,
        )

    def _settle_learning_result(
        self,
        selection: FrontierSelection,
        result: ProcessUrlResult,
        *,
        known_commit: bool,
        page_observation: object | None,
        discoveries: tuple[object, ...],
        summaries: tuple[object, ...],
        summaries_complete: bool,
    ) -> None:
        coordinator = self.fast_feedback
        if coordinator is None:
            return
        try:
            push_results = coordinator.settle_process_result(
                url_id=selection.url_id,
                result=result,
                known_commit=known_commit,
                page_observation=page_observation,  # type: ignore[arg-type]
                discoveries=discoveries,  # type: ignore[arg-type]
                summaries=summaries,  # type: ignore[call-arg]
                summaries_complete=summaries_complete,  # type: ignore[call-arg]
                occupied_url_ids=self._occupied_url_ids(
                    self._require_state_selection(selection)
                ),
            )
            if isinstance(push_results, tuple):
                for outcome in push_results:
                    name = getattr(outcome, "value", None)
                    if isinstance(name, str):
                        self._fast_push_counts[name] = (
                            self._fast_push_counts.get(name, 0) + 1
                        )
        except Exception:
            if self._is_fast_selection(selection):
                self._release_fast_ticket(
                    selection.url_id,
                    FastFeedbackReleaseReason.LEARNING_FAILURE,
                )

    def _note_ordinary_dispatch(self) -> None:
        coordinator = self.fast_feedback
        if coordinator is not None:
            try:
                coordinator.note_ordinary_dispatch()
            except Exception:
                self._fast_reserve_failures += 1

    def _occupied_url_ids(
        self,
        state: FrontierCoordinatorState,
    ) -> frozenset[int]:
        return frozenset(
            (
                *state.queue_ids,
                *state.in_flight_ids,
                *self._pending,
                *self._pending_fast_releases,
                *self._provisional_fast_dispatches,
            )
        )

    def _is_fast_selection(self, selection: FrontierSelection) -> bool:
        entry = self._fast_selections.get(selection.url_id)
        if entry is None:
            return False
        if entry.selection != selection:
            raise RuntimeError("fast-feedback selection is stale or foreign")
        return True

    def _forget_fast_selection(self, selection: FrontierSelection) -> None:
        if not self._is_fast_selection(selection):
            raise RuntimeError("selection is not owned by fast feedback")
        self._fast_selections.pop(selection.url_id)
        self._fast_retries = deque(
            row for row in self._fast_retries if row.url_id != selection.url_id
        )

    def _release_fast_ticket(
        self,
        url_id: int,
        reason: FastFeedbackReleaseReason,
    ) -> bool:
        coordinator = self.fast_feedback
        if coordinator is None:
            return False
        try:
            return coordinator.release_fast(url_id, reason)
        except Exception as failure:
            self._fast_release_failures += 1
            raise _FastReleaseIndeterminate(
                f"fast-feedback release for URL {url_id} is indeterminate"
            ) from failure

    def _retain_provisional_fast_dispatch(
        self,
        dispatch: FastFeedbackDispatch,
    ) -> None:
        if not isinstance(dispatch, FastFeedbackDispatch):
            raise TypeError("fast-feedback coordinator returned an invalid dispatch")
        url_id = dispatch.url_id
        if (
            url_id in self._provisional_fast_dispatches
            or url_id in self._fast_selections
        ):
            raise RuntimeError("fast-feedback coordinator returned a duplicate owner")
        self._provisional_fast_dispatches[url_id] = dispatch

    def _forget_provisional_fast_dispatch(
        self,
        dispatch: FastFeedbackDispatch,
    ) -> None:
        current = self._provisional_fast_dispatches.get(dispatch.url_id)
        if current != dispatch:
            raise RuntimeError("provisional fast-feedback ownership changed")
        self._provisional_fast_dispatches.pop(dispatch.url_id)
        self._pending_fast_ticket_releases.pop(dispatch.url_id, None)

    def _release_provisional_fast_dispatch(
        self,
        dispatch: FastFeedbackDispatch,
        reason: FastFeedbackReleaseReason,
    ) -> None:
        current = self._provisional_fast_dispatches.get(dispatch.url_id)
        if current != dispatch:
            raise RuntimeError("provisional fast-feedback ownership changed")
        try:
            self._release_fast_ticket(dispatch.url_id, reason)
        except _FastReleaseIndeterminate as release_failure:
            self._pending_fast_ticket_releases[dispatch.url_id] = (
                _PendingFastTicketRelease(
                    dispatch=dispatch,
                    reason=reason,
                    failure=_bounded_failure(release_failure),
                )
            )
            raise FrontierCoordinationBlocked(
                "provisional fast-feedback release outcome is indeterminate"
            ) from release_failure
        self._forget_provisional_fast_dispatch(dispatch)

    def _release_fast_selection(
        self,
        selection: FrontierSelection,
        reason: FastFeedbackReleaseReason,
    ) -> None:
        if not self._is_fast_selection(selection):
            return
        try:
            self._release_fast_ticket(selection.url_id, reason)
        except _FastReleaseIndeterminate as failure:
            self._park_fast_release(
                selection,
                reason=reason,
                finalization=_FastReleaseFinalization.CANCEL,
                status="route_cancelled",
                failure=failure,
                worker_dispatched=False,
            )
            raise FrontierCoordinationBlocked(
                "fast-feedback release outcome is indeterminate"
            ) from failure
        state = self._require_state_selection(selection)
        state.cancel_external(selection)
        self._forget_fast_selection(selection)
        self._pending.pop(selection.url_id, None)

    def _fast_live_count(self) -> int:
        coordinator = self.fast_feedback
        if coordinator is None:
            return 0
        try:
            return coordinator.fast_feedback_live_count
        except Exception:
            self._fast_reserve_failures += 1
            return 0

    def _contains_fast_url(self, url_id: int) -> bool:
        coordinator = self.fast_feedback
        if coordinator is None:
            return False
        try:
            return coordinator.contains_fast_url(url_id)
        except Exception:
            self._fast_reserve_failures += 1
            return False

    def _clear_fast_round(self, *, reopen: bool) -> None:
        coordinator = self.fast_feedback
        if coordinator is not None:
            try:
                coordinator.clear_fast(
                    FastFeedbackReleaseReason.ROLLOVER,
                    reopen=reopen,
                )
            except Exception as failure:
                self._fast_release_failures += 1
                self._block_coordination("fast-feedback rollover release failed")
                raise FrontierCoordinationBlocked(
                    "fast-feedback rollover release failed"
                ) from failure
        state = self._state
        fast_ids = set(self._fast_selections)
        if state is not None:
            for entry in tuple(self._fast_selections.values()):
                try:
                    state.cancel_external(entry.selection)
                except RuntimeError:
                    pass
        self._fast_selections.clear()
        self._fast_retries.clear()
        self._pending_fast_releases.clear()
        self._provisional_fast_dispatches.clear()
        self._pending_fast_ticket_releases.clear()
        for url_id in fast_ids:
            self._pending.pop(url_id, None)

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
            is_fast = self._is_fast_selection(selection)
            if action in {
                ProcessingRecoveryAction.SETTLED,
                ProcessingRecoveryAction.EXCLUDED,
            }:
                status = (
                    "failed"
                    if package_failure
                    and action is ProcessingRecoveryAction.SETTLED
                    else (
                        "settled_after_recovery"
                        if action is ProcessingRecoveryAction.SETTLED
                        else "excluded_after_recovery"
                    )
                )
                if is_fast:
                    release_reason = (
                        FastFeedbackReleaseReason.EXCLUDED
                        if action is ProcessingRecoveryAction.EXCLUDED
                        else _fast_failure_reason(failure)
                    )
                    try:
                        self._release_fast_ticket(
                            selection.url_id,
                            release_reason,
                        )
                    except _FastReleaseIndeterminate as release_failure:
                        self._park_fast_release(
                            selection,
                            reason=release_reason,
                            finalization=_FastReleaseFinalization.SETTLE,
                            status=status,
                            failure=release_failure,
                            worker_dispatched=worker_dispatched,
                        )
                        return _recovery_payload(
                            selection,
                            status="recovery_blocked",
                            worker_dispatched=worker_dispatched,
                            failure=_bounded_failure(release_failure),
                        )
                state.settle(selection)
                if is_fast:
                    self._forget_fast_selection(selection)
                self._pending.pop(selection.url_id, None)
                self._settled_since_flush += 1
                self._flush_locked(db)
            elif action in {
                ProcessingRecoveryAction.RETRY_SAME_BASELINE,
                ProcessingRecoveryAction.RETRY_REFRESHED_BASELINE,
            }:
                refreshed = decision.selection
                if refreshed is None:  # pragma: no cover - decision invariant.
                    raise RuntimeError("retry recovery lost its refreshed selection")
                if is_fast:
                    state.refresh_in_flight(selection, refreshed=refreshed)
                    current = self._fast_selections.get(selection.url_id)
                    if current is None or current.selection != selection:
                        raise RuntimeError("fast-feedback selection ownership changed")
                    self._fast_selections[selection.url_id] = _FastSelection(
                        current.dispatch,
                        refreshed,
                    )
                    self._fast_retries.append(refreshed)
                else:
                    state.requeue(selection, refreshed=refreshed)
                self._pending.pop(selection.url_id, None)
                status = "retry_pending"
            else:
                self._pending[selection.url_id] = _PendingRecovery(
                    selection,
                    failure,
                    package_failure,
                )
                status = "recovery_blocked"
        return _recovery_payload(
            selection,
            status=status,
            worker_dispatched=worker_dispatched,
            failure=failure,
        )

    def _park_fast_release(
        self,
        selection: FrontierSelection,
        *,
        reason: FastFeedbackReleaseReason,
        finalization: _FastReleaseFinalization,
        status: str,
        failure: BaseException,
        worker_dispatched: bool,
        retry_after_seconds: int | None = None,
    ) -> None:
        """Retain every owner until an indeterminate release can be retried."""

        self._require_state_selection(selection)
        if not self._is_fast_selection(selection):
            raise RuntimeError("only fast-feedback ownership can await release")
        current = self._pending_fast_releases.get(selection.url_id)
        if current is not None and current.selection != selection:
            raise RuntimeError("pending fast-feedback release changed ownership")
        self._pending_fast_releases[selection.url_id] = _PendingFastRelease(
            selection=selection,
            reason=reason,
            finalization=finalization,
            status=status,
            failure=_bounded_failure(failure),
            worker_dispatched=worker_dispatched,
            retry_after_seconds=retry_after_seconds,
        )
        self._pending.pop(selection.url_id, None)

    def _recover_fast_release(
        self,
        db: Session,
        pending: _PendingFastRelease,
    ) -> dict[str, object]:
        """Retry only the release; never repeat an already-finished operation."""

        self._assert_leader()
        with self._lock:
            current = self._pending_fast_releases.get(pending.selection.url_id)
            if current != pending:
                raise RuntimeError("pending fast-feedback release is stale")
            state = self._require_state_selection(pending.selection)
            if not self._is_fast_selection(pending.selection):
                raise RuntimeError("pending fast-feedback owner was lost")
            try:
                self._release_fast_ticket(
                    pending.selection.url_id,
                    pending.reason,
                )
            except _FastReleaseIndeterminate as failure:
                return _recovery_payload(
                    pending.selection,
                    status="recovery_blocked",
                    worker_dispatched=pending.worker_dispatched,
                    failure=_bounded_failure(failure),
                )

            if pending.finalization is _FastReleaseFinalization.CANCEL:
                state.cancel_external(pending.selection)
            elif pending.finalization is _FastReleaseFinalization.DEFER:
                retry_after = pending.retry_after_seconds
                if retry_after is None:  # pragma: no cover - internal invariant.
                    raise RuntimeError("deferred release lost its retry delay")
                state.defer(
                    pending.selection,
                    retry_after_seconds=retry_after,
                    now_monotonic=time.monotonic(),
                )
            else:
                state.settle(pending.selection)
            self._forget_fast_selection(pending.selection)
            self._pending_fast_releases.pop(pending.selection.url_id)
            if pending.finalization is not _FastReleaseFinalization.CANCEL:
                self._settled_since_flush += 1
                self._flush_locked(db)
            return _recovery_payload(
                pending.selection,
                status=pending.status,
                worker_dispatched=pending.worker_dispatched,
                failure=pending.failure,
            )

    def _recover_fast_ticket_release(
        self,
        pending: _PendingFastTicketRelease,
    ) -> dict[str, object]:
        """Retry a pre-selection release without creating or running work."""

        self._assert_leader()
        with self._lock:
            current = self._pending_fast_ticket_releases.get(
                pending.dispatch.url_id
            )
            if current != pending:
                raise RuntimeError("pending fast-feedback ticket release is stale")
            owner = self._provisional_fast_dispatches.get(pending.dispatch.url_id)
            if owner != pending.dispatch:
                raise RuntimeError("pending fast-feedback ticket owner was lost")
            try:
                self._release_fast_ticket(
                    pending.dispatch.url_id,
                    pending.reason,
                )
            except _FastReleaseIndeterminate as failure:
                return _fast_ticket_recovery_payload(
                    pending.dispatch.url_id,
                    status="recovery_blocked",
                    failure=_bounded_failure(failure),
                )
            self._forget_provisional_fast_dispatch(pending.dispatch)
            return _fast_ticket_recovery_payload(
                pending.dispatch.url_id,
                status=pending.reason.value,
                failure=pending.failure,
            )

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
        if row is None:
            facts = self._initialize_round(db)
            recovered_round = False
        else:
            facts = _round_facts(row)
            if (
                facts.urgency_policy_version
                == self.sweep_policy.urgency_policy_version
                and facts.threshold_round >= self.sweep_policy.threshold_min
            ):
                db.rollback()
                recovered_round = True
            else:
                facts = self._replace_incompatible_round(db, facts)
                recovered_round = False
        current = FrontierCoordinatorState(
            durable_cursor=facts.cursor,
            sweep_started_at=facts.sweep_started_at,
            fixed_tail=facts.fixed_tail,
            threshold_round=facts.threshold_round,
            urgency_policy_version=facts.urgency_policy_version,
            recovered_round=recovered_round,
        )
        self._state = current
        self._sweep_started_monotonic = now_monotonic
        self._last_flush_monotonic = now_monotonic
        return current

    def _initialize_round(self, db: Session) -> SweepStateReadback:
        """Create the singleton with max-id and every round fact in one commit."""

        maximum = db.scalar(select(func.max(GetUrl.id)))
        fixed_tail = 0 if maximum is None else int(maximum)
        facts = SweepStateReadback(
            cursor=0,
            sweep_started_at=_database_project_second(db),
            fixed_tail=fixed_tail,
            threshold_round=self.sweep_policy.threshold_initial,
            urgency_policy_version=self.sweep_policy.urgency_policy_version,
        )
        db.add(
            SweepState(
                id=1,
                cursor=facts.cursor,
                sweep_started_at=decode_project_second(facts.sweep_started_at),
                fixed_tail=facts.fixed_tail,
                threshold_round=facts.threshold_round,
                urgency_policy_version=facts.urgency_policy_version,
            )
        )
        try:
            db.commit()
        except BaseException as failure:
            readback = _sweep_readback(db)
            if readback == facts:
                return facts
            self._block_coordination("initial sweep COMMIT outcome is indeterminate")
            raise FrontierCoordinationBlocked(
                "initial frontier sweep COMMIT outcome is indeterminate"
            ) from failure
        return facts

    def _replace_incompatible_round(
        self,
        db: Session,
        current: SweepStateReadback,
    ) -> SweepStateReadback:
        """Fence old workers and explicitly begin a policy-compatible round."""

        db.rollback()
        self._assert_leader()
        self.rollover_fence(db)
        self._assert_leader()
        self._clear_fast_round(reopen=True)
        maximum = db.scalar(select(func.max(GetUrl.id)))
        rollover = build_sweep_rollover(
            expected_cursor=current.cursor,
            expected_sweep_started_at=current.sweep_started_at,
            expected_fixed_tail=current.fixed_tail,
            expected_threshold_round=current.threshold_round,
            expected_urgency_policy_version=current.urgency_policy_version,
            database_now=_database_project_second(db),
            new_fixed_tail=0 if maximum is None else int(maximum),
            new_threshold_round=self.sweep_policy.threshold_initial,
            new_urgency_policy_version=(
                self.sweep_policy.urgency_policy_version
            ),
        )
        self._commit_rollover(db, rollover)
        return _new_round_readback(rollover)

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
                GetUrlState.score,
                GetUrlState.uncertainty,
                GetUrlState.processing_completed_count,
                GetUrlState.last_processing_attempted_at,
                GetUrlState.last_fetch_attempted_at,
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
        candidates: list[FrontierCandidate] = []
        ordinary_considered_count = 0
        for row in rows:
            if self._contains_fast_url(int(row.id)):
                continue
            ordinary_considered_count += 1
            attempted_at = _project_second_or_none(
                row.last_processing_attempted_at
            )
            urgency = (
                URGENCY_MAX
                if attempted_at is None
                else self.sweep_policy.urgency(
                    FrontierUrgencyFacts(
                        score=int(row.score),
                        uncertainty=int(row.uncertainty),
                        processing_completed_count=int(
                            row.processing_completed_count
                        ),
                        last_processing_attempted_at=attempted_at,
                        last_fetch_attempted_at=_project_second_or_none(
                            row.last_fetch_attempted_at
                        ),
                        sweep_started_at=state.sweep_started_at,
                    )
                )
            )
            if urgency >= state.threshold_round:
                candidates.append(
                    FrontierCandidate(
                        url_id=int(row.id),
                        last_processing_attempted_at=attempted_at,
                        suppression_reason=row.suppression_reason,
                    )
                )
        scanned_through = (
            int(rows[-1].id) if len(rows) == self.batch_size else state.fixed_tail
        )
        state.observe_scan(
            candidates,
            scanned_through=scanned_through,
            now_monotonic=now_monotonic,
            considered_count=ordinary_considered_count,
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
                " AND fixed_tail = :fixed_tail"
                " AND threshold_round = :threshold_round"
                " AND urgency_policy_version = :urgency_policy_version"
            ),
            {
                "target": target,
                "expected_cursor": expected_cursor,
                "sweep_started_at": state.sweep_started_at,
                "fixed_tail": state.fixed_tail,
                "threshold_round": state.threshold_round,
                "urgency_policy_version": state.urgency_policy_version,
            },
        )
        if result.rowcount != 1:
            db.rollback()
            readback = _sweep_readback(db)
            if _cursor_commit_visible(
                readback,
                sweep_started_at=state.sweep_started_at,
                cursor=target,
                fixed_tail=state.fixed_tail,
                threshold_round=state.threshold_round,
                urgency_policy_version=state.urgency_policy_version,
            ):
                pass
            elif _cursor_commit_visible(
                readback,
                sweep_started_at=state.sweep_started_at,
                cursor=expected_cursor,
                fixed_tail=state.fixed_tail,
                threshold_round=state.threshold_round,
                urgency_policy_version=state.urgency_policy_version,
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
                    fixed_tail=state.fixed_tail,
                    threshold_round=state.threshold_round,
                    urgency_policy_version=state.urgency_policy_version,
                ):
                    if _cursor_commit_visible(
                        readback,
                        sweep_started_at=state.sweep_started_at,
                        cursor=expected_cursor,
                        fixed_tail=state.fixed_tail,
                        threshold_round=state.threshold_round,
                        urgency_policy_version=state.urgency_policy_version,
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
        self._clear_fast_round(reopen=True)
        maximum = db.scalar(select(func.max(GetUrl.id)))
        rollover = build_sweep_rollover(
            expected_cursor=state.durable_cursor,
            expected_sweep_started_at=state.sweep_started_at,
            expected_fixed_tail=state.fixed_tail,
            expected_threshold_round=state.threshold_round,
            expected_urgency_policy_version=state.urgency_policy_version,
            database_now=_database_project_second(db),
            new_fixed_tail=0 if maximum is None else int(maximum),
            new_threshold_round=self.sweep_policy.threshold_after(
                state.round_stats
            ),
            new_urgency_policy_version=(
                self.sweep_policy.urgency_policy_version
            ),
        )
        self._commit_rollover(db, rollover)
        self._pending_rollover = rollover
        self._finish_committed_rollover(
            db,
            state,
            now_monotonic=now_monotonic,
        )

    def _commit_rollover(self, db: Session, rollover: SweepRollover) -> None:
        """Apply/read back one full-fact round CAS without mutating live state."""

        result = db.execute(
            text(
                "UPDATE sweep_state SET"
                " cursor = :new_cursor,"
                " sweep_started_at = :new_sweep_started_at,"
                " fixed_tail = :new_fixed_tail,"
                " threshold_round = :new_threshold_round,"
                " urgency_policy_version = :new_urgency_policy_version"
                " WHERE id = 1"
                " AND cursor = :expected_cursor"
                " AND sweep_started_at = :expected_sweep_started_at"
                " AND fixed_tail = :expected_fixed_tail"
                " AND threshold_round = :expected_threshold_round"
                " AND urgency_policy_version = :expected_urgency_policy_version"
            ),
            {
                "new_cursor": rollover.new_cursor,
                "new_sweep_started_at": rollover.new_sweep_started_at,
                "new_fixed_tail": rollover.new_fixed_tail,
                "new_threshold_round": rollover.new_threshold_round,
                "new_urgency_policy_version": (
                    rollover.new_urgency_policy_version
                ),
                "expected_cursor": rollover.expected_cursor,
                "expected_sweep_started_at": rollover.expected_sweep_started_at,
                "expected_fixed_tail": rollover.expected_fixed_tail,
                "expected_threshold_round": rollover.expected_threshold_round,
                "expected_urgency_policy_version": (
                    rollover.expected_urgency_policy_version
                ),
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

    def _finish_committed_rollover(
        self,
        db: Session,
        state: FrontierCoordinatorState,
        *,
        now_monotonic: float,
    ) -> None:
        del db
        rollover = self._pending_rollover
        if rollover is None:
            raise RuntimeError("frontier has no committed rollover to finish")
        if (
            state.durable_cursor != rollover.expected_cursor
            or state.sweep_started_at != rollover.expected_sweep_started_at
            or state.fixed_tail != rollover.expected_fixed_tail
            or state.threshold_round != rollover.expected_threshold_round
            or state.urgency_policy_version
            != rollover.expected_urgency_policy_version
        ):
            self._block_coordination("committed rollover does not match live state")
            raise FrontierCoordinationBlocked(
                "committed frontier rollover does not match live state"
            )
        state.start_next_sweep(
            sweep_started_at=rollover.new_sweep_started_at,
            fixed_tail=rollover.new_fixed_tail,
            threshold_round=rollover.new_threshold_round,
            urgency_policy_version=rollover.new_urgency_policy_version,
        )
        self._pending_rollover = None
        self._sweep_started_monotonic = now_monotonic
        self._last_flush_monotonic = now_monotonic

    def _require_state_selection(
        self,
        selection: FrontierSelection,
    ) -> FrontierCoordinatorState:
        state = self._state
        if state is None or not state.owns_in_flight(selection):
            raise RuntimeError("selection is stale or foreign to this coordinator")
        return state

    def _assert_leader(self) -> None:
        if self.leadership is not None:
            self.leadership.assert_held()

    def _block_coordination(self, reason: str) -> None:
        if self._coordination_error is None:
            self._coordination_error = reason

    def _require_coordination_healthy(self) -> None:
        if (
            self._coordination_error is not None
            or self._pending_fast_releases
            or self._pending_fast_ticket_releases
        ):
            raise FrontierCoordinationBlocked(
                "frontier coordination is blocked; restart after durable readback"
            )

    def _require_open(self) -> None:
        if self._closed:
            raise RuntimeError("frontier runner is closed")


def _database_project_second(db: Session) -> int:
    value = db.scalar(text("SELECT public.aichiver_project_second(clock_timestamp())"))
    if isinstance(value, bool) or not isinstance(value, int):
        raise RuntimeError("database project-second clock returned an invalid value")
    return value


def _sweep_readback(db: Session) -> SweepStateReadback | None:
    try:
        db.rollback()
        row = db.execute(
            select(
                SweepState.cursor,
                SweepState.sweep_started_at,
                SweepState.fixed_tail,
                SweepState.threshold_round,
                SweepState.urgency_policy_version,
            ).where(SweepState.id == 1)
        ).one_or_none()
    except Exception:
        return None
    if row is None or row.sweep_started_at is None:
        return None
    return SweepStateReadback(
        cursor=_cursor(row.cursor),
        sweep_started_at=encode_project_second(row.sweep_started_at),
        fixed_tail=_cursor(row.fixed_tail),
        threshold_round=int(row.threshold_round),
        urgency_policy_version=str(row.urgency_policy_version),
    )


def _round_facts(row: SweepState) -> SweepStateReadback:
    if not isinstance(row, SweepState):
        raise TypeError("row must be SweepState")
    if row.sweep_started_at is None:
        raise RuntimeError("durable sweep start is missing")
    return SweepStateReadback(
        cursor=_cursor(row.cursor),
        sweep_started_at=encode_project_second(row.sweep_started_at),
        fixed_tail=_cursor(row.fixed_tail),
        threshold_round=int(row.threshold_round),
        urgency_policy_version=str(row.urgency_policy_version),
    )


def _new_round_readback(rollover: SweepRollover) -> SweepStateReadback:
    if not isinstance(rollover, SweepRollover):
        raise TypeError("rollover must be SweepRollover")
    return SweepStateReadback(
        cursor=rollover.new_cursor,
        sweep_started_at=rollover.new_sweep_started_at,
        fixed_tail=rollover.new_fixed_tail,
        threshold_round=rollover.new_threshold_round,
        urgency_policy_version=rollover.new_urgency_policy_version,
    )


def _cursor_commit_visible(
    readback: SweepStateReadback | None,
    *,
    sweep_started_at: int,
    cursor: int,
    fixed_tail: int,
    threshold_round: int,
    urgency_policy_version: str,
) -> bool:
    return (
        readback is not None
        and readback.sweep_started_at == sweep_started_at
        and readback.cursor == cursor
        and readback.fixed_tail == fixed_tail
        and readback.threshold_round == threshold_round
        and readback.urgency_policy_version == urgency_policy_version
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


def _recovery_payload(
    selection: FrontierSelection,
    *,
    status: str,
    worker_dispatched: bool,
    failure: str,
) -> dict[str, object]:
    return {
        "profile": "trusted-frontier-result-v1",
        "url_id": selection.url_id,
        "status": status,
        "worker_dispatched": worker_dispatched,
        "error": failure,
    }


def _fast_ticket_recovery_payload(
    url_id: int,
    *,
    status: str,
    failure: str,
) -> dict[str, object]:
    return {
        "profile": "trusted-frontier-result-v1",
        "url_id": url_id,
        "status": status,
        "worker_dispatched": False,
        "error": failure,
    }


def _fast_feedback_coordinator(
    value: FastFeedbackCoordinator | None,
) -> FastFeedbackCoordinator | None:
    if value is None:
        return None
    for name in (
        "reserve_fast",
        "contains_fast_url",
        "permit_fast_retry",
        "note_ordinary_dispatch",
        "settle_process_result",
        "release_fast",
        "clear_fast",
    ):
        if not callable(getattr(value, name, None)):
            raise TypeError(f"fast_feedback must define {name}()")
    live_count = getattr(value, "fast_feedback_live_count", None)
    if isinstance(live_count, bool) or not isinstance(live_count, int):
        raise TypeError("fast_feedback_live_count must be an integer")
    if live_count < 0:
        raise ValueError("fast_feedback_live_count must be non-negative")
    return value


def _process_result_parts(
    value: object,
) -> tuple[
    object,
    bool,
    object | None,
    tuple[object, ...],
    tuple[object, ...],
    bool,
]:
    if not isinstance(value, ProcessResultEnvelope):
        raise TypeError("process worker must return a ProcessResultEnvelope")
    public_result = value.public_result
    if not isinstance(public_result, Mapping):
        raise TypeError("process receipt public_result must be a mapping")
    known_commit = value.known_commit
    if type(known_commit) is not bool:
        raise TypeError("process receipt known_commit must be a boolean")
    discoveries = value.discoveries
    summaries = value.summaries
    summaries_complete = value.summaries_complete
    page_observation = value.page_reward_observation
    if type(discoveries) is not tuple or type(summaries) is not tuple:
        raise TypeError("process receipt feedback collections must be tuples")
    if type(summaries_complete) is not bool:
        raise TypeError("process receipt summaries_complete must be a boolean")
    if not known_commit and (
        discoveries
        or summaries
        or page_observation is not None
    ):
        raise ValueError("a non-committed process receipt cannot publish feedback")
    return (
        public_result,
        known_commit,
        page_observation,
        discoveries,
        summaries,
        summaries_complete,
    )


def _fast_failure_reason(failure: str) -> FastFeedbackReleaseReason:
    if failure.startswith(("WorkerTimedOut:", "TimeoutError:")):
        return FastFeedbackReleaseReason.TIMEOUT
    if any(
        marker in failure
        for marker in (
            "CommitOutcomeUnknown",
            "TransactionOutcomeUnknown",
            "RollbackOutcomeUnknown",
            "COMMIT outcome",
            "ProcessResultEnvelope",
            "known COMMIT must exactly match",
        )
    ):
        return FastFeedbackReleaseReason.COMMIT_UNKNOWN
    return FastFeedbackReleaseReason.FAILURE


__all__ = [
    "FrontierCoordinationBlocked",
    "FrontierRunner",
]
