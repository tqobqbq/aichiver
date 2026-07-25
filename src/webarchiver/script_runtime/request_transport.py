from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from webarchiver.capture.base import CaptureResult

_PLATFORM_MANAGED_OPTIONS = frozenset(
    {
        "event_hooks",
        "ignore_capture_proxy",
        "mounts",
        "proxies",
        "proxy",
        "transport",
        "trust_env",
        "url_validator",
    }
)


class HttpRequestSpec(Protocol):
    method: str
    url: str
    request_body: bytes
    request_content_type: str | None
    extra: Mapping[str, object]


def reject_platform_transport_overrides(extra: Mapping[str, object]) -> None:
    if _PLATFORM_MANAGED_OPTIONS.intersection(extra):
        raise ValueError("network routing options are platform-managed")


def execute_http_request(request_spec: HttpRequestSpec) -> CaptureResult:
    """Execute one normalized request through the guarded platform HTTP client."""

    from webarchiver.capture.network_policy import require_public_http_url
    from webarchiver.capture.requests_capture import request_url

    reject_platform_transport_overrides(request_spec.extra)
    require_public_http_url(request_spec.url)
    result = request_url(
        request_spec.url,
        method=request_spec.method,
        request_body=(
            request_spec.request_body if request_spec.method == "post" else None
        ),
        request_content_type=request_spec.request_content_type,
        url_validator=require_public_http_url,
        **request_spec.extra,
    )
    require_public_http_url(result.final_url or request_spec.url)
    return result


def execute_browser_get(url: str) -> CaptureResult:
    """Execute one policy-guarded browser GET for orchestrator escalation."""

    from webarchiver.capture.network_policy import require_public_http_url
    from webarchiver.capture.playwright_capture import capture_with_playwright

    require_public_http_url(url)
    result = capture_with_playwright(
        url,
        url_validator=require_public_http_url,
    )
    require_public_http_url(result.final_url or url)
    return result
