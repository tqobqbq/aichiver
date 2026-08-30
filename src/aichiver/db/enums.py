from __future__ import annotations

from enum import Enum


class CodedStrEnum(str, Enum):
    """Wire-compatible enum whose durable representation is a small integer.

    ``value`` and ``str(member)`` deliberately remain the public string. The
    independent, explicit ``code`` is what PostgreSQL stores; codes are stable
    schema values and must never be renumbered or reused.
    """

    code: int

    def __new__(cls, value: str, code: int) -> "CodedStrEnum":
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
    def from_code(cls, value: object) -> "CodedStrEnum":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"invalid stored {cls.__name__} code: {value!r}")
        for member in cls:
            if member.code == value:
                return member
        raise ValueError(f"unknown stored {cls.__name__} code: {value}")


class ApexDomainStatus(CodedStrEnum):
    ACTIVE = ("active", 0)
    PAUSED = ("paused", 1)
    BANNED = ("banned", 2)


class GetUrlErrorKind(CodedStrEnum):
    """Stable wire values persisted by processing and fetch error fields.

    Codes 0 through 20 are frozen by the fresh baseline. ``UNKNOWN`` is a
    fail-closed read sentinel for unrecognized stored codes and is never
    emitted by normal writers.
    """

    UNKNOWN = ("unknown", -1)
    AUTH_ERROR = ("auth_error", 0)
    CHALLENGE_BLOCKED = ("challenge_blocked", 1)
    CONFIGURATION_ERROR = ("configuration_error", 2)
    CONFLICT = ("conflict", 3)
    HISTORICAL_ACCEPTANCE_FAIL = ("historical_acceptance_fail", 4)
    NETWORK_ERROR = ("network_error", 5)
    NOT_FOUND = ("not_found", 6)
    PERMISSION_DENIED = ("permission_denied", 7)
    QUOTA_EXHAUSTED = ("quota_exhausted", 8)
    RECORD_ASSERT_FAIL = ("record_assert_fail", 9)
    RENDER_ASSERT_FAIL = ("render_assert_fail", 10)
    RUNTIME_ERROR = ("runtime_error", 11)
    SCRIPT_ERROR = ("script_error", 12)
    SITE_AI_RUNTIME_ERROR = ("site_ai_runtime_error", 13)
    STORAGE_ERROR = ("storage_error", 14)
    STRUCTURE_ASSERT_FAIL = ("structure_assert_fail", 15)
    TIMEOUT = ("timeout", 16)
    UNAVAILABLE = ("unavailable", 17)
    UNKNOWN_ROUTE = ("unknown_route", 18)
    VALIDATION_ERROR = ("validation_error", 19)
    WORKER_ERROR = ("worker_error", 20)


class LlmOperation(CodedStrEnum):
    SELECT = ("select", 0)
    CREATE = ("create", 1)
    REUSE = ("reuse", 2)
    CHANGE = ("change", 3)
    REPAIR = ("repair", 4)
    DELETE = ("delete", 5)


class LlmState(CodedStrEnum):
    GENERATING = ("generating", 0)
    VALIDATING = ("validating", 1)
    AWAITING_REVIEW = ("awaiting_review", 2)
    PUBLISHING = ("publishing", 3)
    ACTIVATED = ("activated", 4)
    ACTIVATION_FAILED = ("activation_failed", 5)
    CANCELING = ("canceling", 6)
    ABORTING = ("aborting", 7)
    REJECTING = ("rejecting", 8)
    FENCING = ("fencing", 9)
    DRAINING = ("draining", 10)


class TopicPageLabel(CodedStrEnum):
    IRRELEVANT = ("irrelevant", 0)
    WEAK = ("weak", 1)
    STRONG = ("strong", 2)


class TopicTermStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
