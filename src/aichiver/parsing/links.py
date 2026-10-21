from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urljoin, urlsplit

from selectolax.parser import HTMLParser, Node

from aichiver.parsing.html import parse_html
from aichiver.parsing.primitives.link_context import (
    LinkDomContext,
    bounded_dom_tag,
    link_count_bucket,
    link_position,
    text_length_bucket,
)


@dataclass(slots=True)
class ExtractedLink:
    source_url: str
    target_url: str
    raw_href: str
    anchor_text: str | None
    surrounding_text: str | None
    dom: LinkDomContext
    left_context: str | None = None
    right_context: str | None = None
    container_text: str | None = None
    element_tag: str = "a"


AssetKind = Literal[
    "attachment",
    "audio",
    "embed",
    "font",
    "image",
    "script",
    "stylesheet",
    "track",
    "video",
]


@dataclass(frozen=True, slots=True)
class ExtractedAsset:
    """One bounded, deterministic non-HTML reference from a document."""

    source_url: str
    target_url: str
    raw_reference: str
    kind: AssetKind
    element_tag: str
    attribute: str
    semantic_text: str | None
    surrounding_text: str | None
    dom: LinkDomContext


@dataclass(frozen=True, slots=True)
class ExtractedReferences:
    """Static document references split into disjoint semantic lanes."""

    html_links: tuple[ExtractedLink, ...]
    assets: tuple[ExtractedAsset, ...]


@dataclass(slots=True)
class _ContainerMetrics:
    link_positions: dict[int, int]
    link_count: int
    text_length: int


MAX_SURROUNDING_TEXT_LENGTH = 500
MAX_ANCHOR_TEXT_LENGTH = 256
MAX_CONTEXT_SIDE_LENGTH = 240
MAX_CONTAINER_TEXT_LENGTH = 500
MAX_ASSET_TEXT_LENGTH = 256
CONTEXT_TAGS = {"article", "aside", "blockquote", "dd", "div", "dl", "dt", "footer", "li", "main", "nav", "p", "section", "td", "th"}
NON_PAGE_TEXT_TAGS = frozenset({"head", "script", "style", "noscript", "template"})
TAG_REGIONS = {
    "main": "main",
    "article": "article",
    "nav": "nav",
    "footer": "footer",
    "aside": "aside",
}
ROLE_REGIONS = {
    "complementary": "sidebar",
    "contentinfo": "footer",
    "main": "main",
    "navigation": "nav",
}

_NAVIGATION_SELECTOR = "a[href],area[href],link[href]"
_ASSET_SELECTOR = "[data],[href],[poster],[src],[srcset]"
_ATTACHMENT_EXTENSIONS = frozenset(
    {
        ".7z",
        ".csv",
        ".doc",
        ".docx",
        ".epub",
        ".gz",
        ".json",
        ".odf",
        ".ods",
        ".odt",
        ".pdf",
        ".ppt",
        ".pptx",
        ".rar",
        ".rtf",
        ".tar",
        ".txt",
        ".xls",
        ".xlsx",
        ".xml",
        ".zip",
    }
)
_IMAGE_EXTENSIONS = frozenset(
    {".avif", ".bmp", ".gif", ".ico", ".jpeg", ".jpg", ".png", ".svg", ".webp"}
)
_AUDIO_EXTENSIONS = frozenset({".aac", ".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wav"})
_VIDEO_EXTENSIONS = frozenset({".avi", ".m4v", ".mkv", ".mov", ".mp4", ".ogv", ".webm"})
_FONT_EXTENSIONS = frozenset({".eot", ".otf", ".ttf", ".woff", ".woff2"})


def _normalized_or_none(text: str | None) -> str | None:
    if text is None:
        return None
    normalized = _normalize_whitespace(text)
    return normalized or None


def _normalize_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _bounded_text(text: str | None, limit: int) -> str | None:
    normalized = _normalized_or_none(text)
    if normalized is None:
        return None
    return normalized[:limit].rstrip() or None


def _meaningful_ancestor(node: Node) -> Node | None:
    current = node.parent
    fallback = current
    while current is not None:
        if current.tag in CONTEXT_TAGS:
            return current
        if current.tag not in {"html", "-undef"}:
            fallback = current
        current = current.parent
    return fallback


