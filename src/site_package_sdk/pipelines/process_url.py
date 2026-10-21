from ..defaults.archive import archive_response_hook
from ..defaults.fetch import build_request_hook, fetch_url_hook
from ..hooks import HookChain, HookContractError


def response_postprocess_hook(script, state):
    if state.response is None:
        raise HookContractError("response-postprocess requires a response")
    return state


def default_process_hooks() -> HookChain:
    return HookChain([
        ("build-request", build_request_hook),
        ("fetch-url", fetch_url_hook),
        ("archive-response", archive_response_hook),
        ("response-postprocess", response_postprocess_hook),
    ])


__all__ = ["default_process_hooks"]
