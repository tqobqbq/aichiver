from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
import sqlalchemy as sa

from webarchiver.api.keyset import cursor_datetime, datetime_cursor_value
from webarchiver.db.model_base import ProjectSecond
from webarchiver.time import (
    PROJECT_EPOCH_UTC,
    PROJECT_SECOND_HORIZON_UTC,
    PROJECT_SECOND_MAX,
    datetime_from_unix_microseconds,
    decode_project_second,
    encode_deadline_project_second,
    encode_project_second,
    unix_microseconds,
    unix_seconds,
    validate_project_second,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (datetime(1969, 12, 31, 23, 59, 59, 1, tzinfo=UTC), -1),
        (datetime(1969, 12, 31, 23, 59, 59, 999_999, tzinfo=UTC), -1),
        (datetime(1970, 1, 1, tzinfo=UTC), 0),
        (datetime(1970, 1, 1, 0, 0, 0, 999_999, tzinfo=UTC), 0),
        (datetime(1970, 1, 1, 0, 0, 1, tzinfo=UTC), 1),
    ],
)
def test_unix_seconds_floors_exact_epoch_seconds(value: datetime, expected: int) -> None:
    assert unix_seconds(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (datetime(1969, 12, 31, 23, 59, 59, 1, tzinfo=UTC), -999_999),
        (datetime(1969, 12, 31, 23, 59, 59, 999_999, tzinfo=UTC), -1),
        (datetime(1970, 1, 1, tzinfo=UTC), 0),
        (datetime(1970, 1, 1, 0, 0, 0, 1, tzinfo=UTC), 1),
        (datetime(1970, 1, 1, 0, 0, 1, 234_567, tzinfo=UTC), 1_234_567),
    ],
)
def test_unix_microseconds_is_exact_and_invertible(value: datetime, expected: int) -> None:
    assert unix_microseconds(value) == expected
    assert datetime_from_unix_microseconds(expected) == value


def test_epoch_conversion_normalizes_offsets_and_treats_naive_values_as_utc() -> None:
    offset = timezone(timedelta(hours=8))
    local = datetime(1970, 1, 1, 8, 0, 0, 123_456, tzinfo=offset)
    naive_utc = datetime(1970, 1, 1, 0, 0, 0, 123_456)

    assert unix_seconds(local) == unix_seconds(naive_utc) == 0
    assert unix_microseconds(local) == unix_microseconds(naive_utc) == 123_456


def test_opaque_datetime_cursor_round_trips_pre_epoch_instants() -> None:
    value = datetime(1969, 12, 31, 23, 59, 59, 500_000, tzinfo=UTC)

    encoded = datetime_cursor_value(value)

    assert encoded == -500_000
    assert cursor_datetime({"at": encoded}, "at") == value


def test_project_second_format_constants_are_frozen() -> None:
    assert PROJECT_EPOCH_UTC == datetime(2026, 8, 1, tzinfo=UTC)
    assert PROJECT_SECOND_MAX == 2_147_483_647
    assert PROJECT_SECOND_HORIZON_UTC == datetime(
        2094,
        8,
        19,
        3,
        14,
        7,
        tzinfo=UTC,
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (datetime(2026, 8, 1, tzinfo=UTC), 0),
        (datetime(2026, 8, 1, 0, 0, 0, 999_999, tzinfo=UTC), 0),
        (datetime(2026, 8, 1, 0, 0, 1, tzinfo=UTC), 1),
        (datetime(2026, 8, 1, 8, 0, tzinfo=timezone(timedelta(hours=8))), 0),
        (datetime(2030, 1, 1, tzinfo=UTC), 107_913_600),
        (datetime(2094, 8, 19, 3, 14, 7, 999_999, tzinfo=UTC), 2_147_483_647),
    ],
)
def test_project_second_golden_vectors_floor_observed_instants(
    value: datetime,
    expected: int,
) -> None:
    assert encode_project_second(value) == expected
    assert decode_project_second(expected) <= value.astimezone(UTC)


@pytest.mark.parametrize(
    "value",
    [
        PROJECT_EPOCH_UTC - timedelta(microseconds=1),
        PROJECT_SECOND_HORIZON_UTC + timedelta(seconds=1),
    ],
)
def test_project_second_rejects_observed_instants_outside_its_range(
    value: datetime,
) -> None:
    with pytest.raises(ValueError):
        encode_project_second(value)


@pytest.mark.parametrize(
    "value",
    [
        datetime(2026, 8, 1),
        None,
        0,
        "2026-08-01T00:00:00Z",
    ],
)
def test_project_second_encoder_requires_an_aware_datetime(value: object) -> None:
    with pytest.raises((TypeError, ValueError)):
        encode_project_second(value)  # type: ignore[arg-type]


