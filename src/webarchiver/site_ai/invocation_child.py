"""Self-contained child runner copied into the Linux package sandbox.

This module intentionally imports only the Python standard library.  The
supervisor executes a read-only copy with ``python -I``; the project source and
database driver are not mounted into the package namespace.
"""

from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
from datetime import date, datetime, time as datetime_time
from decimal import Decimal
import importlib.util
import inspect
import json
import math
import errno
import os
from pathlib import Path
import socket
import struct
import sys
from threading import Lock
from types import ModuleType
from uuid import UUID

_HEADER = struct.Struct("!Q")
_VALUE_ENVELOPE = "$wa"


class _RpcBudget:
    """One package-side budget shared by control, DB, and helper RPC."""

    __slots__ = ("limit", "used", "_lock")

    def __init__(self, limit: int) -> None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError("rpc_bytes must be a positive integer")
        self.limit = limit
        self.used = 0
        self._lock = Lock()

    def consume(self, size: int) -> None:
        with self._lock:
            if size < 0 or self.used + size > self.limit:
                raise RuntimeError("invocation exceeded its rpc_bytes limit")
            self.used += size


@dataclass(frozen=True, slots=True)
class DatabaseResult:
    columns: tuple[str, ...]
    rows: tuple[tuple[object, ...], ...]
    rowcount: int | None

    def all(self):
        return list(self.rows)

    def mappings(self):
        return [dict(zip(self.columns, row, strict=True)) for row in self.rows]

    def first(self):
        return self.rows[0] if self.rows else None

    def scalar(self):
        row = self.first()
        return row[0] if row else None

    def scalars(self):
        return [row[0] for row in self.rows]


class DatabaseClient:
    __slots__ = ("__budget", "__lock", "__socket")

    def __init__(self, path: str, token: str, budget: _RpcBudget) -> None:
        self.__budget = budget
        self.__lock = Lock()
        channel = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        channel.connect(path)
        self.__socket = channel
        self._send({"op": "hello", "token": token})
        hello = self._recv()
        if not isinstance(hello, dict) or hello.get("ok") is not True:
            raise RuntimeError("ctx.db broker handshake failed")

    def execute(self, statement, parameters=None):
        with self.__lock:
            self._send(
                {
                    "op": "execute",
                    "sql": statement,
                    "params": _encode_value(parameters),
                }
            )
            first = self._recv()
            self._raise_error(first)
            if not isinstance(first, dict) or first.get("kind") != "start":
                raise RuntimeError("ctx.db returned an invalid result header")
            columns = first.get("columns")
            if not isinstance(columns, list) or not all(
                isinstance(item, str) for item in columns
            ):
                raise RuntimeError("ctx.db returned invalid columns")
            rows = []
            while True:
                frame = self._recv()
                self._raise_error(frame)
                if not isinstance(frame, dict):
                    raise RuntimeError("ctx.db returned an invalid frame")
                if frame.get("kind") == "end":
                    break
                if frame.get("kind") != "rows":
                    raise RuntimeError("ctx.db returned an invalid row frame")
                decoded = _decode_value(frame.get("rows"))
                if not isinstance(decoded, list):
                    raise RuntimeError("ctx.db returned invalid rows")
                for row in decoded:
                    if not isinstance(row, list) or len(row) != len(columns):
                        raise RuntimeError("ctx.db returned a malformed row")
                    rows.append(tuple(row))
            rowcount = first.get("rowcount")
            if isinstance(rowcount, bool) or not isinstance(rowcount, int):
                rowcount = None
            return DatabaseResult(tuple(columns), tuple(rows), rowcount)

    def scalar(self, statement, parameters=None):
        return self.execute(statement, parameters).scalar()

    def scalars(self, statement, parameters=None):
        return self.execute(statement, parameters).scalars()

    def close(self):
        with self.__lock:
            self.__socket.close()

    def _send(self, message):
        payload = _json_bytes(message)
        self.__budget.consume(len(payload))
        self.__socket.sendall(_HEADER.pack(len(payload)) + payload)

    def _recv(self):
        header = _recv_exact(self.__socket, _HEADER.size)
        (size,) = _HEADER.unpack(header)
        self.__budget.consume(size)
        payload = _recv_exact(self.__socket, size)
        return json.loads(payload)

    @staticmethod
    def _raise_error(frame):
        if isinstance(frame, dict) and frame.get("ok") is False:
            message = frame.get("message")
            raise RuntimeError(message if isinstance(message, str) else "ctx.db failed")


