from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import Engine

from webarchiver.db.model_base import ProjectSecond
from webarchiver.db.schema_status import PROJECT_SECOND_FUNCTION_SQL
from webarchiver.time import (
    PROJECT_EPOCH_UTC,
    PROJECT_SECOND_HORIZON_UTC,
    PROJECT_SECOND_MAX,
    encode_project_second,
)


_ENCODE_SQL = sa.text(
    "SELECT public.webarchiver_project_second(CAST(:value AS timestamptz))"
)


def test_postgresql_project_second_matches_python_golden_vectors(
    postgres_engine: Engine,
) -> None:
    vectors = (
        PROJECT_EPOCH_UTC,
        PROJECT_EPOCH_UTC + timedelta(microseconds=999_999),
        PROJECT_EPOCH_UTC + timedelta(seconds=1),
        datetime(2026, 8, 1, 8, tzinfo=timezone(timedelta(hours=8))),
        datetime(2030, 1, 1, tzinfo=UTC),
        PROJECT_SECOND_HORIZON_UTC,
        PROJECT_SECOND_HORIZON_UTC + timedelta(microseconds=999_999),
    )

    with postgres_engine.begin() as connection:
        connection.execute(sa.text(PROJECT_SECOND_FUNCTION_SQL))
        version = connection.scalar(
            sa.text("SELECT current_setting('server_version_num')::integer")
        )
        assert isinstance(version, int) and version >= 180_000
        for value in vectors:
            assert connection.scalar(_ENCODE_SQL, {"value": value}) == (
                encode_project_second(value)
            )
        assert connection.scalar(_ENCODE_SQL, {"value": None}) is None


@pytest.mark.parametrize(
    "value",
    [
        PROJECT_EPOCH_UTC - timedelta(microseconds=1),
        PROJECT_SECOND_HORIZON_UTC + timedelta(seconds=1),
    ],
)
def test_postgresql_project_second_rejects_out_of_range_instants(
    postgres_engine: Engine,
    value: datetime,
) -> None:
    with postgres_engine.begin() as connection:
        connection.execute(sa.text(PROJECT_SECOND_FUNCTION_SQL))

    with postgres_engine.connect() as connection:
        with pytest.raises(sa.exc.DBAPIError) as caught:
            connection.scalar(_ENCODE_SQL, {"value": value})

    assert getattr(caught.value.orig, "sqlstate", None) == "22003"


def test_postgresql_project_second_deadline_round_trip_and_comparisons(
    postgres_database_engine: Engine,
) -> None:
    instant = PROJECT_EPOCH_UTC + timedelta(microseconds=1)
    metadata = sa.MetaData()
    probe = sa.Table(
        "project_second_deadline_probe",
        metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("observed_at", ProjectSecond(), nullable=True),
        sa.Column("not_before", ProjectSecond(deadline=True), nullable=True),
    )
    probe.create(postgres_database_engine)

    with postgres_database_engine.begin() as connection:
        connection.execute(
            probe.insert(),
            (
                {"id": 1, "observed_at": instant, "not_before": instant},
                {"id": 2, "observed_at": None, "not_before": None},
            ),
        )
        raw = connection.execute(
            sa.text(
                "SELECT observed_at, not_before "
                "FROM project_second_deadline_probe WHERE id = 1"
            )
        ).one()
        decoded = connection.execute(
            sa.select(probe.c.observed_at, probe.c.not_before).where(probe.c.id == 1)
        ).one()
        nulls = connection.execute(
            sa.select(probe.c.observed_at, probe.c.not_before).where(probe.c.id == 2)
        ).one()
        expired = connection.scalar(
            sa.select(sa.func.count()).where(probe.c.not_before <= instant)
        )
        still_pending = connection.scalar(
            sa.select(sa.func.count()).where(probe.c.not_before > instant)
        )

    assert tuple(raw) == (0, 1)
    assert tuple(decoded) == (
        PROJECT_EPOCH_UTC,
        PROJECT_EPOCH_UTC + timedelta(seconds=1),
    )
    assert tuple(nulls) == (None, None)
    assert expired == 0
    assert still_pending == 1


def test_project_second_function_installation_is_repeatable(
    postgres_engine: Engine,
) -> None:
    oid_sql = sa.text(
        "SELECT 'public.webarchiver_project_second(timestamp with time zone)'"
        "::regprocedure::oid"
    )

    with postgres_engine.begin() as connection:
        connection.execute(sa.text(PROJECT_SECOND_FUNCTION_SQL))
        first_oid = connection.scalar(oid_sql)
        assert connection.scalar(_ENCODE_SQL, {"value": PROJECT_EPOCH_UTC}) == 0

    with postgres_engine.begin() as connection:
        connection.execute(sa.text(PROJECT_SECOND_FUNCTION_SQL))
        second_oid = connection.scalar(oid_sql)
        assert connection.scalar(
            _ENCODE_SQL,
            {"value": PROJECT_SECOND_HORIZON_UTC},
        ) == PROJECT_SECOND_MAX

    assert isinstance(first_oid, int)
    assert second_oid == first_oid
