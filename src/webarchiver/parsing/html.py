from __future__ import annotations

from selectolax.parser import HTMLParser


def parse_html(html: str) -> HTMLParser:
    return HTMLParser(html)
