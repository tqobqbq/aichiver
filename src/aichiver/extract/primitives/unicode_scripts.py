"""Unicode content predicates shared by lexical consumers."""

from __future__ import annotations


import regex


# Spaces are not dependable word boundaries for these scripts. Requiring a
# letter or number avoids treating punctuation and standalone marks as words.
_NO_SPACE_CONTENT = regex.compile(
    r"(?=[\p{L}\p{N}])"
    r"[\p{scx=Han}\p{scx=Hiragana}\p{scx=Katakana}\p{scx=Hangul}"
    r"\p{scx=Thai}\p{scx=Lao}\p{scx=Myanmar}\p{scx=Khmer}]"
)


def has_no_space_content(value: str) -> bool:
    """Whether a span contains an L/N character in a no-space script."""

    return _NO_SPACE_CONTENT.search(value) is not None


__all__ = ["has_no_space_content"]
