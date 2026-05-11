from webarchiver.api.app import app
from webarchiver.api.routes_router import preview_router_mapping, show_router_map


def test_router_routes_exist() -> None:
    assert callable(show_router_map)
    assert callable(preview_router_mapping)


def test_router_register_route_is_removed() -> None:
    paths = {route.path for route in app.router.routes}
    assert "/api/router/register" not in paths