@dataclass(frozen=True, slots=True)
class HelperResponse:
    body: bytes
    status_code: int | None
    content_type: str | None
    final_url: str
    headers: dict[str, str]
    cookies: tuple[dict[str, object], ...]


class HelperClient:
    """One serialized capability channel shared by every ctx helper."""

    __slots__ = ("__budget", "__call_id", "__lock", "__socket", "__usable")

    def __init__(self, path: str, token: str, budget: _RpcBudget) -> None:
        self.__budget = budget
        self.__call_id = 0
        self.__lock = Lock()
        self.__usable = True
        channel = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.__socket = channel
        try:
            channel.connect(path)
            with self.__lock:
                self._send({"op": "hello", "version": 1, "token": token})
                hello = self._recv()
        except BaseException:
            self._break_channel()
            raise
        if hello != {"ok": True, "version": 1}:
            self._break_channel()
            raise RuntimeError("ctx helper broker handshake failed")

    def call(self, name: str, arguments: dict[str, object]):
        if not isinstance(name, str) or not name:
            raise TypeError("helper name must be a non-empty string")
        if not isinstance(arguments, dict):
            raise TypeError("helper arguments must be an object")
        with self.__lock:
            if not self.__usable:
                raise RuntimeError("ctx helper channel is closed")
            call_id = self.__call_id + 1
            try:
                self._send(
                    {
                        "op": "call",
                        "id": call_id,
                        "method": name,
                        "parameters": _encode_value(arguments),
                    }
                )
            except OSError:
                self._break_channel()
                raise
            self.__call_id = call_id
            try:
                response = self._recv()
            except BaseException:
                self._break_channel()
                raise
            if (
                not isinstance(response, dict)
                or isinstance(response.get("id"), bool)
                or not isinstance(response.get("id"), int)
                or response.get("id") != call_id
            ):
                self._protocol_error("ctx helper returned a mismatched response")
            if response.get("ok") is True:
                if set(response) != {"ok", "id", "value"}:
                    self._protocol_error("ctx helper returned an invalid response")
                return _decode_value(response.get("value"))
            if response.get("ok") is not False or set(response) != {
                "ok",
                "id",
                "error",
                "message",
            }:
                self._protocol_error("ctx helper returned an invalid error response")
            error = response.get("error")
            message = response.get("message")
            if (
                not isinstance(error, str)
                or not error
                or not error.replace("_", "").isalnum()
                or not isinstance(message, str)
                or not message
            ):
                self._protocol_error("ctx helper returned an invalid error response")
            raise RuntimeError(f"{error}: {message}")

    def close(self):
        with self.__lock:
            self._break_channel()

    def _break_channel(self):
        self.__usable = False
        try:
            self.__socket.close()
        except OSError:
            pass

    def _protocol_error(self, message):
        self._break_channel()
        raise RuntimeError(message)

    def _send(self, message):
        payload = _json_bytes(message)
        self.__budget.consume(len(payload))
        self.__socket.sendall(_HEADER.pack(len(payload)) + payload)

    def _recv(self):
        header = _recv_exact(self.__socket, _HEADER.size)
        (size,) = _HEADER.unpack(header)
        self.__budget.consume(size)
        payload = _recv_exact(self.__socket, size)
        return json.loads(payload)


