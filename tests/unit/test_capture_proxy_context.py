from unittest.mock import MagicMock, patch

import httpx

from webarchiver.capture.proxy_context import current_capture_proxy, use_capture_proxy
from webarchiver.capture.requests_capture import fetch_url


def test_capture_proxy_context_restores_previous_value() -> None:
    assert current_capture_proxy() is None

    with use_capture_proxy("http://proxy.local:8080"):
        assert current_capture_proxy() == "http://proxy.local:8080"

    assert current_capture_proxy() is None


def test_requests_capture_uses_selected_proxy() -> None:
    response = MagicMock()
    response.headers = {"content-type": "text/html"}
    response.text = "<html>ok</html>"
    response.content = b"<html>ok</html>"
    response.url = "https://example.com/"
    response.status_code = 200
    client = MagicMock()
    client.__enter__.return_value = client
    client.get.return_value = response
    client.cookies = httpx.Cookies()

    with patch("webarchiver.capture.requests_capture.httpx.Client", return_value=client) as mock_client:
        with use_capture_proxy("http://proxy.local:8080"):
            result = fetch_url("https://example.com/")

    assert result.final_url == "https://example.com/"
    assert mock_client.call_args.kwargs["proxy"] == "http://proxy.local:8080"
