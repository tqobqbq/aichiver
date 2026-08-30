from __future__ import annotations

from .defaults.render import DefaultRenderPipeline
from .hooks import HookChain, run_process_hooks
from .pipelines.process_url import default_process_hooks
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
        self.process_hooks: HookChain = default_process_hooks()
        self.url_admission = default_url_admission()
        self.render_pipeline = DefaultRenderPipeline()

    def can_admit_url(self, url: str) -> bool:
        result = self.url_admission.can_admit(url)
        if type(result) is not bool:
            raise TypeError("URL admission must return exact bool")
        return result

    def process_url(
        self,
        ctx: object,
        request: ProcessUrlRequest,
    ) -> ProcessUrlResult:
        if type(request) is not ProcessUrlRequest:
            raise TypeError("request must be ProcessUrlRequest")
        state = create_url_process_state(request)
        control = run_process_hooks(self, ctx, state, self.process_hooks)
        if control is not None:
            return control
        return ProcessUrlResult.completed(page_reward=state.page_reward)

    def render(
        self,
        ctx: object,
        url: str,
        capture: CaptureRef,
    ) -> RenderResult:
        if type(capture) is not CaptureRef:
            raise TypeError("capture must be CaptureRef")
        result = self.render_pipeline.render(self, ctx, url, capture)
        if type(result) is not RenderResult:
            raise TypeError("render pipeline must return RenderResult")
        return result


__all__ = [
    "DefaultSiteScript",
    "DefaultUrlAdmission",
    "default_url_admission",
]
