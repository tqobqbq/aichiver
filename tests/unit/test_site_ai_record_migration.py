from __future__ import annotations

import importlib
import logging
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_mock_engine

from webarchiver.db.schema_status import FINAL_SCHEMA_REVISION, build_schema_status
from webarchiver.db.session import ensure_sqlite_physical_transaction
from webarchiver.settings import get_settings


def _migration():
    return importlib.import_module(
        "migrations.versions.0101_site_ai_record_type_identity"
    )


def _sqlite_operations(connection) -> Operations:
    return Operations(MigrationContext.configure(connection))


def _create_old_table(
    connection,
    *,
    with_constraint: bool = True,
    score_checks: tuple[str, ...] = (),
) -> None:
    metadata = sa.MetaData()
    constraints = (
        (
            sa.UniqueConstraint(
                "site_package_id",
                "stage",
                "staging_run_id",
                "record_key",
                "is_deleted",
                name="uq_site_ai_record_stage_key",
            ),
        )
        if with_constraint
        else ()
    )
    sa.Table(
        "site_ai_record_views",
        metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("site_package_id", sa.Integer, nullable=False),
        sa.Column("stage", sa.String(16), nullable=False),
        sa.Column("staging_run_id", sa.String(120), nullable=False),
        sa.Column("record_type", sa.String(120), nullable=False),
        sa.Column("record_key", sa.Text, nullable=False),
        sa.Column("is_deleted", sa.Boolean, nullable=False),
        *constraints,
    )
    sa.Table(
        "get_urls",
        metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("score", sa.Integer, nullable=False),
        sa.Column("topic_score", sa.Integer, nullable=False),
        sa.Column("uncertainty", sa.Integer, nullable=False),
        *(
            sa.CheckConstraint(
                f"{column} BETWEEN 0 AND 100",
                name=f"ck_get_urls_{column}_range",
            )
            for column in score_checks
        ),
    )
    metadata.create_all(connection)


def test_site_ai_record_identity_upgrade_replaces_legacy_identity_and_records(
    monkeypatch,
) -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        with engine.begin() as connection:
            _create_old_table(connection)
            connection.execute(
                sa.text(
                    "INSERT INTO get_urls "
                    "(id, score, topic_score, uncertainty) "
                    "VALUES (1, 100, 0, 73)"
                )
            )
            connection.execute(
                sa.text(
                    "INSERT INTO site_ai_record_views "
                    "(id, site_package_id, stage, staging_run_id, record_type, "
                    "record_key, is_deleted) "
                    "VALUES (1, 7, 'staging', 'run-1', 'novel', 'tag | 1', 0)"
                )
            )
            migration = _migration()
            monkeypatch.setattr(migration, "op", _sqlite_operations(connection))

            migration.upgrade()

            indexes = sa.inspect(connection).get_indexes(
                "site_ai_record_views"
            )
            identity = [
                index
                for index in indexes
                if index["name"] == "uq_site_ai_record_stage_key"
            ]
            assert len(identity) == 1
            assert identity[0]["unique"] == 1
            assert identity[0]["column_names"] == [
                "site_package_id",
                "stage",
                "staging_run_id",
                "record_type",
                "record_key",
            ]
            # Record views are derived, and legacy record_key values use an
            # ambiguous encoding.  They must not survive this revision.
            assert connection.execute(
                sa.text("SELECT COUNT(*) FROM site_ai_record_views")
            ).scalar_one() == 0
            assert connection.execute(
                sa.text(
                    "SELECT score, topic_score, uncertainty "
                    "FROM get_urls WHERE id = 1"
                )
            ).one() == (100, 0, 73)
            connection.execute(
                sa.text(
                    "INSERT INTO site_ai_record_views "
                    "(id, site_package_id, stage, staging_run_id, record_type, "
                    "record_key, is_deleted) VALUES "
                    "(2, 7, 'staging', 'run-1', 'novel', 'tag | 1', 0), "
                    "(6, 7, 'staging', 'run-1', 'manga', 'tag | 1', 0)"
                )
            )
            with pytest.raises(sa.exc.IntegrityError):
                connection.execute(
                    sa.text(
                        "INSERT INTO site_ai_record_views "
                        "(id, site_package_id, stage, staging_run_id, record_type, "
                        "record_key, is_deleted) "
                        "VALUES (3, 7, 'staging', 'run-1', 'novel', 'tag | 1', 0)"
                    )
                )
            connection.execute(
                sa.text(
                    "INSERT INTO site_ai_record_views "
                    "(id, site_package_id, stage, staging_run_id, record_type, "
                    "record_key, is_deleted) VALUES "
                    "(4, 7, 'staging', 'run-1', 'novel', 'tag | 1', 1), "
                    "(5, 7, 'staging', 'run-1', 'novel', 'tag | 1', 1)"
                )
            )
    finally:
        engine.dispose()


