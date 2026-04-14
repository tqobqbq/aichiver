from __future__ import annotations

from urllib.parse import urljoin

from webarchiver.parsing.html import parse_html


def extract_links(base_url: str, html: str) -> list[str]:
    tree = parse_html(html)
    links: list[str] = []
    for node in tree.css("a[href]"):
        href = node.attributes.get("href")
        if not href:
            continue
        links.append(urljoin(base_url, href))
    return links
