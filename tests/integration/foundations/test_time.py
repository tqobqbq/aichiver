from __future__ import annotations

from datetime import timedelta

import sqlalchemy as sa

from aichiver.db.models.base import ProjectSecond
from aichiver.time import PROJECT_EPOCH_UTC


def test_project_second_deadline_sql_assignment_and_comparison_boundaries(
    postgres_engine: sa.Engine,
) -> None:
    instant = PROJECT_EPOCH_UTC + timedelta(microseconds=1)
    metadata = sa.MetaData()
    deadlines = sa.Table(
        "deadlines",
        metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("expires_at", ProjectSecond(deadline=True), nullable=False),
    )
    metadata.create_all(postgres_engine)

    with postgres_engine.begin() as connection:
        connection.execute(deadlines.insert().values(id=1, expires_at=instant))
        stored = connection.scalar(
            sa.select(sa.cast(deadlines.c.expires_at, sa.Integer))
        )
        expired = connection.scalar(
            sa.select(sa.func.count()).where(deadlines.c.expires_at <= instant)
        )
        still_pending = connection.scalar(
            sa.select(sa.func.count()).where(deadlines.c.expires_at > instant)
        )

    assert stored == 1
    assert expired == 0
    assert still_pending == 1