def test_sqlite_upgrade_failure_rolls_back_ddl_and_can_retry(
    tmp_path,
    monkeypatch,
) -> None:
    engine = sa.create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'migration.sqlite'}",
        future=True,
    )
    migration = _migration()
    try:
        with engine.begin() as setup:
            _create_old_table(setup)
            setup.execute(
                sa.text(
                    "INSERT INTO get_urls "
                    "(id, score, topic_score, uncertainty) VALUES (1, 25, 50, 75)"
                )
            )
            setup.execute(
                sa.text(
                    "INSERT INTO site_ai_record_views "
                    "(id, site_package_id, stage, staging_run_id, record_type, "
                    "record_key, is_deleted) "
                    "VALUES (1, 7, 'staging', 'run-1', 'novel', 'legacy', 0)"
                )
            )

        with engine.connect() as connection:
            transaction = connection.begin()
            ensure_sqlite_physical_transaction(connection)
            operations = _sqlite_operations(connection)
            monkeypatch.setattr(migration, "op", operations)
            monkeypatch.setattr(
                operations,
                "create_index",
                lambda *_args, **_kwargs: (_ for _ in ()).throw(
                    RuntimeError("forced final index failure")
                ),
            )
            with pytest.raises(RuntimeError, match="forced final index failure"):
                migration.upgrade()
            transaction.rollback()

        with engine.connect() as check:
            inspector = sa.inspect(check)
            assert not any(
                table.startswith("_alembic_tmp_")
                for table in inspector.get_table_names()
            )
            assert inspector.get_check_constraints("get_urls") == []
            [identity] = inspector.get_unique_constraints("site_ai_record_views")
            assert identity["column_names"] == list(migration._OLD_IDENTITY)
            assert check.execute(
                sa.text("SELECT COUNT(*) FROM site_ai_record_views")
            ).scalar_one() == 1

        with engine.connect() as retry:
            transaction = retry.begin()
            ensure_sqlite_physical_transaction(retry)
            monkeypatch.setattr(migration, "op", _sqlite_operations(retry))
            migration.upgrade()
            transaction.commit()

        with engine.connect() as check:
            assert migration._TARGET_PREDICATE["sqlite"] == "is_deleted is 0"
            assert {
                item["name"]
                for item in sa.inspect(check).get_check_constraints("get_urls")
            } == {name for name, _column in migration._URL_SCORE_CHECKS}
    finally:
        engine.dispose()


def test_site_ai_record_identity_upgrade_refuses_unknown_schema_before_delete(
    monkeypatch,
) -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        with engine.begin() as connection:
            _create_old_table(connection, with_constraint=False)
            connection.execute(
                sa.text(
                    "INSERT INTO site_ai_record_views "
                    "(id, site_package_id, stage, staging_run_id, record_type, "
                    "record_key, is_deleted) VALUES "
                    "(1, 7, 'staging', 'run-1', 'novel', 'tag | 1', 0), "
                    "(2, 7, 'staging', 'run-1', 'novel', 'tag | 1', 0)"
                )
            )
            migration = _migration()
            monkeypatch.setattr(migration, "op", _sqlite_operations(connection))

            with pytest.raises(RuntimeError, match="exact legacy unique constraint"):
                migration.upgrade()

            assert sa.inspect(connection).get_unique_constraints(
                "site_ai_record_views"
            ) == []
            assert sa.inspect(connection).get_indexes("site_ai_record_views") == []
            assert connection.execute(
                sa.text("SELECT COUNT(*) FROM site_ai_record_views")
            ).scalar_one() == 2
    finally:
        engine.dispose()


def test_site_ai_record_identity_upgrade_is_noop_for_exact_current_schema(
    monkeypatch,
) -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        with engine.begin() as connection:
            _create_old_table(connection)
            migration = _migration()
            monkeypatch.setattr(migration, "op", _sqlite_operations(connection))
            migration.upgrade()
            connection.execute(
                sa.text(
                    "INSERT INTO site_ai_record_views "
                    "(id, site_package_id, stage, staging_run_id, record_type, "
                    "record_key, is_deleted) "
                    "VALUES (1, 7, 'staging', 'run-1', 'novel', "
                    "'[\"tag\",1]', 0)"
                )
            )

            migration.upgrade()

            assert connection.execute(
                sa.text("SELECT COUNT(*) FROM site_ai_record_views")
            ).scalar_one() == 1
            identity = [
                index
                for index in sa.inspect(connection).get_indexes(
                    "site_ai_record_views"
                )
                if index["name"] == "uq_site_ai_record_stage_key"
            ]
            assert len(identity) == 1
            assert str(identity[0]["dialect_options"]["sqlite_where"]) == (
                "is_deleted IS 0"
            )
    finally:
        engine.dispose()