@pytest.mark.parametrize("value", [0, 1, 86_400, 107_913_600, PROJECT_SECOND_MAX])
def test_project_second_integer_round_trip_is_exact(value: int) -> None:
    assert validate_project_second(value) == value
    assert encode_project_second(decode_project_second(value)) == value


@pytest.mark.parametrize("value", [True, False, 1.0, "1", None])
def test_project_second_integer_path_rejects_non_integers(value: object) -> None:
    with pytest.raises(TypeError):
        validate_project_second(value)
    with pytest.raises(TypeError):
        decode_project_second(value)  # type: ignore[arg-type]


@pytest.mark.parametrize("value", [-1, PROJECT_SECOND_MAX + 1])
def test_project_second_integer_path_rejects_out_of_range_values(value: int) -> None:
    with pytest.raises(ValueError):
        validate_project_second(value)
    with pytest.raises(ValueError):
        decode_project_second(value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (PROJECT_EPOCH_UTC, 0),
        (PROJECT_EPOCH_UTC + timedelta(microseconds=1), 1),
        (PROJECT_EPOCH_UTC + timedelta(microseconds=999_999), 1),
        (PROJECT_EPOCH_UTC + timedelta(seconds=1), 1),
        (PROJECT_SECOND_HORIZON_UTC, PROJECT_SECOND_MAX),
    ],
)
def test_project_second_deadline_rounds_up_without_moving_exact_seconds(
    value: datetime,
    expected: int,
) -> None:
    assert encode_deadline_project_second(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        PROJECT_EPOCH_UTC - timedelta(microseconds=1),
        PROJECT_SECOND_HORIZON_UTC + timedelta(microseconds=1),
    ],
)
def test_project_second_deadline_fails_when_rounding_cannot_fit(
    value: datetime,
) -> None:
    with pytest.raises(ValueError):
        encode_deadline_project_second(value)


def test_project_second_sqlalchemy_type_preserves_none_and_datetime_boundary() -> None:
    project_second = ProjectSecond()

    assert isinstance(project_second.impl, sa.Integer)
    assert project_second.python_type is datetime
    assert project_second.process_bind_param(None, None) is None
    assert project_second.process_result_value(None, None) is None
    assert project_second.process_bind_param(PROJECT_EPOCH_UTC, None) == 0
    assert project_second.process_result_value(0, None) == PROJECT_EPOCH_UTC


def test_project_second_sqlalchemy_bind_does_not_accept_encoded_integers() -> None:
    with pytest.raises(TypeError):
        ProjectSecond().process_bind_param(0, None)


def test_project_second_deadline_type_ceils_only_persisted_assignments() -> None:
    instant = PROJECT_EPOCH_UTC + timedelta(microseconds=1)
    observed = ProjectSecond()
    deadline = ProjectSecond(deadline=True)

    assert observed.process_bind_param(instant, None) == 0
    assert deadline.process_bind_param(instant, None) == 1
    assert deadline.process_bind_param(None, None) is None
    assert deadline.process_result_value(None, None) is None


@pytest.mark.parametrize("operator", ["le", "gt"])
def test_project_second_deadline_comparisons_floor_rhs_parameters(
    operator: str,
) -> None:
    instant = PROJECT_EPOCH_UTC + timedelta(microseconds=1)
    column = sa.column("expires_at", ProjectSecond(deadline=True))
    expression = column <= instant if operator == "le" else column > instant
    bind = expression.right

    assert isinstance(bind.type, ProjectSecond)
    assert bind.type.deadline is False
    assert bind.type.process_bind_param(bind.value, None) == 0


def test_project_second_deadline_sql_assignment_and_comparison_boundaries() -> None:
    instant = PROJECT_EPOCH_UTC + timedelta(microseconds=1)
    metadata = sa.MetaData()
    deadlines = sa.Table(
        "deadlines",
        metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("expires_at", ProjectSecond(deadline=True), nullable=False),
    )
    engine = sa.create_engine("sqlite://")
    metadata.create_all(engine)

    with engine.begin() as connection:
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


def test_project_second_deadline_type_copy_and_cache_key_preserve_rounding() -> None:
    observed = ProjectSecond()
    deadline = ProjectSecond(deadline=True)
    copied = deadline.copy()

    assert deadline.cache_ok is True
    assert isinstance(copied, ProjectSecond)
    assert copied.deadline is True
    assert copied._static_cache_key == deadline._static_cache_key
    assert deadline._static_cache_key != observed._static_cache_key


def test_project_second_deadline_flag_is_explicitly_boolean() -> None:
    with pytest.raises(TypeError):
        ProjectSecond(deadline=1)  # type: ignore[arg-type]
