"""URL discovery + receive routing for a site package (§11, main-line 2/3).

``discover_urls`` is the N.py *发现 url 函数*: pull outlinks + asset URLs from a
fetched page (via the byte-faithful tokenizer), resolve, dedup. ``receive`` is the
*接收 url 函数*: a deterministic accept/route decision (scope + single owner). The
content-type fork (``classify``) sends HTML through the full flow and assets to a
fetch-and-store path. The frontier (main-line 2) consumes these; storage is main-line 1.
"""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

from webarchiver.site_ai.template_tree.lex import tokenize

_LINK_ATTR = {
    "a": "href", "link": "href", "area": "href",
    "img": "src", "script": "src", "iframe": "src", "embed": "src",
    "source": "src", "video": "src", "audio": "src", "track": "src",
}
_SKIP_PREFIX = ("#", "javascript:", "mailto:", "tel:", "data:", "vbscript:")
_ASSET_EXT = {
    ".css": "css",
    ".js": "asset", ".mjs": "asset", ".png": "asset", ".jpg": "asset", ".jpeg": "asset",
    ".gif": "asset", ".webp": "asset", ".avif": "asset", ".svg": "asset", ".ico": "asset",
    ".woff": "asset", ".woff2": "asset", ".ttf": "asset", ".otf": "asset", ".pdf": "asset",
    ".mp4": "asset", ".webm": "asset", ".mp3": "asset",
}
_HTML_EXT = {"", ".html", ".htm", ".php", ".asp", ".aspx", ".jsp", ".do"}

_CSS_URL = re.compile(r"""url\(\s*['"]?([^'")]+?)['"]?\s*\)""")
_CSS_IMPORT = re.compile(r"""@import\s+(?:url\()?\s*['"]([^'"]+)['"]""")


def apex_of(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    parts = host.split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def classify(url: str, content_type: str = "") -> str:
    """Route a URL: 'html' (full flow) | 'css' (parse nested) | 'asset' (fetch+store)."""
    ct = content_type.lower()
    if "html" in ct:
        return "html"
    if "css" in ct:
        return "css"
    if ct:
        return "asset"
    path = urlparse(url).path
    ext = ("." + path.rsplit(".", 1)[-1].lower()) if "." in path.rsplit("/", 1)[-1] else ""
    if ext in _HTML_EXT:
        return "html"
    return _ASSET_EXT.get(ext, "asset")


def discover_urls(html: str, base_url: str) -> list[str]:
    """Outlinks + asset URLs from a page, resolved absolute and de-duplicated (order kept)."""
    out: list[str] = []
    for tok in tokenize(html):
        if tok.kind not in ("open", "void"):
            continue
        attr = _LINK_ATTR.get(tok.name)
        if not attr:
            continue
        value = dict(tok.attrs).get(attr, "").strip()
        if value and not value.lower().startswith(_SKIP_PREFIX):
            out.append(urljoin(base_url, value))
    return list(dict.fromkeys(out))


def discover_css_urls(css: str, base_url: str) -> list[str]:
    """Nested resources a stylesheet pulls (background images, @import, fonts)."""
    found = [m.group(1) for m in _CSS_URL.finditer(css)] + [m.group(1) for m in _CSS_IMPORT.finditer(css)]
    abs_urls = (urljoin(base_url, u.strip()) for u in found if not u.strip().lower().startswith("data:"))
    return list(dict.fromkeys(abs_urls))


def receive(url: str, *, apex: str | None = None, seen: set[str] | None = None) -> dict:
    """Deterministic disposition for an incoming URL: scope + single-owner + content fork."""
    seen = seen or set()
    in_scope = (apex_of(url) == apex) if apex else True
    return {
        "accept": in_scope and url not in seen,
        "in_scope": in_scope,
        "owner": apex_of(url),               # deterministic single owner
        "kind": classify(url),
    }
