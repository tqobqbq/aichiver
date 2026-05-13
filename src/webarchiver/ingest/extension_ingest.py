from __future__ import annotations

from dataclasses import dataclass

from webarchiver.parsing.links import ExtractedLink


@dataclass(slots=True)
class ExtensionCapturePayload:
    workspace_id: int
    url: str
    title: str | None
    html: str | None
    dom: str | None
    links: list[ExtractedLink]
    screenshot_data_url: str | None = None
