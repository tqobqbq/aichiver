"""Stdio MCP server exposing Site-AI authoring tools to the CLI agent.

Run as ``python -m aichiver.site_ai.authoring.mcp.server``. The authoring supervisor
registers this process as the one autonomous-build MCP surface. This process
holds only a short-lived Unix-socket capability and forwards requests to the
host-side broker; it never receives project database credentials.

The JSON-RPC handling lives in :mod:`aichiver.site_ai.authoring.mcp.protocol`;
this module owns only the bounded stdin/stdout transport and production wiring.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable

from aichiver.runtime_safety import disable_sqlalchemy_cext_runtime

# Keep this entry point safe even when invoked outside the Codex launcher.  This
# must run before the host broker reaches SQLAlchemy.
disable_sqlalchemy_cext_runtime(os.environ)

from aichiver.site_ai.authoring.mcp.protocol import (
    MAX_REQUEST_BYTES,
    McpRequestDispatcher,
    McpToolDispatcher,
    decode_request,
    encode_response,
    handle_request,
    jsonrpc_error,
)
from aichiver.site_ai.authoring.tools.broker.transport import forward_request_from_env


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
    dispatcher: McpToolDispatcher,
    *,
    read_line: Callable[[], str | bytes] | None = None,
    write_line: Callable[[str], None] | None = None,
) -> None:
    """Serve bounded newline-delimited JSON-RPC over stdin/stdout only."""

    _serve_requests(
        lambda request: handle_request(dispatcher, request),
        read_line=read_line,
        write_line=write_line,
    )


def serve_forwarding(
    forward: McpRequestDispatcher,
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
    dispatch: McpRequestDispatcher,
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
            request = decode_request(raw, max_bytes=MAX_REQUEST_BYTES)
        except OverflowError:
            response = jsonrpc_error(-32600)
        except Exception:
            response = jsonrpc_error(-32700)
        else:
            try:
                response = dispatch(request)
            except Exception:  # pragma: no cover - handle_request is fail-closed
                response = jsonrpc_error(-32603)
        if response is None:
            continue
        try:
            encoded = encode_response(response)
        except Exception:
            encoded = encode_response(jsonrpc_error(-32603))
        writer(encoded)


def main() -> None:  # pragma: no cover - real stdio transport
    serve_forwarding(forward_request_from_env)


if __name__ == "__main__":  # pragma: no cover
    main()