class HttpClient:
    __slots__ = ("__helper",)

    def __init__(self, helper: HelperClient) -> None:
        self.__helper = helper

    def get(self, url, *, headers=None, timeout=None):
        return _fetch_response(
            self.__helper.call(
                "http.get",
                {
                    "url": url,
                    "method": "GET",
                    "body": b"",
                    "content_type": None,
                    "headers": _headers(headers),
                    "timeout": _timeout(timeout),
                },
            )
        )

    def post(self, url, *, body=b"", content_type=None, headers=None, timeout=None):
        if not isinstance(body, (bytes, bytearray, memoryview)):
            raise TypeError("HTTP POST body must be bytes")
        if content_type is not None and not isinstance(content_type, str):
            raise TypeError("HTTP POST content_type must be a string or None")
        return _fetch_response(
            self.__helper.call(
                "http.post",
                {
                    "url": url,
                    "method": "POST",
                    "body": bytes(body),
                    "content_type": content_type,
                    "headers": _headers(headers),
                    "timeout": _timeout(timeout),
                },
            )
        )


class BrowserClient:
    __slots__ = ("__helper",)

    def __init__(self, helper: HelperClient) -> None:
        self.__helper = helper

    def fetch(self, url, *, timeout=None):
        return _fetch_response(
            self.__helper.call(
                "browser.fetch",
                {"url": url, "timeout": _timeout(timeout)},
            )
        )


class InvocationContext:
    __slots__ = (
        "__apex_domain_id",
        "__apex_hostname",
        "__helper",
        "browser",
        "db",
        "http",
        "scratch",
    )

    def __init__(
        self,
        db: DatabaseClient,
        helper: HelperClient,
        apex_domain_id: int | None = None,
        apex_hostname: str | None = None,
    ) -> None:
        self.__apex_domain_id, self.__apex_hostname = _apex_identity(
            apex_domain_id,
            apex_hostname,
        )
        self.db = db
        self.__helper = helper
        self.http = HttpClient(helper)
        self.browser = BrowserClient(helper)
        self.scratch = Path("/scratch")

    @property
    def apex_domain_id(self) -> int | None:
        """Host-bound apex identity; candidate code cannot assign it."""

        return self.__apex_domain_id

    @property
    def apex_hostname(self) -> str | None:
        """Host-bound canonical apex hostname; candidate code cannot assign it."""

        return self.__apex_hostname

    def submit_url(self, url):
        value = self.__helper.call("submit_url", {"url": url})
        return _positive_identifier(value, "submit_url")

    def store_artifact(self, data, content_type=None):
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError("store_artifact data must be bytes")
        if content_type is not None and not isinstance(content_type, str):
            raise TypeError("store_artifact content_type must be a string or None")
        value = self.__helper.call(
            "store_artifact",
            {"data": bytes(data), "content_type": content_type},
        )
        return _positive_identifier(value, "store_artifact")

    def archive_capture(
        self,
        url,
        *,
        method="GET",
        body=None,
        content_type=None,
        headers=None,
        timeout=None,
    ):
        normalized_method = str(method).strip().upper()
        if normalized_method not in {"GET", "POST"}:
            raise ValueError("archive_capture method must be GET or POST")
        if body is None:
            body = b""
        if not isinstance(body, (bytes, bytearray, memoryview)):
            raise TypeError("archive_capture body must be bytes or None")
        if content_type is not None and not isinstance(content_type, str):
            raise TypeError("archive_capture content_type must be a string or None")
        value = self.__helper.call(
            "archive_capture",
            {
                "url": url,
                "method": normalized_method,
                "body": bytes(body),
                "content_type": content_type,
                "headers": _headers(headers),
                "timeout": _timeout(timeout),
            },
        )
        if not isinstance(value, dict):
            raise RuntimeError("archive_capture returned an invalid result")
        return value


def _headers(value):
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(
        isinstance(key, str) and isinstance(item, str)
        for key, item in value.items()
    ):
        raise TypeError("headers must be a string mapping")
    return dict(value)


def _timeout(value):
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError("helper timeout must be finite and positive")
    return float(value)


def _positive_identifier(value, helper):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise RuntimeError(f"{helper} returned an invalid identifier")
    return value


