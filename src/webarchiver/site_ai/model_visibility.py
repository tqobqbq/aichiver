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


MODEL_VISIBILITY_AUDIT_PROFILE = "webarchiver-model-visibility-audit-v1"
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
_MAX_REPORTED_COUNT = 10_000
MODEL_VISIBLE_SOURCE_TOOL_NAMES = frozenset(
    {
        "list_reference_files",
        "read_draft_files",
        "read_reference_file",
        "search_reference_files",
    }
)
_UNIFIED_EXEC_MCP_TOOL_RE = re.compile(
    r"\btools[.]mcp__webarchiver__([A-Za-z0-9_]+)\s*[(]"
)

_DATABASE_DSN_RE = re.compile(
    r"""(?ix)
    \b(?:
        cockroachdb|mariadb|mongodb(?:\+srv)?|mssql|mysql|oracle|
        postgres(?:ql)?|redis|rediss|sqlite
    )
    (?:\+[a-z0-9_.-]+)?://[^\s'"<>]+
    """
)
_ENV_CONNECTION_RE = re.compile(
    r"""(?ix)
    \b(?:[A-Z][A-Z0-9_]*_)?(?:
        ALL_PROXY|CONNECTION_STRING|DATABASE_DSN|DATABASE_URL|DB_DSN|DB_URI|
        DB_URL|HTTP_PROXY|HTTPS_PROXY|MONGODB_URI|NO_PROXY|REDIS_URL|
        SQLALCHEMY_DATABASE_URI
    )\s*=\s*(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s]+)
    """
)
_URL_USERINFO_RE = re.compile(
    r"(?i)\b[a-z][a-z0-9+.-]*://[^/\s]+@"
)
_CREDENTIAL_ASSIGNMENT_RE = re.compile(
    r"""(?ix)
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
    """
)
_FIXED_REDACTION_VALUE_RE = re.compile(
    r"^(?:"
    r"\[redacted\]|<redacted>|"
    r'"(?:\[redacted\]|<redacted>)"|'
    r"'(?:\[redacted\]|<redacted>)'"
    r")$"
)
_NULL_ASSIGNMENT_VALUE_RE = re.compile(
    r"(?ix)^(?:none|null)(?:\\[nrt])?$"
)
_CONTEXTVAR_SET_VALUE_RE = re.compile(
    r"^(?P<receiver>[A-Za-z_][A-Za-z0-9_]*)[.]set[(]"
)
_JS_TEMPLATE_LITERAL_RE = re.compile(
    r"(?s)(?:^|[;\n])\s*(?:const|let|var)\s+[A-Za-z_$][A-Za-z0-9_$]*"
    r"\s*=\s*(?:String[.]raw)?`(?P<body>(?:\\.|[^`])*)`"
)
_SECRET_TOKEN_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35})\b"
)
_PROXY_ENDPOINT_RE = re.compile(
    r"""(?ix)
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
    """
)
_PROXY_CONTROL_VALUE_RE = re.compile(
    r"(?i)^(?:0|1|true|false|yes|no|on|off|enabled|disabled)$"
)
_NON_CREDENTIAL_TOKEN_CONTROL_NAMES = frozenset(
    {
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS",
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS",
    }
)
_HOST_PATH_RE = re.compile(
    r"""(?ix)
    (?:
        /(?:root/projects|workspace|workspaces)/[^\s'"<>]+|
        /root/[.](?:agents|codex|nvm)(?:/[^\s'"<>]+)?|
        /home/[^/\s'"<>]+/[.](?:agents|codex|nvm)(?:/[^\s'"<>]+)?|
        [a-z]:\\(?:users|workspace|workspaces)\\[^\s'"<>]+|
        /tmp/[^\s'"<>]*(?:report|run)\.json\b|
        /[^\s'"<>]*(?:evaluation|webarchiver)[.]sqlite3?\b
    )
    """
)
_PRIOR_EVALUATION_RE = re.compile(
    r"""(?ix)
    (?:
        [./\\](?:webarchiver-site-ai-runtime|site-ai-codex-eval)(?:[/\\]|\b)|
        \.webarchiver-site-ai-runtime(?:[/\\]|\b)|
        \bevaluation[_-]?id\b\s*(?:=|:)\s*["']?[a-z0-9_.-]{4,}|
        \bwa-siteai-[a-z0-9_.-]{8,}
    )
    """
)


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
        trusted_source=False,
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
        trusted_source=True,
    )


