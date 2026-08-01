from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session

from webarchiver.application.failure_payloads import exception_error_kind
from webarchiver.site_ai.contracts import LiveCheck
from webarchiver.site_ai.generation_guide import (
    canonical_generation_guide_topic,
    read_generation_guide,
)
from webarchiver.site_ai.induction_groups import induction_capture_groups
from webarchiver.site_ai.model_visibility import (
    MODEL_VISIBILITY_AUDIT_PROFILE,
    audit_model_visible_source_value,
    audit_model_visible_value,
    merge_model_visibility_audits,
    model_boundary_forbidden_values,
)
from webarchiver.site_ai.tool_catalog import (
    BUILD_DIRECT_TOOL_NAMES,
    BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    site_ai_tool_definitions,
)
from webarchiver.site_ai.tool_codec import (
    _apex_html_samples,
    _assert_codec,
    _canonicalize_codec,
    _edit_codec_contract,
    _induce_page_codec,
    _merge_page_codecs,
    _profile_codec_holes,
    _render_codec_preview,
    _scan_codec_relations,
    _validate_codec,
)
from webarchiver.site_ai.tool_draft_files import (
    delete_draft_files,
    list_draft_files,
    read_draft_files,
    write_draft_files,
)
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
    _query_script_table,
    _query_system_table,
    _query_table,
)


_SITE_AI_TOOL_NAMES = frozenset(str(item["name"]) for item in site_ai_tool_definitions())
_BUILD_DENIED_TOOL_NAMES = frozenset({"query_table"})
BUILD_PHASE_TOOL_NAMES = (
    frozenset(BUILD_DIRECT_TOOL_NAMES)
    | (_SITE_AI_TOOL_NAMES - _BUILD_DENIED_TOOL_NAMES)
    | {BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME}
)
BUILD_PHASE_GUIDE_TOPICS = frozenset(
    {"index", "evidence", "knowledge", "codec", "package", "plans", "finish"}
)
SITE_AI_TOOL_PHASES = frozenset({"build"})


