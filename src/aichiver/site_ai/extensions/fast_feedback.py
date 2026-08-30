"""Bounded process-local primitives for one-hop fast feedback.

This module deliberately owns no database, worker, URL persistence, or model
instance.  The coordinator can therefore compose it with the durable frontier
without creating a second settlement or recovery path.  Tickets and frames are
lossable: every live reference is bounded by lane capacity and disappears on
release, drain, rollover, shutdown, or process restart.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, fields
from enum import Enum
import random
from threading import RLock
from typing import Protocol

from site_package_sdk import LearningPrediction

from aichiver.feedback_limits import (
    MAX_FAST_FEEDBACK_BURST,
    MAX_FAST_FEEDBACK_LANE_CAPACITY,
    MAX_FROZEN_CHILD_VALUES,
)
from aichiver.fixed_point import require_unit_interval
from aichiver.integer_limits import SIGNED_INT32_MAX
from aichiver.link_value import (
    correct_one_hop_values,
    exact_expansion_weight,
    weak_expansion_weight,
)
from aichiver.monotonic_deadline import (
    acquire_before_deadline,
    deadline_expired,
    optional_monotonic_deadline,
)


FEATURE_INDEX_LIMIT = 2**22
MAX_FEATURE_INDICES = 4_096
MAX_FAST_FEEDBACK_CANDIDATES = 1_024
_SIGNED_INT64_MAX = 2**63 - 1
_MAX_CONTRACT_TEXT_BYTES = 128


class FastFeedbackHistory(str, Enum):
    """Pre-submission durable history used by the fixed selector."""

    EXISTING_UNFETCHED = "existing_unfetched"
    NEW = "new"
    EXISTING_FETCHED = "existing_fetched"


_HISTORY_PRIORITY = {
    FastFeedbackHistory.EXISTING_UNFETCHED: 2,
    FastFeedbackHistory.NEW: 1,
    FastFeedbackHistory.EXISTING_FETCHED: 0,
}


@dataclass(frozen=True, slots=True)
class FastFeedbackCandidate:
    """One URL-free selector row identified only by its bounded batch index."""

    candidate_index: int
    history: FastFeedbackHistory

    def __post_init__(self) -> None:
        _nonnegative_int32(self.candidate_index, label="candidate_index")
        if not isinstance(self.history, FastFeedbackHistory):
            raise TypeError("history must be FastFeedbackHistory")


class FastFeedbackSelectionBranch(str, Enum):
    UNIFORM = "uniform"
    HISTORY = "history"


@dataclass(frozen=True, slots=True)
class FastFeedbackChoice:
    candidate_index: int
    history: FastFeedbackHistory
    branch: FastFeedbackSelectionBranch

    def __post_init__(self) -> None:
        FastFeedbackCandidate(self.candidate_index, self.history)
        if not isinstance(self.branch, FastFeedbackSelectionBranch):
            raise TypeError("branch must be FastFeedbackSelectionBranch")


class RandomSource(Protocol):
    def random(self) -> float: ...

    def randrange(self, stop: int) -> int: ...


def select_fast_feedback(
    candidates: Iterable[FastFeedbackCandidate],
    *,
    uniform_exploration_probability: float,
    lane_available: bool,
    rng: RandomSource | None = None,
    maximum_candidates: int = MAX_FAST_FEEDBACK_CANDIDATES,
) -> FastFeedbackChoice | None:
    """Select at most one candidate with one probability toss and reservoir k=1.

    The exploration branch samples uniformly from every candidate.  Otherwise
    only the highest non-empty history class is sampled, with the fixed order
    ``EXISTING_UNFETCHED > NEW > EXISTING_FETCHED``.  No candidate collection
    is materialized, so selector memory is constant apart from input validation.
    """

    probability = require_unit_interval(uniform_exploration_probability, label="probability")
    if type(lane_available) is not bool:
        raise TypeError("lane_available must be a boolean")
    limit = _bounded_positive_int(
        maximum_candidates,
        label="maximum_candidates",
        maximum=MAX_FAST_FEEDBACK_CANDIDATES,
    )
    if not lane_available:
        return None
    try:
        iterator = iter(candidates)
    except TypeError as exc:
        raise TypeError("candidates must be iterable") from exc
    source = random if rng is None else rng
    toss = _random_unit(source)
    explore = toss < probability

    selected: FastFeedbackCandidate | None = None
    selected_count = 0
    best_priority = -1
    previous_index = -1
    observed = 0
    for observed, candidate in enumerate(iterator, start=1):
        if observed > limit:
            raise ValueError(f"candidate batch exceeds {limit} items")
        if type(candidate) is not FastFeedbackCandidate:
            raise TypeError("selector rows must be FastFeedbackCandidate")
        if candidate.candidate_index <= previous_index:
            raise ValueError("candidate indices must be strictly increasing")
        previous_index = candidate.candidate_index

        priority = _HISTORY_PRIORITY[candidate.history]
        if explore:
            selected_count += 1
            if _randrange(source, selected_count) == 0:
                selected = candidate
            continue
        if priority > best_priority:
            best_priority = priority
            selected_count = 1
            selected = candidate
        elif priority == best_priority:
            selected_count += 1
            if _randrange(source, selected_count) == 0:
                selected = candidate

    if observed == 0 or selected is None:
        return None
    return FastFeedbackChoice(
        candidate_index=selected.candidate_index,
        history=selected.history,
        branch=(
            FastFeedbackSelectionBranch.UNIFORM
            if explore
            else FastFeedbackSelectionBranch.HISTORY
        ),
    )


@dataclass(frozen=True, slots=True)
class OneHopParentFrame:
    """Exactly one parent edge and one bounded frozen child snapshot.

    ``frozen_child_values`` contains the values required to recompute the
    parent's aggregate after replacing the selected child.  It is never a
    child expansion value and this type has no ancestor, recursive frame, or
    path-decay field.
    """

    parent_features: tuple[int, ...]
    frozen_child_values: tuple[float, ...]
    selected_index: int
    selected_was_prediction_top1: bool
    top_dominance: float
    served_expansion_prediction: LearningPrediction
    exact_after_selected: bool = False
    existing_exact_trust: float | None = None
    grounded_child_values: tuple[float, ...] = ()

    def __post_init__(self) -> None:
        _features(self.parent_features, label="parent_features")
        values = _bounded_unit_tuple(
            self.frozen_child_values,
            label="frozen_child_values",
            maximum=MAX_FROZEN_CHILD_VALUES,
        )
        if not values:
            raise ValueError("frozen_child_values must not be empty")
        if (
            type(self.selected_index) is not int
            or not 0 <= self.selected_index < len(values)
        ):
            raise ValueError("selected_index is outside frozen_child_values")
        if type(self.selected_was_prediction_top1) is not bool:
            raise TypeError("selected_was_prediction_top1 must be a boolean")
        require_unit_interval(self.top_dominance, label="top_dominance")
        _available_prediction(
            self.served_expansion_prediction,
            label="served_expansion_prediction",
        )
        if type(self.exact_after_selected) is not bool:
            raise TypeError("exact_after_selected must be a boolean")
        if self.exact_after_selected:
            if self.existing_exact_trust is None or require_unit_interval(
                self.existing_exact_trust,
                label="existing_exact_trust",
            ) <= 0.0:
                raise ValueError(
                    "exact_after_selected requires positive existing_exact_trust"
                )
        elif self.existing_exact_trust is not None:
            raise ValueError(
                "existing_exact_trust requires exact_after_selected"
            )
        grounded = _bounded_unit_tuple(
            self.grounded_child_values,
            label="grounded_child_values",
            maximum=MAX_FROZEN_CHILD_VALUES,
        )
        if any(
            float(left) < float(right)
            for left, right in zip(grounded, grounded[1:], strict=False)
        ):
            raise ValueError("grounded_child_values must be descending")

@dataclass(frozen=True, slots=True)
class FastFeedbackTicket:
    """One current direct edge plus at most one non-recursive parent frame."""

    url_id: int
    attempt_id: int
    current_features: tuple[int, ...]
    direct_prediction: LearningPrediction
    expansion_prediction: LearningPrediction
    parent_frame: OneHopParentFrame | None = None

    def __post_init__(self) -> None:
        _positive_int32(self.url_id, label="url_id")
        _positive_int64(self.attempt_id, label="attempt_id")
        _features(self.current_features, label="current_features")
        direct = _available_prediction(
            self.direct_prediction,
            label="direct_prediction",
        )
        expansion = self.expansion_prediction
        if type(expansion) is not LearningPrediction:
            raise TypeError("expansion_prediction must be LearningPrediction")
        if expansion.available and (
            direct.feature_schema_version != expansion.feature_schema_version
        ):
            raise ValueError("direct and expansion feature schemas must match")
        frame = self.parent_frame
        if frame is not None:
            if type(frame) is not OneHopParentFrame:
                raise TypeError("parent_frame must be OneHopParentFrame or None")


def build_one_hop_parent_frame(
    parent_ticket: FastFeedbackTicket,
    *,
    frozen_child_values: tuple[float, ...],
    selected_index: int,
    selected_was_prediction_top1: bool,
    top_dominance: float,
    exact_after_selected: bool = False,
    existing_exact_trust: float | None = None,
    grounded_child_values: tuple[float, ...] = (),
) -> OneHopParentFrame:
    """Build the next frame from only the current edge of ``parent_ticket``.

    Any frame already attached to ``parent_ticket`` is intentionally ignored;
    this is the construction boundary that prevents ancestor propagation.
    """

    if type(parent_ticket) is not FastFeedbackTicket:
        raise TypeError("parent_ticket must be FastFeedbackTicket")
    if not parent_ticket.expansion_prediction.available:
        raise ValueError("parent ticket has no served expansion prediction")
    return OneHopParentFrame(
        parent_features=parent_ticket.current_features,
        frozen_child_values=frozen_child_values,
        selected_index=selected_index,
        selected_was_prediction_top1=selected_was_prediction_top1,
        top_dominance=top_dominance,
        served_expansion_prediction=parent_ticket.expansion_prediction,
        exact_after_selected=exact_after_selected,
        existing_exact_trust=existing_exact_trust,
        grounded_child_values=grounded_child_values,
    )


class LanePushResult(str, Enum):
    ACCEPTED = "accepted"
    DUPLICATE = "duplicate"
    CLOSED = "closed"


class FastFeedbackReleaseReason(str, Enum):
    COMPLETED_DIRECT_ONLY = "completed_direct_only"
    COMPLETED_EXACT = "completed_exact"
    COMPLETED_WEAK = "completed_weak"
    COMPLETED_NO_UPDATE = "completed_no_update"
    INVALID_PAGE_VALUE = "invalid_page_value"
    SKIPPED = "skipped"
    DEFERRED = "deferred"
    FAILURE = "failure"
    TIMEOUT = "timeout"
    COMMIT_UNKNOWN = "commit_unknown"
    EXCLUDED = "excluded"
    ROUTE_CANCELLED = "route_cancelled"
    SHUTDOWN = "shutdown"
    ROLLOVER = "rollover"
    LEARNING_FAILURE = "learning_failure"


@dataclass(frozen=True, slots=True)
class FastFeedbackDispatch:
    """URL/attempt identity carried by shared in-flight frontier state."""

    url_id: int
    attempt_id: int

    def __post_init__(self) -> None:
        _positive_int32(self.url_id, label="url_id")
        _positive_int64(self.attempt_id, label="attempt_id")


class FastFeedbackSettlement:
    """The temporary owner after a known-COMMIT result is accepted."""

    __slots__ = ("_finish", "_ticket")

    def __init__(
        self,
        ticket: FastFeedbackTicket,
        finish: Callable[[FastFeedbackReleaseReason], None],
    ) -> None:
        if type(ticket) is not FastFeedbackTicket:
            raise TypeError("ticket must be FastFeedbackTicket")
        if not callable(finish):
            raise TypeError("finish must be callable")
        self._ticket: FastFeedbackTicket | None = ticket
        self._finish: Callable[[FastFeedbackReleaseReason], None] | None = finish

    @property
    def live(self) -> bool:
        return self._ticket is not None

    @property
    def ticket(self) -> FastFeedbackTicket:
        ticket = self._ticket
        if ticket is None:
            raise RuntimeError("fast-feedback settlement is already released")
        return ticket

    def release(
        self,
        reason: FastFeedbackReleaseReason = (
            FastFeedbackReleaseReason.COMPLETED_NO_UPDATE
        ),
    ) -> bool:
        if not isinstance(reason, FastFeedbackReleaseReason):
            raise TypeError("reason must be FastFeedbackReleaseReason")
        if self._ticket is None:
            return False
        finish = self._finish
        if finish is None:  # pragma: no cover - guarded by the owner invariant.
            raise RuntimeError("fast-feedback settlement lost its release callback")
        self._ticket = None
        self._finish = None
        finish(reason)
        return True

    def __enter__(self) -> FastFeedbackTicket:
        return self.ticket

    def __exit__(self, exc_type, exc, traceback) -> bool:
        del exc_type, traceback
        self.release(
            FastFeedbackReleaseReason.LEARNING_FAILURE
            if exc is not None
            else FastFeedbackReleaseReason.COMPLETED_NO_UPDATE
        )
        return False


_COMMITTED_LEASE_OWNER = object()


class BoundedFastFeedbackLane:
    """A bounded FIFO with operation leases and explicit ticket ownership.

    Capacity is shared by reservations, queued tickets, in-flight work, and
    learning settlements.  A reservation is bound by object identity to one
    worker operation until the parent validates a known-COMMIT private result.
    Only then can it be consumed into a ticket.  This makes the capacity check
    and claim one atomic lane operation instead of a racy status snapshot.
    """

    def __init__(self, *, capacity: int, max_burst: int) -> None:
        self.capacity = _bounded_positive_int(
            capacity,
            label="capacity",
            maximum=MAX_FAST_FEEDBACK_LANE_CAPACITY,
        )
        self.max_burst = _bounded_positive_int(
            max_burst,
            label="max_burst",
            maximum=MAX_FAST_FEEDBACK_BURST,
        )
        self._lock = RLock()
        self._queue: deque[FastFeedbackTicket] = deque()
        self._in_flight: dict[int, FastFeedbackTicket] = {}
        self._leases: dict[int, object] = {}
        self._next_lease_token = 1
        self._live_urls: dict[int, int] = {}
        self._attempt_ids: set[int] = set()
        self._settlement_count = 0
        self._settlement_frame_count = 0
        self._consecutive_fast = 0
        self._accepting = True
        self._release_counts = {
            reason: 0 for reason in FastFeedbackReleaseReason
        }

    @property
    def accepting(self) -> bool:
        with self._lock:
            return self._accepting

    @property
    def available(self) -> bool:
        """Whether one new ticket can be attempted before duplicate checks."""

        with self._lock:
            return self._accepting and self._live_count_locked() < self.capacity

    @property
    def queued_count(self) -> int:
        with self._lock:
            return len(self._queue)

    @property
    def in_flight_count(self) -> int:
        with self._lock:
            return len(self._in_flight)

    @property
    def settlement_count(self) -> int:
        with self._lock:
            return self._settlement_count

    @property
    def lease_count(self) -> int:
        with self._lock:
            return len(self._leases)

    @property
    def committed_lease_count(self) -> int:
        with self._lock:
            return sum(
                owner is _COMMITTED_LEASE_OWNER
                for owner in self._leases.values()
            )

    @property
    def live_count(self) -> int:
        with self._lock:
            return self._live_count_locked()

    @property
    def frame_live_count(self) -> int:
        with self._lock:
            active = sum(
                ticket.parent_frame is not None
                for ticket in (*self._queue, *self._in_flight.values())
            )
            return active + self._settlement_frame_count

    @property
    def consecutive_fast(self) -> int:
        with self._lock:
            return self._consecutive_fast

    @property
    def queued_url_ids(self) -> tuple[int, ...]:
        with self._lock:
            return tuple(ticket.url_id for ticket in self._queue)

    @property
    def in_flight_url_ids(self) -> tuple[int, ...]:
        with self._lock:
            return tuple(sorted(ticket.url_id for ticket in self._in_flight.values()))

    def release_counts(self) -> dict[str, int]:
        with self._lock:
            return {
                reason.value: self._release_counts[reason]
                for reason in FastFeedbackReleaseReason
            }

    def contains_url(self, url_id: int) -> bool:
        normalized = _positive_int32(url_id, label="url_id")
        with self._lock:
            return normalized in self._live_urls

    def reserve_capacity_lease(
        self,
        operation_owner: object,
        *,
        deadline: float | None = None,
    ) -> int | None:
        """Atomically claim one slot for exactly one worker operation."""

        if operation_owner is None:
            raise TypeError("operation_owner must be a private non-None object")
        normalized_deadline = optional_monotonic_deadline(deadline)
        if not acquire_before_deadline(self._lock, normalized_deadline):
            return None
        try:
            if deadline_expired(normalized_deadline):
                return None
            if not self._accepting or self._live_count_locked() >= self.capacity:
                return None
            token = self._next_lease_token
            if token > _SIGNED_INT64_MAX:
                raise RuntimeError("fast-feedback reservation identity exhausted")
            self._next_lease_token += 1
            self._leases[token] = operation_owner
            if deadline_expired(normalized_deadline):
                self._leases.pop(token)
                self._release_counts[
                    FastFeedbackReleaseReason.ROUTE_CANCELLED
                ] += 1
                return None
            return token
        finally:
            self._lock.release()

    def commit_capacity_leases(
        self,
        operation_owner: object,
        reservation_tokens: tuple[int, ...],
        *,
        deadline: float | None = None,
    ) -> bool:
        """Transfer a validated known-COMMIT operation's leases to settlement.

        The batch is all-or-nothing, so a malformed result cannot partially
        detach reservations from its operation owner.
        """

        if operation_owner is None:
            raise TypeError("operation_owner must be a private non-None object")
        tokens = _reservation_tokens(reservation_tokens)
        normalized_deadline = optional_monotonic_deadline(deadline)
        if not acquire_before_deadline(self._lock, normalized_deadline):
            return False
        try:
            if deadline_expired(normalized_deadline):
                return False
            if any(
                self._leases.get(token) is not operation_owner
                for token in tokens
            ):
                return False
            for token in tokens:
                self._leases[token] = _COMMITTED_LEASE_OWNER
            if deadline_expired(normalized_deadline):
                for token in tokens:
                    self._leases[token] = operation_owner
                return False
            return True
        finally:
            self._lock.release()

    def cancel_capacity_lease(
        self,
        operation_owner: object,
        reservation_token: int,
        *,
        reason: FastFeedbackReleaseReason = (
            FastFeedbackReleaseReason.ROUTE_CANCELLED
        ),
        deadline: float | None = None,
    ) -> bool:
        """Cancel an uncommitted lease only for its owning operation."""

        if operation_owner is None:
            raise TypeError("operation_owner must be a private non-None object")
        token = _positive_int64(reservation_token, label="reservation_token")
        if not isinstance(reason, FastFeedbackReleaseReason):
            raise TypeError("reason must be FastFeedbackReleaseReason")
        normalized_deadline = optional_monotonic_deadline(deadline)
        if not acquire_before_deadline(self._lock, normalized_deadline):
            return False
        try:
            if deadline_expired(normalized_deadline):
                return False
            current_owner = self._leases.get(token)
            if current_owner is None:
                return True
            if current_owner is not operation_owner:
                return False
            self._leases.pop(token)
            self._release_counts[reason] += 1
            return True
        finally:
            self._lock.release()

    def cancel_committed_capacity_lease(
        self,
        reservation_token: int,
        *,
        reason: FastFeedbackReleaseReason = (
            FastFeedbackReleaseReason.LEARNING_FAILURE
        ),
    ) -> bool:
        """Release a committed lease that could not be converted to a ticket."""

        token = _positive_int64(reservation_token, label="reservation_token")
        if not isinstance(reason, FastFeedbackReleaseReason):
            raise TypeError("reason must be FastFeedbackReleaseReason")
        with self._lock:
            if self._leases.get(token) is not _COMMITTED_LEASE_OWNER:
                return False
            self._leases.pop(token)
            self._release_counts[reason] += 1
            return True

    def push_reserved(
        self,
        reservation_token: int,
        ticket: FastFeedbackTicket,
        *,
        occupied_url_ids: Collection[int] = (),
    ) -> LanePushResult:
        """Atomically consume one committed lease into at most one ticket."""

        token = _positive_int64(reservation_token, label="reservation_token")
        if type(ticket) is not FastFeedbackTicket:
            raise TypeError("ticket must be FastFeedbackTicket")
        if not isinstance(occupied_url_ids, Collection):
            raise TypeError("occupied_url_ids must be a collection")
        with self._lock:
            if self._leases.get(token) is not _COMMITTED_LEASE_OWNER:
                return LanePushResult.CLOSED
            self._leases.pop(token)
            if not self._accepting:
                self._release_counts[FastFeedbackReleaseReason.ROUTE_CANCELLED] += 1
                return LanePushResult.CLOSED
            if (
                ticket.url_id in self._live_urls
                or ticket.attempt_id in self._attempt_ids
                or ticket.url_id in occupied_url_ids
            ):
                self._release_counts[FastFeedbackReleaseReason.EXCLUDED] += 1
                return LanePushResult.DUPLICATE
            if self._live_count_locked() >= self.capacity:
                # The consumed lease reserved this exact slot.  Reaching this
                # branch would mean a lane ownership invariant was violated.
                raise RuntimeError("fast-feedback reserved capacity was lost")
            self._queue.append(ticket)
            self._live_urls[ticket.url_id] = ticket.attempt_id
            self._attempt_ids.add(ticket.attempt_id)
            return LanePushResult.ACCEPTED

    def pop(self, *, ordinary_backlog: bool) -> FastFeedbackDispatch | None:
        if type(ordinary_backlog) is not bool:
            raise TypeError("ordinary_backlog must be a boolean")
        with self._lock:
            if not self._queue:
                return None
            if ordinary_backlog and self._consecutive_fast >= self.max_burst:
                return None
            ticket = self._queue.popleft()
            self._in_flight[ticket.attempt_id] = ticket
            self._consecutive_fast = min(
                self.max_burst,
                self._consecutive_fast + 1,
            )
            return FastFeedbackDispatch(ticket.url_id, ticket.attempt_id)

    def permit_retry(
        self,
        dispatch: FastFeedbackDispatch,
        *,
        ordinary_backlog: bool,
    ) -> bool:
        """Admit an owned retry through the same burst gate as a fresh pop."""

        if type(dispatch) is not FastFeedbackDispatch:
            raise TypeError("dispatch must be FastFeedbackDispatch")
        if type(ordinary_backlog) is not bool:
            raise TypeError("ordinary_backlog must be a boolean")
        with self._lock:
            ticket = self._in_flight.get(dispatch.attempt_id)
            if (
                ticket is None
                or ticket.url_id != dispatch.url_id
                or ticket.attempt_id != dispatch.attempt_id
            ):
                raise RuntimeError("fast-feedback dispatch is stale or foreign")
            if ordinary_backlog and self._consecutive_fast >= self.max_burst:
                return False
            self._consecutive_fast = min(
                self.max_burst,
                self._consecutive_fast + 1,
            )
            return True

    def note_ordinary_dispatch(self) -> None:
        with self._lock:
            self._consecutive_fast = 0

    def release_in_flight(
        self,
        dispatch: FastFeedbackDispatch,
        reason: FastFeedbackReleaseReason,
    ) -> None:
        """Release a non-trainable terminal/recovery path immediately."""

        if type(dispatch) is not FastFeedbackDispatch:
            raise TypeError("dispatch must be FastFeedbackDispatch")
        if not isinstance(reason, FastFeedbackReleaseReason):
            raise TypeError("reason must be FastFeedbackReleaseReason")
        with self._lock:
            ticket = self._take_in_flight_locked(dispatch)
            self._forget_identity_locked(ticket)
            self._release_counts[reason] += 1

    def begin_settlement(
        self,
        dispatch: FastFeedbackDispatch,
    ) -> FastFeedbackSettlement:
        """Transfer a known-COMMIT ticket to a finally-released owner."""

        if type(dispatch) is not FastFeedbackDispatch:
            raise TypeError("dispatch must be FastFeedbackDispatch")
        with self._lock:
            ticket = self._take_in_flight_locked(dispatch)
            self._settlement_count += 1
            if ticket.parent_frame is not None:
                self._settlement_frame_count += 1

        url_id = ticket.url_id
        attempt_id = ticket.attempt_id
        has_frame = ticket.parent_frame is not None

        def finish(reason: FastFeedbackReleaseReason) -> None:
            with self._lock:
                if self._settlement_count <= 0:
                    raise RuntimeError("fast-feedback settlement count underflow")
                self._settlement_count -= 1
                if has_frame:
                    if self._settlement_frame_count <= 0:
                        raise RuntimeError("fast-feedback frame count underflow")
                    self._settlement_frame_count -= 1
                self._forget_identity_values_locked(url_id, attempt_id)
                self._release_counts[reason] += 1

        return FastFeedbackSettlement(ticket, finish)

    def begin_drain(self) -> None:
        """Reject new tickets while allowing the finite current queue to drain."""

        with self._lock:
            self._accepting = False

    def clear(self, *, reason: FastFeedbackReleaseReason) -> int:
        """Release every lease/queued/in-flight owner; settlements finish later."""

        if not isinstance(reason, FastFeedbackReleaseReason):
            raise TypeError("reason must be FastFeedbackReleaseReason")
        with self._lock:
            tickets = tuple(self._queue) + tuple(self._in_flight.values())
            lease_count = len(self._leases)
            self._queue.clear()
            self._in_flight.clear()
            self._leases.clear()
            for ticket in tickets:
                self._forget_identity_locked(ticket)
                self._release_counts[reason] += 1
            self._release_counts[reason] += lease_count
            self._consecutive_fast = 0
            return len(tickets) + lease_count

    def reopen(self) -> None:
        """Open a new round only after every old owner has released."""

        with self._lock:
            if self._live_count_locked() != 0:
                raise RuntimeError("cannot reopen a live fast-feedback lane")
            self._accepting = True
            self._consecutive_fast = 0

    def _take_in_flight_locked(
        self,
        dispatch: FastFeedbackDispatch,
    ) -> FastFeedbackTicket:
        ticket = self._in_flight.get(dispatch.attempt_id)
        if (
            ticket is None
            or ticket.url_id != dispatch.url_id
            or ticket.attempt_id != dispatch.attempt_id
        ):
            raise RuntimeError("fast-feedback dispatch is stale or foreign")
        self._in_flight.pop(dispatch.attempt_id)
        return ticket

    def _forget_identity_locked(self, ticket: FastFeedbackTicket) -> None:
        self._forget_identity_values_locked(ticket.url_id, ticket.attempt_id)

    def _forget_identity_values_locked(self, url_id: int, attempt_id: int) -> None:
        if self._live_urls.get(url_id) != attempt_id:
            raise RuntimeError("fast-feedback URL ownership is inconsistent")
        if attempt_id not in self._attempt_ids:
            raise RuntimeError("fast-feedback attempt ownership is inconsistent")
        self._live_urls.pop(url_id)
        self._attempt_ids.remove(attempt_id)

    def _live_count_locked(self) -> int:
        return (
            len(self._leases)
            + len(self._queue)
            + len(self._in_flight)
            + self._settlement_count
        )


@dataclass(frozen=True, slots=True)
class DirectUpdateDecision:
    features: tuple[int, ...]
    target_value: float
    sample_weight: float
    served_prediction: LearningPrediction

    def __post_init__(self) -> None:
        _features(self.features, label="features")
        require_unit_interval(self.target_value, label="target_value")
        require_unit_interval(self.sample_weight, label="sample_weight")
        _available_prediction(
            self.served_prediction,
            label="served_prediction",
        )


def decide_direct_update(
    ticket: FastFeedbackTicket,
    *,
    completed: bool,
    known_commit: bool,
    page_value: float | None,
    page_value_trust: float,
    model_lineage: str,
    feature_schema_version: int,
    calibration_contract: str,
) -> DirectUpdateDecision | None:
    """Return a direct sample only for a valid completed known-COMMIT target."""

    if type(ticket) is not FastFeedbackTicket:
        raise TypeError("ticket must be FastFeedbackTicket")
    if type(completed) is not bool or type(known_commit) is not bool:
        raise TypeError("completed and known_commit must be booleans")
    if not completed or not known_commit or page_value is None:
        return None
    target = require_unit_interval(page_value, label="page_value")
    trust = require_unit_interval(page_value_trust, label="page_value_trust")
    if trust == 0.0 or not _prediction_contract_matches(
        ticket.direct_prediction,
        model_lineage=model_lineage,
        feature_schema_version=feature_schema_version,
        calibration_contract=calibration_contract,
    ):
        return None
    return DirectUpdateDecision(
        features=ticket.current_features,
        target_value=target,
        sample_weight=trust,
        served_prediction=ticket.direct_prediction,
    )


class OneHopSettlementKind(str, Enum):
    EXACT_UPDATE = "exact_update"
    LOWER_BOUND_TELEMETRY = "lower_bound_telemetry"
    WEAK_TOP1_UPDATE = "weak_top1_update"
    NO_UPDATE = "no_update"


@dataclass(frozen=True, slots=True)
class OneHopSettlementDecision:
    kind: OneHopSettlementKind
    features: tuple[int, ...]
    corrected_child_values: tuple[float, ...] = ()
    target_value: float | None = None
    grounded_lower_bound: float | None = None
    sample_weight: float = 0.0
    served_prediction: LearningPrediction | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, OneHopSettlementKind):
            raise TypeError("kind must be OneHopSettlementKind")
        _features(self.features, label="features")
        _bounded_unit_tuple(
            self.corrected_child_values,
            label="corrected_child_values",
            maximum=MAX_FROZEN_CHILD_VALUES,
        )
        if self.target_value is not None:
            require_unit_interval(self.target_value, label="target_value")
        if self.grounded_lower_bound is not None:
            require_unit_interval(self.grounded_lower_bound, label="grounded_lower_bound")
        require_unit_interval(self.sample_weight, label="sample_weight")
        updates = self.kind in {
            OneHopSettlementKind.EXACT_UPDATE,
            OneHopSettlementKind.WEAK_TOP1_UPDATE,
        }
        if updates != (self.target_value is not None and self.sample_weight > 0.0):
            raise ValueError("one-hop update kind requires a weighted target")
        if updates:
            _available_prediction(
                self.served_prediction,
                label="served_prediction",
            )
        elif self.served_prediction is not None:
            raise ValueError("non-update one-hop decision has no served prediction")
        if (
            self.kind is OneHopSettlementKind.LOWER_BOUND_TELEMETRY
            and self.grounded_lower_bound is None
        ):
            raise ValueError("lower-bound telemetry requires a grounded value")

    @property
    def updates_model(self) -> bool:
        return self.kind in {
            OneHopSettlementKind.EXACT_UPDATE,
            OneHopSettlementKind.WEAK_TOP1_UPDATE,
        }


def decide_immediate_exact_one_hop(
    ticket: FastFeedbackTicket,
    *,
    completed: bool,
    known_commit: bool,
    exact_value: float | None,
    label_trust: float,
    model_lineage: str,
    feature_schema_version: int,
    calibration_contract: str,
) -> OneHopSettlementDecision:
    """Decide an exact source-page E1 sample (including no-children E1=0)."""

    if type(ticket) is not FastFeedbackTicket:
        raise TypeError("ticket must be FastFeedbackTicket")
    if type(completed) is not bool or type(known_commit) is not bool:
        raise TypeError("completed and known_commit must be booleans")
    empty = OneHopSettlementDecision(
        OneHopSettlementKind.NO_UPDATE,
        ticket.current_features,
    )
    if not ticket.expansion_prediction.available:
        return empty
    if not completed or not known_commit or exact_value is None:
        return empty
    target = require_unit_interval(exact_value, label="exact_value")
    weight = exact_expansion_weight(require_unit_interval(label_trust, label="label_trust"))
    if weight == 0.0 or not _prediction_contract_matches(
        ticket.expansion_prediction,
        model_lineage=model_lineage,
        feature_schema_version=feature_schema_version,
        calibration_contract=calibration_contract,
    ):
        return empty
    return OneHopSettlementDecision(
        OneHopSettlementKind.EXACT_UPDATE,
        ticket.current_features,
        target_value=target,
        sample_weight=weight,
        served_prediction=ticket.expansion_prediction,
    )


def decide_parent_frame_one_hop(
    frame: OneHopParentFrame,
    *,
    completed: bool,
    known_commit: bool,
    observed_direct_value: float | None,
    child_page_value_trust: float,
    corrected_aggregate: float | None,
    grounded_lower_bound: float | None,
    lower_bound_saturated: bool,
    weak_expansion_scale: float,
    weak_expansion_min_weight: float,
    model_lineage: str,
    feature_schema_version: int,
    calibration_contract: str,
) -> OneHopSettlementDecision:
    """Classify exact, censored telemetry, weak-top1, or no-update settlement.

    The caller computes aggregates with the frozen policy primitive.  A
    saturated lower bound remains telemetry-only; it is never passed off as a
    scalar target when the model has no censored loss. Weak top-1 samples must
    meet the configured full sample-weight floor; exact samples do not use it.
    """

    if type(frame) is not OneHopParentFrame:
        raise TypeError("frame must be OneHopParentFrame")
    if type(completed) is not bool or type(known_commit) is not bool:
        raise TypeError("completed and known_commit must be booleans")
    if type(lower_bound_saturated) is not bool:
        raise TypeError("lower_bound_saturated must be a boolean")
    empty = OneHopSettlementDecision(
        OneHopSettlementKind.NO_UPDATE,
        frame.parent_features,
    )
    if not completed or not known_commit or observed_direct_value is None:
        return empty
    observed = require_unit_interval(observed_direct_value, label="observed_direct_value")
    child_trust = require_unit_interval(
        child_page_value_trust,
        label="child_page_value_trust",
    )
    weak_scale = require_unit_interval(weak_expansion_scale, label="weak_expansion_scale")
    weak_minimum = require_unit_interval(
        weak_expansion_min_weight,
        label="weak_expansion_min_weight",
    )
    if weak_minimum > weak_scale:
        raise ValueError(
            "weak_expansion_min_weight must not exceed weak_expansion_scale"
        )
    corrected = correct_one_hop_values(
        frame.frozen_child_values,
        frame.selected_index,
        observed,
    )
    if not _prediction_contract_matches(
        frame.served_expansion_prediction,
        model_lineage=model_lineage,
        feature_schema_version=feature_schema_version,
        calibration_contract=calibration_contract,
    ):
        return OneHopSettlementDecision(
            OneHopSettlementKind.NO_UPDATE,
            frame.parent_features,
            corrected_child_values=corrected,
        )

    if frame.exact_after_selected:
        if corrected_aggregate is None:
            raise ValueError("exact parent frame requires corrected_aggregate")
        target = require_unit_interval(corrected_aggregate, label="corrected_aggregate")
        existing_trust = frame.existing_exact_trust
        if existing_trust is None:  # pragma: no cover - frame invariant.
            raise RuntimeError("exact parent frame lost existing child trust")
        weight = exact_expansion_weight(
            existing_trust,
            child_trust,
        )
        if weight > 0.0:
            return OneHopSettlementDecision(
                OneHopSettlementKind.EXACT_UPDATE,
                frame.parent_features,
                corrected_child_values=corrected,
                target_value=target,
                sample_weight=weight,
                served_prediction=frame.served_expansion_prediction,
            )
        return OneHopSettlementDecision(
            OneHopSettlementKind.NO_UPDATE,
            frame.parent_features,
            corrected_child_values=corrected,
        )

    if lower_bound_saturated:
        if grounded_lower_bound is None:
            raise ValueError("saturated lower bound requires a grounded value")
        return OneHopSettlementDecision(
            OneHopSettlementKind.LOWER_BOUND_TELEMETRY,
            frame.parent_features,
            corrected_child_values=corrected,
            grounded_lower_bound=require_unit_interval(
                grounded_lower_bound,
                label="grounded_lower_bound",
            ),
        )

    if not frame.selected_was_prediction_top1:
        return OneHopSettlementDecision(
            OneHopSettlementKind.NO_UPDATE,
            frame.parent_features,
            corrected_child_values=corrected,
        )
    if corrected_aggregate is None:
        raise ValueError("top1 correction requires corrected_aggregate")
    target = require_unit_interval(corrected_aggregate, label="corrected_aggregate")
    weight = weak_expansion_weight(
        frame.served_expansion_prediction.trust,
        child_trust,
        frame.top_dominance,
        weak_scale,
    )
    if weight == 0.0 or weight < weak_minimum:
        return OneHopSettlementDecision(
            OneHopSettlementKind.NO_UPDATE,
            frame.parent_features,
            corrected_child_values=corrected,
        )
    return OneHopSettlementDecision(
        OneHopSettlementKind.WEAK_TOP1_UPDATE,
        frame.parent_features,
        corrected_child_values=corrected,
        target_value=target,
        sample_weight=weight,
        served_prediction=frame.served_expansion_prediction,
    )


def _features(value: object, *, label: str) -> tuple[int, ...]:
    if type(value) is not tuple:
        raise TypeError(f"{label} must be an immutable tuple")
    if len(value) > MAX_FEATURE_INDICES:
        raise ValueError(f"{label} exceeds {MAX_FEATURE_INDICES} indices")
    previous = -1
    for index in value:
        if type(index) is not int:
            raise TypeError(f"{label} indices must be exact integers")
        if not 0 <= index < FEATURE_INDEX_LIMIT:
            raise ValueError(f"{label} index is outside the feature dimension")
        if index <= previous:
            raise ValueError(f"{label} indices must be strictly increasing")
        previous = index
    return value


def _bounded_unit_tuple(
    value: object,
    *,
    label: str,
    maximum: int,
) -> tuple[float, ...]:
    if type(value) is not tuple:
        raise TypeError(f"{label} must be an immutable tuple")
    if len(value) > maximum:
        raise ValueError(f"{label} exceeds {maximum} values")
    for item in value:
        require_unit_interval(item, label=f"{label} item")
    return value  # type: ignore[return-value]


def _contract_text(value: object, *, label: str) -> str:
    if (
        type(value) is not str
        or not value
        or value != value.strip()
        or not value.isprintable()
        or len(value.encode("utf-8")) > _MAX_CONTRACT_TEXT_BYTES
    ):
        raise ValueError(
            f"{label} must be normalized printable text within "
            f"{_MAX_CONTRACT_TEXT_BYTES} bytes"
        )
    return value


def _positive_int32(value: object, *, label: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{label} must be an integer")
    if not 1 <= value <= SIGNED_INT32_MAX:
        raise ValueError(f"{label} must be in 1..{SIGNED_INT32_MAX}")
    return value


def _nonnegative_int32(value: object, *, label: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{label} must be an integer")
    if not 0 <= value <= SIGNED_INT32_MAX:
        raise ValueError(f"{label} must be in 0..{SIGNED_INT32_MAX}")
    return value


def _positive_int64(value: object, *, label: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{label} must be an integer")
    if not 1 <= value <= _SIGNED_INT64_MAX:
        raise ValueError(f"{label} must be a positive signed 64-bit integer")
    return value


def _reservation_tokens(value: object) -> tuple[int, ...]:
    if type(value) is not tuple:
        raise TypeError("reservation_tokens must be an immutable tuple")
    if len(value) > MAX_FAST_FEEDBACK_LANE_CAPACITY:
        raise ValueError("reservation_tokens exceeds the lane capacity bound")
    seen: set[int] = set()
    for item in value:
        token = _positive_int64(item, label="reservation_token")
        if token in seen:
            raise ValueError("reservation_tokens must be unique")
        seen.add(token)
    return value  # type: ignore[return-value]


def _bounded_positive_int(value: object, *, label: str, maximum: int) -> int:
    if type(value) is not int:
        raise TypeError(f"{label} must be an integer")
    if not 1 <= value <= maximum:
        raise ValueError(f"{label} must be in 1..{maximum}")
    return value


def _random_unit(source: RandomSource) -> float:
    method = getattr(source, "random", None)
    if not callable(method):
        raise TypeError("rng must define random()")
    value = method()
    result = _unit_open_right(value, label="rng.random()")
    return result


def _unit_open_right(value: object, *, label: str) -> float:
    result = require_unit_interval(value, label=label)
    if result == 1.0:
        raise ValueError(f"{label} must be in [0, 1)")
    return result


def _randrange(source: RandomSource, stop: int) -> int:
    method = getattr(source, "randrange", None)
    if not callable(method):
        raise TypeError("rng must define randrange(stop)")
    value = method(stop)
    if type(value) is not int or not 0 <= value < stop:
        raise ValueError("rng.randrange(stop) returned an invalid value")
    return value


def _available_prediction(
    value: object,
    *,
    label: str,
) -> LearningPrediction:
    if type(value) is not LearningPrediction or not value.available:
        raise ValueError(f"{label} must be an available LearningPrediction")
    return value


def _prediction_contract_matches(
    value: LearningPrediction,
    *,
    model_lineage: str,
    feature_schema_version: int,
    calibration_contract: str,
) -> bool:
    _contract_text(model_lineage, label="model_lineage")
    _positive_int32(feature_schema_version, label="feature_schema_version")
    _contract_text(calibration_contract, label="calibration_contract")
    return (
        value.model_lineage == model_lineage
        and value.feature_schema_version == feature_schema_version
        and value.calibration_contract == calibration_contract
    )


def _assert_one_hop_shape() -> None:
    forbidden = {"ancestor", "ancestors", "gamma", "parent_frame"}
    names = {field.name for field in fields(OneHopParentFrame)}
    if names & forbidden:  # pragma: no cover - import-time invariant.
        raise RuntimeError("one-hop frame accidentally gained recursive state")


_assert_one_hop_shape()


__all__ = [
    "FEATURE_INDEX_LIMIT",
    "MAX_FAST_FEEDBACK_BURST",
    "MAX_FAST_FEEDBACK_CANDIDATES",
    "MAX_FAST_FEEDBACK_LANE_CAPACITY",
    "MAX_FEATURE_INDICES",
    "MAX_FROZEN_CHILD_VALUES",
    "BoundedFastFeedbackLane",
    "DirectUpdateDecision",
    "FastFeedbackCandidate",
    "FastFeedbackChoice",
    "FastFeedbackDispatch",
    "FastFeedbackHistory",
    "FastFeedbackReleaseReason",
    "FastFeedbackSelectionBranch",
    "FastFeedbackSettlement",
    "FastFeedbackTicket",
    "LanePushResult",
    "OneHopParentFrame",
    "OneHopSettlementDecision",
    "OneHopSettlementKind",
    "build_one_hop_parent_frame",
    "decide_direct_update",
    "decide_immediate_exact_one_hop",
    "decide_parent_frame_one_hop",
    "select_fast_feedback",
]
