from __future__ import annotations

from enum import Enum
from functools import cache

from webarchiver.db.model_base import CodedStrEnum


class ApexDomainStatus(CodedStrEnum):
    ACTIVE = ("active", 0)
    PAUSED = ("paused", 1)
    BANNED = ("banned", 2)


class ProxyHealth(CodedStrEnum):
    UNKNOWN = ("unknown", 0)
    HEALTHY = ("healthy", 1)
    DEGRADED = ("degraded", 2)
    DEAD = ("dead", 3)


class CrawlPlanStatus(CodedStrEnum):
    ACTIVE = ("active", 0)
    PAUSED = ("paused", 1)
    DEGRADED = ("degraded", 2)
    DONE = ("done", 3)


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


class HumanSubjectKind(CodedStrEnum):
    GET_URL = ("get_url", 0)
    GET_CAPTURE = ("get_capture", 1)
    POST_CAPTURE = ("post_capture", 2)


class HumanJudgment(CodedStrEnum):
    SEARCH_RELEVANT = ("search_relevant", 0)
    SEARCH_PARTLY_RELEVANT = ("search_partly_relevant", 1)
    SEARCH_IRRELEVANT = ("search_irrelevant", 2)
    CAPTURE_GOOD = ("capture_good", 3)
    CAPTURE_PARTIAL = ("capture_partial", 4)
    CAPTURE_BAD = ("capture_bad", 5)
    LINK_IMPORTANT = ("link_important", 6)
    LINK_NORMAL = ("link_normal", 7)
    LINK_UNIMPORTANT = ("link_unimportant", 8)

    @property
    def kind_wire(self) -> str:
        return _HUMAN_JUDGMENT_WIRES[self][0]

    @property
    def label_wire(self) -> str:
        return _HUMAN_JUDGMENT_WIRES[self][1]

    @classmethod
    def for_kind(cls, kind: str) -> tuple[HumanJudgment, ...]:
        return _human_judgments_by_kind().get(str(kind), ())

    @classmethod
    def from_wires(cls, kind: str, label: str) -> HumanJudgment:
        try:
            return _human_judgment_by_wires()[(str(kind), str(label))]
        except KeyError as exc:
            raise ValueError(
                f"invalid human judgment: kind={kind!r}, label={label!r}"
            ) from exc


_HUMAN_JUDGMENT_WIRES: dict[HumanJudgment, tuple[str, str]] = {
    HumanJudgment.SEARCH_RELEVANT: ("search_relevance", "relevant"),
    HumanJudgment.SEARCH_PARTLY_RELEVANT: (
        "search_relevance",
        "partly_relevant",
    ),
    HumanJudgment.SEARCH_IRRELEVANT: ("search_relevance", "irrelevant"),
    HumanJudgment.CAPTURE_GOOD: ("capture_quality", "good"),
    HumanJudgment.CAPTURE_PARTIAL: ("capture_quality", "partial"),
    HumanJudgment.CAPTURE_BAD: ("capture_quality", "bad"),
    HumanJudgment.LINK_IMPORTANT: ("link_importance", "important"),
    HumanJudgment.LINK_NORMAL: ("link_importance", "normal"),
    HumanJudgment.LINK_UNIMPORTANT: ("link_importance", "unimportant"),
}


@cache
def _human_judgments_by_kind() -> dict[str, tuple[HumanJudgment, ...]]:
    grouped: dict[str, list[HumanJudgment]] = {}
    for judgment, (kind, _label) in _HUMAN_JUDGMENT_WIRES.items():
        grouped.setdefault(kind, []).append(judgment)
    return {kind: tuple(judgments) for kind, judgments in grouped.items()}


@cache
def _human_judgment_by_wires() -> dict[tuple[str, str], HumanJudgment]:
    return {
        wires: judgment for judgment, wires in _HUMAN_JUDGMENT_WIRES.items()
    }
