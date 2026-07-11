from __future__ import annotations

from typing import Any

from sqlalchemy import inspect, text

from webarchiver.db.models import Artifact, ContentTypeCode, GetCapture, PostCapture, RequestBody
from webarchiver.replay.render_interpretation import _decode_with_charset_detection
from webarchiver.site_ai.tool_queries_apex import _query_apex_urls, _query_artifacts, _query_captures
from webarchiver.site_ai.tool_queries_support import (
    SCRIPT_TABLE_RE,
    _allowed_filter_value,
    _bounded_int,
    _json_compact,
    _quote_ident,
    _required_int,
)


def _query_system_table(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    table = str(arguments.get("table") or "").strip().lower()
    if table == "urls":
        return _query_apex_urls(context, arguments)
    if table == "captures":
        return _query_captures(context, arguments)
    if table == "artifacts":
        return _query_artifacts(context, arguments)
    return {"status": "error", "error": "unsupported_system_table", "table": table}


def _query_table(context: Any, arguments: dict[str, object]) -> dict[str, object]:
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


def _query_script_table(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    table = str(arguments.get("table") or "").strip()
    if table not in context.script_table_names or not SCRIPT_TABLE_RE.fullmatch(table):
        return {"status": "error", "error": "script_table_not_declared", "table": table}
    limit = _bounded_int(arguments.get("limit"), default=25, minimum=1, maximum=100)
    offset = _bounded_int(arguments.get("offset"), default=0, maximum=100_000)
    rows = context.db.execute(text(f'SELECT * FROM "{table}" LIMIT :limit OFFSET :offset'), {"limit": limit, "offset": offset}).mappings().all()
    return {"status": "ok", "table": table, "items": [_json_compact(dict(row)) for row in rows], "limit": limit, "offset": offset}


def _fetch_artifact_content(context: Any, arguments: dict[str, object]) -> dict[str, object]:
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


def _infer_artifact_content_type(context: Any, artifact_id: int) -> str | None:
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
        .join(RequestBody, RequestBody.request_content_type_code == ContentTypeCode.id)
        .join(PostCapture, PostCapture.request_body_id == RequestBody.id)
        .filter(RequestBody.artifact_id == artifact_id)
        .order_by(PostCapture.id.desc())
        .first()
    )
    return str(post_request[0]) if post_request is not None and post_request[0] else None
