from __future__ import annotations

from dataclasses import dataclass, field

from webarchiver.parsing.links import ExtractedLink


def is_html_content_type(content_type: str | None) -> bool:
    """True when the response media type explicitly says HTML.

    This is the routing predicate for captured responses (parse/extract/train
    vs. bytes-only storage). A missing content type is NOT HTML here — callers
    that want a lenient fallback must decide that themselves.
    """
    media_type = (content_type or "").split(";", 1)[0].strip().casefold()
    return media_type in {"text/html", "application/xhtml+xml"}


def validate_http_status(value: object) -> int | None:
    """Return a persistable HTTP response status, or ``None``."""

    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 100 <= value <= 599:
        raise ValueError("HTTP status must be an integer in 100..599 or None")
    return value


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

    def __post_init__(self) -> None:
        self.status_code = validate_http_status(self.status_code)
