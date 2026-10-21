from __future__ import annotations

import sqlalchemy as sa

from aichiver.config import get_settings
from aichiver.db.reset import reset_schema
from aichiver.integer_limits import (
    SIGNED_INT16_MIN,
    SIGNED_INT32_MIN,
)


def _reset(engine: sa.Engine) -> dict[str, object]:
    with engine.connect() as connection:
        settings = get_settings()
        previous_owner_role = settings.database_owner_role
        settings.database_owner_role = str(
            connection.scalar(sa.text("SELECT current_user"))
        )
        connection.rollback()
        try:
            status = reset_schema(connection)
        finally:
            settings.database_owner_role = previous_owner_role

    return status


def _owned_sequence_policy(connection: sa.Connection) -> dict[str, tuple[object, ...]]:
    rows = connection.execute(sa.text("""
            SELECT table_class.relname AS table_name,
                   attribute.attname AS column_name,
                   dependency.deptype AS dependency_type,
                   attribute.attidentity AS identity_kind,
                   sequence.seqstart AS start,
                   sequence.seqmin AS minvalue,
                   sequence.seqcache AS cache
            FROM pg_catalog.pg_class AS sequence_class
            JOIN pg_catalog.pg_namespace AS sequence_namespace
              ON sequence_namespace.oid = sequence_class.relnamespace
            JOIN pg_catalog.pg_sequence AS sequence
              ON sequence.seqrelid = sequence_class.oid
            JOIN pg_catalog.pg_depend AS dependency
              ON dependency.classid = 'pg_catalog.pg_class'::regclass
             AND dependency.objid = sequence_class.oid
             AND dependency.refclassid = 'pg_catalog.pg_class'::regclass
             AND dependency.refobjsubid > 0
             AND dependency.deptype IN ('a', 'i')
            JOIN pg_catalog.pg_class AS table_class
              ON table_class.oid = dependency.refobjid
            JOIN pg_catalog.pg_namespace AS table_namespace
              ON table_namespace.oid = table_class.relnamespace
            JOIN pg_catalog.pg_attribute AS attribute
              ON attribute.attrelid = table_class.oid
             AND attribute.attnum = dependency.refobjsubid
            WHERE sequence_class.relkind = 'S'
              AND sequence_namespace.nspname = current_schema()
              AND table_namespace.nspname = current_schema()
            """)).mappings()
    return {
        f"{row['table_name']}.{row['column_name']}": (
            row["dependency_type"],
            row["identity_kind"],
            row["start"],
            row["minvalue"],
            row["cache"],
        )
        for row in rows
    }


def test_fresh_baseline_installs_exact_identity_sequences(
    postgres_engine: sa.Engine,
) -> None:
    status = _reset(postgres_engine)

    assert status["status"] == "ready", status
    int32 = ("i", "d", SIGNED_INT32_MIN, SIGNED_INT32_MIN, 1)
    with postgres_engine.begin() as connection:
        assert _owned_sequence_policy(connection) == {
            "apex_domains.id": int32,
            "artifact_files.id": ("i", "d", 0, 0, 1),
            "content_type_codes.id": (
                "i",
                "d",
                SIGNED_INT16_MIN,
                SIGNED_INT16_MIN,
                1,
            ),
            "capture_requests.id": int32,
            "runtime_failure_events.id": ("i", "d", -(1 << 63), -(1 << 63), 1),
            "crawl_plans.id": int32,
            "full_domains.id": int32,
            "get_urls.id": ("i", "d", SIGNED_INT32_MIN, SIGNED_INT32_MIN, 1024),
            "llm_jobs.id": int32,
            "post_urls.id": ("i", "d", SIGNED_INT32_MIN, SIGNED_INT32_MIN, 1024),
            "site_ai_packages.id": ("i", "d", 0, 0, 1),
            "topic_page_labels.id": int32,
        }
        assert connection.scalar(
            sa.text(
                "INSERT INTO content_type_codes (name) VALUES ('text/html') "
                "RETURNING id"
            )
        ) == SIGNED_INT16_MIN
        assert connection.scalar(
            sa.text(
                "INSERT INTO artifact_files (written_bytes) VALUES (0) RETURNING id"
            )
        ) == 0
        assert connection.scalar(
            sa.text("INSERT INTO site_ai_packages DEFAULT VALUES RETURNING id")
        ) == 0
