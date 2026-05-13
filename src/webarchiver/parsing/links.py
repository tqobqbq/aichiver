from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urljoin

from selectolax.parser import Node

from webarchiver.parsing.html import parse_html


@dataclass(slots=True)
class ExtractedLink:
    source_url: str
    target_url: str
    raw_href: str
    anchor_text: str | None
    surrounding_text: str | None
    dom_region: str
    rel: str | None


MAX_SURROUNDING_TEXT_LENGTH = 500
CONTEXT_TAGS = {"article", "aside", "blockquote", "dd", "div", "dl", "dt", "footer", "li", "main", "nav", "p", "section", "td", "th"}
TAG_REGIONS = {
    "main": "main",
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


def _bounded_surrounding_text(text: str, anchor_text: str | None) -> str | None:
    normalized = _normalize_whitespace(text)
    if not normalized:
        return None
    if len(normalized) <= MAX_SURROUNDING_TEXT_LENGTH:
        return normalized

    anchor_index = normalized.find(anchor_text) if anchor_text else -1
    if anchor_index < 0:
        return normalized[:MAX_SURROUNDING_TEXT_LENGTH].rstrip()

    anchor_end = anchor_index + len(anchor_text)
    start = max(0, anchor_index - ((MAX_SURROUNDING_TEXT_LENGTH - len(anchor_text)) // 2))
    end = start + MAX_SURROUNDING_TEXT_LENGTH
    if end < anchor_end:
        end = anchor_end
        start = max(0, end - MAX_SURROUNDING_TEXT_LENGTH)
    if end > len(normalized):
        end = len(normalized)
        start = max(0, end - MAX_SURROUNDING_TEXT_LENGTH)
    return normalized[start:end].strip()


def _surrounding_text(node: Node) -> str | None:
    anchor_text = _normalized_or_none(node.text())
    current = node.parent
    fallback = current
    while current is not None:
        if current.tag in CONTEXT_TAGS:
            return _bounded_surrounding_text(current.text(), anchor_text)
        current = current.parent
    if fallback is None:
        return None
    return _bounded_surrounding_text(fallback.text(), anchor_text)


def _attribute_text(node: Node) -> str:
    return " ".join(
        value.lower()
        for key in ("id", "class")
        if (value := node.attributes.get(key))
    )


def _region_from_attributes(node: Node) -> str | None:
    role = node.attributes.get("role", "").lower()
    if role in ROLE_REGIONS:
        return ROLE_REGIONS[role]

    attributes = _attribute_text(node)
    if "comment" in attributes:
        return "comment"
    if "related" in attributes:
        return "related"
    if "sidebar" in attributes:
        return "sidebar"
    if "nav" in attributes:
        return "nav"
    if "footer" in attributes:
        return "footer"
    if "main" in attributes:
        return "main"
    return None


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


def extract_links(base_url: str, html: str) -> list[ExtractedLink]:
    tree = parse_html(html)
    links: list[ExtractedLink] = []
    for node in tree.css("a[href]"):
        href = node.attributes.get("href")
        if not href:
            continue
        links.append(
            ExtractedLink(
                source_url=base_url,
                target_url=urljoin(base_url, href),
                raw_href=href,
                anchor_text=_normalized_or_none(node.text()),
                surrounding_text=_surrounding_text(node),
                dom_region=_dom_region(node),
                rel=_normalized_or_none(node.attributes.get("rel")),
            )
        )
    return links
