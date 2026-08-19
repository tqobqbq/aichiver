from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class SearchFilters:
    capture_kind: str | None = None
    url_contains: str | None = None
    url_id: int | None = None
