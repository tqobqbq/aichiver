from __future__ import annotations

import importlib

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from webarchiver.db.models import Base


def _migration():
    return importlib.import_module(
        "migrations.versions.0102_drop_get_url_content_signature"
    )


def _operations(connection) -> Operations:
    return Operations(MigrationContext.configure(connection))


def _create_get_urls(connection, *, content_signature: bool = True) -> None:
    columns = [sa.Column("id", sa.Integer, primary_key=True)]
    if content_signature:
        columns.append(sa.Column("content_signature", sa.String(64), nullable=True))
    sa.Table("get_urls", sa.MetaData(), *columns).create(connection)


def test_upgrade_drops_content_signature_and_downgrade_restores_it(monkeypatch) -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        with engine.begin() as connection:
            _create_get_urls(connection)
            connection.execute(
                sa.text(
                    "INSERT INTO get_urls (id, content_signature) "
                    "VALUES (1, 'legacy-page-signature')"
                )
            )
            migration = _migration()
            monkeypatch.setattr(migration, "op", _operations(connection))

            migration.upgrade()

            assert [
                column["name"]
                for column in sa.inspect(connection).get_columns("get_urls")
            ] == ["id"]
            assert connection.execute(
                sa.text("SELECT id FROM get_urls")
            ).scalar_one() == 1

            migration.downgrade()

            restored = {
                column["name"]: column
                for column in sa.inspect(connection).get_columns("get_urls")
            }
            assert set(restored) == {"id", "content_signature"}
            assert restored["content_signature"]["nullable"] is True
            assert restored["content_signature"]["type"].length == 64
            assert connection.execute(
                sa.text("SELECT content_signature FROM get_urls WHERE id = 1")
            ).scalar_one() is None
    finally:
        engine.dispose()


def test_upgrade_accepts_dynamic_baseline_that_already_omits_column(monkeypatch) -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        with engine.begin() as connection:
            _create_get_urls(connection, content_signature=False)
            migration = _migration()
            monkeypatch.setattr(migration, "op", _operations(connection))

            migration.upgrade()

            assert migration._column_state() == "absent"
    finally:
        engine.dispose()


def test_upgrade_preserves_the_full_get_url_schema(monkeypatch) -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        Base.metadata.create_all(engine)
        with engine.begin() as connection:
            operations = _operations(connection)
            with operations.batch_alter_table("get_urls") as batch:
                batch.add_column(
                    sa.Column("content_signature", sa.String(64), nullable=True)
                )
            migration = _migration()
            monkeypatch.setattr(migration, "op", operations)

            migration.upgrade()

            inspector = sa.inspect(connection)
            assert "content_signature" not in {
                column["name"] for column in inspector.get_columns("get_urls")
            }
            assert {
                constraint["name"]
                for constraint in inspector.get_check_constraints("get_urls")
            } == {
                "ck_get_urls_score_range",
                "ck_get_urls_topic_score_range",
                "ck_get_urls_uncertainty_range",
            }
            assert "ix_get_urls_sweep" in {
                index["name"] for index in inspector.get_indexes("get_urls")
            }
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("column_type", "nullable"),
    [
        (sa.String(32), True),
        (sa.String(64), False),
        (sa.Integer(), True),
    ],
)
def test_upgrade_refuses_an_unknown_content_signature_shape(
    monkeypatch,
    column_type,
    nullable,
) -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:", future=True)
    try:
        with engine.begin() as connection:
            sa.Table(
                "get_urls",
                sa.MetaData(),
                sa.Column("id", sa.Integer, primary_key=True),
                sa.Column("content_signature", column_type, nullable=nullable),
            ).create(connection)
            migration = _migration()
            monkeypatch.setattr(migration, "op", _operations(connection))

            with pytest.raises(RuntimeError, match="expected nullable VARCHAR\\(64\\)"):
                migration.upgrade()
    finally:
        engine.dispose()
