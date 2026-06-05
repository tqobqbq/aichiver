from __future__ import annotations

from webarchiver.capture.base import CaptureResult
from webarchiver.capture.escalation.detect import (
    detect_captcha,
    detect_cloudflare,
    detect_login_required,
    detect_needs_browser,
)


def _result(*, status=200, html="", headers=None, final_url="https://example.com/", content_type="text/html"):
    return CaptureResult(
        request_url="https://example.com/",
        final_url=final_url,
        status_code=status,
        content_type=content_type,
        html=html,
        text_content=html,
        raw_bytes=(html or "").encode("utf-8"),
        metadata={"headers": headers or {"content-type": content_type}},
    )


def test_detect_cloudflare_interactive_challenge() -> None:
    sig = detect_cloudflare(
        _result(status=503, html="<title>Just a moment...</title><div id='challenge-platform'></div>",
                headers={"server": "cloudflare", "cf-ray": "abc"})
    )
    assert sig.detected and sig.interactive


def test_detect_cloudflare_via_mitigated_header() -> None:
    sig = detect_cloudflare(_result(status=403, html="blocked", headers={"server": "cloudflare", "cf-mitigated": "challenge"}))
    assert sig.detected


def test_detect_cloudflare_negative_on_normal_page() -> None:
    assert not detect_cloudflare(_result(html="<html><body>hello</body></html>", headers={"server": "nginx"})).detected


def test_detect_captcha_kinds_and_sitekey() -> None:
    turnstile = detect_captcha(_result(html='<div class="cf-turnstile" data-sitekey="0xABC"></div>'))
    assert turnstile.detected and turnstile.kind == "turnstile" and turnstile.sitekey == "0xABC"
    recaptcha = detect_captcha(_result(html='<script src="https://www.google.com/recaptcha/api.js"></script>'))
    assert recaptcha.kind == "recaptcha"
    hcaptcha = detect_captcha(_result(html='<div class="h-captcha" data-sitekey="zz"></div>'))
    assert hcaptcha.kind == "hcaptcha" and hcaptcha.sitekey == "zz"
    assert not detect_captcha(_result(html="<html>nothing</html>")).detected


def test_detect_login_required_variants() -> None:
    assert detect_login_required(_result(status=401, html="nope")).required
    assert detect_login_required(_result(final_url="https://example.com/account/login")).required
    assert detect_login_required(_result(final_url="https://example.com/p?next=/secret")).required
    assert detect_login_required(
        _result(html='<form><input type="password" name="password"><button>Sign in</button></form>')
    ).required


def test_detect_login_not_required_for_password_field_without_signin_context() -> None:
    # A change-password style field on an already-authed page should not trigger login.
    assert not detect_login_required(_result(html='<input type="password" name="new_pw">')).required


def test_detect_needs_browser_on_empty_shell() -> None:
    sig = detect_needs_browser(_result(status=200, html='<div id="root"></div>'))
    assert sig.needs_browser and sig.reasons


def test_detect_needs_browser_on_js_required_marker() -> None:
    assert detect_needs_browser(_result(html="<html><body>Please enable JavaScript to continue</body></html>")).needs_browser


def test_detect_needs_browser_false_for_real_content() -> None:
    html = "<html><body>" + "<p>real article body</p>" * 50 + "</body></html>"
    assert not detect_needs_browser(_result(html=html)).needs_browser


def test_detect_needs_browser_false_when_already_playwright() -> None:
    result = _result(status=200, html='<div id="root"></div>')
    result.metadata["transport"] = "playwright"
    assert not detect_needs_browser(result).needs_browser
