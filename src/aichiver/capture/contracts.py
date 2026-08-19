"""Small value types shared by capture transports and admission policy."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RateLimitWindowStatus:
    """One fixed-window observation from an atomic cost reservation."""

    duration_seconds: float
    capacity: int
    cost: int
    count: int
    remaining: int
    reset_after_seconds: float


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    """Result of peeking at or reserving one per-apex request slot."""

    apex_id: int | str
    allowed: bool
    reserved: bool
    retry_after_seconds: float
    windows: tuple[RateLimitWindowStatus, ...] = ()
    cost: int = 1


__all__ = [
    "RateLimitDecision",
    "RateLimitWindowStatus",
]
