from webarchiver.api.routes_domains import domain_budget


def test_domain_budget_route_exists() -> None:
    assert callable(domain_budget)
