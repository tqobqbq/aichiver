from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from webarchiver.application.failure_payloads import exception_error_kind
from webarchiver.route_packages.execution_context import ExecutionFence
from webarchiver.site_ai.generation_guide import (
    canonical_generation_guide_topic,
    read_generation_guide,
)
from webarchiver.site_ai.induction_groups import induction_capture_groups
from webarchiver.site_ai.lifecycle_contract import ResolvedPackageContract
from webarchiver.site_ai.lifecycle_executor import ValidationResult
from webarchiver.site_ai.live_fetch_provenance import LiveFetchProvenance
from webarchiver.site_ai.limits import LifecycleLimits
from webarchiver.site_ai.model_visibility import (
    MODEL_VISIBILITY_AUDIT_PROFILE,
    MODEL_VISIBLE_SOURCE_TOOL_NAMES,
    audit_model_visible_tree,
    audit_model_visible_source_value,
    audit_model_visible_value,
    merge_model_visibility_audits,
    model_boundary_forbidden_values,
    redact_model_visible_credential_assignment_values,
)
from webarchiver.site_ai.review_assets import ApprovedKnowledgeSnapshot
from webarchiver.site_ai.tool_catalog import (
    BUILD_DIRECT_TOOL_NAMES,
    BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    site_ai_tool_definitions,
)
from webarchiver.site_ai.tool_codec import (
    induce_page_codec,
    merge_page_codecs,
    profile_page_codec,
    render_page_codec_preview,
    scan_page_codec_relations,
    validate_page_codec,
)
from webarchiver.site_ai.tool_draft_files import (
    DRAFT_FILE_PATCH_MAX_MATCH_COUNT,
    DRAFT_FILE_PATCH_MAX_REPLACEMENTS,
    DRAFT_PATCH_CARDINALITY_RECOVERY,
    DRAFT_PATCH_CONFLICT_REASON_CODES,
    DraftFileConflictError,
    delete_draft_files,
    list_draft_files,
    patch_draft_files,
    read_draft_files,
    write_draft_files,
)
from webarchiver.site_ai.tool_evidence import _apex_html_samples
from webarchiver.site_ai.tool_live_fetch import fetch_live_url, list_fetch_routes
from webarchiver.site_ai.tool_queries_apex import (
    _count_apex_evidence,
    _fetch_capture_summary,
    _query_apex_urls,
    _query_artifacts,
    _query_captures,
    _list_knowledge,
    _read_knowledge,
    _read_notes,
    _update_notes,
)
from webarchiver.site_ai.tool_queries_sql import (
    _fetch_artifact_content,
    _query_system_table,
)

_SITE_AI_TOOL_NAMES = frozenset(
    str(item["name"]) for item in site_ai_tool_definitions()
)
BUILD_PHASE_TOOL_NAMES = (
    _SITE_AI_TOOL_NAMES
    | frozenset(BUILD_DIRECT_TOOL_NAMES)
    | frozenset({BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME})
)
BUILD_PHASE_GUIDE_TOPICS = frozenset(
    {
        "index",
        "package",
        "lifecycle",
        "data",
        "content",
        "codec",
        "recurrence",
        "evidence",
        "knowledge",
        "validate",
        "finish",
    }
)
SITE_AI_TOOL_PHASES = frozenset({"build"})


_MODEL_ERROR_MESSAGE_MAX_CHARS = 300
_MODEL_ERROR_CONTEXT_KEYS = frozenset(
    {
        "compile_error",
        "decode_error",
        "error",
        "errors",
        "extraction_errors",
        "failure",
        "failures",
        "governance_error",
        "issue",
        "issues",
        "last_error",
        "record_schema_error",
        "repair_error",
        "runtime_contract_issues",
    }
)
_MODEL_ERROR_STATUSES = frozenset(
    {"error", "failed", "failure", "invalid", "validation_failed"}
)
_MODEL_VISIBLE_LIVE_BODY_REDACTION = "[live-body-context-redacted]"
_ENV_CONNECTION_RE = re.compile(r"""(?ix)
    \b
    (?P<name>
        (?:[A-Z][A-Z0-9_]*_)?
        (?:
            ALL_PROXY|CONNECTION_STRING|DATABASE_DSN|DATABASE_URL|DB_DSN|DB_URI|
            DB_URL|HTTP_PROXY|HTTPS_PROXY|MONGODB_URI|NO_PROXY|REDIS_URL|
            SQLALCHEMY_DATABASE_URI
        )
    )
    \s*=\s*
    (?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s]+)
    """)
_DATABASE_DSN_RE = re.compile(r"""(?ix)
    \b(?:
        cockroachdb|mariadb|mongodb(?:\+srv)?|mssql|mysql|oracle|
        postgres(?:ql)?|redis|rediss|sqlite
    )
    (?:\+[a-z0-9_.-]+)?://[^\s'"<>]+
    """)
_URL_USERINFO_RE = re.compile(r"(?i)\b(?P<scheme>[a-z][a-z0-9+.-]*://)[^/\s]+@")
_URL_QUERY_SECRET_RE = re.compile(
    r"(?i)(?P<label>[?&](?:access_token|api_key|key|password|passwd|secret|signature|token)=)[^&#\s]+"
)
_NAMED_SECRET_RE = re.compile(r"""(?ix)
    \b(?P<label>authorization|api[_-]?key|password|passwd|secret|token)
    \s*(?:=|:)\s*
    (?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;]+)
    """)
