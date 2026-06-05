"""Per-apex fetch session: the shared cookie jar plus the learned escalation
state (sticky proxy, auth state, tier floor, challenge flags).

The canonical jar shape is Playwright's ``storage_state``
(``{"cookies": [...], "origins": [...]}``) so the requests and browser tiers
read and write the same cookies. :class:`ApexSessionState` is the in-memory
working copy the orchestrator mutates; :class:`ApexSessionStore` loads and
persists it to the ``apex_sessions`` table.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx
from sqlalchemy.orm import Session

from webarchiver.db.models import ApexSession


def empty_storage_state() -> dict:
    return {"cookies": [], "origins": []}


def storage_state_to_httpx(state: dict | None) -> httpx.Cookies:
    jar = httpx.Cookies()
    for cookie in (state or {}).get("cookies", []) or []:
        name = cookie.get("name")
        if not name:
            continue
        jar.set(name, cookie.get("value") or "", domain=cookie.get("domain") or "", path=cookie.get("path") or "/")
    return jar


def _cookie_key(cookie: dict) -> tuple[str, str, str]:
    return (cookie.get("domain") or "", cookie.get("path") or "/", cookie["name"])


def merge_cookies(state: dict | None, incoming: list[dict] | None) -> dict:
    """Merge a ``[{name, value, domain, path}]`` list into a storage_state,
    keyed by (domain, path, name) so later values win and duplicates collapse."""

    merged = {_cookie_key(c): c for c in (state or {}).get("cookies", []) or [] if c.get("name")}
    for cookie in incoming or []:
        if not cookie.get("name"):
            continue
        merged[_cookie_key(cookie)] = {
            "name": cookie["name"],
            "value": cookie.get("value") or "",
            "domain": cookie.get("domain") or "",
            "path": cookie.get("path") or "/",
        }
    result = dict(state or {})
    result["cookies"] = list(merged.values())
    result.setdefault("origins", (state or {}).get("origins", []) if state else [])
    return result


@dataclass(slots=True)
class ApexSessionState:
    apex_domain_id: int
    cookies: dict = field(default_factory=empty_storage_state)
    sticky_proxy_id: int | None = None
    auth_state: str = "unknown"
    tier_floor: str = "requests"
    flags: dict = field(default_factory=dict)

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
        )

    def merge_cookie_list(self, incoming: list[dict] | None) -> None:
        if incoming:
            self.cookies = merge_cookies(self.cookies, incoming)

    def merge_storage_state(self, state: dict | None) -> None:
        if state and state.get("cookies"):
            self.cookies = merge_cookies(self.cookies, state.get("cookies"))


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
            auth_state=row.auth_state,
            tier_floor=row.tier_floor,
            flags=dict(row.flags_json) if isinstance(row.flags_json, dict) else {},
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
        row.auth_state = state.auth_state
        row.tier_floor = state.tier_floor
        row.flags_json = state.flags or None
        if state.auth_state == "logged_in":
            row.last_login_at = datetime.now(UTC)
        self.db.flush()
        return row

    def _row(self, apex_domain_id: int) -> ApexSession | None:
        return (
            self.db.query(ApexSession)
            .filter(ApexSession.apex_domain_id == apex_domain_id)
            .one_or_none()
        )
