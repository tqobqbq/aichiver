"""PostgreSQL-coordinated fixed-window admission for outbound requests."""

from __future__ import annotations

import math
import time
from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from aichiver.db.apex_identity import intern_apex_ids
from aichiver.db.models import ApexRateLimitPolicy, ApexRateLimitWindow

_QUOTA_LOCK_NAMESPACE = 0x41515054


class RateLimitUnavailable(RuntimeError):
    """The global admission decision could not be settled with certainty."""


def window_usage(
    db: Session, apex_id: int | None, defaults: tuple[tuple[int, int], ...],
) -> tuple[datetime, bool, list[tuple[int, int, datetime | None, int]]]:
    """Read the effective windows, with missing or expired usage normalized to zero."""
    # A single read observes the effective policy and all windows at the same
    # database statement time. A synthetic scope keeps the empty/default case.
    scope = sa.select(sa.literal(apex_id, sa.Integer).label("apex_id")).subquery()
    policy, table = ApexRateLimitPolicy, ApexRateLimitWindow
    rows = db.execute(sa.select(
        sa.func.statement_timestamp(), policy.windows,
        table.duration_seconds, table.window_ends_at, table.used_cost,
    ).select_from(scope)
        .outerjoin(policy, policy.apex_domain_id == scope.c.apex_id)
        .outerjoin(table, table.apex_domain_id == scope.c.apex_id)).all()
    now, override = rows[0][:2]
    active = {
        duration: (ends_at, used)
        for _, _, duration, ends_at, used in rows
        if ends_at is not None and ends_at > now
    }
    return now, override is not None, [
        (duration, capacity, *active.get(duration, (None, 0)))
        for duration, capacity in (defaults if override is None else override)
    ]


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
                apex_id = intern_apex_ids(db, [apex_hostname])[apex_hostname]
                db.execute(sa.text("SELECT pg_advisory_xact_lock(:namespace, :apex_id)"),
                           {"namespace": _QUOTA_LOCK_NAMESPACE, "apex_id": apex_id})
                now, _, usage = window_usage(db, apex_id, self.windows)
                table = ApexRateLimitWindow
                charges = []
                blocked_until = None
                for duration, capacity, ends_at, count in usage:
                    if ends_at is None:
                        ends_at = now + timedelta(seconds=duration)
                    if count + cost > capacity:
                        blocked_until = ends_at if blocked_until is None else max(blocked_until, ends_at)
                    charges.append({
                        "apex_domain_id": apex_id, "duration_seconds": duration,
                        "window_ends_at": ends_at, "used_cost": count + cost,
                    })
                if blocked_until is not None:
                    return max(0.0, (blocked_until - now).total_seconds())
                statement = insert(table).values(charges)
                db.execute(statement.on_conflict_do_update(
                    index_elements=[table.apex_domain_id, table.duration_seconds],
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


__all__ = ["PostgresApexThrottle", "RateLimitUnavailable", "window_usage"]
