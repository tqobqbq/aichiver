from __future__ import annotations

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from aichiver.crawl.blacklist import ApexBlacklist
from aichiver.db.models import SiteAiPackage

pytestmark = pytest.mark.integration


def test_apex_blacklist_matches_only_registrable_apex() -> None:
    blacklist = ApexBlacklist(("blocked.com", "other.co.uk"))

    assert blacklist.matches("https://blocked.com/") is True
    assert blacklist.matches("https://deep.blocked.com/anything?q=1") is True
    assert blacklist.matches("http://a.b.other.co.uk/path") is True
    assert blacklist.matches("https://notblocked.com/") is False
    assert blacklist.matches("https://blocked.com.evil.net/") is False


def test_loaded_blacklist_is_a_snapshot_of_the_database(direct_adapter_session: Session) -> None:
    db = direct_adapter_session
    db.add(SiteAiPackage(id=0, is_active=True))
    db.flush()
    for apex_id, hostname in ((101, "blocked.com"), (102, "later.com")):
        db.execute(sa.text("INSERT INTO apex_domains (id, apex_hostname) VALUES (:id, :hostname)"), {"id": apex_id, "hostname": hostname})
    db.execute(sa.text("INSERT INTO apex_blacklist (apex_domain_id) VALUES (101)"))

    loaded = ApexBlacklist.load(db)
    db.execute(sa.text("INSERT INTO apex_blacklist (apex_domain_id) VALUES (102)"))

    assert loaded.matches("https://deep.blocked.com/path") is True
    assert loaded.matches("https://later.com/") is False
    assert ApexBlacklist.load(db).matches("https://later.com/") is True
