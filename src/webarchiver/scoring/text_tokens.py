from __future__ import annotations

import re
import unicodedata

from webarchiver.scoring.unicode_scripts import is_no_space_char, is_no_space_run


_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)


def text_tokens(text: str | None, *, include_no_space_ngrams: bool = True) -> list[str]:
    """Tokenize mixed-script text without a language-specific dependency."""

    if not text:
        return []
    tokens: list[str] = []
    normalized = unicodedata.normalize("NFKC", text).casefold()
    for coarse in _WORD_RE.findall(normalized):
        for run in _split_script_runs(coarse):
            tokens.append(run)
            if include_no_space_ngrams and is_no_space_run(run) and len(run) > 2:
                tokens.extend(run[index : index + 2] for index in range(len(run) - 1))
    return tokens


def _split_script_runs(value: str) -> list[str]:
    runs: list[str] = []
    start = 0
    current_is_no_space: bool | None = None
    for index, char in enumerate(value):
        is_no_space = is_no_space_char(char)
        if current_is_no_space is None:
            current_is_no_space = is_no_space
        elif is_no_space != current_is_no_space:
            runs.append(value[start:index])
            start = index
            current_is_no_space = is_no_space
    if start < len(value):
        runs.append(value[start:])
    return runs


__all__ = ["text_tokens"]
