"""Deterministic in-memory primitives for the pure-ID URL frontier.

This module deliberately contains no database or worker implementation.  A
coordinator adapter owns the PostgreSQL leadership session and feeds eligible
rows here in ``get_urls.id`` order.  A worker adapter consumes immutable
selections and turns the settlement specifications into baseline-CAS SQL.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, replace
from enum import Enum
import math

from aichiver.integer_limits import SIGNED_INT32_MAX
from aichiver.time import PROJECT_SECOND_MAX, validate_project_second

_MAX_DEFER_SECONDS = 86_400


def _url_id(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("url_id must be an integer")
    if not 1 <= value <= SIGNED_INT32_MAX:
        raise ValueError(f"url_id must be in 1..{SIGNED_INT32_MAX}")
    return value


def _cursor(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{label} must be an integer")
    if not 0 <= value <= SIGNED_INT32_MAX:
        raise ValueError(f"{label} must be in 0..{SIGNED_INT32_MAX}")
    return value


def _optional_project_second(value: object, *, label: str) -> int | None:
    if value is None:
        return None
    try:
        return validate_project_second(value)
    except (TypeError, ValueError) as exc:
        raise type(exc)(f"{label} is invalid") from exc


def _suppression_reason(value: object) -> str | None:
    # Recovery treats every non-NULL database value as suppression.
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError("suppression_reason must be text or None")
    return value


def _monotonic(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("now_monotonic must be a number")
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise ValueError("now_monotonic must be finite and non-negative")
    return result


@dataclass(frozen=True, slots=True)
class FrontierCandidate:
    """One hard-eligible row returned by an ascending frontier scan."""

    url_id: int
    last_processing_attempted_at: int | None
    suppression_reason: str | None

    def __post_init__(self) -> None:
        object.__setattr__(self, "url_id", _url_id(self.url_id))
        object.__setattr__(
            self,
            "last_processing_attempted_at",
            _optional_project_second(
                self.last_processing_attempted_at,
                label="last_processing_attempted_at",
            ),
        )
        object.__setattr__(
            self,
            "suppression_reason",
            _suppression_reason(self.suppression_reason),
        )


@dataclass(frozen=True, slots=True)
class FrontierSelection:
    """The complete nullable processing baseline frozen for one dispatch."""

    url_id: int
    sweep_started_at: int
    last_processing_attempted_at: int | None
    suppression_reason: str | None

    def __post_init__(self) -> None:
        object.__setattr__(self, "url_id", _url_id(self.url_id))
        object.__setattr__(
            self,
            "sweep_started_at",
            validate_project_second(self.sweep_started_at),
        )
        object.__setattr__(
            self,
            "last_processing_attempted_at",
            _optional_project_second(
                self.last_processing_attempted_at,
                label="last_processing_attempted_at",
            ),
        )
        object.__setattr__(
            self,
            "suppression_reason",
            _suppression_reason(self.suppression_reason),
        )

    @classmethod
    def from_candidate(
        cls,
        candidate: FrontierCandidate,
        *,
        sweep_started_at: int,
    ) -> FrontierSelection:
        if not isinstance(candidate, FrontierCandidate):
            raise TypeError("candidate must be a FrontierCandidate")
        return cls(
            url_id=candidate.url_id,
            sweep_started_at=sweep_started_at,
            last_processing_attempted_at=(candidate.last_processing_attempted_at),
            suppression_reason=candidate.suppression_reason,
        )

    def candidate(self) -> FrontierCandidate:
        return FrontierCandidate(
            url_id=self.url_id,
            last_processing_attempted_at=self.last_processing_attempted_at,
            suppression_reason=self.suppression_reason,
        )


@dataclass(frozen=True, slots=True)
class ProcessingReadback:
    """A reliable post-operation read of the URL's authoritative facts."""

    last_processing_attempted_at: int | None
    suppression_reason: str | None
    hard_eligible: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "last_processing_attempted_at",
            _optional_project_second(
                self.last_processing_attempted_at,
                label="last_processing_attempted_at",
            ),
        )
        object.__setattr__(
            self,
            "suppression_reason",
            _suppression_reason(self.suppression_reason),
        )
        if type(self.hard_eligible) is not bool:
            raise TypeError("hard_eligible must be a boolean")


