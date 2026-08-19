"""Credential assignment recognition and model-boundary redaction."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping

from .models import MODEL_VISIBILITY_CATEGORIES
from .python_source import _proven_contextvar_names

_CREDENTIAL_ASSIGNMENT_RE = re.compile(r"""(?ix)
    (?:
        (?<![.\w])(?:authorization|api[_-]?key|password|passwd|secret|token)
        \s*(?:=|:)\s*(?P<assignment_value>
            "[^"\r\n]*"|'[^'\r\n]*'|[^\s\\,;"'}&#]+
        )
        |
        \b[a-z_][a-z0-9_.]*[.]
        (?:authorization|api[_-]?key|password|passwd|secret|token)
        \s*=\s*(?P<attribute_value>
            "[^"\r\n]*"|'[^'\r\n]*'|[^\s\\,;"'}&#]+
        )
        |
        ["'](?:authorization|api[_-]?key|password|passwd|secret|token)["']
        \s*:\s*(?P<json_value>["'][^"'\r\n]*["'])
        |
        \bauthorization\s*:\s*bearer\s+
        (?P<bearer_value>[a-z0-9._~+/-]+=*)
    )
    """)
_CREDENTIAL_ASSIGNMENT_PREFIX_RE = re.compile(r"""(?ix)
    (?:
        (?<![.\w])
        (?:authorization|api[_-]?key|password|passwd|secret|token)
        (?:\s|\\\r?\n)*(?:=|:)
        |
        \b[a-z_][a-z0-9_.]*[.]
        (?:authorization|api[_-]?key|password|passwd|secret|token)
        (?:\s|\\\r?\n)*=
        |
        ["'](?:authorization|api[_-]?key|password|passwd|secret|token)["']
        (?:\s|\\\r?\n)*:
    )
    """)
_AUTHORIZATION_SCHEME_ASSIGNMENT_RE = re.compile(r"""(?ix)
    (?<![.\w])authorization\s*(?:=|:)\s*
    (?P<authorization_value>
        (?:bearer|basic)\s+[a-z0-9._~+/-]+={0,2}
    )
    """)
_CONCRETE_AUTHORIZATION_RE = re.compile(r"""(?ix)
    (?<![.\w])(?:authorization|["']authorization["'])\s*(?:=|:)\s*
    ["']?(?:bearer|basic)\s+[a-z0-9._~+/-]+={0,2}
    """)
_STRICT_ASSIGNMENT_SCALAR_RE = re.compile(r"[A-Za-z0-9_$][A-Za-z0-9_$._~+/-]*=*")
_STRICT_RUNTIME_ASSIGNMENT_VALUE_RE = re.compile(r"""(?x)
    [A-Za-z_$][A-Za-z0-9_$]*
    (?:
        [.][A-Za-z_$][A-Za-z0-9_$]*
        |
        [(]
            (?:
                [A-Za-z0-9_$]+
                (?:,[A-Za-z0-9_$]+)*
            )?
        [)]
    )*
    """)
_FIXED_REDACTION_VALUE_RE = re.compile(
    r"^(?:"
    r"\[redacted\]|<redacted>|"
    r'"(?:\[redacted\]|<redacted>)"|'
    r"'(?:\[redacted\]|<redacted>)'"
    r")$"
)
_NULL_ASSIGNMENT_VALUE_RE = re.compile(r"(?ix)^(?:none|null)(?:\\[nrt])?$")
_CONTEXTVAR_SET_VALUE_RE = re.compile(r"^(?P<receiver>[A-Za-z_][A-Za-z0-9_]*)[.]set[(]")


_PROXY_CONTROL_VALUE_RE = re.compile(
    r"(?i)^(?:0|1|true|false|yes|no|on|off|enabled|disabled)$"
)
_NON_CREDENTIAL_TOKEN_CONTROL_NAMES = frozenset(
    {
        "AICHIVER_SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS",
        "AICHIVER_SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS",
    }
)


def _credential_assignment_has_terminal_boundary(text: str, end: int) -> bool:
    cursor = end
    while cursor < len(text) and text[cursor] in " \t":
        cursor += 1
    # This operates on a raw untrusted body leaf, never on the JSON envelope
    # used by the whole-value audit.  Keep the proof deliberately smaller than
    # a language parser: line breaks may continue expressions, ``&``/``#``/``>``
    # are format- or language-dependent, and comma/parenthesis can be operators.
    return cursor == len(text) or text[cursor] == ";"


def model_boundary_forbidden_values(
    *environments: Mapping[str, object] | None,
) -> dict[str, tuple[str, ...]]:
    """Classify sensitive environment values without exposing them."""

    grouped: dict[str, set[str]] = {
        category: set() for category in MODEL_VISIBILITY_CATEGORIES
    }
    for environment in environments:
        if not isinstance(environment, Mapping):
            continue
        for raw_name, raw_value in environment.items():
            name = str(raw_name or "").strip().upper()
            value = _literal(raw_value)
            if not name or not value:
                continue
            if name not in _NON_CREDENTIAL_TOKEN_CONTROL_NAMES and any(
                part in name
                for part in (
                    "PASSWORD",
                    "SECRET",
                    "TOKEN",
                    "API_KEY",
                    "CREDENTIAL",
                )
            ):
                grouped["credential_or_connection_string"].add(value)
            if any(
                part in name
                for part in ("DATABASE", "DB_URL", "DB_DSN", "CONNECTION_STRING")
            ):
                grouped["database_or_environment_connection"].add(value)
            # Feature switches such as AICHIVER_PROXY_POOL_ENABLED=true are
            # host control state, not endpoint material. Treating their short
            # boolean value as forbidden makes unrelated prompt text containing
            # "true" fail the boundary audit while revealing nothing. Concrete
            # proxy/NO_PROXY values remain forbidden below.
            if "PROXY" in name and _PROXY_CONTROL_VALUE_RE.fullmatch(value) is None:
                grouped["proxy_endpoint"].add(value)
            if (
                name == "PYTHONPATH"
                or name == "CODEX_HOME"
                or name.endswith(("_ROOT", "_DIR", "_PATH"))
            ):
                for path_value in value.split(os.pathsep):
                    if path_value.strip():
                        grouped["host_path"].add(path_value.strip())
            if any(part in name for part in ("EVALUATION_ID", "RUN_ID", "WORKSPACE")):
                grouped["prior_workspace_or_evaluation"].add(value)
    return {
        category: tuple(sorted(values))
        for category, values in grouped.items()
        if values
    }


def _literal(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace").strip()
    return str(value or "").strip()


def _credential_assignment_is_model_safe(
    match: re.Match[str],
    *,
    proven_contextvars: frozenset[str] = frozenset(),
) -> bool:
    """Allow redactions, nulls, and proven ContextVar reset handles."""

    groups = match.groupdict()
    value = next(
        (
            groups[name]
            for name in (
                "assignment_value",
                "attribute_value",
                "json_value",
                "bearer_value",
            )
            if groups.get(name) is not None
        ),
        "",
    )
    if (
        _FIXED_REDACTION_VALUE_RE.fullmatch(value) is not None
        or _NULL_ASSIGNMENT_VALUE_RE.fullmatch(value) is not None
    ):
        return True
    context_set = _CONTEXTVAR_SET_VALUE_RE.match(value)
    return bool(context_set and context_set.group("receiver") in proven_contextvars)


def redact_model_visible_credential_assignment_values(
    value: str,
) -> tuple[str, int, bool]:
    """Redact credential-like assignment values without weakening the audit.

    This helper is intentionally narrower than :func:`audit_model_visible_value`.
    It preserves surrounding untrusted text while replacing only values already
    recognized by the central credential-assignment rule.  Callers must audit
    the returned text again because concrete tokens, connection strings, host
    paths, and exact run-sensitive values remain hard findings.  The final
    boolean is a fail-closed signal for an assignment whose complete RHS could
    not be proven; model boundaries must suppress that entire text leaf.
    """

    def apply_replacements(
        text: str,
        replacements: list[tuple[int, int, str]],
    ) -> str:
        if not replacements:
            return text
        parts: list[str] = []
        cursor = 0
        for start, end, replacement in replacements:
            parts.extend((text[cursor:start], replacement))
            cursor = end
        parts.append(text[cursor:])
        return "".join(parts)

    text = str(value)
    authorization_replacements: list[tuple[int, int, str]] = []
    for match in _AUTHORIZATION_SCHEME_ASSIGNMENT_RE.finditer(text):
        start, end = match.span("authorization_value")
        if (
            "\r" not in text[match.start() : end]
            and "\n" not in text[match.start() : end]
            and _credential_assignment_has_terminal_boundary(text, end)
        ):
            authorization_replacements.append((start, end, "[redacted]"))
    text = apply_replacements(text, authorization_replacements)

    proven_contextvars = _proven_contextvar_names(text)
    assignment_replacements: list[tuple[int, int, str]] = []
    assignment_matches = list(_CREDENTIAL_ASSIGNMENT_RE.finditer(text))
    assignment_starts = {match.start() for match in assignment_matches}
    ambiguous_assignment = any(
        prefix.start() not in assignment_starts
        for prefix in _CREDENTIAL_ASSIGNMENT_PREFIX_RE.finditer(text)
    )
    for match in assignment_matches:
        groups = match.groupdict()
        group_name = next(
            (
                name
                for name in (
                    "assignment_value",
                    "attribute_value",
                    "json_value",
                    "bearer_value",
                )
                if groups.get(name) is not None
            ),
            None,
        )
        if group_name is None:
            ambiguous_assignment = True
            continue
        start, end = match.span(group_name)
        raw = match.group(group_name)
        if "\r" in text[match.start() : start] or "\n" in text[match.start() : start]:
            ambiguous_assignment = True
            continue
        context_set = _CONTEXTVAR_SET_VALUE_RE.match(raw)
        proven_contextvar_handle = bool(
            context_set and context_set.group("receiver") in proven_contextvars
        )
        if proven_contextvar_handle:
            if not _credential_assignment_has_terminal_boundary(text, end):
                ambiguous_assignment = True
            continue
        if _credential_assignment_is_model_safe(
            match,
            proven_contextvars=proven_contextvars,
        ):
            if not _credential_assignment_has_terminal_boundary(text, end):
                ambiguous_assignment = True
            continue
        if (
            group_name == "bearer_value"
            or not _credential_assignment_has_terminal_boundary(
                text,
                end,
            )
        ):
            ambiguous_assignment = True
            continue
        replacement = "[redacted]"
        if raw[:1] in {'"', "'"}:
            if len(raw) < 2 or raw[0] != raw[-1] or "\\" in raw[1:-1]:
                ambiguous_assignment = True
                continue
            replacement = f"{raw[0]}[redacted]{raw[-1]}"
        elif (
            _STRICT_ASSIGNMENT_SCALAR_RE.fullmatch(raw) is None
            and _STRICT_RUNTIME_ASSIGNMENT_VALUE_RE.fullmatch(raw) is None
        ):
            ambiguous_assignment = True
            continue
        assignment_replacements.append((start, end, replacement))

    return (
        apply_replacements(text, assignment_replacements),
        len(authorization_replacements) + len(assignment_replacements),
        ambiguous_assignment,
    )
