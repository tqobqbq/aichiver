"""Per-apex fixed-window request admission.

``ApexThrottle`` is the bounded in-memory implementation retained for tests and
explicit embedding. Production callers obtain the PostgreSQL-backed global
implementation from :func:`apex_throttle`.

Each admission policy is an AND of fixed windows expressed as
``(duration_seconds, capacity)``.  One operation has a positive integer
``cost``. A non-consuming :meth:`peek` tests ``count + cost <= capacity`` in
every window; :meth:`reserve` performs the same test and, only when all windows
allow it, adds ``cost`` to every counter atomically under one re-entrant lock.

Expired windows are interpreted as count zero while deciding.  Their stored
state is replaced only when the *entire* policy allows the request.  A denied
reservation therefore changes no window counter or end time; touching the LRU
and denial metrics is the only mutation.
"""

from __future__ import annotations

import math
import os
import time
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from threading import RLock
from typing import Protocol

from webarchiver.capture.contracts import RateLimitDecision, RateLimitWindowStatus
from webarchiver.capture.request_cost import validate_request_cost
from webarchiver.route_packages.execution_context import ExecutionFence
from webarchiver.route_packages.gates import DataTransactionFence
from webarchiver.settings import get_settings


RateLimitWindow = tuple[float, int]
RateLimitWindows = tuple[RateLimitWindow, ...]