_LOGGER = logging.getLogger(__name__)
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
    {"error", "failed", "failure", "invalid", "invalid_codec", "validation_failed"}
)
_ENV_CONNECTION_RE = re.compile(
    r"""(?ix)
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
    """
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
_URL_USERINFO_RE = re.compile(
    r"(?i)\b(?P<scheme>[a-z][a-z0-9+.-]*://)[^/\s]+@"
)
_URL_QUERY_SECRET_RE = re.compile(
    r"(?i)(?P<label>[?&](?:access_token|api_key|key|password|passwd|secret|signature|token)=)[^&#\s]+"
)
_NAMED_SECRET_RE = re.compile(
    r"""(?ix)
    \b(?P<label>authorization|api[_-]?key|password|passwd|secret|token)
    \s*(?:=|:)\s*
    (?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;]+)
    """
)
_CONNECTION_VALUE_RE = re.compile(
    r"""(?ix)
    \b(?P<label>
        data\s+source|database|dbname|host|hostname|initial\s+catalog|password|
        passwd|port|pwd|server|uid|user(?:\s+id|name)?
    )
    \s*=\s*
    (?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;]+)
    """
)
_PROXY_URL_RE = re.compile(
    r"""(?ix)
    (?P<label>\bproxy\b(?:\s+(?:endpoint|host|server|url))?\s*(?:=|:|at|is|via)?\s*)
    (?:https?|socks4a?|socks5h?)://[^\s'"<>]+
    """
)
_PROXY_ENDPOINT_RE = re.compile(
    r"""(?ix)
    (?P<label>\bproxy\b(?:\s+(?:endpoint|host|server))?\s*(?:=|:|at|is|via)?\s*)
    (?:
        (?:
            \[[0-9a-f:.]+\]|localhost|(?:\d{1,3}\.){3}\d{1,3}|
            [a-z0-9-]+(?:\.[a-z0-9-]+)+
        )(?::\d{1,5})?
        |
        [a-z0-9-]+:\d{1,5}
    )
    """
)
_SERVER_AT_RE = re.compile(
    r"""(?ix)
    (?P<label>\b(?:host|proxy|server)\s+(?:at|is)\s*)
    (?:"[^"]+"|'[^']+'|\[[0-9a-f:.]+\]|[a-z0-9.-]+)
    """
)
_NETWORK_ENDPOINT_RE = re.compile(
    r"""(?ix)
    (?<![\w.])
    (?:
        \[[0-9a-f:.]+\]|localhost|(?:\d{1,3}\.){3}\d{1,3}|
        [a-z0-9-]+(?:\.[a-z0-9-]+)+
    ):\d{1,5}\b
    """
)
_IP_ADDRESS_RE = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
_LABELED_PORT_RE = re.compile(
    r"(?i)\b(?P<label>port\s*(?:=|:|is)?\s*)\d{1,5}\b"
)
_HTTP_URL_RE = re.compile(r"(?i)\bhttps?://[^\s'\"<>]+")
_FILE_URL_RE = re.compile(r"""(?i)\bfile:(?://)?/[^\s'"<>]+""")
_QUOTED_ABSOLUTE_PATH_RE = re.compile(
    r"(?P<quote>['\"])(?:/(?!/)[^'\"\r\n]+|[a-zA-Z]:\\[^'\"\r\n]+|\\\\[^'\"\r\n]+)(?P=quote)"
)
_WINDOWS_ABSOLUTE_PATH_RE = re.compile(
    r"(?i)(?<![\w])(?:[a-z]:\\|\\\\)[^\s'\"<>|]+"
)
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
    storage: Any | None = None
    archive_service: Any | None = None
    package_path: str | None = None
    reference_root: str | None = None
    script_table_names: tuple[str, ...] = ()
    review_events: list[dict[str, object]] = field(default_factory=list)
    # Per-session raw artifact ranges already disclosed to the model.  This is
    # an efficiency guard, not a total exploration budget: callers may request
    # any non-overlapping range when a compact summary is insufficient.
    artifact_read_ranges: dict[int, list[tuple[int, int]]] = field(default_factory=dict)
    # Host-captured virtual candidate path -> SHA-256 at session start. Knowledge
    # tools expose only topics whose current digest differs from this baseline.
    candidate_knowledge_baseline: dict[str, str] | None = None
    # Draft-relative codec path -> session-local induction provenance. The
    # codec tools use this only to require an independent same-structure
    # holdout after a codec was induced in this context; pre-existing codecs
    # have no entry and retain their existing validation behavior.
    codec_induction_evidence: dict[
        str, tuple[dict[str, object], ...]
    ] = field(default_factory=dict)
    # Successful independent holdouts are bound to both the current codec bytes
    # and the induction evidence.  The host persists these maps outside the
    # model-visible draft so a resumed Codex turn cannot bypass the finish gate.
    codec_induction_certifications: dict[str, dict[str, str]] = field(
        default_factory=dict
    )
    induction_state_path: str | None = None
    phase: str | None = None


ToolExecutor = Callable[[str, dict[str, object]], dict[str, object]]


def write_capture_candidates(
    context: SiteAiToolContext | None,
    *,
    limit: int = 10,
) -> list[dict[str, object]]:
    """Return bounded, unique-URL captures proven decodable by induction's loader."""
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
    """Return bounded same-route/same-DOM induction groups without raw HTML."""

    return _compact_capture_groups(
        induction_capture_groups(_write_capture_samples(context, limit=limit)),
        limit=limit,
    )


def _write_capture_samples(
    context: SiteAiToolContext | None,
    *,
    limit: int,
) -> list[dict[str, object]]:
    """Load distinct captures in the same live-first order as write evidence."""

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
        for item in ((apex.notes_json or {}).get("site_ai_live_capture_ids", []) if apex else [])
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


def phase_blocked_error(phase: object, tool: str, *, topic: str | None = None) -> dict[str, object]:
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

    This is strictly the model-facing boundary.  The original exception stays
    intact for ``logger.exception`` and host diagnostics.  Redaction precedes
    truncation so a credential or DSN crossing the output boundary cannot leak
    as a partial value.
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
                or (
                    "error" in value
                    and value.get("error") not in (None, "", False)
                )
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


def _model_safe_exception_payload(exc: Exception) -> dict[str, object]:
    return {
        "status": "error",
        # Preserve the established deterministic error discriminator while
        # adding a stable, low-cardinality category for recovery decisions.
        "error": type(exc).__name__,
        "category": exception_error_kind(exc),
        "message": _scrub_model_error_message(exc),
    }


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
    if name == "write_draft_files":
        return write_draft_files(context, arguments)
    if name == "delete_draft_files":
        return delete_draft_files(context, arguments)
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
    if name == "query_table":
        return _query_table(context, arguments)
    if name == "query_script_table":
        return _query_script_table(context, arguments)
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
    if name == "induce_page_codec":
        return _induce_page_codec(context, arguments)
    if name == "assert_codec":
        return _assert_codec(context, arguments)
    if name == "canonicalize_codec":
        return _canonicalize_codec(context, arguments)
    if name == "edit_codec_contract":
        return _edit_codec_contract(context, arguments)
    if name == "validate_codec":
        return _validate_codec(context, arguments)
    if name == "render_codec_preview":
        return _render_codec_preview(arguments)
    if name == "merge_page_codecs":
        return _merge_page_codecs(context, arguments)
    if name == "profile_codec_holes":
        return _profile_codec_holes(context, arguments)
    if name == "scan_codec_relations":
        return _scan_codec_relations(context, arguments)
    if name == "validate_draft":
        return _validate_draft(context, arguments)
    if name == "execute_live_check":
        return _execute_live_check(context, arguments)
    if name == "execute_plan_check":
        return _execute_plan_check(context, arguments)
    return {"status": "error", "error": "unknown_tool", "tool": name}


def _tool_model_visibility_forbidden_values(
    context: SiteAiToolContext,
) -> tuple[dict[str, tuple[str, ...]], tuple[str, ...], bool]:
    boundary_values: dict[str, object] = {
        "WEBARCHIVER_SITE_AI_MCP_PACKAGE_PATH": getattr(
            context, "package_path", None
        ),
        "WEBARCHIVER_SITE_AI_MCP_REFERENCE_ROOT": getattr(
            context, "reference_root", None
        ),
        "WEBARCHIVER_SITE_AI_MCP_INDUCTION_STATE_PATH": getattr(
            context, "induction_state_path", None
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
            row[0]
            if isinstance(row, tuple)
            else getattr(row, "proxy_url", None)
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
                if child_context and isinstance(
                    child,
                    (str, int, float),
                ) and not isinstance(child, bool):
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


def build_site_ai_tool_executor(context: SiteAiToolContext | None) -> ToolExecutor | None:
    if context is None:
        return None
    if (
        getattr(context, "candidate_knowledge_baseline", None) is None
        and hasattr(context, "apex_domain_id")
    ):
        from webarchiver.site_ai.review_assets import candidate_knowledge_snapshot

        context.candidate_knowledge_baseline = candidate_knowledge_snapshot(
            apex_domain_id=int(context.apex_domain_id)
        )
    phase = getattr(context, "phase", None)
    (
        model_visibility_forbidden,
        contextual_proxy_fragments,
        model_visibility_scan_ready,
    ) = _tool_model_visibility_forbidden_values(context)

    def execute(name: str, arguments: dict[str, object]) -> dict[str, object]:
        if not model_visibility_scan_ready:
            return {
                "status": "error",
                "error": "model_visibility_scan_unavailable",
            }
        if name not in _SITE_AI_TOOL_NAMES:
            return {"status": "error", "error": "unknown_tool", "tool": name}
        if not tool_available_in_phase(name, phase):
            return phase_blocked_error(phase, name)
        if name == "read_generation_guide":
            topic = canonical_generation_guide_topic(
                str(arguments.get("topic") or "index")
            )
            guide_error = generation_guide_phase_error(topic, phase)
            if guide_error is not None:
                return guide_error
        try:
            payload = _scrub_model_error_payload(
                _invoke_site_ai_tool(context, name, arguments)
            )
            audit_value = (
                audit_model_visible_source_value
                if name == "read_reference_file"
                else audit_model_visible_value
            )
            leakage_audit = merge_model_visibility_audits(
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
            if leakage_audit["passed"] is not True:
                _LOGGER.error(
                    "site-AI MCP model-visible leakage blocked: tool=%s categories=%s",
                    name,
                    sorted(leakage_audit["category_counts"]),
                )
                return {
                    "status": "error",
                    "error": "model_visible_leakage_blocked",
                    "leakage_audit": leakage_audit,
                }
            return payload
        except Exception as exc:
            _LOGGER.exception(
                "site-AI MCP tool execution failed: tool=%s phase=%s",
                name,
                _normalize_phase(phase),
            )
            return _model_safe_exception_payload(exc)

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
        path=str(arguments.get("path") or ""),
        symbol=(
            str(arguments["symbol"])
            if arguments.get("symbol") is not None
            else None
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
        query=str(arguments.get("query") or ""),
        prefix=str(arguments.get("prefix") or ""),
        limit=arguments.get("limit", 50),
        offset=arguments.get("offset", 0),
    )


_DRAFT_VALIDATION_REPORT_KEYS = (
    "profile",
    "status",
    "script_count",
    "codec_count",
    "active_crawl",
    "historical_sample_count",
    "runtime_contract_checks",
    "runtime_contract_issues",
    "issues",
    "repair_targets",
    "repair_targets_total",
    "repair_targets_omitted",
    "repair_target_page",
    "semantic_review_targets",
    "shared_markup_counts",
    "exact_equal_relation_counts",
    "duplicate_stored_address_counts",
    "router_repair_targets",
    "live_check_contracts",
    "live_check_contract_issues",
    "primary_content_evidence",
    "target_routing",
    "induction_holdout",
    "source_capture_provenance",
    "generated_code_capability_policy",
    "artifact_sha256",
)

# Keep validation responses small while returning enough independently useful
# fixes for one edit cycle. Selection below spreads this budget across files and
# target kinds so a large early codec cannot hide later work.
_DRAFT_VALIDATION_REPAIR_TARGET_LIMIT = 24


class _LiveCheckBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    checks: list[LiveCheck] = Field(min_length=1)


class _PlanCheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plans: dict[str, int | None | dict[str, object]] = Field(min_length=1)


def _validate_draft(
    context: SiteAiToolContext,
    arguments: dict[str, object],
) -> dict[str, object]:
    from webarchiver.site_ai.agent_draft_validation import (
        DraftValidationError,
        validate_agent_draft,
    )
    from webarchiver.site_ai.agent_lease import FinishArtifacts

    root = str(context.package_path or "").strip()
    if not root:
        return {
            "status": "error",
            "error": "draft_unavailable",
            "message": "validate_draft requires an active draft package path",
        }
    try:
        artifacts = FinishArtifacts.model_validate(arguments.get("artifacts"))
    except ValidationError as exc:
        return {
            "status": "error",
            "error": "invalid_artifacts",
            "issues": [
                {
                    "path": ".".join(str(part) for part in row.get("loc", ())),
                    "message": str(row.get("msg") or "")[:300],
                    "type": str(row.get("type") or "")[:100],
                }
                for row in exc.errors(include_url=False)[:64]
            ],
            "issue_count": exc.error_count(),
            "expected_shape": {
                "artifacts": {
                    "scripts": ["N.py"],
                    "codecs": ["N.codec.html"],
                    "router": "router.py",
                    "active_crawl": {
                        "worthwhile": False,
                        "reason": "evidence-backed concise reason",
                    },
                    "plans": {},
                    "live_checks": [
                        {
                            "url": "https://...",
                            "page_type": "...",
                            "page_role": "listing",
                            "crawler": "N.py",
                            "source_capture_ids": [1],
                            "record_types": ["..."],
                            "required_fields": ["next_url", "..."],
                            "inline_entity_fields": ["..."],
                            "pagination": {
                                "next_url_field": "next_url",
                                "target_crawler": "N.py",
                            },
                            "reason": "evidence-backed reason",
                        }
                    ],
                    "knowledge": {"no_candidate_reason": "concrete reason"},
                }
            },
        }

    storage_factory = (
        (lambda: context.storage) if context.storage is not None else None
    )
    from webarchiver.site_ai.induction_state import INDUCTION_STATE_PROFILE

    induction_state = {
        "profile": INDUCTION_STATE_PROFILE,
        "evidence": dict(context.codec_induction_evidence),
        "certifications": dict(context.codec_induction_certifications),
    }
    try:
        report = validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname=context.apex_hostname,
            db=context.db,
            apex_domain_id=context.apex_domain_id,
            storage_factory=storage_factory,
            strict_live_contract=True,
            induction_state=induction_state,
        )
    except DraftValidationError as exc:
        result = _bounded_draft_validation_report(exc.report, status="failed")
    else:
        result = _bounded_draft_validation_report(report, status="ok")
    result["live_check_request"] = {
        "checks": [
            check.model_dump(mode="json", exclude_none=True)
            for check in artifacts.live_checks
        ]
    }
    result["live_check_instruction"] = (
        "After status=ok, pass the complete live_check_request to execute_live_check "
        "when checks cover listing discovery/pagination, runtime-enriched primary content, "
        "or expect_media=true; every check must pass. Repeat both checks after later changes "
        "to checked behavior or declarations. The tool is stateless; {} or an empty checks "
        "array is invalid, and final handoff never calls it implicitly."
    )
    if artifacts.plans:
        result["plan_check_request"] = {"plans": artifacts.plans}
        result["plan_check_instruction"] = (
            "Because this draft declares plans, pass the complete plan_check_request "
            "to execute_plan_check after the latest plan mutation. It is explicit, "
            "bounded, rollback-only, and never runs during final handoff."
        )
    return result


def _execute_live_check(
    context: SiteAiToolContext,
    arguments: dict[str, object],
) -> dict[str, object]:
    """Execute the complete declared live-check set from the current draft.

    Running the array together preserves cross-route flow evidence and the
    check's shared budget semantics. Final handoff does not call it implicitly.
    """

    from webarchiver.site_ai.draft_live_gate import run_draft_live_gate
    from webarchiver.site_ai.tool_live_fetch import live_explore_enabled

    if not live_explore_enabled():
        return {"status": "error", "error": "live_exploration_disabled"}
    root = str(context.package_path or "").strip()
    if not root:
        return {
            "status": "error",
            "error": "draft_unavailable",
            "message": "execute_live_check requires an active draft package path",
        }
    try:
        request = _LiveCheckBatchRequest.model_validate(arguments)
    except ValidationError as exc:
        return {
            "status": "error",
            "error": "invalid_checks",
            "issues": [
                {
                    "path": ".".join(str(part) for part in row.get("loc", ())),
                    "message": str(row.get("msg") or "")[:300],
                    "type": str(row.get("type") or "")[:100],
                }
                for row in exc.errors(include_url=False)[:64]
            ],
            "issue_count": exc.error_count(),
            "expected_shape": {
                "checks": [
                    {
                        "url": "https://...",
                        "page_type": "...",
                        "page_role": "listing|detail|other",
                        "crawler": "N.py",
                        "source_capture_ids": [1],
                        "record_types": ["..."],
                        "required_fields": ["source_url", "..."],
                    }
                ]
            },
        }
    report = run_draft_live_gate(
        context.db,
        draft_root=root,
        checks=request.checks,
        apex_hostname=context.apex_hostname,
    )
    return report


def _execute_plan_check(
    context: SiteAiToolContext,
    arguments: dict[str, object],
) -> dict[str, object]:
    """Execute declared plans explicitly in a rollback-only production sandbox."""

    from webarchiver.site_ai.draft_plan_gate import run_draft_plan_gate
    from webarchiver.site_ai.tool_live_fetch import live_explore_enabled

    if not live_explore_enabled():
        return {"status": "error", "error": "live_exploration_disabled"}
    root = str(context.package_path or "").strip()
    if not root:
        return {
            "status": "error",
            "error": "draft_unavailable",
            "message": "execute_plan_check requires an active draft package path",
        }
    try:
        request = _PlanCheckRequest.model_validate(arguments)
    except ValidationError as exc:
        return {
            "status": "error",
            "error": "invalid_plans",
            "issues": [
                {
                    "path": ".".join(str(part) for part in row.get("loc", ())),
                    "message": str(row.get("msg") or "")[:300],
                    "type": str(row.get("type") or "")[:100],
                }
                for row in exc.errors(include_url=False)[:64]
            ],
            "issue_count": exc.error_count(),
            "expected_shape": {
                "plans": {"plans.py:function": None},
            },
        }
    return run_draft_plan_gate(
        context.db,
        draft_root=root,
        plans=request.plans,
        apex_hostname=context.apex_hostname,
    )


def _bounded_draft_validation_report(
    report: dict[str, object],
    *,
    status: str,
) -> dict[str, object]:
    payload = {
        key: report[key]
        for key in _DRAFT_VALIDATION_REPORT_KEYS
        if key in report
    }
    payload["status"] = status
    raw_issues = payload.get("issues")
    if isinstance(raw_issues, list):
        issue_limit = 12
        payload["issues"] = [str(issue)[:220] for issue in raw_issues[:issue_limit]]
        payload["issue_count"] = len(raw_issues)
        payload["issues_omitted"] = max(0, len(raw_issues) - issue_limit)
    for key in ("runtime_contract_checks", "runtime_contract_issues"):
        rows = payload.get(key)
        if isinstance(rows, list):
            payload[key] = [_compact_contract_row(row) for row in rows[:6]]
            payload[f"{key}_total"] = len(rows)
            payload[f"{key}_omitted"] = max(0, len(rows) - 6)
    raw_targets = payload.get("repair_targets")
    if isinstance(raw_targets, list):
        target_limit = _DRAFT_VALIDATION_REPAIR_TARGET_LIMIT
        selected_targets = _stratified_repair_targets(
            raw_targets,
            limit=target_limit,
        )
        payload["repair_targets"] = [
            _compact_repair_target(target) for target in selected_targets
        ]
        payload.setdefault("repair_targets_total", len(raw_targets))
        payload["repair_targets_returned"] = len(selected_targets)
        payload["repair_targets_omitted_from_response"] = max(
            0, len(raw_targets) - len(selected_targets)
        )
    raw_semantic = payload.get("semantic_review_targets")
    if isinstance(raw_semantic, dict):
        counts: dict[str, int] = {}
        compact_semantic: dict[str, list[str]] = {}
        for codec, fields in raw_semantic.items():
            values = [str(field) for field in fields] if isinstance(fields, list) else []
            counts[str(codec)] = len(values)
            compact_semantic[str(codec)] = values[:6]
        payload["semantic_review_targets"] = compact_semantic
        payload["semantic_review_target_counts"] = counts
    raw_live = payload.get("live_check_contracts")
    if isinstance(raw_live, list):
        payload["live_check_contracts"] = [
            _compact_live_contract(row) for row in raw_live[:6]
        ]
        payload["live_check_contracts_total"] = len(raw_live)
        payload["live_check_contracts_omitted"] = max(0, len(raw_live) - 6)
    rows = payload.get("primary_content_evidence")
    if isinstance(rows, list):
        payload["primary_content_evidence"] = [
            _compact_evidence_row(row) for row in rows[:6]
        ]
        payload["primary_content_evidence_total"] = len(rows)
        payload["primary_content_evidence_omitted"] = max(0, len(rows) - 6)
    rows = payload.get("router_repair_targets")
    if isinstance(rows, list):
        payload["router_repair_targets"] = [
            _compact_repair_target(row) for row in rows[:6]
        ]
        payload["router_repair_targets_total"] = len(rows)
        payload["router_repair_targets_omitted"] = max(0, len(rows) - 6)
    provenance = payload.get("source_capture_provenance")
    if isinstance(provenance, dict):
        payload["source_capture_provenance"] = (
            _compact_source_capture_provenance(provenance)
        )
    return payload


def _stratified_repair_targets(
    values: list[object],
    *,
    limit: int,
) -> list[object]:
    """Select a deterministic, file- and kind-balanced target subset.

    Selection rotates across codec/file owners, then across kinds within each
    owner. Sorting the chosen indexes before projection retains the validator's
    original relative order without allowing an early high-volume owner to
    consume the complete response budget.
    """

    bounded_limit = max(0, int(limit))
    if len(values) <= bounded_limit:
        return list(values)
    if bounded_limit == 0:
        return []

    owner_kinds: dict[tuple[str, str], dict[str, list[int]]] = {}
    for index, value in enumerate(values):
        owner, kind = _repair_target_stratum(value)
        owner_kinds.setdefault(owner, {}).setdefault(kind, []).append(index)

    bucket_offsets = {
        (owner, kind): 0
        for owner, kinds in owner_kinds.items()
        for kind in kinds
    }
    kind_offsets = {owner: 0 for owner in owner_kinds}
    selected_indexes: list[int] = []

    while len(selected_indexes) < bounded_limit:
        made_progress = False
        for owner, kinds in owner_kinds.items():
            kind_names = tuple(kinds)
            start = kind_offsets[owner]
            for distance in range(len(kind_names)):
                kind_index = (start + distance) % len(kind_names)
                kind = kind_names[kind_index]
                bucket = kinds[kind]
                offset_key = (owner, kind)
                bucket_offset = bucket_offsets[offset_key]
                if bucket_offset >= len(bucket):
                    continue
                selected_indexes.append(bucket[bucket_offset])
                bucket_offsets[offset_key] = bucket_offset + 1
                kind_offsets[owner] = (kind_index + 1) % len(kind_names)
                made_progress = True
                break
            if len(selected_indexes) >= bounded_limit:
                break
        if not made_progress:
            break

    return [values[index] for index in sorted(selected_indexes)]


def _repair_target_stratum(value: object) -> tuple[tuple[str, str], str]:
    if not isinstance(value, dict):
        return (("unscoped", ""), "unknown")
    codec = value.get("codec")
    if isinstance(codec, str) and codec:
        owner = ("codec", codec)
    else:
        file_name = value.get("file")
        owner = (
            ("file", file_name)
            if isinstance(file_name, str) and file_name
            else ("unscoped", "")
        )
    kind = value.get("kind")
    return owner, kind if isinstance(kind, str) and kind else "unknown"


def _compact_contract_row(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {"value": str(value)[:300]}
    out = {
        key: value[key]
        for key in (
            "codec",
            "crawler",
            "sample_index",
            "capture_id",
            "url",
            "status",
            "failure_kind",
            "message",
            "record_view",
            "render",
            "runtime_enrichment_fields_deferred_to_live",
        )
        if key in value
    }
    evidence = value.get("evidence")
    if isinstance(evidence, dict):
        out["evidence"] = _compact_evidence(evidence)
    return out


def _compact_repair_target(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {"value": str(value)[:300]}
    out: dict[str, object] = {}
    for key in (
        "codec",
        "kind",
        "file",
        "error",
        "required_export",
        "replace_entire_file",
        "codec_sha256",
        "field",
        "source",
        "target",
        "status",
        "round_trip_equal",
        "required_action",
        "drift_kind",
        "reason",
        "failure_kind",
        "message",
        "address_offset",
        "address_total",
        "count",
        "successful_capture_ids",
        "failing_capture_ids",
        "structure_group_id",
        "recommended_capture_ids",
        "shape_count",
    ):
        if key in value:
            out[key] = value[key]
    for key in (
        "expected",
        "observed",
        "expected_meta",
        "observed_meta",
        "first_difference",
        "round_trip_difference",
        "error_meta",
    ):
        if key in value:
            out[key] = value[key]
    for key in ("allowed_scripts", "sample_urls", "common_tags"):
        items = value.get(key)
        if isinstance(items, list):
            out[key] = [str(item)[:300] for item in items[:12]]
            if len(items) > 12:
                out[f"{key}_omitted"] = len(items) - 12
    expected_routes = value.get("expected_routes")
    if isinstance(expected_routes, list):
        out["expected_routes"] = [
            {
                key: str(route[key])[:300]
                for key in ("url", "script")
                if key in route
            }
            for route in expected_routes[:8]
            if isinstance(route, dict)
        ]
        if len(expected_routes) > 8:
            out["expected_routes_omitted"] = len(expected_routes) - 8
    structure_groups = value.get("structure_groups")
    if isinstance(structure_groups, list):
        out["structure_groups"] = [
            _compact_router_structure_group(group)
            for group in structure_groups[:8]
            if isinstance(group, dict)
        ]
        if len(structure_groups) > 8:
            out["structure_groups_omitted"] = len(structure_groups) - 8
    common_shape = value.get("common_shape")
    if isinstance(common_shape, list):
        out["common_shape"] = common_shape[:12]
        if len(common_shape) > 12:
            out["common_shape_omitted"] = len(common_shape) - 12
    profiled_values = value.get("profiled_values")
    if isinstance(profiled_values, list):
        out["profiled_values"] = [str(item)[:180] for item in profiled_values[:8]]
        if len(profiled_values) > 8:
            out["profiled_values_omitted"] = len(profiled_values) - 8
    elif profiled_values is not None:
        out["profiled_values"] = profiled_values
    sample = value.get("sample")
    if isinstance(sample, dict):
        out["sample"] = {
            key: sample[key]
            for key in ("index", "capture_id", "url")
            if key in sample
        }
    samples = value.get("samples")
    if isinstance(samples, list):
        out["samples"] = [
            {
                key: sample[key]
                for key in ("index", "capture_id", "url")
                if key in sample
            }
            for sample in samples[:8]
            if isinstance(sample, dict)
        ]
        if len(samples) > 8:
            out["samples_omitted"] = len(samples) - 8
    addresses = value.get("addresses")
    if isinstance(addresses, list):
        out["addresses"] = [str(item)[:180] for item in addresses[:8]]
        if len(addresses) > 8:
            out["addresses_omitted"] = len(addresses) - 8
    evidence = value.get("evidence")
    if isinstance(evidence, dict):
        out["evidence"] = _compact_evidence(evidence)
    span = value.get("codec_span")
    if isinstance(span, dict):
        out["codec_span"] = _compact_codec_span(span)
    return out


def _compact_router_structure_group(value: dict[str, object]) -> dict[str, object]:
    out = {
        key: str(value[key])[:300]
        for key in ("group_id", "route_pattern")
        if key in value
    }
    for key in ("capture_ids", "recommended_capture_ids"):
        items = value.get(key)
        if isinstance(items, list):
            out[key] = [
                int(item)
                for item in items[:12]
                if isinstance(item, int) and not isinstance(item, bool)
            ]
    urls = value.get("sample_urls")
    if isinstance(urls, list):
        out["sample_urls"] = [str(item)[:300] for item in urls[:4]]
    return out


def _compact_codec_span(value: dict[str, object]) -> dict[str, object]:
    out = {
        key: value[key]
        for key in (
            "file",
            "field",
            "match_kind",
            "occurrence_count",
        )
        if key in value
    }
    spans = value.get("spans")
    if isinstance(spans, list):
        out["spans"] = [
            {
                key: span[key]
                for key in (
                    "match_start",
                    "match_end",
                    "excerpt",
                    "excerpt_start",
                    "excerpt_end",
                    "excerpt_truncated",
                    "sha256",
                )
                if key in span
            }
            for span in spans[:2]
            if isinstance(span, dict)
        ]
        if len(spans) > 2:
            out["spans_omitted"] = len(spans) - 2
    return out


def _compact_source_capture_provenance(
    value: dict[str, object],
) -> dict[str, object]:
    out = {
        key: value[key]
        for key in (
            "profile",
            "result_schema_version",
            "passed",
            "issue_count",
            "issues_omitted",
            "counts",
            "reason_counts",
        )
        if key in value
    }
    checks = value.get("checks")
    if not isinstance(checks, list):
        return out
    compact_checks: list[dict[str, object]] = []
    for raw_check in checks[:8]:
        if not isinstance(raw_check, dict):
            continue
        check = {
            key: raw_check[key]
            for key in ("crawler", "counts", "passed")
            if key in raw_check
        }
        for key in (
            "declared_capture_ids",
            "runtime_enrichment_fields",
            "issues",
        ):
            items = raw_check.get(key)
            if isinstance(items, list):
                check[key] = [
                    item if isinstance(item, int) and not isinstance(item, bool)
                    else str(item)[:160]
                    for item in items[:12]
                ]
                if len(items) > 12:
                    check[f"{key}_omitted"] = len(items) - 12
        for key in ("primary", "auxiliary", "invalid"):
            rows = raw_check.get(key)
            if not isinstance(rows, list):
                continue
            check[key] = [
                {
                    field: (
                        row[field]
                        if isinstance(row[field], (int, bool))
                        or row[field] is None
                        else str(row[field])[:160]
                    )
                    for field in (
                        "capture_id",
                        "capture_kind",
                        "content_type",
                        "reason",
                        "failure_reason",
                        "declaration",
                        "ownership",
                        "routed",
                        "url_matches_check",
                    )
                    if field in row
                }
                for row in rows[:8]
                if isinstance(row, dict)
            ]
            if len(rows) > 8:
                check[f"{key}_omitted"] = len(rows) - 8
        compact_checks.append(check)
    out["checks"] = compact_checks
    if len(checks) > 8:
        out["checks_omitted"] = len(checks) - 8
    return out


def _compact_evidence_row(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {"value": str(value)[:300]}
    out = {
        key: value[key]
        for key in (
            "codec",
            "crawler",
            "url",
            "issues",
            "missing_by_sample",
            "required_action",
            "error",
        )
        if key in value
    }
    if isinstance(out.get("issues"), list):
        out["issues"] = [str(item)[:260] for item in out["issues"][:6]]
    if isinstance(out.get("missing_by_sample"), list):
        out["missing_by_sample"] = out["missing_by_sample"][:6]
    return out


def _compact_live_contract(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {"value": str(value)[:300]}
    out = {
        key: value[key]
        for key in (
            "crawler",
            "codec",
            "record_types",
            "known_field_count",
            "offset",
            "returned",
            "omitted",
            "next_offset",
            "issues",
            "runtime_enrichment_fields",
        )
        if key in value
    }
    fields = value.get("known_fields")
    if isinstance(fields, list):
        out["known_fields"] = [str(field) for field in fields[:24]]
        out["known_fields_omitted"] = max(0, len(fields) - 24)
    return out


def _compact_evidence(value: dict[str, object]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key in (
        "undeclared_fields",
        "missing_fields",
        "record_schema_error",
        "url",
        "status",
        "record_type",
        "failure_kind",
        "required_action",
    ):
        if key in value:
            item = value[key]
            if isinstance(item, list):
                out[key] = [str(entry)[:80] for entry in item[:4]]
                if len(item) > 4:
                    out[f"{key}_omitted"] = len(item) - 4
            else:
                out[key] = str(item)[:360]
    return out


__all__ = [
    "BUILD_PHASE_GUIDE_TOPICS",
    "BUILD_PHASE_TOOL_NAMES",
    "SITE_AI_TOOL_PHASES",
    "SiteAiToolContext",
    "ToolExecutor",
    "build_site_ai_tool_executor",
    "generation_guide_phase_error",
    "guide_topic_available_in_phase",
    "phase_blocked_error",
    "require_site_ai_tool_phase",
    "site_ai_tool_definitions",
    "tool_available_in_phase",
    "write_capture_candidates",
]
