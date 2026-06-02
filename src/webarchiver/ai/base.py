from __future__ import annotations

from typing import Protocol


class AIProvider(Protocol):
    def profile(self, *, samples: list[dict]) -> dict: ...
    def generate(self, *, profile: dict, samples: list[dict]) -> dict: ...
    def evaluate(
        self,
        *,
        archive_service,
        db,
        script_id: int,
        trial_urls: list[str] | None,
        extraction_schema: dict | None = None,
    ) -> dict: ...
    def summarize_page(self, snapshot: dict) -> dict: ...
    def review_site_ai_production(self, *, summary: dict[str, object]) -> dict[str, object]: ...
