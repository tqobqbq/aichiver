from __future__ import annotations

import pytest

from sqlalchemy import Engine

from sqlalchemy.orm import Session

from aichiver.capture.escalation.session import ApexSessionStore

from aichiver.db.models import ApexDomain, ApexSession, SiteAiPackage


@pytest.fixture()
def db(postgres_database_engine: Engine):
    with Session(postgres_database_engine) as session:
        session.add(SiteAiPackage(id=0, is_active=True))
        session.flush()
        session.add(ApexDomain(id=42, apex_hostname="cookies.example"))
        session.commit()
        yield session


def test_session_store_round_trip_and_timestamp(db: Session) -> None:
    store = ApexSessionStore(db)
    state = store.load(42)
    assert state.tier_floor == "requests"
    state.tier_floor = "browser"
    state.auth_state = "logged_in"
    state.flags = {"behind_cloudflare": True}
    state.merge_cookie_list(
        [{"name": "sid", "value": "a", "domain": "x.com", "path": "/"}]
    )
    store.save(state)
    db.commit()

    row = db.query(ApexSession).one()
    assert row.browser_floor is True
    assert row.login_succeeded is True
    assert row.cookies_updated_at is not None
    assert row.last_login_at is not None

    reloaded = ApexSessionStore(db).load(42)
    assert reloaded.tier_floor == "browser"
    assert reloaded.auth_state == "logged_in"
    assert reloaded.flags == {"behind_cloudflare": True}
    assert reloaded.has_cookies()
