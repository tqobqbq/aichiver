from __future__ import annotations

from collections import Counter
from html.parser import HTMLParser
import re
from typing import Any


SITE_STRUCTURE_SCHEMA_VERSION = "2026-05-12.1"

_HTML_KEYS = ("html", "raw_html", "body_html", "content_html")
_TEXT_KEYS = ("text", "body_text", "content")
_AUTH_TEXT_PATTERN = re.compile(r"\b(log\s*in|login|sign\s*in|subscribe|register)\b", re.IGNORECASE)
_PAGINATION_TEXT_PATTERN = re.compile(r"\b(next|older|newer|page\s*\d+)\b", re.IGNORECASE)


def build_site_structure(sample: dict[str, Any]) -> dict[str, object] | None:
    html = _first_non_empty_string(sample, _HTML_KEYS)
    text = _first_non_empty_string(sample, _TEXT_KEYS)
    if html:
        parser = _SiteStructureParser()
        parser.feed(html)
        parser.close()
        return parser.to_payload(source="html")
    if text:
        return _text_payload(text)
    return None


class _SiteStructureParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tag_counts: Counter[str] = Counter()
        self.selector_counts: Counter[str] = Counter()
        self.depth = 0
        self.max_depth = 0
        self.link_count = 0
        self.image_count = 0
        self.form_count = 0
        self.password_field = False
        self.has_article = False
        self.has_time = False
        self.rel_next = False
        self.pagination_link_texts: list[str] = []
        self.forms: list[dict[str, object]] = []
        self._current_form: dict[str, object] | None = None
        self._inside_link = False
        self._current_heading_tag: str | None = None
        self._current_heading_text: list[str] = []
        self.heading_texts: list[str] = []
        self._current_link_rel: set[str] = set()
        self._current_link_text: list[str] = []
        self._body_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_map = {name.lower(): value or "" for name, value in attrs}
        self.depth += 1
        self.max_depth = max(self.max_depth, self.depth)
        self.tag_counts[tag] += 1

        for class_name in attr_map.get("class", "").split():
            self.selector_counts[f".{class_name.strip()}"] += 1
        element_id = attr_map.get("id", "").strip()
        if element_id:
            self.selector_counts[f"#{element_id}"] += 1

        if tag == "a":
            self.link_count += 1
            self._inside_link = True
            self._current_link_rel = set(attr_map.get("rel", "").lower().split())
            self._current_link_text = []
            if "next" in self._current_link_rel:
                self.rel_next = True
        elif tag == "img":
            self.image_count += 1
        elif tag == "article":
            self.has_article = True
        elif tag == "time":
            self.has_time = True
        elif tag == "form":
            self.form_count += 1
            self._current_form = {
                "method": attr_map.get("method", "get").lower() or "get",
                "action": attr_map.get("action", ""),
                "input_types": [],
            }
        elif tag == "input":
            input_type = (attr_map.get("type") or "text").lower()
            if input_type == "password":
                self.password_field = True
            if self._current_form is not None:
                input_types = self._current_form["input_types"]
                if isinstance(input_types, list) and input_type not in input_types:
                    input_types.append(input_type)

        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self._current_heading_tag = tag
            self._current_heading_text = []

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "a":
            self._finish_link()
        elif tag == "form" and self._current_form is not None:
            self.forms.append(self._current_form)
            self._current_form = None
        elif tag == self._current_heading_tag:
            heading = _clean_joined_text(self._current_heading_text)
            if heading and heading not in self.heading_texts:
                self.heading_texts.append(_truncate(heading, 80))
            self._current_heading_tag = None
            self._current_heading_text = []
        self.depth = max(0, self.depth - 1)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        text = data.strip()
        if not text:
            return
        self._body_text.append(text)
        if self._current_heading_tag:
            self._current_heading_text.append(text)
        if self._inside_link:
            self._current_link_text.append(text)

    def to_payload(self, *, source: str) -> dict[str, object]:
        text = _clean_joined_text(self._body_text)
        return {
            "schema_version": SITE_STRUCTURE_SCHEMA_VERSION,
            "source": source,
            "dom": {
                "tag_counts": dict(sorted(self.tag_counts.items())),
                "max_depth": self.max_depth,
                "link_count": self.link_count,
                "image_count": self.image_count,
                "form_count": self.form_count,
            },
            "repeated_blocks": _repeated_selectors(self.selector_counts),
            "pagination": {
                "has_next_link": self.rel_next or bool(self.pagination_link_texts),
                "rel_next": self.rel_next,
                "link_texts": self.pagination_link_texts[:5],
            },
            "forms": self.forms[:5],
            "auth_wall": _auth_wall_payload(text, password_field=self.password_field),
            "content_hints": {
                "has_article": self.has_article,
                "has_time": self.has_time,
                "heading_texts": self.heading_texts[:8],
            },
        }

    def _finish_link(self) -> None:
        link_text = _clean_joined_text(self._current_link_text)
        is_next = "next" in self._current_link_rel or bool(_PAGINATION_TEXT_PATTERN.search(link_text))
        if is_next and link_text:
            self.pagination_link_texts.append(_truncate(link_text, 80))
        self._inside_link = False
        self._current_link_rel = set()
        self._current_link_text = []


def _text_payload(text: str) -> dict[str, object]:
    return {
        "schema_version": SITE_STRUCTURE_SCHEMA_VERSION,
        "source": "text",
        "dom": {
            "tag_counts": {},
            "max_depth": 0,
            "link_count": 0,
            "image_count": 0,
            "form_count": 0,
        },
        "repeated_blocks": [],
        "pagination": {
            "has_next_link": bool(_PAGINATION_TEXT_PATTERN.search(text)),
            "rel_next": False,
            "link_texts": [],
        },
        "forms": [],
        "auth_wall": _auth_wall_payload(text, password_field=False),
        "content_hints": {
            "has_article": False,
            "has_time": False,
            "heading_texts": [],
        },
    }


def _auth_wall_payload(text: str, *, password_field: bool) -> dict[str, object]:
    login_text = bool(_AUTH_TEXT_PATTERN.search(text))
    risk_flags: list[str] = []
    if password_field:
        risk_flags.append("password_field")
    if login_text:
        risk_flags.append("login_text")
    return {
        "password_field": password_field,
        "login_text": login_text,
        "risk_flags": risk_flags,
    }


def _repeated_selectors(counts: Counter[str]) -> list[dict[str, object]]:
    repeated = [
        {"selector_hint": selector, "count": count}
        for selector, count in counts.items()
        if count >= 2
    ]
    repeated.sort(key=lambda item: (-int(item["count"]), str(item["selector_hint"])))
    return repeated[:8]


def _first_non_empty_string(sample: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = sample.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _clean_joined_text(parts: list[str]) -> str:
    return " ".join(" ".join(parts).split())


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return f"{text[: limit - 1].rstrip()}..."
