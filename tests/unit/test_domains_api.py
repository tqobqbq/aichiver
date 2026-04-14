from webarchiver.api.routes_domains import list_apex_domains


def test_domains_route_exists() -> None:
    assert callable(list_apex_domains)
