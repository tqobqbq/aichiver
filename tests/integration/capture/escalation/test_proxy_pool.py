from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

import aichiver.capture.escalation.proxy_pool as proxy_pool_module
from aichiver.capture.escalation.proxy_pool import (
    ProxyPool,
    build_proxy_pool_status,
)
from aichiver.capture.escalation.session import ApexSessionState
from aichiver.db.models import ProxyEndpoint
from aichiver.settings import Settings


@pytest.fixture()
def db(postgres_session: Session) -> Session:
    return postgres_session


@pytest.fixture(autouse=True)
def _isolate_proxy_pool_cache() -> None:
    def clear() -> None:
        with proxy_pool_module._LOCK:
            proxy_pool_module._CACHE.clear()
            proxy_pool_module._CACHE_EXPIRES_AT = 0.0

    clear()
    try:
        yield
    finally:
        clear()


def _enabled_settings():
    return Settings(proxy_pool_enabled=True, proxy_cooldown_seconds=300.0)


def _seed(db: Session, *specs) -> None:
    for url, weight in specs:
        db.add(ProxyEndpoint(proxy_url=url, weight=weight))
    db.flush()


def test_pool_disabled_returns_none(db: Session) -> None:
    try:
        _seed(db, ("http://p1", 100))
        pool = ProxyPool(db, Settings(proxy_pool_enabled=False))
        assert pool.select_for_apex(ApexSessionState(apex_domain_id=1)) is None
    finally:
        db.rollback()


def test_select_pins_sticky_proxy(db: Session) -> None:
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
        db.rollback()


def test_rotate_excludes_failed_proxy(db: Session) -> None:
    try:
        _seed(db, ("http://p1", 100), ("http://p2", 90))
        pool = ProxyPool(db, _enabled_settings())
        state = ApexSessionState(apex_domain_id=1)
        first = pool.select_for_apex(state)
        rotated = pool.rotate(state, exclude_id=first.id)
        assert rotated is not None and rotated.id != first.id
        assert state.sticky_proxy_id == rotated.id
    finally:
        db.rollback()


def test_failure_sets_cooldown_and_excludes_until_expiry(db: Session) -> None:
    try:
        _seed(db, ("http://p1", 100))
        pool = ProxyPool(db, _enabled_settings())
        state = ApexSessionState(apex_domain_id=1)
        proxy = pool.select_for_apex(state)
        now = datetime(2026, 8, 10, tzinfo=UTC)
        pool.report_failure(proxy.id, now=now)
        assert db.query(ProxyEndpoint).one().health == "degraded"
        # within cooldown -> unavailable
        assert pool.select_for_apex(ApexSessionState(apex_domain_id=2), now=now + timedelta(seconds=10)) is None
        # after cooldown -> available again
        assert pool.select_for_apex(ApexSessionState(apex_domain_id=3), now=now + timedelta(seconds=400)) is not None
    finally:
        db.rollback()


def test_rotate_without_alternative_preserves_sticky_route_for_retry(
    db: Session,
) -> None:
    try:
        _seed(db, ("http://p1", 100))
        now = datetime(2026, 8, 10, tzinfo=UTC)
        pool = ProxyPool(db, _enabled_settings())
        state = ApexSessionState(apex_domain_id=1)
        proxy = pool.select_for_apex(state, now=now)
        assert proxy is not None
        pool.report_failure(proxy.id, now=now)

        assert pool.rotate(state, exclude_id=proxy.id, now=now) is None
        assert state.sticky_proxy_id == proxy.id
    finally:
        db.rollback()


def test_enabled_empty_pool_is_not_a_temporary_cooldown(db: Session) -> None:
    try:
        pool = ProxyPool(db, _enabled_settings())
        assert pool.select_for_apex(ApexSessionState(apex_domain_id=1)) is None
        assert pool.select_for_capture(
            ApexSessionState(apex_domain_id=2)
        ).disposition == "direct"
    finally:
        db.rollback()


