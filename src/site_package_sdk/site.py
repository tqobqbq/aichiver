from __future__ import annotations

from collections.abc import Mapping

from .hooks import HookChain, run_process_hooks
from .results import CaptureRef, ProcessUrlResult, RenderResult
from .state import ProcessUrlRequest, create_url_process_state


class DefaultUrlAdmission:
    def can_admit(self, url: str) -> bool:
        del url
        return True


def default_url_admission() -> DefaultUrlAdmission:
    return DefaultUrlAdmission()


class DefaultSiteScript:
    def __init__(self) -> None:
        from .defaults.render import DefaultRenderPipeline
        from .pipelines.process_url import default_process_hooks

        self.process_hooks: HookChain = default_process_hooks()
        self.url_admission = default_url_admission()
        self.render_pipeline = DefaultRenderPipeline()

    def can_admit_url(self, url: str) -> bool:
        return self.url_admission.can_admit(url)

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
    ) -> CaptureRef | None:
        from . import archive

        return archive.capture(
            url,
            method=method,
            body=body,
            content_type=content_type,
            headers=headers,
            cookies=cookies,
            timeout_seconds=timeout_seconds,
            proxy_url=proxy_url,
        )

    def render(self, url: str, capture: CaptureRef) -> RenderResult:
        return self.render_pipeline.render(self, url, capture)


__all__ = [
    "DefaultSiteScript",
    "DefaultUrlAdmission",
    "default_url_admission",
]
