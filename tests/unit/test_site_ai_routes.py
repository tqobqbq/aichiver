from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from webarchiver.api.app import create_app
from webarchiver.api.routes_site_ai import render_site_ai_url, render_site_ai_url_html


def test_render_site_ai_url_calls_service_with_normalized_url() -> None:
    db = MagicMock()
    expected = {"html": "<main>ok</main>", "record_keys": ["k1"]}

    with patch("webarchiver.api.routes_site_ai.service.render_site_ai_url", return_value=expected) as mock_render:
        result = render_site_ai_url(" https://example.com/a ", db=db)

    assert result == expected
    mock_render.assert_called_once_with(db, url="https://example.com/a")


def test_render_site_ai_url_html_returns_rendered_html() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_site_ai.service.render_site_ai_url",
        return_value={"html": "<main>ok</main>", "record_keys": []},
    ):
        result = render_site_ai_url_html("https://example.com/a", db=db)

    assert result == "<main>ok</main>"


def test_site_ai_router_is_mounted() -> None:
    client = TestClient(create_app())

    with patch(
        "webarchiver.api.routes_site_ai.service.render_site_ai_url",
        return_value={"html": "<main>ok</main>", "record_keys": []},
    ) as mock_render:
        response = client.get("/api/site-ai/render", params={"url": "https://example.com/a"})

    assert response.status_code == 200
    assert response.json()["html"] == "<main>ok</main>"
    mock_render.assert_called_once()
