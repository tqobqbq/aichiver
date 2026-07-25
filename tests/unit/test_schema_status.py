from __future__ import annotations

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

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
            sa.text(
                "INSERT INTO alembic_version (version_num) VALUES "
                "('0099_add_capture_search_document_search_vector')"
            )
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
    assert status["extra_unique_indexes"] == {}
    assert status["missing_unique_constraints"] == {}
    assert status["missing_foreign_keys"] == {}
    assert status["missing_check_constraints"] == {}
    assert status["extra_check_constraints"] == {}
    assert "obsolete_table" not in sa.inspect(engine).get_table_names()


@pytest.mark.parametrize(
    ("unique", "predicate"),
    [
        (False, sa.text("is_deleted IS 0")),
        (True, None),
    ],
)
def test_schema_status_rejects_weakened_partial_unique_index(
    unique,
    predicate,
) -> None:
    engine = sa.create_engine("sqlite:///:memory:", future=True)
    reset_schema(engine)
    with engine.begin() as connection:
        operations = Operations(MigrationContext.configure(connection))
        operations.drop_index(
            "uq_site_ai_record_stage_key",
            table_name="site_ai_record_views",
        )
        kwargs = {"sqlite_where": predicate} if predicate is not None else {}
        operations.create_index(
            "uq_site_ai_record_stage_key",
            "site_ai_record_views",
            [
                "site_package_id",
                "stage",
                "staging_run_id",
                "record_type",
                "record_key",
            ],
            unique=unique,
            **kwargs,
        )

    status = build_schema_status(engine)

    assert status["status"] == "not_ready"
    assert status["structure_ready"] is False
    assert any(
        index.startswith("uq_site_ai_record_stage_key UNIQUE INDEX")
        for index in status["missing_indexes"]["site_ai_record_views"]
    )
    assert any("Missing indexes" in reason for reason in status["reasons"])


def test_schema_status_rejects_missing_artifact_content_identity() -> None:
    engine = sa.create_engine("sqlite:///:memory:", future=True)
    reset_schema(engine)
    with engine.begin() as connection:
        operations = Operations(MigrationContext.configure(connection))
        with operations.batch_alter_table("artifacts") as batch:
            batch.drop_constraint("uq_artifacts_size_hash", type_="unique")

    status = build_schema_status(engine)

    assert status["status"] == "not_ready"
    assert status["missing_unique_constraints"] == {
        "artifacts": [
            "uq_artifacts_size_hash UNIQUE (size_bytes, content_hash)"
        ]
    }
    assert any(
        "Missing or mismatched unique constraints" in reason
        for reason in status["reasons"]
    )


def test_schema_status_rejects_extra_unique_index() -> None:
    engine = sa.create_engine("sqlite:///:memory:", future=True)
    reset_schema(engine)
    with engine.begin() as connection:
        Operations(MigrationContext.configure(connection)).create_index(
            "uq_site_ai_record_source_url",
            "site_ai_record_views",
            ["source_url"],
            unique=True,
        )

    status = build_schema_status(engine)

    assert status["status"] == "not_ready"
    assert status["extra_unique_indexes"] == {
        "site_ai_record_views": [
            "uq_site_ai_record_source_url UNIQUE INDEX (source_url)"
        ]
    }
    assert any(
        "Unexpected unique indexes" in reason for reason in status["reasons"]
    )


def test_schema_status_allows_extra_non_unique_index() -> None:
    engine = sa.create_engine("sqlite:///:memory:", future=True)
    reset_schema(engine)
    with engine.begin() as connection:
        Operations(MigrationContext.configure(connection)).create_index(
            "ix_site_ai_record_source_url_extra",
            "site_ai_record_views",
            ["source_url"],
            unique=False,
        )

    status = build_schema_status(engine)

    assert status["status"] == "ready"
    assert status["extra_indexes"] == {
        "site_ai_record_views": [
            "ix_site_ai_record_source_url_extra INDEX (source_url)"
        ]
    }
    assert status["extra_unique_indexes"] == {}


def test_schema_status_rejects_removed_page_content_signature_column() -> None:
    engine = sa.create_engine("sqlite:///:memory:", future=True)
    reset_schema(engine)
    with engine.begin() as connection:
        operations = Operations(MigrationContext.configure(connection))
        with operations.batch_alter_table("get_urls") as batch:
            batch.add_column(
                sa.Column("content_signature", sa.String(64), nullable=True)
            )

    status = build_schema_status(engine)

    assert status["status"] == "not_ready"
    assert status["extra_columns"] == {"get_urls": ["content_signature"]}
    assert any("Unexpected columns" in reason for reason in status["reasons"])


