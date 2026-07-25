from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.capture.escalation import proxy_pool as proxy_pool_module
from webarchiver.capture.escalation.proxy_pool import (
    ProxyPool,
    build_proxy_pool_status,
    clear_proxy_endpoint_cache,
    proxy_endpoint_cache_info,
)
from webarchiver.capture.escalation.session import ApexSessionState
from webarchiver.db.models import ProxyEndpoint
from webarchiver.db.session import Base
from webarchiver.settings import Settings


def _db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, future=True)(), engine


def _enabled_settings():
    return Settings(proxy_pool_enabled=True, proxy_cooldown_seconds=300.0)


def _seed(db, *specs):
    for url, weight in specs:
        db.add(ProxyEndpoint(proxy_url=url, weight=weight))
    db.flush()


def test_pool_disabled_returns_none() -> None:
    db, engine = _db()
    try:
        _seed(db, ("http://p1", 100))
        pool = ProxyPool(db, Settings(proxy_pool_enabled=False))
        assert pool.select_for_apex(ApexSessionState(apex_domain_id=1)) is None
    finally:
        db.close(); engine.dispose()


def test_select_pins_sticky_proxy() -> None:
    db, engine = _db()
    try:
        _seed(db, ("http://p1", 50), ("http://p2", 100))
        pool = ProxyPool(db, _enabled_settings())
        state = ApexSessionState(apex_domain_id=1)
        first = pool.select_for_apex(state)
        assert first.weight == 100  # higher weight ranks first
        assert state.sticky_proxy_id == first.id
        # second call reuses the same pinned proxy
        assert pool.select_for_apex(state).id == first.id
    finally:
        db.close(); engine.dispose()


def test_rotate_excludes_failed_proxy() -> None:
    db, engine = _db()
    try:
        _seed(db, ("http://p1", 100), ("http://p2", 90))
        pool = ProxyPool(db, _enabled_settings())
        state = ApexSessionState(apex_domain_id=1)
        first = pool.select_for_apex(state)
        rotated = pool.rotate(state, exclude_id=first.id)
        assert rotated is not None and rotated.id != first.id
        assert state.sticky_proxy_id == rotated.id
    finally:
        db.close(); engine.dispose()


def test_failure_sets_cooldown_and_excludes_until_expiry() -> None:
    db, engine = _db()
    try:
        _seed(db, ("http://p1", 100))
        pool = ProxyPool(db, _enabled_settings())
        state = ApexSessionState(apex_domain_id=1)
        proxy = pool.select_for_apex(state)
        now = datetime(2026, 1, 1, tzinfo=UTC)
        pool.report_failure(proxy.id, now=now)
        assert db.query(ProxyEndpoint).one().health == "degraded"
        # within cooldown -> unavailable
        assert pool.select_for_apex(ApexSessionState(apex_domain_id=2), now=now + timedelta(seconds=10)) is None
        assert pool.cooldown_retry_at(now=now + timedelta(seconds=10)) == now + timedelta(seconds=300)
        # after cooldown -> available again
        assert pool.select_for_apex(ApexSessionState(apex_domain_id=3), now=now + timedelta(seconds=400)) is not None
        assert pool.cooldown_retry_at(now=now + timedelta(seconds=400)) is None
    finally:
        db.close(); engine.dispose()


def test_rotate_without_alternative_preserves_sticky_route_for_retry() -> None:
    db, engine = _db()
    try:
        _seed(db, ("http://p1", 100))
        now = datetime(2026, 1, 1, tzinfo=UTC)
        pool = ProxyPool(db, _enabled_settings())
        state = ApexSessionState(apex_domain_id=1)
        proxy = pool.select_for_apex(state, now=now)
        assert proxy is not None
        pool.report_failure(proxy.id, now=now)

        assert pool.rotate(state, exclude_id=proxy.id, now=now) is None
        assert state.sticky_proxy_id == proxy.id
        assert pool.cooldown_retry_at(now=now) == now + timedelta(seconds=300)
    finally:
        db.close(); engine.dispose()


