from __future__ import annotations

from collections.abc import Iterable

from webarchiver.script_runtime.binding import current_runtime
from webarchiver.script_runtime.contracts import SubmitUrlResult, UrlState
from webarchiver.script_runtime.gateway import RoutedUrlGateway


def submit_url(url: str, **kwargs: object) -> SubmitUrlResult:
    return _urls().submit(url, **kwargs)


def submit_urls(urls: Iterable[str], **kwargs: object) -> list[SubmitUrlResult]:
    return _urls().submit_many(urls, **kwargs)


def lookup_url(url: str) -> UrlState | None:
    return _urls().lookup(url)


def flush_database_writes() -> dict[tuple[str, str, str], int]:
    return _urls().flush()


def capture_routed_url(url: str, **kwargs: object) -> dict:
    return _urls().dispatch_capture(url, **kwargs)


def render_routed_url(url: str, **kwargs: object):
    return _urls().dispatch_render(url, **kwargs)


def database_pool_status() -> dict[str, object]:
    return current_runtime().url_pool.status()


def _urls() -> RoutedUrlGateway:
    return RoutedUrlGateway(current_runtime())


__all__ = [
    "capture_routed_url",
    "database_pool_status",
    "flush_database_writes",
    "lookup_url",
    "render_routed_url",
    "submit_url",
    "submit_urls",
]