def _apex_identity(
    apex_domain_id: object,
    apex_hostname: object,
) -> tuple[int | None, str | None]:
    """Validate the authenticated host identity carried by the handshake."""

    if apex_domain_id is None and apex_hostname is None:
        return None, None
    if (
        isinstance(apex_domain_id, bool)
        or not isinstance(apex_domain_id, int)
        or apex_domain_id <= 0
    ):
        raise RuntimeError("invocation apex identity is invalid")
    if (
        not isinstance(apex_hostname, str)
        or not apex_hostname
        or apex_hostname != apex_hostname.strip()
        or len(apex_hostname) > 255
        or any(ord(character) < 32 or ord(character) == 127 for character in apex_hostname)
    ):
        raise RuntimeError("invocation apex identity is invalid")
    return int(apex_domain_id), apex_hostname


def _parse_configuration(value: object) -> tuple[str, str, str, str, int | None, str | None]:
    """Parse the exact parent capability payload before opening any endpoint."""

    if (
        not isinstance(value, dict)
        or set(value)
        != {
            "ok",
            "db_path",
            "db_token",
            "helper_path",
            "helper_token",
            "apex_domain_id",
            "apex_hostname",
        }
        or value.get("ok") is not True
    ):
        raise RuntimeError("invocation control handshake failed")
    db_path = value.get("db_path")
    db_token = value.get("db_token")
    helper_path = value.get("helper_path")
    helper_token = value.get("helper_token")
    if not all(
        isinstance(item, str) and bool(item)
        for item in (db_path, db_token, helper_path, helper_token)
    ):
        raise RuntimeError("invocation capability endpoints are invalid")
    apex_domain_id, apex_hostname = _apex_identity(
        value.get("apex_domain_id"),
        value.get("apex_hostname"),
    )
    return (
        db_path,
        db_token,
        helper_path,
        helper_token,
        apex_domain_id,
        apex_hostname,
    )


def _fetch_response(value):
    if not isinstance(value, dict) or set(value) != {
        "body",
        "status_code",
        "content_type",
        "final_url",
        "headers",
        "cookies",
    }:
        raise RuntimeError("fetch helper returned an invalid response")
    body = value["body"]
    status_code = value["status_code"]
    content_type = value["content_type"]
    final_url = value["final_url"]
    headers = value["headers"]
    cookies = value["cookies"]
    if not isinstance(body, bytes):
        raise RuntimeError("fetch helper returned an invalid body")
    if status_code is not None and (
        isinstance(status_code, bool) or not isinstance(status_code, int)
    ):
        raise RuntimeError("fetch helper returned an invalid status code")
    if content_type is not None and not isinstance(content_type, str):
        raise RuntimeError("fetch helper returned an invalid content type")
    if not isinstance(final_url, str):
        raise RuntimeError("fetch helper returned an invalid final URL")
    if not isinstance(headers, dict) or not all(
        isinstance(key, str) and isinstance(item, str)
        for key, item in headers.items()
    ):
        raise RuntimeError("fetch helper returned invalid headers")
    if not isinstance(cookies, list) or not all(isinstance(item, dict) for item in cookies):
        raise RuntimeError("fetch helper returned invalid cookies")
    return HelperResponse(
        body=body,
        status_code=status_code,
        content_type=content_type,
        final_url=final_url,
        headers=dict(headers),
        cookies=tuple(dict(item) for item in cookies),
    )


class Runner:
    def __init__(self, context: InvocationContext) -> None:
        self.context = context
        self.loaded = None

    def load(self):
        if self.loaded is not None:
            raise RuntimeError("package is already loaded")
        namespace = "_site_ai_invocation_package"
        package = ModuleType(namespace)
        package.__package__ = namespace
        package.__path__ = ["/package"]
        sys.modules[namespace] = package
        lifecycle = _load_module(namespace, "lifecycle")
        sys.modules["lifecycle"] = lifecycle
        router = _load_module(namespace, "router")
        entries = {
            "prepare": _function(lifecycle, "prepare", ("ctx",)),
            "trial": _function(lifecycle, "trial", ("ctx",)),
            "run": _function(router, "run", ("ctx", "request")),
        }
        self.loaded = entries

    def invoke(self, entry: str, request):
        if self.loaded is None:
            raise RuntimeError("package must be loaded before invocation")
        if entry not in {"prepare", "trial", "run"}:
            raise RuntimeError("unknown package entrypoint")
        function = self.loaded[entry]
        if entry == "run":
            if not isinstance(request, dict):
                raise TypeError("router request must be an object")
            return function(self.context, request)
        if request is not None:
            raise TypeError("lifecycle hook does not accept a request")
        return function(self.context)


