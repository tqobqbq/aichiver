from __future__ import annotations

import hashlib
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import Connection, Engine

from webarchiver.db.models import Base
from webarchiver.db.session import commit_outcome_may_be_unknown
from webarchiver.route_packages.execution_context import (
    ExecutionFence,
    ExecutionScopeRequired,
)
from webarchiver.route_packages.gates import DataTransactionFence
from webarchiver.route_packages.postgres_gates import (
    acquire_sqlalchemy_data_transaction_fence,
)

ALEMBIC_VERSION_TABLE = "alembic_version"
FINAL_SCHEMA_REVISION = "0001_fresh_schema"


def build_schema_status(
    bind: Engine | Connection,
    *,
    execution_scope: ExecutionFence | None = None,
) -> dict[str, object]:
    connection, close = _connection(bind, execution_scope=execution_scope)
    try:
        inspector = sa.inspect(connection)
        actual_tables = set(inspector.get_table_names())
        expected_tables = set(Base.metadata.tables)

        missing_tables = sorted(expected_tables - actual_tables)
        extra_tables = sorted(actual_tables - expected_tables - {ALEMBIC_VERSION_TABLE})
        missing_columns: dict[str, list[str]] = {}
        extra_columns: dict[str, list[str]] = {}
        missing_indexes: dict[str, list[str]] = {}
        extra_indexes: dict[str, list[str]] = {}
        extra_unique_indexes: dict[str, list[str]] = {}
        missing_unique_constraints: dict[str, list[str]] = {}
        extra_unique_constraints: dict[str, list[str]] = {}
        missing_foreign_keys: dict[str, list[str]] = {}
        extra_foreign_keys: dict[str, list[str]] = {}
        missing_check_constraints: dict[str, list[str]] = {}
        extra_check_constraints: dict[str, list[str]] = {}
        compared_tables = sorted(expected_tables & actual_tables)
        for table_name in compared_tables:
            table = Base.metadata.tables[table_name]
            expected_columns = set(table.columns.keys())
            actual_columns = {column["name"] for column in inspector.get_columns(table_name)}
            missing = sorted(expected_columns - actual_columns)
            extra = sorted(actual_columns - expected_columns)
            if missing:
                missing_columns[table_name] = missing
            if extra:
                extra_columns[table_name] = extra
            expected_indexes = _metadata_index_signatures(
                table.indexes,
                dialect=connection.dialect.name,
            )
            actual_indexes = _actual_index_signatures(
                inspector,
                table_name,
                dialect=connection.dialect.name,
            )
            missing_table_indexes = sorted(
                expected_indexes - actual_indexes,
                key=_index_signature_sort_key,
            )
            extra_table_indexes = sorted(
                actual_indexes - expected_indexes,
                key=_index_signature_sort_key,
            )
            if missing_table_indexes:
                missing_indexes[table_name] = [
                    _format_index_signature(signature)
                    for signature in missing_table_indexes
                ]
            if extra_table_indexes:
                extra_indexes[table_name] = [
                    _format_index_signature(signature)
                    for signature in extra_table_indexes
                ]
                semantic_indexes = [
                    signature for signature in extra_table_indexes if signature[2]
                ]
                if semantic_indexes:
                    extra_unique_indexes[table_name] = [
                        _format_index_signature(signature)
                        for signature in semantic_indexes
                    ]
            expected_uniques = _metadata_unique_signatures(table)
            actual_uniques = _actual_unique_signatures(inspector, table_name)
            missing_table_uniques = sorted(expected_uniques - actual_uniques)
            extra_table_uniques = sorted(actual_uniques - expected_uniques)
            if missing_table_uniques:
                missing_unique_constraints[table_name] = [
                    _format_unique_signature(signature)
                    for signature in missing_table_uniques
                ]
            if extra_table_uniques:
                extra_unique_constraints[table_name] = [
                    _format_unique_signature(signature)
                    for signature in extra_table_uniques
                ]
            expected_foreign_keys = _metadata_foreign_key_signatures(table)
            actual_foreign_keys = _actual_foreign_key_signatures(
                inspector,
                table_name,
            )
            missing_table_foreign_keys = sorted(
                expected_foreign_keys - actual_foreign_keys
            )
            extra_table_foreign_keys = sorted(
                actual_foreign_keys - expected_foreign_keys
            )
            if missing_table_foreign_keys:
                missing_foreign_keys[table_name] = [
                    _format_foreign_key_signature(signature)
                    for signature in missing_table_foreign_keys
                ]
            if extra_table_foreign_keys:
                extra_foreign_keys[table_name] = [
                    _format_foreign_key_signature(signature)
                    for signature in extra_table_foreign_keys
                ]
            expected_checks = _metadata_check_signatures(table)
            actual_checks = _actual_check_signatures(inspector, table_name)
            missing_table_checks = sorted(
                expected_checks - actual_checks,
                key=_check_signature_sort_key,
            )
            extra_table_checks = sorted(
                actual_checks - expected_checks,
                key=_check_signature_sort_key,
            )
            if missing_table_checks:
                missing_check_constraints[table_name] = [
                    _format_check_signature(signature)
                    for signature in missing_table_checks
                ]
            if extra_table_checks:
                extra_check_constraints[table_name] = [
                    _format_check_signature(signature)
                    for signature in extra_table_checks
                ]

        revisions = _read_alembic_revisions(connection, inspector)
        current_revision = revisions[0] if len(revisions) == 1 else None
        revision_ready = revisions == [FINAL_SCHEMA_REVISION]
        structure_ready = not any(
            (
                missing_tables,
                missing_columns,
                extra_columns,
                missing_indexes,
                extra_unique_indexes,
                missing_unique_constraints,
                extra_unique_constraints,
                missing_foreign_keys,
                extra_foreign_keys,
                missing_check_constraints,
                extra_check_constraints,
            )
        )
        ready = revision_ready and structure_ready
        reasons = _schema_reasons(
            revision_ready=revision_ready,
            revisions=revisions,
            missing_tables=missing_tables,
            missing_columns=missing_columns,
            extra_columns=extra_columns,
            missing_indexes=missing_indexes,
            extra_unique_indexes=extra_unique_indexes,
            missing_unique_constraints=missing_unique_constraints,
            extra_unique_constraints=extra_unique_constraints,
            missing_foreign_keys=missing_foreign_keys,
            extra_foreign_keys=extra_foreign_keys,
            missing_check_constraints=missing_check_constraints,
            extra_check_constraints=extra_check_constraints,
        )
        return {
            "status": "ready" if ready else "not_ready",
            "expected_revision": FINAL_SCHEMA_REVISION,
            "current_revision": current_revision,
            "revisions": revisions,
            "revision_ready": revision_ready,
            "structure_ready": structure_ready,
            "fingerprint": _metadata_fingerprint(),
            "missing_tables": missing_tables,
            "extra_tables": extra_tables,
            "missing_columns": missing_columns,
            "extra_columns": extra_columns,
            "missing_indexes": missing_indexes,
            "extra_indexes": extra_indexes,
            "extra_unique_indexes": extra_unique_indexes,
            "missing_unique_constraints": missing_unique_constraints,
            "extra_unique_constraints": extra_unique_constraints,
            "missing_foreign_keys": missing_foreign_keys,
            "extra_foreign_keys": extra_foreign_keys,
            "missing_check_constraints": missing_check_constraints,
            "extra_check_constraints": extra_check_constraints,
            "reasons": reasons or ["database schema matches ORM metadata"],
        }
    finally:
        if close:
            _close_connection(connection, execution_scope)


