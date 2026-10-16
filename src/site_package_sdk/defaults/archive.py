from __future__ import annotations

from .. import archive
from ..hooks import HookContractError
from ..state import UrlProcessState


def archive_response_hook(
    script: object,
    state: UrlProcessState,
) -> UrlProcessState:
    del script
    if state.response is None:
        raise HookContractError("archive-response requires a response")
    state.capture_refs.append(archive.store_response_if_changed(state.response).capture)
    return state


__all__ = ["archive_response_hook"]