def _load_module(namespace: str, name: str):
    path = Path("/package") / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"{namespace}.{name}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load package {name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _function(module, name: str, parameters: tuple[str, ...]):
    value = getattr(module, name, None)
    if not inspect.isfunction(value) or inspect.iscoroutinefunction(value):
        raise TypeError(f"package {name} must be a synchronous Python function")
    signature = inspect.signature(value)
    if tuple(signature.parameters) != parameters or any(
        item.kind is not inspect.Parameter.POSITIONAL_OR_KEYWORD
        or item.default is not inspect.Parameter.empty
        for item in signature.parameters.values()
    ):
        rendered = ", ".join(parameters)
        raise TypeError(f"package {name} must have signature {name}({rendered})")
    return value


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--control", required=True)
    parser.add_argument("--token", required=True)
    parser.add_argument("--result-bytes", required=True, type=int)
    parser.add_argument("--rpc-bytes", required=True, type=int)
    parser.add_argument("--scratch-bytes", required=True, type=int)
    parser.add_argument("--runtime-uid", required=True, type=int)
    parser.add_argument("--runtime-gid", required=True, type=int)
    parser.add_argument("--masked-path", action="append", default=[])
    parser.add_argument("--require-net-raw", action="store_true")
    args = parser.parse_args()
    if args.result_bytes <= 0 or args.rpc_bytes <= 0:
        raise SystemExit("invocation byte limits must be positive")
    boundary = _verify_boundary(args)
    rpc_budget = _RpcBudget(args.rpc_bytes)
    control = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    control.connect(args.control)
    result_used = 0

    def send_rpc(message):
        payload = _json_bytes(message)
        rpc_budget.consume(len(payload))
        control.sendall(_HEADER.pack(len(payload)) + payload)

    def send_result(message):
        nonlocal result_used
        payload = _json_bytes(message)
        result_used += len(payload)
        if result_used > args.result_bytes:
            raise RuntimeError("package result exceeds result_bytes")
        control.sendall(_HEADER.pack(len(payload)) + payload)

    def receive_rpc():
        header = _recv_exact(control, _HEADER.size)
        (size,) = _HEADER.unpack(header)
        rpc_budget.consume(size)
        payload = _recv_exact(control, size)
        return json.loads(payload)

    send_rpc({"op": "hello", "token": args.token, "boundary": boundary})
    configuration = receive_rpc()
    (
        db_path,
        db_token,
        helper_path,
        helper_token,
        apex_domain_id,
        apex_hostname,
    ) = _parse_configuration(configuration)
    db = DatabaseClient(db_path, db_token, rpc_budget)
    helper = HelperClient(helper_path, helper_token, rpc_budget)
    runner = Runner(
        InvocationContext(
            db,
            helper,
            apex_domain_id=apex_domain_id,
            apex_hostname=apex_hostname,
        )
    )
    try:
        while True:
            try:
                message = receive_rpc()
            except EOFError:
                break
            try:
                if not isinstance(message, dict) or "op" not in message:
                    raise TypeError("invalid invocation command")
                operation = message.get("op")
                if operation == "load":
                    runner.load()
                    value = None
                elif operation == "invoke":
                    value = runner.invoke(
                        str(message.get("entry")),
                        _decode_value(message.get("request")),
                    )
                elif operation == "close":
                    send_result({"ok": True, "value": None})
                    break
                else:
                    raise ValueError("unknown invocation command")
                send_result({"ok": True, "value": _encode_value(value)})
            except BaseException as exc:
                send_result(
                    {
                        "ok": False,
                        "error": type(exc).__name__,
                        "message": str(exc),
                    }
                )
    finally:
        helper.close()
        db.close()
        control.close()
    return 0


