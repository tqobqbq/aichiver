"""Ambient capture-session state shared with the low-level transports.

The orchestrator binds the active proxy, cookie jar, and browser storage_state
for the duration of one tier attempt; ``fetch_url`` and ``capture_with_playwright``
read them here. This keeps the transports' call sites unchanged
(``fetch_url(url)``) while still threading per-apex session state through them.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

import httpx

_capture_proxy_url: ContextVar[str | None] = ContextVar("capture_proxy_url", default=None)
_capture_cookies: ContextVar[httpx.Cookies | None] = ContextVar("capture_cookies", default=None)
_capture_storage_state: ContextVar[dict | None] = ContextVar("capture_storage_state", default=None)


def current_capture_proxy() -> str | None:
    return _capture_proxy_url.get()


def current_capture_cookies() -> httpx.Cookies | None:
    return _capture_cookies.get()


def current_capture_storage_state() -> dict | None:
    return _capture_storage_state.get()


@contextmanager
def use_capture_proxy(proxy_url: str | None) -> Iterator[None]:
    token = _capture_proxy_url.set(proxy_url or None)
    try:
        yield
    finally:
        _capture_proxy_url.reset(token)


@contextmanager
def use_capture_session(
    *,
    proxy_url: str | None = None,
    cookies: httpx.Cookies | None = None,
    storage_state: dict | None = None,
) -> Iterator[None]:
    """Bind proxy + cookie jar + storage_state for one capture attempt."""

    tokens = (
        _capture_proxy_url.set(proxy_url or None),
        _capture_cookies.set(cookies),
        _capture_storage_state.set(storage_state),
    )
    try:
        yield
    finally:
        _capture_storage_state.reset(tokens[2])
        _capture_cookies.reset(tokens[1])
        _capture_proxy_url.reset(tokens[0])
