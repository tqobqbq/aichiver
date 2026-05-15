from __future__ import annotations

import json
import re
from html import escape
from urllib.parse import quote, urljoin, urlsplit

from selectolax.parser import HTMLParser

_URL_ATTRS = ("href", "src", "action", "poster")
_URL_TOKEN_RE = re.compile(r"url\((?P<quote>['\"]?)(?P<url>[^)'\"]+)(?P=quote)\)", re.IGNORECASE)


def rewrite_replay_html(html: str, *, base_url: str | None, capture_kind: str, capture_id: int) -> str:
    if not base_url:
        return _inject_runtime(html, base_url="", capture_kind=capture_kind, capture_id=capture_id)
    tree = HTMLParser(html)
    for attr_name in _URL_ATTRS:
        for node in tree.css(f"[{attr_name}]"):
            value = node.attributes.get(attr_name)
            rewritten = replay_url(value, base_url=base_url, capture_kind=capture_kind, capture_id=capture_id)
            if rewritten:
                node.attrs[attr_name] = rewritten
    for node in tree.css("[srcset]"):
        value = node.attributes.get("srcset")
        rewritten = rewrite_srcset(value, base_url=base_url, capture_kind=capture_kind, capture_id=capture_id)
        if rewritten:
            node.attrs["srcset"] = rewritten
    for node in tree.css("[style]"):
        value = node.attributes.get("style")
        if value:
            node.attrs["style"] = rewrite_replay_css(
                value,
                base_url=base_url,
                capture_kind=capture_kind,
                capture_id=capture_id,
            )
    return _inject_runtime(tree.html, base_url=base_url, capture_kind=capture_kind, capture_id=capture_id)


def rewrite_replay_css(css: str, *, base_url: str | None, capture_kind: str, capture_id: int) -> str:
    if not base_url:
        return css

    def replace(match: re.Match[str]) -> str:
        raw_url = match.group("url").strip()
        rewritten = replay_url(raw_url, base_url=base_url, capture_kind=capture_kind, capture_id=capture_id)
        if not rewritten:
            return match.group(0)
        return f"url('{rewritten}')"

    return _URL_TOKEN_RE.sub(replace, css)


def rewrite_srcset(value: str | None, *, base_url: str, capture_kind: str, capture_id: int) -> str | None:
    if not value:
        return value
    parts: list[str] = []
    for candidate in value.split(","):
        stripped = candidate.strip()
        if not stripped:
            continue
        url_part, *descriptor = stripped.split()
        rewritten = replay_url(url_part, base_url=base_url, capture_kind=capture_kind, capture_id=capture_id)
        parts.append(" ".join([rewritten or url_part, *descriptor]))
    return ", ".join(parts)


def replay_url(value: str | None, *, base_url: str, capture_kind: str, capture_id: int) -> str | None:
    if not value:
        return value
    stripped = value.strip()
    lowered = stripped.lower()
    if lowered.startswith(("#", "data:", "mailto:", "tel:", "javascript:", "blob:", "/api/replay/")):
        return value
    absolute = urljoin(base_url, stripped)
    parts = urlsplit(absolute)
    if parts.scheme not in {"http", "https"}:
        return value
    return f"/api/replay/{capture_kind}/{capture_id}/resource?url={quote(absolute, safe='')}"


def replay_runtime_script(*, base_url: str | None, capture_kind: str, capture_id: int) -> str:
    config = json.dumps(
        {
            "baseUrl": base_url or "",
            "captureKind": capture_kind,
            "captureId": capture_id,
        },
        separators=(",", ":"),
    )
    return f"""<script data-webarchiver-replay-runtime>
(() => {{
  const config = {config};
  const replayPrefix = `/api/replay/${{config.captureKind}}/${{config.captureId}}/resource?url=`;
  const skip = /^(#|data:|mailto:|tel:|javascript:|blob:)/i;
  const toReplayUrl = (value) => {{
    if (!value || typeof value !== 'string' || skip.test(value) || value.startsWith('/api/replay/')) return value;
    let absolute;
    try {{ absolute = new URL(value, config.baseUrl || window.location.href).href; }} catch (_error) {{ return value; }}
    if (!/^https?:/i.test(absolute)) return value;
    return replayPrefix + encodeURIComponent(absolute);
  }};
  const originalFetch = window.fetch;
  if (typeof originalFetch === 'function') {{
    window.fetch = function(input, init) {{
      if (input instanceof Request) return originalFetch.call(this, new Request(toReplayUrl(input.url), input), init);
      return originalFetch.call(this, toReplayUrl(String(input)), init);
    }};
  }}
  const originalOpen = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function(method, url, ...rest) {{
    return originalOpen.call(this, method, toReplayUrl(String(url)), ...rest);
  }};
  const originalBeacon = navigator.sendBeacon;
  if (typeof originalBeacon === 'function') {{
    navigator.sendBeacon = function(url, data) {{ return originalBeacon.call(this, toReplayUrl(String(url)), data); }};
  }}
  const attrs = new Set(['href', 'src', 'action', 'poster']);
  const originalSetAttribute = Element.prototype.setAttribute;
  Element.prototype.setAttribute = function(name, value) {{
    return originalSetAttribute.call(this, name, attrs.has(String(name).toLowerCase()) ? toReplayUrl(String(value)) : value);
  }};
  const rewriteNode = (node) => {{
    if (!node || node.nodeType !== 1) return;
    for (const attr of attrs) if (node.hasAttribute && node.hasAttribute(attr)) node.setAttribute(attr, node.getAttribute(attr));
    if (node.querySelectorAll) node.querySelectorAll('[href],[src],[action],[poster]').forEach(rewriteNode);
  }};
  new MutationObserver((records) => {{
    for (const record of records) for (const node of record.addedNodes) rewriteNode(node);
  }}).observe(document.documentElement, {{childList: true, subtree: true}});
}})();
</script>"""


def _inject_runtime(html: str, *, base_url: str | None, capture_kind: str, capture_id: int) -> str:
    runtime = replay_runtime_script(base_url=base_url, capture_kind=capture_kind, capture_id=capture_id)
    if "data-webarchiver-replay-runtime" in html:
        return html
    head_close = re.search(r"</head\s*>", html, flags=re.IGNORECASE)
    if head_close:
        return html[: head_close.start()] + runtime + html[head_close.start() :]
    body_open = re.search(r"<body\b[^>]*>", html, flags=re.IGNORECASE)
    if body_open:
        return html[: body_open.end()] + runtime + html[body_open.end() :]
    return runtime + html