class ProcessingRecoveryAction(str, Enum):
    SETTLED = "settled"
    EXCLUDED = "excluded"
    RETRY_SAME_BASELINE = "retry_same_baseline"
    RETRY_REFRESHED_BASELINE = "retry_refreshed_baseline"
    BLOCKED = "blocked"


@dataclass(frozen=True, slots=True)
class ProcessingRecoveryDecision:
    action: ProcessingRecoveryAction
    selection: FrontierSelection | None = None

    def __post_init__(self) -> None:
        retry = self.action in {
            ProcessingRecoveryAction.RETRY_SAME_BASELINE,
            ProcessingRecoveryAction.RETRY_REFRESHED_BASELINE,
        }
        if retry != (self.selection is not None):
            raise ValueError("only a retry decision carries a selection")


def classify_processing_readback(
    selection: FrontierSelection,
    readback: ProcessingReadback | None,
) -> ProcessingRecoveryDecision:
    """Classify COMMIT-unknown/crash recovery from durable URL facts.

    ``None`` means the database result is unavailable, not that nullable row
    fields were read as NULL.  Such uncertainty blocks this URL and therefore
    the safe cursor prefix.
    """

    if not isinstance(selection, FrontierSelection):
        raise TypeError("selection must be a FrontierSelection")
    if readback is None:
        return ProcessingRecoveryDecision(ProcessingRecoveryAction.BLOCKED)
    if not isinstance(readback, ProcessingReadback):
        raise TypeError("readback must be a ProcessingReadback or None")

    attempted_at = readback.last_processing_attempted_at
    if attempted_at is not None and attempted_at >= selection.sweep_started_at:
        return ProcessingRecoveryDecision(ProcessingRecoveryAction.SETTLED)
    if readback.suppression_reason is not None or not readback.hard_eligible:
        return ProcessingRecoveryDecision(ProcessingRecoveryAction.EXCLUDED)

    refreshed = replace(
        selection,
        last_processing_attempted_at=attempted_at,
        suppression_reason=readback.suppression_reason,
    )
    action = (
        ProcessingRecoveryAction.RETRY_SAME_BASELINE
        if processing_baseline_matches(selection, readback)
        else ProcessingRecoveryAction.RETRY_REFRESHED_BASELINE
    )
    return ProcessingRecoveryDecision(action, refreshed)


def processing_baseline_matches(
    selection: FrontierSelection,
    readback: ProcessingReadback,
) -> bool:
    """Model SQL ``IS NOT DISTINCT FROM`` for both nullable baselines."""

    if not isinstance(selection, FrontierSelection):
        raise TypeError("selection must be a FrontierSelection")
    if not isinstance(readback, ProcessingReadback):
        raise TypeError("readback must be a ProcessingReadback")
    return (
        selection.last_processing_attempted_at == readback.last_processing_attempted_at
        and selection.suppression_reason == readback.suppression_reason
    )


@dataclass(frozen=True, slots=True)
class SuppressionChange:
    """An operation-local suppression overlay for the selected URL."""

    changed: bool
    value: str | None = None

    def __post_init__(self) -> None:
        if type(self.changed) is not bool:
            raise TypeError("changed must be a boolean")
        object.__setattr__(self, "value", _suppression_reason(self.value))
        if not self.changed and self.value is not None:
            raise ValueError("an unchanged suppression overlay has no value")

    @classmethod
    def unchanged(cls) -> SuppressionChange:
        return cls(False)

    @classmethod
    def suppress(cls, reason: str) -> SuppressionChange:
        return cls(True, reason)

    @classmethod
    def unsuppress(cls) -> SuppressionChange:
        return cls(True, None)


