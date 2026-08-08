"""Tests for public-suffix-aware URL identity helpers.

The frontier groups URLs by their registered domain when projecting candidates.
Splitting hostnames on ``.split('.')[-2:]`` collapses every ``*.co.uk`` site
into one bucket and every ``*.github.io`` project into another, which destroys
per-tenant grouping once the crawler grows beyond a single TLD. These tests pin
the public-suffix-aware semantics that
``webarchiver.scheduler.domain_identity.extract_apex_domain`` and
``webarchiver.scheduler.url_identity.registered_domain`` must hold.
"""

from __future__ import annotations

import hashlib

import pytest

from webarchiver.scheduler.domain_identity import extract_apex_domain, extract_domain_parts
import webarchiver.scheduler.url_identity as url_identity
from webarchiver.scheduler.url_identity import apex_components, public_suffix_identity_profile, registered_domain
from webarchiver.settings import Settings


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


def test_public_suffix_identity_profile_exposes_private_suffix_contract_without_raw_urls() -> None:
    result = public_suffix_identity_profile(
        [
            "https://forum.example.co.uk/thread/1",
            "https://blog.bar.github.io/post",
            "https://192.168.1.1/",
        ]
    )

    assert result["profile"] == "tldextract-inspired-public-suffix-identity-profile-v1"
    assert result["source"] == "scheduler.url_identity.public_suffix_identity_profile"
    assert result["extractor"] in {"tldextract", "bare-hostname-fallback"}
    assert result["apex_storage_contract"] == "apex_domains.apex_hostname=eTLD_plus_one_or_private_suffix_owner"
    assert result["full_domain_storage_contract"] == "full_domains.subdomain=labels_above_apex_or_null"
    assert result["frontier_grouping_contract"] == "frontier_grouping_uses_apex_domain"
    assert result["sample_limit"] == 3
    assert result["limitations"] == [
        "read_only_identity_profile",
        "not_psl_snapshot_pin",
        "not_psl_update_checker",
        "not_domain_backfill_migration",
        "not_runtime_scheduling_mutation",
        "raw_urls_not_returned",
    ]
    assert result["sample_profiles"] == [
        {
            "input_url_present": True,
            "host": "forum.example.co.uk",
            "registered_domain": "example.co.uk",
            "apex_domain_for_storage": "example.co.uk",
            "subdomain": "forum",
            "fallback_to_bare_hostname": False,
        },
        {
            "input_url_present": True,
            "host": "blog.bar.github.io",
            "registered_domain": "bar.github.io",
            "apex_domain_for_storage": "bar.github.io",
            "subdomain": "blog",
            "fallback_to_bare_hostname": False,
        },
        {
            "input_url_present": True,
            "host": "192.168.1.1",
            "registered_domain": "",
            "apex_domain_for_storage": "192.168.1.1",
            "subdomain": None,
            "fallback_to_bare_hostname": True,
        },
    ]


def test_public_suffix_identity_uses_configured_local_snapshot(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    snapshot = tmp_path / "public_suffix_list.dat"
    snapshot.write_text("// test snapshot\nfoo\nbar.foo\n", encoding="utf-8")
    settings = Settings(
        _env_file=None,
        public_suffix_list_path=str(snapshot),
        tldextract_offline=True,
    )
    monkeypatch.setattr(url_identity, "get_settings", lambda: settings)
    monkeypatch.setattr(url_identity, "_PSL_EXTRACTOR", None)

    try:
        assert registered_domain("https://a.b.bar.foo/page") == "b.bar.foo"
        result = public_suffix_identity_profile(["https://a.b.bar.foo/page"])
    finally:
        monkeypatch.setattr(url_identity, "_PSL_EXTRACTOR", None)

    assert result["suffix_list_source"] == "configured_local_snapshot"
    assert result["offline_mode"] is True
    assert result["configured_snapshot_path_present"] is True
    assert result["configured_snapshot_available"] is True
    assert result["configured_snapshot_digest_prefix"] == hashlib.sha256(snapshot.read_bytes()).hexdigest()[:16]
    assert result["sample_profiles"] == [
        {
            "input_url_present": True,
            "host": "a.b.bar.foo",
            "registered_domain": "b.bar.foo",
            "apex_domain_for_storage": "b.bar.foo",
            "subdomain": "a",
            "fallback_to_bare_hostname": False,
        }
    ]
