from __future__ import annotations

from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from webarchiver.db.enums import CaptureStatus
from webarchiver.db.models import (
    ApexCredential,
    ApexDomain,
    ApexSession,
    ProxyEndpoint,
)
from webarchiver.db.session import Base


def _memory_session():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, future=True)(), engine


def test_escalation_tables_are_created() -> None:
    _, engine = _memory_session()
    names = set(inspect(engine).get_table_names())
    assert {"apex_sessions", "apex_credentials", "proxy_endpoints"} <= names
    engine.dispose()


def test_apex_session_round_trip() -> None:
    db, engine = _memory_session()
    try:
        proxy = ProxyEndpoint(proxy_url="http://proxy.local:8080", label="pool-1")
        db.add(proxy)
        db.flush()
        session = ApexSession(
            apex_domain_id=1,
            cookies_json={"cookies": [{"name": "sid", "value": "x"}], "origins": []},
            sticky_proxy_id=proxy.id,
            auth_state="logged_in",
            tier_floor="browser",
            flags_json={"behind_cloudflare": True},
        )
        db.add(session)
        db.commit()
        loaded = db.query(ApexSession).one()
        assert loaded.cookies_json["cookies"][0]["name"] == "sid"
        assert loaded.tier_floor == "browser"
        assert loaded.flags_json["behind_cloudflare"] is True
    finally:
        db.close()
        engine.dispose()


def test_credential_round_trip() -> None:
    db, engine = _memory_session()
    try:
        db.add(ApexDomain(apex_hostname="example.com"))
        db.flush()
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
    finally:
        db.close()
        engine.dispose()


def test_capture_status_has_escalation_values() -> None:
    assert CaptureStatus.CHALLENGED.value == "challenged"
    assert CaptureStatus.BLOCKED.value == "blocked"
