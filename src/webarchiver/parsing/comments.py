from __future__ import annotations

from dataclasses import dataclass

from webarchiver.parsing.html import parse_html


@dataclass(slots=True)
class ParsedComment:
    author_name: str | None
    body_text: str
    like_count: int | None = None
    thread_path: str | None = None


def extract_comments(html: str) -> list[ParsedComment]:
    tree = parse_html(html)
    results: list[ParsedComment] = []
    selectors = [".comment", "article.comment", "li.comment", "[data-comment-id]"]
    seen_nodes: set[int] = set()
    for selector in selectors:
        for node in tree.css(selector):
            identifier = id(node)
            if identifier in seen_nodes:
                continue
            seen_nodes.add(identifier)
            text = node.text(separator="\n", strip=True)
            if not text:
                continue
            author_node = node.css_first(".author, .comment-author, [data-author]")
            author = author_node.text(strip=True) if author_node else None
            results.append(ParsedComment(author_name=author, body_text=text))
    return results
