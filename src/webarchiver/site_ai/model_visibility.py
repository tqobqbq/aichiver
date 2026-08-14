"""Fail-closed audits for text that is entering or leaving an LLM boundary.

The audit never returns matched text, paths, endpoints, identifiers, or
credentials.  Callers may therefore persist the result in ordinary telemetry.
Ordinary target HTTP(S) URLs are intentionally allowed; only userinfo, proxy
endpoints, connection material, and host/evaluation paths are findings.
"""

from __future__ import annotations

import ast
import json
import os
import re
import warnings
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from uuid import UUID

MODEL_VISIBILITY_AUDIT_PROFILE = "webarchiver-model-visibility-audit-v2"
MODEL_VISIBILITY_CATEGORIES = frozenset(
    {
        "credential_or_connection_string",
        "database_or_environment_connection",
        "host_path",
        "prior_workspace_or_evaluation",
        "proxy_endpoint",
        "scan_unavailable",
    }
)
MODEL_VISIBILITY_DETECTORS = frozenset(
    {
        "authorization_scheme",
        "credential_assignment",
        "database_dsn",
        "environment_connection",
        "exact_forbidden_literal",
        "host_path",
        "prior_workspace_or_evaluation",
        "proxy_endpoint",
        "scan_unavailable",
        "secret_signature",
        "unclassified",
        "url_userinfo",
    }
)
MODEL_VISIBILITY_SOURCE_CLASSES = frozenset(
    {
        "model_authored_source",
        "strict",
        "trusted_source",
        "unclassified",
    }
)
_MODEL_VISIBILITY_STRICT_SOURCE_CLASS = "strict"
_MODEL_VISIBILITY_TRUSTED_SOURCE_CLASS = "trusted_source"
_MODEL_VISIBILITY_MODEL_AUTHORED_SOURCE_CLASS = "model_authored_source"
_MAX_REPORTED_COUNT = 10_000
MODEL_VISIBLE_SOURCE_TOOL_NAMES = frozenset(
    {
        "list_reference_files",
        "read_draft_files",
        "read_reference_file",
        "search_reference_files",
    }
)
MODEL_VISIBLE_MODEL_AUTHORED_SOURCE_TOOL_NAMES = frozenset(
    {
        "patch_draft_files",
        "write_draft_files",
    }
)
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
_JS_TEMPLATE_LITERAL_RE = re.compile(
    r"(?s)(?:^|[;\n])\s*(?:const|let|var)\s+[A-Za-z_$][A-Za-z0-9_$]*"
    r"\s*=\s*(?:String[.]raw)?`(?P<body>(?:\\.|[^`])*)`"
)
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
_PROXY_CONTROL_VALUE_RE = re.compile(
    r"(?i)^(?:0|1|true|false|yes|no|on|off|enabled|disabled)$"
)
_NON_CREDENTIAL_TOKEN_CONTROL_NAMES = frozenset(
    {
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS",
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS",
    }
)
_HOST_PATH_RE = re.compile(r"""(?ix)
    (?:
        /(?:root/projects|workspace|workspaces)/[^\s'"<>]+|
        /root/[.](?:agents|codex|nvm)(?:/[^\s'"<>]+)?|
        /home/[^/\s'"<>]+/[.](?:agents|codex|nvm)(?:/[^\s'"<>]+)?|
        [a-z]:\\(?:users|workspace|workspaces)\\[^\s'"<>]+|
        /tmp/[^\s'"<>]*(?:report|run)\.json\b|
        /[^\s'"<>]*(?:evaluation|webarchiver)[.]sqlite3?\b
    )
    """)
_PRIOR_EVALUATION_RE = re.compile(r"""(?ix)
    (?:
        [./\\](?:webarchiver-site-ai-runtime|site-ai-codex-eval)(?:[/\\]|\b)|
        \.webarchiver-site-ai-runtime(?:[/\\]|\b)|
        \bevaluation[_-]?id\b\s*(?:=|:)\s*["']?[a-z0-9_.-]{4,}|
        \bwa-siteai-[a-z0-9_.-]{8,}
    )
    """)


def _credential_assignment_has_terminal_boundary(text: str, end: int) -> bool:
    cursor = end
    while cursor < len(text) and text[cursor] in " \t":
        cursor += 1
    # This operates on a raw untrusted body leaf, never on the JSON envelope
    # used by the whole-value audit.  Keep the proof deliberately smaller than
    # a language parser: line breaks may continue expressions, ``&``/``#``/``>``
    # are format- or language-dependent, and comma/parenthesis can be operators.
    return cursor == len(text) or text[cursor] == ";"


class ModelVisibleLeakageError(RuntimeError):
    """A model boundary contained forbidden material; message is value-free."""

    def __init__(self, source: str, audit: Mapping[str, object]) -> None:
        self.source = _safe_source(source)
        self.audit = _audit_copy(audit)
        categories = self.audit.get("category_counts")
        category_names = (
            ",".join(sorted(str(key) for key in categories))
            if isinstance(categories, Mapping)
            else "unknown"
        )
        super().__init__(
            "model-visible leakage gate failed: "
            f"source={self.source}; categories={category_names}"
        )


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