def reset_schema(
    connection: Connection,
    *,
    execution_scope: ExecutionFence,
) -> dict[str, object]:
    if not isinstance(connection, Connection):
        raise TypeError("schema reset requires an explicit SQLAlchemy Connection")
    transaction = None
    commit_started = False
    try:
        _assert_active(execution_scope)
        transaction = connection.begin()
        _acquire_schema_reset_fence(connection)
        _drop_existing_tables(connection)
        _upgrade_to_head(connection)
        _assert_active(execution_scope)
        commit_started = True
        transaction.commit()
    except BaseException as failure:
        if commit_started and commit_outcome_may_be_unknown(failure):
            execution_scope.quarantine(failure)
            raise
        if transaction is None:
            raise
        try:
            transaction.rollback()
        except BaseException as rollback_failure:
            execution_scope.quarantine(rollback_failure)
            raise BaseExceptionGroup(
                "schema reset and rollback both failed",
                [failure, rollback_failure],
            ) from None
        raise
    _assert_active(execution_scope)
    verification = connection.begin()
    try:
        _acquire_schema_reset_fence(connection)
        status = build_schema_status(
            connection,
            execution_scope=execution_scope,
        )
        _assert_active(execution_scope)
        return status
    finally:
        verification.rollback()


def _acquire_schema_reset_fence(connection: Connection) -> None:
    if connection.dialect.name == "postgresql":
        acquire_sqlalchemy_data_transaction_fence(
            connection,
            DataTransactionFence.validation(),
        )


