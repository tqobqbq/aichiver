from __future__ import annotations

import random
from collections import deque
from threading import RLock
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from webarchiver.candidate_discovery.config import UrlFilterPolicy
from webarchiver.candidate_discovery.types import UrlCandidate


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
) -> UrlCandidate | None:
    """Pick at most one admitted HTML candidate per page for fast-feedback training.

    k=1 weighted reservoir (Chao). The weight floor of 1.0 keeps probabilistically
    admitted low-score URLs reachable; a min-score filter here would reintroduce
    censored training, so there is none by design.
    """
    if rng.random() >= policy.fast_feedback_probability:
        return None
    selected: UrlCandidate | None = None
    total = 0.0
    for candidate in admitted:
        if candidate.url_id is None or not candidate.score.feature_vector:
            continue
        # Only extracted resource nodes are assets.  An ordinary anchor is a
        # topic candidate even when its target happens to end in ``.js`` or
        # another suffix; inspecting that URL here would leak fetch identity
        # back into the learning sample selection.
        if candidate.source_selector != "a[href]":
            continue
        weight = fast_feedback_weight(candidate, policy=policy)
        total += weight
        if rng.random() < weight / total:
            selected = candidate
    return selected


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
