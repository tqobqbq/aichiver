"""HTML resource rewriting and runtime injection."""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit

from selectolax.parser import HTMLParser

from .css import rewrite_replay_css
from .javascript import rewrite_replay_javascript
from .runtime import archived_url, replay_runtime_script

_URL_ATTRIBUTES = {
    "action",
    "data",
    "formaction",
    "href",
    "poster",
    "src",
    "xlink:href",
}
_NETWORK_HINTS = {"dns-prefetch", "preconnect", "prefetch", "prerender"}
_META_REFRESH = re.compile(r"^(?P<prefix>\s*\d+\s*;\s*url\s*=\s*)(?P<url>.*)$", re.IGNORECASE)


def rewrite_replay_html(
    html: str,
    *,
    base_url: str,
    parent_timestamp: int,
    replay_origin: str,
) -> str:
    tree = HTMLParser(html)
    effective_base = _document_base(tree, base_url)
    for node in list(tree.css("*")):
        tag = (node.tag or "").casefold()
        attributes = node.attributes
        if tag == "meta" and str(attributes.get("http-equiv", "")).casefold() == "content-security-policy":
            node.decompose()
            continue
        if tag == "link":
            relations = {item.casefold() for item in str(attributes.get("rel", "")).split()}
            if relations & _NETWORK_HINTS and "stylesheet" not in relations:
                node.decompose()
                continue
        if "ping" in attributes:
            del node.attrs["ping"]
        rewritten_any = False
        for name in _URL_ATTRIBUTES:
            value = attributes.get(name)
            if value is None:
                continue
            rewritten = archived_url(
                value,
                base_url=effective_base,
                parent_timestamp=parent_timestamp,
                replay_origin=replay_origin,
            )
            if rewritten != value:
                node.attrs[name] = rewritten
                rewritten_any = True
        if "srcset" in attributes:
            rewritten_srcset = rewrite_srcset(
                attributes.get("srcset"),
                base_url=effective_base,
                parent_timestamp=parent_timestamp,
                replay_origin=replay_origin,
            )
            if rewritten_srcset != attributes.get("srcset"):
                node.attrs["srcset"] = rewritten_srcset
                rewritten_any = True
        if "style" in attributes:
            node.attrs["style"] = rewrite_replay_css(
                attributes.get("style") or "",
                base_url=effective_base,
                parent_timestamp=parent_timestamp,
                replay_origin=replay_origin,
            )
        if tag == "style" and node.child is not None:
            node.child.replace_with(
                rewrite_replay_css(
                    node.text(),
                    base_url=effective_base,
                    parent_timestamp=parent_timestamp,
                    replay_origin=replay_origin,
                )
            )
        if (
            tag == "script"
            and node.child is not None
            and str(attributes.get("type", "")).strip().casefold() == "module"
            and "src" not in attributes
        ):
            node.child.replace_with(
                rewrite_replay_javascript(
                    node.text(),
                    base_url=effective_base,
                    parent_timestamp=parent_timestamp,
                    replay_origin=replay_origin,
                )
            )
        if "srcdoc" in attributes:
            node.attrs["srcdoc"] = rewrite_replay_html(
                attributes.get("srcdoc") or "",
                base_url=effective_base,
                parent_timestamp=parent_timestamp,
                replay_origin=replay_origin,
            )
        if tag == "meta" and str(attributes.get("http-equiv", "")).casefold() == "refresh":
            node.attrs["content"] = _rewrite_meta_refresh(
                attributes.get("content") or "",
                base_url=effective_base,
                parent_timestamp=parent_timestamp,
                replay_origin=replay_origin,
            )
        if rewritten_any:
            if "integrity" in node.attributes:
                del node.attrs["integrity"]
    serialized = tree.html
    if tree.css_first("script[data-aichiver-replay-runtime]") is not None:
        return serialized
    return _inject_runtime(
        serialized,
        replay_runtime_script(
            base_url=effective_base,
            parent_timestamp=parent_timestamp,
            replay_origin=replay_origin,
        ),
    )

def rewrite_srcset(
    value: str | None,
    *,
    base_url: str,
    parent_timestamp: int,
    replay_origin: str,
) -> str | None:
    if not value:
        return value
    candidates = _srcset_candidates(value)
    rewritten: list[str] = []
    for candidate in candidates:
        stripped = candidate.strip()
        if not stripped:
            continue
        url_value, separator, descriptor = stripped.partition(" ")
        mapped = archived_url(
            url_value,
            base_url=base_url,
            parent_timestamp=parent_timestamp,
            replay_origin=replay_origin,
        )
        rewritten.append(f"{mapped}{separator}{descriptor}" if separator else mapped)
    return ", ".join(rewritten)

def _document_base(tree: HTMLParser, fallback: str) -> str:
    for node in tree.css("base[href]"):
        value = node.attributes.get("href")
        if value:
            candidate = urljoin(fallback, value)
            if urlsplit(candidate).scheme.casefold() in {"http", "https"}:
                return candidate
    return fallback

def _rewrite_meta_refresh(
    content: str,
    *,
    base_url: str,
    parent_timestamp: int,
    replay_origin: str,
) -> str:
    match = _META_REFRESH.match(content)
    if match is None:
        return content
    raw_url = match.group("url").strip().strip("'\"")
    return match.group("prefix") + archived_url(
        raw_url,
        base_url=base_url,
        parent_timestamp=parent_timestamp,
        replay_origin=replay_origin,
    )

def _srcset_candidates(value: str) -> list[str]:
    candidates: list[str] = []
    start = 0
    quote_char: str | None = None
    parentheses = 0
    for index, character in enumerate(value):
        if quote_char:
            if character == quote_char and (index == 0 or value[index - 1] != "\\"):
                quote_char = None
        elif character in {"'", '"'}:
            quote_char = character
        elif character == "(":
            parentheses += 1
        elif character == ")" and parentheses:
            parentheses -= 1
        elif character == "," and not parentheses:
            current = value[start:index]
            if current.lstrip().casefold().startswith("data:") and not any(char.isspace() for char in current.strip()):
                continue
            candidates.append(current)
            start = index + 1
    candidates.append(value[start:])
    return candidates

def _inject_runtime(html: str, runtime: str) -> str:
    head_open = re.search(r"<head\b[^>]*>", html, flags=re.IGNORECASE)
    if head_open:
        return html[: head_open.end()] + runtime + html[head_open.end() :]
    html_open = re.search(r"<html\b[^>]*>", html, flags=re.IGNORECASE)
    if html_open:
        return html[: html_open.end()] + "<head>" + runtime + "</head>" + html[html_open.end() :]
    return runtime + html
