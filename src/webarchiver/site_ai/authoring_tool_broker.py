"""Host-side capability broker for autonomous authoring MCP requests."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
import hmac
import json
import os
from pathlib import Path
import secrets
import socket
import stat
import tempfile
from threading import Event, Thread
from types import SimpleNamespace
from typing import Any

from sqlalchemy.orm import Session

from webarchiver.application.archive_service import ArchiveService
from webarchiver.route_packages.execution_context import current_execution_scope
from webarchiver.site_ai.mcp_meta import SiteAiMetaTools
from webarchiver.site_ai.mcp_runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from webarchiver.site_ai.mcp_server import MAX_REQUEST_BYTES, handle_request
from webarchiver.site_ai.limits import LifecycleLimits
from webarchiver.site_ai.tools import SiteAiToolContext
from webarchiver.storage.factory import build_artifact_storage


_BROKER_ENVELOPE_BYTES = MAX_REQUEST_BYTES + 4096
_TOKEN_BYTES = 32

SessionScope = Callable[[], AbstractContextManager[Session]]
LimitsProvider = Callable[[], LifecycleLimits | Mapping[str, object]]


class AuthoringToolBrokerError(RuntimeError):
    """The authoring capability endpoint could not be established or trusted."""


@dataclass(frozen=True, slots=True)
class AuthoringToolCapability:
    socket_path: Path
    token: str

    def environment(self) -> dict[str, str]:
        return {
            BROKER_SOCKET_ENV: os.fspath(self.socket_path),
            BROKER_TOKEN_ENV: self.token,
        }


class AuthoringToolBroker:
    """Execute each model tool call inside a fresh host-owned DB scope."""

    def __init__(
        self,
        *,
        session_scope: SessionScope,
        apex_domain_id: int,
        apex_hostname: str,
        package_path: str | Path,
        reference_root: str | Path,
        global_limits: LimitsProvider | None = None,
        candidate_knowledge_baseline: Mapping[str, str] | None = None,
        socket_root: str | Path | None = None,
    ) -> None:
        if not callable(session_scope):
            raise TypeError("session_scope must be callable")
        if (
            isinstance(apex_domain_id, bool)
            or not isinstance(apex_domain_id, int)
            or apex_domain_id <= 0
        ):
            raise ValueError("apex_domain_id must be a positive integer")
        hostname = str(apex_hostname).strip()
        if not hostname:
            raise ValueError("apex_hostname is required")
        package = _absolute_existing_directory(package_path, label="package path")
        reference = _absolute_path(reference_root)
        if reference.exists() and (
            reference.is_symlink() or not reference.is_dir()
        ):
            raise ValueError("reference root must be a plain directory")
        root = None if socket_root is None else _absolute_path(socket_root)
        if root is not None and root.is_symlink():
            raise ValueError("broker socket root must not be a symlink")

        self._sessions = session_scope
        self._apex_domain_id = apex_domain_id
        self._apex_hostname = hostname
        self._package_path = package
        self._reference_root = reference
        if global_limits is not None and not callable(global_limits):
            raise TypeError("global_limits must be callable or None")
        self._global_limits = global_limits
        self._candidate_knowledge_baseline = (
            None
            if candidate_knowledge_baseline is None
            else {
                str(path): str(digest)
                for path, digest in candidate_knowledge_baseline.items()
            }
        )
        self._socket_root = root
        self._artifact_read_ranges: dict[int, list[tuple[int, int]]] = {}
        self._review_events: list[dict[str, object]] = []
        self._catalog_meta = SiteAiMetaTools(SimpleNamespace(phase="build"))

    @contextmanager
    def serve(self) -> Iterator[AuthoringToolCapability]:
        # Response bodies are intentionally scoped to one broker capability.
        # Every MCP call gets a fresh DB/context boundary, but continuation
        # handles must address the same in-memory observations until this
        # capability is closed.
        live_response_cache: dict[str, object] = {}
        directory = Path(
            tempfile.mkdtemp(
                prefix="webarchiver-site-ai-mcp-",
                dir=None if self._socket_root is None else self._socket_root,
            )
        )
        os.chmod(directory, 0o700)
        directory_identity = _plain_directory_identity(directory)
        socket_path = directory / "broker.sock"
        if len(os.fsencode(socket_path)) >= 104:
            _remove_private_directory(directory, directory_identity)
            raise AuthoringToolBrokerError("authoring broker socket path is too long")

        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stop = Event()
        failure: list[BaseException] = []
        token = secrets.token_hex(_TOKEN_BYTES)
        try:
            listener.bind(os.fspath(socket_path))
            os.chmod(socket_path, 0o600)
            _plain_socket_identity(socket_path)
            listener.listen(1)
            listener.settimeout(0.2)
            thread = Thread(
                target=self._run,
                args=(listener, stop, token, failure, live_response_cache),
                name="site-ai-authoring-tool-broker",
                daemon=True,
            )
            thread.start()
            try:
                yield AuthoringToolCapability(socket_path=socket_path, token=token)
                if failure:
                    raise AuthoringToolBrokerError(
                        "authoring tool broker failed"
                    ) from failure[0]
            finally:
                stop.set()
                listener.close()
                thread.join()
                if thread.is_alive():  # pragma: no cover - join has no timeout
                    raise AuthoringToolBrokerError(
                        "authoring tool broker did not stop"
                    )
        finally:
            live_response_cache.clear()
            listener.close()
            _remove_private_directory(directory, directory_identity)

    def _run(
        self,
        listener: socket.socket,
        stop: Event,
        token: str,
        failure: list[BaseException],
        live_response_cache: dict[str, object],
    ) -> None:
        while not stop.is_set():
            try:
                connection, _address = listener.accept()
            except TimeoutError:
                continue
            except OSError as exc:
                if stop.is_set():
                    return
                failure.append(exc)
                return
            with connection:
                try:
                    envelope = _receive_json_line(
                        connection,
                        max_bytes=_BROKER_ENVELOPE_BYTES,
                    )
                    request = _authenticated_request(envelope, token=token)
                    response = self._dispatch(
                        request,
                        live_response_cache=live_response_cache,
                    )
                    _send_json_line(connection, {"response": response})
                except BaseException:
                    # Authentication, framing, and host failures share one
                    # value-free response. The stdio proxy converts it to the
                    # ordinary JSON-RPC internal-error shape.
                    try:
                        _send_json_line(connection, {"error": "broker_unavailable"})
                    except OSError:
                        pass

    def _dispatch(
        self,
        request: object,
        *,
        live_response_cache: dict[str, object],
    ) -> dict[str, Any] | None:
        if not (
            isinstance(request, dict)
            and request.get("method") == "tools/call"
            and "id" in request
        ):
            return handle_request(self._catalog_meta, request)
        params = request.get("params")
        tool_name = (
            str(params.get("name") or "")
            if isinstance(params, Mapping)
            else ""
        )
        with self._sessions() as db:
            context = SiteAiToolContext(
                db=db,
                apex_domain_id=self._apex_domain_id,
                apex_hostname=self._apex_hostname,
                execution_scope=current_execution_scope(),
                phase="build",
                storage=build_artifact_storage(),
                archive_service=ArchiveService(),
                package_path=os.fspath(self._package_path),
                reference_root=os.fspath(self._reference_root),
                candidate_knowledge_baseline=self._candidate_knowledge_baseline,
                artifact_read_ranges=self._artifact_read_ranges,
                live_response_cache=live_response_cache,
                review_events=self._review_events,
                global_limits=(
                    self._global_limits()
                    if tool_name == "validate_candidate"
                    and self._global_limits is not None
                    else None
                ),
                candidate_validator=None,
            )
            try:
                return handle_request(SiteAiMetaTools(context), request)
            finally:
                context.close()


def forward_request_from_env(request: object) -> dict[str, Any] | None:
    """Forward one decoded MCP request through the injected capability."""

    raw_path = os.environ.get(BROKER_SOCKET_ENV, "").strip()
    token = os.environ.get(BROKER_TOKEN_ENV, "").strip()
    if not raw_path or not token:
        raise AuthoringToolBrokerError(
            "authoring MCP broker capability is unavailable"
        )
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
        raise AuthoringToolBrokerError(
            "authoring MCP broker request failed"
        ) from exc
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
        raise AuthoringToolBrokerError(
            "authoring broker request is malformed"
        ) from exc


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
        raise AuthoringToolBrokerError(
            "authoring broker endpoint is not a Unix socket"
        )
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


__all__ = [
    "AuthoringToolBroker",
    "AuthoringToolBrokerError",
    "AuthoringToolCapability",
    "BROKER_SOCKET_ENV",
    "BROKER_TOKEN_ENV",
    "forward_request_from_env",
]
