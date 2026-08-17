from __future__ import annotations

import sqlalchemy as sa

from webarchiver.db.models import Base
from webarchiver.db.schema_status import build_schema_status, reset_schema
from webarchiver.db.sequence_policy import (
    CACHED_IDENTITY_COLUMNS,
    EXPLICIT_ID_COLUMNS_WITHOUT_SEQUENCE,
    HIGH_THROUGHPUT_SEQUENCE_CACHE,
    SEQUENCE_CACHE_BY_COLUMN,
)
from webarchiver.settings import get_settings


class _ExecutionFence:
    def __init__(self) -> None:
        self.quarantined_by: BaseException | None = None

    def assert_active(self) -> None:
        return None

    def quarantine(self, cause: BaseException | None = None) -> None:
        self.quarantined_by = cause


def _reset(engine: sa.Engine) -> dict[str, object]:
    fence = _ExecutionFence()
    with engine.connect() as connection:
        settings = get_settings()
        previous_owner_role = settings.database_owner_role
        settings.database_owner_role = str(
            connection.scalar(sa.text("SELECT current_user"))
        )
        connection.rollback()
        try:
            status = reset_schema(connection, execution_scope=fence)
        finally:
            settings.database_owner_role = previous_owner_role
    assert fence.quarantined_by is None
    return status


def _owned_sequence_policy(connection: sa.Connection) -> dict[str, dict[str, object]]:
    rows = connection.execute(
        sa.text(
            """
            SELECT table_class.relname AS table_name,
                   attribute.attname AS column_name,
                   sequence.seqcache::integer AS cache_size,
                   dependency.deptype AS dependency_type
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
            ORDER BY table_class.relname, attribute.attname
            """
        )
    ).mappings()
    return {
        f"{row['table_name']}.{row['column_name']}": dict(row)
        for row in rows
    }


def test_metadata_declares_only_the_two_reviewed_cached_identities() -> None:
    actual = {
        f"{table.name}.{column.name}": column.identity.cache
        for table in Base.metadata.sorted_tables
        for column in table.columns
        if column.identity is not None
    }

    assert actual == {
        identity: HIGH_THROUGHPUT_SEQUENCE_CACHE
        for identity in CACHED_IDENTITY_COLUMNS
    } == {
        "get_urls.id": 1024,
        "post_urls.id": 1024,
    }
    assert SEQUENCE_CACHE_BY_COLUMN["artifact_files.id"] == 1
    assert SEQUENCE_CACHE_BY_COLUMN["proxy_endpoints.id"] == 1
    assert {
        "artifacts.id",
        "get_captures.id",
        "get_url_states.url_id",
        "post_captures.id",
    }.issubset(EXPLICIT_ID_COLUMNS_WITHOUT_SEQUENCE)


def test_fresh_baseline_installs_exact_sequence_cache_policy(
    postgres_engine: sa.Engine,
) -> None:
    status = _reset(postgres_engine)

    assert status["status"] == "ready", status
    assert status["sequence_policy_ready"] is True
    assert status["sequence_policy_drift"] == []
    with postgres_engine.connect() as connection:
        actual = _owned_sequence_policy(connection)
        assert {
            identity: int(row["cache_size"])
            for identity, row in actual.items()
        } == SEQUENCE_CACHE_BY_COLUMN
        assert {
            identity
            for identity, row in actual.items()
            if row["dependency_type"] == "i"
        } == CACHED_IDENTITY_COLUMNS
        for identity in EXPLICIT_ID_COLUMNS_WITHOUT_SEQUENCE:
            table_name, column_name = identity.split(".")
            assert connection.scalar(
                sa.text("SELECT pg_get_serial_sequence(:table_name, :column_name)"),
                {"table_name": table_name, "column_name": column_name},
            ) is None


def test_schema_status_rejects_cached_identity_and_proxy_cache_drift(
    postgres_engine: sa.Engine,
) -> None:
    _reset(postgres_engine)
    with postgres_engine.begin() as connection:
        connection.execute(sa.text("ALTER SEQUENCE get_urls_id_seq CACHE 1"))
        connection.execute(
            sa.text("ALTER SEQUENCE proxy_endpoints_id_seq CACHE 1024")
        )

    status = build_schema_status(
        postgres_engine,
        execution_scope=_ExecutionFence(),
    )

    assert status["status"] == "not_ready"
    assert status["sequence_policy_ready"] is False
    drift = " ".join(status["sequence_policy_drift"])
    assert "get_urls.id sequence cache is 1; expected 1024" in drift
    assert "proxy_endpoints.id sequence cache is 1024; expected 1" in drift
    assert any("Sequence policy drift" in reason for reason in status["reasons"])
