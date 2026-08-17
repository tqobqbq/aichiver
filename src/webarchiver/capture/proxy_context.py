"""Ambient capture proxy state shared with the low-level transports."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_capture_proxy_url: ContextVar[str | None] = ContextVar("capture_proxy_url", default=None)


def current_capture_proxy() -> str | None:
    return _capture_proxy_url.get()


@contextmanager
def use_capture_proxy(proxy_url: str | None) -> Iterator[None]:
    token = _capture_proxy_url.set(proxy_url or None)
    try:
        yield
    finally:
        _capture_proxy_url.reset(token)
