"""Auto-login executor.

Given a decrypted :class:`LoginCredential`, submit the site's login — either a
form POST (httpx, sharing the apex cookie jar so the session cookie persists) or
a browser-driven fill+submit (Playwright, returning the post-login
storage_state). Success is verified against ``success_markers`` when provided,
otherwise by a sane default (2xx/3xx with cookies set).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import httpx

from webarchiver.capture.escalation.credentials import LoginCredential
from webarchiver.capture.playwright_navigation import navigate_once, settle_page
from webarchiver.capture.requests_capture import cookie_jar_to_list
from webarchiver.parsing.html import parse_html
from webarchiver.settings import get_settings


@dataclass(frozen=True, slots=True)
class LoginResult:
    success: bool
    cookies: list[dict] = field(default_factory=list)
    storage_state: dict | None = None
    reason: str = ""


def attempt_login(
    credential: LoginCredential,
    *,
    proxy_url: str | None = None,
    cookies: httpx.Cookies | None = None,
    storage_state: dict | None = None,
    user_agent: str | None = None,
) -> LoginResult:
    if credential.login_kind == "browser":
        return _browser_login(credential, proxy_url=proxy_url, storage_state=storage_state, user_agent=user_agent)
    return _form_post_login(credential, proxy_url=proxy_url, cookies=cookies, user_agent=user_agent)


def _form_post_login(
    credential: LoginCredential,
    *,
    proxy_url: str | None,
    cookies: httpx.Cookies | None,
    user_agent: str | None = None,
) -> LoginResult:
    client_kwargs: dict[str, object] = {
        "timeout": get_settings().default_request_timeout_seconds,
        "follow_redirects": True,
    }
    if proxy_url:
        client_kwargs["proxy"] = proxy_url
    if cookies is not None:
        client_kwargs["cookies"] = cookies
    if user_agent:
        client_kwargs["headers"] = {"User-Agent": user_agent}
    with httpx.Client(**client_kwargs) as client:
        # GET the form first so the session cookie + any CSRF/hidden tokens are
        # captured and replayed in the POST (same client = shared jar).
        hidden = {}
        try:
            hidden = _scrape_hidden_fields(client.get(credential.login_url).text)
        except Exception:
            hidden = {}
        payload = {
            **hidden,
            **credential.extra_fields,
            (credential.username_field or "username"): credential.username,
            (credential.password_field or "password"): credential.secret,
        }
        response = client.post(credential.login_url, data=payload)
        result_cookies = cookie_jar_to_list(client.cookies)
    success = _verify(
        status_code=response.status_code,
        body=response.text,
        cookie_names=[cookie["name"] for cookie in result_cookies],
        markers=credential.success_markers,
        has_cookies=bool(result_cookies),
    )
    return LoginResult(success, cookies=result_cookies, reason="form_post")


def _scrape_hidden_fields(html_text: str) -> dict[str, str]:
    if not html_text or not html_text.strip():
        return {}
    try:
        tree = parse_html(html_text)
    except Exception:
        return {}
    fields: dict[str, str] = {}
    for node in tree.css("input"):
        attrs = node.attributes
        if attrs.get("type") != "hidden":
            continue
        name = attrs.get("name")
        if name:
            fields[name] = attrs.get("value") or ""
    return fields


def _browser_login(credential: LoginCredential, *, proxy_url: str | None, storage_state: dict | None, user_agent: str | None = None) -> LoginResult:  # pragma: no cover - browser
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return LoginResult(False, reason="playwright_unavailable")
    with sync_playwright() as playwright:
        launch_kwargs: dict[str, object] = {"headless": True}
        if proxy_url:
            launch_kwargs["proxy"] = {"server": proxy_url}
        browser = playwright.chromium.launch(**launch_kwargs)
        context = browser.new_context(storage_state=storage_state, user_agent=user_agent)
        page = context.new_page()
        timeout_ms = int(get_settings().default_playwright_timeout_seconds * 1000)
        navigate_once(page, credential.login_url, timeout_ms=timeout_ms)
        page.fill(
            credential.username_field or 'input[type="email"], input[name="username"]',
            credential.username,
            timeout=timeout_ms,
        )
        page.fill(
            credential.password_field or 'input[type="password"]',
            credential.secret,
            timeout=timeout_ms,
        )
        page.click(
            'button[type="submit"], input[type="submit"]',
            timeout=timeout_ms,
            no_wait_after=True,
        )
        settle_page(page, timeout_ms=timeout_ms)
        body = page.content()
        state = context.storage_state()
        browser.close()
    success = _verify(status_code=200, body=body, cookie_names=[], markers=credential.success_markers, has_cookies=bool(state.get("cookies")))
    return LoginResult(success, storage_state=state, reason="browser")


def _verify(*, status_code: int, body: str, cookie_names: list[str], markers: list[str], has_cookies: bool) -> bool:
    if status_code >= 400:
        return False
    if markers:
        haystack = body.lower()
        names = {name.lower() for name in cookie_names}
        return any(marker.lower() in haystack for marker in markers) or any(marker.lower() in names for marker in markers)
    return has_cookies
