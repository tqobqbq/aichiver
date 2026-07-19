from __future__ import annotations

import re


_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)


def text_tokens(text: str | None, *, include_cjk_ngrams: bool = True) -> list[str]:
    """Tokenize mixed-script text without a language-specific dependency."""

    if not text:
        return []
    tokens: list[str] = []
    for coarse in _WORD_RE.findall(text.casefold()):
        for run in _split_script_runs(coarse):
            tokens.append(run)
            if include_cjk_ngrams and _is_cjk_run(run) and len(run) > 2:
                tokens.extend(run[index : index + 2] for index in range(len(run) - 1))
    return tokens


def _split_script_runs(value: str) -> list[str]:
    runs: list[str] = []
    start = 0
    current_is_cjk: bool | None = None
    for index, char in enumerate(value):
        is_cjk = _is_cjk_char(char)
        if current_is_cjk is None:
            current_is_cjk = is_cjk
        elif is_cjk != current_is_cjk:
            runs.append(value[start:index])
            start = index
            current_is_cjk = is_cjk
    if start < len(value):
        runs.append(value[start:])
    return runs


def _is_cjk_run(value: str) -> bool:
    return bool(value) and all(_is_cjk_char(char) for char in value)


def _is_cjk_char(char: str) -> bool:
    codepoint = ord(char)
    return (
        0x3040 <= codepoint <= 0x30FF
        or 0x3400 <= codepoint <= 0x4DBF
        or 0x4E00 <= codepoint <= 0x9FFF
        or 0xAC00 <= codepoint <= 0xD7AF
    )


__all__ = ["text_tokens"]
