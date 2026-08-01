"""PostgreSQL-coordinated fixed-window admission for outbound requests."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime, timedelta
from threading import Lock
from urllib.parse import urlsplit

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.engine import Engine

from webarchiver.capture.politeness import (
    DEFAULT_RATE_LIMIT_MAX_WINDOWS_PER_POLICY,
    DEFAULT_RATE_LIMIT_WINDOWS,
    RateLimitWindow,
    RateLimitWindows,
    _WindowSpec,
    _effective_window_specs,
    _normalize_windows,
    _validate_apex_key,
    _validate_cost_fits_policy,
)
from webarchiver.capture.request_cost import validate_request_cost
from webarchiver.db.model_site_ai import ApexDomain, ApexRateLimitWindow
from webarchiver.db.session import authorize_global_rate_limit_write
from webarchiver.scheduler.domain_identity import extract_apex_domain
from webarchiver.script_runtime.contracts import (
    RateLimitDecision,
    RateLimitWindowStatus,
)


_PUBLIC_METADATA = sa.MetaData()
_PUBLIC_APEX_DOMAINS = ApexDomain.__table__.to_metadata(
    _PUBLIC_METADATA,
    schema="public",
)
_PUBLIC_RATE_LIMIT_WINDOWS = ApexRateLimitWindow.__table__.to_metadata(
    _PUBLIC_METADATA,
    schema="public",
)


class RateLimitUnavailable(RuntimeError):
    """The global admission decision could not be settled with certainty."""


def canonical_apex_hostname(url: str) -> str:
    """Return the same canonical apex hostname used by persisted URL identity."""

    try:
        parts = urlsplit(str(url).strip())
        _ = parts.port
    except (TypeError, ValueError) as exc:
        raise ValueError("rate limiting requires a valid HTTP(S) URL") from exc
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        raise ValueError("rate limiting requires a valid HTTP(S) URL")
    apex = extract_apex_domain(url)
    if not apex:
        raise ValueError("rate limiting could not derive an apex hostname")
    normalized = _validate_apex_key(apex)
    if not isinstance(normalized, str):  # pragma: no cover - helper invariant
        raise RuntimeError("canonical apex hostname normalization failed")
    return normalized


class PostgresApexThrottle:
    """Cross-process fixed-window limiter settled in one short transaction.

    Every operation serializes one canonical apex with a transaction-scoped
    advisory lock. PostgreSQL's database clock defines expiry. A denied
    decision performs no table writes, while an allowed reservation upserts
    every effective AND-ed window before the transaction commits.
    """

    def __init__(
        self,
        *,
        engine: Engine,
        windows: Sequence[RateLimitWindow] = DEFAULT_RATE_LIMIT_WINDOWS,
        max_windows_per_policy: int = DEFAULT_RATE_LIMIT_MAX_WINDOWS_PER_POLICY,
        lock_timeout_seconds: float = 5.0,
    ) -> None:
        if (
            isinstance(max_windows_per_policy, bool)
            or not isinstance(max_windows_per_policy, int)
            or max_windows_per_policy < 1
        ):
            raise ValueError("max_windows_per_policy must be an integer >= 1")
        timeout = float(lock_timeout_seconds)
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("rate-limit lock timeout must be finite and > 0")
        self.engine = engine
        self.max_windows_per_policy = max_windows_per_policy
        self.default_windows = _normalize_windows(
            windows,
            max_windows=max_windows_per_policy,
        )
        _validate_postgres_precision(self.default_windows)
        self.lock_timeout_ms = max(1, math.ceil(timeout * 1000.0))
        self._metrics_lock = Lock()
        self._allowed_count = 0
        self._denied_count = 0
        self._peek_count = 0
        self._error_count = 0

    def default_window_policy(self) -> RateLimitWindows:
        return tuple(
            (spec.duration_seconds, spec.limit) for spec in self.default_windows
        )

    def peek(
        self,
        apex_id: int | str,
        windows: Sequence[RateLimitWindow] | None = None,
        *,
        cost: int = 1,
    ) -> RateLimitDecision:
        return self._admit(apex_id, windows, cost=cost, consume=False)

    def would_admit(
        self,
        apex_id: int | str,
        windows: Sequence[RateLimitWindow] | None = None,
        *,
        cost: int = 1,
    ) -> bool:
        return self.peek(apex_id, windows, cost=cost).allowed

    def reserve(
        self,
        apex_id: int | str,
        windows: Sequence[RateLimitWindow] | None = None,
        *,
        cost: int = 1,
    ) -> RateLimitDecision:
        return self._admit(apex_id, windows, cost=cost, consume=True)

    def _admit(
        self,
        apex_id: int | str,
        windows: Sequence[RateLimitWindow] | None,
        *,
        cost: int,
        consume: bool,
    ) -> RateLimitDecision:
        identity = _validate_apex_key(apex_id)
        normalized_cost = validate_request_cost(cost)
        specs = _effective_window_specs(
            self.default_windows,
            windows,
            max_windows=self.max_windows_per_policy,
        )
        _validate_postgres_precision(specs)
        _validate_cost_fits_policy(normalized_cost, specs)

        if self.engine.dialect.name != "postgresql":
            self._note_error()
            raise RateLimitUnavailable(
                "global rate limiting requires a PostgreSQL database"
            )

        try:
            with self.engine.begin() as connection:
                connection.execute(
                    sa.text(
                        "SELECT set_config('lock_timeout', :timeout, true), "
                        "set_config('statement_timeout', :timeout, true)"
                    ),
                    {"timeout": f"{self.lock_timeout_ms}ms"},
                )
                hostname = self._resolve_hostname(connection, identity)
                connection.execute(
                    sa.text(
                        "SELECT pg_advisory_xact_lock("
                        "hashtextextended(:apex_hostname, 0))"
                    ),
                    {"apex_hostname": hostname},
                )
                now = connection.execute(
                    sa.text("SELECT clock_timestamp()")
                ).scalar_one()
                rows = self._read_windows(connection, hostname, specs)
                decision, updates = _database_decision(
                    hostname,
                    specs,
                    rows,
                    now=now,
                    cost=normalized_cost,
                    consume=consume,
                )
                if updates:
                    self._upsert_windows(connection, updates)
        except RateLimitUnavailable:
            self._note_error()
            raise
        except Exception as exc:
            self._note_error()
            raise RateLimitUnavailable(
                "global rate-limit reservation could not be settled"
            ) from exc

        with self._metrics_lock:
            if not consume:
                self._peek_count += 1
            elif decision.allowed:
                self._allowed_count += 1
            else:
                self._denied_count += 1
        return decision

    @staticmethod
    def _resolve_hostname(connection, identity: int | str) -> str:
        if isinstance(identity, str):
            return identity
        hostname = connection.execute(
            sa.select(_PUBLIC_APEX_DOMAINS.c.apex_hostname).where(
                _PUBLIC_APEX_DOMAINS.c.id == identity
            )
        ).scalar_one_or_none()
        if hostname is None:
            raise RateLimitUnavailable("rate-limit apex identity does not exist")
        normalized = _validate_apex_key(str(hostname))
        if not isinstance(normalized, str):  # pragma: no cover - helper invariant
            raise RuntimeError("stored apex hostname normalization failed")
        return normalized

    @staticmethod
    def _read_windows(
        connection,
        hostname: str,
        specs: tuple[_WindowSpec, ...],
    ) -> dict[int, tuple[datetime, datetime, int]]:
        if not specs:
            return {}
        table = _PUBLIC_RATE_LIMIT_WINDOWS
        result = connection.execute(
            sa.select(
                table.c.duration_ns,
                table.c.window_started_at,
                table.c.window_ends_at,
                table.c.used_cost,
            ).where(
                table.c.apex_hostname == hostname,
                table.c.duration_ns.in_([spec.duration_ns for spec in specs]),
            )
        )
        return {
            int(row.duration_ns): (
                row.window_started_at,
                row.window_ends_at,
                int(row.used_cost),
            )
            for row in result
        }

    @staticmethod
    def _upsert_windows(connection, updates: list[dict[str, object]]) -> None:
        table = _PUBLIC_RATE_LIMIT_WINDOWS
        statement = postgresql_insert(table).values(updates)
        statement = statement.on_conflict_do_update(
            index_elements=[table.c.apex_hostname, table.c.duration_ns],
            set_={
                "window_started_at": statement.excluded.window_started_at,
                "window_ends_at": statement.excluded.window_ends_at,
                "used_cost": statement.excluded.used_cost,
            },
        )
        with authorize_global_rate_limit_write():
            connection.execute(statement)

    def _note_error(self) -> None:
        with self._metrics_lock:
            self._error_count += 1

    def status(self) -> dict[str, object]:
        with self._metrics_lock:
            return {
                "profile": "apex-fixed-window-postgres-status-v1",
                "source": "postgresql_database",
                "coordination_scope": "all_platform_processes",
                "clock_source": "postgresql_clock_timestamp",
                "lock_timeout_ms": self.lock_timeout_ms,
                "default_windows": [
                    {
                        "duration_seconds": spec.duration_seconds,
                        "capacity": spec.limit,
                    }
                    for spec in self.default_windows
                ],
                "observed_allowed_count": self._allowed_count,
                "observed_denied_count": self._denied_count,
                "observed_peek_count": self._peek_count,
                "observed_error_count": self._error_count,
            }


def _database_decision(
    hostname: str,
    specs: tuple[_WindowSpec, ...],
    rows: dict[int, tuple[datetime, datetime, int]],
    *,
    now: datetime,
    cost: int,
    consume: bool,
) -> tuple[RateLimitDecision, list[dict[str, object]]]:
    observed: list[tuple[_WindowSpec, datetime | None, int]] = []
    blocked_until: list[datetime] = []
    for spec in specs:
        current = rows.get(spec.duration_ns)
        if current is None or current[1] <= now:
            end_at = None
            count = 0
        else:
            _started_at, end_at, count = current
        observed.append((spec, end_at, count))
        if count + cost > spec.limit:
            blocked_until.append(end_at or now)

    allowed = not blocked_until
    statuses: list[RateLimitWindowStatus] = []
    updates: list[dict[str, object]] = []
    for spec, end_at, count in observed:
        result_count = count + cost if allowed and consume else count
        if end_at is None:
            reset_after = spec.duration_seconds if allowed and consume else 0.0
            result_end = now + timedelta(seconds=spec.duration_seconds)
            result_start = now
        else:
            reset_after = max(0.0, (end_at - now).total_seconds())
            result_end = end_at
            result_start = rows[spec.duration_ns][0]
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
        if allowed and consume:
            updates.append(
                {
                    "apex_hostname": hostname,
                    "duration_ns": spec.duration_ns,
                    "window_started_at": result_start,
                    "window_ends_at": result_end,
                    "used_cost": result_count,
                }
            )

    retry_after = (
        max(0.0, (max(blocked_until) - now).total_seconds())
        if blocked_until
        else 0.0
    )
    return (
        RateLimitDecision(
            apex_id=hostname,
            allowed=allowed,
            reserved=bool(allowed and consume),
            retry_after_seconds=retry_after,
            windows=tuple(statuses),
            cost=cost,
        ),
        updates,
    )


def _validate_postgres_precision(specs: tuple[_WindowSpec, ...]) -> None:
    if any(spec.duration_ns < 1_000 for spec in specs):
        raise ValueError(
            "global rate-limit duration must be at least one microsecond"
        )


__all__ = [
    "PostgresApexThrottle",
    "RateLimitUnavailable",
    "canonical_apex_hostname",
]
