from __future__ import annotations

from webarchiver.scoring.lexical import any_terms_match


def any_term_matches(text: str | None, terms: tuple[str, ...] | list[str]) -> bool:
    """Return whether any term matches using its word/phrase/script boundary."""

    return any_terms_match(text, terms)


__all__ = ["any_term_matches"]