def _upgrade_to_head(connection: Connection) -> None:
    project_root = Path(__file__).resolve().parents[3]
    config = Config(str(project_root / "alembic.ini"))
    config.set_main_option("script_location", str(project_root / "migrations"))
    config.attributes["connection"] = connection
    command.upgrade(config, "head")


def _drop_existing_tables(connection: Connection) -> None:
    inspector = sa.inspect(connection)
    table_names = sorted(name for name in inspector.get_table_names() if not name.startswith("sqlite_"))
    if not table_names:
        return
    preparer = connection.dialect.identifier_preparer
    if connection.dialect.name == "postgresql":
        schema_name = connection.execute(sa.text("SELECT current_schema()")).scalar()
        for table_name in table_names:
            qualified = _qualified_table(preparer, table_name, schema_name=schema_name)
            connection.execute(sa.text(f"DROP TABLE IF EXISTS {qualified} CASCADE"))
        return
    if connection.dialect.name == "sqlite":
        connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
        try:
            for table_name in table_names:
                connection.execute(sa.text(f"DROP TABLE IF EXISTS {preparer.quote(table_name)}"))
        finally:
            connection.execute(sa.text("PRAGMA foreign_keys=ON"))
        return
    metadata = sa.MetaData()
    for table_name in table_names:
        sa.Table(table_name, metadata)
    metadata.drop_all(bind=connection)


def _qualified_table(preparer: sa.sql.compiler.IdentifierPreparer, table_name: str, *, schema_name: str | None) -> str:
    table = preparer.quote(table_name)
    return f"{preparer.quote_schema(schema_name)}.{table}" if schema_name else table


def _connection(
    bind: Engine | Connection,
    *,
    execution_scope: ExecutionFence | None,
) -> tuple[Connection, bool]:
    if isinstance(bind, Engine):
        if execution_scope is None:
            raise ExecutionScopeRequired(
                "opening a schema connection requires an execution fence"
            )
        _assert_active(execution_scope)
        return bind.connect(), True
    return bind, False


def _assert_active(execution_scope: ExecutionFence) -> None:
    try:
        execution_scope.assert_active()
    except BaseException as failure:
        execution_scope.quarantine(failure)
        raise


def _close_connection(
    connection: Connection,
    execution_scope: ExecutionFence | None,
) -> None:
    try:
        connection.close()
    except BaseException as failure:
        if execution_scope is not None:
            execution_scope.quarantine(failure)
        raise


def _read_alembic_revisions(connection: Connection, inspector: sa.Inspector) -> list[str]:
    if not inspector.has_table(ALEMBIC_VERSION_TABLE):
        return []
    rows = connection.execute(
        sa.text(f"SELECT version_num FROM {ALEMBIC_VERSION_TABLE} ORDER BY version_num")
    ).scalars()
    return [str(row) for row in rows]


