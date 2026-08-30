"""Tests for public-suffix-aware URL identity helpers.

The frontier groups URLs by their registered domain when projecting candidates.
Splitting hostnames on ``.split('.')[-2:]`` collapses every ``*.co.uk`` site
into one bucket and every ``*.github.io`` project into another, which destroys
per-tenant grouping once the crawler grows beyond a single TLD. These tests pin
the public-suffix-aware semantics owned by
``aichiver.scheduler.domain_identity``.
"""

from __future__ import annotations

import pytest

import aichiver.scheduler.domain_identity as domain_identity
from aichiver.scheduler.domain_identity import extract_apex_domain, extract_domain_parts
from aichiver.settings import Settings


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
def test_extract_apex_domain_falls_back_to_bare_hostname(
    url: str, expected: str
) -> None:
    """IPs, localhost and non-PSL hostnames keep a stable bucket key."""

    assert extract_apex_domain(url) == expected


@pytest.mark.parametrize("url", ["", "not a url"])
def test_extract_apex_domain_returns_empty_for_no_host(url: str) -> None:
    assert extract_apex_domain(url) == ""


def test_extract_apex_domain_accepts_a_bare_psl_hostname() -> None:
    assert extract_apex_domain("forum.example.co.uk") == "example.co.uk"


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


def test_public_suffix_identity_uses_configured_local_snapshot(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    snapshot = tmp_path / "public_suffix_list.dat"
    snapshot.write_text("// test snapshot\nfoo\nbar.foo\n", encoding="utf-8")
    settings = Settings(
        _env_file=None,
        public_suffix_list_path=str(snapshot),
        tldextract_offline=True,
    )
    monkeypatch.setattr(domain_identity, "get_settings", lambda: settings)
    monkeypatch.setattr(domain_identity, "_PSL_EXTRACTOR", None)

    try:
        assert extract_apex_domain("https://a.b.bar.foo/page") == "b.bar.foo"
        assert extract_domain_parts("https://a.b.bar.foo/page") == (
            "b.bar.foo",
            "a",
        )
    finally:
        monkeypatch.setattr(domain_identity, "_PSL_EXTRACTOR", None)
