"""Pure scheduling primitives for package-owned periodic tasks.

The PostgreSQL adapter owns leadership and due-row queries; operation workers
own package loading, task execution, transactions, and SQL settlement.  This
module keeps the protocol between those pieces small and deterministic:

* due work is reserved by plan ID in one coordinator process;
* every dispatch freezes the complete scheduling baseline and a fresh UUID;
* success and failure both schedule from ``finished_at`` with the same interval;
* recovery consults only the current plan row, version, and settlement token.

Reservations are deliberately not durable and have no expiry.  They disappear
with the coordinator process; ``schedule_version`` CAS is what arbitrates any
workers that overlap after a crash.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, fields
from enum import Enum
from uuid import UUID, uuid4

from aichiver.integer_limits import (
    SIGNED_INT16_MAX,
    SIGNED_INT32_MAX,
    SIGNED_INT32_MIN,
    saturating_increment_nonnegative_signed_int16,
)
from aichiver.time import PROJECT_SECOND_MAX, validate_project_second

_TASK_NAME_MAX_BYTES = 200
_LAST_ERROR_MAX_CHARS = 500


def _signed_int32(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{label} must be an integer")
    if not SIGNED_INT32_MIN <= value <= SIGNED_INT32_MAX:
        raise ValueError(f"{label} must be in {SIGNED_INT32_MIN}..{SIGNED_INT32_MAX}")
    return value


def _schedule_version(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("schedule_version must be an integer")
    if not 0 <= value <= SIGNED_INT32_MAX:
        raise ValueError(f"schedule_version must be in 0..{SIGNED_INT32_MAX}")
    return value


def _interval_seconds(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("interval_seconds must be an integer")
    if not 1 <= value <= SIGNED_INT32_MAX:
        raise ValueError(f"interval_seconds must be in 1..{SIGNED_INT32_MAX}")
    return value


def _failure_count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("consecutive_failures must be an integer")
    if not 0 <= value <= SIGNED_INT16_MAX:
        raise ValueError(f"consecutive_failures must be in 0..{SIGNED_INT16_MAX}")
    return value


def _task_name(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("task_name must be text")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ValueError("task_name must be valid UTF-8") from exc
    if not 1 <= size <= _TASK_NAME_MAX_BYTES:
        raise ValueError(
            f"task_name must contain 1..{_TASK_NAME_MAX_BYTES} UTF-8 bytes"
        )
    return value


def _optional_uuid(value: object, *, label: str) -> UUID | None:
    if value is None:
        return None
    if not isinstance(value, UUID):
        raise TypeError(f"{label} must be uuid.UUID or None")
    return value


def _settlement_token(value: object) -> UUID:
    token = _optional_uuid(value, label="settlement_token")
    if token is None:
        raise TypeError("settlement_token must be uuid.UUID")
    return token


def _last_error(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("last_error must be text")
    if len(value) > _LAST_ERROR_MAX_CHARS:
        raise ValueError(
            f"last_error must contain at most {_LAST_ERROR_MAX_CHARS} characters"
        )
    return value


def _bounded_last_error(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("last_error must be text")
    return value[:_LAST_ERROR_MAX_CHARS]


@dataclass(frozen=True, slots=True)
class PeriodicPlanSnapshot:
    """Every scheduling fact frozen when the coordinator selects a plan."""

    plan_id: int
    schedule_version: int
    enabled: bool
    next_run_at: int
    site_ai_package_id: int
    task_name: str
    interval_seconds: int
    apex_domain_id: int | None
    last_settlement_token: UUID | None
    consecutive_failures: int

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "plan_id", _signed_int32(self.plan_id, label="plan_id")
        )
        object.__setattr__(
            self, "schedule_version", _schedule_version(self.schedule_version)
        )
        if type(self.enabled) is not bool:
            raise TypeError("enabled must be a boolean")
        object.__setattr__(
            self, "next_run_at", validate_project_second(self.next_run_at)
        )
        object.__setattr__(
            self,
            "site_ai_package_id",
            _signed_int32(
                self.site_ai_package_id,
                label="site_ai_package_id",
            ),
        )
        object.__setattr__(self, "task_name", _task_name(self.task_name))
        object.__setattr__(
            self, "interval_seconds", _interval_seconds(self.interval_seconds)
        )
        if self.apex_domain_id is not None:
            object.__setattr__(
                self,
                "apex_domain_id",
                _signed_int32(self.apex_domain_id, label="apex_domain_id"),
            )
        object.__setattr__(
            self,
            "last_settlement_token",
            _optional_uuid(
                self.last_settlement_token,
                label="last_settlement_token",
            ),
        )
        object.__setattr__(
            self,
            "consecutive_failures",
            _failure_count(self.consecutive_failures),
        )


@dataclass(frozen=True, slots=True)
class PeriodicSelection:
    """One exact plan baseline plus its operation-unique settlement token."""

    plan_id: int
    schedule_version: int
    enabled: bool
    next_run_at: int
    site_ai_package_id: int
    task_name: str
    interval_seconds: int
    apex_domain_id: int | None
    last_settlement_token: UUID | None
    consecutive_failures: int
    settlement_token: UUID

    def __post_init__(self) -> None:
        # Reuse the row-shape validator so candidate and envelope rules cannot
        # drift apart.
        baseline = self.baseline()
        for field in fields(baseline):
            object.__setattr__(self, field.name, getattr(baseline, field.name))
        object.__setattr__(
            self,
            "settlement_token",
            _settlement_token(self.settlement_token),
        )

    @classmethod
    def from_snapshot(
        cls,
        snapshot: PeriodicPlanSnapshot,
        *,
        settlement_token: UUID,
    ) -> PeriodicSelection:
        if not isinstance(snapshot, PeriodicPlanSnapshot):
            raise TypeError("snapshot must be a PeriodicPlanSnapshot")
        return cls(
            plan_id=snapshot.plan_id,
            schedule_version=snapshot.schedule_version,
            enabled=snapshot.enabled,
            next_run_at=snapshot.next_run_at,
            site_ai_package_id=snapshot.site_ai_package_id,
            task_name=snapshot.task_name,
            interval_seconds=snapshot.interval_seconds,
            apex_domain_id=snapshot.apex_domain_id,
            last_settlement_token=snapshot.last_settlement_token,
            consecutive_failures=snapshot.consecutive_failures,
            settlement_token=settlement_token,
        )

    def baseline(self) -> PeriodicPlanSnapshot:
        return PeriodicPlanSnapshot(
            plan_id=self.plan_id,
            schedule_version=self.schedule_version,
            enabled=self.enabled,
            next_run_at=self.next_run_at,
            site_ai_package_id=self.site_ai_package_id,
            task_name=self.task_name,
            interval_seconds=self.interval_seconds,
            apex_domain_id=self.apex_domain_id,
            last_settlement_token=self.last_settlement_token,
            consecutive_failures=self.consecutive_failures,
        )


def periodic_baseline_matches(
    selection: PeriodicSelection,
    current: PeriodicPlanSnapshot,
) -> bool:
    """Return whether a fresh read is the exact selected scheduling baseline."""

    if not isinstance(selection, PeriodicSelection):
        raise TypeError("selection must be a PeriodicSelection")
    if not isinstance(current, PeriodicPlanSnapshot):
        raise TypeError("current must be a PeriodicPlanSnapshot")
    return selection.baseline() == current


def selection_is_current_and_due(
    selection: PeriodicSelection,
    current: PeriodicPlanSnapshot,
    *,
    database_now: int,
) -> bool:
    """Perform the worker's mandatory pre-task row/version/due recheck.

    Package active-state and immutable snapshot pinning belong to the live
    package resolver.  This function covers the authoritative plan row only.
    """

    now = validate_project_second(database_now)
    return (
        periodic_baseline_matches(selection, current)
        and current.enabled
        and current.next_run_at <= now
    )


class PeriodicScheduleOverflow(OverflowError):
    """A next run cannot be represented by ProjectSecond."""


class PeriodicScheduleVersionOverflow(OverflowError):
    """A plan cannot advance its nonnegative INTEGER schedule version."""


def checked_periodic_next_run(
    *,
    finished_at: int,
    interval_seconds: int,
) -> int:
    """Return ``finished_at + interval`` without jitter, backoff, or wrap."""

    finished = validate_project_second(finished_at)
    interval = _interval_seconds(interval_seconds)
    if finished > PROJECT_SECOND_MAX - interval:
        raise PeriodicScheduleOverflow(
            "finished_at + interval_seconds exceeds ProjectSecond"
        )
    return finished + interval


def checked_next_schedule_version(schedule_version: int) -> int:
    current = _schedule_version(schedule_version)
    if current == SIGNED_INT32_MAX:
        raise PeriodicScheduleVersionOverflow(
            "schedule_version cannot be incremented without overflow"
        )
    return current + 1


@dataclass(frozen=True, slots=True)
class PeriodicFinalSchedule:
    """The current plan's final schedule after staged helper mutations."""

    enabled: bool
    interval_seconds: int
    next_run_at: int

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool:
            raise TypeError("enabled must be a boolean")
        object.__setattr__(
            self, "interval_seconds", _interval_seconds(self.interval_seconds)
        )
        object.__setattr__(
            self, "next_run_at", validate_project_second(self.next_run_at)
        )


