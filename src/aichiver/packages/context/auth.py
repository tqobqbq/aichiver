"""Transaction-bound storage for script-selected site accounts."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from functools import wraps

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from site_package_sdk.auth import AccountInfo, Credentials

from aichiver.db.models import SiteAccount
from aichiver.integer_limits import SIGNED_INT16_MAX, SIGNED_INT32_MIN, SIGNED_INT32_MAX


def _redact_database_error(method):
    @wraps(method)
    def invoke(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except SQLAlchemyError as error:
            # SQLAlchemy parameters and server details can contain credentials.
            # Keep failure visible; the enclosing SDK stage still rolls back.
            raise RuntimeError(
                f"auth.{method.__name__} database operation failed ({type(error).__name__})"
            ) from None

    return invoke


class DirectAuth:
    """Store accounts in the caller's transaction, without logging in or committing."""

    def __init__(self, session: Session) -> None:
        self._session = session

    @_redact_database_error
    def list_accounts(self, apex_domain_id: int) -> list[AccountInfo]:
        """List numbered accounts without exposing passwords or cookies."""
        _apex_id(apex_domain_id)
        self._session.flush()
        rows = self._session.execute(
            select(
                SiteAccount.account_id,
                SiteAccount.username,
                SiteAccount.password.is_not(None).label("has_password"),
            )
            .where(SiteAccount.apex_domain_id == apex_domain_id)
            .order_by(SiteAccount.account_id)
        )
        return [
            {"account_id": row.account_id, "username": row.username, "has_password": row.has_password}
            for row in rows
        ]

    @_redact_database_error
    def get_credentials(self, apex_domain_id: int, account_id: int = 0) -> Credentials | None:
        """Return a complete username/password pair, or None when unavailable."""
        _identity(apex_domain_id, account_id)
        self._session.flush()
        row = self._session.execute(
            select(SiteAccount.username, SiteAccount.password).where(
                SiteAccount.apex_domain_id == apex_domain_id, SiteAccount.account_id == account_id,
            )
        ).one_or_none()
        if row is None or row.username is None or row.password is None:
            return None
        return {"username": row.username, "password": row.password}

    @_redact_database_error
    def set_credentials(
        self,
        apex_domain_id: int,
        account_id: int = 0,
        *,
        username: str | None,
        password: str | None,
    ) -> None:
        """Replace both credentials; two None values clear them and preserve cookies."""
        if not (
            (username is None and password is None)
            or (isinstance(username, str) and isinstance(password, str))
        ):
            raise ValueError("username and password must both be strings or both be None")
        self._replace(apex_domain_id, account_id, username=username, password=password)

    @_redact_database_error
    def get_cookies(self, apex_domain_id: int, account_id: int = 0) -> list[dict[str, object]]:
        """Return the stored cookie snapshot, or [] when the account is absent."""
        _identity(apex_domain_id, account_id)
        self._session.flush()
        cookies = self._session.scalar(
            select(SiteAccount.cookies).where(
                SiteAccount.apex_domain_id == apex_domain_id, SiteAccount.account_id == account_id,
            )
        )
        return [] if cookies is None else cookies

    @_redact_database_error
    def set_cookies(
        self,
        apex_domain_id: int,
        account_id: int,
        cookies: Sequence[Mapping[str, object]],
    ) -> None:
        """Replace the cookie snapshot (including []), preserving credentials."""
        self._replace(apex_domain_id, account_id, cookies=_cookies(cookies))

    @_redact_database_error
    def delete_account(self, apex_domain_id: int, account_id: int = 0) -> bool:
        """Delete credentials and cookies together; return whether the account existed."""
        _identity(apex_domain_id, account_id)
        self._session.flush()
        return self._session.execute(
            delete(SiteAccount)
            .where(SiteAccount.apex_domain_id == apex_domain_id, SiteAccount.account_id == account_id)
            .returning(SiteAccount.account_id)
        ).scalar_one_or_none() is not None

    def _replace(self, apex_domain_id: int, account_id: int, **values: object) -> None:
        _identity(apex_domain_id, account_id)
        self._session.flush()
        self._session.execute(
            insert(SiteAccount)
            .values(apex_domain_id=apex_domain_id, account_id=account_id, **values)
            .on_conflict_do_update(
                index_elements=[SiteAccount.apex_domain_id, SiteAccount.account_id], set_=values,
            )
        )


def _apex_id(apex_domain_id: int) -> None:
    if type(apex_domain_id) is not int or not SIGNED_INT32_MIN <= apex_domain_id <= SIGNED_INT32_MAX:
        raise ValueError("apex_domain_id must be a signed 32-bit integer")


def _identity(apex_domain_id: int, account_id: int) -> None:
    _apex_id(apex_domain_id)
    if type(account_id) is not int or not 0 <= account_id <= SIGNED_INT16_MAX:
        raise ValueError("account_id must be an integer between 0 and 32767")


def _cookies(cookies: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    if isinstance(cookies, (str, bytes)) or not isinstance(cookies, Sequence):
        raise TypeError("cookies must be a sequence of cookie mappings")
    result: list[dict[str, object]] = []
    for cookie in cookies:
        if not isinstance(cookie, Mapping):
            raise TypeError("each cookie must be a mapping")
        for field in ("name", "value", "domain"):
            value = cookie.get(field)
            if not isinstance(value, str) or (field != "value" and not value):
                raise ValueError(f"cookie {field} must be a string (non-empty except value)")
        path = cookie.get("path", "/")
        if not isinstance(path, str) or not path.startswith("/"):
            raise ValueError("cookie path must start with /")
        result.append({**cookie, "path": path})
    return result


__all__ = ["AccountInfo", "Credentials", "DirectAuth"]
