from webarchiver.routes.cache import RouteCache


def test_route_cache_starts_empty() -> None:
    cache = RouteCache()
    assert cache.snapshot() == {}
