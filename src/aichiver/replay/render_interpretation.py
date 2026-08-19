from __future__ import annotations

import re


_META_CHARSET_RE = re.compile(
    rb"""<meta[^>]+charset\s*=\s*["']?([A-Za-z0-9_\-:.]+)""",
    re.IGNORECASE,
)
_CONTENT_TYPE_CHARSET_RE = re.compile(rb"charset\s*=\s*([A-Za-z0-9_\-:.]+)", re.IGNORECASE)
_FALLBACK_ENCODINGS: tuple[str, ...] = ("utf-8", "shift_jis", "euc_jp", "gb18030", "cp1252")
_TEXTUAL_CONTENT_TYPE_PREFIXES: tuple[str, ...] = (
    "text/",
    "application/json",
    "application/xml",
    "application/xhtml+xml",
    "application/javascript",
    "application/x-javascript",
    "application/ld+json",
    "application/rss+xml",
    "application/atom+xml",
    "image/svg+xml",
)


def is_textual_content_type(content_type: str | None) -> bool:
    """Return whether the declared media type represents decodable text."""

    if not content_type:
        return False
    normalized = content_type.split(";", 1)[0].strip().lower()
    return any(normalized.startswith(prefix) for prefix in _TEXTUAL_CONTENT_TYPE_PREFIXES)


def _decode_with_charset_detection(
    raw: bytes,
    *,
    content_type: str | None,
) -> tuple[str | None, bool, str | None]:
    """Decode raw bytes by trying, in order: header charset, HTML meta charset,
    a small fixed fallback set. For non-textual content types we only attempt
    strict UTF-8 — keeping the older binary-content behavior intact."""
    if not is_textual_content_type(content_type):
        try:
            return raw.decode("utf-8"), True, None
        except UnicodeDecodeError:
            return None, False, "utf-8 decode failed"

    candidates: list[str] = []
    header_cs = _charset_from_content_type(content_type)
    if header_cs:
        candidates.append(header_cs)
    meta_cs = _charset_from_html_meta(raw[:4096])
    if meta_cs and meta_cs.lower() not in {c.lower() for c in candidates}:
        candidates.append(meta_cs)
    for fb in _FALLBACK_ENCODINGS:
        if fb.lower() not in {c.lower() for c in candidates}:
            candidates.append(fb)

    for cs in candidates:
        try:
            return raw.decode(cs), True, None
        except (UnicodeDecodeError, LookupError):
            continue
    # Preserve the historical error summary so observability/tests can match it.
    return None, False, "utf-8 decode failed"


def _charset_from_content_type(content_type: str | None) -> str | None:
    if not content_type:
        return None
    match = _CONTENT_TYPE_CHARSET_RE.search(content_type.encode("ascii", errors="ignore"))
    if not match:
        return None
    return match.group(1).decode("ascii", errors="ignore")


def _charset_from_html_meta(head_bytes: bytes) -> str | None:
    match = _META_CHARSET_RE.search(head_bytes)
    if not match:
        return None
    return match.group(1).decode("ascii", errors="ignore")
