"""Per-apex fetch session: the shared cookie jar plus the learned escalation
state (sticky proxy, auth state, tier floor, challenge flags).

The canonical jar shape is Playwright's ``storage_state``
(``{"cookies": [...], "origins": [...]}``) so the requests and browser tiers
read and write the same cookies. :class:`ApexSessionState` is the in-memory
working copy the orchestrator mutates; :class:`ApexSessionStore` loads and
persists it to the ``apex_sessions`` table.
"""

from __future__ import annotations

import http.cookiejar as cookiejar
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx
from sqlalchemy.orm import Session

from webarchiver.db.models import ApexSession

_COOKIE_ATTRS = ("secure", "expires", "httpOnly", "sameSite")
_AUTH_STATE_TO_RESULT: dict[str, bool | None] = {
    "unknown": None,
    "logged_in": True,
    "login_failed": False,
}


def empty_storage_state() -> dict:
    return {"cookies": [], "origins": []}


def storage_state_to_httpx(state: dict | None) -> httpx.Cookies:
    jar = httpx.Cookies()
    for cookie in (state or {}).get("cookies", []) or []:
        name = cookie.get("name")
        if not name:
            continue
        domain = cookie.get("domain") or ""
        expires = cookie.get("expires")
        jar.jar.set_cookie(
            cookiejar.Cookie(
                version=0,
                name=name,
                value=cookie.get("value") or "",
                port=None,
                port_specified=False,
                domain=domain,
                domain_specified=bool(domain),
                domain_initial_dot=domain.startswith("."),
                path=cookie.get("path") or "/",
                path_specified=True,
                secure=bool(cookie.get("secure")),
                expires=int(expires) if isinstance(expires, (int, float)) and expires > 0 else None,
                discard=False,
                comment=None,
                comment_url=None,
                rest={"HttpOnly": ""} if cookie.get("httpOnly") else {},
                rfc2109=False,
            )
        )
    return jar


def _cookie_key(cookie: dict) -> tuple[str, str, str]:
    return (cookie.get("domain") or "", cookie.get("path") or "/", cookie["name"])


def _normalize_cookie(cookie: dict) -> dict:
    out = {
        "name": cookie["name"],
        "value": cookie.get("value") or "",
        "domain": cookie.get("domain") or "",
        "path": cookie.get("path") or "/",
    }
    for attr in _COOKIE_ATTRS:
        if cookie.get(attr) is not None:
            out[attr] = cookie[attr]
    return out


def merge_cookies(state: dict | None, incoming: list[dict] | None) -> dict:
    """Merge a cookie list into a storage_state, keyed by (domain, path, name)
    so later values win and duplicates collapse. Full cookie attributes
    (secure/expires/httpOnly/sameSite) and the origins (localStorage) are kept."""

    merged = {_cookie_key(c): _normalize_cookie(c) for c in (state or {}).get("cookies", []) or [] if c.get("name")}
    for cookie in incoming or []:
        if cookie.get("name"):
            merged[_cookie_key(cookie)] = _normalize_cookie(cookie)
    result = dict(state or {})
    result["cookies"] = list(merged.values())
    result.setdefault("origins", (state or {}).get("origins", []) if state else [])
    return result


def merge_origins(existing: list | None, incoming: list | None) -> list:
    """Merge Playwright storage_state ``origins`` (localStorage) by origin URL."""
    by_origin = {o.get("origin"): o for o in (existing or []) if isinstance(o, dict) and o.get("origin")}
    for origin in incoming or []:
        if isinstance(origin, dict) and origin.get("origin"):
            by_origin[origin["origin"]] = origin
    return list(by_origin.values())


@dataclass(slots=True)
class ApexSessionState:
    apex_domain_id: int
    cookies: dict = field(default_factory=empty_storage_state)
    sticky_proxy_id: int | None = None
    auth_state: str = "unknown"
    tier_floor: str = "requests"
    flags: dict = field(default_factory=dict)
    user_agent: str | None = None

    def httpx_cookies(self) -> httpx.Cookies:
        return storage_state_to_httpx(self.cookies)

    def has_cookies(self) -> bool:
        return bool(self.cookies.get("cookies"))

    def is_default(self) -> bool:
        """True when nothing worth persisting has been learned for this apex."""
        return (
            not self.has_cookies()
            and self.tier_floor == "requests"
            and self.auth_state == "unknown"
            and self.sticky_proxy_id is None
            and not self.flags
            and self.user_agent is None
        )

    def merge_cookie_list(self, incoming: list[dict] | None) -> None:
        if incoming:
            self.cookies = merge_cookies(self.cookies, incoming)

    def merge_storage_state(self, state: dict | None) -> None:
        if not state:
            return
        if state.get("cookies"):
            self.cookies = merge_cookies(self.cookies, state.get("cookies"))
        if state.get("origins"):
            self.cookies["origins"] = merge_origins(self.cookies.get("origins"), state.get("origins"))


class ApexSessionStore:
    """Loads/persists :class:`ApexSessionState` rows. Writes are best-effort and
    run in the caller's session; they must never block a capture."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def exists(self, apex_domain_id: int) -> bool:
        return self._row(apex_domain_id) is not None

    def load(self, apex_domain_id: int) -> ApexSessionState:
        row = self._row(apex_domain_id)
        if row is None:
            return ApexSessionState(apex_domain_id=apex_domain_id)
        return ApexSessionState(
            apex_domain_id=apex_domain_id,
            cookies=dict(row.cookies_json) if isinstance(row.cookies_json, dict) else empty_storage_state(),
            sticky_proxy_id=row.sticky_proxy_id,
            auth_state=_auth_state(row.login_succeeded),
            tier_floor="browser" if row.browser_floor else "requests",
            flags=dict(row.flags_json) if isinstance(row.flags_json, dict) else {},
            user_agent=row.user_agent,
        )

    def save(self, state: ApexSessionState) -> ApexSession:
        row = self._row(state.apex_domain_id)
        if row is None:
            row = ApexSession(apex_domain_id=state.apex_domain_id)
            self.db.add(row)
        if state.has_cookies() and row.cookies_json != state.cookies:
            row.cookies_updated_at = datetime.now(UTC)
        row.cookies_json = state.cookies or None
        row.sticky_proxy_id = state.sticky_proxy_id
        try:
            row.login_succeeded = _AUTH_STATE_TO_RESULT[state.auth_state]
        except KeyError as exc:
            raise ValueError(f"invalid apex authentication state: {state.auth_state!r}") from exc
        if state.tier_floor not in {"requests", "browser"}:
            raise ValueError(f"invalid escalation tier floor: {state.tier_floor!r}")
        row.browser_floor = state.tier_floor == "browser"
        row.flags_json = state.flags or None
        row.user_agent = state.user_agent
        if row.login_succeeded is True:
            row.last_login_at = datetime.now(UTC)
        self.db.flush()
        return row

    def _row(self, apex_domain_id: int) -> ApexSession | None:
        return (
            self.db.query(ApexSession)
            .filter(ApexSession.apex_domain_id == apex_domain_id)
            .one_or_none()
        )


def _auth_state(login_succeeded: bool | None) -> str:
    if login_succeeded is True:
        return "logged_in"
    if login_succeeded is False:
        return "login_failed"
    return "unknown"
