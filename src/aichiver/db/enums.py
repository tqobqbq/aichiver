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
    CONTENT_DECODING_ERROR = ("content_decoding_error", 6)
    HTTP_ERROR = ("http_error", 7)


class UrlKind(CodedStrEnum):
    PAGE = ("page", 0)
    RESOURCE = ("resource", 1)
    ATTACHMENT = ("attachment", 2)


class LabelArm(CodedStrEnum):
    """Why a page was sent for a label; see the labeling policy."""

    WARM = ("warm", 0)
    VALUE = ("value", 1)
    RANDOM = ("random", 2)
    AUDIT = ("audit", 3)
    MANUAL = ("manual", 4)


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
    DRAINING = ("draining", 9)
    CANCELLING = ("cancelling", 10)
    WAITING_DEPENDENCY = ("waiting_dependency", 11)
    AWAITING_HUMAN = ("awaiting_human", 12)


TERMINAL_LLM_STATES = frozenset({LlmState.SUCCEEDED, LlmState.FAILED, LlmState.CANCELLED, LlmState.REJECTED})


class LlmJobState(CodedStrEnum):
    QUEUED = ("queued", 0)
    RUNNING = ("running", 1)
    SUCCEEDED = ("succeeded", 2)
    FAILED = ("failed", 3)
    CANCELLED = ("cancelled", 4)


class LlmJobPhase(CodedStrEnum):
    DISCOVERY = ("discovery", 0)
    AUTHORING = ("authoring", 1)
    REVIEW = ("review", 2)


TERMINAL_LLM_JOB_STATES = frozenset({LlmJobState.SUCCEEDED, LlmJobState.FAILED, LlmJobState.CANCELLED})


class TopicPageLabel(CodedStrEnum):
    IRRELEVANT = ("irrelevant", 0)
    WEAK = ("weak", 1)
    STRONG = ("strong", 2)


class PageLabelSource(CodedStrEnum):
    """Who supplied the current page label."""

    LLM = ("llm", 1)
    HUMAN = ("human", 2)


class PageDiscoveryLabel(CodedStrEnum):
    """Whether a page offers useful routes to the configured topic."""

    UNKNOWN = ("unknown", 0)
    NOT_USEFUL = ("not_useful", 1)
    USEFUL = ("useful", 2)
