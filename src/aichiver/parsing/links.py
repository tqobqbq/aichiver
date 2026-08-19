from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urljoin

from selectolax.parser import HTMLParser, Node

from aichiver.parsing.html import parse_html
from aichiver.parsing.primitives.link_context import (
    LinkDomContext,
    bounded_dom_tag,
    link_count_bucket,
    link_position,
    text_length_bucket,
)


@dataclass(slots=True)
class ExtractedLink:
    source_url: str
    target_url: str
    raw_href: str
    anchor_text: str | None
    surrounding_text: str | None
    dom: LinkDomContext


@dataclass(slots=True)
class _ContainerMetrics:
    link_positions: dict[int, int]
    link_count: int
    text_length: int


MAX_SURROUNDING_TEXT_LENGTH = 500
CONTEXT_TAGS = {"article", "aside", "blockquote", "dd", "div", "dl", "dt", "footer", "li", "main", "nav", "p", "section", "td", "th"}
NON_PAGE_TEXT_TAGS = frozenset({"head", "script", "style", "noscript", "template"})
TAG_REGIONS = {
    "main": "main",
    "article": "article",
    "nav": "nav",
    "footer": "footer",
    "aside": "aside",
}
ROLE_REGIONS = {
    "complementary": "sidebar",
    "contentinfo": "footer",
    "main": "main",
    "navigation": "nav",
}


def _normalized_or_none(text: str | None) -> str | None:
    if text is None:
        return None
    normalized = _normalize_whitespace(text)
    return normalized or None


def _normalize_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _meaningful_ancestor(node: Node) -> Node | None:
    current = node.parent
    fallback = current
    while current is not None:
        if current.tag in CONTEXT_TAGS:
            return current
        if current.tag not in {"html", "-undef"}:
            fallback = current
        current = current.parent
    return fallback


def _structural_page_text(current: Node | None) -> str:
    ancestor = current
    while ancestor is not None:
        if ancestor.tag in NON_PAGE_TEXT_TAGS:
            return ""
        ancestor = ancestor.parent

    parts: list[str] = []

    def _collect(subtree: Node | None) -> None:
        if subtree is None or subtree.tag in NON_PAGE_TEXT_TAGS:
            return
        if subtree.tag == "-text":
            text = _normalized_or_none(subtree.text())
            if text:
                parts.append(text)
            return

        child = subtree.child
        while child is not None:
            _collect(child)
            child = child.next

    _collect(current)
    return " ".join(parts)


def _sibling_text(node: Node | None, direction: str) -> str:
    parts: list[str] = []
    current = node
    while current is not None:
        text = _structural_page_text(current)
        if text:
            if direction == "prev":
                parts.insert(0, text)
            else:
                parts.append(text)
        current = current.prev if direction == "prev" else current.next
    return " ".join(parts)


def _context_parts(node: Node, ancestor: Node) -> tuple[str, str]:
    before_parts: list[str] = []
    after_parts: list[str] = []
    current = node

    while current.parent is not None and current.mem_id != ancestor.mem_id:
        if ancestor.tag == "body" and current.parent.mem_id == ancestor.mem_id:
            before_text = _body_level_sibling_text(current.prev, "prev")
            after_text = _body_level_sibling_text(current.next, "next")
        else:
            before_text = _sibling_text(current.prev, "prev")
            after_text = _sibling_text(current.next, "next")
        if before_text:
            before_parts.insert(0, before_text)
        if after_text:
            after_parts.append(after_text)
        current = current.parent

    return " ".join(before_parts), " ".join(after_parts)


def _bounded_surrounding_text(before_text: str, anchor_text: str | None, after_text: str) -> str | None:
    anchor = anchor_text or ""
    before = _normalize_whitespace(before_text)
    after = _normalize_whitespace(after_text)
    combined = _normalize_whitespace(" ".join(part for part in [before, anchor, after] if part))
    if not combined:
        return None
    if len(combined) <= MAX_SURROUNDING_TEXT_LENGTH or not anchor:
        return combined[:MAX_SURROUNDING_TEXT_LENGTH].rstrip()

    remaining = MAX_SURROUNDING_TEXT_LENGTH - len(anchor)
    if remaining <= 0:
        return anchor[:MAX_SURROUNDING_TEXT_LENGTH]

    before_chars = remaining // 2
    after_chars = remaining - before_chars

    before_slice = before[-before_chars:]
    after_slice = after[:after_chars]

    if len(before_slice) < before_chars:
        extra = before_chars - len(before_slice)
        after_slice = after[: min(len(after), after_chars + extra)]
    elif len(after_slice) < after_chars:
        extra = after_chars - len(after_slice)
        before_slice = before[-min(len(before), before_chars + extra) :]

    return _normalize_whitespace(" ".join(part for part in [before_slice, anchor, after_slice] if part))[:MAX_SURROUNDING_TEXT_LENGTH].rstrip()


