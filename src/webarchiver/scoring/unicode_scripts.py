from __future__ import annotations


# Scripts where spaces are not a dependable word boundary.  The ranges are
# intentionally bounded and deterministic; this is a lightweight lexical
# fallback, not a language detector.
_NO_SPACE_RANGES = (
    (0x0E00, 0x0E7F),   # Thai
    (0x0E80, 0x0EFF),   # Lao
    (0x1000, 0x109F),   # Myanmar
    (0x1780, 0x17FF),   # Khmer
    (0x3040, 0x30FF),   # Hiragana/Katakana
    (0x3400, 0x4DBF),   # CJK extension A
    (0x4E00, 0x9FFF),   # CJK unified ideographs
    (0xAC00, 0xD7AF),   # Hangul syllables
    (0x20000, 0x2FA1F),  # CJK extensions B-F and compatibility ideographs
)


def is_no_space_char(char: str) -> bool:
    codepoint = ord(char)
    return any(start <= codepoint <= end for start, end in _NO_SPACE_RANGES)


def is_no_space_run(value: str) -> bool:
    return bool(value) and all(is_no_space_char(char) for char in value)


__all__ = ["is_no_space_char", "is_no_space_run"]
