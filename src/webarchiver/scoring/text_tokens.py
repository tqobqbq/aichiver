from __future__ import annotations

from webarchiver.scoring.lexical import (
    grapheme_clusters,
    grapheme_ngrams,
    lexical_tokens,
    normalize_text,
    word_phrases,
    word_tokens,
)


def text_tokens(
    text: str | None,
    *,
    include_no_space_ngrams: bool = True,
    min_grapheme_n: int = 2,
    max_grapheme_n: int = 2,
) -> list[str]:
    """Return the stable token stream used by readable-text signatures.

    Wider online feature ranges use :func:`grapheme_ngrams` directly.  Keeping
    this default at bigrams preserves existing SimHash semantics while moving
    the underlying unit from code points to UAX #29 grapheme clusters.
    """

    return lexical_tokens(
        text,
        include_no_space_ngrams=include_no_space_ngrams,
        min_no_space_n=min_grapheme_n,
        max_no_space_n=max_grapheme_n,
    )


__all__ = [
    "grapheme_clusters",
    "grapheme_ngrams",
    "normalize_text",
    "text_tokens",
    "word_phrases",
    "word_tokens",
]
