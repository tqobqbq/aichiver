import socket

import pytest

from aichiver.capture.network_policy import (
    NetworkRouteAction,
    NetworkTargetBlocked,
    decide_network_route,
    require_public_http_url,
    resolve_pinned_public_http_target,
)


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


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/admin",
        "http://api.localhost/admin",
        "http://127.0.0.1/admin",
        "http://10.0.0.1/admin",
        "http://172.16.0.1/admin",
        "http://192.168.0.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/admin",
        "http://0.0.0.0/admin",
        "http://192.0.2.1/admin",
        "http://224.0.0.1/admin",
        "http://[::1]/admin",
        "http://[fe80::1]/admin",
        "http://[fc00::1]/admin",
        "http://metadata.google.internal/computeMetadata/v1/",
    ],
)
def test_public_url_boundary_rejects_non_public_literal_and_metadata_targets(url) -> None:
    with pytest.raises(NetworkTargetBlocked, match="non_public_target"):
        require_public_http_url(url)


def test_public_url_boundary_allows_public_cross_origin_dns_and_ip(monkeypatch) -> None:
    seen: list[tuple[str, int]] = []

    def public_dns(host, port, **kwargs):
        seen.append((host, port))
        assert kwargs == {"family": socket.AF_UNSPEC, "type": socket.SOCK_STREAM}
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2606:4700::6810:85e5", port, 0, 0)),
        ]

    monkeypatch.setattr("aichiver.capture.network_policy.socket.getaddrinfo", public_dns)

    require_public_http_url("https://cdn.other.example/assets/app.js")
    require_public_http_url("https://8.8.8.8/dns-query")

    assert seen == [("cdn.other.example", 443)]


def test_public_url_boundary_rejects_userinfo_even_for_public_target() -> None:
    with pytest.raises(NetworkTargetBlocked, match="invalid_url") as caught:
        require_public_http_url("https://user:secret@8.8.8.8/dns-query")

    assert "user" not in str(caught.value)
    assert "secret" not in str(caught.value)


@pytest.mark.parametrize(
    "url",
    [
        "http://8.8.8.8/\r\nX-Injected: yes",
        "http://8.8.8.8/a b",
        "http://8.8.8.8\\@127.0.0.1/",
        "http://8.8.8.8/\x7f",
        "http://8.8.8.8/\x85",
    ],
)
def test_public_url_boundary_rejects_ambiguous_characters(url: str) -> None:
    with pytest.raises(NetworkTargetBlocked, match="invalid_url"):
        require_public_http_url(url)


def test_public_url_boundary_rejects_mixed_private_dns_answers(monkeypatch) -> None:
    monkeypatch.setattr(
        "aichiver.capture.network_policy.socket.getaddrinfo",
        lambda _host, port, **_kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.7", port)),
        ],
    )

    with pytest.raises(NetworkTargetBlocked, match="non_public_target"):
        require_public_http_url("https://rebind.example/path")


def test_public_url_boundary_rejects_public_a_with_non_public_aaaa(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "aichiver.capture.network_policy.socket.getaddrinfo",
        lambda _host, port, **_kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (
                socket.AF_INET6,
                socket.SOCK_STREAM,
                6,
                "",
                ("2001::34af:950", port, 0, 0),
            ),
        ],
    )

    with pytest.raises(NetworkTargetBlocked, match="non_public_target"):
        require_public_http_url("https://mixed-family.example/path")


def test_numeric_pinned_boundary_filters_non_public_dns_answers(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "aichiver.capture.network_policy.socket.getaddrinfo",
        lambda _host, port, **_kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (
                socket.AF_INET6,
                socket.SOCK_STREAM,
                6,
                "",
                ("2001::34af:950", port, 0, 0),
            ),
        ],
    )

    target = resolve_pinned_public_http_target(
        "https://mixed-family.example/path"
    )

    assert tuple(str(address) for address in target.addresses) == (
        "93.184.216.34",
    )


def test_numeric_pinned_boundary_rejects_dns_without_a_public_answer(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "aichiver.capture.network_policy.socket.getaddrinfo",
        lambda _host, port, **_kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.7", port)),
            (
                socket.AF_INET6,
                socket.SOCK_STREAM,
                6,
                "",
                ("2001::34af:950", port, 0, 0),
            ),
        ],
    )

    with pytest.raises(NetworkTargetBlocked, match="non_public_target"):
        resolve_pinned_public_http_target("https://private-only.example/path")


def test_public_url_boundary_rejects_public_aaaa_with_private_a(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "aichiver.capture.network_policy.socket.getaddrinfo",
        lambda _host, port, **_kwargs: [
            (
                socket.AF_INET6,
                socket.SOCK_STREAM,
                6,
                "",
                ("2606:4700::6810:85e5", port, 0, 0),
            ),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.7", port)),
        ],
    )

    with pytest.raises(NetworkTargetBlocked, match="non_public_target"):
        require_public_http_url("https://mixed-family.example/path")


def test_public_url_boundary_accepts_ipv4_mapped_public_dns_answer(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "aichiver.capture.network_policy.socket.getaddrinfo",
        lambda _host, port, **_kwargs: [
            (
                socket.AF_INET6,
                socket.SOCK_STREAM,
                6,
                "",
                ("::ffff:8.8.8.8", port, 0, 0),
            ),
        ],
    )

    require_public_http_url("https://mapped-public.example/path")


def test_public_url_boundary_rejects_ipv4_mapped_private_dns_answer(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "aichiver.capture.network_policy.socket.getaddrinfo",
        lambda _host, port, **_kwargs: [
            (
                socket.AF_INET6,
                socket.SOCK_STREAM,
                6,
                "",
                ("::ffff:192.168.1.7", port, 0, 0),
            ),
        ],
    )

    with pytest.raises(NetworkTargetBlocked, match="non_public_target"):
        require_public_http_url("https://mapped-private.example/path")


def test_public_url_boundary_fails_closed_when_dns_cannot_resolve(monkeypatch) -> None:
    def fail_dns(*_args, **_kwargs):
        raise socket.gaierror("resolver details must not escape")

    monkeypatch.setattr("aichiver.capture.network_policy.socket.getaddrinfo", fail_dns)

    with pytest.raises(NetworkTargetBlocked, match="dns_resolution_failed") as caught:
        require_public_http_url("https://missing.example/path")
    assert "resolver details" not in str(caught.value)
