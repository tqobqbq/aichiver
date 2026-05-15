from sqlalchemy import create_engine, inspect

from webarchiver.db.alembic_version import ensure_alembic_version_table_width


def test_ensure_alembic_version_table_width_creates_wide_version_column() -> None:
    engine = create_engine("sqlite:///:memory:")

    with engine.begin() as connection:
        ensure_alembic_version_table_width(connection)
        columns = inspect(connection).get_columns("alembic_version")

    version_column = next(column for column in columns if column["name"] == "version_num")
    assert version_column["type"].length == 255
