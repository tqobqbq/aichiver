from __future__ import annotations

import math
import httpx

from .. import http, urls
from ..hooks import HookContractError
from ..results import ProcessUrlResult
from ..state import FetchRequest, UrlProcessState
from aichiver.capture.politeness.contracts import RateLimitDeferred
from aichiver.url_identity import canonical_wire_url


def build_request_hook(
    script: object,
    state: UrlProcessState,
) -> UrlProcessState:
    del script
    state.fetch_request = FetchRequest(url=state.url)
    return state


def fetch_url_hook(
    script: object,
    state: UrlProcessState,
) -> UrlProcessState | ProcessUrlResult:
    del script
    request = state.fetch_request
    if request is None:
        raise HookContractError("fetch-url requires a FetchRequest")
    method = http.get if request.method == "GET" else http.post
    kwargs: dict[str, object] = {
        "headers": dict(request.headers),
        "cookies": tuple(dict(cookie) for cookie in request.cookies),
    }
    if request.timeout_seconds is not None:
        kwargs["timeout_seconds"] = request.timeout_seconds
    if request.proxy_url is not None:
        kwargs["proxy_url"] = request.proxy_url
    if request.proxy_route is not None:
        kwargs["proxy_route"] = request.proxy_route
    if request.method == "POST":
        kwargs["body"] = request.body
        if request.content_type is not None:
            kwargs["content_type"] = request.content_type
    try:
        response = method(request.url, **kwargs)
    except RateLimitDeferred as deferred:
        return ProcessUrlResult.deferred(
            "rate_limited",
            retry_after_seconds=min(
                86_400, max(1, math.ceil(deferred.retry_after_seconds))
            ),
        )
    except (httpx.TransportError, TimeoutError, ConnectionError) as failure:
        # Request validation, quota callbacks and host cancellation do not
        # establish a transport observation and pass through without staging.
        if request.method == "GET" and canonical_wire_url(request.url) == state.url:
            urls.stage_fetch_failure(request.url, failure)
        raise
    state.replace_response(response)
    if request.method == "GET" and canonical_wire_url(request.url) == state.url:
        urls.stage_fetch_observation(response)
    return state


__all__ = ["build_request_hook", "fetch_url_hook"]
