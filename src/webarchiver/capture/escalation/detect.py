"""Pure detection over a :class:`CaptureResult`.

Every function is side-effect free and reads only the result's status, headers
(``metadata["headers"]``), final URL, and a bounded prefix of the body — so the
ladder can probe a capture cheaply and deterministically. ``detect_needs_browser``
delegates to the existing :func:`decide_browser_escalation` policy so the
advisory render-escalation rules are reused, not duplicated.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from webarchiver.capture.base import CaptureResult
from webarchiver.script_runtime.capabilities import (
    RuntimeCapability,
    RuntimeMode,
    decide_browser_escalation,
)

_BODY_SCAN_BYTES = 65536
_CHALLENGE_STATUSES = frozenset({403, 429, 503})

_CF_BODY_MARKERS = (
    "just a moment",
    "cf-chl",
    "cf_chl_opt",
    "challenge-platform",
    "/cdn-cgi/challenge-platform",
    "attention required",
)
_CF_INTERACTIVE_MARKERS = (
    "just a moment",
    "challenge-platform",
    "/cdn-cgi/challenge-platform",
    "cf-chl",
    "turnstile",
)
_LOGIN_URL_MARKERS = ("/login", "/signin", "/sign-in", "/account/login", "/users/sign_in", "/auth/login")
_LOGIN_QUERY_MARKERS = ("next=", "redirect=", "returnurl=", "return_to=")
_LOGIN_PHRASES = ("sign in", "log in", "sign-in", "log-in", "please log in", "continue with")
_JS_REQUIRED_MARKERS = (
    "enable javascript",
    "please enable js",
    "you need to enable javascript",
    "requires javascript",
)
_EMPTY_SHELL_MARKERS = ('id="root"></div>', 'id="app"></div>', 'id="__next"></div>')
_SITEKEY_RE = re.compile(r'data-sitekey=["\']([^"\']+)["\']', re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class CloudflareSignal:
    detected: bool
    interactive: bool = False
    reason: str = ""


@dataclass(frozen=True, slots=True)
class CaptchaSignal:
    detected: bool
    kind: str = ""
    sitekey: str | None = None


@dataclass(frozen=True, slots=True)
class LoginSignal:
    required: bool
    reason: str = ""


@dataclass(frozen=True, slots=True)
class RenderSignal:
    needs_browser: bool
    reasons: tuple[str, ...] = field(default_factory=tuple)


def _body(result: CaptureResult) -> str:
    text = result.html or result.text_content
    if text is None and result.raw_bytes is not None:
        text = result.raw_bytes[:_BODY_SCAN_BYTES].decode("utf-8", errors="ignore")
    return (text or "")[:_BODY_SCAN_BYTES].lower()


def _headers(result: CaptureResult) -> dict[str, str]:
    headers = result.metadata.get("headers") if isinstance(result.metadata, dict) else None
    if not isinstance(headers, dict):
        return {}
    return {str(k).lower(): str(v).lower() for k, v in headers.items()}


def detect_cloudflare(result: CaptureResult) -> CloudflareSignal:
    headers = _headers(result)
    body = _body(result)
    server_is_cf = "cloudflare" in headers.get("server", "")
    body_markers = [marker for marker in _CF_BODY_MARKERS if marker in body]
    detected = (
        "cf-mitigated" in headers
        or bool(body_markers)
        or (server_is_cf and result.status_code in _CHALLENGE_STATUSES)
    )
    if not detected:
        return CloudflareSignal(False)
    interactive = any(marker in body for marker in _CF_INTERACTIVE_MARKERS)
    reason = "cf_body_marker" if body_markers else ("cf_mitigated_header" if "cf-mitigated" in headers else "cf_challenge_status")
    return CloudflareSignal(True, interactive=interactive, reason=reason)


def detect_captcha(result: CaptureResult) -> CaptchaSignal:
    body = _body(result)
    if "cf-turnstile" in body or "challenges.cloudflare.com/turnstile" in body:
        kind = "turnstile"
    elif "g-recaptcha" in body or "recaptcha/api.js" in body or "google.com/recaptcha" in body:
        kind = "recaptcha"
    elif "h-captcha" in body or "hcaptcha.com" in body:
        kind = "hcaptcha"
    else:
        return CaptchaSignal(False)
    match = _SITEKEY_RE.search(result.html or result.text_content or "")
    return CaptchaSignal(True, kind=kind, sitekey=match.group(1) if match else None)


def detect_login_required(result: CaptureResult) -> LoginSignal:
    if result.status_code == 401:
        return LoginSignal(True, reason="http_401")
    parts = urlsplit((result.final_url or result.request_url or "").lower())
    if any(marker in parts.path for marker in _LOGIN_URL_MARKERS):
        return LoginSignal(True, reason="login_url")
    if any(marker in parts.query for marker in _LOGIN_QUERY_MARKERS):
        return LoginSignal(True, reason="redirect_to_login")
    body = _body(result)
    has_password = 'type="password"' in body or 'name="password"' in body
    if has_password and any(phrase in body for phrase in _LOGIN_PHRASES):
        return LoginSignal(True, reason="login_form")
    return LoginSignal(False)


def detect_needs_browser(result: CaptureResult) -> RenderSignal:
    if isinstance(result.metadata, dict) and result.metadata.get("transport") == "playwright":
        return RenderSignal(False)
    signals: dict[str, object] = {}
    body = _body(result)
    stripped = body.strip()
    if result.status_code in (200, None) and (not stripped or (len(stripped) < 512 and "<body" not in stripped)):
        signals["empty_response"] = True
    if any(marker in body for marker in _JS_REQUIRED_MARKERS) or any(marker in body for marker in _EMPTY_SHELL_MARKERS):
        signals["js_required_marker"] = True
    if not signals:
        return RenderSignal(False)
    decision = decide_browser_escalation(
        runtime_mode=RuntimeMode.REQUESTS_ONLY,
        requested_capabilities=[RuntimeCapability.REQUESTS_FETCH.value],
        signals=signals,
    )
    if decision.decision != "escalate":
        return RenderSignal(False)
    return RenderSignal(True, reasons=tuple(decision.reasons))
