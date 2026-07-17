"""Contrastive topic-term mining (graft P5).

Pure, DB-free core: given per-page readable text bucketed by page_topic_score
into a positive corpus (on-topic) and a background corpus (off-topic), rank
candidate terms that mark the positive corpus using weighted log-odds with an
informative Dirichlet prior (Monroe et al.). Admission follows the
mainline2-link-learning §2.1 criteria — cross-host coverage and a per-host
contribution cap — so a single site's template vocabulary cannot dominate.

No tokenizer dependency: Latin-script words come from a unicode word split;
no-space scripts (CJK) enumerate bounded character n-grams filtered by
left/right boundary entropy (accessor variety), matching the substring-match
runtime in scoring.topic_terms.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field


_WORD_RE = re.compile(r"[0-9a-z]+(?:['\-][0-9a-z]+)*", re.IGNORECASE)
_CJK_RE = re.compile(
    r"[㐀-䶿一-鿿぀-ゟ゠-ヿ가-힯]+"
)


@dataclass(frozen=True, slots=True)
class MinedDocument:
    text: str
    host: str
    topic_score: int


@dataclass(frozen=True, slots=True)
class TermMiningParameters:
    positive_threshold: int = 70
    background_threshold: int = 20
    min_positive_doc_freq: int = 3
    min_hosts: int = 2
    max_host_fraction: float = 0.7
    prior_strength: float = 0.1
    top_k: int = 100
    min_word_length: int = 3
    min_cjk_ngram: int = 2
    max_cjk_ngram: int = 4
    min_boundary_entropy: float = 0.4


@dataclass(frozen=True, slots=True)
class MinedTerm:
    term: str
    kind: str  # "word" | "cjk"
    score: float
    positive_doc_freq: int
    background_doc_freq: int
    host_count: int
    boundary_entropy: float


def weighted_log_odds_z(
    *,
    positive_freq: float,
    background_freq: float,
    positive_total: float,
    background_total: float,
    prior: float,
) -> float:
    """Signed z-score of the log-odds-ratio with an informative Dirichlet prior.

    Positive when the term is over-represented in the positive corpus. The
    variance term shrinks the score for rare evidence, so a word seen a handful
    of times cannot outrank a robustly attested one.
    """
    a = positive_freq + prior
    b = background_freq + prior
    a_rest = positive_total - positive_freq + prior
    b_rest = background_total - background_freq + prior
    delta = math.log(a / a_rest) - math.log(b / b_rest)
    variance = 1.0 / a + 1.0 / a_rest + 1.0 / b + 1.0 / b_rest
    return delta / math.sqrt(variance)


@dataclass(slots=True)
class _Candidate:
    kind: str
    positive_hosts: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    positive_doc_freq: int = 0
    positive_occurrences: int = 0
    background_doc_freq: int = 0
    background_occurrences: int = 0
    left_neighbors: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    right_neighbors: dict[str, int] = field(default_factory=lambda: defaultdict(int))


def mine_terms(documents: list[MinedDocument], params: TermMiningParameters) -> list[MinedTerm]:
    positive: list[MinedDocument] = [d for d in documents if d.topic_score >= params.positive_threshold]
    background: list[MinedDocument] = [d for d in documents if d.topic_score < params.background_threshold]
    if not positive:
        return []

    candidates: dict[str, _Candidate] = {}
    _accumulate(positive, params, candidates, positive_side=True)
    _accumulate(background, params, candidates, positive_side=False)

    positive_total = float(sum(c.positive_occurrences for c in candidates.values())) or 1.0
    # Both sides of the log-odds statistic must use the same unit.  Positive
    # evidence is occurrence-counted, so background evidence must be too;
    # document frequency remains available for host/coverage diagnostics.
    background_total = float(sum(c.background_occurrences for c in candidates.values())) or 1.0
    prior = params.prior_strength

    mined: list[MinedTerm] = []
    for term, cand in candidates.items():
        if cand.positive_doc_freq < params.min_positive_doc_freq:
            continue
        host_count = len(cand.positive_hosts)
        if host_count < params.min_hosts:
            continue
        top_host_share = max(cand.positive_hosts.values()) / cand.positive_doc_freq
        if top_host_share > params.max_host_fraction:
            continue
        entropy = _min_boundary_entropy(cand)
        if cand.kind == "cjk" and entropy < params.min_boundary_entropy:
            continue
        z = weighted_log_odds_z(
            positive_freq=float(cand.positive_occurrences),
            background_freq=float(cand.background_occurrences),
            positive_total=positive_total,
            background_total=background_total,
            prior=prior,
        )
        if z <= 0:
            continue
        mined.append(
            MinedTerm(
                term=term,
                kind=cand.kind,
                score=round(z, 6),
                positive_doc_freq=cand.positive_doc_freq,
                background_doc_freq=cand.background_doc_freq,
                host_count=host_count,
                boundary_entropy=round(entropy, 4),
            )
        )

    mined.sort(key=lambda t: (-t.score, t.term))
    return mined[: params.top_k]


def _accumulate(
    docs: list[MinedDocument],
    params: TermMiningParameters,
    candidates: dict[str, _Candidate],
    *,
    positive_side: bool,
) -> None:
    for doc in docs:
        seen_terms: set[str] = set()
        for term, kind, left, right in _document_terms(doc.text, params):
            cand = candidates.get(term)
            if cand is None:
                cand = _Candidate(kind=kind)
                candidates[term] = cand
            if positive_side:
                cand.positive_occurrences += 1
                if left:
                    cand.left_neighbors[left] += 1
                if right:
                    cand.right_neighbors[right] += 1
                if term not in seen_terms:
                    cand.positive_doc_freq += 1
                    cand.positive_hosts[doc.host] += 1
            else:
                cand.background_occurrences += 1
                if term not in seen_terms:
                    cand.background_doc_freq += 1
            seen_terms.add(term)


def _document_terms(text: str, params: TermMiningParameters):
    lowered = text.casefold()
    for match in _WORD_RE.finditer(lowered):
        word = match.group(0)
        if len(word) < params.min_word_length:
            continue
        yield word, "word", "", ""
    for match in _CJK_RE.finditer(text):
        run = match.group(0)
        for n in range(params.min_cjk_ngram, params.max_cjk_ngram + 1):
            if len(run) < n:
                break
            for i in range(len(run) - n + 1):
                gram = run[i : i + n]
                left = run[i - 1] if i > 0 else ""
                right = run[i + n] if i + n < len(run) else ""
                yield gram, "cjk", left, right


def _entropy(counts: dict[str, int]) -> float:
    total = sum(counts.values())
    if total <= 0:
        return 0.0
    acc = 0.0
    for value in counts.values():
        p = value / total
        acc -= p * math.log2(p)
    return acc


def _min_boundary_entropy(cand: _Candidate) -> float:
    if cand.kind != "cjk":
        return math.inf
    return min(_entropy(cand.left_neighbors), _entropy(cand.right_neighbors))


__all__ = [
    "MinedDocument",
    "MinedTerm",
    "TermMiningParameters",
    "mine_terms",
    "weighted_log_odds_z",
]
