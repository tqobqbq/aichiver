from webarchiver.api.routes_domains import list_domain_captures


def test_domain_capture_view_route_exists() -> None:
    assert callable(list_domain_captures)