def _schema_reasons(
    *,
    revision_ready: bool,
    revisions: Sequence[str],
    missing_tables: Sequence[str],
    missing_columns: dict[str, list[str]],
    extra_columns: dict[str, list[str]],
    missing_indexes: dict[str, list[str]],
    extra_unique_indexes: dict[str, list[str]],
    missing_unique_constraints: dict[str, list[str]],
    extra_unique_constraints: dict[str, list[str]],
    missing_foreign_keys: dict[str, list[str]],
    extra_foreign_keys: dict[str, list[str]],
    missing_check_constraints: dict[str, list[str]],
    extra_check_constraints: dict[str, list[str]],
) -> list[str]:
    reasons: list[str] = []
    if not revision_ready:
        observed = ", ".join(revisions) if revisions else "<none>"
        reasons.append(f"Alembic revision is {observed}; expected {FINAL_SCHEMA_REVISION}")
    if missing_tables:
        reasons.append(f"Missing tables: {', '.join(missing_tables[:8])}")
    if missing_columns:
        fragments = [
            f"{table}.{column}"
            for table, columns in sorted(missing_columns.items())
            for column in columns
        ]
        reasons.append(f"Missing columns: {', '.join(fragments[:12])}")
    if extra_columns:
        fragments = [
            f"{table}.{column}"
            for table, columns in sorted(extra_columns.items())
            for column in columns
        ]
        reasons.append(f"Unexpected columns: {', '.join(fragments[:12])}")
    if missing_indexes:
        fragments = [
            f"{table}.{index}"
            for table, indexes in sorted(missing_indexes.items())
            for index in indexes
        ]
        reasons.append(f"Missing indexes: {', '.join(fragments[:8])}")
    if extra_unique_indexes:
        fragments = [
            f"{table}.{index}"
            for table, indexes in sorted(extra_unique_indexes.items())
            for index in indexes
        ]
        reasons.append(f"Unexpected unique indexes: {', '.join(fragments[:8])}")
    if missing_unique_constraints:
        fragments = [
            f"{table}.{constraint}"
            for table, constraints in sorted(missing_unique_constraints.items())
            for constraint in constraints
        ]
        reasons.append(
            f"Missing or mismatched unique constraints: {', '.join(fragments[:8])}"
        )
    if extra_unique_constraints:
        fragments = [
            f"{table}.{constraint}"
            for table, constraints in sorted(extra_unique_constraints.items())
            for constraint in constraints
        ]
        reasons.append(
            f"Unexpected unique constraints: {', '.join(fragments[:8])}"
        )
    if missing_foreign_keys:
        fragments = [
            f"{table}.{foreign_key}"
            for table, foreign_keys in sorted(missing_foreign_keys.items())
            for foreign_key in foreign_keys
        ]
        reasons.append(
            f"Missing or mismatched foreign keys: {', '.join(fragments[:8])}"
        )
    if extra_foreign_keys:
        fragments = [
            f"{table}.{foreign_key}"
            for table, foreign_keys in sorted(extra_foreign_keys.items())
            for foreign_key in foreign_keys
        ]
        reasons.append(f"Unexpected foreign keys: {', '.join(fragments[:8])}")
    if missing_check_constraints:
        fragments = [
            f"{table}.{constraint}"
            for table, constraints in sorted(missing_check_constraints.items())
            for constraint in constraints
        ]
        reasons.append(
            f"Missing or mismatched check constraints: {', '.join(fragments[:8])}"
        )
    if extra_check_constraints:
        fragments = [
            f"{table}.{constraint}"
            for table, constraints in sorted(extra_check_constraints.items())
            for constraint in constraints
        ]
        reasons.append(
            f"Unexpected check constraints: {', '.join(fragments[:8])}"
        )
    return reasons


def _metadata_index_signatures(
    indexes: object,
    *,
    dialect: str,
) -> set[tuple[str, tuple[str, ...], bool, str]]:
    signatures: set[tuple[str, tuple[str, ...], bool, str]] = set()
    for index in indexes:
        options = index.dialect_options.get(dialect)
        predicate = options.get("where") if options is not None else None
        signatures.add(
            (
                str(index.name or "<unnamed>"),
                tuple(str(column.name or "<expression>") for column in index.columns),
                bool(index.unique),
                _normalize_predicate(predicate),
            )
        )
    return signatures


