"""Request value passed through the capture escalation ladder."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

from webarchiver.capture.request_cost import (
    RequestKind,
    classify_request_kind,
    normalize_request_kind,
    validate_request_cost,
)
from webarchiver.http_content_type import normalize_request_content_type_header

HttpMethod = Literal["get", "post"]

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


@dataclass(frozen=True, slots=True)
class CaptureRequest:
    """One normalized GET or fire-once POST capture request.

    The ladder owns network routing and may replay only GET requests. The body,
    content type, and transport options remain attached to a POST while it
    moves between the HTTP and browser tiers.
    """

    url: str
    method: HttpMethod = "get"
    request_body: bytes = b""
    request_content_type: str | None = None
    request_kind: RequestKind | None = None
    request_cost: int | None = None
    extra: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.url, str) or not self.url.strip():
            raise ValueError("url must be a non-empty string")
        object.__setattr__(self, "url", self.url.strip())

        if self.method not in {"get", "post"}:
            raise ValueError("method must be 'get' or 'post'")
        method = self.method

        if not isinstance(self.request_body, bytes):
            raise TypeError("request_body must be bytes")
        if not isinstance(self.extra, Mapping):
            raise TypeError("extra must be a mapping")
        extra = dict(self.extra)
        if _PLATFORM_MANAGED_OPTIONS.intersection(extra):
            raise ValueError("network routing options are platform-managed")
        object.__setattr__(self, "extra", extra)

        headers = extra.get("headers")
        if method == "get":
            if self.request_body:
                raise ValueError("GET request cannot include a request body")
            if self.request_content_type not in (None, "") or _has_content_type_header(
                headers
            ):
                raise ValueError("GET request cannot include a content type")
            object.__setattr__(self, "request_content_type", None)
        else:
            object.__setattr__(
                self,
                "request_content_type",
                _post_content_type(self.request_content_type, headers),
            )

        kind = (
            classify_request_kind(self.url)
            if self.request_kind is None
            else normalize_request_kind(self.request_kind)
        )
        object.__setattr__(self, "request_kind", kind)
        if self.request_cost is not None:
            object.__setattr__(
                self,
                "request_cost",
                validate_request_cost(self.request_cost),
            )


def _content_type_headers(headers: object) -> list[str]:
    if not isinstance(headers, Mapping):
        return []
    return [
        str(value)
        for name, value in headers.items()
        if str(name).casefold() == "content-type"
    ]


def _has_content_type_header(headers: object) -> bool:
    return bool(_content_type_headers(headers))


def _post_content_type(explicit_value: object, headers: object) -> str | None:
    explicit = normalize_request_content_type_header(explicit_value)
    if explicit_value not in (None, "") and explicit is None:
        raise ValueError("invalid POST content type")

    header_values = _content_type_headers(headers)
    normalized_headers = [
        normalize_request_content_type_header(value) for value in header_values
    ]
    if any(value is None for value in normalized_headers):
        raise ValueError("invalid POST Content-Type header")
    distinct_headers = {value for value in normalized_headers if value is not None}
    if len(distinct_headers) > 1:
        raise ValueError("conflicting POST Content-Type headers")
    header_content_type = next(iter(distinct_headers), None)
    if explicit is not None and header_content_type not in (None, explicit):
        raise ValueError("request content type conflicts with Content-Type header")
    return header_content_type or explicit


__all__ = ["CaptureRequest", "HttpMethod"]
