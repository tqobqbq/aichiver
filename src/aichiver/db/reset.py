from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from aichiver.db.schema import create_schema


def reset_schema(connection: Connection) -> dict[str, object]:
    """Drop every table of the current schema, then create the fresh one."""
    _drop_existing_tables(connection)
    with connection.begin():
        # Drop the old function after its dependent table defaults are gone.
        connection.execute(sa.text("DROP FUNCTION IF EXISTS public.aichiver_project_second(timestamptz)"))
        create_schema(connection)
    return {"status": "ready"}


def _drop_existing_tables(connection: Connection) -> None:
    inspector = sa.inspect(connection)
    table_names = sorted(inspector.get_table_names())
    preparer = connection.dialect.identifier_preparer
    schema_name = connection.execute(sa.text("SELECT current_schema()")).scalar()
    connection.rollback()
    # Packages can own thousands of tables; one transaction would exhaust the
    # shared lock table, and a half-finished reset is simply rerun.
    for table_name in table_names:
        qualified = _qualified_table(preparer, table_name, schema_name=schema_name)
        with connection.begin():
            connection.execute(sa.text(f"DROP TABLE IF EXISTS {qualified} CASCADE"))


def _qualified_table(
    preparer: sa.sql.compiler.IdentifierPreparer,
    table_name: str,
    *,
    schema_name: str | None,
) -> str:
    table = preparer.quote(table_name)
    return f"{preparer.quote_schema(schema_name)}.{table}" if schema_name else table
