from __future__ import annotations

from typing import Literal
from urllib.parse import urlparse

RequestKind = Literal["document", "other"]

DOCUMENT_REQUEST_COST = 10
OTHER_REQUEST_COST = 1

_KNOWN_OTHER_EXTENSIONS = frozenset(
    {
        ".css",
        ".js",
        ".cjs",
        ".mjs",
        ".map",
        ".wasm",
        ".json",
        ".jsonl",
        ".ndjson",
        ".xml",
        ".rss",
        ".atom",
        ".txt",
        ".csv",
        ".tsv",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".avif",
        ".svg",
        ".ico",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".pdf",
        ".mp4",
        ".webm",
        ".mp3",
        ".zip",
        ".gz",
        ".bz2",
        ".xz",
        ".7z",
        ".rar",
        ".tar",
        ".tgz",
        ".docx",
        ".xlsx",
        ".pptx",
    }
)


def classify_request_kind(url: str) -> RequestKind:
    """Classify before sending; response content never retroactively changes cost."""

    path = urlparse(str(url)).path
    filename = path.rsplit("/", 1)[-1].lower()
    extension = f".{filename.rsplit('.', 1)[-1]}" if "." in filename else ""
    # Be deliberately conservative: only extensions that unambiguously denote
    # a non-document are cheap. No extension and unknown extensions remain
    # document intent because response content is unavailable before sending.
    return "other" if extension in _KNOWN_OTHER_EXTENSIONS else "document"


def request_cost_for_url(url: str) -> int:
    return (
        DOCUMENT_REQUEST_COST
        if classify_request_kind(url) == "document"
        else OTHER_REQUEST_COST
    )


__all__ = [
    "DOCUMENT_REQUEST_COST",
    "OTHER_REQUEST_COST",
    "RequestKind",
    "classify_request_kind",
    "request_cost_for_url",
]
