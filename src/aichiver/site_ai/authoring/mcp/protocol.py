"""Transport-independent MCP JSON-RPC protocol and dispatch contract."""

from __future__ import annotations

import json
from typing import Any, Protocol


PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "aichiver-site-ai", "version": "1"}

# Eight maximally sized UTF-8 file writes still fit after worst-case JSON
# escaping, while an unbounded input line never enters the decoder.
MAX_REQUEST_BYTES = 8 * 1024 * 1024
MAX_LIST_CURSOR_BYTES = 4096
MAX_REQUEST_META_BYTES = 64 * 1024

McpResponse = dict[str, Any]


class McpToolDispatcher(Protocol):
    """Tool surface required by the pure MCP request handler."""

    def mcp_tool_definitions(self) -> list[dict[str, Any]]: ...

    def dispatch_mcp_tool(
        self,
        name: str,
        arguments: object | None,
    ) -> dict[str, Any]: ...


class McpRequestDispatcher(Protocol):
    """Callable request boundary used by stdio and broker transports."""

    def __call__(self, request: object) -> McpResponse | None: ...


_JSONRPC_ERROR_MESSAGES = {
    -32700: "parse error",
    -32600: "invalid request",
    -32601: "method not found",
    -32602: "invalid params",
    -32603: "internal error",
}


def jsonrpc_error(code: int, *, request_id: object = None) -> McpResponse:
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
        cursor is None
        or (
            isinstance(cursor, str)
            and len(cursor.encode("utf-8")) <= MAX_LIST_CURSOR_BYTES
        )
    ) and _valid_request_metadata(params)


def handle_request(
    dispatcher: McpToolDispatcher,
    request: object,
) -> McpResponse | None:
    """Map one strict JSON-RPC 2.0 request to a response.

    Notifications never produce responses. Tool notifications are also not
    dispatched, so a client cannot perform a mutation without receiving its
    audited result.
    """

    if not isinstance(request, dict):
        return jsonrpc_error(-32600)
    if request.get("jsonrpc") != "2.0":
        return jsonrpc_error(-32600)
    method = request.get("method")
    if not isinstance(method, str) or not method:
        return jsonrpc_error(-32600)

    has_id = "id" in request
    request_id = request.get("id")
    if has_id and not _valid_request_id(request_id):
        return jsonrpc_error(-32600)
    params = _params(request)
    if params is None:
        return None if not has_id else jsonrpc_error(-32602, request_id=request_id)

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
                return jsonrpc_error(-32602, request_id=request_id)
            result = {"tools": dispatcher.mcp_tool_definitions()}
        elif method == "tools/call":
            if set(params) - {"name", "arguments", "_meta"} or not (
                _valid_request_metadata(params)
            ):
                return jsonrpc_error(-32602, request_id=request_id)
            name = params.get("name")
            arguments = params.get("arguments", {})
            if not isinstance(name, str) or not name or not isinstance(arguments, dict):
                return jsonrpc_error(-32602, request_id=request_id)
            payload = dispatcher.dispatch_mcp_tool(name, arguments)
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
                return jsonrpc_error(-32602, request_id=request_id)
            result = {}
        else:
            return jsonrpc_error(-32601, request_id=request_id)
    except Exception:
        # The public response is deliberately value-free. Host auditing belongs
        # to the broker, never to the inherited stdio boundary.
        return jsonrpc_error(-32603, request_id=request_id)
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _reject_nonfinite_json(value: str) -> None:
    raise ValueError(f"non-finite JSON number is forbidden: {value}")


def decode_request(raw: object, *, max_bytes: int = MAX_REQUEST_BYTES) -> object:
    """Decode one bounded JSON request line."""

    if isinstance(raw, bytes):
        if len(raw) > max_bytes:
            raise OverflowError("request is too large")
        text = raw.decode("utf-8")
    elif isinstance(raw, str):
        if len(raw) > max_bytes:
            raise OverflowError("request is too large")
        if len(raw.encode("utf-8")) > max_bytes:
            raise OverflowError("request is too large")
        text = raw
    else:
        raise TypeError("request line must be text or bytes")
    return json.loads(text, parse_constant=_reject_nonfinite_json)


def encode_response(response: McpResponse) -> str:
    """Encode one compact JSON response line without a trailing newline."""

    return json.dumps(response, ensure_ascii=False, separators=(",", ":"))


__all__ = [
    "MAX_REQUEST_BYTES",
    "McpRequestDispatcher",
    "McpResponse",
    "McpToolDispatcher",
    "PROTOCOL_VERSION",
    "SERVER_INFO",
    "decode_request",
    "encode_response",
    "handle_request",
    "jsonrpc_error",
]
