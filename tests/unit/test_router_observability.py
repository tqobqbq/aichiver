from webarchiver.api.routes_router import show_router_map


def test_router_observability_route_exists() -> None:
    assert callable(show_router_map)
