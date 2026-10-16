"""PostgreSQL-coordinated fixed-window admission for outbound requests."""

from __future__ import annotations

import math
import time
from datetime import timedelta

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from aichiver.db.models import ApexRateLimitPolicy, ApexRateLimitWindow


class RateLimitUnavailable(RuntimeError):
    """The global admission decision could not be settled with certainty."""


class PostgresApexThrottle:
    """Cross-process fixed-window limiter settled in one short transaction.

    Every reservation serializes one apex with a transaction-scoped advisory
    lock, and PostgreSQL's clock defines expiry. A denied request writes
    nothing; an allowed one charges every window before COMMIT.
    """

    def __init__(
        self, *, engine: Engine, windows: tuple[tuple[int, int], ...], lock_timeout_seconds: float = 5.0,
    ) -> None:
        self.engine = engine
        self.windows = windows
        self.lock_timeout_ms = max(1, math.ceil(lock_timeout_seconds * 1000.0))

    def reserve(self, apex_hostname: str, *, cost: int, deadline_monotonic: float | None = None) -> float | None:
        """Charge ``cost`` to every window, or return seconds until all could admit it."""

        try:
            with Session(bind=self.engine) as db:
                timeout = f"{self._timeout_ms(deadline_monotonic)}ms"
                db.execute(
                    sa.text("SELECT set_config('lock_timeout', :timeout, true), set_config('statement_timeout', :timeout, true)"),
                    {"timeout": timeout},
                )
                db.execute(sa.text("SELECT pg_advisory_xact_lock(hashtextextended(:apex, 0))"), {"apex": apex_hostname})
                now = db.scalar(sa.select(sa.func.clock_timestamp()))
                table = ApexRateLimitWindow
                used = {
                    row.duration_seconds: (row.window_ends_at, row.used_cost)
                    for row in db.execute(
                        sa.select(table.duration_seconds, table.window_ends_at, table.used_cost)
                        .where(table.apex_hostname == apex_hostname)
                    )
                }
                charges = []
                blocked_until = None
                override = db.scalar(sa.select(ApexRateLimitPolicy.windows).where(
                    ApexRateLimitPolicy.apex_hostname == apex_hostname,
                ))
                for duration, capacity in self.windows if override is None else override:
                    ends_at, count = used.get(duration, (None, 0))
                    if ends_at is None or ends_at <= now:
                        ends_at, count = now + timedelta(seconds=duration), 0
                    if count + cost > capacity:
                        blocked_until = ends_at if blocked_until is None else max(blocked_until, ends_at)
                    charges.append({
                        "apex_hostname": apex_hostname, "duration_seconds": duration,
                        "window_ends_at": ends_at, "used_cost": count + cost,
                    })
                if blocked_until is not None:
                    return max(0.0, (blocked_until - now).total_seconds())
                statement = insert(table).values(charges)
                db.execute(statement.on_conflict_do_update(
                    index_elements=[table.apex_hostname, table.duration_seconds],
                    set_={"window_ends_at": statement.excluded.window_ends_at, "used_cost": statement.excluded.used_cost},
                ))
                self._timeout_ms(deadline_monotonic)
                db.commit()
                return None
        except RateLimitUnavailable:
            raise
        except Exception as exc:
            raise RateLimitUnavailable("global rate-limit reservation could not be settled") from exc

    def _timeout_ms(self, deadline_monotonic: float | None) -> int:
        if deadline_monotonic is None:
            return self.lock_timeout_ms
        remaining = deadline_monotonic - time.monotonic()
        if remaining <= 0:
            raise RateLimitUnavailable("rate-limit deadline exceeded")
        return max(1, min(self.lock_timeout_ms, math.ceil(remaining * 1000.0)))


__all__ = ["PostgresApexThrottle", "RateLimitUnavailable"]
