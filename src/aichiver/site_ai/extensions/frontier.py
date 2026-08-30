"""Deterministic in-memory primitives for the ascending-ID URL frontier.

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
from typing import Protocol

from aichiver.fixed_point import require_exact_int
from aichiver.integer_limits import SIGNED_INT32_MAX
from aichiver.time import PROJECT_SECOND_MAX, validate_project_second

_MAX_DEFER_SECONDS = 86_400
URGENCY_MAX = 1_000_000
PURE_ID_URGENCY_POLICY_VERSION = "pure-id-high-recall-v1"


@dataclass(frozen=True, slots=True)
class FrontierUrgencyFacts:
    """The complete durable projection allowed to influence a soft gate."""

    score: int
    uncertainty: int
    processing_completed_count: int
    last_processing_attempted_at: int | None
    last_fetch_attempted_at: int | None
    sweep_started_at: int

    def __post_init__(self) -> None:
        require_exact_int(self.score, label="score")
        require_exact_int(self.uncertainty, label="uncertainty")
        completed = require_exact_int(
            self.processing_completed_count,
            label="processing_completed_count",
        )
        if completed < 0:
            raise ValueError("processing_completed_count must be non-negative")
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
            "last_fetch_attempted_at",
            _optional_project_second(
                self.last_fetch_attempted_at,
                label="last_fetch_attempted_at",
            ),
        )
        object.__setattr__(
            self,
            "sweep_started_at",
            validate_project_second(self.sweep_started_at),
        )


@dataclass(frozen=True, slots=True)
class FrontierRoundStats:
    """Ordinary-lane counters; fast-feedback work never enters this value."""

    threshold_round: int
    recovered_round: bool = False
    considered_count: int = 0
    selected_count: int = 0

    def __post_init__(self) -> None:
        _threshold(self.threshold_round, label="threshold_round")
        if type(self.recovered_round) is not bool:
            raise TypeError("recovered_round must be a boolean")
        considered = _nonnegative_count(
            self.considered_count,
            label="considered_count",
        )
        selected = _nonnegative_count(
            self.selected_count,
            label="selected_count",
        )
        if selected > considered:
            raise ValueError("selected_count must not exceed considered_count")

    def observe(
        self,
        *,
        considered: int,
        selected: int,
    ) -> FrontierRoundStats:
        considered_delta = _nonnegative_count(considered, label="considered")
        selected_delta = _nonnegative_count(selected, label="selected")
        if selected_delta > considered_delta:
            raise ValueError("selected must not exceed considered")
        return replace(
            self,
            considered_count=self.considered_count + considered_delta,
            selected_count=self.selected_count + selected_delta,
        )


class FetchUrgency(Protocol):
    def __call__(self, facts: FrontierUrgencyFacts) -> int: ...


class NextRoundThreshold(Protocol):
    def __call__(self, stats: FrontierRoundStats) -> int: ...


@dataclass(frozen=True, slots=True)
class FrontierSweepPolicy:
    """Dependency-neutral adaptive-sweep port injected by composition."""

    urgency_policy_version: str
    threshold_initial: int
    threshold_min: int
    fetch_urgency: FetchUrgency
    next_threshold: NextRoundThreshold

    def __post_init__(self) -> None:
        _policy_version(self.urgency_policy_version)
        initial = _threshold(self.threshold_initial, label="threshold_initial")
        minimum = _threshold(self.threshold_min, label="threshold_min")
        if minimum > initial:
            raise ValueError("threshold_min must not exceed threshold_initial")
        if not callable(self.fetch_urgency):
            raise TypeError("fetch_urgency must be callable")
        if not callable(self.next_threshold):
            raise TypeError("next_threshold must be callable")

    def urgency(self, facts: FrontierUrgencyFacts) -> int:
        if type(facts) is not FrontierUrgencyFacts:
            raise TypeError("facts must be FrontierUrgencyFacts")
        return _urgency(self.fetch_urgency(facts), label="fetch urgency")

    def threshold_after(self, stats: FrontierRoundStats) -> int:
        if type(stats) is not FrontierRoundStats:
            raise TypeError("stats must be FrontierRoundStats")
        if stats.recovered_round or stats.considered_count == 0:
            return stats.threshold_round
        value = _threshold(self.next_threshold(stats), label="next threshold")
        if value < self.threshold_min:
            raise ValueError("next threshold is below threshold_min")
        return value


def _pure_id_urgency(_facts: FrontierUrgencyFacts) -> int:
    return URGENCY_MAX


def _pure_id_next_threshold(_stats: FrontierRoundStats) -> int:
    return 0


def pure_id_frontier_policy() -> FrontierSweepPolicy:
    """Return the stable high-recall fallback used outside active mode."""

    return FrontierSweepPolicy(
        urgency_policy_version=PURE_ID_URGENCY_POLICY_VERSION,
        threshold_initial=0,
        threshold_min=0,
        fetch_urgency=_pure_id_urgency,
        next_threshold=_pure_id_next_threshold,
    )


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
    """Every compare-and-swap fact for one atomic round transition."""

    expected_cursor: int
    expected_sweep_started_at: int
    expected_fixed_tail: int
    expected_threshold_round: int
    expected_urgency_policy_version: str
    new_cursor: int
    new_sweep_started_at: int
    new_fixed_tail: int
    new_threshold_round: int
    new_urgency_policy_version: str

    def __post_init__(self) -> None:
        expected_cursor = _cursor(self.expected_cursor, label="expected_cursor")
        expected_tail = _cursor(
            self.expected_fixed_tail,
            label="expected_fixed_tail",
        )
        if expected_cursor > expected_tail:
            raise ValueError("expected_cursor cannot exceed expected_fixed_tail")
        object.__setattr__(
            self,
            "expected_sweep_started_at",
            validate_project_second(self.expected_sweep_started_at),
        )
        _threshold(
            self.expected_threshold_round,
            label="expected_threshold_round",
        )
        _policy_version(self.expected_urgency_policy_version)
        new_cursor = _cursor(self.new_cursor, label="new_cursor")
        new_tail = _cursor(self.new_fixed_tail, label="new_fixed_tail")
        if new_cursor > new_tail:
            raise ValueError("new_cursor cannot exceed new_fixed_tail")
        object.__setattr__(
            self,
            "new_sweep_started_at",
            validate_project_second(self.new_sweep_started_at),
        )
        _threshold(self.new_threshold_round, label="new_threshold_round")
        _policy_version(self.new_urgency_policy_version)


def build_sweep_rollover(
    *,
    expected_cursor: int,
    expected_sweep_started_at: int,
    expected_fixed_tail: int,
    expected_threshold_round: int,
    expected_urgency_policy_version: str,
    database_now: int,
    new_fixed_tail: int,
    new_threshold_round: int,
    new_urgency_policy_version: str,
) -> SweepRollover:
    cursor = _cursor(expected_cursor, label="expected_cursor")
    previous = validate_project_second(expected_sweep_started_at)
    return SweepRollover(
        expected_cursor=cursor,
        expected_sweep_started_at=previous,
        expected_fixed_tail=expected_fixed_tail,
        expected_threshold_round=expected_threshold_round,
        expected_urgency_policy_version=expected_urgency_policy_version,
        new_cursor=0,
        new_sweep_started_at=checked_next_sweep_start(
            previous_sweep_started_at=previous,
            database_now=database_now,
        ),
        new_fixed_tail=new_fixed_tail,
        new_threshold_round=new_threshold_round,
        new_urgency_policy_version=new_urgency_policy_version,
    )


@dataclass(frozen=True, slots=True)
class SweepStateReadback:
    cursor: int
    sweep_started_at: int
    fixed_tail: int
    threshold_round: int
    urgency_policy_version: str

    def __post_init__(self) -> None:
        cursor = _cursor(self.cursor, label="cursor")
        tail = _cursor(self.fixed_tail, label="fixed_tail")
        if cursor > tail:
            raise ValueError("cursor cannot exceed fixed_tail")
        object.__setattr__(self, "cursor", cursor)
        object.__setattr__(
            self,
            "sweep_started_at",
            validate_project_second(self.sweep_started_at),
        )
        object.__setattr__(self, "fixed_tail", tail)
        _threshold(self.threshold_round, label="threshold_round")
        _policy_version(self.urgency_policy_version)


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
        and readback.fixed_tail == rollover.new_fixed_tail
        and readback.threshold_round == rollover.new_threshold_round
        and readback.urgency_policy_version
        == rollover.new_urgency_policy_version
    ):
        return RolloverRecoveryAction.COMMITTED
    if (
        readback.cursor == rollover.expected_cursor
        and readback.sweep_started_at == rollover.expected_sweep_started_at
        and readback.fixed_tail == rollover.expected_fixed_tail
        and readback.threshold_round == rollover.expected_threshold_round
        and readback.urgency_policy_version
        == rollover.expected_urgency_policy_version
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
        threshold_round: int,
        urgency_policy_version: str,
        recovered_round: bool = False,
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
        self._round = FrontierRoundStats(
            threshold_round=threshold_round,
            recovered_round=recovered_round,
        )
        self._urgency_policy_version = _policy_version(urgency_policy_version)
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
    def threshold_round(self) -> int:
        return self._round.threshold_round

    @property
    def urgency_policy_version(self) -> str:
        return self._urgency_policy_version

    @property
    def round_stats(self) -> FrontierRoundStats:
        return self._round

    @property
    def queue_ids(self) -> tuple[int, ...]:
        return tuple(candidate.url_id for candidate in self._queue)

    @property
    def in_flight_ids(self) -> tuple[int, ...]:
        return tuple(sorted(self._in_flight))

    def owns_in_flight(self, selection: FrontierSelection) -> bool:
        if not isinstance(selection, FrontierSelection):
            raise TypeError("selection must be a FrontierSelection")
        return self._in_flight.get(selection.url_id) == selection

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
        considered_count: int | None = None,
    ) -> int:
        """Append one complete ascending scan window and return queued count."""

        through = _cursor(scanned_through, label="scanned_through")
        now = _monotonic(now_monotonic)
        if through < self._scan_cursor:
            raise ValueError("scanned_through cannot move backwards")
        if through > self._fixed_tail:
            raise ValueError("scanned_through cannot exceed fixed_tail")
        batch = tuple(candidates)
        considered = (
            len(batch)
            if considered_count is None
            else _nonnegative_count(
                considered_count,
                label="considered_count",
            )
        )
        if len(batch) > considered:
            raise ValueError("selected candidates cannot exceed considered_count")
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
            if not self._defer_allows(candidate.url_id, now_monotonic=now):
                continue
            self._queue.append(candidate)
            queued += 1
        self._scan_cursor = through
        self._round = self._round.observe(
            considered=considered,
            selected=len(batch),
        )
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

    def dispatch_external(
        self,
        candidate: FrontierCandidate,
        *,
        now_monotonic: float,
    ) -> FrontierSelection | None:
        """Register one lossable-lane dispatch in the shared in-flight set.

        Fast feedback may select an ID outside the current fixed tail, so it
        cannot be inserted into the ordinary ascending queue.  It still uses
        the same immutable baseline, duplicate/defer gate, settlement,
        recovery, and rollover barrier as ordinary work. ``None`` means the
        process-local retry deadline has not elapsed.
        """

        now = _monotonic(now_monotonic)
        if not isinstance(candidate, FrontierCandidate):
            raise TypeError("candidate must be a FrontierCandidate")
        if candidate.suppression_reason is not None:
            raise ValueError("external candidate must be unsuppressed")
        if (
            candidate.last_processing_attempted_at is not None
            and candidate.last_processing_attempted_at >= self._sweep_started_at
        ):
            raise ValueError("external candidate is already settled in this sweep")
        if candidate.url_id in self._in_flight or any(
            row.url_id == candidate.url_id for row in self._queue
        ):
            raise RuntimeError("frontier candidate is already pending")
        if not self._defer_allows(candidate.url_id, now_monotonic=now):
            return None
        selection = FrontierSelection.from_candidate(
            candidate,
            sweep_started_at=self._sweep_started_at,
        )
        self._in_flight[selection.url_id] = selection
        self._advance_safe_cursor()
        return selection

    def refresh_in_flight(
        self,
        selection: FrontierSelection,
        *,
        refreshed: FrontierSelection,
    ) -> None:
        """Replace an uncertain dispatch baseline without changing ownership."""

        if not isinstance(selection, FrontierSelection):
            raise TypeError("selection must be a FrontierSelection")
        if not isinstance(refreshed, FrontierSelection):
            raise TypeError("refreshed must be a FrontierSelection")
        if (
            refreshed.url_id != selection.url_id
            or refreshed.sweep_started_at != selection.sweep_started_at
        ):
            raise ValueError("a refreshed selection must retain URL and sweep identity")
        current = self._in_flight.get(selection.url_id)
        if current != selection:
            raise RuntimeError("selection is stale or foreign to this coordinator")
        self._in_flight[selection.url_id] = refreshed

    def cancel_external(self, selection: FrontierSelection) -> None:
        """Drop lossable external work after its ticket has been released."""

        self._take_in_flight(selection)
        self._advance_safe_cursor()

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

    def _defer_allows(self, url_id: int, *, now_monotonic: float) -> bool:
        normalized_url_id = _url_id(url_id)
        now = _monotonic(now_monotonic)
        deadline = self._defer_not_before.get(normalized_url_id)
        if deadline is None:
            return True
        if now < deadline:
            return False
        self._defer_not_before.pop(normalized_url_id)
        return True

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
        threshold_round: int,
        urgency_policy_version: str,
    ) -> None:
        """Install a confirmed rollover while retaining process-local defers."""

        if not self.can_rollover:
            raise RuntimeError("frontier cannot roll over before its tail is flushed")
        started_at = validate_project_second(sweep_started_at)
        if started_at <= self._sweep_started_at:
            raise ValueError("next sweep start must increase monotonically")
        tail = _cursor(fixed_tail, label="fixed_tail")
        next_round = FrontierRoundStats(threshold_round=threshold_round)
        next_version = _policy_version(urgency_policy_version)
        self._sweep_started_at = started_at
        self._fixed_tail = tail
        self._round = next_round
        self._urgency_policy_version = next_version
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


def _nonnegative_count(value: object, *, label: str) -> int:
    result = require_exact_int(value, label=label)
    if result < 0:
        raise ValueError(f"{label} must be non-negative")
    return result


def _threshold(value: object, *, label: str) -> int:
    result = require_exact_int(value, label=label)
    if not 0 <= result <= URGENCY_MAX:
        raise ValueError(f"{label} must be in 0..{URGENCY_MAX}")
    return result


def _urgency(value: object, *, label: str) -> int:
    return _threshold(value, label=label)


def _policy_version(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or not value.isprintable()
        or len(value) > 64
    ):
        raise ValueError(
            "urgency_policy_version must be normalized printable text within 64 chars"
        )
    return value


__all__ = [
    "PURE_ID_URGENCY_POLICY_VERSION",
    "URGENCY_MAX",
    "FailureCountAction",
    "FrontierCandidate",
    "FrontierCoordinatorState",
    "FrontierRoundStats",
    "FrontierSelection",
    "FrontierSweepPolicy",
    "FrontierUrgencyFacts",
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
    "pure_id_frontier_policy",
]
