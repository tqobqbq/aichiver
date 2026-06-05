from __future__ import annotations

from unittest.mock import MagicMock, patch

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.capture.escalation import session as session_mod
from webarchiver.capture.escalation.session import (
    ApexSessionState,
    ApexSessionStore,
    merge_cookies,
    storage_state_to_httpx,
)
from webarchiver.capture.requests_capture import fetch_url
from webarchiver.db.models import ApexSession
from webarchiver.db.session import Base


def _memory_session():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, future=True)(), engine


def test_storage_state_to_httpx_and_back() -> None:
    state = {"cookies": [{"name": "sid", "value": "abc", "domain": "example.com", "path": "/"}], "origins": []}
    jar = storage_state_to_httpx(state)
    assert jar.get("sid", domain="example.com") == "abc"


def test_cookie_fidelity_preserves_secure_expires_httponly() -> None:
    state = {
        "cookies": [
            {"name": "sid", "value": "v", "domain": "example.com", "path": "/", "secure": True, "expires": 9999999999, "httpOnly": True}
        ],
        "origins": [],
    }
    jar = storage_state_to_httpx(state)
    cookie = next(iter(jar.jar))
    assert cookie.secure is True
    assert cookie.expires == 9999999999
    assert cookie.has_nonstandard_attr("HttpOnly")


def test_merge_keeps_attributes_and_localstorage_origins() -> None:
    state = ApexSessionState(apex_domain_id=1)
    state.merge_cookie_list([{"name": "sid", "value": "v", "domain": "x.com", "path": "/", "secure": True}])
    assert state.cookies["cookies"][0]["secure"] is True
    state.merge_storage_state(
        {"cookies": [], "origins": [{"origin": "https://x.com", "localStorage": [{"name": "t", "value": "tok"}]}]}
    )
    assert state.cookies["origins"][0]["localStorage"][0]["value"] == "tok"


def test_merge_cookies_collapses_by_key_and_lets_new_win() -> None:
    state = {"cookies": [{"name": "sid", "value": "old", "domain": "example.com", "path": "/"}], "origins": []}
    merged = merge_cookies(state, [{"name": "sid", "value": "new", "domain": "example.com", "path": "/"}])
    assert len(merged["cookies"]) == 1
    assert merged["cookies"][0]["value"] == "new"
    merged2 = merge_cookies(merged, [{"name": "csrf", "value": "t", "domain": "example.com", "path": "/"}])
    assert {c["name"] for c in merged2["cookies"]} == {"sid", "csrf"}


def test_session_state_merge_helpers() -> None:
    state = ApexSessionState(apex_domain_id=1)
    assert not state.has_cookies()
    state.merge_cookie_list([{"name": "sid", "value": "a", "domain": "x.com", "path": "/"}])
    assert state.has_cookies()
    state.merge_storage_state({"cookies": [{"name": "k", "value": "v", "domain": "x.com", "path": "/"}], "origins": []})
    assert {c["name"] for c in state.cookies["cookies"]} == {"sid", "k"}


def test_session_store_round_trip_and_timestamp() -> None:
    db, engine = _memory_session()
    try:
        store = ApexSessionStore(db)
        state = store.load(42)
        assert state.tier_floor == "requests"
        state.tier_floor = "browser"
        state.auth_state = "logged_in"
        state.flags = {"behind_cloudflare": True}
        state.merge_cookie_list([{"name": "sid", "value": "a", "domain": "x.com", "path": "/"}])
        store.save(state)
        db.commit()

        row = db.query(ApexSession).one()
        assert row.tier_floor == "browser"
        assert row.cookies_updated_at is not None
        assert row.last_login_at is not None

        reloaded = ApexSessionStore(db).load(42)
        assert reloaded.tier_floor == "browser"
        assert reloaded.auth_state == "logged_in"
        assert reloaded.flags == {"behind_cloudflare": True}
        assert reloaded.has_cookies()
    finally:
        db.close()
        engine.dispose()


def test_fetch_url_passes_cookies_and_returns_set_cookies() -> None:
    response = MagicMock()
    response.headers = {"content-type": "text/html"}
    response.text = "<html>ok</html>"
    response.content = b"<html>ok</html>"
    response.url = "https://example.com/"
    response.status_code = 200

    returned_jar = httpx.Cookies()
    returned_jar.set("sid", "fresh", domain="example.com", path="/")
    client = MagicMock()
    client.__enter__.return_value = client
    client.get.return_value = response
    client.cookies = returned_jar

    seed = httpx.Cookies()
    seed.set("prior", "1", domain="example.com", path="/")
    with patch("webarchiver.capture.requests_capture.httpx.Client", return_value=client) as mock_client:
        result = fetch_url("https://example.com/", cookies=seed)

    assert mock_client.call_args.kwargs["cookies"] is seed
    names = {c["name"] for c in result.metadata["cookies"]}
    assert "sid" in names
