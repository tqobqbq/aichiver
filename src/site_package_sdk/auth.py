"""Persist named accounts and compose site-defined HTTP authentication.

Accounts belong to a registered site domain and a stable account alias, independent
of package versions. Pass a bare hostname as ``site`` (subdomains normalize to their
registered domain; URLs, IPs and localhost are rejected); explicitly use the same
site key for related domains. ``account`` is a nonblank alias such as ``reader``,
preserved exactly and separate from the login username. Multiple accounts and
cookie-only accounts are supported.

Storage functions:

* ``list_accounts(site) -> list[AccountInfo]`` returns name, username and
  has_password; it never returns passwords or cookies.
* ``get_credentials(site, account) -> Credentials | None`` returns the complete
  username/password pair, or None when absent.
* ``set_credentials(site, account, *, username, password)`` creates or replaces
  that pair. Both values must be strings (empty strings are allowed), or both None
  to clear credentials while retaining cookies.
* ``get_cookies(site, account) -> list[dict]`` returns the saved complete snapshot,
  or [] when absent. Cookies have name/value/domain strings (name/domain nonempty)
  and optional path (default ``/``; must start with ``/``). Preserve all metadata,
  including expiry and browser attributes; storage does not interpret expiry.
* ``set_cookies(site, account, cookies)`` replaces the whole saved snapshot; []
  clears cookies, and an unknown account is created without credentials.
* ``delete_account(site, account) -> bool`` removes credentials and cookies,
  returning whether the account existed.

``ensure_login(site, account, *, check_login, login, proxy_url=None,
proxy_route=None) -> LoginStatus`` restores saved cookies into the current HTTP
session, then calls the site's ``check_login()``. It must return exactly True
(authenticated), False (unauthenticated), or None (unknown); other values raise
TypeError. Unknown never triggers login. On False, missing credentials returns
``missing_credentials``; otherwise ``login(credentials)`` runs once and the helper
checks again. Only a True check saves the full HTTP cookie snapshot (including
refreshed cookies when already logged in). Outcomes are ``authenticated``,
``unauthenticated``, ``missing_credentials``, and ``unknown``. Exceptions propagate;
failed or unknown checks never overwrite saved cookies. Login's return is ignored.

Callbacks execute locally in the package, never across RPC. Use the same proxy
options in both callbacks as in ensure_login; all requests must use its current
task/session, without restoring old cookies again or spawning child tasks. The
async variant is ``site_package_sdk.aio.auth.ensure_login`` and awaits both async
callbacks in the calling task. The helper only composes HTTP; browser workflows
can explicitly synchronize complete cookie snapshots. Scripts decide selectors,
endpoints, validation and user interaction, and serialize logins for one account.
For example, keep PROCESS_URL_CONCURRENCY at 1 and do not log the same account in
parallel child tasks. The helper supplies no cross-call or cross-package lock.
There is no built-in retry, URL probing, login-state cache, or account selection.

Later requests can refresh cookies again. Persist those changes explicitly with
``auth.set_cookies(site, account, http.get_cookies(...))`` using the same proxy;
the async version awaits both calls. ``FetchedResponse.cookies`` contains only
one HTTP response's cookies, not the complete session, and is not a replacement.

For example, after defining the two site-specific callbacks::

    status = auth.ensure_login("example.com", "reader",
        check_login=check_members_page, login=submit_login, proxy_route="direct")

Storage follows normal SDK transaction rules: runtime writes commit normally;
candidate validation (including prepare/trial) rolls writes back; activation's
prepare commits with activation. Network logins cannot be rolled back. Authoring
tools that commit outside candidate validation can retain their writes. Do not
put real passwords or cookies in prompts, source, notes, logs, ordinary archives,
or frontend responses. Frontends can use list_accounts to display account names.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Literal, TypedDict

from . import http
from .rpc import expose


class Credentials(TypedDict):
    username: str
    password: str


class AccountInfo(TypedDict):
    name: str
    username: str | None
    has_password: bool


LoginStatus = Literal["authenticated", "unauthenticated", "missing_credentials", "unknown"]

list_accounts = expose("auth.list_accounts")
get_credentials = expose("auth.get_credentials")
set_credentials = expose("auth.set_credentials")
get_cookies = expose("auth.get_cookies")
set_cookies = expose("auth.set_cookies")
delete_account = expose("auth.delete_account")


def _checked(value: bool | None) -> bool | None:
    if value is not True and value is not False and value is not None:
        raise TypeError("check_login() must return exactly True, False, or None")
    return value


def ensure_login(
    site: str,
    account: str,
    *,
    check_login: Callable[[], bool | None],
    login: Callable[[Credentials], None],
    proxy_url: str | None = None,
    proxy_route: str | None = None,
) -> LoginStatus:
    """Restore HTTP cookies, check, optionally log in once, and save verified cookies."""
    proxy = {"proxy_url": proxy_url, "proxy_route": proxy_route}
    http.set_cookies(get_cookies(site, account), **proxy)
    authenticated = _checked(check_login())
    if authenticated is False:
        credentials = get_credentials(site, account)
        if credentials is None:
            return "missing_credentials"
        login(credentials)
        authenticated = _checked(check_login())
    if authenticated is True:
        set_cookies(site, account, http.get_cookies(**proxy))
        return "authenticated"
    return "unknown" if authenticated is None else "unauthenticated"


async def _ensure_login_async(
    site: str,
    account: str,
    *,
    check_login: Callable[[], Awaitable[bool | None]],
    login: Callable[[Credentials], Awaitable[None]],
    proxy_url: str | None = None,
    proxy_route: str | None = None,
) -> LoginStatus:
    """Async ensure_login; await site callbacks in the current task and session."""
    proxy = {"proxy_url": proxy_url, "proxy_route": proxy_route}
    await http.set_cookies.aio(await get_cookies.aio(site, account), **proxy)
    authenticated = _checked(await check_login())
    if authenticated is False:
        credentials = await get_credentials.aio(site, account)
        if credentials is None:
            return "missing_credentials"
        await login(credentials)
        authenticated = _checked(await check_login())
    if authenticated is True:
        await set_cookies.aio(site, account, await http.get_cookies.aio(**proxy))
        return "authenticated"
    return "unknown" if authenticated is None else "unauthenticated"


__all__ = [
    "AccountInfo", "Credentials", "LoginStatus", "list_accounts", "get_credentials",
    "set_credentials", "get_cookies", "set_cookies", "delete_account", "ensure_login",
]