def test_enabled_empty_pool_is_not_a_temporary_cooldown() -> None:
    db, engine = _db()
    try:
        pool = ProxyPool(db, _enabled_settings())
        assert pool.select_for_apex(ApexSessionState(apex_domain_id=1)) is None
        assert pool.cooldown_retry_at() is None
        assert pool.select_for_capture(
            ApexSessionState(apex_domain_id=2)
        ).disposition == "direct"
    finally:
        db.close(); engine.dispose()


def test_capture_selection_returns_one_deferred_snapshot() -> None:
    db, engine = _db()
    try:
        _seed(db, ("http://p1", 100))
        now = datetime(2026, 1, 1, tzinfo=UTC)
        pool = ProxyPool(db, _enabled_settings())
        state = ApexSessionState(apex_domain_id=1)
        proxy = pool.select_for_apex(state, now=now)
        assert proxy is not None
        pool.report_failure(proxy.id, now=now)

        selection = pool.select_for_capture(
            ApexSessionState(apex_domain_id=2),
            now=now + timedelta(seconds=10),
        )
        assert selection.disposition == "deferred"
        assert selection.candidate is None
        assert selection.retry_at == now + timedelta(seconds=300)
    finally:
        db.close(); engine.dispose()


def test_success_clears_cooldown_and_marks_healthy() -> None:
    db, engine = _db()
    try:
        _seed(db, ("http://p1", 100))
        pool = ProxyPool(db, _enabled_settings())
        proxy = db.query(ProxyEndpoint).one()
        pool.report_failure(proxy.id)
        pool.report_success(proxy.id)
        refreshed = db.query(ProxyEndpoint).one()
        assert refreshed.health == "healthy"
        assert refreshed.cooldown_until is None
        assert refreshed.success_count == 1
    finally:
        db.close(); engine.dispose()


def test_dead_proxy_is_never_selected() -> None:
    db, engine = _db()
    try:
        db.add(ProxyEndpoint(proxy_url="http://dead", weight=100, health="dead"))
        db.add(ProxyEndpoint(proxy_url="http://ok", weight=10, health="healthy"))
        db.flush()
        pool = ProxyPool(db, _enabled_settings())
        chosen = pool.select_for_apex(ApexSessionState(apex_domain_id=1))
        assert chosen.proxy_url == "http://ok"
    finally:
        db.close(); engine.dispose()


def test_proxy_pool_status_reports_operational_state() -> None:
    db, engine = _db()
    try:
        db.add_all(
            [
                ProxyEndpoint(proxy_url="http://p1", weight=100, health="healthy"),
                ProxyEndpoint(proxy_url="http://p2", weight=90, health="degraded"),
                ProxyEndpoint(proxy_url="http://p3", weight=80, health="dead"),
            ]
        )
        db.flush()

        enabled = build_proxy_pool_status(db, Settings(proxy_pool_enabled=True), now=datetime(2026, 1, 1, tzinfo=UTC))
        disabled = build_proxy_pool_status(db, Settings(proxy_pool_enabled=False), now=datetime(2026, 1, 1, tzinfo=UTC))

        assert enabled["status"] == "ready"
        assert enabled["total_count"] == 3
        assert enabled["available_count"] == 2
        assert enabled["dead_count"] == 1
        assert disabled["status"] == "disabled"
        assert disabled["reason"] == "proxy_pool_disabled"
    finally:
        db.close(); engine.dispose()


def test_selection_uses_cached_candidates_within_ttl() -> None:
    db, engine = _db()
    try:
        _seed(db, ("http://p1", 100))
        pool = ProxyPool(db, _enabled_settings())
        assert pool.select_for_apex(ApexSessionState(apex_domain_id=1)) is not None
        info = proxy_endpoint_cache_info()
        assert info["profile"] == "webarchiver-proxy-endpoint-cache-v1"
        assert info["cached_entries"] == 1

        # a brand-new endpoint is invisible until the TTL refresh...
        _seed(db, ("http://p2", 999))
        chosen = pool.select_for_apex(ApexSessionState(apex_domain_id=2))
        assert chosen.proxy_url == "http://p1"

        # ...but appears after the cache is cleared (TTL expiry equivalent)
        clear_proxy_endpoint_cache()
        rediscovered = pool.select_for_apex(ApexSessionState(apex_domain_id=3))
        assert rediscovered.proxy_url == "http://p2"
    finally:
        db.close(); engine.dispose()


