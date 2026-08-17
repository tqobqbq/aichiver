"""Invocation-scoped PostgreSQL transaction broker for package ``ctx.db``.

The package-side object is a bounded RPC client.  It has no SQLAlchemy
``Session``, connection, DSN, transaction method, or database credential.  A
host-side broker owns one new physical PostgreSQL connection and one root
transaction for the entire invocation.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time as datetime_time
from decimal import Decimal
from enum import StrEnum
import base64
import json
import math
import os
from pathlib import Path
import socket
import struct
from threading import Lock
from uuid import UUID

from pglast import ast, parse_sql
from pglast.enums import ObjectType
from pglast.parser import ParseError
from pglast.visitors import Visitor
from webarchiver.site_ai.errors import SiteAiPlatformExecutionError
from webarchiver.site_ai.rpc_budget import RpcLimitExceeded

SqlParameters = Mapping[str, object] | Sequence[object] | None
_FRAME_HEADER = struct.Struct("!Q")
_VALUE_ENVELOPE = "$wa"
_ALLOWED_DROP_TYPES = {
    ObjectType.OBJECT_INDEX,
    ObjectType.OBJECT_MATVIEW,
    ObjectType.OBJECT_SEQUENCE,
    ObjectType.OBJECT_TABLE,
    ObjectType.OBJECT_TYPE,
    ObjectType.OBJECT_VIEW,
}
_ALLOWED_RENAME_TYPES = _ALLOWED_DROP_TYPES | {
    ObjectType.OBJECT_COLUMN,
    ObjectType.OBJECT_TABCONSTRAINT,
}
_ALLOWED_COMMENT_TYPES = _ALLOWED_RENAME_TYPES
_FORBIDDEN_FUNCTIONS = {
    "lo_export",
    "lo_import",
    "pg_advisory_lock",
    "pg_advisory_lock_shared",
    "pg_advisory_xact_lock",
    "pg_advisory_xact_lock_shared",
    "pg_advisory_unlock",
    "pg_advisory_unlock_all",
    "pg_advisory_unlock_shared",
    "pg_backup_start",
    "pg_backup_stop",
    "pg_cancel_backend",
    "pg_create_restore_point",
    "pg_export_snapshot",
    "pg_file_rename",
    "pg_file_unlink",
    "pg_file_write",
    "pg_logical_emit_message",
    "pg_log_backend_memory_contexts",
    "pg_ls_archive_statusdir",
    "pg_ls_dir",
    "pg_ls_logicalmapdir",
    "pg_ls_logicalsnapdir",
    "pg_ls_logdir",
    "pg_ls_replslotdir",
    "pg_ls_summariesdir",
    "pg_ls_tmpdir",
    "pg_ls_waldir",
    "pg_notify",
    "pg_promote",
    "pg_read_binary_file",
    "pg_read_file",
    "pg_reload_conf",
    "pg_rotate_logfile",
    "pg_stat_file",
    "pg_start_backup",
    "pg_stop_backup",
    "pg_switch_wal",
    "pg_terminate_backend",
    "pg_try_advisory_lock",
    "pg_try_advisory_lock_shared",
    "pg_try_advisory_xact_lock",
    "pg_try_advisory_xact_lock_shared",
    "pg_write_binary_file",
    "set_config",
}
SQL_POLICY_REASON_CODES = frozenset(
    {
        "positional_parameter_count_mismatch",
        "statement_policy_rejected",
    }
)
_DEFAULT_SQL_POLICY_REASON_CODE = "statement_policy_rejected"


class DatabaseBrokerError(RuntimeError):
    """Base error for a broker boundary or settlement failure."""


class SqlPolicyError(DatabaseBrokerError, ValueError):
    """A statement is outside the package table-data capability."""

    def __init__(
        self,
        message: str,
        *,
        reason_code: str = _DEFAULT_SQL_POLICY_REASON_CODE,
    ) -> None:
        if type(reason_code) is not str or reason_code not in SQL_POLICY_REASON_CODES:
            raise ValueError("SQL policy reason code is not allowlisted")
        super().__init__(message)
        self.reason_code = reason_code


class BrokerLimitExceeded(DatabaseBrokerError, RpcLimitExceeded):
    """The declared invocation RPC budget was exhausted."""


class BrokerClosed(DatabaseBrokerError):
    """The package data ingress has already been sealed."""


class BrokerSettlementError(DatabaseBrokerError):
    """The broker protocol did not reach a committable settlement.

    This error does not, by itself, mean that a capability is still live.  The
    transaction owner may still prove a full rollback.  The narrower
    ``ExecutionBoundaryUnknown`` family below is reserved for failures where
    process or database capability reclamation really is unknown.
    """


class TransactionNotCommittable(DatabaseBrokerError):
    """The boundary settled, but this invocation must roll back."""


class CommitOutcomeUnknown(DatabaseBrokerError, SiteAiPlatformExecutionError):
    """PostgreSQL may have committed, so rollback must not be claimed."""


class RollbackOutcomeUnknown(DatabaseBrokerError, SiteAiPlatformExecutionError):
    """PostgreSQL did not confirm rollback or connection reclamation."""


class ExecutionBoundaryUnknown(DatabaseBrokerError, SiteAiPlatformExecutionError):
    """A process, cgroup, or database capability may still be live."""


class CommittedBoundaryUnknown(ExecutionBoundaryUnknown):
    """COMMIT was acknowledged, but capability cleanup is unproved."""


class BackendTerminationUnknown(ExecutionBoundaryUnknown):
    """The platform could not prove that the package backend ended."""


class BrokerProcessTerminationUnknown(ExecutionBoundaryUnknown):
    """The platform could not prove broker process/cgroup reclamation."""


class TransactionState(StrEnum):
    OPEN = "open"
    STARTING = "starting"
    COMMITTED = "committed"
    ROLLED_BACK = "rolled_back"
    INDETERMINATE = "indeterminate"
    CLOSED = "closed"


@dataclass(frozen=True, slots=True)
class DatabaseResult:
    """Detached rows; no driver cursor or connection crosses the RPC lane."""

    columns: tuple[str, ...]
    rows: tuple[tuple[object, ...], ...]
    rowcount: int | None

    def all(self) -> list[tuple[object, ...]]:
        return list(self.rows)

    def mappings(self) -> list[dict[str, object]]:
        return [dict(zip(self.columns, row, strict=True)) for row in self.rows]

    def first(self) -> tuple[object, ...] | None:
        return self.rows[0] if self.rows else None

    def scalar(self) -> object | None:
        row = self.first()
        return row[0] if row else None

    def scalars(self) -> list[object]:
        return [row[0] for row in self.rows]


@dataclass(frozen=True, slots=True)
class PlatformResult:
    """Detached result for the post-cleanup platform control lane."""

    columns: tuple[str, ...] = ()
    rows: tuple[tuple[object, ...], ...] = ()
    rowcount: int | None = None

    def scalar(self) -> object | None:
        return self.rows[0][0] if self.rows and self.rows[0] else None


@dataclass(frozen=True, slots=True)
class BackendEndProof:
    backend_pid: int | None
    terminate_requested: bool
    backend_absent: bool
    application_name: str | None = None
    backend_start: object | None = None

    @property
    def clean(self) -> bool:
        return self.backend_absent


@dataclass(frozen=True, slots=True)
class BrokerSettlementProof:
    broker_id: str
    db_backend_pid: int
    ingress_sealed: bool
    rpc_thread_stopped: bool
    active_requests: int
    had_inflight_at_seal: bool
    commit_forbidden: bool

    @property
    def settled(self) -> bool:
        return (
            self.ingress_sealed
            and self.rpc_thread_stopped
            and self.active_requests == 0
        )

    @property
    def committable(self) -> bool:
        return bool(
            self.settled and not self.had_inflight_at_seal and not self.commit_forbidden
        )


@dataclass(frozen=True, slots=True)
class BrokerEndpoint:
    broker_id: str
    socket_path: Path
    token: str


class SqlPolicy:
    """PostgreSQL-parser-backed single-statement table capability."""

    def validate(self, statement: object, parameters: SqlParameters = None) -> str:
        if not isinstance(statement, str) or not statement.strip():
            raise SqlPolicyError("ctx.db statement must be a non-empty SQL string")
        parseable = _replace_driver_placeholders(statement, parameters)
        try:
            parsed = parse_sql(parseable)
        except ParseError as exc:
            raise SqlPolicyError(
                "ctx.db statement is not valid PostgreSQL SQL"
            ) from exc
        if len(parsed) != 1:
            raise SqlPolicyError("ctx.db accepts exactly one SQL statement")
        raw = parsed[0]
        node = raw.stmt
        if getattr(raw, "stmt_len", 0) not in {0, len(parseable)}:
            # pglast normally reports zero for a sole statement.  A non-zero
            # shorter span indicates trailing SQL that must not be ignored.
            trailing = parseable[int(raw.stmt_location) + int(raw.stmt_len) :]
            if trailing.strip().strip(";").strip():
                raise SqlPolicyError("ctx.db accepts exactly one SQL statement")
        self._validate_top_level(node)
        _ForbiddenFunctionVisitor()(node)
        return statement

    @staticmethod
    def _validate_top_level(node: ast.Node) -> None:
        node_name = type(node).__name__
        if node_name in {
            "SelectStmt",
            "InsertStmt",
            "UpdateStmt",
            "DeleteStmt",
            "MergeStmt",
            "TruncateStmt",
            "CreateSeqStmt",
            "AlterSeqStmt",
            "ViewStmt",
            "CreateEnumStmt",
            "AlterEnumStmt",
            "CompositeTypeStmt",
        }:
            return
        if isinstance(node, ast.CreateStmt):
            if getattr(node, "tablespacename", None):
                raise SqlPolicyError("ctx.db cannot select a server tablespace")
            return
        if isinstance(node, ast.AlterTableStmt):
            if node.objtype not in _ALLOWED_RENAME_TYPES:
                raise SqlPolicyError("ctx.db ALTER target is outside table data")
            for command in node.cmds or ():
                subtype = getattr(getattr(command, "subtype", None), "name", "")
                if subtype in {"AT_ChangeOwner", "AT_SetTableSpace"}:
                    raise SqlPolicyError(
                        "ctx.db cannot change ownership or server tablespace"
                    )
            return
        if isinstance(node, ast.DropStmt):
            if node.removeType not in _ALLOWED_DROP_TYPES or node.concurrent:
                raise SqlPolicyError("ctx.db DROP target is outside table data")
            return
        if isinstance(node, ast.IndexStmt):
            if node.concurrent:
                raise SqlPolicyError("ctx.db cannot create an index concurrently")
            if getattr(node, "tableSpace", None):
                raise SqlPolicyError("ctx.db cannot select a server tablespace")
            return
        if isinstance(node, ast.CreateTableAsStmt):
            if node.objtype not in {
                ObjectType.OBJECT_TABLE,
                ObjectType.OBJECT_MATVIEW,
            }:
                raise SqlPolicyError("ctx.db CREATE target is outside table data")
            if getattr(getattr(node, "into", None), "tableSpaceName", None):
                raise SqlPolicyError("ctx.db cannot select a server tablespace")
            return
        if isinstance(node, ast.RefreshMatViewStmt):
            if node.concurrent:
                raise SqlPolicyError(
                    "ctx.db cannot refresh a materialized view concurrently"
                )
            return
        if isinstance(node, ast.RenameStmt):
            if node.renameType not in _ALLOWED_RENAME_TYPES:
                raise SqlPolicyError("ctx.db RENAME target is outside table data")
            return
        if isinstance(node, ast.AlterObjectSchemaStmt):
            if node.objectType not in _ALLOWED_DROP_TYPES:
                raise SqlPolicyError("ctx.db schema change is outside table data")
            return
        if isinstance(node, ast.CommentStmt):
            if node.objtype not in _ALLOWED_COMMENT_TYPES:
                raise SqlPolicyError("ctx.db COMMENT target is outside table data")
            return
        raise SqlPolicyError(f"ctx.db command is not allowed: {node_name}")


class _ForbiddenFunctionVisitor(Visitor):
    def visit_FuncCall(self, _ancestors: object, node: ast.FuncCall) -> None:
        names = tuple(
            str(part.sval).lower()
            for part in node.funcname or ()
            if isinstance(part, ast.String)
        )
        if names and (
            names[-1] in _FORBIDDEN_FUNCTIONS
            or names[-1] == "dblink"
            or names[-1].startswith("dblink_")
        ):
            raise SqlPolicyError(
                f"ctx.db cannot call platform/session function {names[-1]}"
            )


class _RpcBudget:
    def __init__(self, limit: int) -> None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError("rpc_bytes must be a positive integer")
        self.limit = limit
        self.used = 0
        self._lock = Lock()

    @property
    def remaining(self) -> int:
        with self._lock:
            return self.limit - self.used

    def consume(self, size: int) -> None:
        with self._lock:
            if size < 0 or self.used + size > self.limit:
                raise BrokerLimitExceeded("ctx.db exceeded its rpc_bytes limit")
            self.used += size


class DatabaseClient:
    """Package-side detached SQL API used by ``ctx.db``."""

    __slots__ = ("__budget", "__socket")

    def __init__(self, endpoint: BrokerEndpoint, *, rpc_bytes: int) -> None:
        if not isinstance(endpoint, BrokerEndpoint):
            raise TypeError("database endpoint is invalid")
        channel = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        channel.connect(os.fspath(endpoint.socket_path))
        self.__socket = channel
        self.__budget = _RpcBudget(rpc_bytes)
        _send_frame(
            channel,
            {"op": "hello", "token": endpoint.token},
            self.__budget,
        )
        hello = _recv_frame(channel, self.__budget)
        if not isinstance(hello, dict) or hello.get("ok") is not True:
            channel.close()
            raise DatabaseBrokerError("ctx.db broker handshake failed")

    def execute(
        self,
        sql: object,
        parameters: SqlParameters = None,
    ) -> DatabaseResult:
        _send_frame(
            self.__socket,
            {
                "op": "execute",
                "sql": sql,
                "params": _encode_value(parameters),
            },
            self.__budget,
        )
        first = _recv_frame(self.__socket, self.__budget)
        _raise_remote_error(first)
        if not isinstance(first, dict) or first.get("kind") != "start":
            raise DatabaseBrokerError("ctx.db returned an invalid result header")
        raw_columns = first.get("columns")
        if not isinstance(raw_columns, list) or not all(
            isinstance(item, str) for item in raw_columns
        ):
            raise DatabaseBrokerError("ctx.db returned invalid columns")
        rows: list[tuple[object, ...]] = []
        while True:
            frame = _recv_frame(self.__socket, self.__budget)
            _raise_remote_error(frame)
            if not isinstance(frame, dict):
                raise DatabaseBrokerError("ctx.db returned an invalid frame")
            if frame.get("kind") == "end":
                break
            if frame.get("kind") != "rows":
                raise DatabaseBrokerError("ctx.db returned an invalid row frame")
            decoded = _decode_value(frame.get("rows"))
            if not isinstance(decoded, list):
                raise DatabaseBrokerError("ctx.db returned invalid rows")
            for row in decoded:
                if not isinstance(row, (list, tuple)) or len(row) != len(raw_columns):
                    raise DatabaseBrokerError("ctx.db returned a malformed row")
                rows.append(tuple(row))
        rowcount = first.get("rowcount")
        if isinstance(rowcount, bool) or not isinstance(rowcount, int):
            rowcount = None
        return DatabaseResult(tuple(raw_columns), tuple(rows), rowcount)

    def scalar(
        self,
        sql: object,
        parameters: SqlParameters = None,
    ) -> object | None:
        return self.execute(sql=sql, parameters=parameters).scalar()

    def scalars(
        self,
        sql: object,
        parameters: SqlParameters = None,
    ) -> list[object]:
        return self.execute(sql=sql, parameters=parameters).scalars()

    def close(self) -> None:
        channel, self.__socket = self.__socket, None  # type: ignore[assignment]
        _close_socket(channel)


def _verify_data_role(connection: object, *, owner_role: str) -> None:
    cursor = connection.cursor()
    try:
        cursor.execute(
            """
            SELECT
                session_user,
                current_user,
                owner.rolcanlogin,
                owner.rolsuper,
                owner.rolcreatedb,
                owner.rolcreaterole,
                owner.rolreplication,
                owner.rolbypassrls,
                login.rolcanlogin,
                login.rolinherit,
                login.rolsuper,
                login.rolcreatedb,
                login.rolcreaterole,
                login.rolreplication,
                login.rolbypassrls,
                (
                    SELECT pg_catalog.count(*) = 1
                       AND pg_catalog.bool_and(
                           membership.admin_option IS FALSE
                           AND membership.inherit_option IS TRUE
                           AND membership.set_option IS TRUE
                       )
                    FROM pg_catalog.pg_auth_members AS membership
                    WHERE membership.member = login.oid
                      AND membership.roleid = owner.oid
                ),
                NOT EXISTS (
                    SELECT 1
                    FROM pg_catalog.pg_auth_members AS membership
                    WHERE membership.member IN (login.oid, owner.oid)
                      AND NOT (
                          membership.member = login.oid
                          AND membership.roleid = owner.oid
                      )
                ),
                NOT EXISTS (
                    SELECT 1
                    FROM pg_catalog.pg_proc AS function_proc
                    JOIN pg_catalog.pg_namespace AS function_namespace
                      ON function_namespace.oid = function_proc.pronamespace
                    JOIN pg_catalog.pg_language AS function_language
                      ON function_language.oid = function_proc.prolang
                    LEFT JOIN pg_catalog.pg_depend AS extension_membership
                      ON extension_membership.classid =
                         'pg_catalog.pg_proc'::pg_catalog.regclass
                     AND extension_membership.objid = function_proc.oid
                     AND extension_membership.objsubid = 0
                     AND extension_membership.refclassid =
                         'pg_catalog.pg_extension'::pg_catalog.regclass
                     AND extension_membership.deptype = 'e'
                    LEFT JOIN pg_catalog.pg_extension AS installed_extension
                      ON installed_extension.oid = extension_membership.refobjid
                    WHERE (
                        pg_catalog.has_function_privilege(
                            login.oid, function_proc.oid, 'EXECUTE'
                        )
                        OR pg_catalog.has_function_privilege(
                            owner.oid, function_proc.oid, 'EXECUTE'
                        )
                    )
                      AND (
                          function_proc.prosecdef IS FALSE
                          AND (
                              (
                                  function_namespace.nspname IN (
                                      'pg_catalog', 'information_schema'
                                  )
                                  AND (
                                      installed_extension.oid IS NULL
                                      OR installed_extension.extname = 'plpgsql'
                                  )
                              )
                              OR (
                                  function_namespace.nspname = 'public'
                                  AND function_proc.proname =
                                      'webarchiver_project_second'
                                  AND function_proc.prokind = 'f'
                                  AND function_proc.pronargs = 1
                                  AND pg_catalog.oidvectortypes(
                                      function_proc.proargtypes
                                  ) = 'timestamp with time zone'
                                  AND function_proc.prorettype =
                                      'pg_catalog.int4'::pg_catalog.regtype
                                  AND function_proc.proretset IS FALSE
                                  AND function_proc.proallargtypes IS NULL
                                  AND function_proc.proargmodes IS NULL
                                  AND function_proc.proargnames =
                                      ARRAY['value']
                                  AND function_language.lanname = 'plpgsql'
                                  AND function_proc.provolatile = 'i'
                                  AND function_proc.proisstrict IS TRUE
                                  AND function_proc.proparallel = 's'
                                  AND function_proc.proleakproof IS FALSE
                                  AND function_proc.proconfig =
                                      ARRAY['search_path=""']
                                  AND function_proc.proacl IS NULL
                                  AND function_proc.proowner = owner.oid
                                  AND installed_extension.oid IS NULL
                              )
                          )
                      ) IS NOT TRUE
                )
            FROM pg_catalog.pg_roles AS owner
            CROSS JOIN pg_catalog.pg_roles AS login
            WHERE owner.rolname = %s
              AND login.rolname = session_user
            """,
            (owner_role,),
        )
        row = cursor.fetchone()
    finally:
        cursor.close()
    if row is None or len(row) != 18:
        raise DatabaseBrokerError("ctx.db execution role cannot be verified")
    (
        session_identity,
        current_identity,
        owner_login,
        owner_superuser,
        owner_createdb,
        owner_createrole,
        owner_replication,
        owner_bypassrls,
        data_login,
        data_inherit,
        data_superuser,
        data_createdb,
        data_createrole,
        data_replication,
        data_bypassrls,
        safe_owner_membership,
        only_owner_membership,
        safe_executable_function_surface,
    ) = row
    if (
        session_identity == owner_role
        or current_identity != owner_role
        or owner_login is not False
        or owner_superuser is not False
        or owner_createdb is not False
        or owner_createrole is not False
        or owner_replication is not False
        or owner_bypassrls is not False
        or data_login is not True
        or data_inherit is not True
        or data_superuser is not False
        or data_createdb is not False
        or data_createrole is not False
        or data_replication is not False
        or data_bypassrls is not False
        or safe_owner_membership is not True
        or only_owner_membership is not True
        or safe_executable_function_surface is not True
    ):
        raise DatabaseBrokerError("ctx.db execution role has forbidden privileges")


def _require_in_transaction(connection: object) -> None:
    info = getattr(connection, "info", None)
    status = getattr(info, "transaction_status", None)
    name = getattr(status, "name", None)
    if name != "INTRANS":
        raise DatabaseBrokerError("ctx.db left its platform root transaction")


def _replace_driver_placeholders(statement: str, parameters: SqlParameters) -> str:
    """Replace psycopg placeholders only for parsing, never for execution."""

    output: list[str] = []
    positional = 0
    named: set[str] = set()
    index = 0
    length = len(statement)
    state = "plain"
    dollar_tag = ""
    while index < length:
        char = statement[index]
        pair = statement[index : index + 2]
        if state == "plain":
            if pair == "--":
                state = "line_comment"
                output.append(pair)
                index += 2
                continue
            if pair == "/*":
                state = "block_comment"
                output.append(pair)
                index += 2
                continue
            if char == "'":
                state = "single"
            elif char == '"':
                state = "double"
            elif char == "$":
                end = statement.find("$", index + 1)
                if end >= 0:
                    candidate = statement[index : end + 1]
                    tag = candidate[1:-1]
                    if (not tag or (tag[0].isalpha() or tag[0] == "_")) and all(
                        item.isalnum() or item == "_" for item in tag
                    ):
                        state = "dollar"
                        dollar_tag = candidate
                        output.append(candidate)
                        index = end + 1
                        continue
            elif pair == "%s":
                positional += 1
                output.append("NULL")
                index += 2
                continue
            elif pair == "%%":
                output.append("%%")
                index += 2
                continue
            elif pair == "%@" or pair == "%t":
                raise SqlPolicyError("ctx.db accepts only psycopg value placeholders")
            elif char == "%" and index + 2 < length and statement[index + 1] == "(":
                end = statement.find(")s", index + 2)
                if end < 0:
                    raise SqlPolicyError("ctx.db named placeholder is malformed")
                name = statement[index + 2 : end]
                if not name or not all(item.isalnum() or item == "_" for item in name):
                    raise SqlPolicyError("ctx.db named placeholder is malformed")
                named.add(name)
                output.append("NULL")
                index = end + 2
                continue
            output.append(char)
            index += 1
            continue
        if state == "line_comment":
            output.append(char)
            index += 1
            if char == "\n":
                state = "plain"
            continue
        if state == "block_comment":
            output.append(char)
            index += 1
            if pair == "*/":
                output.append("/")
                index += 1
                state = "plain"
            continue
        if state in {"single", "double"}:
            quote = "'" if state == "single" else '"'
            output.append(char)
            index += 1
            if char == quote:
                if index < length and statement[index] == quote:
                    output.append(quote)
                    index += 1
                else:
                    state = "plain"
            continue
        if state == "dollar":
            if statement.startswith(dollar_tag, index):
                output.append(dollar_tag)
                index += len(dollar_tag)
                state = "plain"
            else:
                output.append(char)
                index += 1
            continue
    if state in {"single", "double", "block_comment", "dollar"}:
        # PostgreSQL will reject it too, but make parameter rewriting explicit.
        raise SqlPolicyError("ctx.db statement has an unterminated literal or comment")
    if positional and named:
        raise SqlPolicyError("ctx.db cannot mix positional and named placeholders")
    if positional:
        if not isinstance(parameters, Sequence) or isinstance(
            parameters, (str, bytes, bytearray, memoryview)
        ):
            raise SqlPolicyError("ctx.db positional placeholders require a sequence")
        if len(parameters) != positional:
            raise SqlPolicyError(
                "ctx.db positional parameter count does not match SQL",
                reason_code="positional_parameter_count_mismatch",
            )
    elif named:
        if not isinstance(parameters, Mapping) or set(parameters) != named:
            raise SqlPolicyError("ctx.db named parameters do not match SQL")
    elif parameters is not None and parameters != () and parameters != []:
        if not (isinstance(parameters, Mapping) and not parameters):
            raise SqlPolicyError("ctx.db parameters were supplied without placeholders")
    return "".join(output)


def _encode_value(value: object) -> object:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise TypeError("ctx.db values must be finite")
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
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise TypeError("ctx.db mapping keys must be strings")
        return {
            _VALUE_ENVELOPE: [
                "map",
                {key: _encode_value(item) for key, item in value.items()},
            ]
        }
    if isinstance(value, Sequence) and not isinstance(value, str):
        return [_encode_value(item) for item in value]
    raise TypeError(f"ctx.db value is not serializable: {type(value).__name__}")


def _decode_value(value: object) -> object:
    if isinstance(value, list):
        return [_decode_value(item) for item in value]
    if isinstance(value, dict):
        if set(value) == {_VALUE_ENVELOPE}:
            envelope = value[_VALUE_ENVELOPE]
            if not isinstance(envelope, list) or len(envelope) != 2:
                raise DatabaseBrokerError("ctx.db tagged value is invalid")
            kind, raw = envelope
            if not isinstance(kind, str):
                raise DatabaseBrokerError("ctx.db tagged value is invalid")
            if kind == "map":
                if not isinstance(raw, dict) or not all(
                    isinstance(key, str) for key in raw
                ):
                    raise DatabaseBrokerError("ctx.db tagged mapping is invalid")
                return {key: _decode_value(item) for key, item in raw.items()}
            if not isinstance(raw, str):
                raise DatabaseBrokerError("ctx.db tagged value is invalid")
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
            raise DatabaseBrokerError("ctx.db tagged value type is unknown")
        return {str(key): _decode_value(item) for key, item in value.items()}
    return value


def _frame_bytes(message: object) -> bytes:
    try:
        return json.dumps(
            message,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise DatabaseBrokerError("ctx.db RPC value is not JSON serializable") from exc


def _send_frame(channel: socket.socket, message: object, budget: _RpcBudget) -> None:
    payload = _frame_bytes(message)
    budget.consume(len(payload))
    channel.sendall(_FRAME_HEADER.pack(len(payload)) + payload)


def _recv_frame(
    channel: socket.socket,
    budget: _RpcBudget,
    *,
    allow_eof: bool = False,
) -> object | None:
    header = _recv_exact(channel, _FRAME_HEADER.size, allow_eof=allow_eof)
    if header is None:
        return None
    (size,) = _FRAME_HEADER.unpack(header)
    # Reserve before reading the body.  The budget may be shared by several
    # RPC lanes, so a separate ``remaining`` check would race another reader
    # and permit both frames to allocate beyond the invocation limit.
    budget.consume(size)
    payload = _recv_exact(channel, size)
    assert payload is not None
    try:
        return json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DatabaseBrokerError("ctx.db RPC frame is invalid JSON") from exc


def _recv_exact(
    channel: socket.socket,
    size: int,
    *,
    allow_eof: bool = False,
) -> bytes | None:
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = channel.recv(remaining)
        if not chunk:
            if allow_eof and not chunks:
                return None
            raise DatabaseBrokerError("ctx.db RPC channel closed mid-frame")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _raise_remote_error(frame: object) -> None:
    if isinstance(frame, dict) and frame.get("ok") is False:
        message = frame.get("message")
        raise DatabaseBrokerError(
            str(message) if isinstance(message, str) else "ctx.db request failed"
        )


def _close_socket(channel: socket.socket | None) -> None:
    if channel is None:
        return
    try:
        channel.close()
    except OSError:
        pass


__all__ = [
    "BackendEndProof",
    "BackendTerminationUnknown",
    "BrokerClosed",
    "BrokerEndpoint",
    "BrokerLimitExceeded",
    "BrokerSettlementError",
    "BrokerSettlementProof",
    "BrokerProcessTerminationUnknown",
    "CommittedBoundaryUnknown",
    "CommitOutcomeUnknown",
    "DatabaseBrokerError",
    "DatabaseClient",
    "DatabaseResult",
    "ExecutionBoundaryUnknown",
    "PlatformResult",
    "RollbackOutcomeUnknown",
    "SQL_POLICY_REASON_CODES",
    "SqlParameters",
    "SqlPolicy",
    "SqlPolicyError",
    "TransactionNotCommittable",
    "TransactionState",
]
