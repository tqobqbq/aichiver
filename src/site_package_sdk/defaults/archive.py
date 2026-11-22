from __future__ import annotations

from ..aio import archive
from ..hooks import HookContractError
from ..state import UrlProcessState
from ..results import ProcessUrlResult


async def archive_response_hook(
    script: object,
    state: UrlProcessState,
) -> UrlProcessState | ProcessUrlResult:
    del script
    if state.response is None:
        raise HookContractError("archive-response requires a response")
    state.capture_refs.append((await archive.store(state.response, if_changed=True)).capture)
    if not 200 <= state.response.status_code < 300:
        return ProcessUrlResult("failed", captures=tuple(state.capture_refs), error_kind="http_error",
                                reason_code=f"http_{state.response.status_code}")
    return state


__all__ = ["archive_response_hook"]
