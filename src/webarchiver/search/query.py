from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class SearchFilters:
    domain: str | None = None
    author: str | None = None
    tag: str | None = None
    comment_author: str | None = None
    comment_thread_path: str | None = None
