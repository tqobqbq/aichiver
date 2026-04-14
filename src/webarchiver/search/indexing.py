from __future__ import annotations


def build_search_document(*parts: str | None) -> str:
    return "\n".join(part.strip() for part in parts if part and part.strip())
