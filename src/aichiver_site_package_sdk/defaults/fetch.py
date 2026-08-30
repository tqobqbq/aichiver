from __future__ import annotations

from ..hooks import HookContractError
from ..state import FetchRequest, FetchedResponse, UrlProcessState
from aichiver.url_identity import canonical_wire_url


def build_request_hook(
    script: object,
    ctx: object,
    state: UrlProcessState,
) -> UrlProcessState:
    del script, ctx
    state.fetch_request = FetchRequest(url=state.url)
    return state


def fetch_url_hook(
    script: object,
    ctx: object,
    state: UrlProcessState,
) -> UrlProcessState:
    del script
    request = state.fetch_request
    if type(request) is not FetchRequest:
        raise HookContractError("fetch-url requires a FetchRequest")
    client = getattr(ctx, "http", None)
    method = getattr(client, "get" if request.method == "GET" else "post", None)
    if not callable(method):
        raise HookContractError("process context does not provide the HTTP method")
    kwargs: dict[str, object] = {
        "headers": dict(request.headers),
        "cookies": tuple(dict(cookie) for cookie in request.cookies),
    }
    if request.timeout_seconds is not None:
        kwargs["timeout_seconds"] = request.timeout_seconds
    if request.method == "POST":
        kwargs["body"] = request.body
        if request.content_type is not None:
            kwargs["content_type"] = request.content_type
    try:
        response = method(request.url, **kwargs)
    except Exception as failure:
        stage_failure = getattr(ctx, "stage_fetch_failure", None)
        if (
            callable(stage_failure)
            and request.method == "GET"
            and canonical_wire_url(request.url) == state.url
        ):
            stage_failure(request.url, failure)
        raise
    if type(response) is not FetchedResponse:
        raise HookContractError("HTTP adapter must return FetchedResponse")
    state.replace_response(response)
    stage_observation = getattr(ctx, "stage_fetch_observation", None)
    if (
        callable(stage_observation)
        and request.method == "GET"
        and canonical_wire_url(request.url) == state.url
    ):
        stage_observation(response)
    return state


__all__ = ["build_request_hook", "fetch_url_hook"]