class PeriodicSettlementKind(str, Enum):
    SUCCESS = "success"
    FAILURE = "failure"


@dataclass(frozen=True, slots=True)
class PeriodicSettlement:
    """Database-independent specification for a current-plan version CAS."""

    kind: PeriodicSettlementKind
    selection: PeriodicSelection
    delete_current_plan: bool
    new_schedule_version: int | None
    enabled: bool | None
    interval_seconds: int | None
    last_run_at: int | None
    next_run_at: int | None
    consecutive_failures: int | None
    last_error: str | None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, PeriodicSettlementKind):
            raise TypeError("kind must be a PeriodicSettlementKind")
        if not isinstance(self.selection, PeriodicSelection):
            raise TypeError("selection must be a PeriodicSelection")
        if type(self.delete_current_plan) is not bool:
            raise TypeError("delete_current_plan must be a boolean")
        if self.delete_current_plan:
            if self.kind is not PeriodicSettlementKind.SUCCESS:
                raise ValueError("only successful execution can apply self-unregister")
            row_values = (
                self.new_schedule_version,
                self.enabled,
                self.interval_seconds,
                self.last_run_at,
                self.next_run_at,
                self.consecutive_failures,
                self.last_error,
            )
            if any(value is not None for value in row_values):
                raise ValueError("a deleted current plan has no replacement values")
            return

        expected_version = checked_next_schedule_version(
            self.selection.schedule_version
        )
        if self.new_schedule_version is None:
            raise ValueError("new_schedule_version is required")
        new_version = _schedule_version(self.new_schedule_version)
        if new_version != expected_version:
            raise ValueError("new_schedule_version must increment the selection")
        if type(self.enabled) is not bool:
            raise TypeError("enabled must be a boolean")
        _interval_seconds(self.interval_seconds)
        validate_project_second(self.last_run_at)
        validate_project_second(self.next_run_at)
        _failure_count(self.consecutive_failures)
        if self.kind is PeriodicSettlementKind.SUCCESS:
            if self.consecutive_failures != 0 or self.last_error is not None:
                raise ValueError("success must clear periodic failure state")
        else:
            if self.last_error is None:
                raise ValueError("failure settlement requires last_error")
            _last_error(self.last_error)


