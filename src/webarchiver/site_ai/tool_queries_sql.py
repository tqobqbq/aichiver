from __future__ import annotations

import json
from html import unescape as html_unescape
from html.parser import HTMLParser
import re
from typing import Any

from sqlalchemy import inspect, text

from webarchiver.artifact_identity import ARTIFACT_HASH_BYTES
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ContentTypeCode,
    FullDomain,
    GetCapture,
    GetUrl,
    PostCapture,
    PostUrl,
)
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


_ARTIFACT_RANGE_DEFAULT_BYTES = 8_000
_ARTIFACT_RANGE_MAX_BYTES = 32_000
_ARTIFACT_SEARCH_DEFAULT_MATCHES = 5
_ARTIFACT_SEARCH_MAX_MATCHES = 20
_ARTIFACT_SEARCH_DEFAULT_CONTEXT = 240
_ARTIFACT_SEARCH_MAX_CONTEXT = 1_000
_ARTIFACT_SEARCH_MAX_QUERY_CHARS = 200
_JSON_PROJECTION_MAX_PATH_CHARS = 500
_JSON_PROJECTION_DEFAULT_MATCHES = 8
_JSON_PROJECTION_MAX_MATCHES = 20
_JSON_PROJECTION_DEFAULT_VALUE_CHARS = 4_000
_JSON_PROJECTION_MAX_VALUE_CHARS = 32_000
_JSON_PROJECTION_SCRIPT_BODY_LIMIT = 400_000
_JSON_PROJECTION_MAX_DEPTH = 12
_JSON_PROJECTION_SENSITIVE_KEY_RE = re.compile(
    r"(?:token|secret|password|passwd|cookie|credential|authorization|session|csrf|nonce|signature|useragent)",
    re.I,
)
_JSON_PROJECTION_SENSITIVE_QUERY_RE = re.compile(
    r"([?&](?:token|secret|password|passwd|credential|authorization|session|csrf|nonce|signature)="
    r")[^&#\s]+",
    re.I,
)
_JSON_PROJECTION_STATE_ID_RE = re.compile(
    r"(?:^|[_-])(?:next[_-]?data|initial[_-]?state|preloaded[_-]?state|"
    r"apollo[_-]?state|nuxt(?:[_-]?data)?|hydration|dehydrated|page[_-]?data)(?:$|[_-])",
    re.I,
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
    connection = context.db.connection()
    if connection is None:
        return {"status": "error", "error": "database_bind_unavailable"}
    inspector = inspect(connection)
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


class _JsonProjectionScriptParser(HTMLParser):
    """Collect bounded inline script bodies for structured projection."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.scripts: list[dict[str, object]] = []
        self._script: dict[str, object] | None = None
        self._parts: list[str] = []
        self._chars = 0
        self._observed_chars = 0

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        if str(tag).casefold() != "script":
            return
        values = {
            str(key).casefold(): str(value or "").strip()
            for key, value in attrs
            if str(key).strip()
        }
        self._script = {
            "type": values.get("type") or None,
            "id": values.get("id") or None,
        }
        self._parts = []
        self._chars = 0
        self._observed_chars = 0

    def handle_data(self, data: str) -> None:
        if self._script is None:
            return
        chunk = str(data)
        self._observed_chars += len(chunk)
        remaining = _JSON_PROJECTION_SCRIPT_BODY_LIMIT - self._chars
        if remaining <= 0:
            return
        bounded = chunk[:remaining]
        self._parts.append(bounded)
        self._chars += len(bounded)

    def handle_endtag(self, tag: str) -> None:
        if str(tag).casefold() != "script" or self._script is None:
            return
        item = dict(self._script)
        item["body"] = "".join(self._parts)
        item["body_truncated"] = self._observed_chars > self._chars
        self.scripts.append(item)
        self._script = None
        self._parts = []
        self._chars = 0
        self._observed_chars = 0


def _json_projection_candidate(
    body: str,
    *,
    script_type: object = None,
    script_id: object = None,
    body_truncated: bool = False,
) -> tuple[object | None, bool]:
    normalized = str(body or "").strip().lstrip("\ufeff")
    if not normalized:
        return None, False
    media_type = str(script_type or "").casefold()
    identifier = str(script_id or "")
    is_named_carrier = "json" in media_type or bool(
        _JSON_PROJECTION_STATE_ID_RE.search(identifier)
    )
    candidate = normalized
    if not candidate.startswith(("{", "[")):
        match = re.search(r"(?:=|:)\s*([\[{].*[\]}])\s*;?\s*$", candidate, re.S)
        if match is None:
            return None, is_named_carrier
        candidate = match.group(1)
    try:
        return json.loads(html_unescape(candidate)), True
    except Exception:
        return None, is_named_carrier or not body_truncated


def _json_projection_documents(
    decoded: str,
    *,
    content_type: str,
) -> tuple[list[dict[str, object]], int]:
    documents: list[dict[str, object]] = []
    attempted = 0
    media_type = str(content_type or "").casefold()
    stripped = decoded.strip().lstrip("\ufeff")
    if "json" in media_type or stripped.startswith(("{", "[")):
        value, considered = _json_projection_candidate(stripped)
        attempted += int(considered)
        if value is not None:
            documents.append({"carrier_key": "document", "value": value})

    if "<script" not in decoded.casefold():
        return documents, attempted
    parser = _JsonProjectionScriptParser()
    try:
        parser.feed(decoded)
        parser.close()
    except Exception:
        pass
    for index, script in enumerate(parser.scripts):
        value, considered = _json_projection_candidate(
            str(script.get("body") or ""),
            script_type=script.get("type"),
            script_id=script.get("id"),
            body_truncated=bool(script.get("body_truncated")),
        )
        attempted += int(considered)
        if value is None:
            continue
        identifier = str(script.get("id") or "").strip()
        script_type = str(script.get("type") or "").strip()
        documents.append(
            {
                "carrier_key": identifier or script_type or f"inline-json-{index}",
                "script_index": index,
                "value": value,
            }
        )
    return documents, attempted


def _json_projection_tokens(path: str) -> list[tuple[str | None, bool]]:
    normalized = str(path or "").strip()
    if not normalized or len(normalized) > _JSON_PROJECTION_MAX_PATH_CHARS:
        raise ValueError(
            f"json_path must be 1-{_JSON_PROJECTION_MAX_PATH_CHARS} characters"
        )
    if normalized == "$":
        return []
    if normalized.startswith("$."):
        normalized = normalized[2:]
    elif normalized.startswith("$"):
        normalized = normalized[1:]
    tokens: list[tuple[str | None, bool]] = []
    for segment in normalized.split("."):
        if not segment:
            raise ValueError("json_path contains an empty segment")
        wildcard = segment.endswith("[]")
        key = segment[:-2] if wildcard else segment
        if not key and not wildcard:
            raise ValueError("json_path contains an empty key")
        if key and _JSON_PROJECTION_SENSITIVE_KEY_RE.search(key):
            raise ValueError("json_path may not select credential-like keys")
        tokens.append((key or None, wildcard))
    return tokens


def _walk_json_projection(
    value: object,
    tokens: list[tuple[str | None, bool]],
    *,
    index: int = 0,
    resolved_path: str = "$",
):
    if index >= len(tokens):
        yield resolved_path, value
        return
    key, wildcard = tokens[index]
    child = value
    child_path = resolved_path
    if key is not None:
        if not isinstance(value, dict) or key not in value:
            return
        child = value[key]
        child_path = f"{resolved_path}.{key}"
    if not wildcard:
        yield from _walk_json_projection(
            child,
            tokens,
            index=index + 1,
            resolved_path=child_path,
        )
        return
    if not isinstance(child, list):
        return
    for item_index, item in enumerate(child):
        yield from _walk_json_projection(
            item,
            tokens,
            index=index + 1,
            resolved_path=f"{child_path}[{item_index}]",
        )


def _projection_json_chars(value: object) -> int:
    return len(
        json.dumps(
            value,
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
        )
    )


def _compact_json_projection(
    value: object,
    *,
    max_chars: int,
    depth: int = 0,
) -> tuple[object, bool, bool]:
    if depth >= _JSON_PROJECTION_MAX_DEPTH:
        return None, True, False
    if isinstance(value, str):
        redacted = _JSON_PROJECTION_SENSITIVE_QUERY_RE.sub(r"\1<redacted>", value)
        was_redacted = redacted != value
        if _projection_json_chars(redacted) <= max_chars:
            return redacted, False, was_redacted
        limit = min(len(redacted), max(0, max_chars - 2))
        compact = redacted[:limit]
        while compact and _projection_json_chars(compact) > max_chars:
            compact = compact[: max(0, len(compact) - 16)]
        return compact, True, was_redacted
    if value is None or isinstance(value, (bool, int, float)):
        return value, _projection_json_chars(value) > max_chars, False
    if isinstance(value, dict):
        out: dict[str, object] = {}
        truncated = False
        redacted = False
        items = list(value.items())
        for raw_key, child in items:
            key = str(raw_key)
            if _JSON_PROJECTION_SENSITIVE_KEY_RE.search(key):
                redacted = True
                continue
            remaining = max_chars - _projection_json_chars(out) - len(key) - 4
            if remaining < 16:
                truncated = True
                break
            compact_child, child_truncated, child_redacted = _compact_json_projection(
                child,
                max_chars=remaining,
                depth=depth + 1,
            )
            candidate = {**out, key: compact_child}
            if _projection_json_chars(candidate) > max_chars:
                truncated = True
                break
            out[key] = compact_child
            truncated = truncated or child_truncated
            redacted = redacted or child_redacted
        if len(out) + int(redacted) < len(items):
            truncated = True
        return out, truncated, redacted
    if isinstance(value, list):
        out: list[object] = []
        truncated = False
        redacted = False
        for child in value:
            remaining = max_chars - _projection_json_chars(out) - 2
            if remaining < 16:
                truncated = True
                break
            compact_child, child_truncated, child_redacted = _compact_json_projection(
                child,
                max_chars=remaining,
                depth=depth + 1,
            )
            candidate = [*out, compact_child]
            if _projection_json_chars(candidate) > max_chars:
                truncated = True
                break
            out.append(compact_child)
            truncated = truncated or child_truncated
            redacted = redacted or child_redacted
        if len(out) < len(value):
            truncated = True
        return out, truncated, redacted
    compact = str(value)
    return _compact_json_projection(compact, max_chars=max_chars, depth=depth)


def _project_artifact_json(
    artifact: Artifact,
    raw: bytes,
    *,
    content_type: str,
    json_path: str,
    match_offset: int,
    max_matches: int,
    max_value_chars: int,
) -> dict[str, object]:
    decoded, decoded_ok, _ = _decode_with_charset_detection(
        raw,
        content_type=content_type,
    )
    if not decoded_ok or decoded is None:
        return {
            "status": "unavailable",
            "reason": "artifact_text_decode_failed",
            "mode": "json_projection",
            "artifact_id": artifact.id,
            "size_bytes": len(raw),
            "content_type": content_type,
        }
    tokens = _json_projection_tokens(json_path)
    documents, attempted = _json_projection_documents(
        decoded,
        content_type=content_type,
    )
    matches: list[dict[str, object]] = []
    match_count = 0
    for document in documents:
        for resolved_path, value in _walk_json_projection(
            document["value"],
            tokens,
        ):
            index = match_count
            match_count += 1
            if index < match_offset or len(matches) >= max_matches:
                continue
            compact, truncated, redacted = _compact_json_projection(
                value,
                max_chars=max_value_chars,
            )
            matches.append(
                {
                    "match_index": index,
                    "carrier_key": document["carrier_key"],
                    "resolved_path": resolved_path,
                    "value": compact,
                    "value_truncated": truncated,
                    "sensitive_values_redacted": redacted,
                }
            )
    returned_end = match_offset + len(matches)
    return {
        "status": "ok",
        "mode": "json_projection",
        "artifact_id": artifact.id,
        "storage_path": artifact.storage_path,
        "content_hash": _content_hash_hex(artifact.content_hash),
        "size_bytes": len(raw),
        "text_chars": len(decoded),
        "content_type": content_type,
        "json_path": json_path,
        "json_document_count": len(documents),
        "json_candidates_attempted": attempted,
        "match_count": match_count,
        "match_offset": match_offset,
        "matches_returned": len(matches),
        "next_match_offset": returned_end if returned_end < match_count else None,
        "matches": matches,
    }


def _fetch_artifact_content(context: Any, arguments: dict[str, object]) -> dict[str, object]:
    artifact_id = _required_int(arguments.get("artifact_id"), "artifact_id")
    if context.storage is None:
        return {"status": "unavailable", "reason": "artifact_storage_not_configured", "artifact_id": artifact_id}
    artifact = context.db.query(Artifact).filter(Artifact.id == artifact_id, Artifact.is_deleted.is_(False)).one_or_none()
    if artifact is None or not _artifact_belongs_to_context(context, artifact_id):
        # Keep inaccessible IDs indistinguishable from missing rows.  In
        # particular, an Artifact may be a POST request body, belong to a
        # different apex, or have no capture provenance at all.
        return {"status": "not_found", "artifact_id": artifact_id}
    try:
        raw = context.storage.get_bytes(artifact.storage_path)
    except FileNotFoundError:
        return {"status": "not_found", "artifact_id": artifact_id, "storage_path": artifact.storage_path}
    content_type = str(arguments.get("content_type") or _infer_artifact_content_type(context, artifact_id) or "text/html")
    json_path_value = arguments.get("json_path")
    query_value = arguments.get("query")
    if json_path_value is not None and query_value is not None:
        raise ValueError("json_path and query are mutually exclusive")
    if json_path_value is not None:
        if not isinstance(json_path_value, str) or not json_path_value.strip():
            raise ValueError("json_path must be a non-empty string")
        return _project_artifact_json(
            artifact,
            raw,
            content_type=content_type,
            json_path=json_path_value,
            match_offset=_bounded_int(
                arguments.get("match_offset"),
                default=0,
                minimum=0,
                maximum=1_000_000_000,
            ),
            max_matches=_bounded_int(
                arguments.get("max_matches"),
                default=_JSON_PROJECTION_DEFAULT_MATCHES,
                minimum=1,
                maximum=_JSON_PROJECTION_MAX_MATCHES,
            ),
            max_value_chars=_bounded_int(
                arguments.get("max_value_chars"),
                default=_JSON_PROJECTION_DEFAULT_VALUE_CHARS,
                minimum=64,
                maximum=_JSON_PROJECTION_MAX_VALUE_CHARS,
            ),
        )
    if query_value is not None:
        if not isinstance(query_value, str) or not query_value.strip():
            raise ValueError("query must be a non-empty string")
        if len(query_value) > _ARTIFACT_SEARCH_MAX_QUERY_CHARS:
            raise ValueError(
                f"query must be at most {_ARTIFACT_SEARCH_MAX_QUERY_CHARS} characters"
            )
        return _search_artifact_content(
            artifact,
            raw,
            content_type=content_type,
            query=query_value,
            match_offset=_bounded_int(
                arguments.get("match_offset"),
                default=0,
                minimum=0,
                maximum=1_000_000_000,
            ),
            max_matches=_bounded_int(
                arguments.get("max_matches"),
                default=_ARTIFACT_SEARCH_DEFAULT_MATCHES,
                minimum=1,
                maximum=_ARTIFACT_SEARCH_MAX_MATCHES,
            ),
            context_chars=_bounded_int(
                arguments.get("context_chars"),
                default=_ARTIFACT_SEARCH_DEFAULT_CONTEXT,
                minimum=20,
                maximum=_ARTIFACT_SEARCH_MAX_CONTEXT,
            ),
            case_sensitive=bool(arguments.get("case_sensitive", False)),
        )

    offset = _bounded_int(
        arguments.get("offset"),
        default=0,
        minimum=0,
        maximum=1_000_000_000,
    )
    max_bytes = _bounded_int(
        arguments.get("max_bytes"),
        default=_ARTIFACT_RANGE_DEFAULT_BYTES,
        minimum=1,
        maximum=_ARTIFACT_RANGE_MAX_BYTES,
    )
    if offset >= len(raw):
        return {
            "status": "range_out_of_bounds",
            "artifact_id": artifact_id,
            "size_bytes": len(raw),
            "offset": offset,
        }
    end = min(len(raw), offset + max_bytes)
    disclosed = getattr(context, "artifact_read_ranges", None)
    if isinstance(disclosed, dict):
        prior = list(disclosed.setdefault(artifact_id, []))
        overlaps = [
            (start, stop)
            for start, stop in prior
            if max(start, offset) < min(stop, end)
        ]
        if overlaps:
            return {
                "status": "error",
                "error": "artifact_range_already_disclosed",
                "artifact_id": artifact_id,
                "size_bytes": len(raw),
                "requested_range": [offset, end],
                "prior_ranges": [[start, stop] for start, stop in prior[-8:]],
                "suggested_offset": max(stop for _start, stop in prior),
            }
        disclosed[artifact_id].append((offset, end))
    chunk = raw[offset:end]
    decoded, decoded_ok, _ = _decode_with_charset_detection(chunk, content_type=content_type)
    return {
        "status": "ok",
        "mode": "range",
        "artifact_id": artifact_id,
        "storage_path": artifact.storage_path,
        "content_hash": _content_hash_hex(artifact.content_hash),
        "size_bytes": len(raw),
        "offset": offset,
        "returned_bytes": len(chunk),
        "next_offset": end if end < len(raw) else None,
        "truncated": end < len(raw),
        "content_type": content_type,
        "decode_ok": decoded_ok and decoded is not None,
        "text": decoded if decoded_ok and decoded is not None else "",
    }


def _artifact_belongs_to_context(context: Any, artifact_id: int) -> bool:
    """Prove that an artifact is an allowed response for this build apex.

    ``artifacts`` is a content-addressed global store, so the numeric ID is
    not an authorization boundary.  Only response artifacts reachable through
    a current-apex GET/POST capture are visible.  Live exploration may record
    a cross-origin GET capture in the host-issued ``site_ai_live_capture_ids``
    note; those IDs are accepted only with the additional host-issued capture
    identity, never as an arbitrary artifact allow-list. POST request artifacts
    intentionally have no accepted path.
    """

    apex_id = int(getattr(context, "apex_domain_id", 0) or 0)
    if apex_id <= 0:
        return False

    # A normal capture must be connected to the current apex through its URL
    # and full-domain rows.  This is the authoritative ownership check.
    get_owned = (
        context.db.query(GetCapture.id)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .filter(
            FullDomain.apex_domain_id == apex_id,
            GetCapture.artifact_id == artifact_id,
            GetCapture.is_deleted.is_(False),
        )
        .first()
    )
    if get_owned is not None:
        return True

    post_owned = (
        context.db.query(PostCapture.id)
        .join(PostUrl, PostUrl.id == PostCapture.url_id)
        .join(FullDomain, FullDomain.id == PostUrl.full_domain_id)
        .filter(
            FullDomain.apex_domain_id == apex_id,
            PostCapture.response_artifact_id == artifact_id,
            PostCapture.is_deleted.is_(False),
        )
        .first()
    )
    if post_owned is not None:
        return True

    # Cross-origin live exploration is the one intentional exception to the
    # URL->apex join above.  The host records the capture ID after creating the
    # row; require that exact host-issued ID plus the immutable capture/artifact
    # relation so a random note value cannot authorize an artifact. Every
    # capture row is a completed manual archive in the fresh schema.
    apex = (
        context.db.query(ApexDomain)
        .filter(ApexDomain.id == apex_id, ApexDomain.is_deleted.is_(False))
        .one_or_none()
    )
    if apex is None:
        return False
    raw_ids = (apex.notes_json or {}).get("site_ai_live_capture_ids", [])
    live_ids = {
        int(item)
        for item in raw_ids
        if isinstance(item, int) and not isinstance(item, bool) and int(item) > 0
    }
    if not live_ids:
        return False
    live_owned = (
        context.db.query(GetCapture.id)
        .filter(
            GetCapture.id.in_(sorted(live_ids)),
            GetCapture.artifact_id == artifact_id,
            GetCapture.is_deleted.is_(False),
        )
        .first()
    )
    return live_owned is not None


def _search_artifact_content(
    artifact: Artifact,
    raw: bytes,
    *,
    content_type: str,
    query: str,
    match_offset: int,
    max_matches: int,
    context_chars: int,
    case_sensitive: bool,
) -> dict[str, object]:
    decoded, decoded_ok, _ = _decode_with_charset_detection(
        raw,
        content_type=content_type,
    )
    if not decoded_ok or decoded is None:
        return {
            "status": "unavailable",
            "reason": "artifact_text_decode_failed",
            "mode": "search",
            "artifact_id": artifact.id,
            "size_bytes": len(raw),
            "content_type": content_type,
        }
    flags = 0 if case_sensitive else re.IGNORECASE
    matches: list[dict[str, object]] = []
    total = 0
    for match in re.finditer(re.escape(query), decoded, flags=flags):
        index = total
        total += 1
        if index < match_offset or len(matches) >= max_matches:
            continue
        start = max(0, match.start() - context_chars)
        end = min(len(decoded), match.end() + context_chars)
        matches.append(
            {
                "match_index": index,
                "match_range": [match.start(), match.end()],
                "excerpt_range": [start, end],
                "excerpt": decoded[start:end],
            }
        )
    returned_end = match_offset + len(matches)
    return {
        "status": "ok",
        "mode": "search",
        "artifact_id": artifact.id,
        "storage_path": artifact.storage_path,
        "content_hash": _content_hash_hex(artifact.content_hash),
        "size_bytes": len(raw),
        "text_chars": len(decoded),
        "content_type": content_type,
        "query": query,
        "case_sensitive": case_sensitive,
        "match_count": total,
        "match_offset": match_offset,
        "matches_returned": len(matches),
        "next_match_offset": returned_end if returned_end < total else None,
        "matches": matches,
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
        .join(PostUrl, PostUrl.request_content_type_code == ContentTypeCode.id)
        .join(PostCapture, PostCapture.url_id == PostUrl.id)
        .filter(PostCapture.request_artifact_id == artifact_id)
        .order_by(PostCapture.id.desc())
        .first()
    )
    return str(post_request[0]) if post_request is not None and post_request[0] else None


def _content_hash_hex(value: object) -> str:
    if (
        isinstance(value, (bytes, bytearray, memoryview))
        and len(value) == ARTIFACT_HASH_BYTES
    ):
        return bytes(value).hex()
    raise TypeError(
        f"Artifact content_hash must be {ARTIFACT_HASH_BYTES}-byte binary data"
    )
