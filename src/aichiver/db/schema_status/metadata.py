"""Delegate ordinary schema comparison to Alembic's PostgreSQL implementation."""

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy.engine import Connection

from aichiver.db.models import Base


def inspect_metadata(connection: Connection) -> list[str]:
    context = MigrationContext.configure(
        connection,
        opts={
            "compare_type": True,
            # PostgreSQL's default comparator executes SQL expressions. The
            # table inspector compares their catalog text without evaluation.
            "compare_server_default": False,
            # Packages may own additional tables. Only the core schema is ours.
            "include_name": lambda name, kind, parents: (
                kind != "table" or name in Base.metadata.tables
            ),
        },
    )
    differences = compare_metadata(context, Base.metadata)
    return [
        _describe(item)
        for difference in differences
        for item in (difference if isinstance(difference, list) else [difference])
    ]


def _describe(difference: tuple) -> str:
    operation, *arguments = difference
    if operation in {"add_table", "remove_table"}:
        return f"{operation} {arguments[0].name}"
    if operation in {"add_column", "remove_column"}:
        _, table, column = arguments
        return f"{operation} {table}.{column.name}"
    if operation.startswith("modify_"):
        _, table, column, _, observed, expected = arguments
        return f"{operation} {table}.{column}: {_value(observed)} -> {_value(expected)}"
    # Indexes, unique constraints and foreign keys carry their own table.
    item = arguments[0]
    columns = ", ".join(column.name for column in item.columns)
    return f"{operation} {item.table.name}.{item.name or '<unnamed>'} ({columns})"


def _value(value: object) -> str:
    return str(getattr(value, "arg", value))
