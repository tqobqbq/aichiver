"""Small value types shared by capture transports and admission policy."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime


class CaptureDeferred(RuntimeError):
    """Network work was intentionally deferred without recording a failure."""

    def __init__(
        self,
        *,
        reason: str,
        not_before: datetime | None = None,
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.not_before = not_before


@dataclass(frozen=True, slots=True)
class FetchResponse:
    """Transport-neutral response returned by a capture helper."""

    body: bytes
    status_code: int | None = None
    content_type: str | None = None
    cookies: tuple[Mapping[str, object], ...] = ()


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
    "CaptureDeferred",
    "FetchResponse",
    "RateLimitDecision",
    "RateLimitWindowStatus",
]