def test_capture_selection_returns_one_deferred_snapshot(db: Session) -> None:
    try:
        _seed(db, ("http://p1", 100))
        now = datetime(2026, 8, 10, tzinfo=UTC)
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
        db.rollback()


def test_success_clears_cooldown_and_marks_healthy(db: Session) -> None:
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
        db.rollback()


def test_dead_proxy_is_never_selected(db: Session) -> None:
    try:
        db.add(ProxyEndpoint(proxy_url="http://dead", weight=100, health="dead"))
        db.add(ProxyEndpoint(proxy_url="http://ok", weight=10, health="healthy"))
        db.flush()
        pool = ProxyPool(db, _enabled_settings())
        chosen = pool.select_for_apex(ApexSessionState(apex_domain_id=1))
        assert chosen.proxy_url == "http://ok"
    finally:
        db.rollback()


def test_proxy_pool_status_reports_operational_state(db: Session) -> None:
    try:
        db.add_all(
            [
                ProxyEndpoint(proxy_url="http://p1", weight=100, health="healthy"),
                ProxyEndpoint(proxy_url="http://p2", weight=90, health="degraded"),
                ProxyEndpoint(proxy_url="http://p3", weight=80, health="dead"),
            ]
        )
        db.flush()

        enabled = build_proxy_pool_status(db, Settings(proxy_pool_enabled=True), now=datetime(2026, 8, 10, tzinfo=UTC))
        disabled = build_proxy_pool_status(db, Settings(proxy_pool_enabled=False), now=datetime(2026, 8, 10, tzinfo=UTC))

        assert enabled["status"] == "ready"
        assert enabled["total_count"] == 3
        assert enabled["available_count"] == 2
        assert enabled["dead_count"] == 1
        assert disabled["status"] == "disabled"
        assert disabled["reason"] == "proxy_pool_disabled"
    finally:
        db.rollback()


def test_selection_uses_cached_candidates_within_ttl(db: Session) -> None:
    try:
        _seed(db, ("http://p1", 100))
        pool = ProxyPool(db, _enabled_settings())
        assert pool.select_for_apex(ApexSessionState(apex_domain_id=1)) is not None

        # a brand-new endpoint is invisible until the TTL refresh...
        _seed(db, ("http://p2", 999))
        chosen = pool.select_for_apex(ApexSessionState(apex_domain_id=2))
        assert chosen.proxy_url == "http://p1"

        # ...but appears after the cache is cleared (TTL expiry equivalent)
        proxy_pool_module._CACHE_EXPIRES_AT = 0.0
        rediscovered = pool.select_for_apex(ApexSessionState(apex_domain_id=3))
        assert rediscovered.proxy_url == "http://p2"
    finally:
        db.rollback()


def test_own_failure_cooldown_bypasses_cache_staleness(db: Session) -> None:
    """The pool's own mutations update cached candidates immediately."""
    try:
        _seed(db, ("http://p1", 100))
        pool = ProxyPool(db, _enabled_settings())
        now = datetime(2026, 8, 10, tzinfo=UTC)
        proxy = pool.select_for_apex(ApexSessionState(apex_domain_id=1), now=now)
        pool.report_failure(proxy.id, now=now)
        # same-process selection sees the cooldown without waiting out the TTL
        assert pool.select_for_apex(ApexSessionState(apex_domain_id=2), now=now + timedelta(seconds=10)) is None
    finally:
        db.rollback()


def test_naive_clock_input_is_normalized_before_cooldown_comparison(
    db: Session,
) -> None:
    """Caller-provided datetimes remain safe regardless of timezone metadata."""

    _seed(db, ("http://p1", 100))
    aware_now = datetime(2026, 8, 10, tzinfo=UTC)
    pool = ProxyPool(db, _enabled_settings())
    proxy = pool.select_for_apex(ApexSessionState(apex_domain_id=1), now=aware_now)
    assert proxy is not None
    pool.report_failure(proxy.id, now=aware_now)

    naive_utc = datetime(2026, 8, 10, 0, 0, 10)
    assert pool.select_for_apex(
        ApexSessionState(apex_domain_id=2),
        now=naive_utc,
    ) is None
