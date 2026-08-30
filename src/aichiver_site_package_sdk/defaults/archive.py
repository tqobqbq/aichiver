from __future__ import annotations

from ..hooks import HookContractError
from ..results import ArchiveStoreResult, CaptureRef
from ..state import UrlProcessState


def archive_response_hook(
    script: object,
    ctx: object,
    state: UrlProcessState,
) -> UrlProcessState:
    del script
    if state.response is None:
        raise HookContractError("archive-response requires a response")
    archive = getattr(ctx, "archive", None)
    store_if_changed = getattr(archive, "store_response_if_changed", None)
    if callable(store_if_changed):
        stored = store_if_changed(state.response)
        if type(stored) is not ArchiveStoreResult:
            raise HookContractError(
                "archive.store_response_if_changed must return ArchiveStoreResult"
            )
        capture = stored.capture
    else:
        store_response = getattr(archive, "store_response", None)
        if not callable(store_response):
            raise HookContractError(
                "process context does not provide archive.store_response"
            )
        capture = store_response(state.response)
        if type(capture) is not CaptureRef:
            raise HookContractError("archive.store_response must return CaptureRef")
    state.capture_refs.append(capture)
    return state


__all__ = ["archive_response_hook"]
