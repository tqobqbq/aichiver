"""Pure page-label targets and authority resolution.

Rows remain append-only.  Consumers must call this module instead of treating
the last physical row as truth: every human decision outranks every LLM
decision, then ``(created_at, id)`` breaks ties within the same source class.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from enum import Enum
from types import MappingProxyType
from typing import Protocol, TypeVar

from aichiver.integer_limits import validate_signed_int32


class PageLabel(str, Enum):
    STRONG = "strong"
    WEAK = "weak"
    IRRELEVANT = "irrelevant"


class PageLabelSource(str, Enum):
    HUMAN = "human"
    LLM = "llm"


PAGE_LABEL_SOURCE_CODES = MappingProxyType(
    {PageLabelSource.LLM: 1, PageLabelSource.HUMAN: 2}
)
PAGE_LABEL_SOURCES_BY_CODE = MappingProxyType(
    {code: source for source, code in PAGE_LABEL_SOURCE_CODES.items()}
)


PAGE_LABEL_TARGETS = MappingProxyType(
    {
        PageLabel.STRONG: 1.0,
        PageLabel.WEAK: 0.4,
        PageLabel.IRRELEVANT: 0.0,
    }
)


class PageLabelFact(Protocol):
    id: int
    created_at: datetime
    label: object
    source_code: int


PageLabelFactT = TypeVar("PageLabelFactT", bound=PageLabelFact)


def page_label_target(label: PageLabel | str | object) -> float:
    """Return the fixed ordinal target; ``abstain`` is intentionally invalid."""

    return PAGE_LABEL_TARGETS[_page_label(label)]


def page_label_authority_key(fact: PageLabelFact) -> tuple[int, datetime, int]:
    """Return a total ordering key after validating one persisted fact."""

    _page_label(fact.label)
    source = page_label_source_from_code(fact.source_code)
    record_id = validate_signed_int32(fact.id, label="page label id")
    created_at = fact.created_at
    if not isinstance(created_at, datetime) or created_at.utcoffset() is None:
        raise ValueError("page label created_at must be an aware datetime")
    return (1 if source is PageLabelSource.HUMAN else 0, created_at, record_id)


def authoritative_page_label(
    facts: Iterable[PageLabelFactT],
) -> PageLabelFactT | None:
    """Select one authoritative append-only fact, or ``None`` for no labels."""

    if isinstance(facts, (str, bytes)):
        raise TypeError("page label facts must be an iterable of records")
    selected: PageLabelFactT | None = None
    selected_key: tuple[int, datetime, int] | None = None
    seen_ids: dict[int, tuple[PageLabel, PageLabelSource, datetime]] = {}
    for fact in facts:
        key = page_label_authority_key(fact)
        record_id = key[2]
        signature = (
            _page_label(fact.label),
            page_label_source_from_code(fact.source_code),
            key[1],
        )
        previous = seen_ids.setdefault(record_id, signature)
        if previous != signature:
            raise ValueError("duplicate page label id has conflicting authority facts")
        if selected_key is None or key > selected_key:
            selected = fact
            selected_key = key
    return selected


def _page_label(value: object) -> PageLabel:
    try:
        return PageLabel(_wire_value(value))
    except (TypeError, ValueError) as exc:
        raise ValueError("page label must be strong, weak, or irrelevant") from exc


def page_label_source_code(value: PageLabelSource | str | object) -> int:
    return PAGE_LABEL_SOURCE_CODES[_page_label_source(value)]


def page_label_source_from_code(value: object) -> PageLabelSource:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("page label source code must be an integer")
    try:
        return PAGE_LABEL_SOURCES_BY_CODE[value]
    except KeyError as exc:
        raise ValueError("page label source code must be 1 or 2") from exc


def _page_label_source(value: object) -> PageLabelSource:
    try:
        return PageLabelSource(_wire_value(value))
    except (TypeError, ValueError) as exc:
        raise ValueError("page label source must be human or llm") from exc


def _wire_value(value: object) -> str:
    if isinstance(value, str):
        return value
    enum_value = getattr(value, "value", None)
    if isinstance(enum_value, str):
        return enum_value
    raise TypeError("value has no string wire representation")


__all__ = [
    "PAGE_LABEL_SOURCE_CODES",
    "PAGE_LABEL_TARGETS",
    "PageLabel",
    "PageLabelFact",
    "PageLabelSource",
    "authoritative_page_label",
    "page_label_authority_key",
    "page_label_source_code",
    "page_label_source_from_code",
    "page_label_target",
]
