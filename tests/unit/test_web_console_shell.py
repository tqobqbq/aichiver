from fastapi.testclient import TestClient

from webarchiver.api.app import create_app


def test_index_serves_operator_console_shell() -> None:
    client = TestClient(create_app())

    response = client.get("/")

    assert response.status_code == 200
    assert "WebArchiver Operations" in response.text
    assert "Search Index" in response.text
    assert "Route Packages" in response.text
    assert 'id="search-index-status"' in response.text
    assert 'id="route-package-status"' in response.text
    assert "Script-driven crawler scaffold" not in response.text
    assert "Initial scaffold" not in response.text


def test_static_app_script_is_served_and_targets_operational_apis() -> None:
    client = TestClient(create_app())

    response = client.get("/static/app.js")

    assert response.status_code == 200
    assert "/api/readiness" in response.text
    assert "/api/overview" in response.text
    assert "/api/frontier/summary" in response.text
    assert "/api/generated-scripts" in response.text
    assert "index_document_count" in response.text
    assert "unindexed_capture_count" in response.text
    assert "active_route_package_count" in response.text
    assert "route_package_trial_runs" in response.text
    assert "Package ${row.package_id}" in response.text
    assert "summary.reasons" in response.text
    assert "blockers" not in response.text
    assert "search-index-status" in response.text
    assert "route-package-status" in response.text
    assert "UI scaffold ready" not in response.text
