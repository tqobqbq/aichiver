from webarchiver.api.routes_router import show_router_map
from webarchiver.api.routes_domains import list_apex_domains


def test_router_and_domains_routes_exist() -> None:
    assert callable(show_router_map)
    assert callable(list_apex_domains)
