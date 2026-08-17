from webarchiver.api.routes_domains import list_apex_domains


def test_domains_routes_exist() -> None:
    assert callable(list_apex_domains)
