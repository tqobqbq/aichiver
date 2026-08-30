"""Fail-closed redaction for credential-shaped validation feedback."""

from __future__ import annotations

import re


_FIELD = r"(?:authorization|api[_-]?key|password|passwd|secret|token)"
_ASSIGNMENT_RE = re.compile(
    rf"""(?ix)
    (?P<prefix>
        (?<![.\w]){_FIELD}\s*(?:=|:)
        |
        \b[a-z_][a-z0-9_.]*[.]{_FIELD}\s*=
        |
        ["']{_FIELD}["']\s*:
    )
    \s*(?P<value>"[^"\r\n]*"|'[^'\r\n]*'|[^\s\\,;"'}}&#]+)
    """
)
_ASSIGNMENT_PREFIX_RE = re.compile(
    rf"""(?ix)
    (?<![.\w]){_FIELD}(?:\s|\\\r?\n)*(?:=|:)
    |
    \b[a-z_][a-z0-9_.]*[.]{_FIELD}(?:\s|\\\r?\n)*=
    |
    ["']{_FIELD}["'](?:\s|\\\r?\n)*:
    """
)
_AUTHORIZATION_RE = re.compile(
    r"(?ix)(?<![.\w])authorization\s*(?:=|:)\s*"
    r"(?P<value>(?:bearer|basic)\s+[a-z0-9._~+/-]+={0,2})"
)
_SAFE_VALUE_RE = re.compile(
    r'''(?i)^(?:none|null|\[redacted\]|<redacted>|'''
    r'''(?P<quote>["'])(?:\[redacted\]|<redacted>)(?P=quote))$'''
)
_SCALAR_RE = re.compile(r"[A-Za-z0-9_$][A-Za-z0-9_$._~+/-]*=*")
_CALL_RE = re.compile(
    r"[A-Za-z_$][A-Za-z0-9_$]*(?:[.][A-Za-z_$][A-Za-z0-9_$]*|"
    r"[(](?:[A-Za-z0-9_$]+(?:,[A-Za-z0-9_$]+)*)?[)])*"
)


def _terminal_boundary(text: str, end: int) -> bool:
    while end < len(text) and text[end] in " \t":
        end += 1
    return end == len(text) or text[end] == ";"


def _replace(
    text: str,
    replacements: list[tuple[int, int, str]],
) -> str:
    for start, end, value in reversed(replacements):
        text = f"{text[:start]}{value}{text[end:]}"
    return text


def redact_model_visible_credential_assignment_values(
    value: str,
) -> tuple[str, int, bool]:
    """Redact complete scalar assignments and flag every uncertain RHS.

    The workflow drops a feedback leaf when the third return value is true.
    This intentionally recognizes only complete single-line assignments; it
    never tries to parse or partially preserve an uncertain credential value.
    """

    if type(value) is not str:
        raise TypeError("credential feedback must be text")
    text = value
    replacements: list[tuple[int, int, str]] = []
    for match in _AUTHORIZATION_RE.finditer(text):
        start, end = match.span("value")
        if _terminal_boundary(text, end):
            replacements.append((start, end, "[redacted]"))
    text = _replace(text, replacements)
    count = len(replacements)

    matches = list(_ASSIGNMENT_RE.finditer(text))
    matched_prefixes = {match.start("prefix") for match in matches}
    ambiguous = any(
        match.start() not in matched_prefixes
        for match in _ASSIGNMENT_PREFIX_RE.finditer(text)
    )
    replacements = []
    for match in matches:
        start, end = match.span("value")
        raw = match.group("value")
        if _SAFE_VALUE_RE.fullmatch(raw):
            if not _terminal_boundary(text, end) and text[end : end + 1] not in {
                "\r",
                "\n",
            }:
                ambiguous = True
            continue
        if not _terminal_boundary(text, end):
            ambiguous = True
            continue
        replacement = "[redacted]"
        if raw[:1] in {'"', "'"}:
            if len(raw) < 2 or raw[0] != raw[-1] or "\\" in raw[1:-1]:
                ambiguous = True
                continue
            replacement = f"{raw[0]}[redacted]{raw[-1]}"
        elif _SCALAR_RE.fullmatch(raw) is None and _CALL_RE.fullmatch(raw) is None:
            ambiguous = True
            continue
        replacements.append((start, end, replacement))

    return _replace(text, replacements), count + len(replacements), ambiguous


__all__ = ["redact_model_visible_credential_assignment_values"]
