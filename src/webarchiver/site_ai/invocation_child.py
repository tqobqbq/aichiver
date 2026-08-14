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
from pathlib import Path, PurePosixPath
import socket
import stat
import struct
import sys
from threading import Lock
from types import ModuleType
from uuid import UUID

_HEADER = struct.Struct("!Q")
_VALUE_ENVELOPE = "$wa"
_PACKAGE_ROOT = Path("/package")
_CAPABILITY_KEYS = (
    "CapInh",
    "CapPrm",
    "CapEff",
    "CapBnd",
    "CapAmb",
)
_LOCATION_PATH_BYTES = 1024
_LOCATION_FUNCTION_BYTES = 256
_LOCATION_FUNCTION_NAMES = frozenset(
    {
        "<module>",
        "<lambda>",
        "<listcomp>",
        "<dictcomp>",
        "<setcomp>",
        "<genexpr>",
    }
)
_DATABASE_ERROR_CODES = frozenset({"database_error", "sql_rejected"})
_DATABASE_ERROR_MESSAGES = {
    "database_error": "database operation failed",
    "sql_rejected": "database statement is not permitted",
}
_PLAN_BUDGET_HELPER_ERROR = "plan_budget_exhausted"
_PLAN_BUDGET_CONTROL_ERROR = "PlanBudgetExhausted"
_PLAN_BUDGET_MESSAGE = "plan invocation budget is exhausted"
_SQL_ARGUMENT_UNSET = object()
_DATABASE_ERROR_ORIGIN = "ctx.db.execute"
_DATABASE_DIAGNOSTIC_INTEGER_MAX = 2_147_483_647
_DATABASE_ERROR_KINDS = frozenset(
    {
        "CardinalityViolation",
        "CheckViolation",
        "DataError",
        "DatabaseError",
        "DatatypeMismatch",
        "DeadlockDetected",
        "DependentObjectsStillExist",
        "DuplicateColumn",
        "DuplicateObject",
        "DuplicateTable",
        "ForeignKeyViolation",
        "InsufficientPrivilege",
        "IntegrityError",
        "InterfaceError",
        "InternalError",
        "InvalidColumnReference",
        "InvalidDatetimeFormat",
        "InvalidForeignKey",
        "InvalidTextRepresentation",
        "NotNullViolation",
        "NotSupportedError",
        "NumericValueOutOfRange",
        "ObjectInUse",
        "OperationalError",
        "ProgrammingError",
        "QueryCanceled",
        "SerializationFailure",
        "StringDataRightTruncation",
        "SyntaxError",
        "TooManyConnections",
        "UndefinedColumn",
        "UndefinedObject",
        "UndefinedTable",
        "UniqueViolation",
    }
)
_SQL_POLICY_REASON_CODES = frozenset(
    {"positional_parameter_count_mismatch", "statement_policy_rejected"}
)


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


def _valid_database_error_kind(value):
    return bool(type(value) is str and value in _DATABASE_ERROR_KINDS)


def _valid_database_sqlstate(value):
    return bool(
        type(value) is str
        and (
            value == "unknown"
            or (
                len(value) == 5
                and value.isascii()
                and value.isalnum()
                and value.upper() == value
            )
        )
    )


def _valid_database_diagnostic_integer(value):
    return bool(type(value) is int and 1 <= value <= _DATABASE_DIAGNOSTIC_INTEGER_MAX)


@dataclass(frozen=True, slots=True)
class DatabaseErrorContext:
    """Fixed-schema, value-free locator for one ctx.db failure."""

    origin: str
    error_kind: str
    sqlstate: str
    call_index: int
    server_statement_position: int | None = None

    def __post_init__(self):
        if (
            self.origin != _DATABASE_ERROR_ORIGIN
            or not _valid_database_error_kind(self.error_kind)
            or not _valid_database_sqlstate(self.sqlstate)
            or not _valid_database_diagnostic_integer(self.call_index)
            or (
                self.server_statement_position is not None
                and not _valid_database_diagnostic_integer(
                    self.server_statement_position
                )
            )
        ):
            raise ValueError("database error context is invalid")


def _parse_database_error_context(value):
    if type(value) is not dict:
        return None
    required = {"origin", "error_kind", "sqlstate", "call_index"}
    if set(value) not in (required, required | {"server_statement_position"}):
        return None
    try:
        return DatabaseErrorContext(
            origin=value["origin"],
            error_kind=value["error_kind"],
            sqlstate=value["sqlstate"],
            call_index=value["call_index"],
            server_statement_position=value.get("server_statement_position"),
        )
    except (TypeError, ValueError):
        return None


