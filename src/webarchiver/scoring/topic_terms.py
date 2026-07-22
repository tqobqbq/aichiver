from __future__ import annotations

import unicodedata

def normalize_term(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def any_term_matches(text: str | None, terms: tuple[str, ...]) -> bool:
    if not text:
        return False

    normalized_text = normalize_term(text)
    return any(normalize_term(term) in normalized_text for term in terms if normalize_term(term))
