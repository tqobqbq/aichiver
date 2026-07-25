"""Apply a solved captcha token back to the page.

When a solver service returns a token (not cookies), the token is only useful if
it is injected into the page's captcha response field and the form submitted —
so the server issues the cleared session. This is best-effort and site-shaped:
it covers the standard reCAPTCHA/hCaptcha/Turnstile response-field convention.
"""

from __future__ import annotations

from webarchiver.capture.base import CaptureResult
from webarchiver.capture.playwright_navigation import navigate_once, settle_page
from webarchiver.capture.requests_capture import fetch_url
from webarchiver.settings import get_settings

_RESPONSE_FIELD = {
    "recaptcha": "g-recaptcha-response",
    "hcaptcha": "h-captcha-response",
    "turnstile": "cf-turnstile-response",
}

_INJECT_JS = """([field, token]) => {
    let el = document.querySelector(`textarea[name="${field}"], input[name="${field}"]`);
    if (!el) {
        el = document.createElement('textarea');
        el.name = field;
        el.style.display = 'none';
        (document.forms[0] || document.body).appendChild(el);
    }
    el.value = token;
    const form = el.closest('form') || document.forms[0];
    if (form) form.submit();
}"""


def apply_captcha_token(
    url: str,
    *,
    kind: str,
    token: str,
    storage_state: dict | None = None,
    proxy_url: str | None = None,
    user_agent: str | None = None,
) -> CaptureResult:  # pragma: no cover - browser
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return fetch_url(url)

    field = _RESPONSE_FIELD.get(kind, "g-recaptcha-response")
    with sync_playwright() as playwright:
        launch_kwargs: dict[str, object] = {"headless": True}
        if proxy_url:
            launch_kwargs["proxy"] = {"server": proxy_url}
        browser = playwright.chromium.launch(**launch_kwargs)
        context = browser.new_context(storage_state=storage_state, user_agent=user_agent)
        page = context.new_page()
        timeout_ms = int(get_settings().default_playwright_timeout_seconds * 1000)
        navigate_once(page, url, timeout_ms=timeout_ms)
        page.evaluate(_INJECT_JS, [field, token])
        settle_page(page, timeout_ms=timeout_ms)
        html = page.content()
        final_url = page.url
        state = context.storage_state()
        browser.close()
    return CaptureResult(
        request_url=url,
        final_url=final_url,
        status_code=200,
        content_type="text/html",
        html=html,
        raw_bytes=html.encode("utf-8"),
        text_content=html,
        metadata={"transport": "playwright", "storage_state": state},
    )
