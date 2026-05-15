from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.engine import Connection

ALEMBIC_VERSION_TABLE = "alembic_version"
ALEMBIC_VERSION_COLUMN_LENGTH = 255


def ensure_alembic_version_table_width(connection: Connection) -> None:
    inspector = sa.inspect(connection)
    if not inspector.has_table(ALEMBIC_VERSION_TABLE):
        metadata = sa.MetaData()
        sa.Table(
            ALEMBIC_VERSION_TABLE,
            metadata,
            sa.Column(
                "version_num",
                sa.String(ALEMBIC_VERSION_COLUMN_LENGTH),
                primary_key=True,
                nullable=False,
            ),
        )
        metadata.create_all(connection)
        return

    if connection.dialect.name == "postgresql":
        connection.execute(
            sa.text(
                f"ALTER TABLE {ALEMBIC_VERSION_TABLE} "
                f"ALTER COLUMN version_num TYPE VARCHAR({ALEMBIC_VERSION_COLUMN_LENGTH})"
            )
        )
