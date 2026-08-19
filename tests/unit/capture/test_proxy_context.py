from unittest.mock import MagicMock, patch

import httpx
import pytest

from aichiver.capture.proxy_context import (
    current_capture_proxy,
    current_capture_proxy_endpoint_id,
    use_capture_proxy,
)
from aichiver.capture.requests_capture import fetch_url


def test_capture_proxy_context_restores_previous_value() -> None:
    assert current_capture_proxy() is None
    assert current_capture_proxy_endpoint_id() is None

    with use_capture_proxy(
        "http://proxy.local:8080",
        proxy_endpoint_id=7,
    ):
        assert current_capture_proxy() == "http://proxy.local:8080"
        assert current_capture_proxy_endpoint_id() == 7

    assert current_capture_proxy() is None
    assert current_capture_proxy_endpoint_id() is None


def test_capture_proxy_context_rejects_endpoint_without_proxy() -> None:
    with pytest.raises(ValueError, match="requires a proxy URL"):
        with use_capture_proxy(None, proxy_endpoint_id=7):
            pass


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

    with patch(
        "aichiver.capture.requests_capture.facade.httpx.Client",
        return_value=client,
    ) as mock_client:
        with use_capture_proxy("http://proxy.local:8080"):
            result = fetch_url("https://example.com/")

    assert result.final_url == "https://example.com/"
    assert mock_client.call_args.kwargs["proxy"] == "http://proxy.local:8080"
