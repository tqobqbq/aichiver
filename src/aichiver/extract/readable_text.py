from __future__ import annotations

from html.parser import HTMLParser

from aichiver.extract.primitives.lexical import lexical_tokens


READABILITY_SIGNAL_VERSION = "2026-07-29.1"
TEXT_BLOCK_DENSITY_PROFILE = "boilerpipe-inspired-readable-text-block-density-v1"
MAX_REGION_COUNT = 65_535
_REGION_TAGS = (
    "article", "aside", "footer", "form", "header", "main",
    "nav", "ol", "section", "table", "ul",
)


def readable_text_preview(value: str) -> str:
    if "<" not in value or ">" not in value:
        return value
    parser = _ReadableHtmlTextParser()
    parser.feed(value)
    parser.close()
    text = parser.text()
    # An HTML document with no readable nodes is an empty extraction. Returning
    # the raw markup here leaks tags/scripts into topic scoring and term mining.
    return text


def readability_signal(value: str) -> dict[str, object]:
    has_surrogate_input = _has_surrogate_code_point(value)
    if "<" not in value or ">" not in value:
        text = " ".join(value.split())
        content_block_count = 1 if text else 0
        paragraph_count = 1 if len(text) >= 80 else 0
        score = _readability_score(len(text), content_block_count)
        signal: dict[str, object] = {
            "version": READABILITY_SIGNAL_VERSION,
            "is_probably_readable": _is_probably_readable(
                text_length=len(text),
                paragraph_count=paragraph_count,
                content_block_count=content_block_count,
                score=score,
            ),
            "text_length": len(text),
            "paragraph_count": paragraph_count,
            "content_block_count": content_block_count,
            "score": score,
            "template_noise_text_length": 0,
            "template_noise_ratio": 0.0,
            "region_counts": dict.fromkeys(_REGION_TAGS, 0),
        }
        signal["text_block_density_profile"] = _text_block_density_profile([text], [])
        if has_surrogate_input:
            signal["encoding_repair"] = "surrogateescape-preserved"
        return signal
    parser = _ReadabilitySignalParser()
    parser.feed(value)
    parser.close()
    signal = parser.signal()
    if has_surrogate_input:
        signal["encoding_repair"] = "surrogateescape-preserved"
    return signal


def readable_text_and_signal(value: str) -> tuple[str, dict[str, object]]:
    """Extract preview text and readability evidence in one HTML parse."""

    if "<" not in value or ">" not in value:
        return value, readability_signal(value)
    parser = _ReadabilitySignalParser(collect_readable_text=True)
    parser.feed(value)
    parser.close()
    signal = parser.signal()
    if _has_surrogate_code_point(value):
        signal["encoding_repair"] = "surrogateescape-preserved"
    return parser.readable_text(), signal


def page_text_views(value: str) -> tuple[str, str, dict[str, object]]:
    """Collect feature text and link-marked label text in one HTML parse."""
    if "<" not in value or ">" not in value:
        return value, value, readability_signal(value)
    parser = _ReadabilitySignalParser(collect_readable_text=True, collect_label_text=True)
    parser.feed(value)
    parser.close()
    signal = parser.signal()
    if _has_surrogate_code_point(value):
        signal["encoding_repair"] = "surrogateescape-preserved"
    title = signal.get("derived_metadata", {}).get("document_title", "")
    label_text = parser._label_text_parser.text()
    if title:
        label_text = f"Title: {title}\n{label_text}"
    return parser.readable_text(), label_text, signal


def _readability_score(text_length: int, content_block_count: int) -> int:
    if text_length <= 0 or content_block_count <= 0:
        return 0
    return max(0, text_length - (content_block_count * 8))


def _is_probably_readable(
    *,
    text_length: int,
    paragraph_count: int,
    content_block_count: int,
    score: int,
) -> bool:
    return text_length >= 120 and score >= 100 and (paragraph_count >= 1 or content_block_count >= 2)


