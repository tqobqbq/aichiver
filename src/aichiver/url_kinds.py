"""Native response content facts: MIME sniffing and URL kinds."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urlsplit

from aichiver import _chromium_types
from aichiver.db.enums import UrlKind
from aichiver.http_content_type import HTML_MEDIA_TYPES, JAVASCRIPT_MEDIA_TYPES, mime_essence

MAX_SNIFF_BYTES = _chromium_types.MAX_SNIFF_BYTES
_RESOURCE_MIMES = JAVASCRIPT_MEDIA_TYPES | {
    "text/css", "text/vtt", "application/wasm",
    "application/font-woff", "application/font-sfnt", "application/vnd.ms-fontobject",
    "application/x-font-ttf", "application/x-font-opentype",
}


def kind_from_mime(mime: str | None) -> UrlKind | None:
    mime = mime_essence(mime)
    if not mime:
        return None
    if mime in HTML_MEDIA_TYPES:
        return UrlKind.PAGE
    if mime.startswith(("image/", "audio/", "video/", "font/")) or mime in _RESOURCE_MIMES:
        return UrlKind.RESOURCE
    return UrlKind.ATTACHMENT


def is_page_response(url_kind: UrlKind | str | None, content_type: str | None) -> bool:
    """Prefer the classified response kind, falling back to explicit HTML MIME."""
    return (url_kind or kind_from_mime(content_type)) == UrlKind.PAGE


@lru_cache(maxsize=256)
def extension_mime(extension: str) -> str | None:
    return _chromium_types.extension_mime(extension.lower())


def url_mime_hint(url: str) -> str | None:
    filename = urlsplit(url).path.rsplit("/", 1)[-1]
    return extension_mime(filename.rsplit(".", 1)[-1]) if "." in filename else None


@dataclass(frozen=True, slots=True)
class ResponseType:
    kind: UrlKind
    mime: str
    complete: bool


def classify_response(
    url: str, content_type: str | None, disposition: str = "", nosniff: str = "",
    prefix: bytes = b"", *, eof: bool = False,
) -> ResponseType:
    """Classify a decoded prefix; neither URL suffix nor full-body reads are required."""
    mime = mime_essence(content_type)
    if _chromium_types.is_attachment(disposition):
        return ResponseType(UrlKind.ATTACHMENT, mime or "application/octet-stream", True)
    parts = urlsplit(url)
    effective, enough = _chromium_types.sniff(
        parts.scheme.lower(), parts.path, mime, nosniff.strip(), prefix[:MAX_SNIFF_BYTES],
    )
    effective = effective or "application/octet-stream"
    return ResponseType(kind_from_mime(effective), effective, enough or eof)
