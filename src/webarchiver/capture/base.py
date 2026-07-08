from __future__ import annotations

from dataclasses import dataclass, field

from webarchiver.parsing.links import ExtractedLink


def is_html_content_type(content_type: str | None) -> bool:
    """True when the response media type explicitly says HTML.

    This is the routing predicate for captured responses (parse/extract/train
    vs. bytes-only storage). A missing content type is NOT HTML here — callers
    that want a lenient fallback must decide that themselves.
    """
    return "html" in (content_type or "").lower()


@dataclass(slots=True)
class CaptureResult:
    request_url: str
    final_url: str | None = None
    status_code: int | None = None
    content_type: str | None = None
    html: str | None = None
    raw_bytes: bytes | None = None
    dom: str | None = None
    title: str | None = None
    metadata: dict = field(default_factory=dict)
    links: list[ExtractedLink] = field(default_factory=list)
    text_content: str | None = None
    screenshot_path: str | None = None
    artifacts: list[dict] = field(default_factory=list)