_CONNECTION_VALUE_RE = re.compile(r"""(?ix)
    \b(?P<label>
        data\s+source|database|dbname|host|hostname|initial\s+catalog|password|
        passwd|port|pwd|server|uid|user(?:\s+id|name)?
    )
    \s*=\s*
    (?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;]+)
    """)
_PROXY_URL_RE = re.compile(r"""(?ix)
    (?P<label>\bproxy\b(?:\s+(?:endpoint|host|server|url))?\s*(?:=|:|at|is|via)?\s*)
    (?:https?|socks4a?|socks5h?)://[^\s'"<>]+
    """)
_PROXY_ENDPOINT_RE = re.compile(r"""(?ix)
    (?P<label>\bproxy\b(?:\s+(?:endpoint|host|server))?\s*(?:=|:|at|is|via)?\s*)
    (?:
        (?:
            \[[0-9a-f:.]+\]|localhost|(?:\d{1,3}\.){3}\d{1,3}|
            [a-z0-9-]+(?:\.[a-z0-9-]+)+
        )(?::\d{1,5})?
        |
        [a-z0-9-]+:\d{1,5}
    )
    """)
_SERVER_AT_RE = re.compile(r"""(?ix)
    (?P<label>\b(?:host|proxy|server)\s+(?:at|is)\s*)
    (?:"[^"]+"|'[^']+'|\[[0-9a-f:.]+\]|[a-z0-9.-]+)
    """)
_NETWORK_ENDPOINT_RE = re.compile(r"""(?ix)
    (?<![\w.])
    (?:
        \[[0-9a-f:.]+\]|localhost|(?:\d{1,3}\.){3}\d{1,3}|
        [a-z0-9-]+(?:\.[a-z0-9-]+)+
    ):\d{1,5}\b
    """)
_IP_ADDRESS_RE = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
_LABELED_PORT_RE = re.compile(r"(?i)\b(?P<label>port\s*(?:=|:|is)?\s*)\d{1,5}\b")
_HTTP_URL_RE = re.compile(r"(?i)\bhttps?://[^\s'\"<>]+")
_FILE_URL_RE = re.compile(r"""(?i)\bfile:(?://)?/[^\s'"<>]+""")
_QUOTED_ABSOLUTE_PATH_RE = re.compile(
    r"(?P<quote>['\"])(?:/(?!/)[^'\"\r\n]+|[a-zA-Z]:\\[^'\"\r\n]+|\\\\[^'\"\r\n]+)(?P=quote)"
)
_WINDOWS_ABSOLUTE_PATH_RE = re.compile(r"(?i)(?<![\w])(?:[a-z]:\\|\\\\)[^\s'\"<>|]+")
_UNIX_ABSOLUTE_PATH_RE = re.compile(
    r"(?<![:/a-zA-Z0-9_.-])/(?!/)(?:[a-zA-Z0-9._~+@%=-]+/)*[a-zA-Z0-9._~+@%=-]+"
)
_SECRET_TOKEN_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35})\b"
)


@dataclass(slots=True)
class SiteAiToolContext:
    db: Session
    apex_domain_id: int
    apex_hostname: str
    execution_scope: ExecutionFence | None = None
    storage: Any | None = None
    archive_service: Any | None = None
    package_path: str | None = None
    reference_root: str | None = None
    reference_sha256: str | None = None
    script_table_names: tuple[str, ...] = ()
    review_events: list[dict[str, object]] = field(default_factory=list)
    # Per-session raw artifact ranges already disclosed to the model.  This is
    # an efficiency guard, not a total exploration budget: callers may request
    # any non-overlapping range when a compact summary is insufficient.
    artifact_read_ranges: dict[int, list[tuple[int, int]]] = field(default_factory=dict)
    # Opaque-handle live observations exist only for this authoring broker
    # lifetime. They are never persisted or exposed as physical paths.
    live_response_cache: dict[str, object] = field(default_factory=dict)
    # Exact URL admissions shared by all fresh DB contexts in one authoring
    # capability.  Model arguments and request headers never mutate this state.
    live_fetch_provenance: LiveFetchProvenance | None = None
    # Host-captured virtual candidate path -> SHA-256 at session start. Knowledge
    # tools expose only topics whose current digest differs from this baseline.
    candidate_knowledge_scope_id: str | None = None
    candidate_knowledge_baseline: dict[str, str] | None = None
    # Sealed approved file-set and bytes captured once at round start. Fresh DB
    # contexts in one broker lifetime must all reuse this exact object.
    approved_knowledge_snapshot: ApprovedKnowledgeSnapshot | None = None
    phase: str | None = None
    global_limits: LifecycleLimits | Mapping[str, object] | None = None
    candidate_validator: CandidateValidator | None = None
    _close_callback: Callable[[], None] | None = field(
        default=None,
        repr=False,
    )

    def close(self) -> None:
        callback, self._close_callback = self._close_callback, None
        if callback is not None:
            callback()


ToolExecutor = Callable[[str, dict[str, object]], dict[str, object]]
CandidateValidator = Callable[[ResolvedPackageContract], ValidationResult]


def write_capture_candidates(
    context: SiteAiToolContext | None,
    *,
    limit: int = 10,
) -> list[dict[str, object]]:
    """Return bounded, unique-URL captures with readable archived HTML."""
    samples = _write_capture_samples(context, limit=limit)
    return _capture_candidates_from_samples(samples, limit=limit)


