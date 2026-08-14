from __future__ import annotations

import pytest

from webarchiver.site_ai.live_fetch_provenance import LiveFetchProvenance


def test_same_apex_is_admitted_without_publishing_model_url() -> None:
    provenance = LiveFetchProvenance.create(apex_hostname="example.co.uk")

    assert provenance.admits("https://www.example.co.uk/page")
    assert provenance.admits("https://api.example.co.uk/query?x=1")
    assert not provenance.admits("https://outside.invalid/page")


def test_exact_entry_canonicalization_rejects_siblings() -> None:
    provenance = LiveFetchProvenance.create(
        apex_hostname="example.test",
        entry_urls=("HTTPS://CDN.INVALID:443/a/../asset#ignored",),
    )

    assert provenance.admits("https://cdn.invalid/asset")
    assert not provenance.admits("https://cdn.invalid/asset?different=1")
    assert not provenance.admits("https://cdn.invalid/sibling")


@pytest.mark.parametrize(
    "entry_url",
    (
        "file:///tmp/private",
        "https://user:secret@example.test/",
        "https://example.test/%zz",
        " https://example.test/",
    ),
)
def test_invalid_host_seed_is_rejected(entry_url: str) -> None:
    with pytest.raises(ValueError, match="entry URL is invalid"):
        LiveFetchProvenance.create(
            apex_hostname="example.test",
            entry_urls=(entry_url,),
        )


def test_capabilities_never_share_published_facts() -> None:
    first = LiveFetchProvenance.create(apex_hostname="example.test")
    second = LiveFetchProvenance.create(apex_hostname="example.test")

    first.publish(["https://cdn.invalid/exact"])

    assert first.admits("https://cdn.invalid/exact")
    assert not second.admits("https://cdn.invalid/exact")
