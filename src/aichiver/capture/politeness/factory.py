"""Explicit construction of the configured outbound throttle backend."""

from __future__ import annotations

from threading import RLock

from sqlalchemy.engine import Engine

from aichiver.capture.politeness.contracts import RateLimitWindow, Throttle
from aichiver.capture.politeness.postgres import PostgresApexThrottle
from aichiver.settings import get_settings


_THROTTLE: Throttle | None = None
_THROTTLE_LOCK = RLock()


def build_postgres_apex_throttle(
    *,
    engine: Engine,
    windows: tuple[RateLimitWindow, ...],
    lock_timeout_seconds: float,
) -> PostgresApexThrottle:
    """Construct the selected backend from explicit composition inputs."""

    return PostgresApexThrottle(
        engine=engine,
        windows=windows,
        lock_timeout_seconds=lock_timeout_seconds,
    )


def apex_throttle() -> Throttle:
    """Return the explicitly selected PostgreSQL throttle singleton."""

    global _THROTTLE
    with _THROTTLE_LOCK:
        if _THROTTLE is None:
            from aichiver.db.session import engine

            settings = get_settings()
            _THROTTLE = build_postgres_apex_throttle(
                engine=engine,
                windows=settings.crawl_apex_rate_limit_windows,
                lock_timeout_seconds=(
                    settings.crawl_apex_rate_limit_lock_timeout_seconds
                ),
            )
        return _THROTTLE


__all__ = [
    "apex_throttle",
    "build_postgres_apex_throttle",
]