def _structural_page_text(current: Node | None) -> str:
    ancestor = current
    while ancestor is not None:
        if ancestor.tag in NON_PAGE_TEXT_TAGS:
            return ""
        ancestor = ancestor.parent

    parts: list[str] = []

    def _collect(subtree: Node | None) -> None:
        if subtree is None or subtree.tag in NON_PAGE_TEXT_TAGS:
            return
        if subtree.tag == "-text":
            text = _normalized_or_none(subtree.text())
            if text:
                parts.append(text)
            return

        child = subtree.child
        while child is not None:
            _collect(child)
            child = child.next

    _collect(current)
    return " ".join(parts)


def _sibling_text(node: Node | None, direction: str) -> str:
    parts: list[str] = []
    current = node
    while current is not None:
        text = _structural_page_text(current)
        if text:
            if direction == "prev":
                parts.insert(0, text)
            else:
                parts.append(text)
        current = current.prev if direction == "prev" else current.next
    return " ".join(parts)


def _context_parts(node: Node, ancestor: Node) -> tuple[str, str]:
    before_parts: list[str] = []
    after_parts: list[str] = []
    current = node

    while current.parent is not None and current.mem_id != ancestor.mem_id:
        if ancestor.tag == "body" and current.parent.mem_id == ancestor.mem_id:
            before_text = _body_level_sibling_text(current.prev, "prev")
            after_text = _body_level_sibling_text(current.next, "next")
        else:
            before_text = _sibling_text(current.prev, "prev")
            after_text = _sibling_text(current.next, "next")
        if before_text:
            before_parts.insert(0, before_text)
        if after_text:
            after_parts.append(after_text)
        current = current.parent

    return " ".join(before_parts), " ".join(after_parts)


def _bounded_surrounding_text(before_text: str, anchor_text: str | None, after_text: str) -> str | None:
    anchor = _bounded_text(anchor_text, MAX_ANCHOR_TEXT_LENGTH) or ""
    before = _normalize_whitespace(before_text)
    after = _normalize_whitespace(after_text)
    combined = _normalize_whitespace(" ".join(part for part in [before, anchor, after] if part))
    if not combined:
        return None
    if len(combined) <= MAX_SURROUNDING_TEXT_LENGTH or not anchor:
        return combined[:MAX_SURROUNDING_TEXT_LENGTH].rstrip()

    remaining = MAX_SURROUNDING_TEXT_LENGTH - len(anchor)
    if remaining <= 0:
        return anchor[:MAX_SURROUNDING_TEXT_LENGTH]

    before_chars = remaining // 2
    after_chars = remaining - before_chars

    before_slice = before[-before_chars:]
    after_slice = after[:after_chars]

    if len(before_slice) < before_chars:
        extra = before_chars - len(before_slice)
        after_slice = after[: min(len(after), after_chars + extra)]
    elif len(after_slice) < after_chars:
        extra = after_chars - len(after_slice)
        before_slice = before[-min(len(before), before_chars + extra) :]

    return _normalize_whitespace(" ".join(part for part in [before_slice, anchor, after_slice] if part))[:MAX_SURROUNDING_TEXT_LENGTH].rstrip()


def _surrounding_text(node: Node, anchor_text: str | None) -> str | None:
    ancestor = _meaningful_ancestor(node)
    if ancestor is None:
        return None
    before_text, after_text = _context_parts(node, ancestor)
    return _bounded_surrounding_text(before_text, anchor_text, after_text)


def _context_evidence(
    node: Node,
    anchor_text: str | None,
) -> tuple[str | None, str | None, str | None, str | None]:
    ancestor = _meaningful_ancestor(node)
    if ancestor is None:
        return None, None, None, None
    before_text, after_text = _context_parts(node, ancestor)
    left = _bounded_text(before_text[-MAX_CONTEXT_SIDE_LENGTH:], MAX_CONTEXT_SIDE_LENGTH)
    right = _bounded_text(after_text, MAX_CONTEXT_SIDE_LENGTH)
    surrounding = _bounded_surrounding_text(before_text, anchor_text, after_text)

    container = _layout_container(node)
    container_before, container_after = _context_parts(node, container)
    container_text = _bounded_surrounding_text(
        container_before,
        anchor_text,
        container_after,
    )
    return left, right, surrounding, _bounded_text(
        container_text,
        MAX_CONTAINER_TEXT_LENGTH,
    )


def _attribute_tokens(node: Node) -> set[str]:
    tokens: set[str] = set()
    for key in ("id", "class"):
        value = node.attributes.get(key)
        if not value:
            continue
        tokens.update(token for token in re.split(r"[\s_-]+", value.lower()) if token)
    return tokens


