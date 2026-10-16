"""PostgreSQL constraint state not covered by Alembic reflection comparison."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from aichiver.db.models import Base


def inspect_constraints(
    connection: Connection, compared_tables: Sequence[str]
) -> dict[str, list[str]]:
    drift: dict[str, list[str]] = {}
    expected_timing = {
        (
            table_name,
            "p" if isinstance(constraint, sa.PrimaryKeyConstraint) else "u",
            tuple(column.name for column in constraint.columns),
        ): (
            bool(constraint.deferrable),
            (constraint.initially or "IMMEDIATE").upper() == "DEFERRED",
        )
        for table_name in compared_tables
        for constraint in Base.metadata.tables[table_name].constraints
        if isinstance(constraint, (sa.PrimaryKeyConstraint, sa.UniqueConstraint))
    }
    rows = connection.execute(sa.text("""
        SELECT t.relname AS table_name, c.conname, c.contype,
               c.convalidated, c.conenforced, c.condeferrable, c.condeferred,
               ARRAY(
                   SELECT a.attname
                   FROM unnest(c.conkey) WITH ORDINALITY AS k(attnum, position)
                   JOIN pg_catalog.pg_attribute a
                     ON a.attrelid = c.conrelid AND a.attnum = k.attnum
                   ORDER BY k.position
               ) AS columns
        FROM pg_catalog.pg_constraint c
        JOIN pg_catalog.pg_class t ON t.oid = c.conrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace
        WHERE n.nspname = current_schema() AND c.contype IN ('f', 'c', 'p', 'u')
    """)).mappings()
    for row in rows:
        table = row["table_name"]
        if table not in compared_tables:
            continue
        if row["contype"] == "c":
            # Core values are checked at write/read boundaries, never with CHECK.
            drift.setdefault(table, []).append(f"unexpected CHECK {row['conname']}")
        elif row["contype"] == "f" and (
            not row["convalidated"] or not row["conenforced"]
        ):
            drift.setdefault(table, []).append(
                f"{row['conname']} validated={row['convalidated']}, "
                f"enforced={row['conenforced']}; expected both true"
            )
        elif row["contype"] in {"p", "u"}:
            expected = expected_timing.get(
                (table, row["contype"], tuple(row["columns"]))
            )
            actual = (row["condeferrable"], row["condeferred"])
            if expected is not None and actual != expected:
                drift.setdefault(table, []).append(
                    f"{row['conname']} deferrable={actual[0]}, "
                    f"initially_deferred={actual[1]}; expected "
                    f"deferrable={expected[0]}, initially_deferred={expected[1]}"
                )
    return drift
