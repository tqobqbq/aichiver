from __future__ import annotations

from webarchiver.search.service import search_captures, summarize_search_facets


class SearchService:
    def search_captures(self, db, *, query_text: str, **kwargs) -> list[dict]:
        return search_captures(db, query_text=query_text, **kwargs)

    def summarize_search_facets(self, items: list[dict]) -> dict[str, list[dict[str, object]]]:
        return summarize_search_facets(items)