class Throttle(Protocol):
    def peek(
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
SQLITE_RATE_LIMIT_EVALUATION_ENV = "WEBARCHIVER_SITE_AI_SQLITE_EVALUATION"

# Conservative platform defaults. Fixed windows intentionally allow bursts;
# operators may replace this tuple through Settings.
DEFAULT_RATE_LIMIT_WINDOWS: RateLimitWindows = (
    (30.0, 30),
    (3600.0, 500),
    (86400.0, 1500),
)
DEFAULT_RATE_LIMIT_LRU_ENTRIES = 100_000
DEFAULT_RATE_LIMIT_MAX_WINDOWS_PER_POLICY = 16
DEFAULT_RATE_LIMIT_MAX_DURATIONS_PER_APEX = 32


@dataclass(frozen=True, slots=True)
class _WindowSpec:
    duration_ns: int
    limit: int

    @property
    def duration_seconds(self) -> float:
        return self.duration_ns / 1_000_000_000.0


@dataclass(frozen=True, slots=True)
class _WindowState:
    end_ns: int
    count: int


@dataclass(slots=True)
class _ApexState:
    # Duration is the window identity. Capacities are supplied by the current
    # caller, so a stricter/looser script override shares the existing count
    # instead of resetting the apex by changing configuration.
    windows: dict[int, _WindowState]


class RateLimitDeferred(RuntimeError):
    """A top-level request attempt was deferred by an exhausted window.

    ``sent_count`` records earlier top-level transport attempts that already
    started in the same logical capture.  It is normally zero, but can be
    positive when an escalation ladder is denied before a later tier.
    """

    def __init__(self, decision: RateLimitDecision, sent_count: int = 0) -> None:
        if isinstance(sent_count, bool) or not isinstance(sent_count, int) or sent_count < 0:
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


class ApexThrottle:
    """Thread-safe, bounded, process-local fixed-window limiter."""

    def __init__(
        self,
        *,
        windows: Sequence[RateLimitWindow] = DEFAULT_RATE_LIMIT_WINDOWS,
        max_entries: int = DEFAULT_RATE_LIMIT_LRU_ENTRIES,
        max_windows_per_policy: int = DEFAULT_RATE_LIMIT_MAX_WINDOWS_PER_POLICY,
        max_durations_per_apex: int = DEFAULT_RATE_LIMIT_MAX_DURATIONS_PER_APEX,
        clock=time.monotonic,
    ) -> None:
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries < 1:
            raise ValueError("rate-limit max_entries must be an integer >= 1")
        if (
            isinstance(max_windows_per_policy, bool)
            or not isinstance(max_windows_per_policy, int)
            or max_windows_per_policy < 1
        ):
            raise ValueError("max_windows_per_policy must be an integer >= 1")
        if (
            isinstance(max_durations_per_apex, bool)
            or not isinstance(max_durations_per_apex, int)
            or max_durations_per_apex < 1
        ):
            raise ValueError("max_durations_per_apex must be an integer >= 1")
        self.max_windows_per_policy = max_windows_per_policy
        self.max_durations_per_apex = max_durations_per_apex
        self.default_windows = _normalize_windows(
            windows,
            max_windows=max_windows_per_policy,
        )
        if len(self.default_windows) > max_durations_per_apex:
            raise ValueError(
                "default rate-limit policy exceeds max_durations_per_apex"
            )
        self.max_entries = max_entries
        self._clock = clock
        self._lock = RLock()
        self._states: OrderedDict[int | str, _ApexState] = OrderedDict()
        self._allowed_count = 0
        self._denied_count = 0
        self._peek_count = 0
        self._eviction_count = 0

    def peek(
        self,
        apex_id: int | str,
        windows: Sequence[RateLimitWindow] | None = None,
        *,
        cost: int = 1,
        execution_scope: ExecutionFence | None = None,
        parent_data_transaction_fence: DataTransactionFence | None = None,
        deadline_monotonic: float | None = None,
    ) -> RateLimitDecision:
        """Return eligibility for ``cost`` units without consuming them."""

        del execution_scope, parent_data_transaction_fence, deadline_monotonic
        key = _validate_apex_key(apex_id)
        normalized_cost = validate_request_cost(cost)
        specs = _effective_window_specs(
            self.default_windows,
            windows,
            max_windows=self.max_windows_per_policy,
        )
        _validate_cost_fits_policy(normalized_cost, specs)
        with self._lock:
            now_ns = _clock_ns(self._clock)
            self._peek_count += 1
            state = self._states.get(key)
            if state is not None:
                self._states.move_to_end(key)
            return self._decide(
                key,
                specs,
                state,
                now_ns=now_ns,
                consume=False,
                cost=normalized_cost,
            )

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
        """Atomically consume ``cost`` units from every configured window."""

        del execution_scope, parent_data_transaction_fence, deadline_monotonic
        key = _validate_apex_key(apex_id)
        normalized_cost = validate_request_cost(cost)
        specs = _effective_window_specs(
            self.default_windows,
            windows,
            max_windows=self.max_windows_per_policy,
        )
        _validate_cost_fits_policy(normalized_cost, specs)
        with self._lock:
            now_ns = _clock_ns(self._clock)
            state = self._states.get(key)
            known_durations = set(state.windows) if state is not None else set()
            if len(known_durations | {spec.duration_ns for spec in specs}) > self.max_durations_per_apex:
                raise ValueError(
                    "rate-limit duration state for one apex exceeds "
                    f"{self.max_durations_per_apex} entries"
                )
            decision = self._decide(
                key,
                specs,
                state,
                now_ns=now_ns,
                consume=True,
                cost=normalized_cost,
            )
            if not decision.allowed:
                self._denied_count += 1
                if state is not None:
                    # User-approved exception to the no-state-change rule: a
                    # denied access may keep a hot apex resident in the LRU.
                    self._states.move_to_end(key)
                return decision

            self._allowed_count += 1
            if specs:
                if state is None:
                    state = _ApexState(windows={})
                    self._states[key] = state
                for spec in specs:
                    current = state.windows.get(spec.duration_ns)
                    if current is None or now_ns >= current.end_ns:
                        state.windows[spec.duration_ns] = _WindowState(
                            end_ns=now_ns + spec.duration_ns,
                            count=normalized_cost,
                        )
                    else:
                        state.windows[spec.duration_ns] = _WindowState(
                            end_ns=current.end_ns,
                            count=current.count + normalized_cost,
                        )
                self._states.move_to_end(key)
                self._evict_if_needed()
            return decision

    def default_window_policy(self) -> RateLimitWindows:
        """Return the limiter's default policy in public tuple form."""

        return tuple((spec.duration_seconds, spec.limit) for spec in self.default_windows)

    def _decide(
        self,
        apex_id: int | str,
        specs: tuple[_WindowSpec, ...],
        state: _ApexState | None,
        *,
        now_ns: int,
        consume: bool,
        cost: int,
    ) -> RateLimitDecision:
        observed: list[tuple[_WindowSpec, int, int | None]] = []
        blocked_until: list[int] = []
        for spec in specs:
            current = state.windows.get(spec.duration_ns) if state is not None else None
            if current is None or now_ns >= current.end_ns:
                count = 0
                end_ns = None
            else:
                count = current.count
                end_ns = current.end_ns
            observed.append((spec, count, end_ns))
            if count + cost > spec.limit:
                # A blocking window is necessarily unexpired: validated limits
                # are >= 1, while an expired window is viewed as count zero.
                blocked_until.append(end_ns or now_ns)

        allowed = not blocked_until
        statuses: list[RateLimitWindowStatus] = []
        for spec, count, end_ns in observed:
            result_count = count + cost if allowed and consume else count
            if end_ns is None:
                reset_after = spec.duration_seconds if allowed and consume else 0.0
            else:
                reset_after = max(0.0, (end_ns - now_ns) / 1_000_000_000.0)
            statuses.append(
                RateLimitWindowStatus(
                    duration_seconds=spec.duration_seconds,
                    capacity=spec.limit,
                    cost=cost,
                    count=result_count,
                    remaining=max(0, spec.limit - result_count),
                    reset_after_seconds=reset_after,
                )
            )

        retry_after = (
            max(0.0, (max(blocked_until) - now_ns) / 1_000_000_000.0)
            if blocked_until
            else 0.0
        )
        return RateLimitDecision(
            apex_id=apex_id,
            allowed=allowed,
            reserved=bool(allowed and consume),
            retry_after_seconds=retry_after,
            windows=tuple(statuses),
            cost=cost,
        )

    def _evict_if_needed(self) -> None:
        while len(self._states) > self.max_entries:
            self._states.popitem(last=False)
            self._eviction_count += 1

    def status(self) -> dict[str, object]:
        with self._lock:
            return {
                "profile": "apex-fixed-window-lru-status-v1",
                "source": "process_local_memory",
                "coordination_scope": "current_process",
                "tracked_apex_count": len(self._states),
                "max_entries": self.max_entries,
                "max_windows_per_policy": self.max_windows_per_policy,
                "max_durations_per_apex": self.max_durations_per_apex,
                "default_windows": [
                    {
                        "duration_seconds": spec.duration_seconds,
                        "capacity": spec.limit,
                    }
                    for spec in self.default_windows
                ],
                "allowed_count": self._allowed_count,
                "denied_count": self._denied_count,
                "peek_count": self._peek_count,
                "eviction_count": self._eviction_count,
            }


_THROTTLE: Throttle | None = None
_THROTTLE_LOCK = RLock()


def apex_throttle() -> Throttle:
    """Return the database-coordinated limiter singleton.

    ``configure_apex_throttle`` remains the explicit test/embedding hook for
    replacing this with the in-memory implementation.
    """

    global _THROTTLE
    with _THROTTLE_LOCK:
        if _THROTTLE is None:
            settings = get_settings()
            from webarchiver.capture.global_politeness import PostgresApexThrottle
            from webarchiver.db.session import engine

            windows = getattr(
                settings,
                "crawl_apex_rate_limit_windows",
                DEFAULT_RATE_LIMIT_WINDOWS,
            )
            sqlite_evaluation = os.environ.get(
                SQLITE_RATE_LIMIT_EVALUATION_ENV,
                "",
            ).strip().casefold() in {"1", "true", "yes", "on"}
            if sqlite_evaluation:
                _THROTTLE = ApexThrottle(
                    windows=windows,
                    max_entries=int(
                        getattr(
                            settings,
                            "crawl_apex_rate_limit_lru_entries",
                            DEFAULT_RATE_LIMIT_LRU_ENTRIES,
                        )
                    ),
                )
            else:
                _THROTTLE = PostgresApexThrottle(
                    engine=engine,
                    windows=windows,
                    lock_timeout_seconds=float(
                        getattr(
                            settings,
                            "crawl_apex_rate_limit_lock_timeout_seconds",
                            5.0,
                        )
                    ),
                )
        return _THROTTLE


def configure_apex_throttle(
    *,
    windows: Sequence[RateLimitWindow] = DEFAULT_RATE_LIMIT_WINDOWS,
    max_entries: int = DEFAULT_RATE_LIMIT_LRU_ENTRIES,
    max_windows_per_policy: int = DEFAULT_RATE_LIMIT_MAX_WINDOWS_PER_POLICY,
    max_durations_per_apex: int = DEFAULT_RATE_LIMIT_MAX_DURATIONS_PER_APEX,
    clock=time.monotonic,
) -> ApexThrottle:
    """Replace the current process singleton, primarily for tests/embedding."""

    global _THROTTLE
    with _THROTTLE_LOCK:
        _THROTTLE = ApexThrottle(
            windows=windows,
            max_entries=max_entries,
            max_windows_per_policy=max_windows_per_policy,
            max_durations_per_apex=max_durations_per_apex,
            clock=clock,
        )
        return _THROTTLE


def reset_apex_throttle() -> None:
    global _THROTTLE
    with _THROTTLE_LOCK:
        _THROTTLE = None


def _normalize_windows(
    windows: Sequence[RateLimitWindow],
    *,
    max_windows: int = DEFAULT_RATE_LIMIT_MAX_WINDOWS_PER_POLICY,
) -> tuple[_WindowSpec, ...]:
    if isinstance(windows, (str, bytes, bytearray)):
        raise TypeError("rate-limit windows must be a sequence of (duration, capacity) pairs")
    if len(windows) > max_windows:
        raise ValueError(f"rate-limit policy may contain at most {max_windows} windows")
    normalized: list[_WindowSpec] = []
    seen_durations: set[int] = set()
    for raw in windows:
        if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes, bytearray)) or len(raw) != 2:
            raise TypeError("each rate-limit window must be a (duration_seconds, capacity) pair")
        duration, capacity = raw
        if isinstance(duration, bool) or not isinstance(duration, (int, float)):
            raise TypeError("rate-limit duration must be a finite number")
        duration_float = float(duration)
        if not math.isfinite(duration_float) or duration_float <= 0:
            raise ValueError("rate-limit duration must be finite and > 0")
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 1:
            raise ValueError("rate-limit capacity must be an integer >= 1")
        duration_ns = round(duration_float * 1_000_000_000)
        if duration_ns < 1:
            raise ValueError("rate-limit duration is below monotonic clock precision")
        if duration_ns in seen_durations:
            raise ValueError("rate-limit window durations must be unique")
        seen_durations.add(duration_ns)
        normalized.append(_WindowSpec(duration_ns=duration_ns, limit=capacity))
    normalized.sort(key=lambda spec: spec.duration_ns)
    return tuple(normalized)