def _database_error_context_wire(value):
    if not isinstance(value, DatabaseErrorContext):
        return None
    try:
        verified = DatabaseErrorContext(
            origin=value.origin,
            error_kind=value.error_kind,
            sqlstate=value.sqlstate,
            call_index=value.call_index,
            server_statement_position=value.server_statement_position,
        )
    except (AttributeError, TypeError, ValueError):
        return None
    payload = {
        "origin": verified.origin,
        "error_kind": verified.error_kind,
        "sqlstate": verified.sqlstate,
        "call_index": verified.call_index,
    }
    if verified.server_statement_position is not None:
        payload["server_statement_position"] = verified.server_statement_position
    return payload


class DatabaseRpcError(RuntimeError):
    """A value-safe database broker failure returned to authored code."""

    __slots__ = ("database_context", "error_code", "reason_code")

    def __init__(
        self,
        message,
        *,
        error_code=None,
        reason_code=None,
        database_context=None,
    ):
        if type(error_code) is not str or error_code not in _DATABASE_ERROR_CODES:
            error_code = None
        if (
            error_code != "sql_rejected"
            or type(reason_code) is not str
            or reason_code not in _SQL_POLICY_REASON_CODES
        ):
            reason_code = None
        if error_code != "database_error" or not isinstance(
            database_context, DatabaseErrorContext
        ):
            database_context = None
        super().__init__(_DATABASE_ERROR_MESSAGES.get(error_code, "ctx.db failed"))
        self.error_code = error_code
        self.reason_code = reason_code
        self.database_context = database_context


class _PlanBudgetExhausted(RuntimeError):
    """Private marker for the trusted helper budget terminal."""

    __slots__ = ()

    def __init__(self):
        super().__init__(f"{_PLAN_BUDGET_HELPER_ERROR}: {_PLAN_BUDGET_MESSAGE}")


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

    def execute(
        self,
        sql=_SQL_ARGUMENT_UNSET,
        parameters=None,
        *,
        statement=_SQL_ARGUMENT_UNSET,
    ):
        sql = _resolve_sql_argument(sql, statement)
        with self.__lock:
            self._send(
                {
                    "op": "execute",
                    "sql": sql,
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

    def scalar(
        self,
        sql=_SQL_ARGUMENT_UNSET,
        parameters=None,
        *,
        statement=_SQL_ARGUMENT_UNSET,
    ):
        return self.execute(
            sql=sql,
            parameters=parameters,
            statement=statement,
        ).scalar()

    def scalars(
        self,
        sql=_SQL_ARGUMENT_UNSET,
        parameters=None,
        *,
        statement=_SQL_ARGUMENT_UNSET,
    ):
        return self.execute(
            sql=sql,
            parameters=parameters,
            statement=statement,
        ).scalars()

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
            error_code = frame.get("error")
            if error_code not in _DATABASE_ERROR_CODES:
                raise RuntimeError(
                    message if isinstance(message, str) else "ctx.db failed"
                )
            reason_code = frame.get("reason_code")
            if (
                error_code != "sql_rejected"
                or type(reason_code) is not str
                or reason_code not in _SQL_POLICY_REASON_CODES
            ):
                reason_code = None
            database_context = (
                _parse_database_error_context(frame.get("database"))
                if error_code == "database_error"
                else None
            )
            raise DatabaseRpcError(
                _DATABASE_ERROR_MESSAGES.get(error_code, "ctx.db failed"),
                error_code=error_code,
                reason_code=reason_code,
                database_context=database_context,
            )


def _resolve_sql_argument(sql, statement):
    """Prefer the public ``sql=`` name while retaining the legacy alias."""

    if sql is _SQL_ARGUMENT_UNSET:
        if statement is _SQL_ARGUMENT_UNSET:
            raise TypeError("ctx.db SQL is required")
        return statement
    if statement is not _SQL_ARGUMENT_UNSET:
        raise TypeError("ctx.db SQL was provided more than once")
    return sql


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
            if error == _PLAN_BUDGET_HELPER_ERROR:
                if message != _PLAN_BUDGET_MESSAGE:
                    self._protocol_error(
                        "ctx helper returned an invalid plan budget response"
                    )
                raise _PlanBudgetExhausted()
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

    def ensure_crawl_plan(self, entrypoint, interval_seconds):
        if (
            not isinstance(entrypoint, str)
            or not entrypoint
            or entrypoint != entrypoint.strip()
            or len(entrypoint) > 200
            or not entrypoint.isprintable()
        ):
            raise ValueError(
                "ensure_crawl_plan entrypoint must be bounded canonical text"
            )
        if (
            isinstance(interval_seconds, bool)
            or not isinstance(interval_seconds, int)
            or not 1 <= interval_seconds <= 2_147_483_647
        ):
            raise ValueError(
                "ensure_crawl_plan interval_seconds must be a positive INTEGER"
            )
        value = self.__helper.call(
            "ensure_crawl_plan",
            {
                "entrypoint": entrypoint,
                "interval_seconds": interval_seconds,
            },
        )
        return _positive_identifier(value, "ensure_crawl_plan")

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
        isinstance(key, str) and isinstance(item, str) for key, item in value.items()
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
        or any(
            ord(character) < 32 or ord(character) == 127 for character in apex_hostname
        )
    ):
        raise RuntimeError("invocation apex identity is invalid")
    return int(apex_domain_id), apex_hostname


def _parse_configuration(
    value: object,
) -> tuple[str, str, str, str, int | None, str | None]:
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
        isinstance(key, str) and isinstance(item, str) for key, item in headers.items()
    ):
        raise RuntimeError("fetch helper returned invalid headers")
    if not isinstance(cookies, list) or not all(
        isinstance(item, dict) for item in cookies
    ):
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
                send_result(_failure_response(exc))
    finally:
        helper.close()
        db.close()
        control.close()
    return 0