def _encode_value(value):
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise TypeError("non-finite values are not supported")
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {
            _VALUE_ENVELOPE: [
                "bytes",
                base64.b64encode(bytes(value)).decode("ascii"),
            ]
        }
    if isinstance(value, Decimal):
        return {_VALUE_ENVELOPE: ["decimal", str(value)]}
    if isinstance(value, datetime):
        return {_VALUE_ENVELOPE: ["datetime", value.isoformat()]}
    if isinstance(value, date):
        return {_VALUE_ENVELOPE: ["date", value.isoformat()]}
    if isinstance(value, datetime_time):
        return {_VALUE_ENVELOPE: ["time", value.isoformat()]}
    if isinstance(value, UUID):
        return {_VALUE_ENVELOPE: ["uuid", str(value)]}
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            raise TypeError("mapping keys must be strings")
        return {
            _VALUE_ENVELOPE: [
                "map",
                {key: _encode_value(item) for key, item in value.items()},
            ]
        }
    if isinstance(value, (list, tuple)):
        return [_encode_value(item) for item in value]
    raise TypeError(f"value is not serializable: {type(value).__name__}")


def _decode_value(value):
    if isinstance(value, list):
        return [_decode_value(item) for item in value]
    if isinstance(value, dict):
        if set(value) == {_VALUE_ENVELOPE}:
            envelope = value[_VALUE_ENVELOPE]
            if not isinstance(envelope, list) or len(envelope) != 2:
                raise TypeError("invalid tagged value")
            kind, raw = envelope
            if not isinstance(kind, str):
                raise TypeError("invalid tagged value")
            if kind == "map":
                if not isinstance(raw, dict) or not all(
                    isinstance(key, str) for key in raw
                ):
                    raise TypeError("invalid tagged mapping")
                return {key: _decode_value(item) for key, item in raw.items()}
            if not isinstance(raw, str):
                raise TypeError("invalid tagged value")
            if kind == "bytes":
                return base64.b64decode(raw, validate=True)
            if kind == "decimal":
                return Decimal(raw)
            if kind == "datetime":
                return datetime.fromisoformat(raw)
            if kind == "date":
                return date.fromisoformat(raw)
            if kind == "time":
                return datetime_time.fromisoformat(raw)
            if kind == "uuid":
                return UUID(raw)
            raise TypeError("unknown tagged value")
        return {str(key): _decode_value(item) for key, item in value.items()}
    return value