def _validate_apex_key(apex_id: int | str) -> int | str:
    if isinstance(apex_id, bool):
        raise ValueError("apex identity must be an integer id or canonical hostname")
    if isinstance(apex_id, int):
        if apex_id < 1:
            raise ValueError("apex_id must be an integer >= 1")
        return apex_id
    if isinstance(apex_id, str):
        value = apex_id.strip().lower().rstrip(".")
        if not value or len(value) > 255:
            raise ValueError("apex hostname must contain 1 to 255 characters")
        return value
    raise TypeError("apex identity must be an integer id or canonical hostname")


def _effective_window_specs(
    defaults: tuple[_WindowSpec, ...],
    windows: Sequence[RateLimitWindow] | None,
    *,
    max_windows: int,
) -> tuple[_WindowSpec, ...]:
    """Merge a caller policy into the mandatory platform floor.

    A new duration adds another AND-ed window. For a duration already present
    in the platform policy, only a lower capacity can take effect.
    """

    if windows is None:
        return defaults
    overrides = _normalize_windows(windows, max_windows=max_windows)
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


def _validate_cost_fits_policy(
    cost: int,
    specs: tuple[_WindowSpec, ...],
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


def _clock_ns(clock) -> int:
    value = float(clock())
    if not math.isfinite(value):
        raise ValueError("rate-limit clock returned a non-finite value")
    return round(value * 1_000_000_000)


__all__ = [
    "ApexThrottle",
    "DEFAULT_RATE_LIMIT_LRU_ENTRIES",
    "DEFAULT_RATE_LIMIT_MAX_DURATIONS_PER_APEX",
    "DEFAULT_RATE_LIMIT_MAX_WINDOWS_PER_POLICY",
    "DEFAULT_RATE_LIMIT_WINDOWS",
    "RateLimitDeferred",
    "RateLimitWindow",
    "RateLimitWindows",
    "Throttle",
    "apex_throttle",
    "configure_apex_throttle",
    "reset_apex_throttle",
    "SQLITE_RATE_LIMIT_EVALUATION_ENV",
]
