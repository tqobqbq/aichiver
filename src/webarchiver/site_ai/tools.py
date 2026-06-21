from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from sqlalchemy.orm import Session
from sqlalchemy import inspect, text

from webarchiver.db.models import Artifact, ContentTypeCode, FullDomain, GetCapture, PostCapture, Url
from webarchiver.replay.render_interpretation import _decode_with_charset_detection
from webarchiver.site_ai.review_assets import read_global_assets, read_package_assets
from webarchiver.site_ai.template_tree.tool import assert_codec, induce_page_codec, render_codec_preview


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
            "query_table",
            "Query any database table by table name with optional equality filters, selected columns, ordering, and pagination. "
            "Use this for explicit evidence discovery: apex_domains -> full_domains -> urls -> get_captures/post_captures -> artifacts.",
            {
                "table": {"type": "string"},
                "columns": {"type": "array", "items": {"type": "string"}},
                "where": {"type": "object", "additionalProperties": True},
                "order_by": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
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
            "fetch_artifact_content",
            "Load artifact bytes by artifact_id and return decoded text/content metadata, capped by max_bytes. "
            "Use this to inspect stored HTML or text when building a template.",
            {
                "artifact_id": {"type": "integer", "minimum": 1},
                "max_bytes": {"type": "integer", "minimum": 1, "maximum": 1000000},
                "content_type": {"type": "string"},
            },
            required=["artifact_id"],
        ),
        _tool(
            "fetch_capture_summary",
            "Return a compact decoded summary for one capture in the current apex.",
            {"capture_id": {"type": "integer", "minimum": 1}},
            required=["capture_id"],
        ),
        _tool(
            "read_notes",
            "Read current local/global notes exposed to generation.",
            {},
        ),
        _tool(
            "induce_page_codec",
            "Induce the apex page template and return its codec.html artifact plus a region_digest "
            "(one row per hole: field, kind, presence, a few real sample values). Read the codec.html "
            "(it IS the page skeleton with {{holes}}), name fields, and apply relaxations "
            "(data-wa--assert-depth / {{@opaque}} / {{@volatile}}), then write it as the same-number "
            "N.codec.html beside the routed N.py.",
            {"limit": {"type": "integer", "minimum": 2, "maximum": 30}},
        ),
        _tool(
            "assert_codec",
            "Self-check an edited codec.html against one stored capture: returns status "
            "(ok | drift | extract_incomplete | route_mismatch) + per-anchor drift + extracted record "
            "+ residual_breakdown + quality. "
            "Eats the artifact you authored, so it validates exactly your codec.",
            {"codec_html": {"type": "string"}, "capture_id": {"type": "integer", "minimum": 1}},
            required=["codec_html", "capture_id"],
        ),
        _tool(
            "render_codec_preview",
            "Render an authored codec.html with an optional record object or sample values, returning preview HTML "
            "for human/LLM review.",
            {"codec_html": {"type": "string"}, "record": {"type": "object", "additionalProperties": True}},
            required=["codec_html"],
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
            if name == "induce_page_codec":
                return _induce_page_codec(context, arguments)
            if name == "assert_codec":
                return _assert_codec(context, arguments)
            if name == "render_codec_preview":
                return _render_codec_preview(arguments)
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


def _query_table(context: SiteAiToolContext, arguments: dict[str, object]) -> dict[str, object]:
    table = str(arguments.get("table") or "").strip()
    if not SCRIPT_TABLE_RE.fullmatch(table):
        return {"status": "error", "error": "invalid_table_name", "table": table}
    bind = context.db.get_bind()
    if bind is None:
        return {"status": "error", "error": "database_bind_unavailable"}
    inspector = inspect(bind)
    if table not in set(inspector.get_table_names()):
        return {"status": "error", "error": "unknown_table", "table": table}
    available_columns = {str(item["name"]) for item in inspector.get_columns(table)}
    requested_columns = arguments.get("columns")
    if isinstance(requested_columns, list) and requested_columns:
        columns = [str(item) for item in requested_columns]
    else:
        columns = sorted(available_columns)
    invalid_columns = [col for col in columns if col not in available_columns or not SCRIPT_TABLE_RE.fullmatch(col)]
    if invalid_columns:
        return {"status": "error", "error": "invalid_columns", "columns": invalid_columns[:10]}

    where_payload = arguments.get("where") if isinstance(arguments.get("where"), dict) else {}
    where = {str(key): value for key, value in dict(where_payload or {}).items()}
    invalid_where = [col for col in where if col not in available_columns or not SCRIPT_TABLE_RE.fullmatch(col)]
    if invalid_where:
        return {"status": "error", "error": "invalid_where_columns", "columns": invalid_where[:10]}

    order_by = str(arguments.get("order_by") or "").strip()
    order_clause = ""
    if order_by:
        direction = "DESC" if order_by.startswith("-") else "ASC"
        order_column = order_by[1:] if order_by.startswith("-") else order_by
        if order_column not in available_columns or not SCRIPT_TABLE_RE.fullmatch(order_column):
            return {"status": "error", "error": "invalid_order_by", "order_by": order_by}
        order_clause = f" ORDER BY {_quote_ident(order_column)} {direction}"

    clauses: list[str] = []
    params: dict[str, object] = {}
    for index, (column, value) in enumerate(where.items()):
        if not _allowed_filter_value(value):
            return {"status": "error", "error": "unsupported_filter_value", "column": column}
        if value is None:
            clauses.append(f"{_quote_ident(column)} IS NULL")
            continue
        param = f"p{index}"
        clauses.append(f"{_quote_ident(column)} = :{param}")
        params[param] = value
    where_clause = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    limit = _bounded_int(arguments.get("limit"), default=50, minimum=1, maximum=200)
    offset = _bounded_int(arguments.get("offset"), default=0, maximum=100_000)
    params.update({"limit": limit, "offset": offset})
    sql = (
        f"SELECT {', '.join(_quote_ident(col) for col in columns)} FROM {_quote_ident(table)}"
        f"{where_clause}{order_clause} LIMIT :limit OFFSET :offset"
    )
    rows = context.db.execute(text(sql), params).mappings().all()
    return {
        "status": "ok",
        "table": table,
        "columns": columns,
        "items": [_json_compact(dict(row)) for row in rows],
        "limit": limit,
        "offset": offset,
    }


def _query_script_table(context: SiteAiToolContext, arguments: dict[str, object]) -> dict[str, object]:
    table = str(arguments.get("table") or "").strip()
    if table not in context.script_table_names or not SCRIPT_TABLE_RE.fullmatch(table):
        return {"status": "error", "error": "script_table_not_declared", "table": table}
    limit = _bounded_int(arguments.get("limit"), default=25, minimum=1, maximum=100)
    offset = _bounded_int(arguments.get("offset"), default=0, maximum=100_000)
    rows = context.db.execute(text(f'SELECT * FROM "{table}" LIMIT :limit OFFSET :offset'), {"limit": limit, "offset": offset}).mappings().all()
    return {"status": "ok", "table": table, "items": [_json_compact(dict(row)) for row in rows], "limit": limit, "offset": offset}


def _fetch_artifact_content(context: SiteAiToolContext, arguments: dict[str, object]) -> dict[str, object]:
    artifact_id = _required_int(arguments.get("artifact_id"), "artifact_id")
    if context.storage is None:
        return {"status": "unavailable", "reason": "artifact_storage_not_configured", "artifact_id": artifact_id}
    artifact = context.db.query(Artifact).filter(Artifact.id == artifact_id, Artifact.is_deleted.is_(False)).one_or_none()
    if artifact is None:
        return {"status": "not_found", "artifact_id": artifact_id}
    try:
        raw = context.storage.get_bytes(artifact.storage_path)
    except FileNotFoundError:
        return {"status": "not_found", "artifact_id": artifact_id, "storage_path": artifact.storage_path}
    max_bytes = _bounded_int(arguments.get("max_bytes"), default=200_000, minimum=1, maximum=1_000_000)
    chunk = raw[:max_bytes]
    content_type = str(arguments.get("content_type") or _infer_artifact_content_type(context, artifact_id) or "text/html")
    decoded, decoded_ok, _ = _decode_with_charset_detection(chunk, content_type=content_type)
    return {
        "status": "ok",
        "artifact_id": artifact_id,
        "storage_path": artifact.storage_path,
        "content_hash": artifact.content_hash,
        "size_bytes": len(raw),
        "returned_bytes": len(chunk),
        "truncated": len(raw) > len(chunk),
        "content_type": content_type,
        "decode_ok": decoded_ok and decoded is not None,
        "text": decoded if decoded_ok and decoded is not None else "",
    }


def _infer_artifact_content_type(context: SiteAiToolContext, artifact_id: int) -> str | None:
    get_row = (
        context.db.query(ContentTypeCode.name)
        .join(GetCapture, GetCapture.content_type_code == ContentTypeCode.id)
        .filter(GetCapture.artifact_id == artifact_id)
        .order_by(GetCapture.id.desc())
        .first()
    )
    if get_row is not None and get_row[0]:
        return str(get_row[0])
    post_response = (
        context.db.query(ContentTypeCode.name)
        .join(PostCapture, PostCapture.content_type_code == ContentTypeCode.id)
        .filter(PostCapture.response_artifact_id == artifact_id)
        .order_by(PostCapture.id.desc())
        .first()
    )
    if post_response is not None and post_response[0]:
        return str(post_response[0])
    post_request = (
        context.db.query(ContentTypeCode.name)
        .join(PostCapture, PostCapture.request_content_type_code == ContentTypeCode.id)
        .filter(PostCapture.request_artifact_id == artifact_id)
        .order_by(PostCapture.id.desc())
        .first()
    )
    return str(post_request[0]) if post_request is not None and post_request[0] else None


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


def _induce_page_codec(context: SiteAiToolContext, arguments: dict[str, object]) -> dict[str, object]:
    limit = _bounded_int(arguments.get("limit"), default=10, minimum=2, maximum=30)
    samples = _apex_html_samples(context, limit)
    if len(samples) < 2:
        return {"status": "insufficient_samples", "sample_count": len(samples), "reason": "need_at_least_two_html_captures"}
    return induce_page_codec(samples)


def _assert_codec(context: SiteAiToolContext, arguments: dict[str, object]) -> dict[str, object]:
    capture_id = _required_int(arguments.get("capture_id"), "capture_id")
    codec_html = _required_text(arguments.get("codec_html"), "codec_html")
    target = _capture_html(context, capture_id)
    if target is None:
        return {"status": "not_found", "capture_id": capture_id}
    return assert_codec(codec_html, target)


def _render_codec_preview(arguments: dict[str, object]) -> dict[str, object]:
    codec_html = _required_text(arguments.get("codec_html"), "codec_html")
    record = arguments.get("record")
    return render_codec_preview(codec_html, record if isinstance(record, dict) else None)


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


def _required_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} is required")
    return value


def _json_compact(value: object) -> object:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def _allowed_filter_value(value: object) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


def _quote_ident(value: str) -> str:
    if not SCRIPT_TABLE_RE.fullmatch(value):
        raise ValueError(f"unsafe SQL identifier: {value!r}")
    return f'"{value}"'