def test_schema_status_rejects_extra_unique_constraint() -> None:
    engine = sa.create_engine("sqlite:///:memory:", future=True)
    reset_schema(engine)
    with engine.begin() as connection:
        operations = Operations(MigrationContext.configure(connection))
        with operations.batch_alter_table("artifacts") as batch:
            batch.create_unique_constraint(
                "uq_artifacts_content_hash_only",
                ["content_hash"],
            )

    status = build_schema_status(engine)

    assert status["status"] == "not_ready"
    assert status["extra_unique_constraints"] == {
        "artifacts": [
            "uq_artifacts_content_hash_only UNIQUE (content_hash)"
        ]
    }
    assert any(
        "Unexpected unique constraints" in reason
        for reason in status["reasons"]
    )


def test_schema_status_rejects_extra_unnamed_unique_constraint(monkeypatch) -> None:
    expected = sa.MetaData()
    sa.Table(
        "example",
        expected,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("value", sa.String),
    )
    actual = sa.MetaData()
    sa.Table(
        "example",
        actual,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("value", sa.String),
        sa.UniqueConstraint("value"),
    )
    engine = sa.create_engine("sqlite:///:memory:", future=True)
    actual.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            sa.text(
                "CREATE TABLE alembic_version "
                "(version_num VARCHAR(255) PRIMARY KEY)"
            )
        )
        connection.execute(
            sa.text(
                "INSERT INTO alembic_version (version_num) VALUES (:revision)"
            ),
            {"revision": FINAL_SCHEMA_REVISION},
        )
    monkeypatch.setattr(Base, "metadata", expected)

    status = build_schema_status(engine)

    assert status["status"] == "not_ready"
    assert status["extra_unique_constraints"] == {
        "example": ["<unnamed> UNIQUE (value)"]
    }
    assert any(
        "Unexpected unique constraints" in reason
        for reason in status["reasons"]
    )


def test_schema_status_rejects_extra_foreign_key(monkeypatch) -> None:
    expected = sa.MetaData()
    sa.Table("parent", expected, sa.Column("id", sa.Integer, primary_key=True))
    sa.Table(
        "child",
        expected,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("parent_id", sa.Integer),
    )
    actual = sa.MetaData()
    sa.Table("parent", actual, sa.Column("id", sa.Integer, primary_key=True))
    sa.Table(
        "child",
        actual,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("parent_id", sa.ForeignKey("parent.id")),
    )
    engine = sa.create_engine("sqlite:///:memory:", future=True)
    actual.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            sa.text(
                "CREATE TABLE alembic_version "
                "(version_num VARCHAR(255) PRIMARY KEY)"
            )
        )
        connection.execute(
            sa.text(
                "INSERT INTO alembic_version (version_num) VALUES (:revision)"
            ),
            {"revision": FINAL_SCHEMA_REVISION},
        )
    monkeypatch.setattr(Base, "metadata", expected)

    status = build_schema_status(engine)

    assert status["status"] == "not_ready"
    assert status["missing_foreign_keys"] == {}
    assert status["extra_foreign_keys"] == {
        "child": [
            "FOREIGN KEY (parent_id) REFERENCES parent (id) "
            "ON DELETE NO ACTION ON UPDATE NO ACTION"
        ]
    }
    assert any("Unexpected foreign keys" in reason for reason in status["reasons"])


@pytest.mark.parametrize(
    ("actual_target", "ondelete"),
    [
        (None, None),
        ("wrong_parent", None),
        ("parent", "CASCADE"),
    ],
)
def test_schema_status_rejects_missing_or_mismatched_foreign_key(
    monkeypatch,
    actual_target,
    ondelete,
) -> None:
    expected = sa.MetaData()
    sa.Table("parent", expected, sa.Column("id", sa.Integer, primary_key=True))
    sa.Table(
        "wrong_parent",
        expected,
        sa.Column("id", sa.Integer, primary_key=True),
    )
    sa.Table(
        "child",
        expected,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("parent_id", sa.ForeignKey("parent.id")),
    )

    actual = sa.MetaData()
    sa.Table("parent", actual, sa.Column("id", sa.Integer, primary_key=True))
    sa.Table(
        "wrong_parent",
        actual,
        sa.Column("id", sa.Integer, primary_key=True),
    )
    parent_id = sa.Column("parent_id", sa.Integer)
    if actual_target:
        parent_id.append_foreign_key(
            sa.ForeignKey(f"{actual_target}.id", ondelete=ondelete)
        )
    sa.Table(
        "child",
        actual,
        sa.Column("id", sa.Integer, primary_key=True),
        parent_id,
    )
    engine = sa.create_engine("sqlite:///:memory:", future=True)
    actual.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            sa.text(
                "CREATE TABLE alembic_version "
                "(version_num VARCHAR(255) PRIMARY KEY)"
            )
        )
        connection.execute(
            sa.text(
                "INSERT INTO alembic_version (version_num) VALUES (:revision)"
            ),
            {"revision": FINAL_SCHEMA_REVISION},
        )
    monkeypatch.setattr(Base, "metadata", expected)

    status = build_schema_status(engine)

    assert status["status"] == "not_ready"
    assert status["missing_foreign_keys"] == {
        "child": [
            "FOREIGN KEY (parent_id) REFERENCES parent (id) "
            "ON DELETE NO ACTION ON UPDATE NO ACTION"
        ]
    }
    assert any(
        "Missing or mismatched foreign keys" in reason
        for reason in status["reasons"]
    )