def _audit_model_visible_value(
    value: object,
    *,
    forbidden_values: Mapping[str, Iterable[object]] | None,
    allowed_literals: Iterable[object],
    trusted_source: bool,
    additional_proven_contextvars: frozenset[str] = frozenset(),
) -> dict[str, object]:

    text = _model_visible_text(value)
    allowed = {
        literal
        for item in allowed_literals
        if (literal := _literal(item))
    }
    pattern_text = text
    # ``allowed_literals`` is explicit caller authority for code-owned values,
    # not merely an exemption from the contextual forbidden-value inventory.
    # Mask longest values first so an approved anonymous workspace/home root
    # also covers its CLI-generated skill and arg0 descendants.  Evaluation,
    # repository, database, and proxy paths must never be added by callers.
    for index, literal in enumerate(
        sorted(allowed, key=lambda item: (-len(item), item))
    ):
        pattern_text = pattern_text.replace(
            literal,
            f"[allowed-model-literal-{index}]",
        )
    counts: Counter[str] = Counter()
    for category, values in (forbidden_values or {}).items():
        normalized_category = str(category).strip().casefold()
        if normalized_category not in MODEL_VISIBILITY_CATEGORIES:
            normalized_category = "scan_unavailable"
        for item in values:
            marker = _literal(item)
            if not marker or marker in allowed or len(marker) < 4:
                continue
            counts[normalized_category] += min(
                _MAX_REPORTED_COUNT,
                text.count(marker),
            )

    patterns = (
        (
            ("credential_or_connection_string", _SECRET_TOKEN_RE),
            ("proxy_endpoint", _PROXY_ENDPOINT_RE),
            ("host_path", _HOST_PATH_RE),
        )
        if trusted_source
        else (
            ("credential_or_connection_string", _URL_USERINFO_RE),
            ("credential_or_connection_string", _SECRET_TOKEN_RE),
            ("database_or_environment_connection", _DATABASE_DSN_RE),
            ("database_or_environment_connection", _ENV_CONNECTION_RE),
            ("proxy_endpoint", _PROXY_ENDPOINT_RE),
            ("host_path", _HOST_PATH_RE),
            ("prior_workspace_or_evaluation", _PRIOR_EVALUATION_RE),
        )
    )
    for category, pattern in patterns:
        counts[category] += min(
            _MAX_REPORTED_COUNT,
            sum(1 for _match in pattern.finditer(pattern_text)),
        )
    if not trusted_source:
        proven_contextvars = frozenset(
            set(additional_proven_contextvars)
            | set(_proven_contextvar_names(value))
        )
        assignment_violations = sum(
            1
            for match in _CREDENTIAL_ASSIGNMENT_RE.finditer(pattern_text)
            if not _credential_assignment_is_model_safe(
                match,
                proven_contextvars=proven_contextvars,
            )
        )
        counts["credential_or_connection_string"] += min(
            _MAX_REPORTED_COUNT,
            assignment_violations,
        )
    return _audit_from_counts(counts, checked_chars=len(text), checked_sources=1)


def audit_model_visible_tree(
    root: str | Path,
    *,
    forbidden_values: Mapping[str, Iterable[object]] | None = None,
    allowed_literals: Iterable[object] = (),
) -> dict[str, object]:
    """Scan regular draft files without returning names or contents."""

    tree = Path(root)
    counts: Counter[str] = Counter()
    checked_chars = 0
    checked_sources = 0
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
        audit = audit_model_visible_value(
            text,
            forbidden_values=forbidden_values,
            allowed_literals=allowed_literals,
        )
        counts.update(_category_counts(audit))
        checked_chars += len(text)
        checked_sources += 1
    return _audit_from_counts(
        counts,
        checked_chars=checked_chars,
        checked_sources=checked_sources,
    )


