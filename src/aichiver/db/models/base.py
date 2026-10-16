from __future__ import annotations

from datetime import datetime
from typing import Any, cast

from sqlalchemy import BigInteger, Identity, Integer, SmallInteger, func
from sqlalchemy.orm import DeclarativeBase, MappedColumn, mapped_column
from sqlalchemy.types import TypeDecorator

from aichiver.db.enums import CodedStrEnum
from aichiver.integer_limits import (
    SIGNED_INT16_MIN,
    SIGNED_INT32_MIN,
    SIGNED_INT64_MIN,
)
from aichiver.time import (
    decode_project_second,
    encode_deadline_project_second,
    encode_project_second,
)


PROJECT_SECOND_NOW_SQL = "public.aichiver_project_second(CURRENT_TIMESTAMP)"
# The database clock as one ProjectSecond, for scheduling decisions in SQL.
DATABASE_PROJECT_SECOND = func.public.aichiver_project_second(func.clock_timestamp())


class Base(DeclarativeBase):
    pass


# PostgreSQL integer aliases state both signedness and width.  Key semantics are
# declared independently by ``primary_key=True`` on each mapped column.
SignedInt16 = SmallInteger
SignedInt32 = Integer
SignedInt64 = BigInteger

# High-throughput identities cache a block of IDs per session. Every narrower
# or low-rate identity keeps PostgreSQL's cache of 1 so process churn cannot
# waste a material share of its finite ID space.
HIGH_THROUGHPUT_SEQUENCE_CACHE = 1024

_SIGNED_MINIMUM = {
    SignedInt16: SIGNED_INT16_MIN,
    SignedInt32: SIGNED_INT32_MIN,
    SignedInt64: SIGNED_INT64_MIN,
}


def surrogate_id(
    id_type: type[Integer],
    *,
    cache: int | None = None,
) -> MappedColumn[int]:
    """Map a surrogate primary key numbered upward from its type minimum.

    Surrogate IDs carry no meaning in their sign or magnitude, so the identity
    spans the whole signed range instead of only its positive half.
    """

    minimum = _SIGNED_MINIMUM[id_type]
    return mapped_column(
        id_type,
        Identity(start=minimum, minvalue=minimum, cache=cache),
        primary_key=True,
    )


class ProjectSecond(TypeDecorator[datetime]):
    """Store an aware UTC datetime as a 32-bit ProjectSecond integer.

    ORM-facing code continues to use ``datetime``.  ``deadline=True`` rounds
    INSERT/UPDATE values up so an expiry or not-before bound cannot become
    early; ordinary observed values are floored.  Integer values are only
    accepted from PostgreSQL on reads, never as ORM assignment shortcuts.
    """

    impl = Integer
    cache_ok = True

    def __init__(self, deadline: bool = False) -> None:
        self.deadline = deadline
        super().__init__()

    @property
    def python_type(self) -> type[datetime]:
        return datetime

    def process_bind_param(self, value: object, dialect: Any) -> int | None:
        del dialect
        if value is None:
            return None
        encoder = (
            encode_deadline_project_second if self.deadline else encode_project_second
        )
        return encoder(cast(datetime, value))

    def process_result_value(self, value: object, dialect: Any) -> datetime | None:
        del dialect
        if value is None:
            return None
        return decode_project_second(cast(int, value))

    def coerce_compared_value(self, op: Any, value: Any) -> ProjectSecond:
        """Floor comparison operands even when stored assignments are deadlines.

        A deadline column rounds values up only when it is written.  Rounding
        ``now`` up in ``deadline <= now`` would make the deadline appear to
        expire as much as one second early, so expression bind parameters use
        the ordinary observed-time codec.
        """

        del op, value
        return ProjectSecond()


class SignedInt16Enum(TypeDecorator[CodedStrEnum]):
    """Persist one :class:`CodedStrEnum` as PostgreSQL ``SMALLINT``.

    ORM reads return the declared enum class, while binds accept that class or
    its public wire string, so request-boundary code needs no conversion.
    """

    impl = SmallInteger
    cache_ok = True

    def __init__(self, enum_type: type[CodedStrEnum]) -> None:
        self.enum_type = enum_type
        self._members_by_code = {member.code: member for member in enum_type}
        super().__init__()

    @property
    def python_type(self) -> type[CodedStrEnum]:
        return self.enum_type

    def process_bind_param(self, value: object, dialect: Any) -> int | None:
        return None if value is None else self.enum_type(value).code

    def process_result_value(self, value: object, dialect: Any) -> CodedStrEnum | None:
        return None if value is None else self._members_by_code[value]