def audit_codex_rollout(
    codex_home: str | Path | None,
    session_id: object,
    *,
    forbidden_values: Mapping[str, Iterable[object]] | None = None,
    allowed_literals: Iterable[object] = (),
    required: bool = False,
) -> dict[str, object]:
    """Scan every actual conversation item in one isolated Codex rollout.

    ``response_item`` is the canonical model conversation boundary.  It
    includes CLI-injected system/developer/user bootstrap messages as well as
    assistant calls and tool results, so all roles must be audited.  Sibling
    ``session_meta``, ``world_state``, and ``turn_context`` rows are internal
    recorder state, not additional messages; auditing them would report paths
    that were never sent unless they also occur in a ``response_item``.

    A successful host ``mcp_tool_call_end`` record may additionally prove the
    schema-declared source leaves of a draft write/patch. Only those leaves use
    the model-authored-source scan; the surrounding call and every other role
    or tool result remain strict. Missing provenance therefore fails closed to
    the strict path.
    """

    raw_session_id = str(session_id or "").strip().casefold()
    if not raw_session_id:
        # No session means the model process never started, so there is no
        # conversation boundary to prove or audit unless a completed provider
        # attempt claims that a model ran.
        counts = Counter({"scan_unavailable": 1}) if required else Counter()
        return _audit_from_counts(counts, checked_chars=0, checked_sources=0)
    try:
        normalized_session_id = str(UUID(raw_session_id))
    except (ValueError, AttributeError):
        return _audit_from_counts(
            Counter({"scan_unavailable": 1}),
            checked_chars=0,
            checked_sources=0,
        )
    if raw_session_id != normalized_session_id:
        return _audit_from_counts(
            Counter({"scan_unavailable": 1}),
            checked_chars=0,
            checked_sources=0,
        )
    if codex_home is None:
        return _audit_from_counts(
            Counter({"scan_unavailable": 1}),
            checked_chars=0,
            checked_sources=0,
        )
    try:
        sessions_root = (Path(codex_home).expanduser() / "sessions").resolve(
            strict=False
        )
    except (OSError, RuntimeError, TypeError, ValueError):
        return _audit_from_counts(
            Counter({"scan_unavailable": 1}),
            checked_chars=0,
            checked_sources=0,
        )
    if not sessions_root.is_dir():
        return _audit_from_counts(
            Counter({"scan_unavailable": 1}),
            checked_chars=0,
            checked_sources=0,
        )
    candidates: list[Path] = []
    try:
        for candidate in sessions_root.rglob(f"*-{normalized_session_id}.jsonl"):
            if candidate.is_symlink():
                continue
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(sessions_root)
            if resolved.is_file():
                candidates.append(resolved)
    except (OSError, ValueError):
        return _audit_from_counts(
            Counter({"scan_unavailable": 1}),
            checked_chars=0,
            checked_sources=0,
        )
    if len(candidates) > 1:
        return _audit_from_counts(
            Counter({"scan_unavailable": 1}),
            checked_chars=0,
            checked_sources=0,
        )
    if not candidates:
        return _audit_from_counts(
            Counter({"scan_unavailable": 1}),
            checked_chars=0,
            checked_sources=0,
        )

    visible_items: list[object] = []
    trusted_source_items: list[object] = []
    model_authored_source_items: list[object] = []
    precomputed_audits: list[Mapping[str, object]] = []
    events: list[object] = []
    response_item_count = 0
    counts: Counter[str] = Counter()
    try:
        with candidates[0].open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    counts["scan_unavailable"] += 1
                    continue
                if not isinstance(event, Mapping):
                    counts["scan_unavailable"] += 1
                    continue
                events.append(event)
    except (OSError, UnicodeError):
        counts["scan_unavailable"] += 1
    result_provenance = _rollout_mcp_result_provenance(events)
    mutation_provenance = _rollout_model_authored_source_invocations(events)
    for event_index, event in enumerate(events):
        if event.get("type") != "response_item":
            continue
        response_item_count += 1
        payload = _rollout_model_visible_payload(event.get("payload"))
        mutation_invocations = mutation_provenance.get(event_index, ())
        if mutation_invocations and isinstance(payload, Mapping):
            source_values: list[str] = []
            strict_argument_projections: list[object] = []
            for tool, arguments in mutation_invocations:
                sources, strict_arguments = _split_model_authored_source_arguments(
                    tool,
                    arguments,
                )
                source_values.extend(sources)
                strict_argument_projections.append(strict_arguments)
            if source_values:
                envelope = dict(payload)
                raw_input = envelope.pop("input", None)
                visible_items.append(envelope)
                visible_items.extend(strict_argument_projections)
                if isinstance(raw_input, str):
                    precomputed_audits.append(
                        _audit_strict_text_with_source_assignment_exemptions(
                            raw_input,
                            source_values,
                            forbidden_values=forbidden_values,
                            allowed_literals=allowed_literals,
                        )
                    )
                elif raw_input is not None:
                    visible_items.append(raw_input)
                model_authored_source_items.extend(source_values)
                continue
        if _payload_type(payload) == "custom_tool_call_output":
            strict, trusted, structured = _split_rollout_custom_output(
                payload,
                result_provenance=result_provenance,
            )
            if structured:
                visible_items.extend(strict)
                trusted_source_items.extend(trusted)
                continue
        visible_items.append(payload)
    if response_item_count == 0:
        counts["scan_unavailable"] += 1
        return _audit_from_counts(
            counts,
            checked_chars=0,
            checked_sources=0,
        )
    audits: list[Mapping[str, object]] = list(precomputed_audits)
    if visible_items:
        audits.append(
            _audit_model_visible_value(
                visible_items,
                forbidden_values=forbidden_values,
                allowed_literals=allowed_literals,
                source_class=_MODEL_VISIBILITY_STRICT_SOURCE_CLASS,
                additional_proven_contextvars=_proven_contextvar_names(
                    trusted_source_items
                ),
            )
        )
    if trusted_source_items:
        audits.append(
            audit_model_visible_source_value(
                trusted_source_items,
                forbidden_values=forbidden_values,
                allowed_literals=allowed_literals,
            )
        )
    if model_authored_source_items:
        audits.append(
            audit_model_visible_model_authored_source_value(
                model_authored_source_items,
                forbidden_values=forbidden_values,
                allowed_literals=allowed_literals,
            )
        )
    return merge_model_visibility_audits(
        _audit_from_counts(counts, checked_chars=0, checked_sources=0),
        *audits,
    )


