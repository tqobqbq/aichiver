from __future__ import annotations

import re
from dataclasses import dataclass
from collections.abc import Iterator
from typing import Literal
from urllib.parse import urljoin, urlsplit

from selectolax.parser import HTMLParser, Node

from aichiver.url_kinds import kind_from_mime, url_mime_hint
from aichiver.http_content_type import HTML_MEDIA_TYPES, JAVASCRIPT_MEDIA_TYPES, mime_essence
from aichiver.db.enums import UrlKind
from aichiver.parsing.primitives.link_context import (
    LinkDomContext,
    MAX_DOM_PATH_LENGTH,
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
    dom: LinkDomContext | None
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
    dom: LinkDomContext | None
    presentation_dependency: bool = False


@dataclass(frozen=True, slots=True)
class ExtractedReferences:
    """Static references in DOM encounter order, including repeated targets."""

    ordered: tuple[ExtractedLink | ExtractedAsset, ...]

    @property
    def html_links(self) -> tuple[ExtractedLink, ...]:
        return tuple(item for item in self.ordered if isinstance(item, ExtractedLink))

    @property
    def assets(self) -> tuple[ExtractedAsset, ...]:
        return tuple(item for item in self.ordered if isinstance(item, ExtractedAsset))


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
    return " ".join(_page_text_parts(current))


def _page_text_parts(current: Node | None, *, reverse: bool = False) -> Iterator[str]:
    ancestor = current
    while ancestor is not None:
        if ancestor.tag in NON_PAGE_TEXT_TAGS:
            return
        ancestor = ancestor.parent

    def _collect(subtree: Node | None) -> Iterator[str]:
        if subtree is None or subtree.tag in NON_PAGE_TEXT_TAGS:
            return
        if subtree.tag == "-text":
            text = _normalized_or_none(subtree.text())
            if text:
                yield text
            return

        child = subtree.last_child if reverse else subtree.child
        while child is not None:
            yield from _collect(child)
            child = child.prev if reverse else child.next

    yield from _collect(current)


def _context_text(
    node: Node, ancestor: Node, direction: str, limit: int, *, from_start: bool = False,
) -> str:
    """Collect only the context window consumed by the bounded evidence fields."""
    levels: list[tuple[Node | None, bool]] = []
    current = node
    while current.parent is not None and current.mem_id != ancestor.mem_id:
        levels.append((
            current.prev if direction == "prev" else current.next,
            ancestor.tag == "body" and current.parent.mem_id == ancestor.mem_id,
        ))
        current = current.parent

    reverse = direction == "prev" and not from_start
    parts: list[str] = []
    remaining = limit
    for first, boundary in reversed(levels) if from_start else levels:
        siblings = _context_siblings(first, direction, boundary=boundary)
        if from_start:
            siblings = reversed(tuple(siblings))
        for sibling in siblings:
            for text in _page_text_parts(sibling, reverse=reverse):
                remaining -= bool(parts)
                if remaining <= 0:
                    return " ".join(reversed(parts) if reverse else parts)
                parts.append(text[-remaining:] if reverse else text[:remaining])
                remaining -= len(text)
                if remaining <= 0:
                    return " ".join(reversed(parts) if reverse else parts)
    return " ".join(reversed(parts) if reverse else parts)


def _context_siblings(node: Node | None, direction: str, *, boundary: bool) -> Iterator[Node]:
    while node is not None:
        if boundary and _is_body_level_context_boundary(node):
            return
        yield node
        node = node.prev if direction == "prev" else node.next


def _context_parts(node: Node, ancestor: Node, *, leading_before: bool = False) -> tuple[str, str]:
    return (
        _context_text(node, ancestor, "prev", MAX_SURROUNDING_TEXT_LENGTH, from_start=leading_before),
        _context_text(node, ancestor, "next", MAX_SURROUNDING_TEXT_LENGTH),
    )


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
    before_text, after_text = _context_parts(node, ancestor, leading_before=not anchor_text)
    return _bounded_surrounding_text(before_text, anchor_text, after_text)


def _context_evidence(
    node: Node,
    anchor_text: str | None,
) -> tuple[str | None, str | None, str | None, str | None]:
    ancestor = _meaningful_ancestor(node)
    if ancestor is None:
        return None, None, None, None
    before_text, after_text = _context_parts(node, ancestor, leading_before=not anchor_text)
    left_text = before_text if anchor_text else _context_text(node, ancestor, "prev", MAX_CONTEXT_SIDE_LENGTH)
    left = _bounded_text(left_text[-MAX_CONTEXT_SIDE_LENGTH:], MAX_CONTEXT_SIDE_LENGTH)
    right = _bounded_text(after_text, MAX_CONTEXT_SIDE_LENGTH)
    surrounding = _bounded_surrounding_text(before_text, anchor_text, after_text)

    container = _layout_container(node)
    if container.mem_id == ancestor.mem_id:
        container_text = surrounding
    else:
        container_before, container_after = _context_parts(node, container, leading_before=not anchor_text)
        container_text = _bounded_surrounding_text(container_before, anchor_text, container_after)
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
    while current is not None and current.tag not in {"html", "-undef"} and len(tags) < MAX_DOM_PATH_LENGTH:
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
    return LinkDomContext(
        region=_dom_region(node),
        tag_path=_tag_path(node),
        container_tag=bounded_dom_tag(container.tag),
        link_position=link_position(index, metrics.link_count),
        link_count_bucket=link_count_bucket(metrics.link_count),
        container_text_length_bucket=text_length_bucket(metrics.text_length),
    )


def extract_document_references(
    base_url: str,
    document: HTMLParser,
    *,
    evidence: bool | Literal["text"] = True,
) -> ExtractedReferences:
    """Split bounded static HTTP(S) references into HTML and asset lanes.

    This is deliberately semantic rather than content-type clairvoyance:
    anchors and navigation relations are HTML unless they explicitly download
    or name a well-known asset suffix. Embedded/replay references are assets.
    Every emitted attribute candidate belongs to exactly one lane.
    Use evidence="text" for admission text alone or False for URL-only discovery.
    Presentation dependencies never carry text or DOM evidence.
    """
    references: list[ExtractedLink | ExtractedAsset] = []
    metrics_cache: dict[tuple[int, str], _ContainerMetrics] = {}

    for node in document.root.traverse():
        tag = str(node.tag or "").lower()
        if tag in {"a", "area", "iframe"}:
            raw = node.attributes.get("src" if tag == "iframe" else "href")
            target = _http_target(base_url, raw)
            if target is None or raw is None:
                continue
            raw = raw.strip()
            asset_kind = _anchor_asset_kind(node, target)
            if asset_kind is None:
                references.append(
                    _extracted_html_link(
                        base_url,
                        node,
                        raw,
                        target,
                        metrics_cache,
                        selector=_NAVIGATION_SELECTOR,
                        evidence=evidence,
                    )
                )
            else:
                references.append(
                    _extracted_asset(
                        base_url,
                        node,
                        raw,
                        target,
                        "src" if tag == "iframe" else "href",
                        asset_kind,
                        metrics_cache,
                        evidence=evidence,
                    )
                )
            continue

        if tag == "link":
            relations = _attribute_words(node.attributes.get("rel"))
            if relations & {"dns-prefetch", "preconnect"}:
                continue
            if not relations & {"canonical", "next", "prev", "alternate", "stylesheet", "icon", "preload", "modulepreload"}:
                continue
            raw = node.attributes.get("href")
            target = _http_target(base_url, raw)
            if target is None or raw is None:
                continue
            raw = raw.strip()
            if _link_element_is_html_navigation(node):
                references.append(
                    _extracted_html_link(
                        base_url,
                        node,
                        raw,
                        target,
                        metrics_cache,
                        selector=_NAVIGATION_SELECTOR,
                        evidence=evidence,
                    )
                )
            else:
                references.append(
                    _extracted_asset(
                        base_url,
                        node,
                        raw,
                        target,
                        "href",
                        _asset_kind(node, target),
                        metrics_cache,
                        evidence=evidence,
                    )
                )
            continue

        for attribute, raw in _asset_attributes(node):
            target = _http_target(base_url, raw)
            if target is None:
                continue
            references.append(
                _extracted_asset(
                    base_url,
                    node,
                    raw,
                    target,
                    attribute,
                    _asset_kind(node, target, attribute=attribute),
                    metrics_cache,
                    evidence=evidence,
                )
            )

    return ExtractedReferences(tuple(references))


def _extracted_html_link(
    base_url: str,
    node: Node,
    raw_href: str,
    target: str,
    metrics_cache: dict[tuple[int, str], _ContainerMetrics],
    *,
    selector: str,
    evidence: bool | Literal["text"],
) -> ExtractedLink:
    anchor_text = left = right = surrounding = container_text = dom = None
    if evidence:
        anchor_text = _bounded_text(_structural_page_text(node), MAX_ANCHOR_TEXT_LENGTH)
    if evidence is True:
        left, right, surrounding, container_text = _context_evidence(node, anchor_text)
        dom = _link_dom_context(node, metrics_cache, selector=selector)
    return ExtractedLink(
        source_url=base_url,
        target_url=target,
        raw_href=raw_href,
        anchor_text=anchor_text,
        surrounding_text=surrounding,
        dom=dom,
        left_context=left,
        right_context=right,
        container_text=container_text,
        element_tag=str(node.tag or "a").lower(),
    )


def _extracted_asset(
    base_url: str,
    node: Node,
    raw_reference: str,
    target: str,
    attribute: str,
    kind: AssetKind,
    metrics_cache: dict[tuple[int, str], _ContainerMetrics],
    *,
    evidence: bool | Literal["text"],
) -> ExtractedAsset:
    dependency = kind not in {"attachment", "embed"} and str(node.tag).lower() not in {"a", "area"}
    if dependency:
        evidence = False
    semantic_text = _asset_semantic_text(node) if evidence else None
    return ExtractedAsset(
        source_url=base_url,
        target_url=target,
        raw_reference=raw_reference,
        kind=kind,
        element_tag=str(node.tag or "").lower(),
        attribute=attribute,
        semantic_text=semantic_text,
        surrounding_text=_surrounding_text(node, semantic_text) if evidence is True else None,
        dom=(
            _link_dom_context(node, metrics_cache, selector=_ASSET_SELECTOR)
            if evidence is True else None
        ),
        presentation_dependency=dependency,
    )


def _http_target(base_url: str, raw: str | None) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        target = urljoin(base_url, raw.strip())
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
        return "attachment"
    return _kind_from_mime(attributes.get("type")) or _kind_from_url(target)


def _link_element_is_html_navigation(node: Node) -> bool:
    relations = _attribute_words(node.attributes.get("rel"))
    media_type = mime_essence(node.attributes.get("type"))
    if relations & {"canonical", "next", "prev"}:
        return True
    return "alternate" in relations and (not media_type or media_type in HTML_MEDIA_TYPES)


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
            values.extend((name, raw[start:end]) for start, end in srcset_url_spans(raw))
        else:
            values.append((name, raw.strip()))
    return tuple(values)


def srcset_url_spans(value: str) -> Iterator[tuple[int, int]]:
    """Yield srcset URL ranges without changing whitespace or descriptors.

    HTML separates a URL from its descriptors with ASCII whitespace. Only
    trailing URL commas or commas outside descriptor parentheses end a
    candidate, so commas inside a URL remain part of its range.
    """
    whitespace = " \t\n\f\r"
    position = 0
    size = len(value)
    while position < size:
        while position < size and value[position] in whitespace + ",":
            position += 1
        start = position
        while position < size and value[position] not in whitespace:
            position += 1
        if start == position:
            break
        end = position
        while value[end - 1] == ",":
            end -= 1
        yield start, end
        if end < position:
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
    return _kind_from_mime(url_mime_hint(target))


def _kind_from_mime(value: str | None) -> AssetKind | None:
    mime = mime_essence(value)
    kind = kind_from_mime(mime)
    if kind is None or kind == UrlKind.PAGE:
        return None
    if kind == UrlKind.ATTACHMENT:
        return "attachment"
    if mime.startswith("image/"):
        return "image"
    if mime.startswith("audio/"):
        return "audio"
    if mime.startswith("video/"):
        return "video"
    if mime.startswith("font/") or "font" in mime or mime == "application/vnd.ms-fontobject":
        return "font"
    if mime == "text/css":
        return "stylesheet"
    if mime in JAVASCRIPT_MEDIA_TYPES:
        return "script"
    if mime == "text/vtt":
        return "track"
    return "embed"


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
    "srcset_url_spans",
]
