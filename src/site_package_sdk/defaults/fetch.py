from __future__ import annotations

import math

import httpx

from aichiver.capture.politeness.contracts import RateLimitDeferred
from aichiver.packages.failures import exception_error_kind
from aichiver.url_identity import canonical_wire_url

from ..aio import archive, http, urls
from ..hooks import HookContractError
from ..http import FetchError, RedirectLimitError
from ..results import ProcessUrlResult
from ..state import UrlProcessState


def build_request_hook(
    script: object,
    state: UrlProcessState,
) -> UrlProcessState:
    del script
    state.fetch_request = state.request
    return state


async def fetch_url_hook(
    script: object,
    state: UrlProcessState,
) -> UrlProcessState | ProcessUrlResult:
    del script
    request = state.fetch_request
    if request is None:
        raise HookContractError("fetch-url requires a FetchRequest")
    try:
        response = (await http.request(request)).original
    except RateLimitDeferred as deferred:
        return ProcessUrlResult.deferred(
            "rate_limited",
            retry_after_seconds=min(
                86_400, max(1, math.ceil(deferred.retry_after_seconds))
            ),
        )
    except (RedirectLimitError, httpx.TransportError, TimeoutError, ConnectionError) as failure:
        # Request validation, quota callbacks and host cancellation do not
        # establish a transport observation and pass through without staging.
        kind = exception_error_kind(failure)
        await archive.stage_failure(
            request, error_kind=kind, error_message=str(failure),
            response=failure.partial_response if isinstance(failure, (FetchError, RedirectLimitError)) else None,
        )
        # The receipt already stages the selected GET's network/timeout facts.
        # Other transport classes still need their original failure observation.
        if (kind not in {"network_error", "timeout"}
                and state.request.method == request.method == "GET"
                and canonical_wire_url(request.url) == state.url):
            await urls.stage_fetch_failure(request.url, failure)
        if isinstance(failure, RedirectLimitError):
            return ProcessUrlResult.failed(kind, reason_code="too_many_redirects")
        raise
    state.replace_response(response)
    if response.skip_reason is not None:
        return ProcessUrlResult.skipped(response.skip_reason)
    if state.request.method == request.method == "GET" and canonical_wire_url(request.url) == state.url:
        await urls.stage_fetch_observation(response)
    if response.challenge_provider:
        await archive.stage_failure(
            request, error_kind="permission_denied", response=response,
            error_message=f"Human verification required ({response.challenge_provider})",
        )
        return ProcessUrlResult.failed("permission_denied", reason_code="human_verification")
    return state


__all__ = ["build_request_hook", "fetch_url_hook"]
