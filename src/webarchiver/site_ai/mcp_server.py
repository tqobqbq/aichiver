"""Stdio MCP server exposing Site-AI authoring tools to the CLI agent.

Run as ``python -m webarchiver.site_ai.mcp_server``. The authoring supervisor
registers this process as the one autonomous-build MCP surface. This process
holds only a short-lived Unix-socket capability and forwards requests to the
host-side broker; it never receives project database credentials.

The JSON-RPC handling (:func:`handle_request`) is pure and unit-tested; :func:`serve` is the
thin stdin/stdout loop.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from typing import Any, Callable

from webarchiver.runtime_safety import disable_sqlalchemy_cext_runtime


# Keep this entry point safe even when invoked outside the Codex launcher.  This
# must run before mcp_meta -> tools imports SQLAlchemy.
disable_sqlalchemy_cext_runtime(os.environ)

from webarchiver.site_ai.mcp_meta import SiteAiMetaTools, dispatch_meta_tool

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "webarchiver-site-ai", "version": "1"}
# Eight maximally sized UTF-8 file writes still fit after worst-case JSON
# escaping, while an unbounded stdin line never enters the decoder.
MAX_REQUEST_BYTES = 8 * 1024 * 1024
MAX_LIST_CURSOR_BYTES = 4096
MAX_REQUEST_META_BYTES = 64 * 1024

_LOGGER = logging.getLogger(__name__)
_JSONRPC_ERROR_MESSAGES = {
    -32700: "parse error",
    -32600: "invalid request",
    -32601: "method not found",
    -32602: "invalid params",
    -32603: "internal error",
}


def _jsonrpc_error(code: int, *, request_id: object = None) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": _JSONRPC_ERROR_MESSAGES[code]},
    }


def _valid_request_id(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, str):
        return len(value) <= 128
    return False


def _params(request: dict[str, Any]) -> dict[str, Any] | None:
    value = request.get("params", {})
    return value if isinstance(value, dict) else None


def _valid_request_metadata(params: dict[str, Any]) -> bool:
    """Validate the standard MCP request metadata without retaining it."""

    metadata = params.get("_meta")
    if metadata is None:
        return True
    if not isinstance(metadata, dict):
        return False
    try:
        encoded = json.dumps(
            metadata,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError):
        return False
    return len(encoded) <= MAX_REQUEST_META_BYTES


def _valid_tools_list_params(params: dict[str, Any]) -> bool:
    """Accept the MCP standard cursor and client metadata envelope."""

    if set(params) - {"cursor", "_meta"}:
        return False
    cursor = params.get("cursor")
    return (
        (
            cursor is None
            or (
                isinstance(cursor, str)
                and len(cursor.encode("utf-8")) <= MAX_LIST_CURSOR_BYTES
            )
        )
        and _valid_request_metadata(params)
    )


def handle_request(meta: SiteAiMetaTools, request: object) -> dict[str, Any] | None:
    """Map one strict JSON-RPC 2.0 request to a response.

    Notifications never produce responses. Tool notifications are also not
    dispatched, so a client cannot perform a mutation without receiving its
    audited result.
    """

    if not isinstance(request, dict):
        return _jsonrpc_error(-32600)
    if request.get("jsonrpc") != "2.0":
        return _jsonrpc_error(-32600)
    method = request.get("method")
    if not isinstance(method, str) or not method:
        return _jsonrpc_error(-32600)

    has_id = "id" in request
    request_id = request.get("id")
    if has_id and not _valid_request_id(request_id):
        return _jsonrpc_error(-32600)
    params = _params(request)
    if params is None:
        return None if not has_id else _jsonrpc_error(-32602, request_id=request_id)

    if not has_id:
        return None

    try:
        if method == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": dict(SERVER_INFO),
            }
        elif method == "tools/list":
            if not _valid_tools_list_params(params):
                return _jsonrpc_error(-32602, request_id=request_id)
            result = {"tools": meta.mcp_tool_definitions()}
        elif method == "tools/call":
            if set(params) - {"name", "arguments", "_meta"} or not (
                _valid_request_metadata(params)
            ):
                return _jsonrpc_error(-32602, request_id=request_id)
            name = params.get("name")
            arguments = params.get("arguments", {})
            if not isinstance(name, str) or not name or not isinstance(arguments, dict):
                return _jsonrpc_error(-32602, request_id=request_id)
            payload = dispatch_meta_tool(meta, name, arguments)
            if not isinstance(payload, dict):
                raise TypeError("Site-AI MCP dispatch returned a non-object")
            result = {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(
                            payload,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                    }
                ]
            }
            status = payload.get("status")
            if payload.get("error") is not None or status not in {None, "ok"}:
                result["isError"] = True
        elif method == "ping":
            if set(params) - {"_meta"} or not _valid_request_metadata(params):
                return _jsonrpc_error(-32602, request_id=request_id)
            result = {}
        else:
            return _jsonrpc_error(-32601, request_id=request_id)
    except Exception:
        _LOGGER.error("Site-AI MCP request dispatch failed: method=%s", method)
        return _jsonrpc_error(-32603, request_id=request_id)
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _reject_nonfinite_json(value: str) -> None:
    raise ValueError(f"non-finite JSON number is forbidden: {value}")


def _decode_request(raw: object) -> object:
    if isinstance(raw, bytes):
        if len(raw) > MAX_REQUEST_BYTES:
            raise OverflowError("request is too large")
        text = raw.decode("utf-8")
    elif isinstance(raw, str):
        if len(raw) > MAX_REQUEST_BYTES:
            raise OverflowError("request is too large")
        if len(raw.encode("utf-8")) > MAX_REQUEST_BYTES:
            raise OverflowError("request is too large")
        text = raw
    else:
        raise TypeError("request line must be text or bytes")
    return json.loads(text, parse_constant=_reject_nonfinite_json)


def _read_stdio_line() -> bytes:
    """Read and, when needed, drain one bounded physical stdin line."""

    raw = sys.stdin.buffer.readline(MAX_REQUEST_BYTES + 1)
    if len(raw) <= MAX_REQUEST_BYTES or raw.endswith(b"\n"):
        return raw
    while True:
        tail = sys.stdin.buffer.readline(MAX_REQUEST_BYTES + 1)
        if not tail or tail.endswith(b"\n"):
            break
    return raw


def _write_stdio_line(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def serve(
    meta: SiteAiMetaTools,
    *,
    read_line: Callable[[], str | bytes] | None = None,
    write_line: Callable[[str], None] | None = None,
) -> None:
    """Serve bounded newline-delimited JSON-RPC over stdin/stdout only."""

    _serve_requests(
        lambda request: handle_request(meta, request),
        read_line=read_line,
        write_line=write_line,
    )


def serve_forwarding(
    forward: Callable[[object], dict[str, Any] | None],
    *,
    read_line: Callable[[], str | bytes] | None = None,
    write_line: Callable[[str], None] | None = None,
) -> None:
    """Serve stdio while a host capability owns every request dispatch."""

    if not callable(forward):
        raise TypeError("forward must be callable")
    _serve_requests(
        forward,
        read_line=read_line,
        write_line=write_line,
    )


def _serve_requests(
    dispatch: Callable[[object], dict[str, Any] | None],
    *,
    read_line: Callable[[], str | bytes] | None,
    write_line: Callable[[str], None] | None,
) -> None:

    reader = read_line or _read_stdio_line
    writer = write_line or _write_stdio_line
    while True:
        raw = reader()
        if not raw:
            return
        if isinstance(raw, (str, bytes)) and not raw.strip():
            continue
        try:
            request = _decode_request(raw)
        except OverflowError:
            response = _jsonrpc_error(-32600)
        except Exception:
            response = _jsonrpc_error(-32700)
        else:
            try:
                response = dispatch(request)
            except Exception:  # pragma: no cover - handle_request is fail-closed
                _LOGGER.error("Site-AI MCP request handler failed")
                response = _jsonrpc_error(-32603)
        if response is None:
            continue
        try:
            encoded = json.dumps(
                response,
                ensure_ascii=False,
                separators=(",", ":"),
            )
        except Exception:
            _LOGGER.error("Site-AI MCP response serialization failed")
            encoded = json.dumps(_jsonrpc_error(-32603), separators=(",", ":"))
        writer(encoded)


def main() -> None:  # pragma: no cover - real stdio transport
    from webarchiver.site_ai.authoring_tool_broker import (
        forward_request_from_env,
    )

    serve_forwarding(forward_request_from_env)


if __name__ == "__main__":  # pragma: no cover
    main()