def _json_bytes(message):
    return json.dumps(
        message,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _recv_exact(channel, size):
    chunks = []
    remaining = size
    while remaining:
        chunk = channel.recv(remaining)
        if not chunk:
            if not chunks:
                raise EOFError
            raise RuntimeError("invocation channel closed mid-frame")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _verify_boundary(args):
    if os.geteuid() != args.runtime_uid or os.getegid() != args.runtime_gid:
        raise RuntimeError("sandbox runtime identity differs from configuration")
    if os.getgroups():
        raise RuntimeError("sandbox retained supplementary groups")
    if (
        _mapped_host_id("/proc/self/uid_map", args.runtime_uid) != args.runtime_uid
        or _mapped_host_id("/proc/self/gid_map", args.runtime_gid) != args.runtime_gid
    ):
        raise RuntimeError("sandbox identity is remapped through a user namespace")
    if os.getpid() != 2:
        raise RuntimeError("sandbox PID namespace is not the isolated inner view")

    expected_environment = {
        "HOME": "/scratch",
        "TMPDIR": "/scratch",
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PWD": "/scratch",
    }
    if dict(os.environ) != expected_environment:
        raise RuntimeError("sandbox environment differs from its exact allowlist")

    system_root = Path("/usr")
    for raw in args.masked_path:
        path = Path(raw)
        if (
            not path.is_absolute()
            or path == system_root
            or not path.is_relative_to(system_root)
            or not path.is_dir()
            or not _mount_is_read_only(raw)
            or any(path.iterdir())
        ):
            raise RuntimeError("sandbox system-package mask is not empty and read-only")

    if not _mount_is_read_only("/package"):
        raise RuntimeError("accepted package snapshot mount is not read-only")
    for name in ("router.py", "lifecycle.py"):
        descriptor = os.open(
            f"/package/{name}",
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
        )
        try:
            os.read(descriptor, 1)
        finally:
            os.close(descriptor)

    write_probe = Path("/package/.site-ai-boundary-write-probe")
    try:
        descriptor = os.open(write_probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as exc:
        if exc.errno != errno.EROFS:
            raise RuntimeError(
                "package write probe was denied by DAC, not a read-only mount"
            ) from exc
    else:
        os.close(descriptor)
        write_probe.unlink(missing_ok=True)
        raise RuntimeError("accepted package snapshot is writable")

    scratch_probe = Path("/scratch/.site-ai-boundary-write-probe")
    scratch_probe.write_bytes(b"ok")
    scratch_probe.unlink()
    stats = os.statvfs("/scratch")
    scratch_capacity = stats.f_frsize * stats.f_blocks
    if scratch_capacity > args.scratch_bytes + max(4096, stats.f_frsize):
        raise RuntimeError("sandbox scratch tmpfs exceeds scratch_bytes")

    inherited = []
    for entry in Path("/proc/self/fd").iterdir():
        try:
            descriptor = int(entry.name)
            if descriptor > 2 and os.get_inheritable(descriptor):
                inherited.append(descriptor)
        except (OSError, ValueError):
            continue
    if inherited:
        raise RuntimeError("sandbox inherited an undeclared file descriptor")

    status = {}
    for line in Path("/proc/self/status").read_text(encoding="ascii").splitlines():
        key, separator, raw = line.partition(":")
        if separator and key in {
            "CapInh",
            "CapPrm",
            "CapEff",
            "CapBnd",
            "CapAmb",
            "NoNewPrivs",
        }:
            status[key] = raw.strip()
    if set(status) != {
        "CapInh",
        "CapPrm",
        "CapEff",
        "CapBnd",
        "CapAmb",
        "NoNewPrivs",
    }:
        raise RuntimeError("sandbox capability state is unavailable")
    net_raw_bit = 1 << 13
    expected_caps = net_raw_bit if args.require_net_raw else 0
    if any(
        int(status[key], 16) != expected_caps
        for key in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb")
    ):
        raise RuntimeError("sandbox capability sets differ from the exact allowlist")
    if status["NoNewPrivs"] != "1":
        raise RuntimeError("sandbox does not enforce no_new_privs")
    if args.require_net_raw:
        probe = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)
        probe.close()

    return {
        "uid": os.geteuid(),
        "gid": os.getegid(),
        "host_identity": True,
        "system_masks": list(args.masked_path),
        "pid_namespace": True,
        "package_read_only": True,
        "scratch_bounded": True,
        "clean_environment": True,
        "clean_fds": True,
        "no_new_privileges": True,
        "net_raw": bool(args.require_net_raw),
    }


def _mapped_host_id(path, inside_id):
    for line in Path(path).read_text(encoding="ascii").splitlines():
        parts = line.split()
        if len(parts) != 3:
            raise RuntimeError("sandbox identity map is malformed")
        inside, outside, length = (int(part) for part in parts)
        if inside <= inside_id < inside + length:
            return outside + (inside_id - inside)
    raise RuntimeError("sandbox identity is absent from its kernel map")


def _mount_is_read_only(mountpoint):
    for line in Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines():
        fields = line.split()
        if len(fields) >= 6 and fields[4] == mountpoint:
            return "ro" in fields[5].split(",")
    return False


if __name__ == "__main__":
    raise SystemExit(main())