def _region_from_attributes(node: Node) -> str | None:
    role = (node.attributes.get("role") or "").lower()
    if role in ROLE_REGIONS:
        return ROLE_REGIONS[role]

    tokens = _attribute_tokens(node)
    if "comment" in tokens or "comments" in tokens:
        return "comment"
    if "related" in tokens:
        return "related"
    if "sidebar" in tokens:
        return "sidebar"
    if "nav" in tokens:
        return "nav"
    if "footer" in tokens:
        return "footer"
    if "main" in tokens:
        return "main"
    return None


def _is_body_level_context_boundary(node: Node) -> bool:
    if node.tag == "-text":
        return False
    return node.tag in CONTEXT_TAGS or node.tag in TAG_REGIONS or node.tag == "header" or _region_from_attributes(node) is not None


def _body_level_sibling_text(node: Node | None, direction: str) -> str:
    parts: list[str] = []
    current = node
    while current is not None:
        if _is_body_level_context_boundary(current):
            break
        text = _structural_page_text(current)
        if text:
            if direction == "prev":
                parts.insert(0, text)
            else:
                parts.append(text)
        current = current.prev if direction == "prev" else current.next
    return " ".join(parts)


def _dom_region(node: Node) -> str:
    current = node.parent
    while current.parent is not None:
        region = _region_from_attributes(current)
        if region is not None:
            return region
        if current.tag in TAG_REGIONS:
            return TAG_REGIONS[current.tag]
        current = current.parent
    return "body"


def _layout_container(node: Node) -> Node:
    current = node.parent
    fallback = current or node
    while current is not None:
        if current.tag in CONTEXT_TAGS:
            return current
        if current.tag == "body":
            return fallback
        if current.tag not in {"html", "-undef"}:
            fallback = current
        current = current.parent
    return fallback


def _tag_path(node: Node) -> tuple[str, ...]:
    tags: list[str] = []
    current: Node | None = node
    while current is not None and current.tag not in {"html", "-undef"}:
        tags.append(bounded_dom_tag(current.tag))
        current = current.parent
    return tuple(reversed(tags))


def _container_metrics(
    container: Node,
    cache: dict[tuple[int, str], _ContainerMetrics],
    *,
    selector: str,
) -> _ContainerMetrics:
    key = (container.mem_id, selector)
    cached = cache.get(key)
    if cached is not None:
        return cached
    links = container.css(selector)
    metrics = _ContainerMetrics(
        link_positions={link.mem_id: index for index, link in enumerate(links)},
        link_count=len(links),
        text_length=len(_structural_page_text(container)),
    )
    cache[key] = metrics
    return metrics


def _link_dom_context(
    node: Node,
    metrics_cache: dict[tuple[int, str], _ContainerMetrics],
    *,
    selector: str = "a[href]",
) -> LinkDomContext:
    container = _layout_container(node)
    metrics = _container_metrics(container, metrics_cache, selector=selector)
    index = metrics.link_positions.get(node.mem_id, -1)
    return LinkDomContext.bounded(
        region=_dom_region(node),
        tag_path=_tag_path(node),
        container_tag=container.tag,
        link_position=link_position(index, metrics.link_count),
        link_count_bucket=link_count_bucket(metrics.link_count),
        container_text_length_bucket=text_length_bucket(metrics.text_length),
    )


