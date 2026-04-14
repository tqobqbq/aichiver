from webarchiver.api.routes_router import add_router_mapping, show_router_map


def test_router_routes_exist() -> None:
    assert callable(show_router_map)
    assert callable(add_router_mapping)
