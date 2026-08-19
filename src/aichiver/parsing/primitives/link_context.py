"""Bounded DOM context primitives for extracted links."""

from __future__ import annotations

from dataclasses import dataclass


MAX_DOM_PATH_LENGTH = 5

DOM_REGIONS = frozenset(
    {
        "aside",
        "article",
        "body",
        "comment",
        "footer",
        "main",
        "nav",
        "related",
        "sidebar",
        "unknown",
    }
)

DOM_TAGS = frozenset(
    {
        "a",
        "article",
        "aside",
        "blockquote",
        "body",
        "dd",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "section",
        "span",
        "table",
        "tbody",
        "td",
        "th",
        "thead",
        "tr",
        "ul",
        "other",
        "unknown",
    }
)

LINK_POSITIONS = frozenset({"only", "first", "middle", "last", "unknown"})
LINK_COUNT_BUCKETS = frozenset({"0", "1", "2-3", "4-7", "8-15", "16+"})
TEXT_LENGTH_BUCKETS = frozenset({"0", "1-39", "40-159", "160-639", "640+"})


@dataclass(frozen=True, slots=True)
class LinkDomContext:
    """Small, bounded description of where a visible link appears in the DOM."""

    region: str = "unknown"
    tag_path: tuple[str, ...] = ()
    container_tag: str = "unknown"
    link_position: str = "unknown"
    link_count_bucket: str = "0"
    container_text_length_bucket: str = "0"

    @classmethod
    def bounded(
        cls,
        *,
        region: str | None = None,
        tag_path: tuple[str, ...] = (),
        container_tag: str | None = None,
        link_position: str | None = None,
        link_count_bucket: str | None = None,
        container_text_length_bucket: str | None = None,
    ) -> "LinkDomContext":
        return cls(
            region=_member_or_default(region, DOM_REGIONS, "unknown"),
            tag_path=tuple(_bounded_tag(tag) for tag in tag_path[-MAX_DOM_PATH_LENGTH:]),
            container_tag=_bounded_tag(container_tag),
            link_position=_member_or_default(link_position, LINK_POSITIONS, "unknown"),
            link_count_bucket=_member_or_default(link_count_bucket, LINK_COUNT_BUCKETS, "0"),
            container_text_length_bucket=_member_or_default(
                container_text_length_bucket,
                TEXT_LENGTH_BUCKETS,
                "0",
            ),
        )


def bounded_dom_tag(tag: str | None) -> str:
    return _bounded_tag(tag)


def link_count_bucket(count: int) -> str:
    if count <= 0:
        return "0"
    if count == 1:
        return "1"
    if count <= 3:
        return "2-3"
    if count <= 7:
        return "4-7"
    if count <= 15:
        return "8-15"
    return "16+"


def text_length_bucket(length: int) -> str:
    if length <= 0:
        return "0"
    if length < 40:
        return "1-39"
    if length < 160:
        return "40-159"
    if length < 640:
        return "160-639"
    return "640+"


def link_position(index: int, count: int) -> str:
    if count <= 0 or index < 0 or index >= count:
        return "unknown"
    if count == 1:
        return "only"
    if index == 0:
        return "first"
    if index == count - 1:
        return "last"
    return "middle"


def _bounded_tag(tag: str | None) -> str:
    normalized = str(tag or "").lower()
    return normalized if normalized in DOM_TAGS else "other" if normalized else "unknown"


def _member_or_default(value: str | None, allowed: frozenset[str], default: str) -> str:
    normalized = str(value or "").lower()
    return normalized if normalized in allowed else default
