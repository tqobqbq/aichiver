"""Persist accounts by apex_domain_id and a numeric account_id within that apex.
Use the existing apex ID from the process request or periodic/frontend context; auth
never registers domains. The ID must reference apex_domains for writes. account_id is
an integer in 0..32767, chosen by the script and independent of the login username;
0 is the default account. Reuse the same pair explicitly for related sites. Accounts
survive package revisions; multiple accounts and cookie-only accounts are supported.

Each auth call is a separate SDK stage outside SQL-only db.transaction(). Normal
writes commit before returning; validation rolls them back and prepare commits with
activation. Compose related business SQL separately and tolerate already completed
stages on retry. Network logins cannot be rolled back. Authoring tools
that commit outside validation retain writes. Keep passwords and cookies out of prompts,
source, notes, logs, ordinary archives and frontend responses. Use list_accounts in the
package's frontend actions; platform account-management HTTP routes are not provided.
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
    account_id: int
    username: str | None
    has_password: bool


LoginStatus = Literal["authenticated", "unauthenticated", "missing_credentials", "unknown"]

list_accounts = expose("auth.list_accounts")
get_credentials = expose("auth.get_credentials")
set_credentials = expose("auth.set_credentials", doc="""Create or replace the username/password pair.
Both values must be strings (empty strings allowed), or both None to clear credentials
while preserving saved cookies. The account is created if absent.
""")
get_cookies = expose("auth.get_cookies")
set_cookies = expose("auth.set_cookies", doc="""Replace the complete saved cookie snapshot; [] clears it.
An unknown account is created without credentials. Cookies require name/value/domain
strings (name/domain nonempty); path defaults to "/" and must start with "/". Preserve
all metadata, including expiry and browser attributes; storage does not interpret expiry.
""")
delete_account = expose("auth.delete_account")


def _checked(value: bool | None) -> bool | None:
    if value is not True and value is not False and value is not None:
        raise TypeError("check_login() must return exactly True, False, or None")
    return value


def ensure_login(
    apex_domain_id: int,
    account_id: int = 0,
    *,
    check_login: Callable[[], bool | None],
    login: Callable[[Credentials], None],
    proxy_url: str | None = None,
    proxy_route: str | None = None,
) -> LoginStatus:
    """Restore HTTP cookies, check, optionally log in once, and save verified cookies.

    ``ensure_login(apex_domain_id, account_id=0, *, check_login, login, proxy_url=None,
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
    ``auth.set_cookies(apex_domain_id, account_id, http.get_cookies(...))`` using the same proxy;
    the async version awaits both calls. ``FetchedResponse.cookies`` contains only
    one HTTP response's cookies, not the complete session, and is not a replacement.

    This coroutine example checks actual page elements, logs in only on a definite logged-out result,
    then lets `auth.ensure_login` verify the session and save its complete Cookie jar. Replace the
    example URLs, selectors and form fields with observed site behavior. No credentials belong in source.

    ```python
    from urllib.parse import urlencode

    from selectolax.parser import HTMLParser
    from site_package_sdk.aio import auth, http


    async def ensure_account(apex_domain_id: int, account_id: int = 0) -> str:
        async def check_login() -> bool | None:
            page = await http.get("https://example.com/account")
            if page.status_code != 200:
                return None
            document = HTMLParser(page.decoded_body())
            if document.css_first("[data-current-user]") is not None:
                return True
            if document.css_first("form#login") is not None:
                return False
            return None

        async def login(credentials) -> None:
            await http.post(
                "https://example.com/login",
                body=urlencode(credentials).encode("utf-8"),
                content_type="application/x-www-form-urlencoded",
            )

        return await auth.ensure_login(
            apex_domain_id, account_id, check_login=check_login, login=login,
        )
    ```

    Use the synchronous `site_package_sdk` modules and ordinary callbacks for synchronous entries.
    The helper's result is a status string, not a truth-value: continue authenticated work only when it
    equals `"authenticated"`. Select the account explicitly; handle other statuses as site business
    outcomes. When bypassing the helper, restore and save complete HTTP sessions with
    `http.set_cookies` / `http.get_cookies` and `auth.get_cookies` / `auth.set_cookies`, as documented
    by their `--api` topics. `FetchedResponse.cookies` is not an HTTP session snapshot.
    """
    proxy = {"proxy_url": proxy_url, "proxy_route": proxy_route}
    http.set_cookies(get_cookies(apex_domain_id, account_id), **proxy)
    authenticated = _checked(check_login())
    if authenticated is False:
        credentials = get_credentials(apex_domain_id, account_id)
        if credentials is None:
            return "missing_credentials"
        login(credentials)
        authenticated = _checked(check_login())
    if authenticated is True:
        set_cookies(apex_domain_id, account_id, http.get_cookies(**proxy))
        return "authenticated"
    return "unknown" if authenticated is None else "unauthenticated"


async def _ensure_login_async(
    apex_domain_id: int,
    account_id: int = 0,
    *,
    check_login: Callable[[], Awaitable[bool | None]],
    login: Callable[[Credentials], Awaitable[None]],
    proxy_url: str | None = None,
    proxy_route: str | None = None,
) -> LoginStatus:
    """Async ensure_login; await site callbacks in the current task and session."""
    proxy = {"proxy_url": proxy_url, "proxy_route": proxy_route}
    await http.set_cookies.aio(await get_cookies.aio(apex_domain_id, account_id), **proxy)
    authenticated = _checked(await check_login())
    if authenticated is False:
        credentials = await get_credentials.aio(apex_domain_id, account_id)
        if credentials is None:
            return "missing_credentials"
        await login(credentials)
        authenticated = _checked(await check_login())
    if authenticated is True:
        await set_cookies.aio(apex_domain_id, account_id, await http.get_cookies.aio(**proxy))
        return "authenticated"
    return "unknown" if authenticated is None else "unauthenticated"


__all__ = [
    "AccountInfo", "Credentials", "LoginStatus", "list_accounts", "get_credentials",
    "set_credentials", "get_cookies", "set_cookies", "delete_account", "ensure_login",
]
