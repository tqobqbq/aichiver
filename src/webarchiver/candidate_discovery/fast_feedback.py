from __future__ import annotations

import random
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from threading import RLock

from webarchiver.candidate_discovery.config import UrlFilterPolicy
from webarchiver.candidate_discovery.fast_feedback_policy import (
    FastFeedbackProbabilitySnapshot,
    static_probability_snapshot,
)
from webarchiver.candidate_discovery.types import FastFeedbackClass, UrlCandidate


_HARD_PRIORITY = (
    FastFeedbackClass.EXISTING_UNFETCHED,
    FastFeedbackClass.NEW,
    FastFeedbackClass.EXISTING_FETCHED,
)


@dataclass(frozen=True, slots=True)
class FastFeedbackDecision:
    candidate: UrlCandidate | None
    reason: str
    priority_class: FastFeedbackClass | None
    eligible_counts: tuple[tuple[FastFeedbackClass, int], ...]
    probability: float | None
    policy_generation: int

    def as_dict(self) -> dict[str, object]:
        return {
            "profile": "hard-priority-fast-feedback-decision-v1",
            "reason": self.reason,
            "priority_class": self.priority_class.value if self.priority_class else None,
            "eligible_counts": {key.value: count for key, count in self.eligible_counts},
            "probability": self.probability,
            "policy_generation": self.policy_generation,
            "candidate_url_id": self.candidate.url_id if self.candidate is not None else None,
            "published": self.reason == "published",
        }


def fast_feedback_weight(candidate: UrlCandidate, *, policy: UrlFilterPolicy) -> float:
    """Reservoir weight for one admitted candidate.

    Floor 1.0 keeps probabilistically-admitted low-score URLs reachable. With
    uncertainty weighting on (graft P4, default off), the weight is scaled by
    ``1 + uncertainty/100`` so the fixed per-page training budget skews toward
    the candidates the model is least sure about (active learning)."""
    weight = max(1.0, float(candidate.score.priority_score))
    if policy.fast_feedback_uncertainty_weighting:
        weight *= 1.0 + max(0, candidate.score.uncertainty_score) / 100.0
    return weight


def choose_fast_feedback(
    admitted: Iterable[UrlCandidate],
    *,
    policy: UrlFilterPolicy,
    rng: random.Random,
    probabilities: FastFeedbackProbabilitySnapshot | None = None,
) -> FastFeedbackDecision:
    """Choose from the highest non-empty eligible history class, without fallback.

    The selected class gets one probability draw. A failed draw ends the page's
    feedback decision; lower classes are never consulted. Within the winning
    class, k=1 weighted reservoir sampling preserves bounded exploration.
    """
    snapshot = probabilities or static_probability_snapshot(
        policy.fast_feedback_probabilities
    )
    groups = {target_class: [] for target_class in _HARD_PRIORITY}
    for candidate in admitted:
        url_id = candidate.url_id
        if (
            not candidate.accepted
            or not isinstance(url_id, int)
            or isinstance(url_id, bool)
            or url_id <= 0
            or not candidate.score.feature_vector
            or candidate.source_selector != "a[href]"
            or candidate.fast_feedback_class not in groups
        ):
            continue
        groups[candidate.fast_feedback_class].append(candidate)
    counts = tuple((target_class, len(groups[target_class])) for target_class in _HARD_PRIORITY)
    priority_class = next(
        (target_class for target_class in _HARD_PRIORITY if groups[target_class]),
        None,
    )
    if priority_class is None:
        return FastFeedbackDecision(None, "no_eligible", None, counts, None, snapshot.generation)

    probability = snapshot.probability_for(priority_class)
    if rng.random() >= probability:
        return FastFeedbackDecision(
            None,
            "probability_rejected",
            priority_class,
            counts,
            probability,
            snapshot.generation,
        )

    selected: UrlCandidate | None = None
    total = 0.0
    for candidate in groups[priority_class]:
        weight = fast_feedback_weight(candidate, policy=policy)
        total += weight
        if rng.random() < weight / total:
            selected = candidate
    return FastFeedbackDecision(
        selected,
        "selected",
        priority_class,
        counts,
        probability,
        snapshot.generation,
    )


class FastFeedbackLane:
    """Process-local jump-the-queue lane of url ids awaiting a fast fetch.

    Volatile by design: on crash the ids survive in `urls` and are fetched
    through the normal queue later, just without training.
    """

    def __init__(self, *, capacity: int = 256) -> None:
        self._capacity = capacity
        self._tickets: deque[FastFeedbackTicket] = deque()
        self._members: set[int] = set()
        self._lock = RLock()

    def push(
        self,
        url_id: int,
        *,
        prepare: Callable[[], int | None] | None = None,
    ) -> bool:
        """Publish one ticket after its optional payload is ready.

        ``prepare`` runs while the lane reservation is held and returns the
        pending-cache attempt token.  Keeping that token beside the queue id
        lets every terminal drop remove exactly the snapshot that published
        the notification.
        """
        with self._lock:
            if url_id in self._members or len(self._tickets) >= self._capacity:
                return False
            attempt_id = prepare() if prepare is not None else None
            if prepare is not None and (
                not isinstance(attempt_id, int)
                or isinstance(attempt_id, bool)
                or attempt_id < 1
            ):
                return False
            self._tickets.append(FastFeedbackTicket(url_id, attempt_id))
            self._members.add(url_id)
            return True

    def requeue(self, ticket: FastFeedbackTicket) -> bool:
        """Put an unprocessed ticket back without changing its token."""

        with self._lock:
            if ticket.url_id in self._members or len(self._tickets) >= self._capacity:
                return False
            self._tickets.append(ticket)
            self._members.add(ticket.url_id)
            return True

    def pop_ticket(self) -> FastFeedbackTicket | None:
        with self._lock:
            if not self._tickets:
                return None
            ticket = self._tickets.popleft()
            self._members.discard(ticket.url_id)
            return ticket

    def pop(self) -> int | None:
        """Pop a URL id for callers that do not need the attempt token."""

        ticket = self.pop_ticket()
        return ticket.url_id if ticket is not None else None

    def size(self) -> int:
        with self._lock:
            return len(self._tickets)

    def clear(
        self,
        *,
        clear_callback: Callable[[], None] | None = None,
    ) -> tuple[FastFeedbackTicket, ...]:
        """Clear queued tickets and optionally clear coupled state atomically.

        The callback runs while the lane lock is held.  Publication acquires
        the lane lock before preparing its pending snapshot, so a reset using
        this hook cannot leave a newly published ticket without its snapshot.
        """
        with self._lock:
            tickets = tuple(self._tickets)
            self._tickets.clear()
            self._members.clear()
            if clear_callback is not None:
                clear_callback()
            return tickets


@dataclass(frozen=True, slots=True)
class FastFeedbackTicket:
    url_id: int
    attempt_id: int | None = None


FAST_LANE = FastFeedbackLane()
