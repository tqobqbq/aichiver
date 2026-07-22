"""Proxy pool over ``proxy_endpoints``.

An apex is pinned to one proxy (sticky) for cookie/session consistency; on a
failure the orchestrator rotates to the next-best endpoint and the failed one
goes into cooldown. Selection is deterministic — healthy first, then weight,
then least-recently-used — so it spreads load and is trivial to test. The pool
is inert unless ``proxy_pool_enabled`` is set and endpoints exist.

Selection reads a process-local, short-TTL cache of plain candidate values
(design §7: never ORM instances) and touches no rows — LRU ordering lives in
the cache, like all politeness state (§6). The pool's mutations (success,
failure) update both the row and the cached candidate; a cooldown outlives
cache rebuilds until its absolute deadline, even if the surrounding capture
transaction rolls back. Row-side failure counters share the capture
transaction and may be lost with it — stats, not politeness. Operator edits
(new/disabled/dead endpoints) propagate within one TTL.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from threading import RLock

from sqlalchemy.orm import Session

from webarchiver.capture.escalation.session import ApexSessionState
from webarchiver.db.models import ProxyEndpoint
from webarchiver.settings import Settings, get_settings

_HEALTH_RANK = {"healthy": 0, "unknown": 1, "degraded": 2}
_EPOCH = datetime.min.replace(tzinfo=UTC)

_TTL_SECONDS = 30.0
_CACHE: dict[int, "ProxyCandidate"] = {}
_CACHE_EXPIRES_AT = 0.0
_LOCK = RLock()
_now = time.monotonic


@dataclass(frozen=True, slots=True)
class ProxyCandidate:
    """Selection view of one endpoint — plain values, safe to cache."""

    id: int
    proxy_url: str
    weight: int
    health: str
    cooldown_until: datetime | None
    last_used_at: datetime | None


def proxy_endpoint_cache_info() -> dict[str, object]:
    with _LOCK:
        return {
            "profile": "webarchiver-proxy-endpoint-cache-v1",
            "scope": "single_process_memory",
            "ttl_seconds": _TTL_SECONDS,
            "cached_entries": len(_CACHE),
        }


def clear_proxy_endpoint_cache() -> None:
    global _CACHE_EXPIRES_AT
    with _LOCK:
        _CACHE.clear()
        _CACHE_EXPIRES_AT = 0.0


class ProxyPool:
    def __init__(self, db: Session, settings: Settings | None = None) -> None:
        self.db = db
        self.settings = settings or get_settings()

    def select_for_apex(self, state: ApexSessionState, *, now: datetime | None = None) -> ProxyCandidate | None:
        if not self.settings.proxy_pool_enabled:
            return None
        now = _as_utc(now or datetime.now(UTC))
        assert now is not None
        available = self._available(now)
        if not available:
            return None
        sticky = next((row for row in available if row.id == state.sticky_proxy_id), None)
        chosen = sticky or self._best(available)
        return self._pin(state, chosen, now)

    def rotate(self, state: ApexSessionState, *, exclude_id: int | None, now: datetime | None = None) -> ProxyCandidate | None:
        if not self.settings.proxy_pool_enabled:
            return None
        now = _as_utc(now or datetime.now(UTC))
        assert now is not None
        available = [row for row in self._available(now) if row.id != exclude_id]
        if not available:
            state.sticky_proxy_id = None
            return None
        return self._pin(state, self._best(available), now)

    def report_success(self, proxy_id: int | None, *, now: datetime | None = None) -> None:
        row = self._row(proxy_id)
        if row is None:
            return
        row.success_count += 1
        row.health = "healthy"
        row.cooldown_until = None
        row.last_used_at = _as_utc(now or datetime.now(UTC))
        _update_cached(row.id, health="healthy", cooldown_until=None, last_used_at=row.last_used_at)

    def report_failure(self, proxy_id: int | None, *, now: datetime | None = None) -> None:
        row = self._row(proxy_id)
        if row is None:
            return
        now = _as_utc(now or datetime.now(UTC))
        assert now is not None
        row.failure_count += 1
        row.last_failed_at = now
        row.health = "degraded"
        row.cooldown_until = now + timedelta(seconds=self.settings.proxy_cooldown_seconds)
        _update_cached(row.id, health="degraded", cooldown_until=row.cooldown_until)

    # --- internals --------------------------------------------------------

    def _available(self, now: datetime) -> list[ProxyCandidate]:
        now = _as_utc(now)
        assert now is not None
        return [
            candidate
            for candidate in self._candidates()
            if candidate.health != "dead"
            and (candidate.cooldown_until is None or candidate.cooldown_until <= now)
        ]

    def _candidates(self) -> list[ProxyCandidate]:
        global _CACHE_EXPIRES_AT
        with _LOCK:
            if _CACHE_EXPIRES_AT > _now():
                return list(_CACHE.values())
        rows = (
            self.db.query(ProxyEndpoint)
            .filter(
                ProxyEndpoint.enabled.is_(True),
                ProxyEndpoint.is_deleted.is_(False),
                ProxyEndpoint.health != "dead",
            )
            .all()
        )
        candidates = {
            row.id: ProxyCandidate(
                id=row.id,
                proxy_url=row.proxy_url,
                weight=row.weight,
                health=row.health,
                # SQLite round-trips timezone-aware columns as naive values.
                # Normalize at the cache boundary so concurrent route calls
                # never compare persisted naive timestamps with UTC clock
                # values or process-local cooldown state.
                cooldown_until=_as_utc(row.cooldown_until),
                last_used_at=_as_utc(row.last_used_at),
            )
            for row in rows
        }
        with _LOCK:
            for proxy_id, candidate in candidates.items():
                # Politeness state is process memory (§6): a cooldown reported
                # in-session must survive a rebuild that reads older committed
                # rows, until its absolute deadline passes.
                cached = _CACHE.get(proxy_id)
                if cached is not None and _later(cached.cooldown_until, candidate.cooldown_until):
                    candidates[proxy_id] = replace(candidate, cooldown_until=cached.cooldown_until)
            _CACHE.clear()
            _CACHE.update(candidates)
            _CACHE_EXPIRES_AT = _now() + _TTL_SECONDS
            return list(_CACHE.values())

    @staticmethod
    def _best(rows: list[ProxyCandidate]) -> ProxyCandidate:
        return sorted(
            rows,
            key=lambda row: (_HEALTH_RANK.get(row.health, 1), -row.weight, row.last_used_at or _EPOCH, row.id),
        )[0]

    def _pin(self, state: ApexSessionState, candidate: ProxyCandidate, now: datetime) -> ProxyCandidate:
        state.sticky_proxy_id = candidate.id
        # LRU ordering is process memory only; the row's last_used_at is
        # stamped on completion (report_success), not per selection.
        return _update_cached(candidate.id, last_used_at=now) or replace(candidate, last_used_at=now)

    def _row(self, proxy_id: int | None) -> ProxyEndpoint | None:
        if proxy_id is None:
            return None
        return self.db.query(ProxyEndpoint).filter(ProxyEndpoint.id == proxy_id).one_or_none()


def _update_cached(proxy_id: int, **changes: object) -> ProxyCandidate | None:
    with _LOCK:
        cached = _CACHE.get(proxy_id)
        if cached is None:
            return None
        updated = replace(cached, **changes)
        _CACHE[proxy_id] = updated
        return updated


def _later(left: datetime | None, right: datetime | None) -> bool:
    left = _as_utc(left)
    right = _as_utc(right)
    if left is None:
        return False
    return right is None or left > right


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def build_proxy_pool_status(db: Session, settings: Settings | None = None, *, now: datetime | None = None) -> dict[str, object]:
    settings = settings or get_settings()
    now = _as_utc(now or datetime.now(UTC))
    assert now is not None
    base = db.query(ProxyEndpoint).filter(ProxyEndpoint.is_deleted.is_(False))
    total_count = base.count()
    enabled_count = base.filter(ProxyEndpoint.enabled.is_(True)).count()
    dead_count = base.filter(ProxyEndpoint.health == "dead").count()
    cooldown_count = base.filter(ProxyEndpoint.cooldown_until > now).count()
    available_count = base.filter(
        ProxyEndpoint.enabled.is_(True),
        ProxyEndpoint.health != "dead",
        (ProxyEndpoint.cooldown_until.is_(None)) | (ProxyEndpoint.cooldown_until <= now),
    ).count()
    if not settings.proxy_pool_enabled:
        status = "disabled"
        reason = "proxy_pool_disabled"
    elif available_count > 0:
        status = "ready"
        reason = None
    else:
        status = "not_ready" if enabled_count == 0 else "degraded"
        reason = "no_enabled_proxy_endpoints" if enabled_count == 0 else "no_available_proxy_endpoints"
    return {
        "profile": "webarchiver-proxy-pool-status-v1",
        "status": status,
        "reason": reason,
        "enabled": settings.proxy_pool_enabled,
        "total_count": total_count,
        "enabled_count": enabled_count,
        "available_count": available_count,
        "cooldown_count": cooldown_count,
        "dead_count": dead_count,
        "cooldown_seconds": settings.proxy_cooldown_seconds,
    }
