from webarchiver.capture.network_policy import NetworkRouteAction, decide_network_route


def test_network_policy_blocks_private_network_hosts() -> None:
    decision = decide_network_route("http://127.0.0.1/admin", resource_type="document", method="GET")

    assert decision.action == NetworkRouteAction.BLOCK
    assert decision.reason == "private_network"


def test_network_policy_passes_through_non_http_and_analytics() -> None:
    data_decision = decide_network_route("data:image/png;base64,abc", resource_type="image", method="GET")
    analytics_decision = decide_network_route("https://www.google-analytics.com/g/collect", resource_type="fetch", method="POST")

    assert data_decision.action == NetworkRouteAction.PASS_THROUGH
    assert data_decision.reason == "non_http"
    assert analytics_decision.action == NetworkRouteAction.PASS_THROUGH
    assert analytics_decision.reason == "analytics"


def test_network_policy_routes_http_resources_as_crawl_urls() -> None:
    decision = decide_network_route("https://cdn.example.com/app.js", resource_type="script", method="GET")

    assert decision.action == NetworkRouteAction.ROUTE_AS_CRAWL
    assert decision.reason == "default_route_as_crawl"
