from __future__ import annotations

from collections.abc import Iterator

from selectolax.parser import HTMLParser, Node

from aichiver.parsing.html import parse_html


READABILITY_SIGNAL_VERSION = "2026-11-03.1"
MAX_REGION_COUNT = 65_535
_REGION_TAGS = (
    "article", "aside", "footer", "form", "header", "main",
    "nav", "ol", "section", "table", "ul",
)
_SKIP_TAGS = {"head", "script", "style", "noscript", "template"}
_LANDMARK_TAGS = {"nav", "header", "footer", "aside"}
_LABEL_BLOCK_TAGS = {"article", "main", "section", "div", "p", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"} | _LANDMARK_TAGS
_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_PARAGRAPH_TAGS = {"p", "li", "td", "blockquote", "pre"}
_CONTENT_BLOCK_TAGS = _PARAGRAPH_TAGS | _HEADING_TAGS
_SIGNAL_SKIP_TAGS = _SKIP_TAGS | _LANDMARK_TAGS


def readable_text_preview(value: str) -> str:
    if "<" not in value or ">" not in value:
        return value
    parts: list[str] = []
    skip_depth = 0
    for node, entering in _walk(parse_html(value).root):
        if node.tag in _SKIP_TAGS:
            skip_depth += 1 if entering else -1
        elif entering and not skip_depth and node.tag == "-text":
            parts.append(node.text())
    # No readable nodes means an empty extraction, never raw tags or scripts.
    return _joined_text(parts)


def readability_signal(value: str) -> dict[str, object]:
    return _analyze(value, collect_text=False)[2]


def page_text_views(value: str, tree: HTMLParser | None = None) -> tuple[str, str, dict[str, object]]:
    """Collect feature text, link-marked label text and signal from one HTML5 tree.

    Keep parse_html's Modest backend: Lexbor omits template descendants, whose
    regions must still count even though their text is excluded.
    """
    return _analyze(value, collect_text=True, tree=tree)


def _analyze(value: str, *, collect_text: bool, tree: HTMLParser | None = None) -> tuple[str, str, dict[str, object]]:
    # Modest may discard lone surrogates; diagnostics must describe the input.
    has_surrogate_input = _has_surrogate_code_point(value)
    if "<" not in value or ">" not in value:
        text = " ".join(value.split())
        signal = _signal(
            text, [text] if text else [], int(len(text) >= 80), [],
            dict.fromkeys(_REGION_TAGS, 0),
        )
        readable = label = value
    else:
        collector = _TextViews(collect_text=collect_text)
        tree = parse_html(value) if tree is None else tree
        for node, entering in _walk(tree.root):
            if entering:
                collector.enter(node)
            else:
                collector.leave(node)
        readable, label, signal = collector.result()
    if has_surrogate_input:
        signal["encoding_repair"] = "surrogateescape-preserved"
    return readable, label, signal


def _walk(root: Node) -> Iterator[tuple[Node, bool]]:
    """Enter and leave every node without recursion, including template content."""
    node = root
    root_id = root.mem_id
    while True:
        yield node, True
        if (child := node.child) is not None:
            node = child
            continue
        while True:
            yield node, False
            if node.mem_id == root_id:
                return
            if (following := node.next) is not None:
                node = following
                break
            node = node.parent


def _joined_text(parts: list[str]) -> str:
    return " ".join(" ".join(parts).split())


def _navigable_anchor(node: Node) -> bool:
    href = (node.attributes.get("href") or "").strip()
    return bool(href) and not href.casefold().startswith(("#", "javascript:", "mailto:", "tel:", "data:"))


class _TextViews:
    # CSS visibility and presentation attributes are outside the evidence contract.
    def __init__(self, *, collect_text: bool) -> None:
        self.collect_text = collect_text
        self.readable_parts: list[str] = []
        self.label_parts: list[str] = []
        self.signal_parts: list[str] = []
        self.readable_skip_depth = 0
        self.signal_skip_depth = 0
        self.block_stack: list[list[str]] = []
        self.content_blocks: list[str] = []
        self.paragraph_count = 0
        self.noise_parts: list[str] | None = None
        self.noise_blocks: list[str] = []
        self.title_depth = 0
        self.title_parts: list[str] = []
        self.heading_stack: list[list[str]] = []
        self.leading_heading: str | None = None
        self.html_language: str | None = None
        self.metadata: dict[str, str] = {}
        self.region_counts = dict.fromkeys(_REGION_TAGS, 0)
        self.main_depth = 0
        self.nav_depth = 0
        self.nav_marker_index: int | None = None
        self.nav_stack: list[bool] = []
        self.anchor_stack: list[bool] = []
        self.anchor_parts: list[str] | None = None

    def enter(self, node: Node) -> None:
        tag = node.tag
        if tag == "-text":
            self.text(node.text())
            return
        if tag in self.region_counts:
            self.region_counts[tag] = min(MAX_REGION_COUNT, self.region_counts[tag] + 1)
        if tag == "html" and self.html_language is None:
            self.html_language = _normalize_language_tag(node.attributes.get("lang") or "")
        elif tag == "meta":
            self.record_meta(node.attributes)
        elif tag == "title":
            self.title_depth += 1
        if tag in _SKIP_TAGS:
            self.readable_skip_depth += 1
        if tag in _SIGNAL_SKIP_TAGS:
            if not self.signal_skip_depth and tag in _LANDMARK_TAGS:
                self.noise_parts = []
            self.signal_skip_depth += 1
        if self.collect_text and not self.readable_skip_depth:
            if tag in {"main", "article"}:
                self.main_depth += 1
            if tag in _LANDMARK_TAGS:
                is_nav = tag != "header" or self.main_depth == 0
                self.nav_stack.append(is_nav)
                if is_nav:
                    if self.nav_depth == 0:
                        self.nav_marker_index = len(self.label_parts)
                        self.label_parts.append("\n[NAV]\n")
                    self.nav_depth += 1
            if tag in _LABEL_BLOCK_TAGS:
                if self.anchor_parts is not None:
                    self.anchor_parts.append(" ")
                else:
                    self.label_parts.append("\n")
            if tag == "a":
                opened = _navigable_anchor(node) and self.anchor_parts is None
                self.anchor_stack.append(opened)
                if opened:
                    self.anchor_parts = []
            elif tag == "img":
                alt = " ".join((node.attributes.get("alt") or "").split())
                if alt:
                    if self.anchor_parts is not None:
                        self.anchor_parts.append(alt)
                    else:
                        self.label_parts.append(alt)
        if not self.signal_skip_depth:
            if tag in _HEADING_TAGS:
                self.heading_stack.append([])
            if tag in _CONTENT_BLOCK_TAGS:
                self.block_stack.append([])

    def leave(self, node: Node) -> None:
        tag = node.tag
        if tag in _SIGNAL_SKIP_TAGS:
            self.signal_skip_depth -= 1
            if not self.signal_skip_depth and self.noise_parts is not None:
                if text := _joined_text(self.noise_parts):
                    self.noise_blocks.append(text)
                self.noise_parts = None
        elif not self.signal_skip_depth:
            if tag in _HEADING_TAGS:
                text = _joined_text(self.heading_stack.pop())
                if text and self.leading_heading is None:
                    self.leading_heading = text
            if tag in _CONTENT_BLOCK_TAGS:
                if text := _joined_text(self.block_stack.pop()):
                    self.content_blocks.append(text)
                    self.paragraph_count += tag in _PARAGRAPH_TAGS
        if self.collect_text and not self.readable_skip_depth:
            if tag == "a" and self.anchor_stack:
                if self.anchor_stack.pop():
                    anchor_text = _joined_text(self.anchor_parts or [])
                    self.anchor_parts = None
                    if anchor_text:
                        self.label_parts.append(f"<a>{anchor_text}</a>")
            if tag in _LABEL_BLOCK_TAGS and self.anchor_parts is None:
                self.label_parts.append("\n")
            if tag in _LANDMARK_TAGS and self.nav_stack:
                if self.nav_stack.pop():
                    self.nav_depth -= 1
                    if self.nav_depth == 0 and self.nav_marker_index is not None:
                        if any(part.strip() for part in self.label_parts[self.nav_marker_index + 1:]):
                            self.label_parts.append("\n[/NAV]\n")
                        else:
                            del self.label_parts[self.nav_marker_index:]
                        self.nav_marker_index = None
            if tag in {"main", "article"} and self.main_depth > 0:
                self.main_depth -= 1
        if tag in _SKIP_TAGS:
            self.readable_skip_depth -= 1
        if tag == "title":
            self.title_depth -= 1

    def text(self, data: str) -> None:
        text = data.strip()
        if not text:
            return
        if self.title_depth:
            self.title_parts.append(text)
        if self.collect_text and not self.readable_skip_depth:
            self.readable_parts.append(text)
            if self.anchor_parts is not None:
                self.anchor_parts.append(text)
            else:
                self.label_parts.append(text)
        if self.signal_skip_depth:
            if self.noise_parts is not None:
                self.noise_parts.append(text)
            return
        self.signal_parts.append(text)
        if self.block_stack:
            self.block_stack[-1].append(text)
        if self.heading_stack:
            self.heading_stack[-1].append(text)

    def result(self) -> tuple[str, str, dict[str, object]]:
        signal = _signal(
            _joined_text(self.signal_parts), self.content_blocks, self.paragraph_count,
            self.noise_blocks, self.region_counts,
        )
        metadata = {}
        title = _joined_text(self.title_parts)
        if title:
            metadata["document_title"] = title
        if self.leading_heading:
            metadata["leading_heading"] = self.leading_heading
        metadata.update(self.metadata)
        if self.html_language:
            metadata["language"] = self.html_language
        if metadata:
            signal["derived_metadata"] = metadata
        label = "\n".join(
            line for part in " ".join(self.label_parts).splitlines()
            if (line := " ".join(part.split()))
        )
        if self.collect_text:
            header_lines: list[str] = []
            if title:
                header_lines.append(f"Title: {title}")
            if description := self.metadata.get("description"):
                header_lines.append(f"Description: {description}")
            if header_lines:
                prefix = "\n".join(header_lines)
                label = f"{prefix}\n{label}" if label else prefix
        return _joined_text(self.readable_parts), label, signal

    def record_meta(self, attrs: dict[str, str | None]) -> None:
        content = " ".join((attrs.get("content") or "").split())
        if not content:
            return
        name = (attrs.get("name") or "").strip().lower()
        prop = (attrs.get("property") or "").strip().lower()
        http_equiv = (attrs.get("http-equiv") or "").strip().lower()
        if name in {"language", "dc.language"} or http_equiv == "content-language" or prop == "og:locale":
            language = _normalize_language_tag(content)
            if language is not None:
                self.metadata.setdefault("language", language)
        elif name == "description" or prop == "og:description":
            self.metadata.setdefault("description", content)
        elif name == "author" or prop == "article:author":
            self.metadata.setdefault("author", content)
        elif name in {"date", "pubdate"} or prop in {"article:published_time", "og:published_time"}:
            self.metadata.setdefault("published_time", content)


def _signal(
    text: str, content_blocks: list[str], paragraph_count: int,
    noise_blocks: list[str], region_counts: dict[str, int],
) -> dict[str, object]:
    text_length = len(text)
    block_count = len(content_blocks)
    score = max(0, text_length - block_count * 8) if block_count else 0
    noise_length = len(_joined_text(noise_blocks))
    return {
        "version": READABILITY_SIGNAL_VERSION,
        "is_probably_readable": text_length >= 120 and score >= 100 and (paragraph_count >= 1 or block_count >= 2),
        "text_length": text_length,
        "paragraph_count": paragraph_count,
        "content_block_count": block_count,
        "score": score,
        "template_noise_text_length": noise_length,
        "template_noise_ratio": round(noise_length / (text_length + noise_length), 3) if text_length + noise_length else 0.0,
        "region_counts": region_counts,
    }


def _has_surrogate_code_point(text: str) -> bool:
    return any(0xD800 <= ord(char) <= 0xDFFF for char in text)


def _normalize_language_tag(value: str) -> str | None:
    first = value.split(",", 1)[0].strip()
    if not first:
        return None
    normalized = first.replace("_", "-")
    parts = [part for part in normalized.split("-") if part]
    if not parts:
        return None
    primary = parts[0].lower()
    if not primary.isalpha() or len(primary) not in {2, 3}:
        return None
    normalized_parts = [primary]
    for part in parts[1:]:
        if not part.isalnum() or len(part) > 8:
            return None
        normalized_parts.append(part)
    return "-".join(normalized_parts)
