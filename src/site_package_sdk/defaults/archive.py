from __future__ import annotations

from ..aio import archive
from ..hooks import HookContractError
from ..state import UrlProcessState


async def archive_response_hook(
    script: object,
    state: UrlProcessState,
) -> UrlProcessState:
    del script
    if state.response is None:
        raise HookContractError("archive-response requires a response")
    state.capture_refs.append((await archive.store(state.response, if_changed=True)).capture)
    return state


__all__ = ["archive_response_hook"]
