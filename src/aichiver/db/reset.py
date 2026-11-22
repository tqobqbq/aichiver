from __future__ import annotations

from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import Connection

from aichiver.db.schema import FINAL_SCHEMA_REVISION
from aichiver.infra.database_maintenance import migration_bootstrap_lock


def reset_schema(connection: Connection) -> dict[str, object]:
    with migration_bootstrap_lock(connection):
        _drop_existing_tables(connection)
        with connection.begin():
            # Drop the old function after its dependent table defaults are gone.
            connection.execute(sa.text("DROP FUNCTION IF EXISTS public.aichiver_project_second(timestamptz)"))
            _upgrade_to_head(connection)
    return {"status": "ready", "current_revision": FINAL_SCHEMA_REVISION}


def _upgrade_to_head(connection: Connection) -> None:
    project_root = Path(__file__).resolve().parents[3]
    config = Config(str(project_root / "alembic.ini"))
    config.set_main_option("script_location", str(project_root / "migrations"))
    config.attributes["connection"] = connection
    command.upgrade(config, "head")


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