def _failure_response(exc, *, package_root=_PACKAGE_ROOT):
    if type(exc) is _PlanBudgetExhausted:
        # This marker can originate only from the private helper client path.
        # Do not attach candidate frames or exception-controlled text.  The
        # parent still classifies the terminal only from its host-owned budget.
        return {
            "ok": False,
            "error": _PLAN_BUDGET_CONTROL_ERROR,
            "message": _PLAN_BUDGET_MESSAGE,
        }
    response = {
        "ok": False,
        # The fixed label stays for host classification.  This invocation's own
        # exception chain (type and message) crosses separately so repair
        # feedback can name the real symptom; the host re-validates the shape
        # and scrubs infrastructure coordinates before anything reaches the
        # model.  Frames are validated again by the host; fixed database
        # diagnostics cross verbatim.
        "error": "PackageError",
        "message": "candidate execution failed",
    }
    if isinstance(exc, DatabaseRpcError):
        response["error"] = "DatabaseRpcError"
        response["message"] = "ctx.db failed"
        error_code = exc.error_code
        reason_code = exc.reason_code
        if type(error_code) is str and error_code in _DATABASE_ERROR_CODES:
            response["message"] = _DATABASE_ERROR_MESSAGES[error_code]
            response["error_code"] = error_code
            if (
                error_code == "sql_rejected"
                and type(reason_code) is str
                and reason_code in _SQL_POLICY_REASON_CODES
            ):
                response["reason_code"] = reason_code
            if error_code == "database_error":
                database_context = _database_error_context_wire(exc.database_context)
                if database_context is not None:
                    response["database"] = database_context
    frames = _failure_frames(exc, package_root=package_root)
    if frames:
        response["frames"] = frames
    if not isinstance(exc, DatabaseRpcError):
        # ``ctx.db`` failures keep only the fixed database vocabulary above; a
        # generic exception chain would risk re-carrying an underlying driver
        # error.  Every other candidate failure attaches its own bounded chain.
        chain = _exception_chain_wire(exc)
        if chain:
            response["exception_chain"] = chain
    return response


_EXCEPTION_CHAIN_LIMIT = 3
_EXCEPTION_TYPE_CHARS = 64
_EXCEPTION_MESSAGE_CHARS = 600


def _exception_chain_wire(exc):
    """Return this invocation's own bounded exception chain for repair feedback."""

    try:
        entries = []
        seen = set()
        current = exc
        while current is not None and len(entries) < _EXCEPTION_CHAIN_LIMIT:
            identity = id(current)
            if identity in seen:
                break
            seen.add(identity)
            name = type(current).__name__
            if (
                not isinstance(name, str)
                or not name
                or not name.isidentifier()
                or len(name) > _EXCEPTION_TYPE_CHARS
            ):
                break
            entry = {"type": name}
            try:
                message = str(current)
            except BaseException:
                message = ""
            cleaned = _printable_exception_message(message)
            if cleaned:
                entry["message"] = cleaned
            entries.append(entry)
            follower = current.__cause__
            if follower is None and not current.__suppress_context__:
                follower = current.__context__
            current = follower
        return entries
    except BaseException:
        # Error reporting must never replace the authored failure.
        return []