def _surrounding_text(node: Node, anchor_text: str | None) -> str | None:
    ancestor = _meaningful_ancestor(node)
    if ancestor is None:
        return None
    before_text, after_text = _context_parts(node, ancestor)
    return _bounded_surrounding_text(before_text, anchor_text, after_text)


def _attribute_tokens(node: Node) -> set[str]:
    tokens: set[str] = set()
    for key in ("id", "class"):
        value = node.attributes.get(key)
        if not value:
            continue
        tokens.update(token for token in re.split(r"[\s_-]+", value.lower()) if token)
    return tokens


def _region_from_attributes(node: Node) -> str | None:
    role = node.attributes.get("role", "").lower()
    if role in ROLE_REGIONS:
        return ROLE_REGIONS[role]

    tokens = _attribute_tokens(node)
    if "comment" in tokens or "comments" in tokens:
        return "comment"
    if "related" in tokens:
        return "related"
    if "sidebar" in tokens:
        return "sidebar"
    if "nav" in tokens:
        return "nav"
    if "footer" in tokens:
        return "footer"
    if "main" in tokens:
        return "main"
    return None


def _is_body_level_context_boundary(node: Node) -> bool:
    if node.tag == "-text":
        return False
    return node.tag in CONTEXT_TAGS or node.tag in TAG_REGIONS or node.tag == "header" or _region_from_attributes(node) is not None


def _body_level_sibling_text(node: Node | None, direction: str) -> str:
    parts: list[str] = []
    current = node
    while current is not None:
        if _is_body_level_context_boundary(current):
            break
        text = _structural_page_text(current)
        if text:
            if direction == "prev":
                parts.insert(0, text)
            else:
                parts.append(text)
        current = current.prev if direction == "prev" else current.next
    return " ".join(parts)


def _dom_region(node: Node) -> str:
    current = node.parent
    while current.parent is not None:
        region = _region_from_attributes(current)
        if region is not None:
            return region
        if current.tag in TAG_REGIONS:
            return TAG_REGIONS[current.tag]
        current = current.parent
    return "body"


def _layout_container(node: Node) -> Node:
    current = node.parent
    fallback = current or node
    while current is not None:
        if current.tag in CONTEXT_TAGS:
            return current
        if current.tag == "body":
            return fallback
        if current.tag not in {"html", "-undef"}:
            fallback = current
        current = current.parent
    return fallback


def _tag_path(node: Node) -> tuple[str, ...]:
    tags: list[str] = []
    current: Node | None = node
    while current is not None and current.tag not in {"html", "-undef"}:
        tags.append(bounded_dom_tag(current.tag))
        current = current.parent
    return tuple(reversed(tags))


def _container_metrics(
    container: Node,
    cache: dict[int, _ContainerMetrics],
) -> _ContainerMetrics:
    cached = cache.get(container.mem_id)
    if cached is not None:
        return cached
    links = container.css("a[href]")
    metrics = _ContainerMetrics(
        link_positions={link.mem_id: index for index, link in enumerate(links)},
        link_count=len(links),
        text_length=len(_structural_page_text(container)),
    )
    cache[container.mem_id] = metrics
    return metrics


def _link_dom_context(
    node: Node,
    metrics_cache: dict[int, _ContainerMetrics],
) -> LinkDomContext:
    container = _layout_container(node)
    metrics = _container_metrics(container, metrics_cache)
    index = metrics.link_positions.get(node.mem_id, -1)
    return LinkDomContext.bounded(
        region=_dom_region(node),
        tag_path=_tag_path(node),
        container_tag=container.tag,
        link_position=link_position(index, metrics.link_count),
        link_count_bucket=link_count_bucket(metrics.link_count),
        container_text_length_bucket=text_length_bucket(metrics.text_length),
    )


def extract_links(
    base_url: str,
    html: str,
    *,
    document: HTMLParser | None = None,
) -> list[ExtractedLink]:
    tree = document if document is not None else parse_html(html)
    links: list[ExtractedLink] = []
    metrics_cache: dict[int, _ContainerMetrics] = {}
    for node in tree.css("a[href]"):
        href = node.attributes.get("href")
        if not href:
            continue
        anchor_text = _normalized_or_none(_structural_page_text(node))
        links.append(
            ExtractedLink(
                source_url=base_url,
                target_url=urljoin(base_url, href),
                raw_href=href,
                anchor_text=anchor_text,
                surrounding_text=_surrounding_text(node, anchor_text),
                dom=_link_dom_context(node, metrics_cache),
            )
        )
    return links
