from __future__ import annotations

import pytest
from sqlalchemy import Engine, inspect
from sqlalchemy.orm import Session

from webarchiver.db.models import (
    ApexCredential,
    ApexDomain,
    ApexSession,
    ProxyEndpoint,
    SiteAiPackage,
)


@pytest.fixture()
def db(postgres_database_engine: Engine):
    with Session(postgres_database_engine) as session:
        session.add(SiteAiPackage(id=0, is_active=True))
        session.flush()
        session.add(ApexDomain(id=1, apex_hostname="example.com"))
        session.commit()
        yield session


def test_escalation_tables_are_created(postgres_database_engine: Engine) -> None:
    names = set(inspect(postgres_database_engine).get_table_names())
    assert {"apex_sessions", "apex_credentials", "proxy_endpoints"} <= names


def test_apex_session_round_trip(db: Session) -> None:
    proxy = ProxyEndpoint(proxy_url="http://proxy.local:8080", label="pool-1")
    db.add(proxy)
    db.flush()
    session = ApexSession(
        apex_domain_id=1,
        cookies_json={"cookies": [{"name": "sid", "value": "x"}], "origins": []},
        sticky_proxy_id=proxy.id,
        login_succeeded=True,
        browser_floor=True,
        flags_json={"behind_cloudflare": True},
    )
    db.add(session)
    db.commit()
    loaded = db.query(ApexSession).one()
    assert loaded.cookies_json["cookies"][0]["name"] == "sid"
    assert loaded.login_succeeded is True
    assert loaded.browser_floor is True
    assert loaded.flags_json["behind_cloudflare"] is True


def test_credential_round_trip(db: Session) -> None:
    db.add(
        ApexCredential(
            apex_domain_id=1,
            login_url="https://example.com/login",
            username_enc="gAAAA-user",
            secret_enc="gAAAA-secret",
        )
    )
    db.commit()
    assert db.query(ApexCredential).one().secret_enc == "gAAAA-secret"


def test_escalation_orm_uses_real_boolean_columns_without_wire_aliases() -> None:
    session_columns = ApexSession.__table__.c
    credential_columns = ApexCredential.__table__.c

    assert {"login_succeeded", "browser_floor"}.issubset(session_columns.keys())
    assert {"auth_state", "tier_floor"}.isdisjoint(session_columns.keys())
    assert "browser_login" in credential_columns.keys()
    assert "login_kind" not in credential_columns.keys()