def audit_codex_rollout(
    codex_home: str | Path | None,
    session_id: object,
    *,
    forbidden_values: Mapping[str, Iterable[object]] | None = None,
    allowed_literals: Iterable[object] = (),
) -> dict[str, object]:
    """Scan every actual conversation item in one isolated Codex rollout.

    ``response_item`` is the canonical model conversation boundary.  It
    includes CLI-injected system/developer/user bootstrap messages as well as
    assistant calls and tool results, so all roles must be audited.  Sibling
    ``session_meta``, ``world_state``, and ``turn_context`` rows are internal
    recorder state, not additional messages; auditing them would report paths
    that were never sent unless they also occur in a ``response_item``.
    """

    raw_session_id = str(session_id or "").strip().casefold()
    if not raw_session_id:
        # No session means the model process never started, so there is no
        # conversation boundary to prove or audit.
        return _audit_from_counts(Counter(), checked_chars=0, checked_sources=0)
    try:
        normalized_session_id = str(UUID(raw_session_id))
    except (ValueError, AttributeError):
        return _audit_from_counts(Counter(), checked_chars=0, checked_sources=0)
    if raw_session_id != normalized_session_id:
        return _audit_from_counts(Counter(), checked_chars=0, checked_sources=0)
    if codex_home is None:
        return _audit_from_counts(
            Counter({"scan_unavailable": 1}),
            checked_chars=0,
            checked_sources=0,
        )
    try:
        sessions_root = (
            Path(codex_home).expanduser() / "sessions"
        ).resolve(strict=False)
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
    trusted_source_call_ids: set[str] = set()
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
    for event in events:
        if event.get("type") != "response_item":
            continue
        response_item_count += 1
        payload = _rollout_model_visible_payload(event.get("payload"))
        if _is_trusted_reference_custom_call(payload):
            call_id = _payload_call_id(payload)
            if call_id:
                trusted_source_call_ids.add(call_id)
        if _payload_type(payload) == "custom_tool_call_output":
            strict, trusted, structured = _split_rollout_custom_output(
                payload,
                result_provenance=result_provenance,
            )
            if structured:
                visible_items.extend(strict)
                trusted_source_items.extend(trusted)
                continue
        if (
            _payload_type(payload) == "custom_tool_call_output"
            and _payload_call_id(payload) in trusted_source_call_ids
        ):
            trusted_source_items.append(payload)
        else:
            visible_items.append(payload)
    if response_item_count == 0:
        counts["scan_unavailable"] += 1
        return _audit_from_counts(
            counts,
            checked_chars=0,
            checked_sources=0,
        )
    audits: list[Mapping[str, object]] = []
    if visible_items:
        audits.append(
            _audit_model_visible_value(
                visible_items,
                forbidden_values=forbidden_values,
                allowed_literals=allowed_literals,
                trusted_source=False,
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
    for audit in audits:
        counts.update(_category_counts(audit))
    return _audit_from_counts(
        counts,
        checked_chars=sum(
            _non_negative_int(audit.get("checked_chars")) for audit in audits
        ),
        checked_sources=sum(
            _non_negative_int(audit.get("checked_sources")) for audit in audits
        ),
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
        if not isinstance(payload, Mapping) or payload.get("type") != "mcp_tool_call_end":
            continue
        invocation = payload.get("invocation")
        result = payload.get("result")
        if not isinstance(invocation, Mapping) or not isinstance(result, Mapping):
            continue
        tool = str(invocation.get("tool") or "")
        if not tool:
            continue
        for key in ("Ok", "Err"):
            if key not in result:
                continue
            fingerprint = _stable_json_fingerprint(result[key])
            if fingerprint is not None:
                statuses.setdefault(fingerprint, set()).add(
                    tool in MODEL_VISIBLE_SOURCE_TOOL_NAMES
                )
            break
    return {
        fingerprint: frozenset(values)
        for fingerprint, values in statuses.items()
    }


def _split_rollout_custom_output(
    payload: Mapping[str, object],
    *,
    result_provenance: Mapping[str, frozenset[bool]],
) -> tuple[list[object], list[object], bool]:
    """Split a composite ``exec`` result into strict/source-audited values.

    The final boolean says whether a structured host result was recognized. If
    it is false, callers retain the legacy scalar-call handling or audit the
    whole output strictly.
    """

    output = payload.get("output")
    if not isinstance(output, list):
        return [], [], False
    nested: list[object] | None = None
    wrapper_blocks: list[object] = []
    for block in output:
        if nested is None and isinstance(block, Mapping):
            text = block.get("text")
            if isinstance(text, str):
                try:
                    decoded = json.loads(text)
                except json.JSONDecodeError:
                    decoded = None
                if isinstance(decoded, list):
                    nested = decoded
                    continue
        wrapper_blocks.append(block)
    if nested is None:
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


def _is_trusted_reference_custom_call(value: object) -> bool:
    if not isinstance(value, Mapping) or _payload_type(value) != "custom_tool_call":
        return False
    if str(value.get("name") or "") != "exec":
        return False
    tool_names = set(
        _UNIFIED_EXEC_MCP_TOOL_RE.findall(str(value.get("input") or ""))
    )
    return bool(tool_names) and tool_names <= MODEL_VISIBLE_SOURCE_TOOL_NAMES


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
            visible_items.append(
                _selected_mapping_values(item, ("text", "content"))
            )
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
        if item_type == "mcp_tool_call" and _is_trusted_reference_mcp_item(item):
            trusted_source_items.append(selected)
        else:
            visible_items.append(selected)
    audits = [
        _audit_model_visible_value(
            visible_items,
            forbidden_values=forbidden_values,
            allowed_literals=allowed_literals,
            trusted_source=False,
            additional_proven_contextvars=_proven_contextvar_names(
                trusted_source_items
            ),
        )
    ]
    if trusted_source_items:
        audits.append(
            audit_model_visible_source_value(
                trusted_source_items,
                forbidden_values=forbidden_values,
                allowed_literals=allowed_literals,
            )
        )
    return merge_model_visibility_audits(*audits)


def _is_trusted_reference_mcp_item(item: Mapping[str, object]) -> bool:
    for key in ("name", "tool"):
        raw_name = str(item.get(key) or "")
        if any(
            raw_name == name or raw_name.endswith(f"__{name}")
            for name in MODEL_VISIBLE_SOURCE_TOOL_NAMES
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
    return (
        isinstance(arguments, Mapping)
        and str(arguments.get("name") or "") in MODEL_VISIBLE_SOURCE_TOOL_NAMES
    )


def _selected_mapping_values(
    value: Mapping[str, object],
    keys: Iterable[str],
) -> dict[str, object]:
    return {key: value[key] for key in keys if key in value}


def merge_model_visibility_audits(
    *audits: Mapping[str, object],
) -> dict[str, object]:
    counts: Counter[str] = Counter()
    checked_chars = 0
    checked_sources = 0
    for audit in audits:
        counts.update(_category_counts(audit))
        checked_chars += _non_negative_int(audit.get("checked_chars"))
        checked_sources += _non_negative_int(audit.get("checked_sources"))
    return _audit_from_counts(
        counts,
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
            if (
                name not in _NON_CREDENTIAL_TOKEN_CONTROL_NAMES
                and any(
                    part in name
                    for part in (
                        "PASSWORD",
                        "SECRET",
                        "TOKEN",
                        "API_KEY",
                        "CREDENTIAL",
                    )
                )
            ):
                grouped["credential_or_connection_string"].add(value)
            if any(part in name for part in ("DATABASE", "DB_URL", "DB_DSN", "CONNECTION_STRING")):
                grouped["database_or_environment_connection"].add(value)
            # Feature switches such as WEBARCHIVER_PROXY_POOL_ENABLED=true are
            # host control state, not endpoint material. Treating their short
            # boolean value as forbidden makes unrelated prompt text containing
            # "true" fail the boundary audit while revealing nothing. Concrete
            # proxy/NO_PROXY values remain forbidden below.
            if (
                "PROXY" in name
                and _PROXY_CONTROL_VALUE_RE.fullmatch(value) is None
            ):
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
    return bool(
        context_set
        and context_set.group("receiver") in proven_contextvars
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
        function = (
            assigned_value.func
            if isinstance(assigned_value, ast.Call)
            else None
        )
        is_constructor = (
            isinstance(function, ast.Name)
            and function.id in constructor_aliases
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


def _audit_from_counts(
    counts: Mapping[str, int],
    *,
    checked_chars: int,
    checked_sources: int,
) -> dict[str, object]:
    normalized = {
        category: min(_MAX_REPORTED_COUNT, max(0, int(count)))
        for category, count in sorted(counts.items())
        if category in MODEL_VISIBILITY_CATEGORIES and int(count) > 0
    }
    return {
        "profile": MODEL_VISIBILITY_AUDIT_PROFILE,
        "passed": not normalized,
        "violation_count": min(_MAX_REPORTED_COUNT, sum(normalized.values())),
        "category_counts": normalized,
        "checked_sources": max(0, int(checked_sources)),
        "checked_chars": max(0, int(checked_chars)),
    }


def _audit_copy(audit: Mapping[str, object]) -> dict[str, object]:
    return _audit_from_counts(
        _category_counts(audit),
        checked_chars=_non_negative_int(audit.get("checked_chars")),
        checked_sources=_non_negative_int(audit.get("checked_sources")),
    )


def _non_negative_int(value: object) -> int:
    return int(value) if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _safe_source(value: object) -> str:
    source = str(value or "boundary").strip().casefold().replace("-", "_")
    return source if source.replace("_", "").isalnum() and len(source) <= 48 else "boundary"


__all__ = [
    "MODEL_VISIBILITY_AUDIT_PROFILE",
    "MODEL_VISIBILITY_CATEGORIES",
    "MODEL_VISIBLE_SOURCE_TOOL_NAMES",
    "ModelVisibleLeakageError",
    "audit_codex_jsonl_model_visible_output",
    "audit_codex_rollout",
    "audit_model_visible_tree",
    "audit_model_visible_source_value",
    "audit_model_visible_value",
    "merge_model_visibility_audits",
    "model_boundary_forbidden_values",
]
