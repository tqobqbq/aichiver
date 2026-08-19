"""Ambient capture proxy route shared with low-level transports."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_capture_proxy_url: ContextVar[str | None] = ContextVar(
    "capture_proxy_url",
    default=None,
)
_capture_proxy_endpoint_id: ContextVar[int | None] = ContextVar(
    "capture_proxy_endpoint_id",
    default=None,
)


def current_capture_proxy() -> str | None:
    return _capture_proxy_url.get()


def current_capture_proxy_endpoint_id() -> int | None:
    return _capture_proxy_endpoint_id.get()


@contextmanager
def use_capture_proxy(
    proxy_url: str | None,
    *,
    proxy_endpoint_id: int | None = None,
) -> Iterator[None]:
    normalized_url = str(proxy_url or "").strip() or None
    if proxy_endpoint_id is not None and (
        isinstance(proxy_endpoint_id, bool)
        or not isinstance(proxy_endpoint_id, int)
        or not -32_768 <= proxy_endpoint_id <= 32_767
    ):
        raise ValueError("proxy_endpoint_id must fit PostgreSQL SMALLINT")
    if proxy_endpoint_id is not None and normalized_url is None:
        raise ValueError("proxy_endpoint_id requires a proxy URL")

    url_token = _capture_proxy_url.set(normalized_url)
    endpoint_token = _capture_proxy_endpoint_id.set(proxy_endpoint_id)
    try:
        yield
    finally:
        _capture_proxy_endpoint_id.reset(endpoint_token)
        _capture_proxy_url.reset(url_token)


__all__ = [
    "current_capture_proxy",
    "current_capture_proxy_endpoint_id",
    "use_capture_proxy",
]
