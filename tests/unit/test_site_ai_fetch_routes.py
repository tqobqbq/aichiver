"""Contract tests for site-AI's opaque live-fetch network routes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from ipaddress import ip_address

import pytest

from webarchiver.capture.base import CaptureResult
from webarchiver.capture.escalation.proxy_pool import clear_proxy_endpoint_cache
from webarchiver.db.enums import CaptureStatus, ScriptStatus
from webarchiver.db.models import ApexDomain, CrawlerScript, GetCapture, ProxyEndpoint
from webarchiver.db.session import Base, build_session_factory
from webarchiver.settings import get_settings
from webarchiver.site_ai.tool_live_fetch import (
    AUTO_POOL_FETCH_ROUTE_ID,
    DIRECT_FETCH_ROUTE_ID,
    fetch_live_url,
    list_fetch_routes,
)
from webarchiver.site_ai.tools import SiteAiToolContext


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_LIVE_EXPLORE", "1")
    monkeypatch.setenv("WEBARCHIVER_PROXY_POOL_ENABLED", "1")
    monkeypatch.delenv("WEBARCHIVER_SITE_AI_LIVE_MAX_FETCHES", raising=False)
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_LIVE_MIN_INTERVAL_SECONDS", "0")
    get_settings.cache_clear()
    clear_proxy_endpoint_cache()
    monkeypatch.setattr(
        "webarchiver.capture.network_policy._resolve_host_addresses",
        lambda _host, _port: (ip_address("93.184.216.34"),),
    )
    engine, factory = build_session_factory(f"sqlite+pysqlite:///{tmp_path / 'routes.sqlite3'}")
    Base.metadata.create_all(engine)
    session = factory()
    session.add(CrawlerScript(id=0, script_path="baseline.py", status=ScriptStatus.ACTIVE, is_active=True))
    session.add(ApexDomain(id=1, apex_hostname="example.test"))
    endpoint = ProxyEndpoint(
        id=17,
        proxy_url="http://user:secret@127.0.0.1:10808",
        label="evaluation-only",
        health="unknown",
    )
    session.add(endpoint)
    session.commit()
    try:
        yield session, endpoint
    finally:
        session.close()
        engine.dispose()
        clear_proxy_endpoint_cache()
        get_settings.cache_clear()


def _context(db):
    session, _endpoint = db
    return SiteAiToolContext(
        db=session,
        apex_domain_id=1,
        apex_hostname="example.test",
        phase="build",
    )


def _capture(url: str, **overrides) -> CaptureResult:
    values = {
        "request_url": url,
        "final_url": url,
        "status_code": 200,
        "content_type": "text/html; charset=utf-8",
        "html": "<html><title>route</title><body>ok</body></html>",
        "raw_bytes": b"<html><title>route</title><body>ok</body></html>",
    }
    values.update(overrides)
    return CaptureResult(**values)


def test_list_routes_is_opaque_and_reports_pool_state(db):
    result = list_fetch_routes(_context(db))
    assert result["status"] == "ok"
    assert result["default_route_id"] == AUTO_POOL_FETCH_ROUTE_ID
    assert result["recommended_route_id"] == AUTO_POOL_FETCH_ROUTE_ID
    assert result["routes"][0]["route_id"] == AUTO_POOL_FETCH_ROUTE_ID
    assert result["budget"] == {"used": 0, "limit": None, "remaining": None}
    assert "Representative success can justify reusing a route" in result["probe_guidance"]
    assert "before batching" not in result["probe_guidance"]
    serialized = repr(result)
    assert "10808" not in serialized
    assert "127.0.0.1" not in serialized
    assert "secret" not in serialized
    routes = {item["route_id"]: item for item in result["routes"]}
    assert routes[DIRECT_FETCH_ROUTE_ID]["available"] is True
    assert routes[AUTO_POOL_FETCH_ROUTE_ID]["available"] is True
    endpoint_routes = [item for item in result["routes"] if item["kind"] == "proxy_endpoint"]
    assert len(endpoint_routes) == 1
    assert endpoint_routes[0]["route_id"].startswith("pool:")


def test_list_routes_reports_finite_budget_before_fetch_without_route_material(
    db,
    monkeypatch,
):
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_LIVE_MAX_FETCHES", "2")
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, **_kwargs: _capture(url),
    )
    context = _context(db)

    before = list_fetch_routes(context)
    assert before["budget"] == {"used": 0, "limit": 2, "remaining": 2}
    first = fetch_live_url(
        context,
        {"url": "https://example.test/one", "route_id": DIRECT_FETCH_ROUTE_ID},
    )
    assert first["budget"] == {"used": 1, "limit": 2, "remaining": 1}
    after = list_fetch_routes(context)
    assert after["budget"] == {"used": 1, "limit": 2, "remaining": 1}
    serialized = repr(after)
    assert "10808" not in serialized
    assert "127.0.0.1" not in serialized
    assert "secret" not in serialized


def test_pool_route_records_endpoint_and_health(db, monkeypatch):
    seen = {}

    def fake_fetch(url, *, proxy=None, trust_env=True, ignore_capture_proxy=False, **_kwargs):
        seen.update(
            proxy=proxy,
            trust_env=trust_env,
            ignore_capture_proxy=ignore_capture_proxy,
        )
        return _capture(url)

    monkeypatch.setattr("webarchiver.capture.requests_capture.fetch_url", fake_fetch)
    result = fetch_live_url(_context(db), {"url": "https://example.test/image.jpg", "route_id": "pool:auto"})
    assert result["status"] == "ok"
    assert result["route_id"] == AUTO_POOL_FETCH_ROUTE_ID
    assert seen["proxy"] == "http://user:secret@127.0.0.1:10808"
    assert seen["trust_env"] is True
    assert seen["ignore_capture_proxy"] is False
    session, endpoint = db
    capture = session.query(GetCapture).one()
    assert capture.proxy_endpoint_id == endpoint.id
    assert capture.status == CaptureStatus.COMPLETED
    session.refresh(endpoint)
    assert endpoint.success_count == 1
    assert endpoint.health == "healthy"
    listing = list_fetch_routes(_context(db))
    assert listing["recommended_route_id"] == AUTO_POOL_FETCH_ROUTE_ID
    assert listing["routes"][0]["observed_apex_success_count"] == 1


def test_opaque_route_id_selects_only_the_listed_endpoint(db, monkeypatch):
    session, endpoint = db
    route_listing = list_fetch_routes(_context(db))
    endpoint_route = next(
        item for item in route_listing["routes"] if item["kind"] == "proxy_endpoint"
    )
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, **_kwargs: _capture(url),
    )
    result = fetch_live_url(
        _context(db),
        {"url": "https://example.test/opaque", "route_id": endpoint_route["route_id"]},
    )
    assert result["status"] == "ok"
    assert result["route_id"] == endpoint_route["route_id"]
    assert session.query(GetCapture).one().proxy_endpoint_id == endpoint.id


def test_direct_route_does_not_consume_environment_proxy(db, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://leak:secret@proxy.invalid:9443")
    seen = {}

    def fake_fetch(url, *, proxy=None, trust_env=True, ignore_capture_proxy=False, **_kwargs):
        seen.update(
            proxy=proxy,
            trust_env=trust_env,
            ignore_capture_proxy=ignore_capture_proxy,
        )
        return _capture(url)

    monkeypatch.setattr("webarchiver.capture.requests_capture.fetch_url", fake_fetch)
    result = fetch_live_url(
        _context(db),
        {"url": "https://example.test/page", "route_id": DIRECT_FETCH_ROUTE_ID},
    )
    assert result["status"] == "ok"
    assert result["route_id"] == DIRECT_FETCH_ROUTE_ID
    assert seen == {
        "proxy": None,
        "trust_env": False,
        "ignore_capture_proxy": True,
    }
    session, _endpoint = db
    assert session.query(GetCapture).one().proxy_endpoint_id is None


def test_proxy_failure_updates_health_without_leaking_endpoint(db, monkeypatch):
    def fail(url, *, proxy=None, trust_env=True, **_kwargs):
        raise RuntimeError("connect to http://user:secret@127.0.0.1:10808 failed")

    monkeypatch.setattr("webarchiver.capture.requests_capture.fetch_url", fail)
    result = fetch_live_url(
        _context(db),
        {"url": "https://example.test/fails", "route_id": AUTO_POOL_FETCH_ROUTE_ID},
    )
    assert result["status"] == "fetch_failed"
    assert result["error"] == "RuntimeError"
    serialized = repr(result)
    assert "10808" not in serialized
    assert "secret" not in serialized
    session, endpoint = db
    capture = session.query(GetCapture).one()
    assert capture.proxy_endpoint_id == endpoint.id
    assert capture.status == CaptureStatus.FAILED
    session.refresh(endpoint)
    assert endpoint.failure_count == 1
    assert endpoint.health == "degraded"


def test_unknown_route_error_does_not_echo_proxy_shaped_input(db):
    result = fetch_live_url(
        _context(db),
        {
            "url": "https://example.test/page",
            "route_id": "http://user:secret@127.0.0.1:10808",
        },
    )

    assert result == {
        "status": "error",
        "error": "unknown_fetch_route",
        "route_id": "unrecognized",
    }
    serialized = repr(result)
    assert "secret" not in serialized
    assert "10808" not in serialized


@pytest.mark.parametrize("http_status", [404, 500])
def test_target_http_error_does_not_degrade_healthy_proxy(db, monkeypatch, http_status):
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, **_kwargs: _capture(url, status_code=http_status),
    )

    result = fetch_live_url(
        _context(db),
        {"url": "https://example.test/target-error", "route_id": AUTO_POOL_FETCH_ROUTE_ID},
    )

    assert result["status"] == "fetch_failed"
    assert result["http_status"] == http_status
    session, endpoint = db
    capture = session.query(GetCapture).one()
    assert capture.status == CaptureStatus.FAILED
    session.refresh(endpoint)
    assert endpoint.success_count == 1
    assert endpoint.failure_count == 0
    assert endpoint.health == "healthy"
    assert endpoint.cooldown_until is None


def test_persisted_proxy_cooldown_returns_structured_unavailable(db, monkeypatch):
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda _url, **_kwargs: (_ for _ in ()).throw(RuntimeError("connect failed")),
    )
    context = _context(db)
    first = fetch_live_url(
        context,
        {"url": "https://example.test/fails", "route_id": AUTO_POOL_FETCH_ROUTE_ID},
    )
    assert first["status"] == "fetch_failed"

    session, endpoint = db
    session.expire_all()
    clear_proxy_endpoint_cache()
    listing = list_fetch_routes(context)
    auto = next(item for item in listing["routes"] if item["kind"] == "proxy_pool_auto")
    anonymous = next(item for item in listing["routes"] if item["kind"] == "proxy_endpoint")
    assert auto["available"] is False
    assert anonymous["availability"] == "cooldown"

    explicit = fetch_live_url(
        context,
        {"url": "https://example.test/explicit", "route_id": anonymous["route_id"]},
    )
    assert explicit == {
        "status": "error",
        "error": "fetch_route_unavailable",
        "route_id": anonymous["route_id"],
        "reason": "cooldown",
    }

    second = fetch_live_url(
        context,
        {"url": "https://example.test/retry", "route_id": AUTO_POOL_FETCH_ROUTE_ID},
    )
    assert second == {
        "status": "error",
        "error": "fetch_route_unavailable",
        "route_id": AUTO_POOL_FETCH_ROUTE_ID,
        "reason": "no_available_endpoints",
    }


@pytest.mark.parametrize("http_status", [403, 407, 429])
def test_proxy_http_failure_is_not_reported_as_healthy(
    db,
    monkeypatch,
    http_status,
):
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, **_kwargs: _capture(url, status_code=http_status),
    )

    result = fetch_live_url(
        _context(db),
        {
            "url": "https://example.test/blocked",
            "route_id": AUTO_POOL_FETCH_ROUTE_ID,
        },
    )

    assert result["status"] == "fetch_failed"
    assert result["http_status"] == http_status
    assert result["stored_artifact"] is True
    session, endpoint = db
    capture = session.query(GetCapture).one()
    assert capture.status == CaptureStatus.FAILED
    session.refresh(endpoint)
    assert endpoint.success_count == 0
    assert endpoint.failure_count == 1
    assert endpoint.health == "degraded"
    assert endpoint.cooldown_until is not None


def test_route_budget_is_unlimited_by_default(db, monkeypatch):
    monkeypatch.setattr(
        "webarchiver.capture.requests_capture.fetch_url",
        lambda url, **_kwargs: _capture(url),
    )
    context = _context(db)
    for index in range(3):
        assert fetch_live_url(
            context,
            {"url": f"https://example.test/page/{index}", "route_id": DIRECT_FETCH_ROUTE_ID},
        )["status"] == "ok"
    assert fetch_live_url(
        context,
        {"url": "https://other.example/page", "route_id": DIRECT_FETCH_ROUTE_ID},
    )["status"] == "ok"
