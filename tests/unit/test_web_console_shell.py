from fastapi.testclient import TestClient

from webarchiver.api.app import create_app


def test_index_serves_operator_console_shell() -> None:
    client = TestClient(create_app())

    response = client.get("/")

    assert response.status_code == 200
    assert "WebArchiver Operations" in response.text
    assert "Search Metadata" in response.text
    assert "Site Crawlers" in response.text
    assert "Crawl Control" in response.text
    assert "Archive Search" in response.text
    assert "Runtime & Security" in response.text
    assert "Table Browser" in response.text
    assert "Render Preview" in response.text
    assert 'id="crawl-form"' in response.text
    assert 'id="crawl-mode"' in response.text
    assert 'id="crawl-urls"' in response.text
    assert 'id="crawl-proxy-url"' in response.text
    assert 'id="archive-search-form"' in response.text
    assert 'id="table-browser-form"' in response.text
    assert 'id="render-frame"' in response.text
    assert 'id="search-metadata-status"' in response.text
    assert 'id="site-crawler-status"' in response.text
    assert 'id="operator-runtime-status"' in response.text
    assert 'id="operator-runtime-list"' in response.text
    assert "Script-driven crawler scaffold" not in response.text
    assert "Initial scaffold" not in response.text


def test_static_app_script_is_served_and_targets_operational_apis() -> None:
    client = TestClient(create_app())

    response = client.get("/static/app.js")

    assert response.status_code == 200
    assert "/api/readiness" in response.text
    assert "/api/overview" in response.text
    assert "/api/frontier/summary" in response.text
    assert "/api/captures" in response.text
    assert "/api/captures/execute" in response.text
    assert "/api/frontier/run-next" in response.text
    assert "/api/generated-scripts" in response.text
    assert "/api/search" in response.text
    assert "/api/tables" in response.text
    assert "/api/replay/" in response.text
    assert "crawl-form" in response.text
    assert "crawl-proxy-url" in response.text
    assert "archive-search-form" in response.text
    assert "table-browser-form" in response.text
    assert "render-frame" in response.text
    assert "render-first-capture" in response.text
    assert "recent-capture-list" in response.text
    assert "metadata_search_visible" in response.text
    assert "content_search_enabled" in response.text
    assert "active_script_count" in response.text
    assert "status_counts" in response.text
    assert "Script ${row.script_id}" in response.text
    assert "summary.reasons" in response.text
    assert "blockers" not in response.text
    assert "search-metadata-status" in response.text
    assert "site-crawler-status" in response.text
    assert "operator-runtime-status" in response.text
    assert "operator-runtime-list" in response.text
    assert "UI scaffold ready" not in response.text
