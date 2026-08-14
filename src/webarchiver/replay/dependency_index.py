from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

from selectolax.parser import HTMLParser

from webarchiver.http_content_type import split_persisted_content_type_identity

DEPENDENCY_INDEX_VERSION = "2026-05-16.1"

_URL_ATTRS = ("href", "src", "action", "poster")
_CSS_URL_TOKEN_RE = re.compile(r"url\((?P<quote>['\"]?)(?P<url>[^)'\"]+)(?P=quote)\)", re.IGNORECASE)
_SKIP_URL_PREFIXES = ("#", "data:", "mailto:", "tel:", "javascript:", "blob:", "/api/replay/")


@dataclass(frozen=True, slots=True)
class ReplayRewriteDecision:
    mode: str
    should_rewrite: bool
    reason: str
    boundary_framed: bool = False


def decide_replay_rewrite(content_type: str | None, *, decoded_text: str | None = None) -> ReplayRewriteDecision:
    normalized, boundary_framed = _normalized_content_type_identity(content_type)
    if boundary_framed:
        return ReplayRewriteDecision(
            mode="pass_through",
            should_rewrite=False,
            reason="boundary_framed_content_type",
            boundary_framed=True,
        )
    if normalized and normalized.startswith("multipart/"):
        return ReplayRewriteDecision(
            mode="pass_through",
            should_rewrite=False,
            reason="multipart_content_type",
        )
    if normalized and "html" in normalized:
        return ReplayRewriteDecision(mode="html", should_rewrite=True, reason="content_type_html")
    if normalized and "css" in normalized:
        return ReplayRewriteDecision(mode="css", should_rewrite=True, reason="content_type_css")
    if normalized is None and _looks_html_like(decoded_text):
        return ReplayRewriteDecision(mode="html", should_rewrite=True, reason="decoded_text_html_like")
    return ReplayRewriteDecision(mode="pass_through", should_rewrite=False, reason="unsupported_content_type")


def build_dependency_index(
    text: str,
    *,
    content_type: str | None,
    base_url: str | None,
) -> dict[str, object]:
    decision = decide_replay_rewrite(content_type, decoded_text=text)
    dependencies: list[dict[str, object]] = []
    seen: set[tuple[str, str, str]] = set()

    if base_url:
        if decision.mode == "html":
            _collect_html_dependencies(text, base_url=base_url, dependencies=dependencies, seen=seen)
        elif decision.mode == "css":
            _collect_css_dependencies(
                text,
                base_url=base_url,
                dependencies=dependencies,
                seen=seen,
                source="css_url",
            )

    return {
        "dependency_index_version": DEPENDENCY_INDEX_VERSION,
        "base_url": base_url,
        "content_type": _normalized_persisted_content_type(content_type),
        "rewrite_decision": {
            "mode": decision.mode,
            "should_rewrite": decision.should_rewrite,
            "reason": decision.reason,
        },
        "dependencies": dependencies,
    }


def _collect_html_dependencies(
    html: str,
    *,
    base_url: str,
    dependencies: list[dict[str, object]],
    seen: set[tuple[str, str, str]],
) -> None:
    tree = HTMLParser(html)
    for node in tree.root.traverse():
        for attr_name in _URL_ATTRS:
            _append_dependency(
                dependencies,
                seen,
                original=node.attributes.get(attr_name),
                base_url=base_url,
                source=f"html_attr:{attr_name}",
            )
        for original in _srcset_urls(node.attributes.get("srcset")):
            _append_dependency(
                dependencies,
                seen,
                original=original,
                base_url=base_url,
                source="html_srcset",
            )
        value = node.attributes.get("style")
        if value:
            _collect_css_dependencies(
                value,
                base_url=base_url,
                dependencies=dependencies,
                seen=seen,
                source="html_inline_style",
            )


def _collect_css_dependencies(
    css: str,
    *,
    base_url: str,
    dependencies: list[dict[str, object]],
    seen: set[tuple[str, str, str]],
    source: str,
) -> None:
    for match in _CSS_URL_TOKEN_RE.finditer(css):
        _append_dependency(
            dependencies,
            seen,
            original=match.group("url").strip(),
            base_url=base_url,
            source=source,
        )


def _append_dependency(
    dependencies: list[dict[str, object]],
    seen: set[tuple[str, str, str]],
    *,
    original: str | None,
    base_url: str,
    source: str,
) -> None:
    resolved = _resolve_fetchable_url(original, base_url=base_url)
    if resolved is None or original is None:
        return
    key = (source, original, resolved)
    if key in seen:
        return
    seen.add(key)
    dependencies.append(
        {
            "source": source,
            "original": original,
            "resolved_url": resolved,
        }
    )


def _resolve_fetchable_url(value: str | None, *, base_url: str) -> str | None:
    if not value:
        return None
    stripped = value.strip()
    if not stripped or stripped.lower().startswith(_SKIP_URL_PREFIXES):
        return None
    absolute = urljoin(base_url, stripped)
    parts = urlsplit(absolute)
    if parts.scheme not in {"http", "https"}:
        return None
    return absolute


def _srcset_urls(value: str | None) -> list[str]:
    if not value:
        return []
    urls = []
    for candidate in value.split(","):
        stripped = candidate.strip()
        if stripped:
            urls.append(stripped.split()[0])
    return urls


def _normalize_content_type(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.split(";", 1)[0].strip().lower()
    return normalized or None


def _normalized_content_type_identity(value: str | None) -> tuple[str | None, bool]:
    try:
        boundaryless, boundary_framed = split_persisted_content_type_identity(value)
    except ValueError:
        # Dependency inspection is also used with best-effort legacy/external
        # values.  Only the trusted bare marker changes rewrite behavior.
        return _normalize_content_type(value), False
    return _normalize_content_type(boundaryless), boundary_framed


def _normalized_persisted_content_type(value: str | None) -> str | None:
    normalized, boundary_framed = _normalized_content_type_identity(value)
    if normalized is None:
        return None
    return f"{normalized}; boundary" if boundary_framed else normalized


def _looks_html_like(text: str | None) -> bool:
    if text is None:
        return False
    snippet = text.lstrip().lower()
    return snippet.startswith("<!doctype html") or snippet.startswith("<html")