class _ReadableHtmlTextParser(HTMLParser):
    # This is deliberately a cheap DOM approximation.  CSS visibility and
    # presentation metadata are outside the topic evidence contract.
    _SKIP_TAGS = {"head", "script", "style", "noscript", "template"}
    _BLOCK_TAGS = {"article", "main", "section", "div", "p", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self, *, extra_skip_tags: set[str] | None = None) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_tags = self._SKIP_TAGS | set(extra_skip_tags or ())
        self._skip_stack: list[str] = []
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        tag_name = tag.lower()
        if tag_name in self._skip_tags:
            self._skip_stack.append(tag_name)
            return
        if self._skip_stack:
            return
        if tag_name in self._BLOCK_TAGS:
            self._parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        tag_name = tag.lower()
        if self._skip_stack:
            if self._skip_stack[-1] == tag_name:
                self._skip_stack.pop()
            return
        if tag_name in self._BLOCK_TAGS:
            self._parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self._skip_stack:
            return
        text = data.strip()
        if text:
            self._parts.append(text)

    def text(self) -> str:
        return " ".join(" ".join(self._parts).split())


class _LabelTextParser(_ReadableHtmlTextParser):
    """Visible text with paragraph boundaries and anchors, without URLs/attributes."""

    def __init__(self) -> None:
        super().__init__()
        self._anchors: list[bool] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        super().handle_starttag(tag, attrs)
        if self._skip_stack:
            return
        if tag in self._BLOCK_TAGS or tag in {"nav", "header", "footer", "aside"}:
            self._parts.append("\n")
        if tag == "a":
            href = dict(attrs).get("href") or ""
            navigable = bool(href.strip()) and not href.strip().casefold().startswith(
                ("#", "javascript:", "mailto:", "tel:", "data:"),
            )
            self._anchors.append(navigable)
            if navigable:
                self._parts.append("<a>")

    def handle_endtag(self, tag: str) -> None:
        if not self._skip_stack:
            if tag == "a" and self._anchors and self._anchors.pop():
                self._parts.append("</a>")
            if tag in self._BLOCK_TAGS or tag in {"nav", "header", "footer", "aside"}:
                self._parts.append("\n")
        super().handle_endtag(tag)

    def text(self) -> str:
        return "\n".join(
            line for part in " ".join(self._parts).splitlines()
            if (line := " ".join(part.split()))
        )


