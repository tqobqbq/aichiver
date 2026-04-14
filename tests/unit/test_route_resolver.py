from unittest.mock import MagicMock

import pytest

from webarchiver.routes.cache import RouteCache
from webarchiver.routes.resolver import RouteResolver, extract_apex_domain


def _make_resolver(cache: RouteCache) -> RouteResolver:
    return RouteResolver(cache)


class DummyRepository:
    def __init__(self, rows):
        self._rows = rows

    def list_active_routes(self):
        return self._rows


def test_extract_apex_domain_from_url() -> None:
    assert extract_apex_domain("https://www.example.com/path") == "example.com"


def test_resolve_triggers_reload_when_cache_expired(monkeypatch) -> None:
    cache = RouteCache(ttl_seconds=0.0)
    resolver = _make_resolver(cache)
    fake_session = MagicMock()
    fake_rows = [MagicMock(apex_domain="example.com", script_id=1, id=10, priority=1)]
    monkeypatch.setattr(
        "webarchiver.routes.resolver.ScriptRouteRepository",
        MagicMock(return_value=DummyRepository(fake_rows)),
    )

    route = resolver.resolve(db=fake_session, url="https://example.com/")
    assert route["script_id"] == 1
    assert cache.get("example.com")["script_id"] == 1


def test_resolve_skips_reload_when_cache_fresh(monkeypatch) -> None:
    cache = RouteCache(ttl_seconds=10.0)
    resolver = _make_resolver(cache)
    fake_session = MagicMock()
    fake_rows = [MagicMock(apex_domain="example.com", script_id=2, id=20, priority=5)]
    repository = MagicMock()
    repository.list_active_routes = MagicMock(return_value=fake_rows)
    monkeypatch.setattr("webarchiver.routes.resolver.ScriptRouteRepository", MagicMock(return_value=repository))

    resolver.resolve(db=fake_session, url="https://example.com/")
    resolver.resolve(db=fake_session, url="https://example.com/")

    assert repository.list_active_routes.call_count == 1


def test_resolve_raises_lookup_error(monkeypatch) -> None:
    cache = RouteCache(ttl_seconds=10.0)
    resolver = _make_resolver(cache)
    fake_session = MagicMock()
    monkeypatch.setattr(
        "webarchiver.routes.resolver.ScriptRouteRepository",
        MagicMock(return_value=DummyRepository([])),
    )

    with pytest.raises(LookupError):
        resolver.resolve(db=fake_session, url="https://missing.com/")


def test_reload_respects_priority_order(monkeypatch) -> None:
    cache = RouteCache(ttl_seconds=10.0)
    resolver = _make_resolver(cache)
    fake_session = MagicMock()
    row_high_priority = MagicMock(apex_domain="duplicate.com", script_id=3, id=30, priority=10)
    row_low_priority = MagicMock(apex_domain="duplicate.com", script_id=4, id=31, priority=1)
    monkeypatch.setattr(
        "webarchiver.routes.resolver.ScriptRouteRepository",
        MagicMock(return_value=DummyRepository([row_high_priority, row_low_priority])),
    )

    resolver.reload(fake_session)
    assert cache.get("duplicate.com")["script_id"] == 3
