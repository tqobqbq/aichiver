"""Transient document decoding and readable text for content evidence."""

from __future__ import annotations

from charset_normalizer import from_bytes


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
def decode_artifact_document(raw: bytes) -> str:
    """Decode persisted document bytes for existing page evidence consumers."""

    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        match = from_bytes(raw).best()
        return (
            str(match) if match is not None else raw.decode("utf-8", errors="replace")
        )


def looks_like_challenge(document: str) -> bool:
    """Shared bounded challenge-page check for page value and review."""

    bounded = document[:65_536].casefold()
    if any(marker in bounded for marker in _CHALLENGE_HTML_MARKERS):
        return True
    if len(bounded) > 16_384:
        return False
    return any(marker in bounded for marker in _CHALLENGE_TEXT_MARKERS)


__all__ = ["decode_artifact_document", "looks_like_challenge"]
