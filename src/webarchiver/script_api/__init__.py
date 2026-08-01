from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from webarchiver.capture.budget import BudgetExhausted
from webarchiver.script_runtime.binding import current_runtime
from webarchiver.script_runtime.contracts import (
    FetchResponse,
    RateLimitDecision,
    SubmitUrlResult,
    UrlState,
)
from webarchiver.script_runtime.gateway import (
    NetworkGateway,
    RoutedUrlGateway,
    _JSON_UNSET,
)


def network_gateway() -> NetworkGateway:
    """Return the optional platform network gateway for the current script."""

    return NetworkGateway(current_runtime())


def plan_progress(kind: str = "explicit") -> None:
    """Report progress to the plan supervisor, when one is present."""

    from webarchiver.script_runtime.plan_progress import report_plan_progress

    report_plan_progress(kind)


def fetch_http(
    url: str,
    *,
    method: str = "GET",
    headers: Mapping[str, object] | None = None,
    body: bytes | bytearray | memoryview | str | None = None,
    json: Any = _JSON_UNSET,
    content_type: str | None = None,
    params: object | None = None,
    timeout: float | None = None,
    rate_limit_windows: Sequence[tuple[float, int]] | None = None,
) -> FetchResponse:
    """Fetch with the gateway's plain HTTP transport."""

    return network_gateway().fetch_http(
        url,
        method=method,
        headers=headers,
        body=body,
        json=json,
        content_type=content_type,
        params=params,
        timeout=timeout,
        rate_limit_windows=rate_limit_windows,
    )


def fetch_playwright(
    url: str,
    *,
    storage_state: dict | None = None,
    user_agent: str | None = None,
    rate_limit_windows: Sequence[tuple[float, int]] | None = None,
) -> FetchResponse:
    """Fetch with the gateway's explicit Playwright transport."""

    return network_gateway().fetch_playwright(
        url,
        storage_state=storage_state,
        user_agent=user_agent,
        rate_limit_windows=rate_limit_windows,
    )


def reserve_rate_limit(
    url: str,
    *,
    windows: Sequence[tuple[float, int]] | None = None,
    cost: int | None = None,
) -> RateLimitDecision:
    """Atomically reserve request-cost units for ``url``.

    Platform fetch helpers reserve automatically. Use this function before a
    direct third-party network client; scripts may inspect ``allowed`` and
    ``retry_after_seconds`` and decide whether to wait, yield a plan slice, or
    skip the request. With no explicit ``cost``, document/unknown URL intent
    costs 10 and a known non-document costs 1; pass a positive integer to
    override that pre-send classification.
    """

    return network_gateway().reserve_rate_limit(url, windows=windows, cost=cost)


def require_rate_limit(
    decision: RateLimitDecision,
    *,
    sent_count: int = 0,
) -> RateLimitDecision:
    """Return an allowed reservation or defer the current plan slice.

    A denied reservation is operational backpressure, not an empty result.  By
    raising the platform sentinel, ``PlanRunner`` commits cursor/data progress
    already made in this slice and schedules the next run after the reported
    retry interval without counting a package failure.
    """

    if not isinstance(decision, RateLimitDecision):
        raise TypeError("decision must be a RateLimitDecision")
    if decision.allowed:
        return decision
    from webarchiver.capture.politeness import RateLimitDeferred

    raise RateLimitDeferred(decision, sent_count)


def store_artifact(data: bytes | bytearray | memoryview, content_type: str | None = None) -> int:
    """Store bytes in shared artifact storage and return the artifact id."""

    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("artifact data must be bytes-like")
    ctx = _ctx()
    artifact = ctx.store_artifact(bytes(data), content_type)
    ctx.db.flush()
    artifact_id = getattr(artifact, "id", None)
    if not isinstance(artifact_id, int):
        raise RuntimeError("stored artifact did not receive an id")
    return artifact_id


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
    """Ensure a custom state table using safe logical column types.

    Accepted names are ``text``, ``int``/``integer``, ``float``/``double``,
    ``bool``/``boolean``, ``json``/``jsonb``, and
    ``timestamp``/``timestamptz``; matching is case-insensitive.
    """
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
    "BudgetExhausted",
    "FetchResponse",
    "RateLimitDecision",
    "capture_routed_url",
    "database_pool_status",
    "fetch_http",
    "fetch_playwright",
    "flush_database_writes",
    "lookup_url",
    "network_gateway",
    "plan_progress",
    "render_routed_url",
    "require_rate_limit",
    "reserve_rate_limit",
    "store_artifact",
    "submit_url",
    "submit_urls",
    "table_delete",
    "table_ensure",
    "table_insert",
    "table_select",
    "table_update",
]
