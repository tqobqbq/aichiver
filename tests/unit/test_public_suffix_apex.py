"""Tests for public-suffix-aware URL identity helpers.

The frontier's host-budget aggregation depends on grouping URLs by their
*registered* (eTLD+1 or eTLD+private suffix) domain. Splitting hostnames on
``.split('.')[-2:]`` collapses every ``*.co.uk`` site into one bucket and
every ``*.github.io`` project into another, which destroys per-tenant
fairness once the crawler grows beyond a single TLD. These tests pin the
public-suffix-aware semantics that ``webarchiver.domains.extract_apex_domain``
and ``webarchiver.scheduler.url_identity.registered_domain`` must hold.
"""

from __future__ import annotations

import pytest

from webarchiver.domains import extract_apex_domain, extract_domain_parts
from webarchiver.scheduler.url_identity import apex_components, registered_domain


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://www.example.com/path", "example.com"),
        ("https://example.com", "example.com"),
        ("https://a.b.c.example.com.au/", "example.com.au"),
        ("https://forum.example.co.uk/thread/1", "example.co.uk"),
        ("https://bar.github.io/", "bar.github.io"),
        ("https://myproject.github.io/page", "myproject.github.io"),
        ("https://api.s3.amazonaws.com/bucket", "api.s3.amazonaws.com"),
        ("https://mysite.vercel.app/", "mysite.vercel.app"),
    ],
)
def test_extract_apex_domain_uses_public_suffix_list(url: str, expected: str) -> None:
    assert extract_apex_domain(url) == expected


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://192.168.1.1/", "192.168.1.1"),
        ("http://localhost:8080/path", "localhost"),
        ("//naked-host.example.com/path", "naked-host.example.com"),
    ],
)
def test_extract_apex_domain_falls_back_to_bare_hostname(url: str, expected: str) -> None:
    """IPs, localhost and non-PSL hostnames keep a stable bucket key."""

    assert extract_apex_domain(url) == expected


@pytest.mark.parametrize("url", ["", "not a url"])
def test_extract_apex_domain_returns_empty_for_no_host(url: str) -> None:
    assert extract_apex_domain(url) == ""


def test_extract_domain_parts_separates_subdomain_above_eTLD_plus_one() -> None:
    apex, subdomain = extract_domain_parts("https://forum.example.co.uk/thread/1")
    assert apex == "example.co.uk"
    assert subdomain == "forum"


def test_extract_domain_parts_returns_none_subdomain_for_apex_only() -> None:
    apex, subdomain = extract_domain_parts("https://example.com/post/1")
    assert apex == "example.com"
    assert subdomain is None


def test_extract_domain_parts_handles_private_psl_owner_split() -> None:
    """``bar.github.io`` is the registered owner under the private PSL entry,
    so its FQDN has no further subdomain even though ``github`` appears in it.
    """

    apex, subdomain = extract_domain_parts("https://bar.github.io/page")
    assert apex == "bar.github.io"
    assert subdomain is None


def test_extract_domain_parts_keeps_subdomain_for_extra_label() -> None:
    apex, subdomain = extract_domain_parts("https://blog.bar.github.io/post")
    assert apex == "bar.github.io"
    assert subdomain == "blog"


def test_extract_domain_parts_for_no_host_returns_none_pair() -> None:
    apex, subdomain = extract_domain_parts("")
    assert apex is None
    assert subdomain is None


def test_registered_domain_helper_returns_empty_for_ip_address() -> None:
    """`registered_domain` is the low-level PSL accessor; IPs return ``''``."""

    assert registered_domain("https://192.168.1.1/") == ""


def test_apex_components_returns_lowercased_components() -> None:
    apex, subdomain = apex_components("HTTPS://Forum.Example.CO.UK/path")
    assert apex == "example.co.uk"
    assert subdomain == "forum"
