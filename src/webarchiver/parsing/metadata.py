from __future__ import annotations

from webarchiver.parsing.html import parse_html


def extract_title(html: str) -> str | None:
    tree = parse_html(html)
    node = tree.css_first("title")
    if not node:
        return None
    value = node.text(strip=True)
    return value or None