def test_site_ai_record_identity_downgrade_clears_derived_rows_and_checks(
    monkeypatch,
) -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        with engine.begin() as connection:
            _create_old_table(connection)
            migration = _migration()
            monkeypatch.setattr(migration, "op", _sqlite_operations(connection))
            migration.upgrade()
            connection.execute(
                sa.text(
                    "INSERT INTO site_ai_record_views "
                    "(id, site_package_id, stage, staging_run_id, record_type, "
                    "record_key, is_deleted) VALUES "
                    "(1, 7, 'staging', 'run-1', 'novel', 'tag | 1', 0), "
                    "(2, 7, 'staging', 'run-1', 'manga', 'tag | 1', 0)"
                )
            )

            migration.downgrade()

            inspector = sa.inspect(connection)
            identity = next(
                constraint
                for constraint in inspector.get_unique_constraints(
                    "site_ai_record_views"
                )
                if constraint["name"] == "uq_site_ai_record_stage_key"
            )
            assert identity["column_names"] == [
                "site_package_id",
                "stage",
                "staging_run_id",
                "record_key",
                "is_deleted",
            ]
            assert inspector.get_check_constraints("get_urls") == []
            assert connection.execute(
                sa.text("SELECT COUNT(*) FROM site_ai_record_views")
            ).scalar_one() == 0
    finally:
        engine.dispose()


def test_site_ai_record_identity_upgrade_rejects_invalid_url_scores_before_mutation(
    monkeypatch,
) -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        with engine.begin() as connection:
            _create_old_table(connection)
            connection.execute(
                sa.text(
                    "INSERT INTO get_urls (id, score, topic_score, uncertainty) "
                    "VALUES (1, 101, 0, 100)"
                )
            )
            connection.execute(
                sa.text(
                    "INSERT INTO site_ai_record_views "
                    "(id, site_package_id, stage, staging_run_id, record_type, "
                    "record_key, is_deleted) "
                    "VALUES (1, 7, 'staging', 'run-1', 'novel', 'legacy | key', 0)"
                )
            )
            migration = _migration()
            monkeypatch.setattr(migration, "op", _sqlite_operations(connection))

            with pytest.raises(RuntimeError, match="out-of-range data"):
                migration.upgrade()

            assert connection.execute(
                sa.text("SELECT COUNT(*) FROM site_ai_record_views")
            ).scalar_one() == 1
            assert sa.inspect(connection).get_check_constraints("get_urls") == []
    finally:
        engine.dispose()


def test_site_ai_record_identity_upgrade_rejects_partial_url_checks(
    monkeypatch,
) -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        with engine.begin() as connection:
            _create_old_table(connection, score_checks=("score",))
            migration = _migration()
            monkeypatch.setattr(migration, "op", _sqlite_operations(connection))

            with pytest.raises(RuntimeError, match="all three exact range checks"):
                migration.upgrade()

            assert [
                constraint["name"]
                for constraint in sa.inspect(connection).get_check_constraints(
                    "get_urls"
                )
            ] == ["ck_get_urls_score_range"]
    finally:
        engine.dispose()


def test_site_ai_record_identity_upgrade_compiles_postgresql_path(monkeypatch) -> None:
    emitted: list[str] = []

    def collect(sql, *multiparams, **params) -> None:
        _ = multiparams, params
        emitted.append(str(sql.compile(dialect=engine.dialect)))

    engine = create_mock_engine("postgresql+psycopg://", collect)
    connection = engine.connect()
    migration = _migration()
    monkeypatch.setattr(
        migration,
        "op",
        Operations(MigrationContext.configure(connection)),
    )
    monkeypatch.setattr(migration, "_identity_state", lambda: "old_constraint")
    monkeypatch.setattr(migration, "_url_score_constraint_state", lambda: "missing")
    monkeypatch.setattr(migration, "_assert_url_scores_valid", lambda: None)
    monkeypatch.setattr(migration, "_assert_target_state", lambda: None)

    migration.upgrade()

    sql = "\n".join(emitted)
    assert "DELETE FROM site_ai_record_views" in sql
    assert "ADD CONSTRAINT ck_get_urls_score_range CHECK (score BETWEEN 0 AND 100)" in sql
    assert "ADD CONSTRAINT ck_get_urls_topic_score_range" in sql
    assert "ADD CONSTRAINT ck_get_urls_uncertainty_range" in sql
    assert "DROP CONSTRAINT uq_site_ai_record_stage_key" in sql
    assert "CREATE UNIQUE INDEX uq_site_ai_record_stage_key" in sql
    assert "WHERE is_deleted IS false" in sql


