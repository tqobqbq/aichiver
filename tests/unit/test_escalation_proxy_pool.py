from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.capture.escalation.proxy_pool import ProxyPool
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
        # after cooldown -> available again
        assert pool.select_for_apex(ApexSessionState(apex_domain_id=3), now=now + timedelta(seconds=400)) is not None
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
