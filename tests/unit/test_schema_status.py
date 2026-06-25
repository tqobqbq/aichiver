from __future__ import annotations

import sqlalchemy as sa

from webarchiver.db.models import Base
import webarchiver.db.schema_status as schema_status
from webarchiver.db.schema_status import (
    FINAL_SCHEMA_REVISION,
    build_schema_status,
    reset_schema,
)


def test_schema_status_reports_old_revision_and_missing_columns() -> None:
    engine = sa.create_engine("sqlite:///:memory:", future=True)
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE alembic_version (version_num VARCHAR(255) PRIMARY KEY)"))
        connection.execute(
            sa.text("INSERT INTO alembic_version (version_num) VALUES ('0099_add_capture_search_document_search_vector')")
        )
        connection.execute(sa.text("CREATE TABLE apex_domains (id INTEGER PRIMARY KEY, apex_hostname VARCHAR(255))"))

    status = build_schema_status(engine)

    assert status["status"] == "not_ready"
    assert status["expected_revision"] == FINAL_SCHEMA_REVISION
    assert status["current_revision"] == "0099_add_capture_search_document_search_vector"
    assert "site_ai_generation_attempt_count" in status["missing_columns"]["apex_domains"]
    assert "apex_domains" in status["missing_indexes"]
    assert any("Alembic revision" in reason for reason in status["reasons"])


def test_reset_schema_recreates_final_schema_and_revision() -> None:
    engine = sa.create_engine("sqlite:///:memory:", future=True)
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE obsolete_table (id INTEGER PRIMARY KEY)"))

    status = reset_schema(engine)

    assert status["status"] == "ready"
    assert status["current_revision"] == FINAL_SCHEMA_REVISION
    assert status["missing_tables"] == []
    assert status["missing_columns"] == {}
    assert status["missing_indexes"] == {}
    assert "obsolete_table" not in sa.inspect(engine).get_table_names()


def test_schema_metadata_fingerprint_includes_indexes(monkeypatch) -> None:
    metadata = sa.MetaData()
    table = sa.Table(
        "example",
        metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("url", sa.String),
    )
    monkeypatch.setattr(Base, "metadata", metadata)

    without_index = schema_status._metadata_fingerprint()
    sa.Index("ix_example_url", table.c.url)
    with_index = schema_status._metadata_fingerprint()

    assert without_index != with_index
