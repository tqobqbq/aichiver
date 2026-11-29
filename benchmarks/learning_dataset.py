"""Shared, site-held-out evaluation set for the learning benchmarks."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path

from sklearn.model_selection import StratifiedGroupKFold

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "work/experiments/20261118-ml-flow-deep"
HARD_SET = ARCHIVE / "hard-set.jsonl"
SEED = 20261125


@dataclass(frozen=True, slots=True)
class Page:
    url_id: int
    apex: str
    text: str
    stratum: str
    y: int
    fold: int = -1


def load_pages(path: Path = HARD_SET) -> list[Page]:
    """Keep one page per nonempty, consistently labelled readable text."""
    duplicates: dict[str, list[Page]] = defaultdict(list)
    with path.open() as source:
        for line in source:
            page = Page(**json.loads(line))
            if page.text.strip():
                duplicates[page.text.strip()].append(page)
    pages = sorted(
        (min(group, key=lambda p: p.url_id) for group in duplicates.values() if len({p.y for p in group}) == 1),
        key=lambda p: p.url_id,
    )
    split = StratifiedGroupKFold(n_splits=5, shuffle=True, random_state=SEED)
    for fold, (_, test) in enumerate(split.split(pages, [p.y for p in pages], [p.apex for p in pages])):
        for i in test:
            pages[i] = replace(pages[i], fold=fold)
    return pages
