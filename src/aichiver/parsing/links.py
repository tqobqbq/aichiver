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


@dataclass(slots=True)
class ExtractedLink:
    source_url: str
    target_url: str
    raw_href: str
    anchor_text: str | None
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


MAX_ANCHOR_TEXT_LENGTH = 256
MAX_ASSET_TEXT_LENGTH = 256
NON_PAGE_TEXT_TAGS = frozenset({"head", "script", "style", "noscript", "template"})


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


def _structural_page_text(current: Node | None) -> str:
    return " ".join(_page_text_parts(current))


def _page_text_parts(current: Node | None) -> Iterator[str]:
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

        child = subtree.child
        while child is not None:
            yield from _collect(child)
            child = child.next

    yield from _collect(current)


def extract_document_references(
    base_url: str,
    document: HTMLParser,
    *,
    evidence: bool = True,
) -> ExtractedReferences:
    """Split bounded static HTTP(S) references into HTML and asset lanes.

    This is deliberately semantic rather than content-type clairvoyance:
    anchors and navigation relations are HTML unless they explicitly download
    or name a well-known asset suffix. Embedded/replay references are assets.
    Every emitted attribute candidate belongs to exactly one lane.
    evidence=False skips anchor and semantic text for URL-only discovery.
    Presentation dependencies never carry text.
    """
    references: list[ExtractedLink | ExtractedAsset] = []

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
                    evidence=evidence,
                )
            )

    return ExtractedReferences(tuple(references))


def _extracted_html_link(
    base_url: str,
    node: Node,
    raw_href: str,
    target: str,
    *,
    evidence: bool,
) -> ExtractedLink:
    return ExtractedLink(
        source_url=base_url,
        target_url=target,
        raw_href=raw_href,
        anchor_text=_bounded_text(_structural_page_text(node), MAX_ANCHOR_TEXT_LENGTH) if evidence else None,
        element_tag=str(node.tag or "a").lower(),
    )


def _extracted_asset(
    base_url: str,
    node: Node,
    raw_reference: str,
    target: str,
    attribute: str,
    kind: AssetKind,
    *,
    evidence: bool,
) -> ExtractedAsset:
    dependency = kind not in {"attachment", "embed"} and str(node.tag).lower() not in {"a", "area"}
    return ExtractedAsset(
        source_url=base_url,
        target_url=target,
        raw_reference=raw_reference,
        kind=kind,
        element_tag=str(node.tag or "").lower(),
        attribute=attribute,
        semantic_text=_asset_semantic_text(node) if evidence and not dependency else None,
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
    "extract_document_references",
    "srcset_url_spans",
]
