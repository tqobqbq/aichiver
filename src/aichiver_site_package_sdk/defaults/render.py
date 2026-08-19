from __future__ import annotations

from dataclasses import dataclass

from ..results import ArchiveReadResult, CaptureRef, RenderResult


@dataclass(frozen=True, slots=True)
class DefaultRenderPipeline:
    def render(
        self,
        script: object,
        ctx: object,
        url: str,
        capture: CaptureRef,
    ) -> RenderResult:
        del script
        archive = getattr(ctx, "archive", None)
        read = getattr(archive, "read", None)
        if not callable(read):
            raise TypeError("render context does not provide archive.read")
        saved = read(url=url, capture=capture)
        if type(saved) is not ArchiveReadResult:
            raise TypeError("archive.read must return ArchiveReadResult")
        return RenderResult(
            body=saved.body,
            media_type=saved.content_type,
            status_code=200,
        )


def default_render_pipeline() -> DefaultRenderPipeline:
    return DefaultRenderPipeline()


__all__ = ["DefaultRenderPipeline", "default_render_pipeline"]
