from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from site_package_sdk.rpc import error_message

from aichiver.db.models import ApexDomain, SiteAccount
from aichiver.packages.context.auth import DirectAuth


_APEX = -17
_OTHER_APEX = 0


@pytest.fixture(autouse=True)
def registered_apexes(postgres_session_factory: sessionmaker[Session]) -> None:
    with postgres_session_factory.begin() as db:
        db.add_all([
            ApexDomain(id=_APEX, apex_hostname="example.com"),
            ApexDomain(id=_OTHER_APEX, apex_hostname="other.com"),
        ])


def _cookie(value: str = "session") -> dict[str, object]:
    return {
        "name": "sid", "value": value, "domain": "login.example.com", "path": "/",
        "secure": True, "httpOnly": True, "sameSite": "Lax", "hostOnly": True,
    }


def test_numbered_accounts_are_separate_within_each_apex(
    postgres_session: Session,
) -> None:
    auth = DirectAuth(postgres_session)
    assert auth.list_accounts(_APEX) == []
    assert auth.get_credentials(_APEX, 3) is None
    assert auth.get_cookies(_APEX, 3) == []
    assert not auth.delete_account(_APEX, 3)

    auth.set_credentials(_APEX, 0, username="alice", password="secret")
    auth.set_credentials(_APEX, 1, username="bob", password="")
    auth.set_cookies(_APEX, 2, [_cookie()])
    auth.set_credentials(_OTHER_APEX, 0, username="carol", password="other")

    assert auth.list_accounts(_APEX) == [
        {"account_id": 0, "username": "alice", "has_password": True},
        {"account_id": 1, "username": "bob", "has_password": True},
        {"account_id": 2, "username": None, "has_password": False},
    ]
    assert auth.get_credentials(_APEX, 0) == {"username": "alice", "password": "secret"}
    assert auth.get_credentials(_APEX, 1) == {"username": "bob", "password": ""}
    assert auth.get_credentials(_APEX, 2) is None
    assert auth.get_credentials(_OTHER_APEX, 0) == {"username": "carol", "password": "other"}
    assert auth.delete_account(_APEX, 0)
    assert auth.get_credentials(_APEX, 0) is None
    assert len(auth.list_accounts(_APEX)) == 2
    assert len(auth.list_accounts(_OTHER_APEX)) == 1


def test_credentials_and_cookie_snapshots_replace_independently(
    postgres_session: Session,
) -> None:
    auth = DirectAuth(postgres_session)
    cookie = _cookie()
    del cookie["path"]
    cookie["expires"] = 1  # Storage does not interpret expiry or discard input cookies.
    auth.set_cookies(_APEX, 0, [cookie])
    expected = {**cookie, "path": "/"}
    auth.set_credentials(_APEX, 0, username="", password="")
    assert auth.get_cookies(_APEX, 0) == [expected]
    assert auth.get_credentials(_APEX, 0) == {"username": "", "password": ""}

    auth.set_cookies(_APEX, 0, [_cookie("renewed")])
    assert auth.get_cookies(_APEX, 0) == [_cookie("renewed")]
    assert auth.get_credentials(_APEX, 0) == {"username": "", "password": ""}
    auth.set_credentials(_APEX, 0, username=None, password=None)
    assert auth.get_credentials(_APEX, 0) is None
    assert auth.get_cookies(_APEX, 0) == [_cookie("renewed")]
    auth.set_cookies(_APEX, 0, [])
    assert auth.get_cookies(_APEX, 0) == []
    assert auth.list_accounts(_APEX) == [
        {"account_id": 0, "username": None, "has_password": False},
    ]


def test_accounts_commit_and_roll_back_with_the_callers_transaction(
    postgres_session_factory: sessionmaker[Session],
) -> None:
    sessions = postgres_session_factory
    with sessions() as db:
        auth = DirectAuth(db)
        auth.set_credentials(_APEX, 0, username="alice", password="original")
        auth.set_cookies(_APEX, 0, [_cookie("original")])
        db.commit()
        auth.set_credentials(_APEX, 0, username="alice", password="candidate")
        auth.set_cookies(_APEX, 0, [_cookie("candidate")])
        auth.set_cookies(_APEX, 4, [_cookie()])
        db.rollback()
    with sessions() as db:
        auth = DirectAuth(db)
        assert auth.get_credentials(_APEX, 0) == {"username": "alice", "password": "original"}
        assert auth.get_cookies(_APEX, 0) == [_cookie("original")]
        assert auth.get_cookies(_APEX, 4) == []
        assert len(auth.list_accounts(_APEX)) == 1
        assert auth.delete_account(_APEX, 0)
        db.rollback()
        assert auth.get_cookies(_APEX, 0) == [_cookie("original")]


