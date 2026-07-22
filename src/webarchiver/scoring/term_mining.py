"""DB-free contrastive topic-term mining over readable page text.

Pages are bucketed by ``topic_score`` into positive and background corpora.
Candidate terms are ranked by weighted log-odds with an informative Dirichlet
prior (Monroe et al.), while document frequency prevents repeated occurrences
inside one page from masquerading as independent support.

Spaced scripts use Unicode word tokens. CJK, Thai, Lao, Khmer, Myanmar and
other no-space runs use bounded character n-grams filtered by left/right
boundary entropy, which discovers useful term boundaries without requiring a
language-specific tokenizer. URL and host identity are deliberately absent
from the input and the evidence model.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field


_WORD_RE = re.compile(r"[^\W_]+(?:['\-][^\W_]+)*", re.UNICODE)
_CJK_RE = re.compile(
    r"[㐀-䶿一-鿿぀-ゟ゠-ヿ가-힯"
    r"\u0e00-\u0e7f\u0e80-\u0eff\u1000-\u109f\u1780-\u17ff"
    r"\U00020000-\U0002fa1f]+"
)


@dataclass(frozen=True, slots=True)
class MinedDocument:
    text: str
    topic_score: int


@dataclass(frozen=True, slots=True)
class TermMiningParameters:
    positive_threshold: int = 70
    bootstrap_positive_threshold: int = 25
    background_threshold: int = 20
    min_positive_doc_freq: int = 3
    min_background_documents: int = 3
    min_positive_doc_rate: float = 0.2
    max_background_doc_rate: float = 0.2
    min_document_rate_lift: float = 3.0
    prior_strength: float = 0.1
    top_k: int = 100
    min_word_length: int = 3
    min_cjk_ngram: int = 2
    max_cjk_ngram: int = 4
    min_boundary_entropy: float = 0.4

    def __post_init__(self) -> None:
        if not 0 <= self.background_threshold < self.positive_threshold <= 100:
            raise ValueError("term-mining thresholds must satisfy 0 <= background < positive <= 100")
        if not 0 <= self.bootstrap_positive_threshold <= self.positive_threshold:
            raise ValueError("bootstrap threshold must be between zero and the positive threshold")
        if self.min_positive_doc_freq < 1 or self.top_k < 1:
            raise ValueError("document-frequency and output limits must be positive")
        if self.min_background_documents < 1:
            raise ValueError("minimum background documents must be positive")
        if not 0.0 <= self.min_positive_doc_rate <= 1.0:
            raise ValueError("minimum positive document rate must be between 0 and 1")
        if not 0.0 <= self.max_background_doc_rate <= 1.0:
            raise ValueError("maximum background document rate must be between 0 and 1")
        if self.min_document_rate_lift < 1.0:
            raise ValueError("minimum document-rate lift must be at least 1")
        if self.prior_strength <= 0 or self.min_word_length < 1:
            raise ValueError("prior strength and minimum word length must be positive")
        if self.min_cjk_ngram < 1 or self.max_cjk_ngram < self.min_cjk_ngram:
            raise ValueError("CJK n-gram bounds are invalid")
        if self.min_boundary_entropy < 0:
            raise ValueError("minimum boundary entropy cannot be negative")


@dataclass(frozen=True, slots=True)
class MinedTerm:
    term: str
    kind: str  # "word" | "cjk"
    score: float
    positive_doc_freq: int
    background_doc_freq: int
    positive_occurrences: int
    background_occurrences: int
    boundary_entropy: float
    positive_doc_rate: float
    background_doc_rate: float
    document_rate_lift: float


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
    positive_doc_freq: int = 0
    positive_occurrences: int = 0
    background_doc_freq: int = 0
    background_occurrences: int = 0
    left_neighbors: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    right_neighbors: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    left_open_documents: int = 0
    right_open_documents: int = 0


def mine_terms(documents: list[MinedDocument], params: TermMiningParameters) -> list[MinedTerm]:
    positive: list[MinedDocument] = [d for d in documents if d.topic_score >= params.positive_threshold]
    background: list[MinedDocument] = [d for d in documents if d.topic_score < params.background_threshold]
    if not positive or len(background) < params.min_background_documents:
        return []

    candidates: dict[str, _Candidate] = {}
    _accumulate(positive, params, candidates, positive_side=True)
    _accumulate(background, params, candidates, positive_side=False)

    # Use one Bernoulli observation per document for the statistical test. This
    # keeps overlapping 2/3/4-grams and repeated template text from inflating
    # a candidate merely because it occurs many times on one page.
    positive_total = float(len(positive))
    background_total = float(len(background))
    prior = params.prior_strength

    mined: list[MinedTerm] = []
    for term, cand in candidates.items():
        if cand.positive_doc_freq < params.min_positive_doc_freq:
            continue
        positive_doc_rate = cand.positive_doc_freq / positive_total
        background_doc_rate = cand.background_doc_freq / background_total
        if positive_doc_rate < params.min_positive_doc_rate:
            continue
        if background_doc_rate > params.max_background_doc_rate:
            continue
        document_rate_lift = (
            (cand.positive_doc_freq + 0.5) / (positive_total + 1.0)
        ) / ((cand.background_doc_freq + 0.5) / (background_total + 1.0))
        if document_rate_lift < params.min_document_rate_lift:
            continue
        entropy = _min_boundary_entropy(cand)
        if cand.kind == "cjk" and entropy < params.min_boundary_entropy:
            continue
        z = weighted_log_odds_z(
            positive_freq=float(cand.positive_doc_freq),
            background_freq=float(cand.background_doc_freq),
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
                positive_occurrences=cand.positive_occurrences,
                background_occurrences=cand.background_occurrences,
                boundary_entropy=round(entropy, 4),
                positive_doc_rate=round(positive_doc_rate, 6),
                background_doc_rate=round(background_doc_rate, 6),
                document_rate_lift=round(document_rate_lift, 6),
            )
        )

    mined.sort(key=lambda t: (-t.score, -t.document_rate_lift, t.term))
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
        seen_left_neighbors: set[tuple[str, str]] = set()
        seen_right_neighbors: set[tuple[str, str]] = set()
        seen_left_boundaries: set[str] = set()
        seen_right_boundaries: set[str] = set()
        for term, kind, left, right in _document_terms(doc.text, params):
            cand = candidates.get(term)
            if cand is None:
                cand = _Candidate(kind=kind)
                candidates[term] = cand
            if positive_side:
                cand.positive_occurrences += 1
                if kind == "cjk":
                    if left:
                        if (term, left) not in seen_left_neighbors:
                            cand.left_neighbors[left] += 1
                            seen_left_neighbors.add((term, left))
                    else:
                        if term not in seen_left_boundaries:
                            cand.left_open_documents += 1
                            seen_left_boundaries.add(term)
                    if right:
                        if (term, right) not in seen_right_neighbors:
                            cand.right_neighbors[right] += 1
                            seen_right_neighbors.add((term, right))
                    else:
                        if term not in seen_right_boundaries:
                            cand.right_open_documents += 1
                            seen_right_boundaries.add(term)
                if term not in seen_terms:
                    cand.positive_doc_freq += 1
            else:
                cand.background_occurrences += 1
                if term not in seen_terms:
                    cand.background_doc_freq += 1
            seen_terms.add(term)


def _document_terms(text: str, params: TermMiningParameters):
    normalized = unicodedata.normalize("NFKC", text)
    lowered = normalized.casefold()
    for match in _WORD_RE.finditer(lowered):
        word = match.group(0)
        if len(word) < params.min_word_length or _CJK_RE.fullmatch(word):
            continue
        yield word, "word", "", ""
    for match in _CJK_RE.finditer(normalized):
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
    return min(
        _side_boundary_entropy(
            cand.left_neighbors,
            open_documents=cand.left_open_documents,
            document_frequency=cand.positive_doc_freq,
        ),
        _side_boundary_entropy(
            cand.right_neighbors,
            open_documents=cand.right_open_documents,
            document_frequency=cand.positive_doc_freq,
        ),
    )


def _side_boundary_entropy(
    neighbors: dict[str, int],
    *,
    open_documents: int,
    document_frequency: int,
) -> float:
    # A run edge is an observed segmentation boundary, not missing evidence.
    # Requiring at least one open occurrence per supporting document prevents a
    # single incidental edge from rescuing an otherwise fixed inner substring.
    if document_frequency > 0 and open_documents >= document_frequency:
        return math.inf
    if open_documents <= 0:
        return _entropy(neighbors)
    with_boundary = dict(neighbors)
    with_boundary["<boundary>"] = open_documents
    return _entropy(with_boundary)


__all__ = [
    "MinedDocument",
    "MinedTerm",
    "TermMiningParameters",
    "mine_terms",
    "weighted_log_odds_z",
]