def _printable_exception_message(value):
    if not isinstance(value, str):
        return None
    normalized = " ".join(value.split())
    cleaned = "".join(
        character for character in normalized if character.isprintable()
    )
    if not cleaned:
        return None
    return cleaned[:_EXCEPTION_MESSAGE_CHARS]


def _failure_frames(exc, *, package_root=_PACKAGE_ROOT):
    """Return up to three nearest candidate frames ending at the symptom."""

    try:
        candidates = []
        seen = set()
        current = exc.__traceback__
        while current is not None:
            frame = current.tb_frame
            relative = _package_python_path(
                frame.f_code.co_filename,
                package_root=package_root,
            )
            line = current.tb_lineno
            function = frame.f_code.co_name
            if (
                relative is not None
                and type(line) is int
                and 1 <= line <= 2_147_483_647
                and _safe_function_name(function)
            ):
                key = (relative, line, function)
                if key not in seen:
                    candidates.append(
                        {
                            "path": relative,
                            "line": line,
                            "function": function,
                        }
                    )
                    seen.add(key)
            current = current.tb_next
        if not candidates:
            return []
        selected = candidates[-3:]
        roles = ("upstream", "caller", "symptom")[-len(selected) :]
        return [
            dict(frame, role=role) for role, frame in zip(roles, selected, strict=True)
        ]
    except BaseException:
        # Error reporting must never replace the authored failure, and an
        # unprovable frame must never cross the child boundary.
        return []


def _package_python_path(filename, *, package_root):
    if not isinstance(filename, str) or not filename:
        return None
    root = os.fspath(package_root)
    prefix = root.rstrip("/") + "/"
    if not filename.startswith(prefix):
        return None
    relative = filename[len(prefix) :]
    if (
        not relative
        or "\\" in relative
        or not _bounded_printable_utf8(relative, _LOCATION_PATH_BYTES)
    ):
        return None
    path = PurePosixPath(relative)
    if (
        path.is_absolute()
        or path.as_posix() != relative
        or any(part in {"", ".", ".."} for part in path.parts)
        or path.suffix != ".py"
    ):
        return None
    if not _plain_package_python_file(Path(root), path):
        return None
    return relative


def _plain_package_python_file(root, path):
    try:
        metadata = os.lstat(root)
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            return False
        current = root
        for part in path.parts[:-1]:
            current = current / part
            metadata = os.lstat(current)
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
                return False
        metadata = os.lstat(current / path.parts[-1])
        return not stat.S_ISLNK(metadata.st_mode) and stat.S_ISREG(metadata.st_mode)
    except (OSError, ValueError):
        return False


def _safe_function_name(value):
    return (
        isinstance(value, str)
        and _bounded_printable_utf8(value, _LOCATION_FUNCTION_BYTES)
        and (value.isidentifier() or value in _LOCATION_FUNCTION_NAMES)
    )


def _bounded_printable_utf8(value, limit):
    if not value or not all(character.isprintable() for character in value):
        return False
    try:
        return len(value.encode("utf-8")) <= limit
    except UnicodeEncodeError:
        return False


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
        if separator and key in {*_CAPABILITY_KEYS, "NoNewPrivs"}:
            status[key] = raw.strip()
    if set(status) != {*_CAPABILITY_KEYS, "NoNewPrivs"}:
        raise RuntimeError("sandbox capability state is unavailable")
    try:
        capabilities = {key: int(status[key], 16) for key in _CAPABILITY_KEYS}
    except ValueError as exc:
        raise RuntimeError("sandbox capability state is invalid") from exc
    if any(capabilities.values()):
        raise RuntimeError("sandbox capability sets differ from the exact allowlist")
    if status["NoNewPrivs"] != "1":
        raise RuntimeError("sandbox does not enforce no_new_privs")

    network_namespace = os.stat("/proc/self/ns/net")
    if (
        not stat.S_ISREG(network_namespace.st_mode)
        or network_namespace.st_dev <= 0
        or network_namespace.st_ino <= 0
    ):
        raise RuntimeError("sandbox network namespace identity is invalid")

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
        "network_namespace": {
            "device": network_namespace.st_dev,
            "inode": network_namespace.st_ino,
        },
        "capabilities": capabilities,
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
