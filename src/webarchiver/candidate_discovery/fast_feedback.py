from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from threading import RLock


class FastFeedbackLane:
    """Process-local queue of URL ids awaiting an immediate feedback fetch."""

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
        """Publish one ticket after its optional pending payload is ready."""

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

    def size(self) -> int:
        with self._lock:
            return len(self._tickets)

    def clear(
        self,
        *,
        clear_callback: Callable[[], None] | None = None,
    ) -> tuple[FastFeedbackTicket, ...]:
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


__all__ = ["FAST_LANE", "FastFeedbackLane", "FastFeedbackTicket"]