class ProcessingSettlementKind(str, Enum):
    COMPLETED = "completed"
    SKIPPED = "skipped"
    FAILURE = "failure"


class FailureCountAction(str, Enum):
    RESET = "reset"
    INCREMENT = "increment"


@dataclass(frozen=True, slots=True)
class ProcessingSettlement:
    """Database-independent input for one terminal processing CAS."""

    kind: ProcessingSettlementKind
    url_id: int
    expected_last_processing_attempted_at: int | None
    expected_suppression_reason: str | None
    settlement_second: int
    new_suppression_reason: str | None
    write_success: bool
    success_at: int | None
    error_kind: str | None
    failure_count_action: FailureCountAction


def processing_settlement_second(
    *,
    database_now: int,
    selected_sweep_started_at: int,
) -> int:
    """Clamp one terminal attempt to its selected sweep's durable start."""

    now = validate_project_second(database_now)
    started_at = validate_project_second(selected_sweep_started_at)
    return max(now, started_at)


def build_terminal_processing_settlement(
    selection: FrontierSelection,
    *,
    outcome: ProcessingSettlementKind,
    database_now: int,
    suppression: SuppressionChange | None = None,
) -> ProcessingSettlement:
    """Build a completed/skipped CAS specification for the root transaction."""

    if not isinstance(selection, FrontierSelection):
        raise TypeError("selection must be a FrontierSelection")
    if not isinstance(outcome, ProcessingSettlementKind):
        raise TypeError("outcome must be a ProcessingSettlementKind")
    if outcome not in {
        ProcessingSettlementKind.COMPLETED,
        ProcessingSettlementKind.SKIPPED,
    }:
        raise ValueError("terminal outcome must be completed or skipped")
    overlay = suppression or SuppressionChange.unchanged()
    if not isinstance(overlay, SuppressionChange):
        raise TypeError("suppression must be a SuppressionChange")
    settled_at = processing_settlement_second(
        database_now=database_now,
        selected_sweep_started_at=selection.sweep_started_at,
    )
    writes_success = outcome is ProcessingSettlementKind.COMPLETED
    final_suppression = (
        overlay.value if overlay.changed else selection.suppression_reason
    )
    return ProcessingSettlement(
        kind=outcome,
        url_id=selection.url_id,
        expected_last_processing_attempted_at=(selection.last_processing_attempted_at),
        expected_suppression_reason=selection.suppression_reason,
        settlement_second=settled_at,
        new_suppression_reason=final_suppression,
        write_success=writes_success,
        success_at=settled_at if writes_success else None,
        error_kind=None,
        failure_count_action=FailureCountAction.RESET,
    )


def build_failure_processing_settlement(
    selection: FrontierSelection,
    *,
    database_now: int,
    error_kind: str,
) -> ProcessingSettlement:
    """Build the independent short-transaction CAS used after root rollback."""

    if not isinstance(selection, FrontierSelection):
        raise TypeError("selection must be a FrontierSelection")
    if (
        not isinstance(error_kind, str)
        or not error_kind
        or error_kind != error_kind.strip()
        or not error_kind.isprintable()
    ):
        raise ValueError("error_kind must be canonical printable text")
    settled_at = processing_settlement_second(
        database_now=database_now,
        selected_sweep_started_at=selection.sweep_started_at,
    )
    return ProcessingSettlement(
        kind=ProcessingSettlementKind.FAILURE,
        url_id=selection.url_id,
        expected_last_processing_attempted_at=(selection.last_processing_attempted_at),
        expected_suppression_reason=selection.suppression_reason,
        settlement_second=settled_at,
        new_suppression_reason=selection.suppression_reason,
        write_success=False,
        success_at=None,
        error_kind=error_kind,
        failure_count_action=FailureCountAction.INCREMENT,
    )


class ProjectSecondRolloverOverflow(OverflowError):
    """The next sweep cannot be represented without reusing a durable start."""


