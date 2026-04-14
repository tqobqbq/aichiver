from __future__ import annotations

import httpx

from webarchiver.capture.base import CaptureResult
from webarchiver.settings import get_settings


def fetch_url(url: str) -> CaptureResult:
    settings = get_settings()
    with httpx.Client(timeout=settings.default_request_timeout_seconds, follow_redirects=True) as client:
        response = client.get(url)
    content_type = response.headers.get("content-type")
    text = response.text if "text" in (content_type or "") or "html" in (content_type or "") else None
    return CaptureResult(
        request_url=url,
        final_url=str(response.url),
        status_code=response.status_code,
        content_type=content_type,
        html=text,
        raw_bytes=response.content,
        text_content=text,
        metadata={"headers": dict(response.headers)},
    )
