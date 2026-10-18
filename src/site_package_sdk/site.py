from __future__ import annotations

from collections.abc import Mapping

from .hooks import HookChain, run_process_hooks
from .results import CaptureRef, ProcessUrlResult, RenderResult
from .state import ProcessUrlRequest, create_url_process_state


class DefaultSiteScript:
    def __init__(self) -> None:
        from .pipelines.process_url import default_process_hooks

        self.process_hooks: HookChain = default_process_hooks()

    def can_admit_url(self, url: str) -> bool:
        return True

    def process_url(self, request: ProcessUrlRequest) -> ProcessUrlResult:
        state = create_url_process_state(request)
        return run_process_hooks(self, state, self.process_hooks) or ProcessUrlResult.completed()

    def capture_url(
        self,
        url: str,
        *,
        method: str = "GET",
        body: bytes = b"",
        content_type: str | None = None,
        headers: Mapping[str, str] | None = None,
        cookies: tuple[Mapping[str, object], ...] = (),
        timeout_seconds: float | None = None,
        proxy_url: str | None = None,
        proxy_route: str | None = None,
    ) -> CaptureRef | None:
        from . import archive, http

        options = {
            "headers": headers, "cookies": cookies, "timeout_seconds": timeout_seconds,
            "proxy_url": proxy_url, "proxy_route": proxy_route,
        }
        if method.upper() == "POST":
            response = http.post(url, body=body, content_type=content_type, **options)
        elif method.upper() == "GET" and not body and content_type is None:
            response = http.get(url, **options)
        else:
            raise ValueError("archive capture is a GET without a body or a POST")
        return archive.store(response).capture

    def render(self, url: str, capture: CaptureRef) -> RenderResult:
        from . import archive

        saved = archive.read(url=url, capture=capture)
        return RenderResult(body=saved.body, media_type=saved.content_type, status_code=200)


__all__ = [
    "DefaultSiteScript",
]
