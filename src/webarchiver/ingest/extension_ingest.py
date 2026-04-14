from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class ExtensionCapturePayload:
    workspace_id: int
    url: str
    title: str | None
    html: str | None
    dom: str | None
    links: list[str]
    screenshot_data_url: str | None = None
