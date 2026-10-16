from __future__ import annotations

from dataclasses import dataclass

from .. import archive
from ..results import ArchiveReadResult, CaptureRef, RenderResult


@dataclass(frozen=True, slots=True)
class DefaultRenderPipeline:
    def render(
        self,
        script: object,
        url: str,
        capture: CaptureRef,
    ) -> RenderResult:
        del script
        saved = archive.read(url=url, capture=capture)
        if type(saved) is not ArchiveReadResult:
            raise TypeError("archive.read must return ArchiveReadResult")
        return RenderResult(
            body=saved.body,
            media_type=saved.content_type,
            status_code=200,
        )


__all__ = ["DefaultRenderPipeline"]