def test_stale_cookie_writer_preserves_new_credentials_and_reverse(
    postgres_session_factory: sessionmaker[Session],
) -> None:
    sessions = postgres_session_factory
    with sessions.begin() as db:
        auth = DirectAuth(db)
        auth.set_credentials(_APEX, 0, username="alice", password="old")
        auth.set_cookies(_APEX, 0, [_cookie("old")])

    with sessions() as stale:
        auth = DirectAuth(stale)
        assert auth.get_credentials(_APEX, 0)["password"] == "old"
        with sessions.begin() as writer:
            DirectAuth(writer).set_credentials(_APEX, 0, username="alice", password="new")
        auth.set_cookies(_APEX, 0, [_cookie("renewed")])
        stale.commit()
        assert auth.get_credentials(_APEX, 0)["password"] == "new"
        with sessions.begin() as writer:
            DirectAuth(writer).set_cookies(_APEX, 0, [_cookie("latest")])
        auth.set_credentials(_APEX, 0, username="alice", password="latest")
        stale.commit()
        assert auth.get_cookies(_APEX, 0) == [_cookie("latest")]


def test_auth_rejects_incomplete_storage_inputs_without_writes(
    postgres_session: Session,
) -> None:
    auth = DirectAuth(postgres_session)
    for apex_id in ("example.com", True, 1.0, -(1 << 31) - 1, 1 << 31):
        with pytest.raises(ValueError, match="apex_domain_id"):
            auth.list_accounts(apex_id)
    for account_id in ("personal", True, 1.0, -1, 32768):
        with pytest.raises(ValueError, match="account_id"):
            auth.set_cookies(_APEX, account_id, [])
    for username, password in ((None, "secret"), ("alice", None), ("alice", 1)):
        with pytest.raises(ValueError, match="username and password"):
            auth.set_credentials(_APEX, 0, username=username, password=password)
    for cookie in (
        {"name": "sid", "value": "value"},
        {"name": "sid", "value": "value", "domain": ""},
        {"name": "sid", "value": None, "domain": "example.com"},
        {**_cookie(), "path": "relative"},
    ):
        with pytest.raises(ValueError, match="cookie"):
            auth.set_cookies(_APEX, 0, [cookie])
    with pytest.raises(TypeError, match="sequence"):
        auth.set_cookies(_APEX, 0, "")
    with pytest.raises(TypeError, match="mapping"):
        auth.set_cookies(_APEX, 0, ["cookie"])
    assert postgres_session.scalars(select(SiteAccount)).all() == []


def test_incomplete_credentials_from_raw_sql_are_unavailable(postgres_session: Session) -> None:
    postgres_session.add(SiteAccount(apex_domain_id=_APEX, account_id=5, username="alice"))
    assert DirectAuth(postgres_session).get_credentials(_APEX, 5) is None


@pytest.mark.parametrize("method", ["set_credentials", "set_cookies"])
def test_database_errors_do_not_expose_credentials_in_rpc_diagnostics(
    postgres_session: Session, method: str,
) -> None:
    auth = DirectAuth(postgres_session)
    marker = "auth-storage-sensitive-value"
    secret = marker + "\0"  # PostgreSQL rejects NUL in both text and JSONB.
    with pytest.raises(RuntimeError, match=f"auth.{method} database operation failed") as caught:
        if method == "set_credentials":
            auth.set_credentials(_APEX, 6, username="alice", password=secret)
        else:
            auth.set_cookies(_APEX, 6, [_cookie(secret)])

    message = error_message(caught.value)
    assert marker not in str(message[1])
    assert marker not in message[2]
    assert "[parameters:" not in message[2]
    assert "DETAIL:" not in message[2]
    # The adapter does not hide the failed transaction or commit/rollback it.
    assert postgres_session.in_transaction()
    postgres_session.rollback()
    assert auth.list_accounts(_APEX) == []


def test_account_zero_default_and_smallint_upper_bound(postgres_session: Session) -> None:
    auth = DirectAuth(postgres_session)
    auth.set_credentials(_APEX, username="default", password="secret")
    auth.set_credentials(_APEX, 32767, username="last", password="secret")
    assert auth.get_credentials(_APEX)["username"] == "default"
    assert [row["account_id"] for row in auth.list_accounts(_APEX)] == [0, 32767]
    assert auth.delete_account(_APEX)
    assert auth.get_credentials(_APEX) is None


def test_unknown_apex_reads_are_empty_and_writes_require_registration(postgres_session: Session) -> None:
    auth = DirectAuth(postgres_session)
    assert auth.list_accounts(999) == []
    assert auth.get_credentials(999) is None
    assert auth.get_cookies(999) == []
    assert not auth.delete_account(999)
    assert postgres_session.get(ApexDomain, 999) is None
    with pytest.raises(RuntimeError, match="auth.set_cookies database operation failed"):
        auth.set_cookies(999, 0, [])
    postgres_session.rollback()
    assert postgres_session.get(ApexDomain, 999) is None