def _actual_index_signatures(
    inspector: sa.Inspector,
    table_name: str,
    *,
    dialect: str,
) -> set[tuple[str, tuple[str, ...], bool, str]]:
    signatures: set[tuple[str, tuple[str, ...], bool, str]] = set()
    for index in inspector.get_indexes(table_name):
        # PostgreSQL exposes the backing index of a UNIQUE constraint in both
        # inspector collections.  The constraint is compared separately; its
        # physical shadow is not an independent index.
        if index.get("duplicates_constraint"):
            continue
        options = index.get("dialect_options") or {}
        predicate = options.get(f"{dialect}_where") if hasattr(options, "get") else None
        signatures.add(
            (
                str(index.get("name") or "<unnamed>"),
                tuple(
                    str(column) if column is not None else "<expression>"
                    for column in (index.get("column_names") or ())
                ),
                bool(index.get("unique")),
                _normalize_predicate(predicate),
            )
        )
    return signatures


def _normalize_predicate(predicate: object | None) -> str:
    if predicate is None:
        return ""
    value = " ".join(str(predicate).lower().replace('"', "").split())
    while value.startswith("(") and value.endswith(")"):
        value = value[1:-1].strip()
    return value


def _format_index_signature(
    signature: tuple[str, tuple[str, ...], bool, str],
) -> str:
    name, columns, unique, predicate = signature
    kind = "UNIQUE INDEX" if unique else "INDEX"
    where = f" WHERE {predicate}" if predicate else ""
    return f"{name} {kind} ({', '.join(columns)}){where}"


def _index_signature_sort_key(
    signature: tuple[str, tuple[str, ...], bool, str],
) -> tuple[str, tuple[str, ...], bool, str]:
    return signature


def _metadata_index_fingerprint(index: sa.Index) -> str:
    columns = ", ".join(
        str(column.name or "<expression>") for column in index.columns
    )
    predicates = []
    for dialect in ("postgresql", "sqlite"):
        options = index.dialect_options.get(dialect)
        predicate = options.get("where") if options is not None else None
        if normalized := _normalize_predicate(predicate):
            predicates.append(f"{dialect}={normalized}")
    suffix = f" WHERE {'; '.join(predicates)}" if predicates else ""
    kind = "UNIQUE INDEX" if index.unique else "INDEX"
    return f"{index.name or '<unnamed>'} {kind} ({columns}){suffix}"


def _metadata_unique_signatures(table: sa.Table) -> set[tuple[str, tuple[str, ...]]]:
    return {
        (
            str(constraint.name or "<unnamed>"),
            tuple(column.name for column in constraint.columns),
        )
        for constraint in table.constraints
        if isinstance(constraint, sa.UniqueConstraint)
    }


def _actual_unique_signatures(
    inspector: sa.Inspector,
    table_name: str,
) -> set[tuple[str, tuple[str, ...]]]:
    return {
        (
            str(constraint.get("name") or "<unnamed>"),
            tuple(str(column) for column in constraint.get("column_names") or ()),
        )
        for constraint in inspector.get_unique_constraints(table_name)
    }


def _format_unique_signature(signature: tuple[str, tuple[str, ...]]) -> str:
    name, columns = signature
    return f"{name} UNIQUE ({', '.join(columns)})"


def _metadata_foreign_key_signatures(
    table: sa.Table,
) -> set[tuple[tuple[str, ...], str, tuple[str, ...], str, str]]:
    return {
        (
            tuple(element.parent.name for element in constraint.elements),
            constraint.referred_table.name,
            tuple(element.column.name for element in constraint.elements),
            _normalize_fk_action(constraint.ondelete),
            _normalize_fk_action(constraint.onupdate),
        )
        for constraint in table.foreign_key_constraints
    }