_ROLLOUT_INTERNAL_PAYLOAD_KEYS = frozenset(
    {
        # Provider bookkeeping is stored beside the conversation item but is
        # not part of the item supplied to the model.
        "internal_chat_message_metadata_passthrough",
        # Reasoning ciphertext is an at-rest provider representation.  A
        # plaintext summary, when present, remains audited.
        "encrypted_content",
    }
)


def _rollout_model_visible_payload(value: object) -> object:
    """Remove only documented recorder-only fields from a response item."""

    if isinstance(value, Mapping):
        return {
            str(key): _rollout_model_visible_payload(item)
            for key, item in value.items()
            if str(key) not in _ROLLOUT_INTERNAL_PAYLOAD_KEYS
        }
    if isinstance(value, list):
        return [_rollout_model_visible_payload(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_rollout_model_visible_payload(item) for item in value)
    return value


def _payload_type(value: object) -> str:
    return str(value.get("type") or "") if isinstance(value, Mapping) else ""


def _payload_call_id(value: object) -> str:
    return str(value.get("call_id") or "") if isinstance(value, Mapping) else ""


def _mcp_invocation_tool_and_arguments(
    invocation: object,
) -> tuple[str, Mapping[str, object]] | None:
    """Return one host-recorded Webarchiver MCP invocation, value-free on fail."""

    if not isinstance(invocation, Mapping):
        return None
    tool = _recorded_webarchiver_tool_name(
        invocation,
        allowed_names=MODEL_VISIBLE_MODEL_AUTHORED_SOURCE_TOOL_NAMES,
    )
    if not tool:
        return None
    arguments = invocation.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError:
            return None
    if not isinstance(arguments, Mapping):
        return None
    return tool, arguments


def _recorded_webarchiver_tool_name(
    invocation: Mapping[str, object],
    *,
    allowed_names: frozenset[str],
) -> str:
    """Resolve only an invocation owned by the isolated Webarchiver MCP."""

    server = str(invocation.get("server") or "").strip()
    if server and server != "webarchiver":
        return ""
    raw_tool = str(invocation.get("tool") or "").strip()
    for name in allowed_names:
        if raw_tool == name:
            # Current Codex recorder rows omit ``server`` for the single MCP
            # configured in the isolated CODEX_HOME.  Exact unqualified names
            # remain compatible with that host-proven surface.
            return name
        if raw_tool == f"mcp__webarchiver__{name}":
            return name
    return ""


def _split_model_authored_source_arguments(
    tool: str,
    arguments: Mapping[str, object],
) -> tuple[tuple[str, ...], dict[object, object]]:
    """Split schema-declared source leaves from strict invocation metadata."""

    files = arguments.get("files")
    if not isinstance(files, list):
        return (), dict(arguments)
    selected: list[str] = []
    projected_files: list[object] = []
    for item in files:
        if not isinstance(item, Mapping):
            projected_files.append(item)
            continue
        projected_item: dict[object, object] = dict(item)
        if tool == "write_draft_files":
            content = item.get("content")
            if isinstance(content, str) and content:
                selected.append(content)
                projected_item.pop("content", None)
            projected_files.append(projected_item)
            continue
        if tool != "patch_draft_files":
            projected_files.append(projected_item)
            continue
        replacements = item.get("replacements")
        if not isinstance(replacements, list):
            projected_files.append(projected_item)
            continue
        projected_replacements: list[object] = []
        for replacement in replacements:
            if not isinstance(replacement, Mapping):
                projected_replacements.append(replacement)
                continue
            projected_replacement: dict[object, object] = dict(replacement)
            for key in ("old", "new"):
                fragment = replacement.get(key)
                if isinstance(fragment, str) and fragment:
                    selected.append(fragment)
                    projected_replacement.pop(key, None)
            projected_replacements.append(projected_replacement)
        projected_item["replacements"] = projected_replacements
        projected_files.append(projected_item)
    projection: dict[object, object] = dict(arguments)
    projection["files"] = projected_files
    return tuple(selected), projection


def _rollout_model_authored_source_invocations(
    events: Iterable[object],
) -> dict[int, tuple[tuple[str, Mapping[str, object]], ...]]:
    """Bind host-recorded mutation completions to their enclosing call.

    A rejected write still contains model-authored source in its invocation
    arguments.  The host-owned ``mcp_tool_call_end`` record proves that those
    schema leaves came from the Webarchiver mutation call regardless of
    whether the broker returned ``Ok`` or ``Err``.  Results are not included
    in this provenance and remain strict at the model-visible output boundary.
    """

    proven: dict[int, list[tuple[str, Mapping[str, object]]]] = {}
    active_event_index: int | None = None
    active_call_id = ""
    for event_index, event in enumerate(events):
        if not isinstance(event, Mapping):
            continue
        if event.get("type") == "response_item":
            payload = event.get("payload")
            if _payload_type(payload) == "custom_tool_call":
                active_event_index = None
                active_call_id = ""
                if (
                    isinstance(payload, Mapping)
                    and str(payload.get("name") or "") == "exec"
                    and _payload_call_id(payload)
                ):
                    active_event_index = event_index
                    active_call_id = _payload_call_id(payload)
                continue
            if (
                _payload_type(payload) == "custom_tool_call_output"
                and _payload_call_id(payload) == active_call_id
            ):
                active_event_index = None
                active_call_id = ""
            continue
        if event.get("type") != "event_msg" or active_event_index is None:
            continue
        payload = event.get("payload")
        if (
            not isinstance(payload, Mapping)
            or payload.get("type") != "mcp_tool_call_end"
        ):
            continue
        result = payload.get("result")
        if not isinstance(result, Mapping) or ("Ok" in result) == ("Err" in result):
            continue
        invocation = _mcp_invocation_tool_and_arguments(payload.get("invocation"))
        if invocation is not None:
            proven.setdefault(active_event_index, []).append(invocation)
    return {index: tuple(items) for index, items in proven.items()}


def _model_authored_source_representations(source: str) -> tuple[str, ...]:
    encoded = json.dumps(source, ensure_ascii=False)[1:-1]
    ascii_encoded = json.dumps(source, ensure_ascii=True)[1:-1]
    single_quoted_encoded = (
        source.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    return tuple(
        representation
        for representation in dict.fromkeys(
            (source, encoded, ascii_encoded, single_quoted_encoded)
        )
        if representation
    )


def _audit_strict_text_with_source_assignment_exemptions(
    text: str,
    source_values: Iterable[str],
    *,
    forbidden_values: Mapping[str, Iterable[object]] | None,
    allowed_literals: Iterable[object],
) -> dict[str, object]:
    """Keep a raw call strict except proven source-only assignment findings."""

    audit = _audit_model_visible_value(
        text,
        forbidden_values=forbidden_values,
        allowed_literals=allowed_literals,
        source_class=_MODEL_VISIBILITY_STRICT_SOURCE_CLASS,
    )
    source_occurrences = Counter(str(item) for item in source_values if item)
    exemption_count = 0
    for source, structured_occurrences in source_occurrences.items():
        represented_occurrences = max(
            (
                text.count(representation)
                for representation in _model_authored_source_representations(source)
            ),
            default=0,
        )
        if not represented_occurrences:
            continue
        source_audit = _audit_model_visible_value(
            source,
            forbidden_values=None,
            allowed_literals=(),
            source_class=_MODEL_VISIBILITY_STRICT_SOURCE_CLASS,
        )
        per_source = _detector_counts(source_audit).get(
            "credential_assignment",
            0,
        )
        exemption_count += per_source * min(
            represented_occurrences,
            structured_occurrences,
        )
    return _remove_credential_assignment_findings(audit, exemption_count)


def _remove_credential_assignment_findings(
    audit: Mapping[str, object],
    exemption_count: int,
) -> dict[str, object]:
    categories = _category_counts(audit)
    detectors = _detector_counts(audit)
    removed = min(
        max(0, int(exemption_count)),
        detectors.get("credential_assignment", 0),
        categories.get("credential_or_connection_string", 0),
    )
    if not removed:
        return _audit_copy(audit)
    detectors["credential_assignment"] -= removed
    categories["credential_or_connection_string"] -= removed
    return _audit_from_counts(
        categories,
        detector_counts=detectors,
        source_class_counts=_source_class_counts(audit),
        checked_chars=_non_negative_int(audit.get("checked_chars")),
        checked_sources=_non_negative_int(audit.get("checked_sources")),
    )


def _stable_json_fingerprint(value: object) -> str | None:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError):
        return None


def _rollout_mcp_result_provenance(
    events: Iterable[object],
) -> dict[str, frozenset[bool]]:
    """Index exact host-recorded MCP results by their model-visible value.

    Unified ``exec`` batches several MCP calls into one outer output item. The
    host's ``mcp_tool_call_end`` records are the only trustworthy way to split
    that batch; custom-tool input alone is model-authored and cannot grant a
    trusted-source exemption.
    """

    statuses: dict[str, set[bool]] = {}
    for event in events:
        if not isinstance(event, Mapping) or event.get("type") != "event_msg":
            continue
        payload = event.get("payload")
        if (
            not isinstance(payload, Mapping)
            or payload.get("type") != "mcp_tool_call_end"
        ):
            continue
        invocation = payload.get("invocation")
        result = payload.get("result")
        if not isinstance(invocation, Mapping) or not isinstance(result, Mapping):
            continue
        for key in ("Ok", "Err"):
            if key not in result:
                continue
            fingerprint = _stable_json_fingerprint(result[key])
            if fingerprint is not None:
                statuses.setdefault(fingerprint, set()).add(
                    key == "Ok"
                    and bool(
                        _recorded_webarchiver_tool_name(
                            invocation,
                            allowed_names=MODEL_VISIBLE_SOURCE_TOOL_NAMES,
                        )
                    )
                )
            break
    return {fingerprint: frozenset(values) for fingerprint, values in statuses.items()}


def _split_rollout_custom_output(
    payload: Mapping[str, object],
    *,
    result_provenance: Mapping[str, frozenset[bool]],
) -> tuple[list[object], list[object], bool]:
    """Split a composite ``exec`` result into strict/source-audited values.

    The unified ``exec`` wire returns one output block per batched MCP call: a
    non-JSON preamble block (``"Script completed ..."``) plus one JSON block per
    call, each carrying a single result object. A simpler shape instead carries
    one JSON block whose text is a list of results. Both are recognized here so
    host-proven reference reads keep their trusted-source exemption regardless of
    batching. The final boolean says whether any structured host result was
    recognized; if it is false, callers audit the whole output strictly. Every
    block whose text is not decodable JSON, and every nested result without a
    unique all-trusted host provenance, stays strict (fail closed).
    """

    output = payload.get("output")
    if not isinstance(output, list):
        return [], [], False
    nested: list[object] = []
    wrapper_blocks: list[object] = []
    recognized = False
    for block in output:
        decoded: object | None = None
        if isinstance(block, Mapping):
            text = block.get("text")
            if isinstance(text, str):
                try:
                    decoded = json.loads(text)
                except json.JSONDecodeError:
                    decoded = None
        if isinstance(decoded, list):
            nested.extend(decoded)
            recognized = True
            continue
        if isinstance(decoded, Mapping):
            nested.append(decoded)
            recognized = True
            continue
        wrapper_blocks.append(block)
    if not recognized:
        return [], [], False

    strict: list[object] = []
    trusted: list[object] = []
    for item in nested:
        fingerprint = _stable_json_fingerprint(item)
        statuses = result_provenance.get(fingerprint or "", frozenset())
        # Only a unique all-trusted provenance class earns the relaxed source
        # scan. Unknown or mixed provenance remains strict.
        if statuses == frozenset({True}):
            trusted.append(item)
        else:
            strict.append(item)
    if wrapper_blocks:
        wrapper = dict(payload)
        wrapper["output"] = wrapper_blocks
        strict.append(wrapper)
    return strict, trusted, True


def audit_codex_jsonl_model_visible_output(
    stdout: object,
    *,
    forbidden_values: Mapping[str, Iterable[object]] | None = None,
    allowed_literals: Iterable[object] = (),
) -> dict[str, object]:
    """Audit model-visible values in ``codex exec --json`` output.

    The JSONL stream is a user-facing projection of the conversation, not the
    conversation itself.  In particular, ``file_change`` items are synthesized
    from Codex's ``patch_apply_end`` observer event and contain canonical host
    paths even when the model supplied a draft-relative patch.  Those path
    fields are neither returned to the model nor present in the canonical
    rollout ``response_item`` records, which are audited separately by
    :func:`audit_codex_rollout`.

    Agent messages and the substantive portions of command/tool items remain
    fully audited.  Malformed non-JSON lines are audited verbatim so a broken
    stream cannot bypass the boundary.
    """

    visible_items: list[object] = []
    trusted_source_items: list[object] = []
    model_authored_source_items: list[object] = []
    precomputed_audits: list[Mapping[str, object]] = []
    for line in _model_visible_text(stdout).splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            visible_items.append(line)
            continue
        if not isinstance(event, Mapping):
            visible_items.append(event)
            continue
        if event.get("type") in {"error", "turn.failed"}:
            visible_items.append(
                _selected_mapping_values(
                    event,
                    ("error", "message", "details"),
                )
            )
            continue
        if event.get("type") != "item.completed":
            continue
        item = event.get("item")
        if not isinstance(item, Mapping):
            continue
        item_type = str(item.get("type") or "")
        if item_type == "agent_message":
            visible_items.append(_selected_mapping_values(item, ("text", "content")))
            continue
        if item_type == "file_change":
            # ``changes[*].path`` is CLI observer metadata.  Patch arguments
            # and the actual custom-tool result live in rollout response items
            # and are therefore still covered by ``audit_codex_rollout``.
            visible_items.append(
                _selected_mapping_values(
                    item,
                    ("error", "message", "stdout", "stderr"),
                )
            )
            continue
        selected = _selected_mapping_values(
            item,
            (
                "arguments",
                "input",
                "result",
                "output",
                "content",
                "error",
                "message",
                "text",
                "command",
                "cmd",
                "aggregated_output",
                "stdout",
                "stderr",
            ),
        )
        mutation_invocation = (
            _model_authored_source_mcp_item(item)
            if item_type == "mcp_tool_call"
            else None
        )
        if mutation_invocation is not None:
            tool, arguments = mutation_invocation
            source_values, strict_arguments = _split_model_authored_source_arguments(
                tool, arguments
            )
            if source_values:
                model_authored_source_items.extend(source_values)
                strict_selected = _mcp_item_strict_projection(
                    item,
                    selected,
                    strict_arguments,
                )
                raw_input = strict_selected.pop("input", None)
                if isinstance(raw_input, str):
                    precomputed_audits.append(
                        _audit_strict_text_with_source_assignment_exemptions(
                            raw_input,
                            source_values,
                            forbidden_values=forbidden_values,
                            allowed_literals=allowed_literals,
                        )
                    )
                elif raw_input is not None:
                    visible_items.append(raw_input)
                visible_items.append(strict_selected)
            else:
                visible_items.append(selected)
        elif (
            item_type == "mcp_tool_call"
            and _mcp_item_succeeded(item)
            and _is_trusted_reference_mcp_item(item)
        ):
            strict_selected = dict(selected)
            trusted_result = strict_selected.pop("result", None)
            visible_items.append(strict_selected)
            if trusted_result is not None:
                trusted_source_items.append(trusted_result)
        else:
            visible_items.append(selected)
    audits = [
        *precomputed_audits,
        _audit_model_visible_value(
            visible_items,
            forbidden_values=forbidden_values,
            allowed_literals=allowed_literals,
            source_class=_MODEL_VISIBILITY_STRICT_SOURCE_CLASS,
            additional_proven_contextvars=_proven_contextvar_names(
                trusted_source_items
            ),
        ),
    ]
    if trusted_source_items:
        audits.append(
            audit_model_visible_source_value(
                trusted_source_items,
                forbidden_values=forbidden_values,
                allowed_literals=allowed_literals,
            )
        )
    if model_authored_source_items:
        audits.append(
            audit_model_visible_model_authored_source_value(
                model_authored_source_items,
                forbidden_values=forbidden_values,
                allowed_literals=allowed_literals,
            )
        )
    return merge_model_visibility_audits(*audits)


def _is_trusted_reference_mcp_item(item: Mapping[str, object]) -> bool:
    for key in ("name", "tool"):
        raw_name = str(item.get(key) or "")
        if _recorded_webarchiver_tool_name(
            {
                "server": item.get("server"),
                "tool": raw_name,
            },
            allowed_names=MODEL_VISIBLE_SOURCE_TOOL_NAMES,
        ):
            return True
    dispatcher = str(item.get("tool") or item.get("name") or "")
    if dispatcher != "call_tool":
        return False
    arguments = item.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError:
            return False
    if not isinstance(arguments, Mapping):
        return False
    return bool(
        _recorded_webarchiver_tool_name(
            {
                "server": item.get("server"),
                "tool": arguments.get("name"),
            },
            allowed_names=MODEL_VISIBLE_SOURCE_TOOL_NAMES,
        )
    )


def _model_authored_source_mcp_item(
    item: Mapping[str, object],
) -> tuple[str, Mapping[str, object]] | None:
    """Resolve a completed CLI MCP item to an actual mutation invocation."""

    direct_names: set[str] = set()
    claimed_direct = False
    for key in ("name", "tool"):
        raw_tool = str(item.get(key) or "").strip()
        if not raw_tool or raw_tool == "call_tool":
            continue
        claimed_direct = True
        resolved = _recorded_webarchiver_tool_name(
            {"server": item.get("server"), "tool": raw_tool},
            allowed_names=MODEL_VISIBLE_MODEL_AUTHORED_SOURCE_TOOL_NAMES,
        )
        if not resolved:
            return None
        direct_names.add(resolved)
    if claimed_direct:
        if len(direct_names) != 1:
            return None
        return _mcp_invocation_tool_and_arguments(
            {
                "server": item.get("server"),
                "tool": next(iter(direct_names)),
                "arguments": item.get("arguments"),
            }
        )
    dispatcher = str(item.get("tool") or item.get("name") or "")
    if dispatcher != "call_tool":
        return None
    arguments = item.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError:
            return None
    if not isinstance(arguments, Mapping):
        return None
    return _mcp_invocation_tool_and_arguments(
        {
            "server": item.get("server"),
            "tool": arguments.get("name"),
            "arguments": arguments.get("arguments"),
        }
    )


def _mcp_item_succeeded(item: Mapping[str, object]) -> bool:
    """Require a completed CLI MCP result without any failure evidence."""

    status = str(item.get("status") or "").strip().casefold()
    if status in {"cancelled", "canceled", "error", "failed", "rejected"}:
        return False
    if item.get("error") not in (None, "", False, {}, []):
        return False
    if "result" not in item or item.get("result") is None:
        return False
    result = item.get("result")
    if isinstance(result, Mapping):
        if result.get("isError") is True:
            return False
        result_status = str(result.get("status") or "").strip().casefold()
        if result_status in {
            "cancelled",
            "canceled",
            "error",
            "failed",
            "rejected",
        }:
            return False
        if result.get("success") is False:
            return False
        if result.get("error") not in (None, "", False, {}, []):
            return False
        if "Err" in result and "Ok" not in result:
            return False
    return True


def _mcp_item_strict_projection(
    item: Mapping[str, object],
    selected: Mapping[str, object],
    strict_arguments: Mapping[object, object],
) -> dict[str, object]:
    """Replace only the structured argument field with its strict metadata."""

    projection = dict(selected)
    if "arguments" not in projection:
        return projection
    dispatcher = str(item.get("tool") or item.get("name") or "")
    if dispatcher != "call_tool":
        projection["arguments"] = dict(strict_arguments)
        return projection
    outer_arguments = item.get("arguments")
    if isinstance(outer_arguments, str):
        try:
            outer_arguments = json.loads(outer_arguments)
        except json.JSONDecodeError:
            outer_arguments = None
    if not isinstance(outer_arguments, Mapping):
        return projection
    projected_outer = dict(outer_arguments)
    projected_outer["arguments"] = dict(strict_arguments)
    projection["arguments"] = projected_outer
    return projection


def _selected_mapping_values(
    value: Mapping[str, object],
    keys: Iterable[str],
) -> dict[str, object]:
    return {key: value[key] for key in keys if key in value}


def merge_model_visibility_audits(
    *audits: Mapping[str, object],
) -> dict[str, object]:
    counts: Counter[str] = Counter()
    detector_counts: Counter[str] = Counter()
    source_class_counts: Counter[str] = Counter()
    checked_chars = 0
    checked_sources = 0
    for audit in audits:
        normalized = _audit_copy(audit)
        counts.update(_category_counts(normalized))
        detector_counts.update(_detector_counts(normalized))
        source_class_counts.update(_source_class_counts(normalized))
        checked_chars += _non_negative_int(normalized.get("checked_chars"))
        checked_sources += _non_negative_int(normalized.get("checked_sources"))
    return _audit_from_counts(
        counts,
        detector_counts=detector_counts,
        source_class_counts=source_class_counts,
        checked_chars=checked_chars,
        checked_sources=checked_sources,
    )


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
            # Feature switches such as WEBARCHIVER_PROXY_POOL_ENABLED=true are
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


def _model_visible_text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return str(value)


def _literal(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace").strip()
    return str(value or "").strip()


def _is_code_owned_absolute_path_literal(value: str) -> bool:
    """Accept only scoped absolute paths as code-owned path exemptions."""

    if not value or any(character in value for character in "\x00\r\n"):
        return False
    if value.startswith("/"):
        return len(value) > 1 and not value.startswith("//")
    if re.match(r"(?i)^[a-z]:[\\/][^\\/]", value):
        return True
    return bool(re.match(r"^\\\\[^\\]+\\[^\\]+", value))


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


def _proven_contextvar_names(value: object) -> frozenset[str]:
    """Prove receivers across full source units visible in one audit value."""

    proven: set[str] = set()
    rebound: set[str] = set()
    for text in _iter_text_leaves(value):
        for source in _python_source_units(text):
            bindings, other_assignments = _python_contextvar_bindings(source)
            proven.update(bindings)
            rebound.update(other_assignments)
    return frozenset(proven - rebound)


def _proven_contextvar_reset_assignment_count(value: object) -> int:
    """Count reset handles whose receiver is a uniquely bound ContextVar."""

    return sum(
        _python_contextvar_reset_assignment_count(source)
        for text in _iter_text_leaves(value)
        for source in _python_source_units(text)
    )


def _iter_text_leaves(value: object) -> Iterable[str]:
    yield from _iter_text_leaves_bounded(value, json_depth=0)


def _iter_text_leaves_bounded(
    value: object,
    *,
    json_depth: int,
) -> Iterable[str]:
    if isinstance(value, bytes):
        yield from _iter_text_leaves_bounded(
            value.decode("utf-8", "replace"),
            json_depth=json_depth,
        )
        return
    if isinstance(value, str):
        yield value
        if json_depth >= 2:
            return
        candidates = [value.strip()]
        first = value.find("{")
        last = value.rfind("}")
        if first >= 0 and last > first:
            candidates.append(value[first : last + 1])
        for candidate in candidates:
            try:
                decoded = json.loads(candidate)
            except (json.JSONDecodeError, TypeError, ValueError):
                continue
            if isinstance(decoded, (Mapping, list, tuple)):
                yield from _iter_text_leaves_bounded(
                    decoded,
                    json_depth=json_depth + 1,
                )
                break
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            yield from _iter_text_leaves_bounded(
                key,
                json_depth=json_depth,
            )
            yield from _iter_text_leaves_bounded(
                item,
                json_depth=json_depth,
            )
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_text_leaves_bounded(
                item,
                json_depth=json_depth,
            )


def _python_source_units(text: str) -> Iterable[str]:
    """Yield complete Python units or a syntactically closed leading prefix."""

    candidates = [text]
    candidates.extend(
        match.group("body") for match in _JS_TEMPLATE_LITERAL_RE.finditer(text)
    )
    seen: set[str] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        parsed = _parseable_python_prefix(candidate)
        if parsed is not None:
            yield parsed


def _parseable_python_prefix(source: str) -> str | None:
    """Recover declarations from a bounded draft chunk ending mid-statement."""

    candidate = source
    for _attempt in range(32):
        try:
            _parse_python(candidate)
        except SyntaxError as exc:
            if exc.lineno is None or exc.lineno <= 1:
                return None
            lines = candidate.splitlines(keepends=True)
            end = min(len(lines), exc.lineno - 1)
            shortened = "".join(lines[:end]).rstrip()
            if not shortened or len(shortened) >= len(candidate):
                return None
            candidate = shortened
            continue
        except ValueError:
            return None
        return candidate
    return None


def _parse_python(source: str) -> ast.Module:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        return ast.parse(source)


def _python_contextvar_reset_assignment_count(source: str) -> int:
    tree = _parse_python(source)
    contextvars, _rebound = _python_contextvar_bindings(source)
    count = 0
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        assigned_value = node.value
        if not (
            isinstance(assigned_value, ast.Call)
            and isinstance(assigned_value.func, ast.Attribute)
            and assigned_value.func.attr == "set"
            and isinstance(assigned_value.func.value, ast.Name)
            and assigned_value.func.value.id in contextvars
        ):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if not any(_credential_assignment_target(target) for target in targets):
            continue
        segment = ast.get_source_segment(source, node)
        if not isinstance(segment, str):
            continue
        matches = list(_CREDENTIAL_ASSIGNMENT_RE.finditer(segment))
        if any(not _credential_assignment_is_model_safe(match) for match in matches):
            count += 1
    return count


def _python_contextvar_bindings(source: str) -> tuple[set[str], set[str]]:
    tree = _parse_python(source)
    module_aliases = {"contextvars"}
    constructor_aliases = {"ContextVar"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "contextvars":
                    module_aliases.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module == "contextvars":
            for alias in node.names:
                if alias.name == "ContextVar":
                    constructor_aliases.add(alias.asname or alias.name)

    stored_names: Counter[str] = Counter(
        node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
    )
    contextvars: set[str] = set()
    rebound: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        assigned_value = node.value
        function = assigned_value.func if isinstance(assigned_value, ast.Call) else None
        is_constructor = (
            isinstance(function, ast.Name) and function.id in constructor_aliases
        ) or (
            isinstance(function, ast.Attribute)
            and function.attr == "ContextVar"
            and isinstance(function.value, ast.Name)
            and function.value.id in module_aliases
        )
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            if not isinstance(target, ast.Name):
                continue
            if is_constructor and stored_names[target.id] == 1:
                contextvars.add(target.id)
            elif not is_constructor:
                rebound.add(target.id)
    return contextvars, rebound


def _credential_assignment_target(target: ast.expr) -> bool:
    name = ""
    if isinstance(target, ast.Name):
        name = target.id
    elif isinstance(target, ast.Attribute):
        name = target.attr
    return name.casefold().replace("-", "_") in {
        "authorization",
        "api_key",
        "password",
        "passwd",
        "secret",
        "token",
    }


def _category_counts(audit: Mapping[str, object]) -> Counter[str]:
    raw = audit.get("category_counts")
    if not isinstance(raw, Mapping):
        return Counter()
    return Counter(
        {
            str(category): min(_MAX_REPORTED_COUNT, _non_negative_int(count))
            for category, count in raw.items()
            if str(category) in MODEL_VISIBILITY_CATEGORIES
            and _non_negative_int(count) > 0
        }
    )


def _detector_counts(audit: Mapping[str, object]) -> Counter[str]:
    raw = audit.get("detector_counts")
    if not isinstance(raw, Mapping):
        return Counter()
    return Counter(
        {
            str(detector): min(_MAX_REPORTED_COUNT, _non_negative_int(count))
            for detector, count in raw.items()
            if str(detector) in MODEL_VISIBILITY_DETECTORS
            and _non_negative_int(count) > 0
        }
    )


def _source_class_counts(audit: Mapping[str, object]) -> Counter[str]:
    raw = audit.get("source_class_counts")
    if not isinstance(raw, Mapping):
        return Counter()
    return Counter(
        {
            str(source_class): _non_negative_int(count)
            for source_class, count in raw.items()
            if str(source_class) in MODEL_VISIBILITY_SOURCE_CLASSES
            and _non_negative_int(count) > 0
        }
    )


def _bounded_diagnostic_counts(
    counts: Mapping[str, int],
    *,
    allowed_names: frozenset[str],
) -> dict[str, int]:
    """Return only fixed diagnostic names with one shared count ceiling."""

    remaining = _MAX_REPORTED_COUNT
    normalized: dict[str, int] = {}
    for name, count in sorted(counts.items()):
        if name not in allowed_names or remaining <= 0:
            continue
        bounded = min(remaining, _non_negative_int(count))
        if bounded:
            normalized[name] = bounded
            remaining -= bounded
    return normalized


def _audit_from_counts(
    counts: Mapping[str, int],
    *,
    detector_counts: Mapping[str, int] | None = None,
    source_class_counts: Mapping[str, int] | None = None,
    checked_chars: int,
    checked_sources: int,
) -> dict[str, object]:
    normalized = _bounded_diagnostic_counts(
        counts,
        allowed_names=MODEL_VISIBILITY_CATEGORIES,
    )
    violation_count = sum(normalized.values())
    if detector_counts is None:
        scan_unavailable = normalized.get("scan_unavailable", 0)
        normalized_detectors = {
            **({"scan_unavailable": scan_unavailable} if scan_unavailable else {}),
            **(
                {"unclassified": violation_count - scan_unavailable}
                if violation_count > scan_unavailable
                else {}
            ),
        }
    else:
        normalized_detectors = _bounded_diagnostic_counts(
            detector_counts,
            allowed_names=MODEL_VISIBILITY_DETECTORS,
        )
        # Audit mappings created before v2, hand-built contextual audits, or a
        # malformed future producer cannot create inconsistent telemetry. Keep
        # the security categories authoritative and collapse only diagnostics
        # to one fixed, value-free label.
        if sum(normalized_detectors.values()) != violation_count:
            normalized_detectors = (
                {"unclassified": violation_count} if violation_count else {}
            )

    normalized_checked_sources = max(0, int(checked_sources))
    if source_class_counts is None:
        normalized_source_classes = (
            {"unclassified": normalized_checked_sources}
            if normalized_checked_sources
            else {}
        )
    else:
        normalized_source_classes = {
            source_class: _non_negative_int(count)
            for source_class, count in sorted(source_class_counts.items())
            if source_class in MODEL_VISIBILITY_SOURCE_CLASSES
            and _non_negative_int(count) > 0
        }
        if sum(normalized_source_classes.values()) != normalized_checked_sources:
            normalized_source_classes = (
                {"unclassified": normalized_checked_sources}
                if normalized_checked_sources
                else {}
            )
    return {
        "profile": MODEL_VISIBILITY_AUDIT_PROFILE,
        "passed": not normalized,
        "violation_count": violation_count,
        "category_counts": normalized,
        "detector_counts": normalized_detectors,
        "source_class_counts": normalized_source_classes,
        "checked_sources": normalized_checked_sources,
        "checked_chars": max(0, int(checked_chars)),
    }


def _audit_copy(audit: Mapping[str, object]) -> dict[str, object]:
    detectors = (
        _detector_counts(audit)
        if isinstance(audit.get("detector_counts"), Mapping)
        else None
    )
    source_classes = (
        _source_class_counts(audit)
        if isinstance(audit.get("source_class_counts"), Mapping)
        else None
    )
    return _audit_from_counts(
        _category_counts(audit),
        detector_counts=detectors,
        source_class_counts=source_classes,
        checked_chars=_non_negative_int(audit.get("checked_chars")),
        checked_sources=_non_negative_int(audit.get("checked_sources")),
    )


def _non_negative_int(value: object) -> int:
    return (
        int(value)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0
        else 0
    )


def _safe_source(value: object) -> str:
    source = str(value or "boundary").strip().casefold().replace("-", "_")
    return (
        source
        if source.replace("_", "").isalnum() and len(source) <= 48
        else "boundary"
    )


__all__ = [
    "MODEL_VISIBILITY_AUDIT_PROFILE",
    "MODEL_VISIBILITY_CATEGORIES",
    "MODEL_VISIBILITY_DETECTORS",
    "MODEL_VISIBILITY_SOURCE_CLASSES",
    "MODEL_VISIBLE_MODEL_AUTHORED_SOURCE_TOOL_NAMES",
    "MODEL_VISIBLE_SOURCE_TOOL_NAMES",
    "ModelVisibleLeakageError",
    "audit_codex_jsonl_model_visible_output",
    "audit_codex_rollout",
    "audit_model_visible_model_authored_source_tree",
    "audit_model_visible_model_authored_source_value",
    "audit_model_visible_tree",
    "audit_model_visible_source_value",
    "audit_model_visible_value",
    "merge_model_visibility_audits",
    "model_boundary_forbidden_values",
    "redact_model_visible_credential_assignment_values",
]
