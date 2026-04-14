from webarchiver.api.routes_overview import system_overview


def test_overview_route_exists() -> None:
    assert callable(system_overview)
