from __future__ import annotations

from enum import Enum
from typing import Any

from sqlalchemy import BigInteger, Integer, SmallInteger
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.types import TypeDecorator


class Base(DeclarativeBase):
    pass


# PostgreSQL integer aliases state both signedness and width.  Key semantics are
# declared independently by ``primary_key=True`` on each mapped column.
SignedInt16 = SmallInteger
SignedInt32 = Integer
SignedInt64 = BigInteger


class CodedStrEnum(str, Enum):
    """Wire-compatible enum whose durable representation is a small integer.

    ``value`` and ``str(member)`` deliberately remain the public string.  The
    independent, explicit ``code`` is what PostgreSQL stores; codes are stable
    schema values and must never be renumbered or reused.
    """

    code: int

    def __new__(cls, value: str, code: int) -> CodedStrEnum:
        if not isinstance(value, str) or not value:
            raise TypeError("coded enum wire value must be non-empty text")
        if isinstance(code, bool) or not isinstance(code, int):
            raise TypeError("coded enum code must be an integer")
        if not -(2**15) <= code < 2**15:
            raise ValueError("coded enum code must fit a signed 16-bit integer")
        member = str.__new__(cls, value)
        member._value_ = value
        member.code = code
        return member

    def __str__(self) -> str:
        return self.value

    @classmethod
    def from_code(cls, value: object) -> CodedStrEnum:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"invalid stored {cls.__name__} code: {value!r}")
        for member in cls:
            if member.code == value:
                return member
        raise ValueError(f"unknown stored {cls.__name__} code: {value}")


class SignedInt16Enum(TypeDecorator[CodedStrEnum]):
    """Persist one :class:`CodedStrEnum` as PostgreSQL ``SMALLINT``.

    ORM reads return the declared enum class, while binds accept that class or
    its public wire string.  Accepting strings keeps request-boundary and
    compare-and-swap code concise without exposing numeric codes to callers.
    """

    impl = SmallInteger
    cache_ok = True

    def __init__(self, enum_type: type[CodedStrEnum]) -> None:
        if not isinstance(enum_type, type) or not issubclass(enum_type, CodedStrEnum):
            raise TypeError("enum_type must derive from CodedStrEnum")
        members_by_code: dict[int, CodedStrEnum] = {}
        for member in enum_type:
            if member.code in members_by_code:
                raise ValueError(
                    f"duplicate code {member.code} in {enum_type.__name__}"
                )
            members_by_code[member.code] = member
        if not members_by_code:
            raise ValueError("coded enum must declare at least one member")
        self.enum_type = enum_type
        self._members_by_code = members_by_code
        super().__init__()

    @property
    def python_type(self) -> type[CodedStrEnum]:
        return self.enum_type

    def process_bind_param(self, value: object, dialect: Any) -> int | None:
        del dialect
        if value is None:
            return None
        if isinstance(value, CodedStrEnum) and not isinstance(value, self.enum_type):
            raise TypeError(
                f"expected {self.enum_type.__name__}, got {type(value).__name__}"
            )
        try:
            member = value if isinstance(value, self.enum_type) else self.enum_type(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"invalid {self.enum_type.__name__} wire value: {value!r}"
            ) from exc
        return member.code

    def process_result_value(
        self,
        value: object,
        dialect: Any,
    ) -> CodedStrEnum | None:
        del dialect
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(
                f"invalid stored {self.enum_type.__name__} code: {value!r}"
            )
        try:
            return self._members_by_code[value]
        except KeyError as exc:
            raise ValueError(
                f"unknown stored {self.enum_type.__name__} code: {value}"
            ) from exc
