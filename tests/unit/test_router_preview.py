from webarchiver.api.routes_router import preview_router_mapping


def test_router_preview_route_exists() -> None:
    assert callable(preview_router_mapping)
