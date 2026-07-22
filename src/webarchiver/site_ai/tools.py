from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.site_ai.generation_guide import (
    canonical_generation_guide_topic,
    read_generation_guide,
)
from webarchiver.site_ai.induction_groups import induction_capture_groups
from webarchiver.site_ai.tool_catalog import (
    AUTHOR_DIRECT_TOOL_NAMES,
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


SELECT_PHASE_TOOL_NAMES = frozenset({
    "read_generation_guide",
    "query_apex_urls",
    "count_apex_evidence",
    "query_captures",
    "query_artifacts",
    "query_system_table",
    "query_script_table",
    "fetch_artifact_content",
    "fetch_capture_summary",
    "read_notes",
    "list_knowledge",
    "read_knowledge",
    "update_notes",
    "list_fetch_routes",
    "fetch_live_url",
})
SELECT_PHASE_GUIDE_TOPICS = frozenset({"evidence"})
AUTHOR_PHASE_GUIDE_TOPICS = frozenset()
REPAIR_PHASE_TOOL_NAMES = frozenset()
REPAIR_PHASE_GUIDE_TOPICS = frozenset()
_SITE_AI_TOOL_NAMES = frozenset(str(item["name"]) for item in site_ai_tool_definitions())
AUTHOR_PHASE_TOOL_NAMES = frozenset(AUTHOR_DIRECT_TOOL_NAMES)
_BUILD_DENIED_TOOL_NAMES = frozenset({"query_table"})
BUILD_PHASE_TOOL_NAMES = (
    frozenset(BUILD_DIRECT_TOOL_NAMES)
    | (_SITE_AI_TOOL_NAMES - _BUILD_DENIED_TOOL_NAMES)
    | {BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME}
)
BUILD_PHASE_GUIDE_TOPICS = frozenset(
    {"index", "evidence", "knowledge", "codec", "package", "plans", "finish"}
)
SITE_AI_TOOL_PHASES = frozenset({"build", "select", "write", "author", "repair"})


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
        raise ValueError(
            "site-AI MCP phase must be 'build', 'select', 'write', 'author', or 'repair'"
        )
    return normalized


def tool_available_in_phase(name: str, phase: object) -> bool:
    normalized = _normalize_phase(phase)
    if normalized == "build":
        return name in BUILD_PHASE_TOOL_NAMES
    if normalized == "write":
        return True
    if normalized == "author":
        return name in AUTHOR_PHASE_TOOL_NAMES
    if normalized == "select":
        return name in SELECT_PHASE_TOOL_NAMES
    return normalized == "repair" and name in REPAIR_PHASE_TOOL_NAMES


def guide_topic_available_in_phase(topic: str, phase: object) -> bool:
    normalized = _normalize_phase(phase)
    topic = canonical_generation_guide_topic(topic)
    if normalized == "build":
        return topic in BUILD_PHASE_GUIDE_TOPICS
    if normalized == "write":
        return True
    if normalized == "author":
        return topic in AUTHOR_PHASE_GUIDE_TOPICS
    if normalized == "select":
        return topic in SELECT_PHASE_GUIDE_TOPICS
    return normalized == "repair" and topic in REPAIR_PHASE_GUIDE_TOPICS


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


def build_site_ai_tool_executor(context: SiteAiToolContext | None) -> ToolExecutor | None:
    if context is None:
        return None
    phase = getattr(context, "phase", None)

    def execute(name: str, arguments: dict[str, object]) -> dict[str, object]:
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
            if name == "read_generation_guide":
                return read_generation_guide(
                    str(arguments.get("topic") or "index")
                )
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
                return _merge_page_codecs(arguments)
            if name == "profile_codec_holes":
                return _profile_codec_holes(context, arguments)
            if name == "scan_codec_relations":
                return _scan_codec_relations(context, arguments)
            if name == "validate_draft":
                return _validate_draft(context, arguments)
            return {"status": "error", "error": "unknown_tool", "tool": name}
        except Exception as exc:
            return {"status": "error", "error": type(exc).__name__, "message": str(exc)[:300]}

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
        offset=arguments.get("offset", 0),
        max_chars=arguments.get("max_chars", 12_000),
    )


_DRAFT_VALIDATION_REPORT_KEYS = (
    "profile",
    "status",
    "script_count",
    "codec_count",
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
    "artifact_sha256",
)


def _validate_draft(
    context: SiteAiToolContext,
    arguments: dict[str, object],
) -> dict[str, object]:
    from pydantic import ValidationError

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
                    "scripts": ["0.py"],
                    "codecs": ["0.codec.html"],
                    "router": "router.py",
                    "live_checks": ["..."],
                }
            },
        }

    storage_factory = (
        (lambda: context.storage) if context.storage is not None else None
    )
    try:
        report = validate_agent_draft(
            draft_root=root,
            artifacts=artifacts,
            apex_hostname=context.apex_hostname,
            db=context.db,
            apex_domain_id=context.apex_domain_id,
            storage_factory=storage_factory,
            strict_live_contract=True,
        )
    except DraftValidationError as exc:
        return _bounded_draft_validation_report(exc.report, status="failed")
    return _bounded_draft_validation_report(report, status="ok")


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
        target_limit = 10
        payload["repair_targets"] = [
            _compact_repair_target(target) for target in raw_targets[:target_limit]
        ]
        payload.setdefault("repair_targets_total", len(raw_targets))
        payload["repair_targets_returned"] = min(len(raw_targets), target_limit)
        payload["repair_targets_omitted_from_response"] = max(
            0, len(raw_targets) - target_limit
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
    for key in ("primary_content_evidence", "router_repair_targets"):
        rows = payload.get(key)
        if isinstance(rows, list):
            payload[key] = [_compact_evidence_row(row) for row in rows[:6]]
            payload[f"{key}_total"] = len(rows)
            payload[f"{key}_omitted"] = max(0, len(rows) - 6)
    return payload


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
        "field",
        "source",
        "target",
        "required_action",
        "failure_kind",
        "message",
        "address_offset",
        "address_total",
        "count",
    ):
        if key in value:
            out[key] = value[key]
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
        out["codec_span"] = {
            key: span[key]
            for key in (
                "file",
                "field",
                "match_start",
                "match_end",
                "excerpt",
                "excerpt_truncated",
            )
            if key in span
        }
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
    "AUTHOR_PHASE_GUIDE_TOPICS",
    "AUTHOR_PHASE_TOOL_NAMES",
    "BUILD_PHASE_GUIDE_TOPICS",
    "BUILD_PHASE_TOOL_NAMES",
    "REPAIR_PHASE_GUIDE_TOPICS",
    "REPAIR_PHASE_TOOL_NAMES",
    "SELECT_PHASE_GUIDE_TOPICS",
    "SELECT_PHASE_TOOL_NAMES",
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