class _ReadabilitySignalParser(HTMLParser):
    _CONTENT_BLOCK_TAGS = {"p", "li", "td", "blockquote", "pre", "h1", "h2", "h3", "h4", "h5", "h6"}
    _PARAGRAPH_TAGS = {"p", "li", "td", "blockquote", "pre"}

    def __init__(self, *, collect_readable_text: bool = False, collect_label_text: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self._text_parser = _ReadableHtmlTextParser(
            extra_skip_tags={"nav", "header", "footer", "aside"},
        )
        self._readable_text_parser = (
            _ReadableHtmlTextParser() if collect_readable_text else None
        )
        self._label_text_parser = _LabelTextParser() if collect_label_text else None
        self._skip_tags = self._text_parser._skip_tags
        self._skip_stack: list[str] = []
        self._block_stack: list[dict[str, object]] = []
        self._content_blocks: list[str] = []
        self._paragraph_count = 0
        self._template_noise_stack: list[dict[str, object]] = []
        self._template_noise_blocks: list[str] = []
        self._title_parts: list[str] = []
        self._in_title = False
        self._heading_stack: list[dict[str, object]] = []
        self._leading_heading: str | None = None
        self._metadata: dict[str, str] = {}
        self._region_counts = dict.fromkeys(_REGION_TAGS, 0)

    def handle_starttag(self, tag: str, attrs) -> None:
        self._text_parser.handle_starttag(tag, attrs)
        if self._readable_text_parser is not None:
            self._readable_text_parser.handle_starttag(tag, attrs)
        if self._label_text_parser is not None:
            self._label_text_parser.handle_starttag(tag, attrs)
        tag_name = tag.lower()
        if tag_name in self._region_counts:
            self._region_counts[tag_name] = min(
                MAX_REGION_COUNT, self._region_counts[tag_name] + 1,
            )
        if tag_name == "html":
            self._record_html_language(attrs)
        if tag_name == "meta":
            self._record_meta(attrs)
        if tag_name == "title":
            self._in_title = True
        if not self._skip_stack and tag_name in {"nav", "header", "footer", "aside"}:
            self._skip_stack.append(tag_name)
            self._template_noise_stack.append({"tag": tag_name, "parts": []})
            return
        if tag_name in self._skip_tags:
            self._skip_stack.append(tag_name)
            return
        if self._skip_stack:
            return
        if tag_name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self._heading_stack.append({"tag": tag_name, "parts": []})
        if tag_name in self._CONTENT_BLOCK_TAGS:
            self._block_stack.append({"tag": tag_name, "parts": []})

    def handle_endtag(self, tag: str) -> None:
        self._text_parser.handle_endtag(tag)
        if self._readable_text_parser is not None:
            self._readable_text_parser.handle_endtag(tag)
        if self._label_text_parser is not None:
            self._label_text_parser.handle_endtag(tag)
        tag_name = tag.lower()
        if tag_name == "title":
            self._in_title = False
        if self._skip_stack:
            if self._skip_stack[-1] == tag_name:
                self._skip_stack.pop()
                if self._template_noise_stack and self._template_noise_stack[-1]["tag"] == tag_name:
                    block = self._template_noise_stack.pop()
                    text = " ".join(" ".join(block["parts"]).split())
                    if text:
                        self._template_noise_blocks.append(text)
            return
        if self._heading_stack and self._heading_stack[-1]["tag"] == tag_name:
            heading = self._heading_stack.pop()
            text = " ".join(" ".join(heading["parts"]).split())
            if text and self._leading_heading is None:
                self._leading_heading = text
        if not self._block_stack:
            return
        if self._block_stack[-1]["tag"] != tag_name:
            return
        block = self._block_stack.pop()
        text = " ".join(" ".join(block["parts"]).split())
        if not text:
            return
        self._content_blocks.append(text)
        if tag_name in self._PARAGRAPH_TAGS:
            self._paragraph_count += 1

    def handle_data(self, data: str) -> None:
        self._text_parser.handle_data(data)
        if self._readable_text_parser is not None:
            self._readable_text_parser.handle_data(data)
        if self._label_text_parser is not None:
            self._label_text_parser.handle_data(data)
        if self._in_title:
            text = data.strip()
            if text:
                self._title_parts.append(text)
        if self._skip_stack:
            if self._template_noise_stack:
                text = data.strip()
                if text:
                    self._template_noise_stack[-1]["parts"].append(text)
            return
        text = data.strip()
        if not text:
            return
        if self._block_stack:
            self._block_stack[-1]["parts"].append(text)
        if self._heading_stack:
            self._heading_stack[-1]["parts"].append(text)

    def signal(self) -> dict[str, object]:
        text = self._text_parser.text()
        text_length = len(text)
        content_block_count = len(self._content_blocks)
        score = _readability_score(text_length, content_block_count)
        template_noise_text_length = len(" ".join(" ".join(self._template_noise_blocks).split()))
        signal: dict[str, object] = {
            "version": READABILITY_SIGNAL_VERSION,
            "is_probably_readable": _is_probably_readable(
                text_length=text_length,
                paragraph_count=self._paragraph_count,
                content_block_count=content_block_count,
                score=score,
            ),
            "text_length": text_length,
            "paragraph_count": self._paragraph_count,
            "content_block_count": content_block_count,
            "score": score,
            "template_noise_text_length": template_noise_text_length,
            "template_noise_ratio": _template_noise_ratio(text_length, template_noise_text_length),
            "region_counts": dict(self._region_counts),
        }
        signal["text_block_density_profile"] = _text_block_density_profile(
            self._content_blocks,
            self._template_noise_blocks,
        )
        derived_metadata = self._derived_metadata()
        if derived_metadata:
            signal["derived_metadata"] = derived_metadata
        return signal

    def readable_text(self) -> str:
        if self._readable_text_parser is None:
            raise RuntimeError("readable text collection was not requested")
        return self._readable_text_parser.text()

    def _derived_metadata(self) -> dict[str, str]:
        metadata: dict[str, str] = {}
        document_title = " ".join(" ".join(self._title_parts).split())
        if document_title:
            metadata["document_title"] = document_title
        if self._leading_heading:
            metadata["leading_heading"] = self._leading_heading
        metadata.update(self._metadata)
        return metadata

    def _record_meta(self, attrs) -> None:
        attr_map = {str(name).lower(): str(value).strip() for name, value in attrs if name and value}
        content = " ".join(attr_map.get("content", "").split())
        if not content:
            return
        name = attr_map.get("name", "").lower()
        prop = attr_map.get("property", "").lower()
        http_equiv = attr_map.get("http-equiv", "").lower()
        if name in {"language", "dc.language"} or http_equiv == "content-language" or prop == "og:locale":
            language = _normalize_language_tag(content)
            if language is not None:
                self._metadata.setdefault("language", language)
            return
        if name == "description" or prop == "og:description":
            self._metadata.setdefault("description", content)
            return
        if name == "author" or prop == "article:author":
            self._metadata.setdefault("author", content)
            return
        if name in {"date", "pubdate"} or prop in {"article:published_time", "og:published_time"}:
            self._metadata.setdefault("published_time", content)

    def _record_html_language(self, attrs) -> None:
        attr_map = {str(name).lower(): str(value).strip() for name, value in attrs if name and value}
        language = _normalize_language_tag(attr_map.get("lang", ""))
        if language is not None:
            self._metadata.setdefault("language", language)


def _template_noise_ratio(text_length: int, template_noise_text_length: int) -> float:
    total_visible_text_length = text_length + template_noise_text_length
    if total_visible_text_length <= 0:
        return 0.0
    return round(template_noise_text_length / total_visible_text_length, 3)


def _text_block_density_profile(content_blocks: list[str], template_noise_blocks: list[str]) -> dict[str, object]:
    normalized_blocks = [_normalize_block_text(block) for block in content_blocks]
    normalized_blocks = [block for block in normalized_blocks if block]
    normalized_template_blocks = [_normalize_block_text(block) for block in template_noise_blocks]
    normalized_template_blocks = [block for block in normalized_template_blocks if block]
    block_profiles = [_block_profile(block) for block in normalized_blocks]
    candidate_profiles = [
        profile
        for profile in block_profiles
        if int(profile["word_count"]) >= 8 and int(profile["text_length"]) >= 40
    ]
    short_block_count = sum(
        1
        for profile in block_profiles
        if int(profile["word_count"]) < 8 or int(profile["text_length"]) < 40
    )
    return {
        "profile": TEXT_BLOCK_DENSITY_PROFILE,
        "algorithm": "shallow-text-block-length-and-token-density",
        "source": "readability_signal.content_blocks",
        "content_block_count": len(normalized_blocks),
        "template_noise_block_count": len(normalized_template_blocks),
        "candidate_content_block_count": len(candidate_profiles),
        "short_block_count": short_block_count,
        "max_block_text_length": max((int(profile["text_length"]) for profile in block_profiles), default=0),
        "average_block_text_length": _rounded_average([int(profile["text_length"]) for profile in block_profiles]),
        "average_block_word_count": _rounded_average([int(profile["word_count"]) for profile in block_profiles]),
        "limitations": [
            "block_density_evidence_only",
            "not_trained_boilerplate_classifier",
            "raw_block_text_not_returned",
        ],
    }


def _block_profile(text: str) -> dict[str, object]:
    tokens = _readable_tokens(text)
    return {
        "text_length": len(text),
        "word_count": len(tokens),
    }


def _normalize_block_text(text: str) -> str:
    return " ".join(text.split())


def _rounded_average(values: list[int]) -> float:
    if not values:
        return 0.0
    return round(sum(values) / len(values), 3)


def _readable_tokens(text: str) -> list[str]:
    return lexical_tokens(text)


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
