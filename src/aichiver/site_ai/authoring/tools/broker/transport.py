"""Bounded authenticated Unix-socket transport for authoring capabilities."""

from __future__ import annotations

import hmac
import json
import os
from pathlib import Path
import socket
import stat
from typing import Any

from aichiver.site_ai.authoring.mcp.protocol import MAX_REQUEST_BYTES
from aichiver.site_ai.authoring.mcp.runtime import (
    BROKER_SOCKET_ENV,
    BROKER_TOKEN_ENV,
)
from aichiver.site_ai.authoring.tools.broker.models import (
    AuthoringToolBrokerError,
)


_BROKER_ENVELOPE_BYTES = MAX_REQUEST_BYTES + 4096
_TOKEN_BYTES = 32


def forward_request_from_env(request: object) -> dict[str, Any] | None:
    """Forward one decoded MCP request through the injected capability."""

    raw_path = os.environ.get(BROKER_SOCKET_ENV, "").strip()
    token = os.environ.get(BROKER_TOKEN_ENV, "").strip()
    if not raw_path or not token:
        raise AuthoringToolBrokerError("authoring MCP broker capability is unavailable")
    if len(token) != _TOKEN_BYTES * 2:
        raise AuthoringToolBrokerError("authoring MCP broker token is malformed")
    try:
        bytes.fromhex(token)
    except ValueError as exc:
        raise AuthoringToolBrokerError(
            "authoring MCP broker token is malformed"
        ) from exc
    path = _absolute_path(raw_path)
    _plain_socket_identity(path)
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        connection.connect(os.fspath(path))
        _send_json_line(connection, {"token": token, "request": request})
        envelope = _receive_json_line(
            connection,
            max_bytes=_BROKER_ENVELOPE_BYTES,
        )
    except OSError as exc:
        raise AuthoringToolBrokerError("authoring MCP broker request failed") from exc
    finally:
        connection.close()
    if not isinstance(envelope, dict) or set(envelope) != {"response"}:
        raise AuthoringToolBrokerError(
            "authoring MCP broker returned an invalid response"
        )
    response = envelope["response"]
    if response is not None and not isinstance(response, dict):
        raise AuthoringToolBrokerError(
            "authoring MCP broker returned an invalid response"
        )
    return response

def _authenticated_request(envelope: object, *, token: str) -> object:
    if not isinstance(envelope, dict) or set(envelope) != {"token", "request"}:
        raise AuthoringToolBrokerError("invalid authoring broker request")
    supplied = envelope["token"]
    if not isinstance(supplied, str) or not hmac.compare_digest(supplied, token):
        raise AuthoringToolBrokerError("invalid authoring broker capability")
    return envelope["request"]

def _is_metered_tool_call(request: object) -> bool:
    return (
        isinstance(request, dict)
        and request.get("method") == "tools/call"
        and "id" in request
    )

def _receive_json_line(connection: socket.socket, *, max_bytes: int) -> object:
    chunks: list[bytes] = []
    observed = 0
    while True:
        chunk = connection.recv(min(65_536, max_bytes + 1 - observed))
        if not chunk:
            raise AuthoringToolBrokerError("authoring broker request is incomplete")
        newline = chunk.find(b"\n")
        if newline >= 0:
            chunks.append(chunk[:newline])
            observed += newline
            if newline != len(chunk) - 1:
                raise AuthoringToolBrokerError(
                    "authoring broker request has trailing bytes"
                )
            break
        chunks.append(chunk)
        observed += len(chunk)
        if observed > max_bytes:
            raise AuthoringToolBrokerError("authoring broker request is too large")
    try:
        return json.loads(b"".join(chunks), parse_constant=_reject_nonfinite_json)
    except (UnicodeDecodeError, ValueError) as exc:
        raise AuthoringToolBrokerError("authoring broker request is malformed") from exc

def _send_json_line(connection: socket.socket, value: object) -> None:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    if len(payload) > _BROKER_ENVELOPE_BYTES:
        raise AuthoringToolBrokerError("authoring broker response is too large")
    connection.sendall(payload + b"\n")

def _reject_nonfinite_json(value: str) -> None:
    raise ValueError(f"non-finite JSON number is forbidden: {value}")

def _absolute_path(value: str | Path) -> Path:
    path = Path(os.path.abspath(os.fspath(Path(value).expanduser())))
    if not path.is_absolute():  # pragma: no cover - os.path.abspath guarantees it
        raise ValueError("path must be absolute")
    return path

def _absolute_existing_directory(value: str | Path, *, label: str) -> Path:
    path = _absolute_path(value)
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise ValueError(f"{label} is unavailable") from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise ValueError(f"{label} must be a plain directory")
    return path

def _plain_directory_identity(path: Path) -> tuple[int, int]:
    metadata = path.lstat()
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise AuthoringToolBrokerError(
            "authoring broker directory is not a plain directory"
        )
    return metadata.st_dev, metadata.st_ino

def _plain_socket_identity(path: Path) -> tuple[int, int]:
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise AuthoringToolBrokerError(
            "authoring broker socket is unavailable"
        ) from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISSOCK(metadata.st_mode):
        raise AuthoringToolBrokerError("authoring broker endpoint is not a Unix socket")
    return metadata.st_dev, metadata.st_ino

def _remove_private_directory(
    directory: Path,
    expected_identity: tuple[int, int],
) -> None:
    try:
        if _plain_directory_identity(directory) != expected_identity:
            raise AuthoringToolBrokerError(
                "authoring broker directory identity changed"
            )
        entries = tuple(directory.iterdir())
        for entry in entries:
            metadata = entry.lstat()
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISSOCK(metadata.st_mode):
                raise AuthoringToolBrokerError(
                    "authoring broker directory contains an unknown entry"
                )
            entry.unlink()
        directory.rmdir()
    except FileNotFoundError:
        return
    except AuthoringToolBrokerError:
        raise
    except OSError as exc:
        raise AuthoringToolBrokerError(
            "authoring broker endpoint cleanup failed"
        ) from exc