def build_success_periodic_settlement(
    selection: PeriodicSelection,
    *,
    finished_at: int,
    final_schedule: PeriodicFinalSchedule | None = None,
    delete_current_plan: bool = False,
) -> PeriodicSettlement:
    """Build the root-transaction success settlement.

    With no staged self-mutation, the next run is always the task's finish
    time plus its selected interval.  An overlay adapter may instead provide
    the exact final schedule, or request deletion for self-unregister.
    """

    if not isinstance(selection, PeriodicSelection):
        raise TypeError("selection must be a PeriodicSelection")
    finished = validate_project_second(finished_at)
    if type(delete_current_plan) is not bool:
        raise TypeError("delete_current_plan must be a boolean")
    if final_schedule is not None and not isinstance(
        final_schedule, PeriodicFinalSchedule
    ):
        raise TypeError("final_schedule must be a PeriodicFinalSchedule or None")
    if delete_current_plan:
        if final_schedule is not None:
            raise ValueError("a deleted current plan cannot have a final schedule")
        return PeriodicSettlement(
            kind=PeriodicSettlementKind.SUCCESS,
            selection=selection,
            delete_current_plan=True,
            new_schedule_version=None,
            enabled=None,
            interval_seconds=None,
            last_run_at=None,
            next_run_at=None,
            consecutive_failures=None,
            last_error=None,
        )

    schedule = final_schedule or PeriodicFinalSchedule(
        enabled=selection.enabled,
        interval_seconds=selection.interval_seconds,
        next_run_at=checked_periodic_next_run(
            finished_at=finished,
            interval_seconds=selection.interval_seconds,
        ),
    )
    return PeriodicSettlement(
        kind=PeriodicSettlementKind.SUCCESS,
        selection=selection,
        delete_current_plan=False,
        new_schedule_version=checked_next_schedule_version(selection.schedule_version),
        enabled=schedule.enabled,
        interval_seconds=schedule.interval_seconds,
        last_run_at=finished,
        next_run_at=schedule.next_run_at,
        consecutive_failures=0,
        last_error=None,
    )


