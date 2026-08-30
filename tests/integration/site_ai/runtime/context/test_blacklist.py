from __future__ import annotations

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from site_package_sdk import UrlCandidate

import aichiver.site_ai.extensions.blacklist as blacklist_module
from aichiver.db.models import SiteAiPackage
from aichiver.site_ai.extensions.blacklist import ApexBlacklist, load_apex_blacklist

pytestmark = pytest.mark.integration


def test_apex_blacklist_matches_only_registrable_apex() -> None:
    blacklist = ApexBlacklist(("blocked.com", "other.co.uk"))

    assert blacklist.matches("https://blocked.com/") is True
    assert blacklist.matches("https://deep.blocked.com/anything?q=1") is True
    assert blacklist.matches("http://a.b.other.co.uk/path") is True
    assert blacklist.matches("https://notblocked.com/") is False
    assert blacklist.matches("https://blocked.com.evil.net/") is False


def test_apex_blacklist_rejects_non_apex_entries() -> None:
    with pytest.raises(ValueError, match="registrable apex"):
        ApexBlacklist(("www.blocked.com",))


def test_blacklist_loads_once_and_stays_in_memory(
    direct_adapter_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = direct_adapter_session
    monkeypatch.setattr(blacklist_module, "_SINGLETON", None)
    db.add(SiteAiPackage(id=0, is_active=True))
    db.flush()
    db.execute(
        sa.text("INSERT INTO apex_domains (id, apex_hostname) VALUES (101, 'blocked.com')")
    )
    db.execute(
        sa.text("INSERT INTO apex_blacklist (apex_domain_id) VALUES (101)")
    )

    first = load_apex_blacklist(db)
    assert first.matches("https://deep.blocked.com/path") is True

    db.execute(
        sa.text("INSERT INTO apex_domains (id, apex_hostname) VALUES (102, 'later.com')")
    )
    db.execute(
        sa.text("INSERT INTO apex_blacklist (apex_domain_id) VALUES (102)")
    )
    second = load_apex_blacklist(db)

    assert second is first
    assert second.matches("https://later.com/") is False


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
