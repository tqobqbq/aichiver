from __future__ import annotations

import pytest
from starlette.requests import Request

from aichiver.api.origin import request_uses_origin, same_origin
from aichiver.url_identity import canonical_origin


@pytest.mark.parametrize(
    ("value", "canonical"),
    [
        ("HTTP://Example.COM:80/", "http://example.com"),
        ("https://bücher.example/", "https://xn--bcher-kva.example"),
        ("https://%65xample.com/", "https://example.com"),
        ("https://Example.COM:8443", "https://example.com:8443"),
        ("https://[2001:db8::1]:443", "https://[2001:db8::1]"),
    ],
)
def test_canonical_origin_normalizes_wire_identity(
    value: str,
    canonical: str,
) -> None:
    assert canonical_origin(value) == canonical


@pytest.mark.parametrize(
    "value",
    [
        "ftp://example.com",
        "https://",
        "https://user@example.com",
        "https://example.com/path",
        "https://example.com?query",
        "https://example.com#fragment",
        "https://example.com:invalid",
        "https://exa mple.com",
        "https://example.com/%ZZ",
        "https://example.com/\n",
    ],
)
def test_canonical_origin_rejects_non_origin_values(value: str) -> None:
    with pytest.raises(ValueError, match="invalid HTTP origin"):
        canonical_origin(value)


def test_same_origin_compares_default_ports_and_rejects_header_suffixes() -> None:
    assert same_origin("HTTPS://EXAMPLE.COM", "https://example.com:443/")
    assert not same_origin("https://example.com/", "https://example.com")
    assert not same_origin("https://example.com/path", "https://example.com")
    assert not same_origin("https://user@example.com", "https://example.com")
    assert not same_origin("https://exa\nmple.com", "https://example.com")
    assert same_origin("https://bücher.example", "https://xn--bcher-kva.example")


def test_request_uses_origin_ignores_request_path_but_not_port() -> None:
    request = Request(
        {
            "type": "http",
            "scheme": "https",
            "server": ("example.com", 443),
            "path": "/resource",
            "root_path": "",
            "query_string": b"x=1",
            "headers": [(b"host", b"example.com")],
        }
    )

    assert request_uses_origin(request, "https://example.com")
    assert not request_uses_origin(request, "https://example.com:8443")
    assert not request_uses_origin(request, "not-an-origin")