def extract_document_references(
    base_url: str,
    html: str,
    *,
    document: HTMLParser | None = None,
) -> ExtractedReferences:
    """Split bounded static HTTP(S) references into HTML and asset lanes.

    This is deliberately semantic rather than content-type clairvoyance:
    anchors and navigation relations are HTML unless they explicitly download
    or name a well-known asset suffix. Embedded/replay references are assets.
    Every emitted attribute candidate belongs to exactly one lane.
    """

    tree = document if document is not None else parse_html(html)
    html_links: list[ExtractedLink] = []
    assets: list[ExtractedAsset] = []
    metrics_cache: dict[tuple[int, str], _ContainerMetrics] = {}

    for node in tree.root.traverse():
        tag = str(node.tag or "").lower()
        if tag in {"a", "area"}:
            raw = node.attributes.get("href")
            target = _http_target(base_url, raw)
            if target is None or raw is None:
                continue
            raw = raw.strip()
            asset_kind = _anchor_asset_kind(node, target)
            if asset_kind is None:
                html_links.append(
                    _extracted_html_link(
                        base_url,
                        node,
                        raw,
                        metrics_cache,
                        selector=_NAVIGATION_SELECTOR,
                    )
                )
            else:
                assets.append(
                    _extracted_asset(
                        base_url,
                        node,
                        raw,
                        "href",
                        asset_kind,
                        metrics_cache,
                    )
                )
            continue

        if tag == "link":
            raw = node.attributes.get("href")
            target = _http_target(base_url, raw)
            if target is None or raw is None:
                continue
            raw = raw.strip()
            if _link_element_is_html_navigation(node):
                html_links.append(
                    _extracted_html_link(
                        base_url,
                        node,
                        raw,
                        metrics_cache,
                        selector=_NAVIGATION_SELECTOR,
                    )
                )
            else:
                assets.append(
                    _extracted_asset(
                        base_url,
                        node,
                        raw,
                        "href",
                        _asset_kind(node, target),
                        metrics_cache,
                    )
                )
            continue

        for attribute, raw in _asset_attributes(node):
            target = _http_target(base_url, raw)
            if target is None:
                continue
            assets.append(
                _extracted_asset(
                    base_url,
                    node,
                    raw,
                    attribute,
                    _asset_kind(node, target, attribute=attribute),
                    metrics_cache,
                )
            )

    return ExtractedReferences(tuple(html_links), tuple(assets))


def _extracted_html_link(
    base_url: str,
    node: Node,
    raw_href: str,
    metrics_cache: dict[tuple[int, str], _ContainerMetrics],
    *,
    selector: str,
) -> ExtractedLink:
    anchor_text = _bounded_text(_structural_page_text(node), MAX_ANCHOR_TEXT_LENGTH)
    left, right, surrounding, container_text = _context_evidence(node, anchor_text)
    return ExtractedLink(
        source_url=base_url,
        target_url=urljoin(base_url, raw_href),
        raw_href=raw_href,
        anchor_text=anchor_text,
        surrounding_text=surrounding,
        dom=_link_dom_context(node, metrics_cache, selector=selector),
        left_context=left,
        right_context=right,
        container_text=container_text,
        element_tag=str(node.tag or "a").lower(),
    )


def _extracted_asset(
    base_url: str,
    node: Node,
    raw_reference: str,
    attribute: str,
    kind: AssetKind,
    metrics_cache: dict[tuple[int, str], _ContainerMetrics],
) -> ExtractedAsset:
    semantic_text = _asset_semantic_text(node)
    return ExtractedAsset(
        source_url=base_url,
        target_url=urljoin(base_url, raw_reference),
        raw_reference=raw_reference,
        kind=kind,
        element_tag=str(node.tag or "").lower(),
        attribute=attribute,
        semantic_text=semantic_text,
        surrounding_text=_surrounding_text(node, semantic_text),
        dom=_link_dom_context(node, metrics_cache, selector=_ASSET_SELECTOR),
    )


def _http_target(base_url: str, raw: str | None) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    target = urljoin(base_url, raw.strip())
    try:
        parts = urlsplit(target)
    except ValueError:
        return None
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        return None
    return target


def _anchor_asset_kind(node: Node, target: str) -> AssetKind | None:
    attributes = node.attributes
    relations = _attribute_words(attributes.get("rel"))
    if "download" in attributes or "attachment" in relations:
        return _kind_from_url(target) or "attachment"
    return _kind_from_url(target)


def _link_element_is_html_navigation(node: Node) -> bool:
    relations = _attribute_words(node.attributes.get("rel"))
    media_type = (node.attributes.get("type") or "").split(";", 1)[0].strip().casefold()
    if relations & {"canonical", "next", "prev"}:
        return True
    return "alternate" in relations and media_type in {"", "text/html", "application/xhtml+xml"}


def _asset_attributes(node: Node) -> tuple[tuple[str, str], ...]:
    tag = str(node.tag or "").lower()
    names = {
        "audio": ("src",),
        "embed": ("src",),
        "iframe": ("src",),
        "img": ("src", "srcset"),
        "input": ("src",) if (node.attributes.get("type") or "").casefold() == "image" else (),
        "object": ("data",),
        "script": ("src",),
        "source": ("src", "srcset"),
        "track": ("src",),
        "video": ("src", "poster"),
    }.get(tag, ())
    values: list[tuple[str, str]] = []
    for name in names:
        raw = node.attributes.get(name)
        if not isinstance(raw, str) or not raw.strip():
            continue
        if name == "srcset":
            values.extend((name, value) for value in _srcset_references(raw))
        else:
            values.append((name, raw.strip()))
    return tuple(values)


