"""Fail-closed scans for values crossing an LLM boundary.

The audit never returns matched text, paths, endpoints, identifiers, or
credentials. Callers may therefore persist the result in ordinary telemetry.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path

from .aggregate import _audit_from_counts, merge_model_visibility_audits
from .credentials import (
    _CONCRETE_AUTHORIZATION_RE,
    _CREDENTIAL_ASSIGNMENT_RE,
    _credential_assignment_is_model_safe,
    _literal,
)
from .models import (
    MODEL_VISIBILITY_CATEGORIES,
    MODEL_VISIBILITY_SOURCE_CLASSES,
    _MAX_REPORTED_COUNT,
    _MODEL_VISIBILITY_MODEL_AUTHORED_SOURCE_CLASS,
    _MODEL_VISIBILITY_STRICT_SOURCE_CLASS,
    _MODEL_VISIBILITY_TRUSTED_SOURCE_CLASS,
)
from .python_source import _proven_contextvar_names

_DATABASE_DSN_RE = re.compile(r"""(?ix)
    \b(?:
        cockroachdb|mariadb|mongodb(?:\+srv)?|mssql|mysql|oracle|
        postgres(?:ql)?|redis|rediss|sqlite
    )
    (?:\+[a-z0-9_.-]+)?://[^\s'"<>]+
    """)
_ENV_CONNECTION_RE = re.compile(r"""(?ix)
    \b(?:[A-Z][A-Z0-9_]*_)?(?:
        ALL_PROXY|CONNECTION_STRING|DATABASE_DSN|DATABASE_URL|DB_DSN|DB_URI|
        DB_URL|HTTP_PROXY|HTTPS_PROXY|MONGODB_URI|NO_PROXY|REDIS_URL|
        SQLALCHEMY_DATABASE_URI
    )\s*=\s*(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s]+)
    """)
# A real credential URL carries concrete ``userinfo@host`` before the first
# path separator.  Documentation templates such as
# ``plugin://<plugin-name>@<marketplace-name>`` use angle-bracket placeholders
# for both parts and are not credentials, so the authority must contain no
# ``<``/``>`` to count as user-info leakage.
_URL_USERINFO_RE = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^/\s<>]+@")


_SECRET_TOKEN_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35})\b"
)
_PROXY_ENDPOINT_RE = re.compile(r"""(?ix)
    (?:
        \b(?:all|https?|socks)_proxy\b\s*(?:=|:)\s*
        |
        \bproxy\b[^\r\n]{0,48}?
    )
    (?:https?|socks4a?|socks5h?)?\s*(?:://)?\s*
    (?:[^/@\s]+@)?
    (?:
        \[[0-9a-f:.]+\]|localhost|(?:\d{1,3}\.){3}\d{1,3}|
        [a-z0-9-]+(?:\.[a-z0-9-]+)*
    )(?::\d{1,5})
    """)


_HOST_PATH_RE = re.compile(r"""(?ix)
    (?:
        /(?:root/projects|workspace|workspaces)/[^\s'"<>]+|
        /root/[.](?:agents|codex|nvm)(?:/[^\s'"<>]+)?|
        /home/[^/\s'"<>]+/[.](?:agents|codex|nvm)(?:/[^\s'"<>]+)?|
        [a-z]:\\(?:users|workspace|workspaces)\\[^\s'"<>]+|
        /tmp/[^\s'"<>]*(?:report|run)\.json\b|
        /[^\s'"<>]*(?:evaluation|aichiver)[.]sqlite3?\b
    )
    """)
_PRIOR_EVALUATION_RE = re.compile(r"""(?ix)
    (?:
        [./\\]aichiver-site-ai-runtime(?:[/\\]|\b)|
        \.aichiver-site-ai-runtime(?:[/\\]|\b)|
        \bevaluation[_-]?id\b\s*(?:=|:)\s*["']?[a-z0-9_.-]{4,}|
        \bwa-siteai-[a-z0-9_.-]{8,}
    )
    """)


def audit_model_visible_value(
    value: object,
    *,
    forbidden_values: Mapping[str, Iterable[object]] | None = None,
    allowed_literals: Iterable[object] = (),
) -> dict[str, object]:
    """Return a value-free leakage audit for one model-visible value."""

    return _audit_model_visible_value(
        value,
        forbidden_values=forbidden_values,
        allowed_literals=allowed_literals,
        source_class=_MODEL_VISIBILITY_STRICT_SOURCE_CLASS,
    )


def audit_model_visible_source_value(
    value: object,
    *,
    forbidden_values: Mapping[str, Iterable[object]] | None = None,
    allowed_literals: Iterable[object] = (),
) -> dict[str, object]:
    """Audit a manifest-verified production-source projection.

    Source code necessarily names credential fields, connection formats, and
    evaluation guards. Keep exact run-sensitive values plus concrete secret,
    proxy, and host-path patterns blocked without treating those identifiers
    and syntax fragments as leaked runtime data.
    """

    return _audit_model_visible_value(
        value,
        forbidden_values=forbidden_values,
        allowed_literals=allowed_literals,
        source_class=_MODEL_VISIBILITY_TRUSTED_SOURCE_CLASS,
    )


def audit_model_visible_model_authored_source_value(
    value: object,
    *,
    forbidden_values: Mapping[str, Iterable[object]] | None = None,
    allowed_literals: Iterable[object] = (),
) -> dict[str, object]:
    """Audit source text that the host proved was written by the model.

    This mode is deliberately narrower than the trusted-reference projection:
    it disables only the generic credential-*name* assignment heuristic needed
    for ordinary source such as ``token = page.get(next_page)``. Exact host
    denylist values, concrete authorization material, secret signatures, URL
    userinfo, database/environment connections, proxy endpoints, host paths,
    and prior-workspace/evaluation material remain findings.

    Callers must establish mutation provenance before selecting this mode. It
    is not suitable for bootstrap messages, assistant prose, live responses,
    or ordinary tool output; those must use :func:`audit_model_visible_value`.
    """

    return _audit_model_visible_value(
        value,
        forbidden_values=forbidden_values,
        allowed_literals=allowed_literals,
        source_class=_MODEL_VISIBILITY_MODEL_AUTHORED_SOURCE_CLASS,
    )


def _audit_model_visible_value(
    value: object,
    *,
    forbidden_values: Mapping[str, Iterable[object]] | None,
    allowed_literals: Iterable[object],
    source_class: str,
    additional_proven_contextvars: frozenset[str] = frozenset(),
) -> dict[str, object]:
    if source_class not in MODEL_VISIBILITY_SOURCE_CLASSES - {"unclassified"}:
        return _audit_from_counts(
            Counter({"scan_unavailable": 1}),
            detector_counts=Counter({"scan_unavailable": 1}),
            source_class_counts=Counter(),
            checked_chars=0,
            checked_sources=0,
        )
    text = _model_visible_text(value)
    allowed_paths = {
        literal
        for item in allowed_literals
        if (literal := _literal(item)) and _is_code_owned_absolute_path_literal(literal)
    }
    code_owned_path_text = text
    # ``allowed_literals`` grants authority only for code-owned host-path and
    # prior-evaluation representations. Mask longest values first so an
    # approved anonymous workspace/home root also covers its CLI-generated
    # skill and arg0 descendants. Credential, connection, proxy, and
    # authorization detectors always scan the original text.
    for index, literal in enumerate(
        sorted(allowed_paths, key=lambda item: (-len(item), item))
    ):
        code_owned_path_text = code_owned_path_text.replace(
            literal,
            f"[allowed-model-literal-{index}]",
        )
    counts: Counter[str] = Counter()
    detector_counts: Counter[str] = Counter()

    def record(category: str, detector: str, count: int) -> None:
        bounded = min(_MAX_REPORTED_COUNT, max(0, int(count)))
        if not bounded:
            return
        counts[category] += bounded
        detector_counts[detector] += bounded

    for category, values in (forbidden_values or {}).items():
        normalized_category = str(category).strip().casefold()
        if normalized_category not in MODEL_VISIBILITY_CATEGORIES:
            normalized_category = "scan_unavailable"
        for item in values:
            marker = _literal(item)
            if not marker or len(marker) < 4:
                continue
            if marker in allowed_paths and normalized_category in {
                "host_path",
                "prior_workspace_or_evaluation",
            }:
                continue
            record(
                normalized_category,
                "exact_forbidden_literal",
                text.count(marker),
            )

    trusted_source_patterns = (
        (
            (
                "credential_or_connection_string",
                "secret_signature",
                _SECRET_TOKEN_RE,
            ),
            ("proxy_endpoint", "proxy_endpoint", _PROXY_ENDPOINT_RE),
            ("host_path", "host_path", _HOST_PATH_RE),
        )
        if source_class == _MODEL_VISIBILITY_TRUSTED_SOURCE_CLASS
        else (
            (
                "credential_or_connection_string",
                "url_userinfo",
                _URL_USERINFO_RE,
            ),
            (
                "credential_or_connection_string",
                "secret_signature",
                _SECRET_TOKEN_RE,
            ),
            (
                "database_or_environment_connection",
                "database_dsn",
                _DATABASE_DSN_RE,
            ),
            (
                "database_or_environment_connection",
                "environment_connection",
                _ENV_CONNECTION_RE,
            ),
            ("proxy_endpoint", "proxy_endpoint", _PROXY_ENDPOINT_RE),
            ("host_path", "host_path", _HOST_PATH_RE),
            (
                "prior_workspace_or_evaluation",
                "prior_workspace_or_evaluation",
                _PRIOR_EVALUATION_RE,
            ),
        )
    )
    for category, detector, pattern in trusted_source_patterns:
        detector_text = (
            code_owned_path_text
            if detector in {"host_path", "prior_workspace_or_evaluation"}
            else text
        )
        record(
            category,
            detector,
            sum(1 for _match in pattern.finditer(detector_text)),
        )
    if source_class == _MODEL_VISIBILITY_MODEL_AUTHORED_SOURCE_CLASS:
        record(
            "credential_or_connection_string",
            "authorization_scheme",
            sum(1 for _match in _CONCRETE_AUTHORIZATION_RE.finditer(text)),
        )
    if source_class == _MODEL_VISIBILITY_STRICT_SOURCE_CLASS:
        proven_contextvars = frozenset(
            set(additional_proven_contextvars) | set(_proven_contextvar_names(value))
        )
        assignment_violations = sum(
            1
            for match in _CREDENTIAL_ASSIGNMENT_RE.finditer(text)
            if not _credential_assignment_is_model_safe(
                match,
                proven_contextvars=proven_contextvars,
            )
        )
        record(
            "credential_or_connection_string",
            "credential_assignment",
            assignment_violations,
        )
    return _audit_from_counts(
        counts,
        detector_counts=detector_counts,
        source_class_counts=Counter({source_class: 1}),
        checked_chars=len(text),
        checked_sources=1,
    )


def audit_model_visible_tree(
    root: str | Path,
    *,
    forbidden_values: Mapping[str, Iterable[object]] | None = None,
    allowed_literals: Iterable[object] = (),
) -> dict[str, object]:
    """Scan regular draft files without returning names or contents."""

    return _audit_model_visible_tree(
        root,
        forbidden_values=forbidden_values,
        allowed_literals=allowed_literals,
        source_class=_MODEL_VISIBILITY_STRICT_SOURCE_CLASS,
    )


def audit_model_visible_model_authored_source_tree(
    root: str | Path,
    *,
    forbidden_values: Mapping[str, Iterable[object]] | None = None,
    allowed_literals: Iterable[object] = (),
) -> dict[str, object]:
    """Scan a host-proven model-authored source tree without exposing paths."""

    return _audit_model_visible_tree(
        root,
        forbidden_values=forbidden_values,
        allowed_literals=allowed_literals,
        source_class=_MODEL_VISIBILITY_MODEL_AUTHORED_SOURCE_CLASS,
    )


def _audit_model_visible_tree(
    root: str | Path,
    *,
    forbidden_values: Mapping[str, Iterable[object]] | None,
    allowed_literals: Iterable[object],
    source_class: str,
) -> dict[str, object]:

    tree = Path(root)
    counts: Counter[str] = Counter()
    audits: list[Mapping[str, object]] = []
    if not tree.is_dir() or tree.is_symlink():
        counts["scan_unavailable"] += 1
        return _audit_from_counts(counts, checked_chars=0, checked_sources=0)
    try:
        paths = sorted(tree.rglob("*"))
    except OSError:
        counts["scan_unavailable"] += 1
        return _audit_from_counts(counts, checked_chars=0, checked_sources=0)
    for path in paths:
        if path.is_symlink():
            counts["scan_unavailable"] += 1
            continue
        if not path.is_file():
            continue
        try:
            text = path.read_bytes().decode("utf-8", "replace")
        except OSError:
            counts["scan_unavailable"] += 1
            continue
        audits.append(
            _audit_model_visible_value(
                text,
                forbidden_values=forbidden_values,
                allowed_literals=allowed_literals,
                source_class=source_class,
            )
        )
    return merge_model_visibility_audits(
        _audit_from_counts(counts, checked_chars=0, checked_sources=0),
        *audits,
    )


def _model_visible_text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return str(value)


def _is_code_owned_absolute_path_literal(value: str) -> bool:
    """Accept only scoped absolute paths as code-owned path exemptions."""

    if not value or any(character in value for character in "\x00\r\n"):
        return False
    if value.startswith("/"):
        return len(value) > 1 and not value.startswith("//")
    if re.match(r"(?i)^[a-z]:[\\/][^\\/]", value):
        return True
    return bool(re.match(r"^\\\\[^\\]+\\[^\\]+", value))