@pytest.mark.parametrize(
    ("constraints", "indexes", "expected"),
    [
        (
            [
                {
                    "name": "uq_site_ai_record_stage_key",
                    "column_names": [
                        "site_package_id",
                        "stage",
                        "staging_run_id",
                        "record_key",
                        "is_deleted",
                    ],
                }
            ],
            [
                {
                    "name": "uq_site_ai_record_stage_key",
                    "column_names": [
                        "site_package_id",
                        "stage",
                        "staging_run_id",
                        "record_key",
                        "is_deleted",
                    ],
                    "unique": True,
                    "duplicates_constraint": "uq_site_ai_record_stage_key",
                    "dialect_options": {"postgresql_include": []},
                }
            ],
            "old_constraint",
        ),
        (
            [],
            [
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
            ],
            "active_index",
        ),
    ],
)
def test_site_ai_record_identity_inspects_postgresql_reflection(
    monkeypatch,
    constraints,
    indexes,
    expected,
) -> None:
    class Bind:
        dialect = type("Dialect", (), {"name": "postgresql"})()

    class Op:
        @staticmethod
        def get_bind():
            return Bind()

    class Inspector:
        @staticmethod
        def has_table(table_name):
            return table_name == "site_ai_record_views"

        @staticmethod
        def get_unique_constraints(table_name):
            assert table_name == "site_ai_record_views"
            return constraints

        @staticmethod
        def get_indexes(table_name):
            assert table_name == "site_ai_record_views"
            return indexes

    migration = _migration()
    monkeypatch.setattr(migration, "op", Op())
    monkeypatch.setattr(migration.sa, "inspect", lambda bind: Inspector())

    assert migration._identity_state() == expected


def test_empty_database_upgrades_from_dynamic_0099_baseline_to_ready_head(
    tmp_path,
    monkeypatch,
) -> None:
    database_path = tmp_path / "fresh.sqlite"
    database_url = f"sqlite+pysqlite:///{database_path}"
    root = Path(__file__).resolve().parents[2]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("path_separator", "os")
    application_logger = logging.getLogger(
        "webarchiver.tests.migration_logger_preservation"
    )
    monkeypatch.setattr(application_logger, "disabled", False)
    monkeypatch.setenv("WEBARCHIVER_DATABASE_URL", database_url)
    get_settings.cache_clear()
    try:
        command.upgrade(config, "0099_final_schema")
        assert application_logger.disabled is False
        engine = sa.create_engine(database_url, future=True)
        try:
            identity = next(
                index
                for index in sa.inspect(engine).get_indexes(
                    "site_ai_record_views"
                )
                if index["name"] == "uq_site_ai_record_stage_key"
            )
            assert identity["column_names"] == [
                "site_package_id",
                "stage",
                "staging_run_id",
                "record_type",
                "record_key",
            ]
            assert {
                constraint["name"]
                for constraint in sa.inspect(engine).get_check_constraints(
                    "get_urls"
                )
            } == {
                "ck_get_urls_score_range",
                "ck_get_urls_topic_score_range",
                "ck_get_urls_uncertainty_range",
            }
            with engine.begin() as connection:
                connection.execute(
                    sa.text(
                        "INSERT INTO site_ai_record_views "
                        "(id, apex_domain_id, site_package_id, script_id, "
                        "source_url, record_key, record_type, stage, "
                        "staging_run_id, record_json, artifact_refs_json, "
                        "is_deleted, deleted_at) VALUES "
                        "(1, 7, 8, NULL, 'https://example.test/1', "
                        "'[\"tag\",1]', 'novel', 'staging', 'run-1', "
                        "'{\"title\":\"canonical\"}', NULL, 0, NULL)"
                    )
                )
        finally:
            engine.dispose()

        command.upgrade(config, "head")
        assert application_logger.disabled is False
    finally:
        get_settings.cache_clear()

    engine = sa.create_engine(database_url, future=True)
    try:
        status = build_schema_status(engine)
        get_url_columns = {
            column["name"]
            for column in sa.inspect(engine).get_columns("get_urls")
        }
        with engine.connect() as connection:
            record_count = connection.execute(
                sa.text("SELECT COUNT(*) FROM site_ai_record_views")
            ).scalar_one()
    finally:
        engine.dispose()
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
    assert "content_signature" not in get_url_columns
    assert record_count == 1