def checked_next_sweep_start(
    *,
    previous_sweep_started_at: int,
    database_now: int,
) -> int:
    """Return ``max(database_now, previous + 1)`` without saturation/wrap."""

    previous = validate_project_second(previous_sweep_started_at)
    now = validate_project_second(database_now)
    if previous == PROJECT_SECOND_MAX:
        raise ProjectSecondRolloverOverflow(
            "ProjectSecond range is exhausted; sweep rollover is forbidden"
        )
    return max(now, previous + 1)


@dataclass(frozen=True, slots=True)
class SweepRollover:
    """The compare-and-swap inputs for an atomic cursor/start transition."""

    expected_cursor: int
    expected_sweep_started_at: int
    new_cursor: int
    new_sweep_started_at: int


def build_sweep_rollover(
    *,
    expected_cursor: int,
    expected_sweep_started_at: int,
    database_now: int,
) -> SweepRollover:
    cursor = _cursor(expected_cursor, label="expected_cursor")
    previous = validate_project_second(expected_sweep_started_at)
    return SweepRollover(
        expected_cursor=cursor,
        expected_sweep_started_at=previous,
        new_cursor=0,
        new_sweep_started_at=checked_next_sweep_start(
            previous_sweep_started_at=previous,
            database_now=database_now,
        ),
    )


@dataclass(frozen=True, slots=True)
class SweepStateReadback:
    cursor: int
    sweep_started_at: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "cursor", _cursor(self.cursor, label="cursor"))
        object.__setattr__(
            self,
            "sweep_started_at",
            validate_project_second(self.sweep_started_at),
        )


class RolloverRecoveryAction(str, Enum):
    COMMITTED = "committed"
    RETRY = "retry"
    CONFLICT = "conflict"
    BLOCKED = "blocked"


def classify_rollover_readback(
    rollover: SweepRollover,
    readback: SweepStateReadback | None,
) -> RolloverRecoveryAction:
    if not isinstance(rollover, SweepRollover):
        raise TypeError("rollover must be a SweepRollover")
    if readback is None:
        return RolloverRecoveryAction.BLOCKED
    if not isinstance(readback, SweepStateReadback):
        raise TypeError("readback must be a SweepStateReadback or None")
    if (
        readback.cursor == rollover.new_cursor
        and readback.sweep_started_at == rollover.new_sweep_started_at
    ):
        return RolloverRecoveryAction.COMMITTED
    if (
        readback.cursor == rollover.expected_cursor
        and readback.sweep_started_at == rollover.expected_sweep_started_at
    ):
        return RolloverRecoveryAction.RETRY
    return RolloverRecoveryAction.CONFLICT


