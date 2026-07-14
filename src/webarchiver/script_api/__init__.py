from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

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


def capture_routed_url(url: str, **kwargs: object) -> object:
    """Dispatch a capture through router.py; returns the routed script's
    free-form return value (the platform reads outcomes from the runtime's
    RecordedCapture channel, not from this value)."""
    return _urls().dispatch_capture(url, **kwargs)


def render_routed_url(url: str, **kwargs: object):
    return _urls().dispatch_render(url, **kwargs)


def database_pool_status() -> dict[str, object]:
    return current_runtime().url_pool.status()


def table_ensure(name: str, columns: Mapping[str, str] | Sequence[tuple[str, str]]) -> dict[str, object]:
    return _ctx().ensure_custom_table(name, columns)


def table_insert(name: str, rows: Sequence[Mapping[str, Any]]) -> dict[str, object]:
    return _ctx().write_custom_rows(name, rows)


def table_select(
    name: str,
    *,
    where: Mapping[str, Any] | None = None,
    order_by: str | None = None,
    descending: bool = False,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    return _ctx().select_custom_rows(
        name, where=where, order_by=order_by, descending=descending, limit=limit
    )


def table_update(name: str, *, values: Mapping[str, Any], where: Mapping[str, Any]) -> dict[str, object]:
    return _ctx().update_custom_rows(name, values=values, where=where)


def table_delete(name: str, *, where: Mapping[str, Any]) -> dict[str, object]:
    return _ctx().delete_custom_rows(name, where=where)


def _urls() -> RoutedUrlGateway:
    return RoutedUrlGateway(current_runtime())


def _ctx():
    from webarchiver.script_runtime.context import ScriptContext

    runtime = current_runtime()
    return ScriptContext(db=runtime.db, script_id=runtime.script_id)


__all__ = [
    "capture_routed_url",
    "database_pool_status",
    "flush_database_writes",
    "lookup_url",
    "render_routed_url",
    "submit_url",
    "submit_urls",
    "table_delete",
    "table_ensure",
    "table_insert",
    "table_select",
    "table_update",
]
