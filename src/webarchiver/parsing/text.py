from __future__ import annotations

from webarchiver.parsing.html import parse_html


def extract_main_text(html: str) -> str:
    tree = parse_html(html)
    return "\n".join(part.strip() for part in tree.body.text(separator="\n").splitlines() if part.strip()) if tree.body else ""
