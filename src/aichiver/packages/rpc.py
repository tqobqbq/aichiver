"""Host functions callable from package code and the scope of one call."""

from __future__ import annotations

from collections.abc import Mapping
from functools import wraps
from typing import Any, Callable, TypedDict

from sqlalchemy.sql import Executable
from site_package_sdk import FetchedResponse

from aichiver.capture.politeness.policy import DirectRateLimits
from aichiver.crawl.blacklist import ApexBlacklist
from aichiver.infra.browser import DirectBrowserClient
from aichiver.infra.http import DirectHttpClient
from aichiver.packages.context.archive import DirectArchive
from aichiver.packages.context.auth import DirectAuth
from aichiver.packages.context.controls import DirectPeriodicControl
from aichiver.packages.context.packages import DirectPackages
from aichiver.packages.context.parent import OperationLearning
from aichiver.packages.context.urls import DirectUrls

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
        invoke = lambda: endpoint(self.context, *args, **kwargs)
        stages = getattr(self.context, "stages", None)
        return invoke() if stages is None else stages.call(method, invoke)


def _delegate(name: str, implementation: Callable, *, owner: str | None = None) -> None:
    owner = name.split(".")[0] if owner is None else owner
    method = implementation.__name__

    @register(name)
    @wraps(implementation)
    def invoke(context, *args, **kwargs):
        return getattr(getattr(context, owner), method)(*args, **kwargs)


for _owner, (_implementation, _methods) in {
    "http": (DirectHttpClient, ("get", "post", "get_cookies", "set_cookies")),
    "auth": (DirectAuth, ("list_accounts", "get_credentials", "set_credentials", "get_cookies", "set_cookies", "delete_account")),
    "browser": (DirectBrowserClient, ("fetch",)),
    "archive": (DirectArchive, ("store", "read", "read_artifact", "stage_failure")),
    "urls": (DirectUrls, ("submit", "submit_many", "submit_discovered_html", "get_states", "update_scores", "suppress", "unsuppress", "stage_page_reward_observation")),
    "periodic": (DirectPeriodicControl, ("get", "list", "register", "unregister", "enable", "disable")),
    "packages": (DirectPackages, ("can_admit_url",)),
    "url_blacklist": (ApexBlacklist, ("matches",)),
    "learning": (OperationLearning, ("predict_page", "predict_links_batch", "status_lineage")),
}.items():
    for _method in _methods:
        _delegate(f"{_owner}.{_method}", getattr(_implementation, _method))

_delegate("http.get_rate_limit", DirectRateLimits.get, owner="rate_limits")
_delegate("http.set_rate_limit", DirectRateLimits.set, owner="rate_limits")


class SqlResult(TypedDict):
    rows: list[dict[str, Any]]
    rowcount: int


@register("db.begin")
def begin(context) -> None:
    return context.stages.begin()


@register("db.commit")
def commit(context) -> None:
    return context.stages.commit()


@register("db.rollback")
def rollback(context) -> None:
    return context.stages.rollback()


@register("db.execute")
def execute(context, statement: str | Executable, parameters: Mapping[str, Any] | None = None) -> SqlResult:
    """Execute SQL with :name parameters; return {rows: list[dict], rowcount: int}.

    Example: db.execute('SELECT title FROM my_items WHERE id=:id', {'id': 7}).
    Each SQL call commits before returning unless grouped in db.transaction().
    Leave a failed block to roll it back before continuing. Do not send raw
    transaction-control SQL. Earlier stages, files and network effects remain.
    Validation and lifecycle prepare retain their enclosing atomic transaction.
    """
    result = context.db.execute(statement, parameters)
    try:
        return {
            "rows": [dict(row) for row in result.mappings()] if result.returns_rows else [],
            "rowcount": result.rowcount,
        }
    finally:
        result.close()


@register("db.scalar")
def scalar(context, statement: str | Executable, parameters: Mapping[str, Any] | None = None) -> Any:
    """Return the first column of the first row, or None. Same transaction as execute."""
    return context.db.scalar(statement, parameters)


@register("db.scalars")
def scalars(context, statement: str | Executable, parameters: Mapping[str, Any] | None = None) -> list[Any]:
    """Return a materialized list of first-column values. Same transaction as execute."""
    result = context.db.scalars(statement, parameters)
    try:
        return list(result)
    finally:
        result.close()


@register("archive.store_artifact")
def store_artifact(context, data: bytes) -> int:
    """Store content-deduplicated bytes and return their Artifact ID.

    Example: artifact_id = archive.store_artifact(response.body).
    Persist identity, media type and acquisition facts in your business tables;
    archive.read_artifact(artifact_id) reads bytes without a URL or Capture.
    The Artifact row commits before this SDK call returns in normal runtime;
    validation and lifecycle prepare keep it in their enclosing transaction.
    """
    return context.store_artifact(data)


@register("urls.stage_fetch_observation")
def stage_fetch_observation(context, response: FetchedResponse) -> None:
    """Stage facts only for an actual GET of the currently selected canonical URL.

    Do not relabel API/child responses; business writes alone do not imply a GET.
    """
    return context.stage_fetch_observation(response)


@register("urls.stage_fetch_failure")
def stage_fetch_failure(context, url: str, failure: BaseException) -> None:
    """Stage a transport failure of the selected GET, not parsing/quota/cancellation."""
    return context.stage_fetch_failure(url, failure)


__all__ = ["ENDPOINTS", "RunScope", "register"]
