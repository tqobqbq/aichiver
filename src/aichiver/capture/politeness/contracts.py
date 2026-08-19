"""Transport-independent outbound throttle contracts and policy validation."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from aichiver.capture.contracts import RateLimitDecision
from aichiver.integer_limits import (
    SIGNED_INT64_MAX,
    validate_positive_signed_int32,
    validate_positive_signed_int64,
)
from aichiver.execution_gates.context import ExecutionFence
from aichiver.execution_gates.gates import DataTransactionFence


RateLimitWindow = tuple[float, int]
RateLimitWindows = tuple[RateLimitWindow, ...]


class Throttle(Protocol):
    def reserve(
        self,
        apex_id: int | str,
        windows: Sequence[RateLimitWindow] | None = None,
        *,
        cost: int = 1,
        execution_scope: ExecutionFence | None = None,
        parent_data_transaction_fence: DataTransactionFence | None = None,
        deadline_monotonic: float | None = None,
    ) -> RateLimitDecision:
        ...

    def status(self) -> dict[str, object]:
        ...


class RateLimitDeferred(RuntimeError):
    """A top-level request was deferred by an exhausted throttle window."""

    def __init__(self, decision: RateLimitDecision, sent_count: int = 0) -> None:
        if (
            isinstance(sent_count, bool)
            or not isinstance(sent_count, int)
            or sent_count < 0
        ):
            raise ValueError("sent_count must be an integer >= 0")
        self.decision = decision
        self.sent_count = sent_count
        super().__init__(
            f"apex {decision.apex_id} is rate limited for "
            f"{decision.retry_after_seconds:.6f} seconds at cost "
            f"{decision.cost} after "
            f"{sent_count} started transport attempt(s)"
        )

    def __reduce__(self):
        return (type(self), (self.decision, self.sent_count))


DEFAULT_RATE_LIMIT_WINDOWS: RateLimitWindows = (
    (30.0, 30),
    (3600.0, 500),
    (86400.0, 1500),
)
DEFAULT_RATE_LIMIT_MAX_WINDOWS_PER_POLICY = 16


@dataclass(frozen=True, slots=True)
class WindowSpec:
    duration_ns: int
    limit: int

    @property
    def duration_seconds(self) -> float:
        return self.duration_ns / 1_000_000_000.0


def normalize_windows(
    windows: Sequence[RateLimitWindow],
    *,
    max_windows: int = DEFAULT_RATE_LIMIT_MAX_WINDOWS_PER_POLICY,
) -> tuple[WindowSpec, ...]:
    if isinstance(windows, (str, bytes, bytearray)):
        raise TypeError(
            "rate-limit windows must be a sequence of (duration, capacity) pairs"
        )
    if len(windows) > max_windows:
        raise ValueError(
            f"rate-limit policy may contain at most {max_windows} windows"
        )
    normalized: list[WindowSpec] = []
    seen_durations: set[int] = set()
    for raw in windows:
        if (
            not isinstance(raw, Sequence)
            or isinstance(raw, (str, bytes, bytearray))
            or len(raw) != 2
        ):
            raise TypeError(
                "each rate-limit window must be a (duration_seconds, capacity) pair"
            )
        duration, capacity = raw
        if isinstance(duration, bool) or not isinstance(duration, (int, float)):
            raise TypeError("rate-limit duration must be a finite number")
        duration_float = float(duration)
        if not math.isfinite(duration_float) or duration_float <= 0:
            raise ValueError("rate-limit duration must be finite and > 0")
        if duration_float > SIGNED_INT64_MAX / 1_000_000_000:
            raise ValueError("rate-limit duration exceeds signed int64 nanoseconds")
        normalized_capacity = validate_positive_signed_int32(
            capacity,
            label="rate-limit capacity",
        )
        duration_ns = round(duration_float * 1_000_000_000)
        if duration_ns < 1:
            raise ValueError("rate-limit duration is below monotonic clock precision")
        if duration_ns > SIGNED_INT64_MAX:
            raise ValueError("rate-limit duration exceeds signed int64 nanoseconds")
        duration_ns = validate_positive_signed_int64(
            duration_ns,
            label="rate-limit duration in nanoseconds",
        )
        if duration_ns in seen_durations:
            raise ValueError("rate-limit window durations must be unique")
        seen_durations.add(duration_ns)
        normalized.append(
            WindowSpec(duration_ns=duration_ns, limit=normalized_capacity)
        )
    normalized.sort(key=lambda spec: spec.duration_ns)
    return tuple(normalized)


def validate_apex_key(apex_id: int | str) -> int | str:
    if isinstance(apex_id, bool):
        raise ValueError("apex identity must be an integer id or canonical hostname")
    if isinstance(apex_id, int):
        return apex_id
    if isinstance(apex_id, str):
        value = apex_id.strip().lower().rstrip(".")
        if not value or len(value) > 255:
            raise ValueError("apex hostname must contain 1 to 255 characters")
        return value
    raise TypeError("apex identity must be an integer id or canonical hostname")


def effective_window_specs(
    defaults: tuple[WindowSpec, ...],
    windows: Sequence[RateLimitWindow] | None,
    *,
    max_windows: int,
) -> tuple[WindowSpec, ...]:
    if windows is None:
        return defaults
    overrides = normalize_windows(windows, max_windows=max_windows)
    merged = {spec.duration_ns: spec for spec in defaults}
    for spec in overrides:
        current = merged.get(spec.duration_ns)
        if current is None or spec.limit < current.limit:
            merged[spec.duration_ns] = spec
    if len(merged) > max_windows:
        raise ValueError(
            f"effective rate-limit policy may contain at most {max_windows} windows"
        )
    return tuple(merged[duration] for duration in sorted(merged))


def validate_cost_fits_policy(
    cost: int,
    specs: tuple[WindowSpec, ...],
) -> None:
    undersized = [spec for spec in specs if cost > spec.limit]
    if not undersized:
        return
    windows = ", ".join(
        f"{spec.duration_seconds:g}s capacity {spec.limit}"
        for spec in undersized
    )
    raise ValueError(
        f"request cost {cost} exceeds rate-limit window capacity ({windows})"
    )


__all__ = [
    "DEFAULT_RATE_LIMIT_MAX_WINDOWS_PER_POLICY",
    "DEFAULT_RATE_LIMIT_WINDOWS",
    "RateLimitDeferred",
    "RateLimitWindow",
    "RateLimitWindows",
    "Throttle",
    "WindowSpec",
    "effective_window_specs",
    "normalize_windows",
    "validate_apex_key",
    "validate_cost_fits_policy",
]
