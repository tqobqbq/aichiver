"""Proxy pool over ``proxy_endpoints``.

An apex is pinned to one proxy (sticky) for cookie/session consistency; on a
failure the orchestrator rotates to the next-best endpoint and the failed one
goes into cooldown. Selection is deterministic — healthy first, then weight,
then least-recently-used — so it spreads load and is trivial to test. The pool
is inert unless ``proxy_pool_enabled`` is set and endpoints exist.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from webarchiver.capture.escalation.session import ApexSessionState
from webarchiver.db.models import ProxyEndpoint
from webarchiver.settings import Settings, get_settings

_HEALTH_RANK = {"healthy": 0, "unknown": 1, "degraded": 2}
_EPOCH = datetime.min.replace(tzinfo=UTC)


class ProxyPool:
    def __init__(self, db: Session, settings: Settings | None = None) -> None:
        self.db = db
        self.settings = settings or get_settings()

    def select_for_apex(self, state: ApexSessionState, *, now: datetime | None = None) -> ProxyEndpoint | None:
        if not self.settings.proxy_pool_enabled:
            return None
        now = now or datetime.now(UTC)
        available = self._available(now)
        if not available:
            return None
        sticky = next((row for row in available if row.id == state.sticky_proxy_id), None)
        chosen = sticky or self._best(available)
        return self._pin(state, chosen, now)

    def rotate(self, state: ApexSessionState, *, exclude_id: int | None, now: datetime | None = None) -> ProxyEndpoint | None:
        if not self.settings.proxy_pool_enabled:
            return None
        now = now or datetime.now(UTC)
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
        row.last_used_at = now or datetime.now(UTC)

    def report_failure(self, proxy_id: int | None, *, now: datetime | None = None) -> None:
        row = self._row(proxy_id)
        if row is None:
            return
        now = now or datetime.now(UTC)
        row.failure_count += 1
        row.last_failed_at = now
        row.health = "degraded"
        row.cooldown_until = now + timedelta(seconds=self.settings.proxy_cooldown_seconds)

    # --- internals --------------------------------------------------------

    def _available(self, now: datetime) -> list[ProxyEndpoint]:
        rows = (
            self.db.query(ProxyEndpoint)
            .filter(
                ProxyEndpoint.enabled.is_(True),
                ProxyEndpoint.is_deleted.is_(False),
                ProxyEndpoint.health != "dead",
            )
            .all()
        )
        return [row for row in rows if row.cooldown_until is None or row.cooldown_until <= now]

    @staticmethod
    def _best(rows: list[ProxyEndpoint]) -> ProxyEndpoint:
        return sorted(
            rows,
            key=lambda row: (_HEALTH_RANK.get(row.health, 1), -row.weight, row.last_used_at or _EPOCH, row.id),
        )[0]

    @staticmethod
    def _pin(state: ApexSessionState, row: ProxyEndpoint, now: datetime) -> ProxyEndpoint:
        state.sticky_proxy_id = row.id
        row.last_used_at = now
        return row

    def _row(self, proxy_id: int | None) -> ProxyEndpoint | None:
        if proxy_id is None:
            return None
        return self.db.query(ProxyEndpoint).filter(ProxyEndpoint.id == proxy_id).one_or_none()


def build_proxy_pool_status(db: Session, settings: Settings | None = None, *, now: datetime | None = None) -> dict[str, object]:
    settings = settings or get_settings()
    now = now or datetime.now(UTC)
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
    elif enabled_count == 0:
        status = "not_ready"
        reason = "no_enabled_proxy_endpoints"
    else:
        status = "degraded"
        reason = "no_available_proxy_endpoints"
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
