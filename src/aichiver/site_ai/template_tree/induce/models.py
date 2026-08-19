"""Internal value objects shared by template-induction stages."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable

from aichiver.site_ai.template_tree.lex import Tok
from aichiver.site_ai.template_tree.model import Template


@dataclass(frozen=True, slots=True)
class _IterPattern:
    sig: tuple
    separator_sig: tuple | None
    parent: tuple
    before: tuple | None
    after: tuple | None


@dataclass(slots=True)
class _Iter:
    """A collapsed repeat run: ``units`` are the per-instance token slices."""

    pattern: _IterPattern
    units: list[list[Tok]]
    separators: list[list[Tok]] = field(default_factory=list)

    @property
    def key(self) -> tuple:
        return ("iter", self.pattern)


@dataclass(slots=True)
class _StructuralChoice:
    """A certified local DOM choice promoted to one ``oneof`` hole."""

    arms: list[tuple[str, Template]]
    evidence: list[dict[str, object]]


@dataclass(slots=True)
class _StructuralVar:
    """An unresolved DOM replacement kept losslessly as one rich value."""

    samples: tuple[str, ...]
    reason: str
    evidence: list[dict[str, object]]


@dataclass(slots=True)
class _Node:
    item: Tok | _Iter
    key: tuple


@dataclass(frozen=True, slots=True)
class _RepeatRun:
    pattern: _IterPattern
    start: int
    width: int
    count: int
    separator_width: int = 0


@dataclass(slots=True)
class _Slot:
    item: Tok | _Iter
    align_key: tuple
    present_on: set[int] = field(default_factory=set)
    page_items: dict[int, Tok | _Iter] = field(default_factory=dict)
    raws: list[str] = field(default_factory=list)        # token raws (FIXED vs var)
    attrsets: list[tuple] = field(default_factory=list)  # per-page attrs (tags)
    units: list[list[Tok]] = field(default_factory=list)  # iter: all instances, all pages
    separators: list[list[Tok]] = field(default_factory=list)  # iter: fixed between-item slices
    counts: list[int] = field(default_factory=list)       # iter: per-page item count
    blocks: list[str] = field(default_factory=list)       # iter: original repeated block per present page

    @property
    def key(self) -> tuple:
        return self.align_key

    @property
    def present(self) -> int:
        return len(self.present_on)


class _Namer:
    """Deterministic, readable, unique provisional field names (LLM renames later)."""

    def __init__(self) -> None:
        self.used: Counter[str] = Counter()
        self.allocated: set[str] = set()

    def reserve(self, names: Iterable[str]) -> None:
        self.allocated.update(names)

    def name(self, base: str) -> str:
        base = re.sub(r"[^A-Za-z0-9_.-]+", "_", base or "field").strip("._-") or "field"
        while True:
            self.used[base] += 1
            candidate = base if self.used[base] == 1 else f"{base}_{self.used[base]}"
            if candidate not in self.allocated:
                self.allocated.add(candidate)
                return candidate


@dataclass(slots=True)
class _SharedMarkupReplacement:
    parts: list[object]
    structural_decisions: list[dict[str, object]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _EnvelopeAnchor:
    start: int
    end: int
    literal: str
    canonical: str


@dataclass(slots=True)
class _HybridReplacement:
    end: int
    parts: list


@dataclass(frozen=True, slots=True)
class _HybridKeyedRow:
    left: str
    value: str
    right: str
    prefix: str
    suffix: str