def write_capture_evidence(
    context: SiteAiToolContext | None,
    *,
    limit: int = 10,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Load once and return compact candidates plus conservative groups."""

    samples = _write_capture_samples(context, limit=limit)
    return (
        _capture_candidates_from_samples(samples, limit=limit),
        _compact_capture_groups(induction_capture_groups(samples), limit=limit),
    )


def _capture_candidates_from_samples(
    samples: list[dict[str, object]],
    *,
    limit: int,
) -> list[dict[str, object]]:
    candidates: list[dict[str, object]] = []
    seen_urls: set[str] = set()
    for sample in samples:
        capture_id = sample.get("capture_id")
        url = str(sample.get("url") or "")[:300]
        if (
            not isinstance(capture_id, int)
            or isinstance(capture_id, bool)
            or capture_id <= 0
            or not url
            or url in seen_urls
        ):
            continue
        seen_urls.add(url)
        candidates.append({"capture_id": capture_id, "url": url})
        if len(candidates) >= limit:
            break
    return candidates


def _compact_capture_groups(
    groups: list[dict[str, object]],
    *,
    limit: int,
) -> list[dict[str, object]]:
    """Keep bootstrap group evidence small while retaining all member IDs."""

    bounded = max(1, min(int(limit), 10))
    compact: list[dict[str, object]] = []
    for group in groups[:bounded]:
        compact.append(
            {
                key: group[key]
                for key in (
                    "group_id",
                    "route_pattern",
                    "capture_ids",
                    "capture_count",
                    "ready_for_induction",
                )
                if key in group
            }
        )
    return compact


def write_capture_groups(
    context: SiteAiToolContext | None,
    *,
    limit: int = 10,
) -> list[dict[str, object]]:
    """Return bounded route/DOM evidence groups without raw HTML."""

    return _compact_capture_groups(
        induction_capture_groups(_write_capture_samples(context, limit=limit)),
        limit=limit,
    )


def _write_capture_samples(
    context: SiteAiToolContext | None,
    *,
    limit: int,
) -> list[dict[str, object]]:
    """Load distinct captures in live-first authoring-evidence order."""

    if context is None or limit < 1:
        return []
    sample_limit = min(30, max(limit * 3, limit))
    from webarchiver.db.models import ApexDomain

    apex = (
        context.db.query(ApexDomain)
        .filter(ApexDomain.id == int(context.apex_domain_id))
        .one_or_none()
    )
    live_ids = {
        int(item)
        for item in (
            (apex.notes_json or {}).get("site_ai_live_capture_ids", []) if apex else []
        )
        if isinstance(item, int) and not isinstance(item, bool)
    }
    live_samples: list[dict[str, object]] = []
    ordered_live_ids = sorted(live_ids, reverse=True)
    # Keep SQL IN clauses bounded while scanning as far back as necessary to
    # find enough HTML evidence. Recent live captures may be JSON/media, so a
    # single newest-ID slice is insufficient.
    for offset in range(0, len(ordered_live_ids), 200):
        remaining = sample_limit - len(live_samples)
        if remaining <= 0:
            break
        live_samples.extend(
            _apex_html_samples(
                context,
                remaining,
                capture_ids=ordered_live_ids[offset : offset + 200],
            )
        )
    seed_samples = _apex_html_samples(context, sample_limit)
    samples: list[dict[str, object]] = []
    seen_capture_ids: set[int] = set()
    for sample in (*live_samples, *seed_samples):
        capture_id = sample.get("capture_id")
        if not isinstance(capture_id, int) or isinstance(capture_id, bool):
            continue
        if capture_id in seen_capture_ids:
            continue
        seen_capture_ids.add(capture_id)
        samples.append(sample)
        if len(samples) >= sample_limit:
            break
    return samples


def _normalize_phase(phase: object) -> str:
    return "" if phase is None else str(phase).strip().lower()


def require_site_ai_tool_phase(phase: object) -> str:
    normalized = _normalize_phase(phase)
    if normalized not in SITE_AI_TOOL_PHASES:
        raise ValueError("site-AI MCP phase must be 'build'")
    return normalized


def tool_available_in_phase(name: str, phase: object) -> bool:
    return _normalize_phase(phase) == "build" and name in BUILD_PHASE_TOOL_NAMES


def guide_topic_available_in_phase(topic: str, phase: object) -> bool:
    topic = canonical_generation_guide_topic(topic)
    return _normalize_phase(phase) == "build" and topic in BUILD_PHASE_GUIDE_TOPICS


def generation_guide_phase_error(topic: str, phase: object) -> dict[str, object] | None:
    """Return only a real phase denial; unknown topics remain discoverable errors."""

    result = read_generation_guide(topic)
    if result.get("status") == "error":
        return result
    if guide_topic_available_in_phase(topic, phase):
        return None
    return phase_blocked_error(
        phase,
        "read_generation_guide",
        topic=canonical_generation_guide_topic(topic),
    )


def phase_blocked_error(
    phase: object, tool: str, *, topic: str | None = None
) -> dict[str, object]:
    payload: dict[str, object] = {
        "status": "error",
        "error": "phase_blocked",
        "phase": _normalize_phase(phase),
        "tool": tool,
    }
    if topic is not None:
        payload["topic"] = topic
    return payload


def _scrub_model_error_message(
    value: object,
    *,
    max_chars: int = _MODEL_ERROR_MESSAGE_MAX_CHARS,
) -> str:
    """Return one bounded diagnostic without host paths or connection material.

    This is strictly the model-facing boundary.  Callers keep the original
    exception local; it must not be sent to an ordinary process logger because
    that logger is not a bound host audit sink.  Redaction precedes truncation
    so a credential or DSN crossing the output boundary cannot leak as a
    partial value.
    """

    message = str(value or "")
    message = _ENV_CONNECTION_RE.sub(
        lambda match: f"{match.group('name')}=[environment-value-redacted]",
        message,
    )
    message = _DATABASE_DSN_RE.sub("[database-connection-redacted]", message)
    message = _PROXY_URL_RE.sub(
        lambda match: f"{match.group('label')}[proxy-endpoint-redacted]",
        message,
    )
    message = _PROXY_ENDPOINT_RE.sub(
        lambda match: f"{match.group('label')}[proxy-endpoint-redacted]",
        message,
    )
    message = _URL_USERINFO_RE.sub(
        lambda match: f"{match.group('scheme')}[userinfo-redacted]@",
        message,
    )
    message = _URL_QUERY_SECRET_RE.sub(
        lambda match: f"{match.group('label')}[redacted]",
        message,
    )
    message, protected_http_urls = _protect_http_urls(message)
    message = _NAMED_SECRET_RE.sub(
        lambda match: f"{match.group('label')}=[redacted]",
        message,
    )
    message = _CONNECTION_VALUE_RE.sub(
        lambda match: f"{match.group('label')}=[connection-value-redacted]",
        message,
    )
    message = _SERVER_AT_RE.sub(
        lambda match: f"{match.group('label')}[network-endpoint-redacted]",
        message,
    )
    message = _NETWORK_ENDPOINT_RE.sub("[network-endpoint-redacted]", message)
    message = _IP_ADDRESS_RE.sub("[ip-address-redacted]", message)
    message = _LABELED_PORT_RE.sub(
        lambda match: f"{match.group('label')}[redacted]",
        message,
    )
    message = _FILE_URL_RE.sub("[absolute-path-redacted]", message)
    message = _QUOTED_ABSOLUTE_PATH_RE.sub(
        lambda match: f"{match.group('quote')}[absolute-path-redacted]{match.group('quote')}",
        message,
    )
    message = _WINDOWS_ABSOLUTE_PATH_RE.sub("[absolute-path-redacted]", message)
    message = _UNIX_ABSOLUTE_PATH_RE.sub("[absolute-path-redacted]", message)
    message = _SECRET_TOKEN_RE.sub("[secret-redacted]", message)
    for marker, url in protected_http_urls:
        message = message.replace(marker, url)
    message = " ".join(message.split())
    if not message:
        message = "tool execution failed; inspect the error category and arguments"
    return message[: max(1, int(max_chars))]


def model_safe_error_message(value: object, *, max_chars: int = 500) -> str:
    """Public value-safe diagnostic for host feedback crossing into a prompt."""

    return _scrub_model_error_message(value, max_chars=max_chars)


def _protect_http_urls(value: str) -> tuple[str, list[tuple[str, str]]]:
    """Temporarily shield complete HTTP(S) URLs from filesystem scrubbers.

    Credential, query-secret, and labeled-proxy redaction runs before this
    helper; generic endpoint and filesystem redaction runs afterward.  Only
    syntactically complete URLs are protected, and the original spelling is
    restored so a code-owned non-ASCII target remains useful in a bounded
    error diagnostic.
    """

    protected: list[tuple[str, str]] = []
    marker_prefix = "WAHTTPURLPROTECTED"
    while marker_prefix in value:
        marker_prefix += "X"

    def protect(match: re.Match[str]) -> str:
        url = match.group(0)
        try:
            parsed = urlsplit(url)
        except ValueError:
            return url
        if parsed.scheme.casefold() not in {"http", "https"} or not parsed.netloc:
            return url
        marker = f"{marker_prefix}{len(protected):06d}"
        protected.append((marker, url))
        return marker

    return _HTTP_URL_RE.sub(protect, value), protected


def _scrub_model_error_payload(
    payload: dict[str, object],
) -> dict[str, object]:
    """Copy a tool result while scrubbing strings only in error contexts."""

    def scrub(value: object, *, in_error_context: bool) -> object:
        if isinstance(value, dict):
            status = str(value.get("status") or "").strip().casefold()
            node_is_error = (
                in_error_context
                or status in _MODEL_ERROR_STATUSES
                or status.startswith("invalid_")
                or status.endswith("_failed")
                or ("error" in value and value.get("error") not in (None, "", False))
            )
            return {
                key: scrub(
                    item,
                    in_error_context=(
                        node_is_error
                        or str(key).strip().casefold() in _MODEL_ERROR_CONTEXT_KEYS
                    ),
                )
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [scrub(item, in_error_context=in_error_context) for item in value]
        if isinstance(value, tuple):
            return tuple(
                scrub(item, in_error_context=in_error_context) for item in value
            )
        if isinstance(value, str) and in_error_context:
            return _scrub_model_error_message(value)
        return value

    scrubbed = scrub(payload, in_error_context=False)
    assert isinstance(scrubbed, dict)
    return scrubbed


def _scrub_live_fetch_model_body_payload(
    payload: dict[str, object],
    *,
    forbidden_values: Mapping[str, Iterable[object]] | None,
    allowed_literals: Iterable[object] = (),
) -> dict[str, object]:
    """Copy and sanitize only live-response body leaves crossing to the model.

    Raw response caches, hashes, source offsets, URLs, and non-fetch tool
    results stay untouched.  Credential-like assignment values receive a
    minimal fixed redaction.  Any body leaf that still fails the complete
    model-visibility audit is suppressed fail-closed; the enclosing fetch
    result remains useful without relaxing the final whole-payload gate.
    """

    scrubbed = dict(payload)
    assignment_values = 0
    suppressed_leaves = 0

    def scrub_body_leaf(value: str) -> str:
        nonlocal assignment_values, suppressed_leaves
        redacted, count, ambiguous_assignment = (
            redact_model_visible_credential_assignment_values(value)
        )
        assignment_values += count
        if ambiguous_assignment:
            suppressed_leaves += 1
            return _MODEL_VISIBLE_LIVE_BODY_REDACTION
        audit = audit_model_visible_value(
            redacted,
            forbidden_values=forbidden_values,
            allowed_literals=allowed_literals,
        )
        if audit["passed"] is True:
            return redacted
        suppressed_leaves += 1
        return _MODEL_VISIBLE_LIVE_BODY_REDACTION

    for key in ("body_head", "body_chunk"):
        value = payload.get(key)
        if isinstance(value, str):
            scrubbed[key] = scrub_body_leaf(value)

    raw_match_chunks = payload.get("body_match_chunks")
    if isinstance(raw_match_chunks, list):
        match_chunks: list[object] = []
        for item in raw_match_chunks:
            if not isinstance(item, dict):
                match_chunks.append(item)
                continue
            copied = dict(item)
            body_chunk = item.get("body_chunk")
            if isinstance(body_chunk, str):
                copied["body_chunk"] = scrub_body_leaf(body_chunk)
            match_chunks.append(copied)
        scrubbed["body_match_chunks"] = match_chunks

    if assignment_values or suppressed_leaves:
        scrubbed["body_model_redaction"] = {
            "assignment_values": assignment_values,
            "suppressed_leaves": suppressed_leaves,
        }
    return scrubbed


def _model_safe_exception_payload(exc: Exception) -> dict[str, object]:
    payload: dict[str, object] = {
        "status": "error",
        # Preserve the established deterministic error discriminator while
        # adding a stable, low-cardinality category for recovery decisions.
        "error": type(exc).__name__,
        "category": exception_error_kind(exc),
        "message": _scrub_model_error_message(exc),
    }
    if isinstance(exc, DraftFileConflictError):
        reason_code = exc.reason_code
        path = exc.path
        if reason_code in DRAFT_PATCH_CONFLICT_REASON_CODES and path is not None:
            payload["reason_code"] = reason_code
            payload["path"] = path
            if reason_code == "replacement_cardinality_mismatch":
                replacement_index = exc.replacement_index
                match_count = exc.match_count
                if (
                    type(replacement_index) is int
                    and 0 <= replacement_index < DRAFT_FILE_PATCH_MAX_REPLACEMENTS
                    and type(match_count) is int
                    and 0 <= match_count <= DRAFT_FILE_PATCH_MAX_MATCH_COUNT
                ):
                    payload["replacement_index"] = replacement_index
                    payload["match_count"] = match_count
                    payload["recovery"] = DRAFT_PATCH_CARDINALITY_RECOVERY
    return payload


def _invoke_site_ai_tool(
    context: SiteAiToolContext,
    name: str,
    arguments: dict[str, object],
) -> dict[str, object]:
    if name == "read_generation_guide":
        return read_generation_guide(str(arguments.get("topic") or "index"))
    if name == "list_draft_files":
        return list_draft_files(context, arguments)
    if name == "read_draft_files":
        return read_draft_files(context, arguments)
    if name == "patch_draft_files":
        return patch_draft_files(context, arguments)
    if name == "write_draft_files":
        return write_draft_files(context, arguments)
    if name == "delete_draft_files":
        return delete_draft_files(context, arguments)
    if name == "induce_page_codec":
        return induce_page_codec(context, arguments)
    if name == "validate_page_codec":
        return validate_page_codec(context, arguments)
    if name == "profile_page_codec":
        return profile_page_codec(context, arguments)
    if name == "scan_page_codec_relations":
        return scan_page_codec_relations(context, arguments)
    if name == "render_page_codec_preview":
        return render_page_codec_preview(context, arguments)
    if name == "merge_page_codecs":
        return merge_page_codecs(context, arguments)
    if name == "query_apex_urls":
        return _query_apex_urls(context, arguments)
    if name == "count_apex_evidence":
        return _count_apex_evidence(context)
    if name == "query_captures":
        return _query_captures(context, arguments)
    if name == "query_artifacts":
        return _query_artifacts(context, arguments)
    if name == "query_system_table":
        return _query_system_table(context, arguments)
    if name == "fetch_artifact_content":
        return _fetch_artifact_content(context, arguments)
    if name == "fetch_capture_summary":
        return _fetch_capture_summary(context, arguments)
    if name == "read_notes":
        return _read_notes(context)
    if name == "list_knowledge":
        return _list_knowledge(context, arguments)
    if name == "read_knowledge":
        return _read_knowledge(context, arguments)
    if name == "update_notes":
        return _update_notes(context, arguments)
    if name == "list_reference_files":
        return _list_reference_files(context, arguments)
    if name == "search_reference_files":
        return _search_reference_files(context, arguments)
    if name == "read_reference_file":
        return _read_reference_file(context, arguments)
    if name == "list_fetch_routes":
        return list_fetch_routes(context, arguments)
    if name == "fetch_live_url":
        return fetch_live_url(context, arguments)
    if name == "validate_candidate":
        return _validate_candidate(context, arguments)
    return {"status": "error", "error": "unknown_tool", "tool": name}


def _tool_model_visibility_forbidden_values(
    context: SiteAiToolContext,
) -> tuple[dict[str, tuple[str, ...]], tuple[str, ...], bool]:
    boundary_values: dict[str, object] = {
        "WEBARCHIVER_SITE_AI_MCP_PACKAGE_PATH": getattr(context, "package_path", None),
        "WEBARCHIVER_SITE_AI_MCP_REFERENCE_ROOT": getattr(
            context, "reference_root", None
        ),
    }
    try:
        bind = context.db.get_bind()
        url = getattr(bind, "url", None)
        render = getattr(url, "render_as_string", None)
        boundary_values["WEBARCHIVER_DATABASE_URL"] = (
            render(hide_password=False) if callable(render) else str(url or "")
        )
    except Exception:
        # Generic DSN/credential patterns remain active even when a test double
        # or disconnected session cannot expose its bind URL.
        pass
    proxy_scan_ready = True
    contextual_proxy_fragments: set[str] = set()
    rows: list[object] = []
    # Lightweight test contexts have no production database authority and no
    # proxy pool to enumerate. A real Session must fail closed if the endpoint
    # inventory cannot be read: regex-only screening does not catch a bare
    # internal host or credential fragment.
    if isinstance(getattr(context, "db", None), Session):
        try:
            from webarchiver.db.models import ProxyEndpoint

            rows = list(
                context.db.query(ProxyEndpoint.proxy_url)
                .filter(ProxyEndpoint.is_deleted.is_(False))
                .all()
            )
        except Exception:
            proxy_scan_ready = False
    for index, row in enumerate(rows):
        proxy_url = (
            row[0] if isinstance(row, tuple) else getattr(row, "proxy_url", None)
        )
        if not isinstance(proxy_url, str) or not proxy_url.strip():
            continue
        proxy_url = proxy_url.strip()
        # Retain the full value even if one component is malformed. Parsing a
        # bad row must never prevent later valid rows from entering the gate.
        boundary_values[f"WEBARCHIVER_PROXY_URL_{index}"] = proxy_url
        try:
            parsed = urlsplit(proxy_url)
            hostname = parsed.hostname
            username = parsed.username
            password = parsed.password
        except ValueError:
            continue
        if hostname:
            boundary_values[f"WEBARCHIVER_PROXY_HOST_{index}"] = hostname
        try:
            port = parsed.port
        except ValueError:
            port = None
        if port is not None:
            contextual_proxy_fragments.add(str(port))
        if username:
            contextual_proxy_fragments.add(username)
        if password:
            boundary_values[f"WEBARCHIVER_PROXY_PASSWORD_{index}"] = password
    return (
        model_boundary_forbidden_values(boundary_values),
        tuple(sorted(contextual_proxy_fragments)),
        proxy_scan_ready,
    )


def _contextual_proxy_fragment_audit(
    value: object,
    *,
    fragments: tuple[str, ...],
) -> dict[str, object]:
    """Detect ambiguous endpoint fragments only inside proxy-shaped fields.

    A bare numeric port or common username can be legitimate page content, a
    record count, or an entity author. Full URLs, endpoint hosts, and passwords
    remain globally forbidden; these shorter fragments require structural
    proxy/endpoint context to avoid blocking unrelated tool results.
    """

    count = 0

    def walk(item: object, *, proxy_context: bool = False) -> None:
        nonlocal count
        if isinstance(item, dict):
            for raw_key, child in item.items():
                key = str(raw_key).strip().casefold().replace("-", "_")
                child_context = proxy_context or "proxy" in key or "endpoint" in key
                if (
                    child_context
                    and isinstance(
                        child,
                        (str, int, float),
                    )
                    and not isinstance(child, bool)
                ):
                    text = str(child).strip()
                    count += sum(1 for fragment in fragments if fragment in text)
                walk(child, proxy_context=child_context)
        elif isinstance(item, (list, tuple)):
            for child in item:
                walk(child, proxy_context=proxy_context)

    if fragments:
        walk(value)
    category_counts = {"proxy_endpoint": count} if count else {}
    return {
        "profile": MODEL_VISIBILITY_AUDIT_PROFILE,
        "passed": count == 0,
        "violation_count": count,
        "category_counts": category_counts,
        "checked_sources": 1,
        "checked_chars": 0,
    }


def build_site_ai_tool_executor(
    context: SiteAiToolContext | None,
) -> ToolExecutor | None:
    if context is None:
        return None
    if (
        getattr(context, "candidate_knowledge_baseline", None) is None
        and getattr(context, "candidate_knowledge_scope_id", None) is not None
        and hasattr(context, "apex_domain_id")
    ):
        from webarchiver.site_ai.review_assets import candidate_knowledge_snapshot

        context.candidate_knowledge_baseline = candidate_knowledge_snapshot(
            apex_domain_id=int(context.apex_domain_id),
            candidate_scope_id=str(context.candidate_knowledge_scope_id),
        )
    if getattr(context, "approved_knowledge_snapshot", None) is None and hasattr(
        context, "apex_domain_id"
    ):
        from webarchiver.site_ai.review_assets import (
            capture_approved_knowledge_snapshot,
            ensure_global_knowledge,
        )

        ensure_global_knowledge()
        context.approved_knowledge_snapshot = capture_approved_knowledge_snapshot()
    phase = getattr(context, "phase", None)
    (
        model_visibility_forbidden,
        contextual_proxy_fragments,
        model_visibility_scan_ready,
    ) = _tool_model_visibility_forbidden_values(context)

    def execute(name: str, arguments: dict[str, object]) -> dict[str, object]:
        if not model_visibility_scan_ready:
            raw_payload: dict[str, object] = {
                "status": "error",
                "error": "model_visibility_scan_unavailable",
            }
        elif name not in _SITE_AI_TOOL_NAMES:
            raw_payload = {"status": "error", "error": "unknown_tool", "tool": name}
        elif not tool_available_in_phase(name, phase):
            raw_payload = phase_blocked_error(phase, name)
        elif (
            name == "read_generation_guide"
            and (
                guide_error := generation_guide_phase_error(
                    canonical_generation_guide_topic(
                        str(arguments.get("topic") or "index")
                    ),
                    phase,
                )
            )
            is not None
        ):
            raw_payload = guide_error
        else:
            try:
                raw_payload = _invoke_site_ai_tool(context, name, arguments)
            except Exception as exc:
                # This executes in the benchmark host process.  A normal
                # process logger is not an audit sink: without an installed
                # handler, logging.lastResort writes the exception and its
                # traceback to the inherited stderr shared with the benchmark
                # terminal (and potentially the CLI).  Keep the exception
                # local, return the scrubbed model payload below, and let the
                # broker's sealed low-cardinality outcome audit record the
                # failure.  Detailed diagnostics may be retained only by a
                # future explicitly bound host audit sink.
                raw_payload = _model_safe_exception_payload(exc)

        try:
            payload = _scrub_model_error_payload(raw_payload)
            if name == "fetch_live_url":
                payload = _scrub_live_fetch_model_body_payload(
                    payload,
                    forbidden_values=model_visibility_forbidden,
                    allowed_literals=(context.apex_hostname,),
                )
            prerequisite_audits = []
            if name == "read_draft_files":
                prerequisite_audits.append(
                    audit_model_visible_tree(
                        context.package_path,
                        forbidden_values=model_visibility_forbidden,
                        allowed_literals=(context.apex_hostname,),
                    )
                )
            audit_value = (
                audit_model_visible_source_value
                if name in MODEL_VISIBLE_SOURCE_TOOL_NAMES
                else audit_model_visible_value
            )
            leakage_audit = merge_model_visibility_audits(
                *prerequisite_audits,
                audit_value(
                    payload,
                    forbidden_values=model_visibility_forbidden,
                    allowed_literals=(context.apex_hostname,),
                ),
                _contextual_proxy_fragment_audit(
                    payload,
                    fragments=contextual_proxy_fragments,
                ),
            )
        except Exception:
            # Fail closed without sending an untrusted audit exception through
            # logging.lastResort.  The fixed response is sufficient for the
            # broker's value-free outcome audit.
            return {
                "status": "error",
                "error": "model_visibility_audit_unavailable",
            }
        if leakage_audit["passed"] is not True:
            return {
                "status": "error",
                "error": "model_visible_leakage_blocked",
                "leakage_audit": leakage_audit,
            }
        return payload

    return execute


def _reference_root_or_error(context: SiteAiToolContext) -> str | None:
    root = str(context.reference_root or "").strip()
    return root or None


def _list_reference_files(
    context: SiteAiToolContext,
    arguments: dict[str, object],
) -> dict[str, object]:
    root = _reference_root_or_error(context)
    if root is None:
        return {
            "status": "error",
            "error": "reference_unavailable",
            "message": "the verified production reference tree is unavailable",
        }
    from webarchiver.site_ai.agent_reference import list_reference_files

    return list_reference_files(
        root,
        expected_sha256=context.reference_sha256,
        prefix=str(arguments.get("prefix") or ""),
        limit=arguments.get("limit", 100),
        offset=arguments.get("offset", 0),
    )


def _read_reference_file(
    context: SiteAiToolContext,
    arguments: dict[str, object],
) -> dict[str, object]:
    root = _reference_root_or_error(context)
    if root is None:
        return {
            "status": "error",
            "error": "reference_unavailable",
            "message": "the verified production reference tree is unavailable",
        }
    from webarchiver.site_ai.agent_reference import read_reference_file

    return read_reference_file(
        root,
        expected_sha256=context.reference_sha256,
        path=str(arguments.get("path") or ""),
        symbol=(
            str(arguments["symbol"]) if arguments.get("symbol") is not None else None
        ),
        offset=arguments.get("offset", 0),
        max_chars=arguments.get("max_chars", 12_000),
    )


def _search_reference_files(
    context: SiteAiToolContext,
    arguments: dict[str, object],
) -> dict[str, object]:
    root = _reference_root_or_error(context)
    if root is None:
        return {
            "status": "error",
            "error": "reference_unavailable",
            "message": "the verified production source snapshot is unavailable",
        }
    from webarchiver.site_ai.agent_reference import search_reference_files

    return search_reference_files(
        root,
        expected_sha256=context.reference_sha256,
        query=str(arguments.get("query") or ""),
        prefix=str(arguments.get("prefix") or ""),
        limit=arguments.get("limit", 50),
        offset=arguments.get("offset", 0),
    )


_CANDIDATE_ISSUE_LIMIT = 12
_CANDIDATE_EXCEPTION_SCAN_LIMIT = 64


def _validate_candidate(
    context: SiteAiToolContext,
    arguments: dict[str, object],
) -> dict[str, object]:
    """Validate the exact active candidate through the host-owned executor."""

    from webarchiver.site_ai.lifecycle_contract import validate_package_contract
    from webarchiver.site_ai.package_tree import (
        PackageTree,
        SITE_AI_CANDIDATE_TREE_LIMITS,
    )

    if arguments:
        return _candidate_validation_error(
            "invalid_tool_arguments",
            issues=[
                _candidate_issue(
                    stage="request",
                    kind="UnexpectedArguments",
                    message="validate_candidate accepts exactly an empty object",
                )
            ],
        )

    root = str(context.package_path or "").strip()
    if not root:
        return _candidate_validation_error(
            "validation_unavailable",
            issues=[
                _candidate_issue(
                    stage="configuration",
                    kind="CandidateUnavailable",
                    message="the active candidate directory is unavailable",
                )
            ],
        )

    try:
        tree = PackageTree.capture(root, limits=SITE_AI_CANDIDATE_TREE_LIMITS)
    except Exception as exc:
        return _candidate_validation_error(
            "validation_failed",
            issues=_candidate_exception_issues(exc, stage="capture"),
        )
    digest = tree.digest

    global_limits = context.global_limits
    if global_limits is None:
        return _candidate_validation_error(
            "validation_unavailable",
            digest=digest,
            issues=[
                _candidate_issue(
                    stage="configuration",
                    kind="LimitsUnavailable",
                    message="global lifecycle limits are unavailable",
                )
            ],
        )

    try:
        contract = validate_package_contract(
            tree,
            global_limits=global_limits,
        )
    except Exception as exc:
        return _candidate_validation_error(
            "validation_failed",
            digest=digest,
            issues=_candidate_exception_issues(exc, stage="static"),
        )

    validator = context.candidate_validator
    validation_scope = "static"
    if validator is not None:
        try:
            proof = validator(contract)
        except Exception as exc:
            return _candidate_validation_error(
                "validation_failed",
                digest=digest,
                issues=_candidate_exception_issues(exc, stage="dynamic"),
            )

        proof_error = _candidate_proof_error(contract, proof)
        if proof_error is not None:
            return _candidate_validation_error(
                "validation_unavailable",
                digest=digest,
                issues=[proof_error],
            )
        validation_scope = "static_and_dynamic"

    try:
        PackageTree.capture(
            root,
            limits=SITE_AI_CANDIDATE_TREE_LIMITS,
        ).require_digest(digest)
    except Exception as exc:
        return _candidate_validation_error(
            "validation_failed",
            digest=digest,
            issues=_candidate_exception_issues(exc, stage="stability"),
        )

    return {
        "status": "ok",
        "digest": digest,
        "issues": [],
        "issue_count": 0,
        "issues_omitted": 0,
        "validation_scope": validation_scope,
        "dynamic_validation": (
            "complete" if validator is not None else "deferred_to_frozen_host_pass"
        ),
    }


def _candidate_proof_error(
    contract: ResolvedPackageContract,
    proof: object,
) -> dict[str, object] | None:
    if not isinstance(proof, ValidationResult):
        return _candidate_issue(
            stage="dynamic",
            kind="InvalidValidationProof",
            message="the candidate validator returned an invalid proof",
        )
    if proof.digest != contract.digest:
        return _candidate_issue(
            stage="dynamic",
            kind="ValidationDigestMismatch",
            message="the candidate validator proved a different package digest",
        )
    try:
        observed_limits = dict(proof.effective_limits)
    except (TypeError, ValueError):
        return _candidate_issue(
            stage="dynamic",
            kind="InvalidValidationProof",
            message="the candidate validator returned invalid effective limits",
        )
    expected_limits = dict(contract.effective_limits.validation)
    if observed_limits != expected_limits:
        return _candidate_issue(
            stage="dynamic",
            kind="ValidationLimitsMismatch",
            message="the candidate validator used different effective validation limits",
        )
    return None


def _candidate_validation_error(
    error: str,
    *,
    issues: list[dict[str, object]],
    digest: str | None = None,
) -> dict[str, object]:
    bounded = issues[:_CANDIDATE_ISSUE_LIMIT]
    payload: dict[str, object] = {
        "status": "error",
        "error": error,
        "issues": bounded,
        "issue_count": len(issues),
        "issues_omitted": max(0, len(issues) - len(bounded)),
    }
    if digest is not None:
        payload["digest"] = digest
    return payload


def _candidate_exception_issues(
    exc: Exception,
    *,
    stage: str,
) -> list[dict[str, object]]:
    pending: list[BaseException] = [exc]
    issues: list[dict[str, object]] = []
    scanned = 0
    while pending and scanned < _CANDIDATE_EXCEPTION_SCAN_LIMIT:
        current = pending.pop()
        scanned += 1
        if isinstance(current, BaseExceptionGroup):
            pending.extend(reversed(current.exceptions))
            continue
        category = (
            exception_error_kind(current)
            if isinstance(current, Exception)
            else "internal_error"
        )
        issues.append(
            _candidate_issue(
                stage=stage,
                kind=type(current).__name__,
                category=category,
                message=current,
            )
        )
    if not issues:
        issues.append(
            _candidate_issue(
                stage=stage,
                kind=type(exc).__name__,
                category=exception_error_kind(exc),
                message=exc,
            )
        )
    return issues


def _candidate_issue(
    *,
    stage: str,
    kind: str,
    message: object,
    category: str | None = None,
) -> dict[str, object]:
    issue: dict[str, object] = {
        "stage": str(stage)[:32],
        "kind": str(kind)[:100],
        "message": _scrub_model_error_message(message),
    }
    if category:
        issue["category"] = str(category)[:100]
    return issue


__all__ = [
    "BUILD_PHASE_GUIDE_TOPICS",
    "BUILD_PHASE_TOOL_NAMES",
    "SITE_AI_TOOL_PHASES",
    "SiteAiToolContext",
    "ToolExecutor",
    "build_site_ai_tool_executor",
    "generation_guide_phase_error",
    "guide_topic_available_in_phase",
    "model_safe_error_message",
    "phase_blocked_error",
    "require_site_ai_tool_phase",
    "site_ai_tool_definitions",
    "tool_available_in_phase",
    "write_capture_candidates",
    "write_capture_evidence",
    "write_capture_groups",
]
