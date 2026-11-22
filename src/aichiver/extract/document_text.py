"""Shared challenge-page detection for content evidence."""

from __future__ import annotations

_CHALLENGE_HTML_MARKERS = (
    "/cdn-cgi/challenge-platform/",
    "cf-chl-",
    "g-recaptcha",
    "h-captcha",
    "turnstile-wrapper",
    "attention required! | cloudflare",
)
_CHALLENGE_TEXT_MARKERS = (
    "verify you are human",
    "checking your browser before accessing",
    "enable javascript and cookies to continue",
    "performing security verification",
)
def looks_like_challenge(document: str) -> bool:
    """Shared bounded challenge-page check for page value and review."""

    bounded = document[:65_536].casefold()
    if any(marker in bounded for marker in _CHALLENGE_HTML_MARKERS):
        return True
    if len(bounded) > 16_384:
        return False
    return any(marker in bounded for marker in _CHALLENGE_TEXT_MARKERS)


__all__ = ["looks_like_challenge"]