class FrontierCoordinatorState:
    """One leader's lossable FIFO, fixed-tail, and completion-prefix state."""

    def __init__(
        self,
        *,
        durable_cursor: int,
        sweep_started_at: int,
        fixed_tail: int,
    ) -> None:
        cursor = _cursor(durable_cursor, label="durable_cursor")
        tail = _cursor(fixed_tail, label="fixed_tail")
        if cursor > tail:
            raise ValueError("durable_cursor cannot exceed fixed_tail")
        self._sweep_started_at = validate_project_second(sweep_started_at)
        self._fixed_tail = tail
        self._scan_cursor = cursor
        self._safe_cursor = cursor
        self._durable_cursor = cursor
        self._queue: deque[FrontierCandidate] = deque()
        self._in_flight: dict[int, FrontierSelection] = {}
        self._defer_not_before: dict[int, float] = {}

    @property
    def sweep_started_at(self) -> int:
        return self._sweep_started_at

    @property
    def fixed_tail(self) -> int:
        return self._fixed_tail

    @property
    def scan_cursor(self) -> int:
        return self._scan_cursor

    @property
    def safe_cursor(self) -> int:
        return self._safe_cursor

    @property
    def durable_cursor(self) -> int:
        return self._durable_cursor

    @property
    def queue_ids(self) -> tuple[int, ...]:
        return tuple(candidate.url_id for candidate in self._queue)

    @property
    def in_flight_ids(self) -> tuple[int, ...]:
        return tuple(sorted(self._in_flight))

    @property
    def can_rollover(self) -> bool:
        return (
            self._scan_cursor == self._fixed_tail
            and not self._queue
            and not self._in_flight
            and self._safe_cursor == self._fixed_tail
            and self._durable_cursor == self._fixed_tail
        )

    def observe_scan(
        self,
        candidates: Iterable[FrontierCandidate],
        *,
        scanned_through: int,
        now_monotonic: float,
    ) -> int:
        """Append one complete ascending scan window and return queued count."""

        through = _cursor(scanned_through, label="scanned_through")
        now = _monotonic(now_monotonic)
        if through < self._scan_cursor:
            raise ValueError("scanned_through cannot move backwards")
        if through > self._fixed_tail:
            raise ValueError("scanned_through cannot exceed fixed_tail")
        batch = tuple(candidates)
        previous_id = self._scan_cursor
        known_ids = set(self.queue_ids) | set(self._in_flight)
        for candidate in batch:
            if not isinstance(candidate, FrontierCandidate):
                raise TypeError("scan candidates must be FrontierCandidate values")
            if not previous_id < candidate.url_id <= through:
                raise ValueError(
                    "scan candidate ids must be strictly ascending inside the window"
                )
            if candidate.url_id in known_ids:
                raise ValueError("scan candidate is already pending")
            if candidate.suppression_reason is not None:
                raise ValueError("scan candidates must be unsuppressed")
            if (
                candidate.last_processing_attempted_at is not None
                and candidate.last_processing_attempted_at >= self._sweep_started_at
            ):
                raise ValueError("scan candidate is already settled in this sweep")
            previous_id = candidate.url_id
            known_ids.add(candidate.url_id)

        queued = 0
        for candidate in batch:
            deadline = self._defer_not_before.get(candidate.url_id)
            if deadline is not None and now < deadline:
                continue
            if deadline is not None:
                self._defer_not_before.pop(candidate.url_id, None)
            self._queue.append(candidate)
            queued += 1
        self._scan_cursor = through
        self._advance_safe_cursor()
        return queued

    def dispatch_next(self) -> FrontierSelection | None:
        if not self._queue:
            return None
        candidate = self._queue.popleft()
        selection = FrontierSelection.from_candidate(
            candidate,
            sweep_started_at=self._sweep_started_at,
        )
        self._in_flight[selection.url_id] = selection
        self._advance_safe_cursor()
        return selection

    def settle(self, selection: FrontierSelection) -> None:
        """Release a selection only after a durable settlement/exclusion fact."""

        self._take_in_flight(selection)
        self._advance_safe_cursor()

    def requeue(
        self,
        selection: FrontierSelection,
        *,
        refreshed: FrontierSelection | None = None,
    ) -> None:
        """Return an unproved selection without advancing its safe prefix."""

        if not isinstance(selection, FrontierSelection):
            raise TypeError("selection must be a FrontierSelection")
        replacement = selection if refreshed is None else refreshed
        if not isinstance(replacement, FrontierSelection):
            raise TypeError("refreshed must be a FrontierSelection")
        if (
            replacement.url_id != selection.url_id
            or replacement.sweep_started_at != selection.sweep_started_at
        ):
            raise ValueError("a refreshed selection must retain URL and sweep identity")
        candidate = replacement.candidate()
        if any(row.url_id == candidate.url_id for row in self._queue):
            raise RuntimeError("frontier queue already contains this URL")

        self._take_in_flight(selection)
        self._insert_queue(candidate)
        self._advance_safe_cursor()

    def defer(
        self,
        selection: FrontierSelection,
        *,
        retry_after_seconds: int,
        now_monotonic: float,
    ) -> float:
        """Temporarily exclude a URL and advance this sweep's safe prefix."""

        if (
            isinstance(retry_after_seconds, bool)
            or not isinstance(retry_after_seconds, int)
            or not 1 <= retry_after_seconds <= _MAX_DEFER_SECONDS
        ):
            raise ValueError(f"retry_after_seconds must be in 1..{_MAX_DEFER_SECONDS}")
        now = _monotonic(now_monotonic)
        deadline = now + retry_after_seconds
        if not math.isfinite(deadline):  # pragma: no cover - guarded inputs.
            raise ValueError("defer deadline is not finite")
        self._take_in_flight(selection)
        self._defer_not_before[selection.url_id] = deadline
        self._advance_safe_cursor()
        return deadline

    def deferred_not_before(self, url_id: int) -> float | None:
        return self._defer_not_before.get(_url_id(url_id))

    def acknowledge_cursor_persisted(
        self,
        cursor: int,
        *,
        sweep_started_at: int,
    ) -> None:
        """Record a successful same-sweep cursor CAS/COMMIT."""

        value = _cursor(cursor, label="cursor")
        confirmed_start = validate_project_second(sweep_started_at)
        if confirmed_start != self._sweep_started_at:
            raise RuntimeError("cursor acknowledgement belongs to another sweep")
        if not self._durable_cursor <= value <= self._safe_cursor:
            raise ValueError("persisted cursor must be within the safe prefix")
        self._durable_cursor = value

    def start_next_sweep(
        self,
        *,
        sweep_started_at: int,
        fixed_tail: int,
    ) -> None:
        """Install a confirmed rollover while retaining process-local defers."""

        if not self.can_rollover:
            raise RuntimeError("frontier cannot roll over before its tail is flushed")
        started_at = validate_project_second(sweep_started_at)
        if started_at <= self._sweep_started_at:
            raise ValueError("next sweep start must increase monotonically")
        tail = _cursor(fixed_tail, label="fixed_tail")
        self._sweep_started_at = started_at
        self._fixed_tail = tail
        self._scan_cursor = 0
        self._safe_cursor = 0
        self._durable_cursor = 0
        self._queue.clear()
        self._in_flight.clear()

    def _take_in_flight(self, selection: FrontierSelection) -> None:
        if not isinstance(selection, FrontierSelection):
            raise TypeError("selection must be a FrontierSelection")
        current = self._in_flight.get(selection.url_id)
        if current != selection:
            raise RuntimeError("selection is stale or foreign to this coordinator")
        self._in_flight.pop(selection.url_id)

    def _insert_queue(self, candidate: FrontierCandidate) -> None:
        if any(row.url_id == candidate.url_id for row in self._queue):
            raise RuntimeError("frontier queue already contains this URL")
        rows = list(self._queue)
        rows.append(candidate)
        rows.sort(key=lambda row: row.url_id)
        self._queue = deque(rows)

    def _advance_safe_cursor(self) -> None:
        pending = list(self.queue_ids)
        pending.extend(self._in_flight)
        candidate = (
            min(self._scan_cursor, min(pending) - 1) if pending else self._scan_cursor
        )
        self._safe_cursor = max(self._safe_cursor, candidate)


__all__ = [
    "FailureCountAction",
    "FrontierCandidate",
    "FrontierCoordinatorState",
    "FrontierSelection",
    "ProcessingReadback",
    "ProcessingRecoveryAction",
    "ProcessingRecoveryDecision",
    "ProcessingSettlement",
    "ProcessingSettlementKind",
    "ProjectSecondRolloverOverflow",
    "RolloverRecoveryAction",
    "SuppressionChange",
    "SweepRollover",
    "SweepStateReadback",
    "build_failure_processing_settlement",
    "build_sweep_rollover",
    "build_terminal_processing_settlement",
    "checked_next_sweep_start",
    "classify_processing_readback",
    "classify_rollover_readback",
    "processing_baseline_matches",
    "processing_settlement_second",
]