def test_schema_status_rejects_mismatched_named_check_constraint() -> None:
    engine = sa.create_engine("sqlite:///:memory:", future=True)
    reset_schema(engine)
    with engine.begin() as connection:
        operations = Operations(MigrationContext.configure(connection))
        with operations.batch_alter_table("get_urls") as batch:
            batch.drop_constraint("ck_get_urls_score_range", type_="check")
            batch.create_check_constraint(
                "ck_get_urls_score_range",
                "score BETWEEN 0 AND 99",
            )

    status = build_schema_status(engine)

    assert status["status"] == "not_ready"
    assert status["structure_ready"] is False
    assert status["missing_check_constraints"] == {
        "get_urls": ["ck_get_urls_score_range (score between 0 and 100)"]
    }
    assert status["extra_check_constraints"] == {
        "get_urls": ["ck_get_urls_score_range (score between 0 and 99)"]
    }
    assert any(
        "Missing or mismatched check constraints" in reason
        for reason in status["reasons"]
    )


def test_postgresql_partial_index_reflection_normalizes_outer_parentheses() -> None:
    class Inspector:
        @staticmethod
        def get_indexes(table_name):
            assert table_name == "site_ai_record_views"
            return [
                {
                    "name": "uq_site_ai_record_stage_key",
                    "column_names": [
                        "site_package_id",
                        "stage",
                        "staging_run_id",
                        "record_type",
                        "record_key",
                    ],
                    "unique": True,
                    "dialect_options": {
                        "postgresql_where": sa.text("(is_deleted IS false)")
                    },
                }
            ]

    table = Base.metadata.tables["site_ai_record_views"]
    expected = schema_status._metadata_index_signatures(
        table.indexes,
        dialect="postgresql",
    )
    actual = schema_status._actual_index_signatures(
        Inspector(),
        table.name,
        dialect="postgresql",
    )

    assert next(
        signature
        for signature in expected
        if signature[0] == "uq_site_ai_record_stage_key"
    ) in actual


def test_postgresql_constraint_shadow_is_not_an_independent_index() -> None:
    class Inspector:
        @staticmethod
        def get_indexes(table_name):
            assert table_name == "example"
            return [
                {
                    "name": "uq_example_value",
                    "column_names": ["value"],
                    "unique": True,
                    "duplicates_constraint": "uq_example_value",
                    "dialect_options": {},
                },
                {
                    "name": "ix_example_value",
                    "column_names": ["value"],
                    "unique": False,
                    "dialect_options": {},
                },
            ]

    assert schema_status._actual_index_signatures(
        Inspector(),
        "example",
        dialect="postgresql",
    ) == {("ix_example_value", ("value",), False, "")}


def test_schema_metadata_fingerprint_includes_constraint_semantics(monkeypatch) -> None:
    metadata = sa.MetaData()
    table = sa.Table(
        "example",
        metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("url", sa.String),
    )
    monkeypatch.setattr(Base, "metadata", metadata)

    without_index = schema_status._metadata_fingerprint()
    index = sa.Index("ix_example_url", table.c.url)
    with_index = schema_status._metadata_fingerprint()
    index.unique = True
    with_unique_index = schema_status._metadata_fingerprint()
    index.dialect_options["sqlite"]["where"] = sa.text("url IS NOT NULL")
    with_partial_index = schema_status._metadata_fingerprint()
    sa.CheckConstraint("url <> ''", name="ck_example_url", table=table)
    with_check = schema_status._metadata_fingerprint()
    sa.UniqueConstraint(table.c.url, name="uq_example_url")
    with_unique_constraint = schema_status._metadata_fingerprint()
    sa.Table(
        "parent",
        metadata,
        sa.Column("url", sa.String, primary_key=True),
    )
    table.append_constraint(
        sa.ForeignKeyConstraint([table.c.url], ["parent.url"])
    )
    with_foreign_key = schema_status._metadata_fingerprint()

    assert without_index != with_index
    assert with_index != with_unique_index
    assert with_unique_index != with_partial_index
    assert with_partial_index != with_check
    assert with_check != with_unique_constraint
    assert with_unique_constraint != with_foreign_key
