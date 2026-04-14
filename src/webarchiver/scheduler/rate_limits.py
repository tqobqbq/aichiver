from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta


@dataclass(slots=True)
class RateLimitWindow:
    limit: int
    interval_seconds: int
    count: int = 0
    window_started_at: datetime | None = None

    def allow(self, now: datetime | None = None) -> bool:
        now = now or datetime.now(UTC)
        if self.window_started_at is None or now - self.window_started_at >= timedelta(seconds=self.interval_seconds):
            self.window_started_at = now
            self.count = 0
        if self.count >= self.limit:
            return False
        self.count += 1
        return True
