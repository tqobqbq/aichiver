from __future__ import annotations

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


REGION_TAGS = {"main", "nav", "footer", "aside"}


def _stripped_or_none(text: str | None) -> str | None:
    if text is None:
        return None
    stripped = text.strip()
    return stripped or None


def _dom_region(node: Node) -> str:
    current = node
    while current.parent is not None:
        if current.tag in REGION_TAGS:
            return current.tag
        current = current.parent
    return "body"


def extract_links(base_url: str, html: str) -> list[ExtractedLink]:
    tree = parse_html(html)
    links: list[ExtractedLink] = []
    for node in tree.css("a[href]"):
        href = node.attributes.get("href")
        if not href:
            continue
        parent = node.parent
        links.append(
            ExtractedLink(
                source_url=base_url,
                target_url=urljoin(base_url, href),
                raw_href=href,
                anchor_text=_stripped_or_none(node.text()),
                surrounding_text=_stripped_or_none(parent.text() if parent is not None else None),
                dom_region=_dom_region(node),
                rel=_stripped_or_none(node.attributes.get("rel")),
            )
        )
    return links
