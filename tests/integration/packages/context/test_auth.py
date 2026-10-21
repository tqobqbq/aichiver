from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from site_package_sdk.rpc import error_message

from aichiver.db.models import SiteAccount
from aichiver.packages.context.auth import DirectAuth


def _cookie(value: str = "session") -> dict[str, object]:
    return {
        "name": "sid", "value": value, "domain": "login.example.com", "path": "/",
        "secure": True, "httpOnly": True, "sameSite": "Lax", "hostOnly": True,
    }


def test_accounts_share_canonical_site_and_keep_aliases_separate(
    postgres_session: Session,
) -> None:
    auth = DirectAuth(postgres_session)
    assert auth.list_accounts("example.com") == []
    assert auth.get_credentials("example.com", "missing") is None
    assert auth.get_cookies("example.com", "missing") == []
    assert not auth.delete_account("example.com", "missing")

    auth.set_credentials("LOGIN.Example.COM", "personal", username="alice", password="secret")
    auth.set_credentials("example.com", "work", username="bob", password="")
    auth.set_cookies("www.example.com", "cookie-only", [_cookie()])
    auth.set_credentials("other.com", "personal", username="carol", password="other")

    assert auth.list_accounts("deep.example.com") == [
        {"name": "cookie-only", "username": None, "has_password": False},
        {"name": "personal", "username": "alice", "has_password": True},
        {"name": "work", "username": "bob", "has_password": True},
    ]
    assert auth.get_credentials("example.com", "personal") == {"username": "alice", "password": "secret"}
    assert auth.get_credentials("example.com", "work") == {"username": "bob", "password": ""}
    assert auth.get_credentials("example.com", "cookie-only") is None
    assert auth.get_credentials("other.com", "personal") == {"username": "carol", "password": "other"}
    assert auth.delete_account("example.com", "personal")
    assert auth.get_credentials("example.com", "personal") is None
    assert len(auth.list_accounts("example.com")) == 2
    assert len(auth.list_accounts("other.com")) == 1


def test_credentials_and_cookie_snapshots_replace_independently(
    postgres_session: Session,
) -> None:
    auth = DirectAuth(postgres_session)
    cookie = _cookie()
    del cookie["path"]
    cookie["expires"] = 1  # Storage does not interpret expiry or discard input cookies.
    auth.set_cookies("example.com", "personal", [cookie])
    expected = {**cookie, "path": "/"}
    auth.set_credentials("example.com", "personal", username="", password="")
    assert auth.get_cookies("example.com", "personal") == [expected]
    assert auth.get_credentials("example.com", "personal") == {"username": "", "password": ""}

    auth.set_cookies("example.com", "personal", [_cookie("renewed")])
    assert auth.get_cookies("example.com", "personal") == [_cookie("renewed")]
    assert auth.get_credentials("example.com", "personal") == {"username": "", "password": ""}
    auth.set_credentials("example.com", "personal", username=None, password=None)
    assert auth.get_credentials("example.com", "personal") is None
    assert auth.get_cookies("example.com", "personal") == [_cookie("renewed")]
    auth.set_cookies("example.com", "personal", [])
    assert auth.get_cookies("example.com", "personal") == []
    assert auth.list_accounts("example.com") == [
        {"name": "personal", "username": None, "has_password": False},
    ]


def test_accounts_commit_and_roll_back_with_the_callers_transaction(
    postgres_session_factory: sessionmaker[Session],
) -> None:
    sessions = postgres_session_factory
    with sessions() as db:
        auth = DirectAuth(db)
        auth.set_credentials("example.com", "personal", username="alice", password="original")
        auth.set_cookies("example.com", "personal", [_cookie("original")])
        db.commit()
        auth.set_credentials("example.com", "personal", username="alice", password="candidate")
        auth.set_cookies("example.com", "personal", [_cookie("candidate")])
        auth.set_cookies("example.com", "candidate-only", [_cookie()])
        db.rollback()
    with sessions() as db:
        auth = DirectAuth(db)
        assert auth.get_credentials("example.com", "personal") == {"username": "alice", "password": "original"}
        assert auth.get_cookies("example.com", "personal") == [_cookie("original")]
        assert auth.get_cookies("example.com", "candidate-only") == []
        assert len(auth.list_accounts("example.com")) == 1
        assert auth.delete_account("example.com", "personal")
        db.rollback()
        assert auth.get_cookies("example.com", "personal") == [_cookie("original")]


