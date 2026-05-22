from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class SearchFilters:
    domain: str | None = None
    author: str | None = None
    tag: str | None = None
    comment_author: str | None = None
    comment_thread_path: str | None = None
    capture_kind: str | None = None
    url_contains: str | None = None
    url_id: int | None = None
    script_version: str | None = None
    language: str | None = None
    readability_status: str | None = None
    max_template_noise_ratio: float | None = None
    min_readability_score: float | None = None
