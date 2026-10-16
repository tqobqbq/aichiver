from __future__ import annotations

from aichiver.url_identity import url_identity


def test_url_identity_lock_order_groups_apex_then_full_domain() -> None:
    identities = [
        url_identity(url)
        for url in (
            "https://a.b.com/first",
            "http://z.a.com/second",
            "https://z.b.com/third",
            "https://a.a.com/fourth",
        )
    ]

    ordered = sorted(identities, key=lambda identity: identity.lock_order)
    assert [identity.canonical_url for identity in ordered] == [
        "https://a.a.com/fourth",
        "http://z.a.com/second",
        "https://a.b.com/first",
        "https://z.b.com/third",
    ]