def test_stale_cookie_writer_preserves_new_credentials_and_reverse(
    postgres_session_factory: sessionmaker[Session],
) -> None:
    sessions = postgres_session_factory
    with sessions.begin() as db:
        auth = DirectAuth(db)
        auth.set_credentials("example.com", "personal", username="alice", password="old")
        auth.set_cookies("example.com", "personal", [_cookie("old")])

    with sessions() as stale:
        auth = DirectAuth(stale)
        assert auth.get_credentials("example.com", "personal")["password"] == "old"
        with sessions.begin() as writer:
            DirectAuth(writer).set_credentials("example.com", "personal", username="alice", password="new")
        auth.set_cookies("example.com", "personal", [_cookie("renewed")])
        stale.commit()
        assert auth.get_credentials("example.com", "personal")["password"] == "new"
        with sessions.begin() as writer:
            DirectAuth(writer).set_cookies("example.com", "personal", [_cookie("latest")])
        auth.set_credentials("example.com", "personal", username="alice", password="latest")
        stale.commit()
        assert auth.get_cookies("example.com", "personal") == [_cookie("latest")]


def test_auth_rejects_incomplete_storage_inputs_without_writes(
    postgres_session: Session,
) -> None:
    auth = DirectAuth(postgres_session)
    for site in ("", "https://example.com", "localhost", "127.0.0.1"):
        with pytest.raises(ValueError, match="site"):
            auth.list_accounts(site)
    with pytest.raises(ValueError, match="account"):
        auth.set_cookies("example.com", " ", [])
    for username, password in ((None, "secret"), ("alice", None), ("alice", 1)):
        with pytest.raises(ValueError, match="username and password"):
            auth.set_credentials("example.com", "personal", username=username, password=password)
    for cookie in (
        {"name": "sid", "value": "value"},
        {"name": "sid", "value": "value", "domain": ""},
        {"name": "sid", "value": None, "domain": "example.com"},
        {**_cookie(), "path": "relative"},
    ):
        with pytest.raises(ValueError, match="cookie"):
            auth.set_cookies("example.com", "personal", [cookie])
    with pytest.raises(TypeError, match="sequence"):
        auth.set_cookies("example.com", "personal", "")
    with pytest.raises(TypeError, match="mapping"):
        auth.set_cookies("example.com", "personal", ["cookie"])
    assert postgres_session.scalars(select(SiteAccount)).all() == []


def test_incomplete_credentials_from_raw_sql_are_unavailable(postgres_session: Session) -> None:
    postgres_session.add(SiteAccount(site="example.com", name="partial", username="alice"))
    assert DirectAuth(postgres_session).get_credentials("example.com", "partial") is None


@pytest.mark.parametrize("method", ["set_credentials", "set_cookies"])
def test_database_errors_do_not_expose_credentials_in_rpc_diagnostics(
    postgres_session: Session, method: str,
) -> None:
    auth = DirectAuth(postgres_session)
    marker = "auth-storage-sensitive-value"
    secret = marker + "\0"  # PostgreSQL rejects NUL in both text and JSONB.
    with pytest.raises(RuntimeError, match=f"auth.{method} database operation failed") as caught:
        if method == "set_credentials":
            auth.set_credentials("example.com", "private", username="alice", password=secret)
        else:
            auth.set_cookies("example.com", "private", [_cookie(secret)])

    message = error_message(caught.value)
    assert marker not in str(message[1])
    assert marker not in message[2]
    assert "[parameters:" not in message[2]
    assert "DETAIL:" not in message[2]
    # The adapter does not hide the failed transaction or commit/rollback it.
    assert postgres_session.in_transaction()
    postgres_session.rollback()
    assert auth.list_accounts("example.com") == []