def _srcset_references(value: str) -> tuple[str, ...]:
    """Read srcset URL tokens; commas within a URL also belong to that URL.

    HTML separates a URL from its descriptors with ASCII whitespace. Only
    trailing URL commas or commas outside descriptor parentheses end a
    candidate, so a data URI must stay intact until HTTP filtering.
    """
    references: list[str] = []
    whitespace = " \t\n\f\r"
    position = 0
    size = len(value)
    while position < size:
        while position < size and value[position] in whitespace + ",":
            position += 1
        start = position
        while position < size and value[position] not in whitespace:
            position += 1
        url = value[start:position]
        if not url:
            break
        references.append(url.rstrip(","))
        if url.endswith(","):
            continue
        parentheses = False
        while position < size:
            character = value[position]
            position += 1
            if character == "(":
                parentheses = True
            elif character == ")":
                parentheses = False
            elif character == "," and not parentheses:
                break
    return tuple(references)


def _asset_kind(
    node: Node,
    target: str,
    *,
    attribute: str = "href",
) -> AssetKind:
    tag = str(node.tag or "").lower()
    if attribute == "poster" or tag in {"img", "input"}:
        return "image"
    if tag == "script":
        return "script"
    if tag == "audio":
        return "audio"
    if tag == "video":
        return "video"
    if tag == "track":
        return "track"
    if tag == "source":
        media_type = (node.attributes.get("type") or "").casefold()
        parent_tag = str(getattr(node.parent, "tag", "") or "").lower()
        if parent_tag == "picture" or media_type.startswith("image/"):
            return "image"
        if parent_tag == "audio" or media_type.startswith("audio/"):
            return "audio"
        if parent_tag == "video" or media_type.startswith("video/"):
            return "video"
    if tag == "link":
        relations = _attribute_words(node.attributes.get("rel"))
        asset_as = (node.attributes.get("as") or "").casefold()
        if "stylesheet" in relations or asset_as == "style":
            return "stylesheet"
        if "icon" in relations or asset_as == "image":
            return "image"
        if asset_as == "font":
            return "font"
        if asset_as == "script" or "modulepreload" in relations:
            return "script"
        if asset_as == "audio":
            return "audio"
        if asset_as == "video":
            return "video"
    return _kind_from_url(target) or "embed"


def _kind_from_url(target: str) -> AssetKind | None:
    path = urlsplit(target).path.casefold()
    dot = path.rfind(".")
    suffix = path[dot:] if dot >= 0 else ""
    if suffix in _IMAGE_EXTENSIONS:
        return "image"
    if suffix in _AUDIO_EXTENSIONS:
        return "audio"
    if suffix in _VIDEO_EXTENSIONS:
        return "video"
    if suffix in _FONT_EXTENSIONS:
        return "font"
    if suffix == ".css":
        return "stylesheet"
    if suffix in {".js", ".mjs"}:
        return "script"
    if suffix in _ATTACHMENT_EXTENSIONS:
        return "attachment"
    return None


def _asset_semantic_text(node: Node) -> str | None:
    parts: list[str] = []
    if node.tag in {"a", "area"}:
        visible = _structural_page_text(node)
        if visible:
            parts.append(visible)
    for attribute in ("alt", "aria-label", "title", "label"):
        value = node.attributes.get(attribute)
        if value:
            parts.append(value)

    current = node.parent
    while current is not None and current.tag not in {"figure", "body", "html", "-undef"}:
        current = current.parent
    if current is not None and current.tag == "figure":
        caption = current.css_first("figcaption")
        caption_text = _structural_page_text(caption)
        if caption_text:
            parts.append(caption_text)
    return _bounded_text(" ".join(parts), MAX_ASSET_TEXT_LENGTH)


def _attribute_words(value: str | None) -> frozenset[str]:
    return frozenset((value or "").casefold().split())


__all__ = [
    "AssetKind",
    "ExtractedAsset",
    "ExtractedLink",
    "ExtractedReferences",
    "MAX_ANCHOR_TEXT_LENGTH",
    "MAX_ASSET_TEXT_LENGTH",
    "MAX_CONTAINER_TEXT_LENGTH",
    "MAX_CONTEXT_SIDE_LENGTH",
    "MAX_SURROUNDING_TEXT_LENGTH",
    "extract_document_references",
]