def test_own_failure_cooldown_bypasses_cache_staleness() -> None:
    """The pool's own mutations update cached candidates immediately."""
    db, engine = _db()
    try:
        _seed(db, ("http://p1", 100))
        pool = ProxyPool(db, _enabled_settings())
        now = datetime(2026, 1, 1, tzinfo=UTC)
        proxy = pool.select_for_apex(ApexSessionState(apex_domain_id=1), now=now)
        pool.report_failure(proxy.id, now=now)
        # same-process selection sees the cooldown without waiting out the TTL
        assert pool.select_for_apex(ApexSessionState(apex_domain_id=2), now=now + timedelta(seconds=10)) is None
    finally:
        db.close(); engine.dispose()


def test_sqlite_cache_refresh_merges_aware_cooldown_with_naive_row(monkeypatch) -> None:
    """TTL refresh must preserve an in-process cooldown across SQLite."""
    db, engine = _db()
    clock = [100.0]
    monkeypatch.setattr(proxy_pool_module, "_now", lambda: clock[0])
    clear_proxy_endpoint_cache()
    try:
        _seed(db, ("http://p1", 100))
        now = datetime(2026, 1, 1, tzinfo=UTC)
        pool = ProxyPool(db, _enabled_settings())
        proxy = pool.select_for_apex(
            ApexSessionState(apex_domain_id=1),
            now=now,
        )
        assert proxy is not None
        pool.report_failure(proxy.id, now=now)
        db.commit()
        db.expire_all()

        # Keep the aware process-local candidate, but force a TTL rebuild from
        # SQLite, whose DateTime(timezone=True) value round-trips as naive.
        clock[0] += 31.0
        assert pool.select_for_apex(
            ApexSessionState(apex_domain_id=2),
            now=now + timedelta(seconds=10),
        ) is None
    finally:
        clear_proxy_endpoint_cache()
        db.close(); engine.dispose()


def test_sqlite_datetime_round_trip_is_normalized_before_selection() -> None:
    """Persisted SQLite datetimes must compare safely with the UTC clock."""
    db, engine = _db()
    try:
        _seed(db, ("http://p1", 100), ("http://p2", 90))
        now = datetime(2026, 1, 1, tzinfo=UTC)
        rows = db.query(ProxyEndpoint).order_by(ProxyEndpoint.id.asc()).all()
        rows[0].health = "healthy"
        rows[0].cooldown_until = now + timedelta(seconds=300)
        rows[0].last_used_at = now
        rows[1].last_used_at = now + timedelta(seconds=1)
        db.commit()
        db.expire_all()
        clear_proxy_endpoint_cache()

        pool = ProxyPool(db, _enabled_settings())
        within_cooldown = pool.select_for_apex(
            ApexSessionState(apex_domain_id=1),
            now=now + timedelta(seconds=10),
        )
        assert within_cooldown is not None
        assert within_cooldown.proxy_url == "http://p2"

        clear_proxy_endpoint_cache()
        after_cooldown = pool.select_for_apex(
            ApexSessionState(apex_domain_id=2),
            now=now + timedelta(seconds=400),
        )
        assert after_cooldown is not None
        assert after_cooldown.proxy_url == "http://p1"
    finally:
        db.close(); engine.dispose()


def test_sqlite_last_used_sort_compares_against_aware_epoch() -> None:
    """Equal-rank candidates may reach the last_used_at ordering key."""
    db, engine = _db()
    clear_proxy_endpoint_cache()
    try:
        _seed(db, ("http://used", 100), ("http://never-used", 100))
        rows = db.query(ProxyEndpoint).order_by(ProxyEndpoint.id.asc()).all()
        rows[0].health = rows[1].health = "healthy"
        rows[0].last_used_at = datetime(2026, 1, 1, tzinfo=UTC)
        rows[1].last_used_at = None
        db.commit()
        db.expire_all()

        chosen = ProxyPool(db, _enabled_settings()).select_for_apex(
            ApexSessionState(apex_domain_id=1),
            now=datetime(2026, 1, 2, tzinfo=UTC),
        )
        assert chosen is not None
        assert chosen.proxy_url == "http://never-used"
    finally:
        clear_proxy_endpoint_cache()
        db.close(); engine.dispose()
