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
from aichiver.url_identity import registrable_apex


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
    def list_accounts(self, site: str) -> list[AccountInfo]:
        """List stable account aliases without exposing passwords or cookies."""
        self._session.flush()
        rows = self._session.execute(
            select(
                SiteAccount.name,
                SiteAccount.username,
                SiteAccount.password.is_not(None).label("has_password"),
            )
            .where(SiteAccount.site == _site(site))
            .order_by(SiteAccount.name)
        )
        return [
            {"name": row.name, "username": row.username, "has_password": row.has_password}
            for row in rows
        ]

    @_redact_database_error
    def get_credentials(self, site: str, account: str) -> Credentials | None:
        """Return a complete username/password pair, or None when unavailable."""
        site, account = _identity(site, account)
        self._session.flush()
        row = self._session.execute(
            select(SiteAccount.username, SiteAccount.password).where(
                SiteAccount.site == site, SiteAccount.name == account,
            )
        ).one_or_none()
        if row is None or row.username is None or row.password is None:
            return None
        return {"username": row.username, "password": row.password}

    @_redact_database_error
    def set_credentials(
        self,
        site: str,
        account: str,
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
        self._replace(site, account, username=username, password=password)

    @_redact_database_error
    def get_cookies(self, site: str, account: str) -> list[dict[str, object]]:
        """Return the stored cookie snapshot, or [] when the account is absent."""
        site, account = _identity(site, account)
        self._session.flush()
        cookies = self._session.scalar(
            select(SiteAccount.cookies).where(
                SiteAccount.site == site, SiteAccount.name == account,
            )
        )
        return [] if cookies is None else cookies

    @_redact_database_error
    def set_cookies(
        self,
        site: str,
        account: str,
        cookies: Sequence[Mapping[str, object]],
    ) -> None:
        """Replace the cookie snapshot (including []), preserving credentials."""
        self._replace(site, account, cookies=_cookies(cookies))

    @_redact_database_error
    def delete_account(self, site: str, account: str) -> bool:
        """Delete credentials and cookies together; return whether the account existed."""
        site, account = _identity(site, account)
        self._session.flush()
        return self._session.execute(
            delete(SiteAccount)
            .where(SiteAccount.site == site, SiteAccount.name == account)
            .returning(SiteAccount.name)
        ).scalar_one_or_none() is not None

    def _replace(self, site: str, account: str, **values: object) -> None:
        site, account = _identity(site, account)
        self._session.flush()
        self._session.execute(
            insert(SiteAccount)
            .values(site=site, name=account, **values)
            .on_conflict_do_update(
                index_elements=[SiteAccount.site, SiteAccount.name], set_=values,
            )
        )


def _site(site: str) -> str:
    apex = registrable_apex(site)
    if apex is None:
        raise ValueError("site must be a hostname with a registrable apex")
    return apex


def _identity(site: str, account: str) -> tuple[str, str]:
    if not isinstance(account, str) or not account.strip():
        raise ValueError("account must be a non-empty stable name")
    return _site(site), account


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
