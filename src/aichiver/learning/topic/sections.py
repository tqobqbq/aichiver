"""Transient page-section features from the same bounded text supplied to the labeler."""

from __future__ import annotations

import math
import re

import numpy as np

from aichiver.extract.primitives.lexical import normalize_text
from aichiver.keyword_matcher import KeywordMatcherSnapshot

SECTION_FEATURE_COUNT = 3 + 4 * (1 + 2 * 4)
_HEADER = re.compile(r"^(?:Title:|Description:).*", re.MULTILINE)
_NAV = re.compile(r"\[NAV\](.*?)\[/NAV\]", re.DOTALL)
_LINK = re.compile(r"<a>(.*?)</a>", re.DOTALL)


def section_features(text: str, vocabulary: KeywordMatcherSnapshot | None) -> np.ndarray:
    """Keep title/description, prose, links and navigation as separate evidence, including NAV hits."""
    header = " ".join(_HEADER.findall(text))
    rest = _HEADER.sub("", text)
    nav = " ".join(_NAV.findall(rest))
    main = _NAV.sub(" ", rest)
    links = " ".join(_LINK.findall(main))
    prose = _LINK.sub(" ", main)
    values = [
        len(links) / max(len(main), 1),
        len(nav) / max(len(rest), 1),
        math.log1p(main.count("<a>")) / 3,
    ]
    groups = (vocabulary.primary_terms, vocabulary.approved_terms) if vocabulary else ((), ())
    for part in (header, prose, links, nav):
        normalized = normalize_text(part)
        values.append(math.log1p(len(normalized)) / 4)
        for terms in groups:
            hits = [normalized.count(term) for term in terms if term in normalized]
            count = sum(hits)
            values.extend((
                math.log1p(count), math.log1p(len(hits)), float(bool(hits)),
                min(3, 100 * count / max(100, len(normalized))),
            ))
    return np.asarray(values, dtype=np.float64)
