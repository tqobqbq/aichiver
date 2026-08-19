from __future__ import annotations

import pytest

import sqlalchemy as sa

from sqlalchemy.orm import Session

from site_package_sdk import UrlCandidate

from aichiver.db.models import UrlBlacklistRule

from aichiver.site_ai.extensions.blacklist import (
    BlacklistRuleError,
    DirectUrlBlacklist,
    normalize_blacklist_pattern,
)


def test_persistent_blacklist_supports_all_rule_kinds(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    blacklist = DirectUrlBlacklist(db)

    exact = blacklist.add(
        kind="exact",
        pattern="HTTPS://EXACT.EXAMPLE:443/a#ignored",
    )
    host = blacklist.add(kind="host", pattern="BLOCKED.EXAMPLE")
    prefix = blacklist.add(
        kind="path_prefix",
        pattern="https://paths.example/private",
    )
    glob = blacklist.add(kind="glob", pattern="HTTPS://*.glob.example/*")
    ipv6 = blacklist.add(kind="host", pattern="[2001:0DB8::1]")

    assert exact.pattern == "https://exact.example/a"
    assert host.pattern == "blocked.example"
    assert blacklist.matches("https://exact.example/a#request-fragment") is True
    assert blacklist.matches("http://deep.blocked.example/anything") is True
    assert blacklist.matches("https://paths.example/private/report?q=1") is True
    assert blacklist.matches("https://one.glob.example/item") is True
    assert blacklist.matches("https://evil.test/a.glob.example/item") is False
    assert ipv6.pattern == "2001:db8::1"
    assert blacklist.matches("https://[2001:db8::1]/resource") is True
    assert blacklist.matches("https://paths.example/public") is False
    listed = blacklist.list()
    assert [rule.id for rule in listed] == [
        exact.id,
        host.id,
        prefix.id,
        glob.id,
        ipv6.id,
    ]
    assert [
        normalize_blacklist_pattern(rule.kind, rule.pattern) for rule in listed
    ] == [rule.pattern for rule in listed]

    db.execute(
        sa.text("UPDATE url_blacklist_rules SET enabled = false WHERE id = :id"),
        {"id": host.id},
    )
    assert blacklist.matches("https://deep.blocked.example/") is False
    assert blacklist.remove(exact.id) is True
    assert blacklist.remove(exact.id) is False
    assert blacklist.matches("https://exact.example/a") is False

    with pytest.raises(BlacklistRuleError, match="query or fragment"):
        blacklist.add(
            kind="path_prefix",
            pattern="https://paths.example/private?bad=1",
        )
    with pytest.raises(BlacklistRuleError, match="unsupported"):
        blacklist.add(kind="regex", pattern=".*")
    with pytest.raises(BlacklistRuleError, match="must not include a port"):
        blacklist.add(kind="host", pattern="blocked.example:443")
    with pytest.raises(BlacklistRuleError, match="must not include a port"):
        blacklist.add(kind="host", pattern="blocked.example:")

    canonical_glob = blacklist.add(
        kind="glob",
        pattern="HTTPS://*.m\N{LATIN SMALL LETTER U WITH DIAERESIS}nich.example:443/"
        "\N{LATIN SMALL LETTER U WITH DIAERESIS}ber/*",
    )
    assert canonical_glob.pattern == ("https://*.xn--mnich-kva.example/%C3%BCber/*")
    assert normalize_blacklist_pattern("glob", canonical_glob.pattern) == (
        canonical_glob.pattern
    )
    assert (
        blacklist.matches(
            "https://sub.m\N{LATIN SMALL LETTER U WITH DIAERESIS}nich.example/"
            "\N{LATIN SMALL LETTER U WITH DIAERESIS}ber/page"
        )
        is True
    )
    count_before = db.scalar(sa.select(sa.func.count(UrlBlacklistRule.id)))
    expanding_url = "https://large.example/" + (
        "\N{LATIN SMALL LETTER E WITH ACUTE}" * 6_000
    )
    with pytest.raises(BlacklistRuleError, match="exceeds"):
        blacklist.add(kind="exact", pattern=expanding_url)
    assert db.scalar(sa.select(sa.func.count(UrlBlacklistRule.id))) == count_before


def test_glob_normalization_does_not_expand_wildcard_dns_labels() -> None:
    literal = "a" * 38
    pattern = f"https://*{literal}.example/path*"

    assert normalize_blacklist_pattern("glob", pattern) == pattern


def test_persistence_lock_order_groups_apex_then_full_domain() -> None:
    from aichiver.site_ai.runtime.context.urls import (
        _prepare_candidates,
        _persistence_lock_order,
    )

    prepared = _prepare_candidates(
        [
            UrlCandidate("https://a.b.com/first"),
            UrlCandidate("http://z.a.com/second"),
            UrlCandidate("https://z.b.com/third"),
            UrlCandidate("https://a.a.com/fourth"),
        ]
    )

    ordered = sorted(prepared, key=_persistence_lock_order)
    assert [item.canonical_url for item in ordered] == [
        "https://a.a.com/fourth",
        "http://z.a.com/second",
        "https://a.b.com/first",
        "https://z.b.com/third",
    ]
