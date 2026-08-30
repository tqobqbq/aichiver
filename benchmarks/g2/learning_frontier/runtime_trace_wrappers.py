"""Benchmark-only staging wrappers for :mod:`.runtime_trace`.

Wrappers return application results unchanged and retain only typed aggregate
facts. In particular, the DB context has no parameter for SQL or bind values.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Sized
from dataclasses import dataclass
from threading import RLock
from typing import Generic, TypeVar

from .dataset import LearningFrontierInputError
from .runtime_trace import (
    AdmissionCaseEvent,
    CommitCaseEvent,
    DbCycleEvent,
    EXPANSION_SAMPLE_WEIGHT_SCALE,
    ExpansionUpdateCaseEvent,
    ExpansionUpdateScenario,
    FrameTerminalKind,
    FrameCaseEvent,
    LearningCycleEvent,
    MAX_EXACT_INTEGER,
    QueueCycleEvent,
    ResourceSnapshotEvent,
    RpcCallEvent,
    RootTransactionOutcome,
    RuntimeEventKind,
    RuntimeExpectedCase,
    RuntimeLearningMode,
    ShadowCaseEvent,
    SweepCaseEvent,
    SweepCasOutcome,
    SweepScenario,
    TrainingCaseEvent,
    require_expected_case,
    sweep_case_subject_sha256,
)


T = TypeVar("T")


class RpcCallProbe:
    """Time extraction/RPC callables without retaining their inputs/results."""

    def __init__(
        self,
        *,
        case: RuntimeExpectedCase,
        mode: RuntimeLearningMode,
        subject_sha256: str,
    ) -> None:
        self._case = require_expected_case(
            case,
            RuntimeEventKind.RPC_CALL,
            mode=mode,
            subject_sha256=subject_sha256,
        )
        self._closed = False
        self._extracted = self._rpc_calls = self._rpc_errors = 0
        self._telemetry_items = self._telemetry_bytes = 0
        self._extraction_seconds = self._rpc_seconds = 0.0

    def run_extraction(
        self,
        operation: Callable[[], T],
    ) -> T:
        self._open()
        if not callable(operation):
            raise TypeError("operation must be callable")
        started = time.perf_counter()
        try:
            result = operation()
            count = _result_count(result, "extraction result")
        except BaseException:
            self._record_extraction(0, self._elapsed(started))
            raise
        self._record_extraction(count, self._elapsed(started))
        return result

    def run_rpc(self, operation: Callable[[], T]) -> T:
        self._open()
        if not callable(operation):
            raise TypeError("operation must be callable")
        started = time.perf_counter()
        try:
            result = operation()
        except BaseException:
            self._record_rpc(error=True, seconds=self._elapsed(started))
            raise
        self._record_rpc(error=False, seconds=self._elapsed(started))
        return result

    def run_telemetry(
        self,
        operation: Callable[[], tuple[bytes, ...]],
    ) -> tuple[bytes, ...]:
        self._open()
        if not callable(operation):
            raise TypeError("operation must be callable")
        result = operation()
        item_count, byte_count = _byte_projection(result, "telemetry result")
        self._telemetry_items = _add(
            self._telemetry_items,
            item_count,
            "telemetry_items",
        )
        self._telemetry_bytes = _add(
            self._telemetry_bytes,
            byte_count,
            "telemetry_bytes",
        )
        return result

    def event(self) -> RpcCallEvent:
        self._open()
        self._closed = True
        return RpcCallEvent(
            case_id=self._case.case_id,
            stratum=self._case.stratum,
            mode=self._case.mode,
            subject_sha256=self._case.subject_sha256,
            extracted_candidates=self._extracted,
            extraction_seconds=self._extraction_seconds,
            rpc_calls=self._rpc_calls,
            rpc_seconds=self._rpc_seconds,
            rpc_errors=self._rpc_errors,
            telemetry_items=self._telemetry_items,
            telemetry_bytes=self._telemetry_bytes,
        )

    def _elapsed(self, started: float) -> float:
        return _duration(time.perf_counter() - started)

    def _record_extraction(self, candidates: int, seconds: float) -> None:
        self._extracted = _add(self._extracted, candidates, "candidates")
        self._extraction_seconds = _add_time(self._extraction_seconds, seconds)

    def _record_rpc(self, *, error: bool, seconds: float) -> None:
        self._rpc_calls = _add(self._rpc_calls, 1, "rpc_calls")
        self._rpc_errors = _add(self._rpc_errors, int(error), "rpc_errors")
        self._rpc_seconds = _add_time(self._rpc_seconds, seconds)

    def _open(self) -> None:
        if self._closed:
            _error("runtime_trace_probe_finalized", "RPC probe is finalized")


class LearningCycleProbe:
    """Time successful model-update and checkpoint operations."""

    def __init__(
        self,
        *,
        case: RuntimeExpectedCase,
        mode: RuntimeLearningMode,
        subject_sha256: str,
    ) -> None:
        self._case = require_expected_case(
            case,
            RuntimeEventKind.LEARNING_CYCLE,
            mode=mode,
            subject_sha256=subject_sha256,
        )
        self._closed = False
        self._updates = self._checkpoints = 0
        self._update_seconds = self._checkpoint_seconds = 0.0

    def run_update(self, operation: Callable[[], T]) -> T:
        return self._run(operation, checkpoint=False)

    def run_checkpoint(self, operation: Callable[[], T]) -> T:
        return self._run(operation, checkpoint=True)

    def event(self) -> LearningCycleEvent:
        self._open()
        self._closed = True
        return LearningCycleEvent(
            case_id=self._case.case_id,
            stratum=self._case.stratum,
            mode=self._case.mode,
            subject_sha256=self._case.subject_sha256,
            update_count=self._updates,
            update_seconds=self._update_seconds,
            checkpoint_count=self._checkpoints,
            checkpoint_seconds=self._checkpoint_seconds,
        )

    def _run(self, operation: Callable[[], T], *, checkpoint: bool) -> T:
        self._open()
        if not callable(operation):
            raise TypeError("operation must be callable")
        started = time.perf_counter()
        result = operation()
        seconds = _duration(time.perf_counter() - started)
        if checkpoint:
            self._checkpoints = _add(self._checkpoints, 1, "checkpoints")
            self._checkpoint_seconds = _add_time(self._checkpoint_seconds, seconds)
        else:
            self._updates = _add(self._updates, 1, "updates")
            self._update_seconds = _add_time(self._update_seconds, seconds)
        return result

    def _open(self) -> None:
        if self._closed:
            _error("runtime_trace_probe_finalized", "learning probe is finalized")


@dataclass(frozen=True, slots=True)
class WeightedUpdateResult(Generic[T]):
    value: T
    sample_weight_ppm: int

    def __post_init__(self) -> None:
        weight = _count(self.sample_weight_ppm, "sample_weight_ppm")
        if not 0 < weight < EXPANSION_SAMPLE_WEIGHT_SCALE:
            _error(
                "runtime_trace_probe_invalid",
                "weak update weight must be strictly bounded",
            )


class ExpansionUpdateProbe:
    """Run exactly one frozen expansion update or telemetry operation."""

    def __init__(
        self,
        *,
        case: RuntimeExpectedCase,
        mode: RuntimeLearningMode,
        subject_sha256: str,
    ) -> None:
        self._case = require_expected_case(
            case,
            RuntimeEventKind.EXPANSION_UPDATE_CASE,
            mode=mode,
            subject_sha256=subject_sha256,
        )
        self._used = False

    def run_exact_update(
        self,
        operation: Callable[[], T],
    ) -> tuple[T, ExpansionUpdateCaseEvent]:
        result = self._run(
            operation,
            scenario=ExpansionUpdateScenario.EXACT_EXPANSION,
        )
        return result, self._event(1, 1, 0, EXPANSION_SAMPLE_WEIGHT_SCALE)

    def run_lower_bound_telemetry(
        self,
        operation: Callable[[], T],
    ) -> tuple[T, ExpansionUpdateCaseEvent]:
        result = self._run(
            operation,
            scenario=ExpansionUpdateScenario.LOWER_BOUND_TELEMETRY,
        )
        return result, self._event(0, 0, 1, 0)

    def run_top1_weak_update(
        self,
        operation: Callable[[], WeightedUpdateResult[T]],
    ) -> tuple[T, ExpansionUpdateCaseEvent]:
        receipt = self._run(
            operation,
            scenario=ExpansionUpdateScenario.TOP1_WEAK_CORRECTION,
        )
        if type(receipt) is not WeightedUpdateResult:
            _error(
                "runtime_trace_probe_invalid",
                "weak update operation must return WeightedUpdateResult",
            )
        return receipt.value, self._event(1, 1, 0, receipt.sample_weight_ppm)

    def _run(
        self,
        operation: Callable[[], T],
        *,
        scenario: ExpansionUpdateScenario,
    ) -> T:
        if self._used:
            _error("runtime_trace_probe_finalized", "expansion probe is one-shot")
        if self._case.scenario is not scenario:
            _error(
                "runtime_trace_case_mismatch",
                "expansion operation differs from the frozen scenario",
            )
        if not callable(operation):
            raise TypeError("operation must be callable")
        self._used = True
        return operation()

    def _event(
        self,
        eligible_count: int,
        applied_update_count: int,
        telemetry_count: int,
        sample_weight_ppm: int,
    ) -> ExpansionUpdateCaseEvent:
        return ExpansionUpdateCaseEvent(
            case_id=self._case.case_id,
            stratum=self._case.stratum,
            mode=self._case.mode,
            subject_sha256=self._case.subject_sha256,
            scenario=self._case.scenario,
            eligible_count=eligible_count,
            applied_update_count=applied_update_count,
            telemetry_count=telemetry_count,
            sample_weight_ppm=sample_weight_ppm,
        )


@dataclass(frozen=True, slots=True)
class OperationOutcome:
    insertion_sha256: str
    inserted_count: int
    dispatch_sha256: str
    dispatched_count: int

    def __post_init__(self) -> None:
        _opaque_digest(self.insertion_sha256, "insertion_sha256")
        _count(self.inserted_count, "inserted_count")
        _opaque_digest(self.dispatch_sha256, "dispatch_sha256")
        _count(self.dispatched_count, "dispatched_count")


class OperationProbe:
    @staticmethod
    def shadow_case(
        *,
        case: RuntimeExpectedCase,
        mode: RuntimeLearningMode,
        subject_sha256: str,
        baseline: OperationOutcome,
        learned: OperationOutcome,
    ) -> ShadowCaseEvent:
        case = require_expected_case(
            case,
            RuntimeEventKind.SHADOW_CASE,
            mode=mode,
            subject_sha256=subject_sha256,
        )
        if type(baseline) is not OperationOutcome or type(learned) is not OperationOutcome:
            raise TypeError("baseline and learned must be OperationOutcome")
        return ShadowCaseEvent(
            case.case_id,
            case.stratum,
            case.mode,
            case.subject_sha256,
            baseline.insertion_sha256,
            learned.insertion_sha256,
            baseline.inserted_count,
            learned.inserted_count,
            baseline.dispatch_sha256,
            learned.dispatch_sha256,
            baseline.dispatched_count,
            learned.dispatched_count,
        )

    @staticmethod
    def commit_case(
        *,
        case: RuntimeExpectedCase,
        mode: RuntimeLearningMode,
        subject_sha256: str,
        root_outcome: RootTransactionOutcome,
        eligible_updates_before: int,
        eligible_updates_after: int,
        applied_updates_before: int,
        applied_updates_after: int,
    ) -> CommitCaseEvent:
        case = require_expected_case(
            case,
            RuntimeEventKind.COMMIT_CASE,
            mode=mode,
            subject_sha256=subject_sha256,
        )
        if root_outcome is not case.scenario:
            _error(
                "runtime_trace_case_mismatch",
                "commit outcome differs from the frozen scenario",
            )
        return CommitCaseEvent(
            case.case_id,
            case.stratum,
            case.mode,
            case.subject_sha256,
            root_outcome,
            eligible_updates_before,
            eligible_updates_after,
            applied_updates_before,
            applied_updates_after,
        )

    @staticmethod
    def training_case(
        *,
        case: RuntimeExpectedCase,
        mode: RuntimeLearningMode,
        subject_sha256: str,
        direct_value: float,
        one_hop_value: float,
        served_value: float,
        direct_decision_sha256: str,
        served_decision_sha256: str,
    ) -> TrainingCaseEvent:
        case = require_expected_case(
            case,
            RuntimeEventKind.TRAINING_CASE,
            mode=mode,
            subject_sha256=subject_sha256,
        )
        return TrainingCaseEvent(
            case.case_id,
            case.stratum,
            case.mode,
            case.subject_sha256,
            direct_value,
            one_hop_value,
            served_value,
            direct_decision_sha256,
            served_decision_sha256,
        )

    @staticmethod
    def admission_case(
        *,
        case: RuntimeExpectedCase,
        mode: RuntimeLearningMode,
        subject_sha256: str,
        fast_override_selection_sha256: str,
        normal_persist_path_sha256: str,
        observed_persist_path_sha256: str,
        persist_invocation_sha256: str,
        insert_result_sha256: str,
        disabled_decision_sha256: str,
        baseline_decision_sha256: str,
    ) -> AdmissionCaseEvent:
        case = require_expected_case(
            case,
            RuntimeEventKind.ADMISSION_CASE,
            mode=mode,
            subject_sha256=subject_sha256,
        )
        return AdmissionCaseEvent(
            case.case_id,
            case.stratum,
            case.mode,
            case.subject_sha256,
            fast_override_selection_sha256,
            normal_persist_path_sha256,
            observed_persist_path_sha256,
            persist_invocation_sha256,
            insert_result_sha256,
            disabled_decision_sha256,
            baseline_decision_sha256,
        )


class FrontierProbe:
    @staticmethod
    def resource_snapshot(
        *, case: RuntimeExpectedCase, mode: RuntimeLearningMode,
        subject_sha256: str, ticket_live: int, frame_live: int,
        normal_backlog_waiting: int, normal_backlog_served: int,
    ) -> ResourceSnapshotEvent:
        case = require_expected_case(
            case,
            RuntimeEventKind.RESOURCE_SNAPSHOT,
            mode=mode,
            subject_sha256=subject_sha256,
        )
        return ResourceSnapshotEvent(
            case.case_id, case.stratum, case.mode, case.subject_sha256,
            ticket_live, frame_live,
            normal_backlog_waiting, normal_backlog_served,
        )

    @staticmethod
    def queue_cycle(
        *, case: RuntimeExpectedCase, mode: RuntimeLearningMode,
        subject_sha256: str, queue_attempts: int, queue_full: int,
        queue_dropped: int, restart_pending: int, restart_lost: int,
    ) -> QueueCycleEvent:
        case = require_expected_case(
            case,
            RuntimeEventKind.QUEUE_CYCLE,
            mode=mode,
            subject_sha256=subject_sha256,
        )
        return QueueCycleEvent(
            case.case_id, case.stratum, case.mode, case.subject_sha256,
            queue_attempts, queue_full,
            queue_dropped, restart_pending, restart_lost,
        )

    @staticmethod
    def sweep_case(
        *,
        case: RuntimeExpectedCase,
        mode: RuntimeLearningMode,
        round_sha256: str,
        candidate_sha256: str,
        scenario: SweepScenario,
        transition_chain_sha256: str,
        transition_index: int,
        transition_length: int,
        expected_transition_terminal_count: int,
        observed_transition_terminal_count: int,
        round_index: int,
        threshold_before: int,
        expected_threshold_after: int,
        observed_threshold_after: int,
        expected_fixed_tail_sha256: str,
        observed_fixed_tail_sha256: str,
        expected_policy_sha256: str,
        observed_policy_sha256: str,
        expected_round_facts_sha256: str,
        observed_round_facts_sha256: str,
        cas_outcome: SweepCasOutcome,
        horizon_index: int,
        horizon_length: int,
        attempt_count_before: int,
        attempt_count_after: int,
        considered_count: int,
        controller_target_count: int,
        selected_count: int,
        network_failures: int,
        process_failures: int,
        urgency_without_failure: int,
        urgency_with_failure: int,
        cursor_before_sha256: str,
        expected_cursor_after_sha256: str,
        observed_cursor_after_sha256: str,
        expected_cursor_advance_count: int,
        observed_cursor_advance_count: int,
        expected_retry_count: int,
        observed_retry_count: int,
        expected_blocked_count: int,
        observed_blocked_count: int,
        expected_publish_suppressed_count: int,
        observed_publish_suppressed_count: int,
    ) -> SweepCaseEvent:
        case = require_expected_case(
            case,
            RuntimeEventKind.SWEEP_CASE,
            mode=mode,
            subject_sha256=sweep_case_subject_sha256(
                round_sha256=round_sha256,
                candidate_sha256=candidate_sha256,
                transition_chain_sha256=transition_chain_sha256,
                transition_index=transition_index,
            ),
        )
        if scenario is not case.scenario:
            _error(
                "runtime_trace_case_mismatch",
                "sweep scenario differs from the frozen scenario",
            )
        return SweepCaseEvent(
            case_id=case.case_id,
            stratum=case.stratum,
            mode=case.mode,
            subject_sha256=case.subject_sha256,
            round_sha256=round_sha256,
            candidate_sha256=candidate_sha256,
            scenario=scenario,
            transition_chain_sha256=transition_chain_sha256,
            transition_index=transition_index,
            transition_length=transition_length,
            expected_transition_terminal_count=expected_transition_terminal_count,
            observed_transition_terminal_count=observed_transition_terminal_count,
            round_index=round_index,
            threshold_before=threshold_before,
            expected_threshold_after=expected_threshold_after,
            observed_threshold_after=observed_threshold_after,
            expected_fixed_tail_sha256=expected_fixed_tail_sha256,
            observed_fixed_tail_sha256=observed_fixed_tail_sha256,
            expected_policy_sha256=expected_policy_sha256,
            observed_policy_sha256=observed_policy_sha256,
            expected_round_facts_sha256=expected_round_facts_sha256,
            observed_round_facts_sha256=observed_round_facts_sha256,
            cas_outcome=cas_outcome,
            horizon_index=horizon_index,
            horizon_length=horizon_length,
            attempt_count_before=attempt_count_before,
            attempt_count_after=attempt_count_after,
            considered_count=considered_count,
            controller_target_count=controller_target_count,
            selected_count=selected_count,
            network_failures=network_failures,
            process_failures=process_failures,
            urgency_without_failure=urgency_without_failure,
            urgency_with_failure=urgency_with_failure,
            cursor_before_sha256=cursor_before_sha256,
            expected_cursor_after_sha256=expected_cursor_after_sha256,
            observed_cursor_after_sha256=observed_cursor_after_sha256,
            expected_cursor_advance_count=expected_cursor_advance_count,
            observed_cursor_advance_count=observed_cursor_advance_count,
            expected_retry_count=expected_retry_count,
            observed_retry_count=observed_retry_count,
            expected_blocked_count=expected_blocked_count,
            observed_blocked_count=observed_blocked_count,
            expected_publish_suppressed_count=expected_publish_suppressed_count,
            observed_publish_suppressed_count=observed_publish_suppressed_count,
        )

    @staticmethod
    def frame_case(
        *,
        case: RuntimeExpectedCase,
        mode: RuntimeLearningMode,
        frame_token_sha256: str,
        terminal_kind: FrameTerminalKind,
        acquired_count: int,
        terminal_count: int,
        released_count: int,
        live_before: int,
        live_after: int,
    ) -> FrameCaseEvent:
        case = require_expected_case(
            case,
            RuntimeEventKind.FRAME_CASE,
            mode=mode,
            subject_sha256=frame_token_sha256,
        )
        if terminal_kind is not case.scenario:
            _error(
                "runtime_trace_case_mismatch",
                "frame terminal differs from the frozen scenario",
            )
        return FrameCaseEvent(
            case.case_id,
            case.stratum,
            case.mode,
            case.subject_sha256,
            frame_token_sha256,
            terminal_kind,
            acquired_count,
            terminal_count,
            released_count,
            live_before,
            live_after,
        )


class DbCycleProbe:
    """Run projected queries; derive counts without a SQL or count input surface."""

    def __init__(
        self,
        *,
        case: RuntimeExpectedCase,
        mode: RuntimeLearningMode,
        subject_sha256: str,
    ) -> None:
        self._case = require_expected_case(
            case,
            RuntimeEventKind.DB_CYCLE,
            mode=mode,
            subject_sha256=subject_sha256,
        )
        self._queries = self._rows = self._application_bytes = self._active = 0
        self._closed = False
        self._lock = RLock()

    def run_query(
        self,
        operation: Callable[[], tuple[bytes, ...]],
    ) -> tuple[bytes, ...]:
        """Return an application-visible byte projection and count it once."""

        if not callable(operation):
            raise TypeError("operation must be callable")
        self._begin()
        try:
            result = operation()
            rows, application_bytes = _byte_projection(result, "query result")
        except BaseException:
            self._finish(0, 0)
            raise
        self._finish(rows, application_bytes)
        return result

    def event(self) -> DbCycleEvent:
        with self._lock:
            self._open()
            if self._active:
                _error("runtime_trace_probe_invalid", "query operation remains active")
            self._closed = True
            return DbCycleEvent(
                self._case.case_id,
                self._case.stratum,
                self._case.mode,
                self._case.subject_sha256,
                self._queries,
                self._rows,
                self._application_bytes,
            )

    def _begin(self) -> None:
        with self._lock:
            self._open()
            self._active = _add(self._active, 1, "active_queries")

    def _finish(self, rows: int, application_bytes: int) -> None:
        with self._lock:
            if self._active == 0:
                _error("runtime_trace_probe_invalid", "query operation was not active")
            self._active -= 1
            self._queries = _add(self._queries, 1, "queries")
            self._rows = _add(self._rows, rows, "rows")
            self._application_bytes = _add(
                self._application_bytes,
                application_bytes,
                "application_bytes",
            )

    def _open(self) -> None:
        if self._closed:
            _error("runtime_trace_probe_finalized", "DB probe is finalized")


def _result_count(value: object, name: str) -> int:
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sized):
        _error("runtime_trace_probe_invalid", f"{name} must be a sized collection")
    return _count(len(value), name)


def _byte_projection(value: object, name: str) -> tuple[int, int]:
    if type(value) is not tuple or any(type(item) is not bytes for item in value):
        _error("runtime_trace_probe_invalid", f"{name} must be a tuple of bytes")
    byte_count = 0
    for item in value:
        byte_count = _add(byte_count, len(item), f"{name} bytes")
    return _count(len(value), f"{name} rows"), byte_count


def _count(value: object, name: str) -> int:
    if type(value) is not int or not 0 <= value <= MAX_EXACT_INTEGER:
        _error("runtime_trace_probe_invalid", f"{name} must be a bounded count")
    return value


def _opaque_digest(value: object, name: str) -> str:
    if (
        type(value) is not str
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        _error("runtime_trace_probe_invalid", f"{name} must be an opaque digest")
    return value


def _duration(value: object) -> float:
    if type(value) not in (int, float):
        _error("runtime_trace_probe_invalid", "duration must be numeric")
    try:
        result = float(value)
    except OverflowError:
        _error("runtime_trace_probe_invalid", "duration must be positive and finite")
    if not math.isfinite(result) or not 0.0 < result <= MAX_EXACT_INTEGER:
        _error("runtime_trace_probe_invalid", "duration must be positive and finite")
    return result


def _add(left: int, right: object, name: str) -> int:
    return _count(left + _count(right, name), name)


def _add_time(left: float, right: object) -> float:
    return _duration(left + _duration(right))


def _error(code: str, message: str) -> None:
    raise LearningFrontierInputError(code, message)


__all__ = [
    "DbCycleProbe",
    "ExpansionUpdateProbe",
    "FrontierProbe",
    "LearningCycleProbe",
    "OperationOutcome",
    "OperationProbe",
    "RpcCallProbe",
    "WeightedUpdateResult",
]