def build_failure_periodic_settlement(
    selection: PeriodicSelection,
    *,
    finished_at: int,
    last_error: str,
) -> PeriodicSettlement:
    """Build the independent short-transaction CAS after root rollback.

    Staged helper mutations are intentionally absent: failure uses only the
    frozen selection, increments the observation count, and schedules the same
    interval from ``finished_at``.
    """

    if not isinstance(selection, PeriodicSelection):
        raise TypeError("selection must be a PeriodicSelection")
    finished = validate_project_second(finished_at)
    error = _bounded_last_error(last_error)
    return PeriodicSettlement(
        kind=PeriodicSettlementKind.FAILURE,
        selection=selection,
        delete_current_plan=False,
        new_schedule_version=checked_next_schedule_version(selection.schedule_version),
        enabled=selection.enabled,
        interval_seconds=selection.interval_seconds,
        last_run_at=finished,
        next_run_at=checked_periodic_next_run(
            finished_at=finished,
            interval_seconds=selection.interval_seconds,
        ),
        consecutive_failures=saturating_increment_nonnegative_signed_int16(
            selection.consecutive_failures,
            label="consecutive_failures",
        ),
        last_error=error,
    )


@dataclass(frozen=True, slots=True)
class PeriodicPlanReadback:
    """A successful fresh read; ``row=None`` means the plan is absent."""

    row: PeriodicPlanSnapshot | None

    def __post_init__(self) -> None:
        if self.row is not None and not isinstance(self.row, PeriodicPlanSnapshot):
            raise TypeError("row must be a PeriodicPlanSnapshot or None")


class PeriodicRecoveryAction(str, Enum):
    COMMITTED = "committed"
    # RETRY reuses the same immutable selection and token while its reservation
    # remains held.  It does not create a new logical operation identity.
    RETRY = "retry"
    ROW_ABSENT = "row_absent"
    INVALIDATED = "invalidated"
    BLOCKED = "blocked"


def classify_periodic_readback(
    selection: PeriodicSelection,
    readback: PeriodicPlanReadback | None,
) -> PeriodicRecoveryAction:
    """Classify crash or COMMIT-acknowledgement-unknown recovery.

    ``None`` means the database cannot currently provide an authoritative
    answer and therefore retains the process-local reservation.  A successful
    read with no row terminates the old selection without retrying it.
    """

    if not isinstance(selection, PeriodicSelection):
        raise TypeError("selection must be a PeriodicSelection")
    if readback is None:
        return PeriodicRecoveryAction.BLOCKED
    if not isinstance(readback, PeriodicPlanReadback):
        raise TypeError("readback must be a PeriodicPlanReadback or None")
    current = readback.row
    if current is None:
        return PeriodicRecoveryAction.ROW_ABSENT
    if current.last_settlement_token == selection.settlement_token:
        return PeriodicRecoveryAction.COMMITTED
    if periodic_baseline_matches(selection, current):
        return PeriodicRecoveryAction.RETRY
    return PeriodicRecoveryAction.INVALIDATED


