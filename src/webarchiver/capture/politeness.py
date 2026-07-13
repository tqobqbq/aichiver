"""Per-apex politeness enforced at the fetch choke point.

A process-wide singleton shared by every network path: sweep workers, nested
routed captures (previously un-throttled), and plan runs. Two rules compose:

- Serial: ``session(apex)`` holds one in-flight capture per apex for the
  duration of one orchestrator run — the ApexSessionState read-modify-write
  critical section. Nested same-apex captures are sequential within a thread
  (the parent's fetch returns before the child's begins), so a plain
  blocking slot suffices; no re-entrancy bookkeeping is needed.
- Pacing: ``wait_turn``/``stamp`` space the actual network sends by a
  minimum interval + jitter, including retries inside the escalation ladder.

Keys are apex hostnames, so pacing needs no DB row and applies uniformly in
trial sandboxes. CrawlPool uses ``would_admit`` as a dispatch peek only —
ownership lives entirely at the fetch site.
"""

from __future__ import annotations

import random
import time
from contextlib import contextmanager
from threading import Condition, Lock

from webarchiver.settings import get_settings


class ApexThrottle:
    def __init__(
        self,
        *,
        min_interval_seconds: float,
        jitter_seconds: float = 0.0,
        rng: random.Random | None = None,
        clock=time.monotonic,
        sleep=time.sleep,
    ) -> None:
        if min_interval_seconds < 0 or jitter_seconds < 0:
            raise ValueError("politeness intervals must be >= 0")
        self.min_interval_seconds = float(min_interval_seconds)
        self.jitter_seconds = float(jitter_seconds)
        self._rng = rng or random.Random()
        self._clock = clock
        self._sleep = sleep
        self._lock = Lock()
        self._free = Condition(self._lock)
        self._in_flight: set[str] = set()
        self._next_allowed_at: dict[str, float] = {}

    def would_admit(self, apex: str) -> bool:
        """Non-blocking dispatch peek: apex idle and past its interval."""

        with self._lock:
            return apex not in self._in_flight and self._clock() >= self._next_allowed_at.get(
                apex, 0.0
            )

    @contextmanager
    def session(self, apex: str):
        """Hold the apex's serial capture slot (blocking acquire)."""

        with self._free:
            while apex in self._in_flight:
                self._free.wait(timeout=1.0)
            self._in_flight.add(apex)
        try:
            yield self
        finally:
            with self._free:
                self._in_flight.discard(apex)
                self._free.notify_all()

    def wait_turn(self, apex: str) -> None:
        """Sleep until the apex's next send is due. Call inside session()."""

        while True:
            with self._lock:
                delay = self._next_allowed_at.get(apex, 0.0) - self._clock()
            if delay <= 0:
                return
            self._sleep(min(delay, 1.0))

    def stamp(self, apex: str) -> None:
        """A send finished: open the next politeness window for the apex."""

        now = self._clock()
        pause = self.min_interval_seconds + (
            self._rng.uniform(0.0, self.jitter_seconds) if self.jitter_seconds else 0.0
        )
        with self._lock:
            self._next_allowed_at[apex] = now + pause
            if len(self._next_allowed_at) > 100_000:
                self._next_allowed_at = {
                    apex_key: due for apex_key, due in self._next_allowed_at.items() if due > now
                }

    def status(self) -> dict[str, object]:
        with self._lock:
            return {
                "profile": "apex-throttle-status-v1",
                "source": "process_local_memory",
                "in_flight_count": len(self._in_flight),
                "tracked_apex_count": len(self._next_allowed_at),
                "min_interval_seconds": self.min_interval_seconds,
                "jitter_seconds": self.jitter_seconds,
            }


_THROTTLE: ApexThrottle | None = None
_THROTTLE_LOCK = Lock()


def apex_throttle() -> ApexThrottle:
    """The process-wide throttle, built lazily from settings."""

    global _THROTTLE
    with _THROTTLE_LOCK:
        if _THROTTLE is None:
            settings = get_settings()
            _THROTTLE = ApexThrottle(
                min_interval_seconds=settings.crawl_apex_min_interval_seconds,
                jitter_seconds=settings.crawl_apex_interval_jitter_seconds,
            )
        return _THROTTLE


def configure_apex_throttle(
    *, min_interval_seconds: float, jitter_seconds: float = 0.0
) -> ApexThrottle:
    """Replace the singleton (CLI flags, tests). Intervals apply process-wide."""

    global _THROTTLE
    with _THROTTLE_LOCK:
        _THROTTLE = ApexThrottle(
            min_interval_seconds=min_interval_seconds, jitter_seconds=jitter_seconds
        )
        return _THROTTLE


def reset_apex_throttle() -> None:
    global _THROTTLE
    with _THROTTLE_LOCK:
        _THROTTLE = None


__all__ = ["ApexThrottle", "apex_throttle", "configure_apex_throttle", "reset_apex_throttle"]
