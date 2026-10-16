"""Host functions callable from package code and the scope of one call."""

from __future__ import annotations

from typing import Callable

from aichiver.packages.contracts import PackageContractError


ENDPOINTS: dict[str, Callable[..., object]] = {}


def register(name: str):
    """Register a host implementation; package code uses SDK ``expose(name)``."""
    def decorate(function):
        ENDPOINTS[name] = function
        return function
    return decorate


class RunScope:
    """Execute one call's SDK requests against its host operation context."""

    def __init__(self, token: int, context: object, cancellation: object) -> None:
        self.token = token
        self.context = context
        self.cancellation = cancellation

    def call(self, method: str, args: tuple, kwargs: dict, token: object) -> object:
        if token != self.token:
            raise PackageContractError("SDK request belongs to a finished package call")
        self.cancellation.raise_if_cancelled()
        endpoint = ENDPOINTS.get(method)
        if endpoint is None:
            raise PackageContractError(f"unknown host function: {method}")
        return endpoint(self.context, *args, **kwargs)


def _delegate(name: str) -> None:
    owner, method = name.split(".")

    @register(name)
    def invoke(context, *args, **kwargs):
        return getattr(getattr(context, owner), method)(*args, **kwargs)


for _owner, _methods in {
    "http": ("get", "post"),
    "browser": ("fetch",),
    "archive": ("store_response", "store_response_if_changed", "capture", "read", "read_artifact"),
    "urls": ("submit", "submit_many", "submit_discovered_html", "get_states", "update_scores", "suppress", "unsuppress", "stage_page_reward_observation"),
    "periodic": ("register", "unregister", "enable", "disable"),
    "packages": ("can_admit_url",),
    "url_blacklist": ("matches",),
    "learning": ("predict_page", "predict_links_batch", "status_lineage"),
}.items():
    for _method in _methods:
        _delegate(f"{_owner}.{_method}")


@register("db.execute")
def execute(context, statement, parameters=None):
    """Execute SQL and materialize rows before returning across the Pipe."""
    result = context.db.execute(statement, parameters)
    try:
        return {
            "rows": [dict(row) for row in result.mappings()] if result.returns_rows else [],
            "rowcount": result.rowcount,
        }
    finally:
        result.close()


@register("http.get_rate_limit")
def get_rate_limit(context, apex_hostname):
    return context.rate_limits.get(apex_hostname)


@register("http.set_rate_limit")
def set_rate_limit(context, apex_hostname, windows):
    return context.rate_limits.set(apex_hostname, windows)


@register("db.scalar")
def scalar(context, statement, parameters=None):
    return context.db.scalar(statement, parameters)


@register("db.scalars")
def scalars(context, statement, parameters=None):
    result = context.db.scalars(statement, parameters)
    try:
        return list(result)
    finally:
        result.close()


@register("archive.store_artifact")
def store_artifact(context, data):
    return context.store_artifact(data)


@register("urls.stage_fetch_observation")
def stage_fetch_observation(context, response):
    return context.stage_fetch_observation(response)


@register("urls.stage_fetch_failure")
def stage_fetch_failure(context, url, failure):
    return context.stage_fetch_failure(url, failure)


__all__ = ["ENDPOINTS", "RunScope", "register"]