class PeriodicCoordinatorState:
    """One leader's disposable set of plan-ID reservations."""

    def __init__(self, *, token_factory: Callable[[], UUID] = uuid4) -> None:
        if not callable(token_factory):
            raise TypeError("token_factory must be callable")
        self._token_factory = token_factory
        self._reservations: dict[int, PeriodicSelection] = {}
        self._reserved_tokens: set[UUID] = set()

    @property
    def reserved_plan_ids(self) -> tuple[int, ...]:
        return tuple(sorted(self._reservations))

    def reservation_for(self, plan_id: int) -> PeriodicSelection | None:
        return self._reservations.get(_signed_int32(plan_id, label="plan_id"))

    def reserve_due(
        self,
        candidates: Iterable[PeriodicPlanSnapshot],
        *,
        database_now: int,
        max_new: int | None = None,
    ) -> tuple[PeriodicSelection, ...]:
        """Reserve enabled due rows from one strictly ascending ID scan.

        The caller's query must already exclude plans whose owner package is
        not active.  ``max_new`` is ordinary dispatch capacity, not a package
        quota, and ``None`` means all due rows in this scan batch.
        """

        now = validate_project_second(database_now)
        if max_new is not None:
            if isinstance(max_new, bool) or not isinstance(max_new, int):
                raise TypeError("max_new must be an integer or None")
            if max_new < 0:
                raise ValueError("max_new must be non-negative")

        rows = tuple(candidates)
        previous_id: int | None = None
        for row in rows:
            if not isinstance(row, PeriodicPlanSnapshot):
                raise TypeError("candidates must contain PeriodicPlanSnapshot")
            if previous_id is not None and row.plan_id <= previous_id:
                raise ValueError("candidate plan IDs must be strictly ascending")
            previous_id = row.plan_id

        selected: list[PeriodicSelection] = []
        selected_tokens: set[UUID] = set()
        for row in rows:
            if max_new is not None and len(selected) >= max_new:
                break
            if (
                not row.enabled
                or row.next_run_at > now
                or row.plan_id in self._reservations
            ):
                continue
            token = _settlement_token(self._token_factory())
            if (
                token == row.last_settlement_token
                or token in self._reserved_tokens
                or token in selected_tokens
            ):
                raise RuntimeError("token_factory reused a settlement token")
            selection = PeriodicSelection.from_snapshot(
                row,
                settlement_token=token,
            )
            selected_tokens.add(token)
            selected.append(selection)
        for selection in selected:
            self._reservations[selection.plan_id] = selection
        self._reserved_tokens.update(selected_tokens)
        return tuple(selected)

    def release(self, selection: PeriodicSelection) -> None:
        """Release only the exact dispatch currently reserved for this plan."""

        if not isinstance(selection, PeriodicSelection):
            raise TypeError("selection must be a PeriodicSelection")
        current = self._reservations.get(selection.plan_id)
        if current != selection:
            raise RuntimeError("selection is stale or foreign to this coordinator")
        self._reservations.pop(selection.plan_id)
        self._reserved_tokens.remove(selection.settlement_token)


__all__ = [
    "PeriodicCoordinatorState",
    "PeriodicFinalSchedule",
    "PeriodicPlanReadback",
    "PeriodicPlanSnapshot",
    "PeriodicRecoveryAction",
    "PeriodicScheduleOverflow",
    "PeriodicScheduleVersionOverflow",
    "PeriodicSelection",
    "PeriodicSettlement",
    "PeriodicSettlementKind",
    "build_failure_periodic_settlement",
    "build_success_periodic_settlement",
    "checked_next_schedule_version",
    "checked_periodic_next_run",
    "classify_periodic_readback",
    "periodic_baseline_matches",
    "selection_is_current_and_due",
]
