from __future__ import annotations

from enum import Enum


class CodedStrEnum(str, Enum):
    """Wire-compatible enum whose durable representation is a small integer.

    ``value`` and ``str(member)`` remain the public string; the explicit
    ``code`` is what PostgreSQL stores.
    """

    code: int

    def __new__(cls, value: str, code: int) -> "CodedStrEnum":
        member = str.__new__(cls, value)
        member._value_ = value
        member.code = code
        return member

    def __str__(self) -> str:
        return self.value


class ApexDomainStatus(CodedStrEnum):
    ACTIVE = ("active", 0)
    PAUSED = ("paused", 1)
    BANNED = ("banned", 2)


class GetUrlErrorKind(CodedStrEnum):
    """Processing and fetch failure kinds persisted on URL state."""

    NETWORK_ERROR = ("network_error", 0)
    TIMEOUT = ("timeout", 1)
    NOT_FOUND = ("not_found", 2)
    VALIDATION_ERROR = ("validation_error", 3)
    PERMISSION_DENIED = ("permission_denied", 4)
    RUNTIME_ERROR = ("runtime_error", 5)


class LlmOperation(CodedStrEnum):
    SELECT = ("select", 0)
    CREATE = ("create", 1)
    REUSE = ("reuse", 2)
    CHANGE = ("change", 3)
    REPAIR = ("repair", 4)


class LlmState(CodedStrEnum):
    QUEUED = ("queued", 0)
    GENERATING = ("generating", 1)
    VALIDATING = ("validating", 2)
    AWAITING_REVIEW = ("awaiting_review", 3)
    PUBLISHING = ("publishing", 4)
    SUCCEEDED = ("succeeded", 5)
    FAILED = ("failed", 6)
    CANCELLED = ("cancelled", 7)
    REJECTED = ("rejected", 8)


class TopicPageLabel(CodedStrEnum):
    IRRELEVANT = ("irrelevant", 0)
    WEAK = ("weak", 1)
    STRONG = ("strong", 2)


class PageLabelSource(CodedStrEnum):
    """Who decided a page label; a higher code is the stronger authority."""

    LLM = ("llm", 1)
    HUMAN = ("human", 2)


class TopicTermStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