def _actual_foreign_key_signatures(
    inspector: sa.Inspector,
    table_name: str,
) -> set[tuple[tuple[str, ...], str, tuple[str, ...], str, str]]:
    signatures: set[tuple[tuple[str, ...], str, tuple[str, ...], str, str]] = set()
    for constraint in inspector.get_foreign_keys(table_name):
        options = constraint.get("options") or {}
        signatures.add(
            (
                tuple(str(column) for column in constraint.get("constrained_columns") or ()),
                str(constraint.get("referred_table") or "<missing>"),
                tuple(str(column) for column in constraint.get("referred_columns") or ()),
                _normalize_fk_action(options.get("ondelete")),
                _normalize_fk_action(options.get("onupdate")),
            )
        )
    return signatures


def _normalize_fk_action(action: object | None) -> str:
    normalized = " ".join(str(action or "NO ACTION").upper().split())
    return "NO ACTION" if normalized == "NO ACTION" else normalized


def _format_foreign_key_signature(
    signature: tuple[tuple[str, ...], str, tuple[str, ...], str, str],
) -> str:
    columns, referred_table, referred_columns, ondelete, onupdate = signature
    return (
        f"FOREIGN KEY ({', '.join(columns)}) REFERENCES {referred_table} "
        f"({', '.join(referred_columns)}) ON DELETE {ondelete} ON UPDATE {onupdate}"
    )


def _metadata_check_signatures(
    table: sa.Table,
) -> set[tuple[str | None, str]]:
    return {
        (constraint.name, _normalize_check_expression(constraint.sqltext))
        for constraint in table.constraints
        if isinstance(constraint, sa.CheckConstraint)
    }


def _actual_check_signatures(
    inspector: sa.Inspector,
    table_name: str,
) -> set[tuple[str | None, str]]:
    signatures: set[tuple[str | None, str]] = set()
    for constraint in inspector.get_check_constraints(table_name):
        expression = _normalize_check_expression(constraint.get("sqltext") or "")
        options = constraint.get("dialect_options") or {}
        enabled_options = (
            sorted(key for key, value in options.items() if value)
            if isinstance(options, dict)
            else []
        )
        if enabled_options:
            expression = f"{expression} [{', '.join(enabled_options)}]"
        name = constraint.get("name")
        signatures.add((str(name) if name is not None else None, expression))
    return signatures


def _normalize_check_expression(expression: object) -> str:
    normalized = " ".join(
        str(expression)
        .lower()
        .replace('"', "")
        .replace("(", " ")
        .replace(")", " ")
        .split()
    )
    parts = normalized.split()
    if len(parts) == 5 and parts[1:] == ["between", "0", "and", "100"]:
        return normalized
    if (
        len(parts) == 7
        and parts[1:] == [">=", "0", "and", parts[0], "<=", "100"]
    ):
        return f"{parts[0]} between 0 and 100"
    return normalized


def _format_check_signature(signature: tuple[str | None, str]) -> str:
    name, expression = signature
    return f"{name or '<unnamed>'} ({expression})"


def _check_signature_sort_key(
    signature: tuple[str | None, str],
) -> tuple[str, str]:
    name, expression = signature
    return name or "", expression


def _metadata_fingerprint() -> str:
    parts: list[str] = []
    for table in sorted(Base.metadata.tables.values(), key=lambda item: item.name):
        columns = ",".join(column.name for column in table.columns)
        indexes = ";".join(
            _metadata_index_fingerprint(index)
            for index in sorted(table.indexes, key=lambda item: item.name or "")
        )
        unique_constraints = ";".join(
            _format_unique_signature(signature)
            for signature in sorted(_metadata_unique_signatures(table))
        )
        foreign_keys = ";".join(
            _format_foreign_key_signature(signature)
            for signature in sorted(_metadata_foreign_key_signatures(table))
        )
        checks = ";".join(
            _format_check_signature(signature)
            for signature in sorted(
                _metadata_check_signatures(table),
                key=_check_signature_sort_key,
            )
        )
        parts.append(
            f"{table.name}:columns={columns}:indexes={indexes}:"
            f"unique_constraints={unique_constraints}:foreign_keys={foreign_keys}:"
            f"checks={checks}"
        )
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
