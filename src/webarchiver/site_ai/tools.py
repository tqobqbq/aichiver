from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlparse

from sqlalchemy.orm import Session
from sqlalchemy import text

from webarchiver.db.models import Artifact, ContentTypeCode, FullDomain, GetCapture, Url
from webarchiver.replay.render_interpretation import _decode_with_charset_detection
from webarchiver.site_ai.review_assets import append_review_event, read_global_assets, read_package_assets, write_global_asset, write_package_asset
from webarchiver.site_ai.template_tree.tool import assert_page_against_template, induce_page_template


LOCAL_NOTE_KEYS = {"local_notes", "route_notes", "known_failures"}
SCRIPT_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


@dataclass(slots=True)
class SiteAiToolContext:
    db: Session
    apex_domain_id: int
    apex_hostname: str
    storage: Any | None = None
    archive_service: Any | None = None
    package_path: str | None = None
    script_table_names: tuple[str, ...] = ()
    review_events: list[dict[str, object]] = field(default_factory=list)


ToolExecutor = Callable[[str, dict[str, object]], dict[str, object]]


def site_ai_tool_definitions() -> list[dict[str, object]]:
    return [
        _tool(
            "query_apex_urls",
            "List URLs for the current apex with pagination and compact status fields.",
            {
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
        ),
        _tool(
            "count_apex_evidence",
            "Count URLs and successful captures for the current apex.",
            {},
        ),
        _tool(
            "query_captures",
            "List successful GET captures for the current apex without raw HTML.",
            {
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                "offset": {"type": "integer", "minimum": 0},
            },
        ),
        _tool(
            "query_artifacts",
            "List artifact references reachable from captures for the current apex without returning bytes.",
            {
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                "offset": {"type": "integer", "minimum": 0},
            },
        ),
        _tool(
            "query_system_table",
            "Query an allowed system table view for the current apex; table must be urls, captures, or artifacts.",
            {
                "table": {"type": "string", "enum": ["urls", "captures", "artifacts"]},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
            required=["table"],
        ),
        _tool(
            "query_script_table",
            "Query a reviewed script-owned table by name with pagination; unavailable unless the table is declared in context.",
            {
                "table": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
            required=["table"],
        ),
        _tool(
            "fetch_capture_summary",
            "Return a compact decoded summary for one capture in the current apex.",
            {"capture_id": {"type": "integer", "minimum": 1}},
            required=["capture_id"],
        ),
        _tool(
            "fetch_extra_sample",
            "Capture one extra URL through the platform pipeline and return compact result metadata.",
            {"url": {"type": "string"}},
            required=["url"],
        ),
        _tool(
            "read_notes",
            "Read current local/global notes exposed to generation.",
            {},
        ),
        _tool(
            "write_local_note",
            "Write a package-local note through the reviewed asset surface.",
            {"key": {"type": "string"}, "content": {"type": "string"}},
            required=["key", "content"],
        ),
        _tool(
            "write_global_note",
            "Write the global notes asset through the reviewed asset surface.",
            {"content": {"type": "string"}},
            required=["content"],
        ),
        _tool(
            "declare_change_plan_intent",
            "Record a write or schema intent that must later appear in the LLM authored change_plan.",
            {"intent": {"type": "object", "additionalProperties": True}},
            required=["intent"],
        ),
        _tool(
            "declare_table_change",
            "Declare a custom table create/alter intent for review; the tool does not execute DDL.",
            {"table": {"type": "string"}, "operation": {"type": "string"}, "schema": {"type": "object", "additionalProperties": True}},
            required=["table", "operation"],
        ),
        _tool(
            "declare_global_url_write",
            "Declare URLs that should be written to the global URL table after review.",
            {"urls": {"type": "array", "items": {"type": "string"}}, "reason": {"type": "string"}},
            required=["urls", "reason"],
        ),
        _tool(
            "declare_script_file_write",
            "Declare an additional package script/template file to be materialized after review.",
            {"path": {"type": "string"}, "purpose": {"type": "string"}, "content_summary": {"type": "string"}},
            required=["path", "purpose", "content_summary"],
        ),
        _tool(
            "declare_artifact_write",
            "Declare artifact bytes or references that should be stored after review; the tool records intent only.",
            {"artifact_kind": {"type": "string"}, "reason": {"type": "string"}, "content_summary": {"type": "string"}},
            required=["artifact_kind", "reason", "content_summary"],
        ),
        _tool(
            "declare_capture_artifact_path",
            "Declare that the package should use the platform capture-to-artifact path after review.",
            {"reason": {"type": "string"}, "content_types": {"type": "array", "items": {"type": "string"}}},
            required=["reason"],
        ),
        _tool(
            "induce_page_template",
            "Induce the apex page-structure template from stored HTML captures: returns a compact, "
            "data-forward view — each field with its kind, presence, and a few real sample values "
            "(no raw HTML). Use it to see page structure, then label each field useful vs noise and name it.",
            {
                "limit": {"type": "integer", "minimum": 2, "maximum": 30},
                "full_tree": {"type": "boolean"},
            },
        ),
        _tool(
            "assert_page_against_template",
            "Assert one stored capture against the induced apex template; returns per-field drift "
            "items with status route_mismatch, drift, ok, or low_confidence.",
            {"capture_id": {"type": "integer", "minimum": 1}},
            required=["capture_id"],
        ),
    ]


def build_site_ai_tool_executor(context: SiteAiToolContext | None) -> ToolExecutor | None:
    if context is None:
        return None

    def execute(name: str, arguments: dict[str, object]) -> dict[str, object]:
        try:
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
            if name == "query_script_table":
                return _query_script_table(context, arguments)
            if name == "fetch_capture_summary":
                return _fetch_capture_summary(context, arguments)
            if name == "fetch_extra_sample":
                return _fetch_extra_sample(context, arguments)
            if name == "read_notes":
                return _read_notes(context)
            if name == "write_local_note":
                return _write_local_note(context, arguments)
            if name == "write_global_note":
                return _write_global_note(context, arguments)
            if name == "declare_change_plan_intent":
                return _declare_change_plan_intent(context, arguments)
            if name == "declare_table_change":
                return _declare_change_plan_intent(context, {"intent": {"kind": "table_change", **arguments}})
            if name == "declare_global_url_write":
                return _declare_change_plan_intent(context, {"intent": {"kind": "global_url_write", **arguments}})
            if name == "declare_script_file_write":
                return _declare_change_plan_intent(context, {"intent": {"kind": "script_file_write", **arguments}})
            if name == "declare_artifact_write":
                return _declare_change_plan_intent(context, {"intent": {"kind": "artifact_write", **arguments}})
            if name == "declare_capture_artifact_path":
                return _declare_change_plan_intent(context, {"intent": {"kind": "capture_artifact_path", **arguments}})
            if name == "induce_page_template":
                return _induce_page_template(context, arguments)
            if name == "assert_page_against_template":
                return _assert_page_against_template(context, arguments)
            return {"status": "error", "error": "unknown_tool", "tool": name}
        except Exception as exc:
            return {"status": "error", "error": type(exc).__name__, "message": str(exc)[:300]}

    return execute


def _tool(name: str, description: str, properties: dict[str, object], *, required: list[str] | None = None) -> dict[str, object]:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": properties,
            "required": required or [],
        },
    }


def _query_apex_urls(context: SiteAiToolContext, arguments: dict[str, object]) -> dict[str, object]:
    limit = _bounded_int(arguments.get("limit"), default=25, minimum=1, maximum=100)
    offset = _bounded_int(arguments.get("offset"), default=0, maximum=100_000)
    rows = (
        context.db.query(Url)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .filter(FullDomain.apex_domain_id == context.apex_domain_id, Url.is_deleted.is_(False))
        .order_by(Url.id.asc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    total = (
        context.db.query(Url)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .filter(FullDomain.apex_domain_id == context.apex_domain_id, Url.is_deleted.is_(False))
        .count()
    )
    return {
        "status": "ok",
        "items": [
            {
                "url_id": row.id,
                "url": row.original_url,
                "last_http_status": row.last_http_status,
                "last_error_kind": row.last_error_kind,
                "consecutive_failures": row.consecutive_failures,
                "has_success": row.last_success_at is not None,
            }
            for row in rows
        ],
        "limit": limit,
        "offset": offset,
        "total": total,
    }


def _count_apex_evidence(context: SiteAiToolContext) -> dict[str, object]:
    url_count = (
        context.db.query(Url)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .filter(FullDomain.apex_domain_id == context.apex_domain_id, Url.is_deleted.is_(False))
        .count()
    )
    capture_count = (
        context.db.query(GetCapture)
        .join(Url, Url.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .filter(FullDomain.apex_domain_id == context.apex_domain_id, GetCapture.is_deleted.is_(False))
        .count()
    )
    successful_capture_count = (
        context.db.query(GetCapture)
        .join(Url, Url.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .filter(
            FullDomain.apex_domain_id == context.apex_domain_id,
            GetCapture.is_deleted.is_(False),
            GetCapture.http_status >= 200,
            GetCapture.http_status < 300,
        )
        .count()
    )
    return {
        "status": "ok",
        "apex_hostname": context.apex_hostname,
        "url_count": url_count,
        "capture_count": capture_count,
        "successful_capture_count": successful_capture_count,
    }


def _query_captures(context: SiteAiToolContext, arguments: dict[str, object]) -> dict[str, object]:
    limit = _bounded_int(arguments.get("limit"), default=10, minimum=1, maximum=50)
    offset = _bounded_int(arguments.get("offset"), default=0, maximum=100_000)
    rows = (
        context.db.query(GetCapture, Url, ContentTypeCode.name)
        .join(Url, Url.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .outerjoin(ContentTypeCode, ContentTypeCode.id == GetCapture.content_type_code)
        .filter(FullDomain.apex_domain_id == context.apex_domain_id, GetCapture.is_deleted.is_(False))
        .order_by(GetCapture.id.asc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return {
        "status": "ok",
        "items": [
            {
                "capture_id": capture.id,
                "url": capture.final_url or url.original_url,
                "http_status": capture.http_status,
                "content_type": content_type,
                "has_artifact": capture.artifact_id is not None,
            }
            for capture, url, content_type in rows
        ],
        "limit": limit,
        "offset": offset,
    }


def _query_artifacts(context: SiteAiToolContext, arguments: dict[str, object]) -> dict[str, object]:
    limit = _bounded_int(arguments.get("limit"), default=10, minimum=1, maximum=50)
    offset = _bounded_int(arguments.get("offset"), default=0, maximum=100_000)
    rows = (
        context.db.query(GetCapture, Url, Artifact)
        .join(Url, Url.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .join(Artifact, Artifact.id == GetCapture.artifact_id)
        .filter(
            FullDomain.apex_domain_id == context.apex_domain_id,
            GetCapture.is_deleted.is_(False),
            Artifact.is_deleted.is_(False),
        )
        .order_by(GetCapture.id.asc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return {
        "status": "ok",
        "items": [
            {
                "capture_kind": "get",
                "capture_id": capture.id,
                "url": capture.final_url or url.original_url,
                "artifact_id": artifact.id,
                "storage_path": artifact.storage_path,
                "size_bytes": artifact.size_bytes,
                "content_hash": artifact.content_hash,
            }
            for capture, url, artifact in rows
        ],
        "limit": limit,
        "offset": offset,
    }


def _query_system_table(context: SiteAiToolContext, arguments: dict[str, object]) -> dict[str, object]:
    table = str(arguments.get("table") or "").strip().lower()
    if table == "urls":
        return _query_apex_urls(context, arguments)
    if table == "captures":
        return _query_captures(context, arguments)
    if table == "artifacts":
        return _query_artifacts(context, arguments)
    return {"status": "error", "error": "unsupported_system_table", "table": table}


def _query_script_table(context: SiteAiToolContext, arguments: dict[str, object]) -> dict[str, object]:
    table = str(arguments.get("table") or "").strip()
    if table not in context.script_table_names or not SCRIPT_TABLE_RE.fullmatch(table):
        return {"status": "error", "error": "script_table_not_declared", "table": table}
    limit = _bounded_int(arguments.get("limit"), default=25, minimum=1, maximum=100)
    offset = _bounded_int(arguments.get("offset"), default=0, maximum=100_000)
    rows = context.db.execute(text(f'SELECT * FROM "{table}" LIMIT :limit OFFSET :offset'), {"limit": limit, "offset": offset}).mappings().all()
    return {"status": "ok", "table": table, "items": [_json_compact(dict(row)) for row in rows], "limit": limit, "offset": offset}


def _fetch_capture_summary(context: SiteAiToolContext, arguments: dict[str, object]) -> dict[str, object]:
    capture_id = _required_int(arguments.get("capture_id"), "capture_id")
    row = (
        context.db.query(GetCapture, Url, ContentTypeCode.name)
        .join(Url, Url.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .outerjoin(ContentTypeCode, ContentTypeCode.id == GetCapture.content_type_code)
        .filter(
            FullDomain.apex_domain_id == context.apex_domain_id,
            GetCapture.id == capture_id,
            GetCapture.is_deleted.is_(False),
        )
        .one_or_none()
    )
    if row is None:
        return {"status": "not_found", "capture_id": capture_id}
    capture, url, content_type = row
    summary: dict[str, object] = {
        "status": "ok",
        "capture_id": capture.id,
        "url": capture.final_url or url.original_url,
        "http_status": capture.http_status,
        "content_type": content_type,
    }
    if capture.artifact_id is None or context.storage is None:
        summary["artifact_summary"] = {"available": False}
        return summary
    artifact = context.db.query(Artifact).filter(Artifact.id == capture.artifact_id, Artifact.is_deleted.is_(False)).one_or_none()
    if artifact is None:
        summary["artifact_summary"] = {"available": False}
        return summary
    raw = context.storage.get_bytes(artifact.storage_path)
    decoded, decoded_ok, _ = _decode_with_charset_detection(raw, content_type=content_type or "text/html")
    text = decoded if decoded_ok and decoded is not None else ""
    summary["artifact_summary"] = {
        "available": True,
        "size_bytes": len(raw),
        "text_chars": len(text),
        "preview": " ".join(text.split())[:1000],
    }
    return summary


def _fetch_extra_sample(context: SiteAiToolContext, arguments: dict[str, object]) -> dict[str, object]:
    url = str(arguments.get("url") or "").strip()
    if not url:
        raise ValueError("url is required")
    if not _same_apex(url, context.apex_hostname):
        return {"status": "error", "error": "url_outside_current_apex", "apex_hostname": context.apex_hostname}
    if context.archive_service is None:
        return {"status": "unavailable", "reason": "archive_service_not_configured"}
    result = context.archive_service.capture_url(context.db, url)
    return {"status": "ok", "capture_result": _json_compact(result)}


def _induce_page_template(context: SiteAiToolContext, arguments: dict[str, object]) -> dict[str, object]:
    limit = _bounded_int(arguments.get("limit"), default=10, minimum=2, maximum=30)
    samples = _apex_html_samples(context, limit)
    if len(samples) < 2:
        return {"status": "insufficient_samples", "sample_count": len(samples), "reason": "need_at_least_two_html_captures"}
    return induce_page_template(samples, full_tree=bool(arguments.get("full_tree")))


def _assert_page_against_template(context: SiteAiToolContext, arguments: dict[str, object]) -> dict[str, object]:
    capture_id = _required_int(arguments.get("capture_id"), "capture_id")
    target = _capture_html(context, capture_id)
    if target is None:
        return {"status": "not_found", "capture_id": capture_id}
    samples = _apex_html_samples(context, limit=10)
    if len(samples) < 2:
        return {"status": "insufficient_samples", "sample_count": len(samples)}
    return assert_page_against_template(samples, target)


def _apex_html_samples(context: SiteAiToolContext, limit: int) -> list[dict[str, str]]:
    if context.storage is None:
        return []
    rows = (
        context.db.query(GetCapture, Url, ContentTypeCode.name)
        .join(Url, Url.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .outerjoin(ContentTypeCode, ContentTypeCode.id == GetCapture.content_type_code)
        .filter(
            FullDomain.apex_domain_id == context.apex_domain_id,
            GetCapture.is_deleted.is_(False),
            GetCapture.http_status >= 200,
            GetCapture.http_status < 300,
            GetCapture.artifact_id.isnot(None),
        )
        .order_by(GetCapture.id.asc())
        .limit(max(limit * 3, limit))
        .all()
    )
    samples: list[dict[str, str]] = []
    for capture, url, content_type in rows:
        if not _is_html_type(content_type):
            continue
        html = _decoded_artifact(context, capture.artifact_id, content_type)
        if html is None:
            continue
        samples.append({"url": capture.final_url or url.original_url, "html": html})
        if len(samples) >= limit:
            break
    return samples


def _capture_html(context: SiteAiToolContext, capture_id: int) -> str | None:
    row = (
        context.db.query(GetCapture, ContentTypeCode.name)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .join(Url, Url.id == GetCapture.url_id)
        .outerjoin(ContentTypeCode, ContentTypeCode.id == GetCapture.content_type_code)
        .filter(
            FullDomain.apex_domain_id == context.apex_domain_id,
            GetCapture.id == capture_id,
            GetCapture.is_deleted.is_(False),
        )
        .one_or_none()
    )
    if row is None:
        return None
    capture, content_type = row
    return _decoded_artifact(context, capture.artifact_id, content_type)


def _decoded_artifact(context: SiteAiToolContext, artifact_id: int | None, content_type: str | None) -> str | None:
    if artifact_id is None or context.storage is None:
        return None
    artifact = context.db.query(Artifact).filter(Artifact.id == artifact_id, Artifact.is_deleted.is_(False)).one_or_none()
    if artifact is None:
        return None
    try:
        raw = context.storage.get_bytes(artifact.storage_path)
    except FileNotFoundError:
        return None
    decoded, decoded_ok, _ = _decode_with_charset_detection(raw, content_type=content_type or "text/html")
    return decoded if decoded_ok and decoded is not None else None


def _is_html_type(content_type: str | None) -> bool:
    head = (content_type or "").split(";", 1)[0].strip().lower()
    return head in {"text/html", "application/xhtml+xml"}


def _read_notes(context: SiteAiToolContext) -> dict[str, object]:
    local_assets = read_package_assets(context.package_path) if context.package_path else {}
    return {"status": "ok", "global_assets": read_global_assets(), "local_assets": local_assets, "package_path": context.package_path}


def _write_local_note(context: SiteAiToolContext, arguments: dict[str, object]) -> dict[str, object]:
    if not context.package_path:
        return {"status": "unavailable", "reason": "package_path_not_configured"}
    key = str(arguments.get("key") or "local_notes").strip() or "local_notes"
    if key not in LOCAL_NOTE_KEYS:
        return {"status": "error", "error": "unsupported_local_note_key", "key": key}
    content = str(arguments.get("content") or "")
    path = write_package_asset(context.package_path, key, content)
    event = {"profile": "site-ai-llm-note-write-v1", "scope": "local", "key": key, "path": path}
    append_review_event(context.package_path, event="llm_note_write", payload=event)
    context.review_events.append(event)
    return {"status": "ok", "path": path}


def _write_global_note(context: SiteAiToolContext, arguments: dict[str, object]) -> dict[str, object]:
    content = str(arguments.get("content") or "")
    path = write_global_asset("global_notes", content)
    event = {"profile": "site-ai-llm-note-write-v1", "scope": "global", "path": path}
    if context.package_path:
        append_review_event(context.package_path, event="llm_note_write", payload=event)
    context.review_events.append(event)
    return {"status": "ok", "path": path}


def _declare_change_plan_intent(context: SiteAiToolContext, arguments: dict[str, object]) -> dict[str, object]:
    intent = arguments.get("intent") if isinstance(arguments.get("intent"), dict) else {}
    event = {"profile": "site-ai-change-plan-intent-v1", "intent": _json_compact(intent)}
    context.review_events.append(event)
    return {"status": "ok", "intent_recorded": event}


def _bounded_int(value: object, *, default: int, maximum: int, minimum: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return min(max(parsed, minimum), maximum)


def _required_int(value: object, name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if parsed <= 0:
        raise ValueError(f"{name} must be positive")
    return parsed


def _json_compact(value: object) -> object:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def _same_apex(url: str, apex_hostname: str) -> bool:
    host = (urlparse(url).hostname or "").lower().strip(".")
    apex = apex_hostname.lower().strip(".")
    return host == apex or host.endswith(f".{apex}")
