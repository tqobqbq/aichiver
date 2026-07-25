"""DB-free contrastive topic-term mining over readable page text.

The miner deliberately separates candidate discovery from queue selection.
Every positive-side candidate and explicitly tracked term receives a
reason-coded outcome; ``top_k`` only bounds the human-review queue and never
turns a statistically qualified pending term into negative evidence.

Candidate statistics are collected in two phases.  Positive documents first
discover candidates and apply the inexpensive document-frequency gates.
Background counts, split-PMI components and boundary neighbours are then kept
only for survivors (plus explicitly tracked pending terms), so a large
background corpus cannot make every incidental n-gram resident in memory.
"""

from __future__ import annotations

import hashlib
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Iterable, Literal

from webarchiver.scoring.lexical import (
    compact_grapheme_runs,
    grapheme_clusters,
    lexical_words,
    normalize_text,
    word_phrases,
)
from webarchiver.scoring.unicode_scripts import is_no_space_char


CandidateKind = Literal["word", "phrase", "no_space"]

SELECTED = "selected"
OUTSIDE_TOP_K = "outside_top_k"
NOT_OBSERVED = "not_observed"
CORPUS_NOT_READY = "corpus_not_ready"
INSUFFICIENT_POSITIVE_DOCUMENT_FREQUENCY = "insufficient_positive_document_frequency"
LOW_POSITIVE_DOCUMENT_RATE = "low_positive_document_rate"
HIGH_BACKGROUND_DOCUMENT_RATE = "high_background_document_rate"
LOW_DOCUMENT_RATE_LIFT = "low_document_rate_lift"
NONPOSITIVE_LOG_ODDS = "nonpositive_log_odds"
LOW_INTERNAL_COHESION = "low_internal_cohesion"
LOW_BOUNDARY_ENTROPY = "low_boundary_entropy"


@dataclass(frozen=True, slots=True)
class MinedDocument:
    text: str
    topic_score: int
    document_key: str

    def __post_init__(self) -> None:
        if not isinstance(self.document_key, str) or not self.document_key:
            raise ValueError("document_key must be a non-empty durable identity")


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
    min_phrase_words: int = 2
    max_phrase_words: int = 3
    min_grapheme_ngram: int = 2
    max_grapheme_ngram: int = 8
    min_boundary_entropy: float = 0.4
    min_internal_cohesion: float = 0.0
    fixed_fold_count: int = 3
    min_stable_folds: int = 2

    def __post_init__(self) -> None:
        if not 0 <= self.background_threshold < self.positive_threshold <= 100:
            raise ValueError(
                "term-mining thresholds must satisfy 0 <= background < positive <= 100"
            )
        if not 0 <= self.bootstrap_positive_threshold <= self.positive_threshold:
            raise ValueError(
                "bootstrap threshold must be between zero and the positive threshold"
            )
        if self.min_positive_doc_freq < 1 or self.top_k < 1:
            raise ValueError("document-frequency and output limits must be positive")
        if self.min_background_documents < 1:
            raise ValueError("minimum background documents must be positive")
        if not 0.0 <= self.min_positive_doc_rate <= 1.0:
            raise ValueError("minimum positive document rate must be between zero and one")
        if not 0.0 <= self.max_background_doc_rate <= 1.0:
            raise ValueError("maximum background document rate must be between zero and one")
        if self.min_document_rate_lift < 1.0:
            raise ValueError("minimum document-rate lift must be at least one")
        if self.prior_strength <= 0 or self.min_word_length < 1:
            raise ValueError("prior strength and minimum word length must be positive")
        if self.min_phrase_words < 2 or self.max_phrase_words < self.min_phrase_words:
            raise ValueError("word phrase bounds are invalid")
        if (
            self.min_grapheme_ngram < 1
            or self.max_grapheme_ngram < self.min_grapheme_ngram
        ):
            raise ValueError("grapheme n-gram bounds are invalid")
        if self.min_boundary_entropy < 0:
            raise ValueError("minimum boundary entropy cannot be negative")
        if not math.isfinite(self.min_internal_cohesion):
            raise ValueError("minimum internal cohesion must be finite")
        if self.fixed_fold_count < 2:
            raise ValueError("fixed fold count must be at least two")
        if not 1 <= self.min_stable_folds <= self.fixed_fold_count:
            raise ValueError("stable fold count must fit inside the fixed folds")


@dataclass(frozen=True, slots=True)
class MinedTerm:
    term: str
    kind: CandidateKind
    score: float
    positive_doc_freq: int
    background_doc_freq: int
    positive_occurrences: int
    background_occurrences: int
    boundary_entropy: float | None
    internal_cohesion: float | None
    positive_doc_rate: float
    background_doc_rate: float
    document_rate_lift: float
    qualified_fold_count: int
    eligible_fold_count: int
    fixed_fold_stable: bool


@dataclass(frozen=True, slots=True)
class TermMiningOutcome:
    term: str
    kind: CandidateKind | None
    reason: str
    qualified: bool
    selected: bool
    evidence: MinedTerm | None


@dataclass(frozen=True, slots=True)
class MiningReport:
    corpus_ready: bool
    positive_documents: int
    background_documents: int
    first_pass_candidate_count: int
    second_pass_candidate_count: int
    selected_terms: tuple[MinedTerm, ...]
    outcomes: tuple[TermMiningOutcome, ...]
    outcome_reason_counts: tuple[tuple[str, int], ...]

    def outcome_for(self, term: str) -> TermMiningOutcome | None:
        key = normalize_text(term)
        return next((outcome for outcome in self.outcomes if outcome.term == key), None)


@dataclass(slots=True)
class _Candidate:
    kind: CandidateKind
    positive_doc_freq: int = 0
    positive_occurrences: int = 0
    background_doc_freq: int = 0
    background_occurrences: int = 0
    positive_fold_doc_freq: dict[int, int] = field(
        default_factory=lambda: defaultdict(int)
    )
    background_fold_doc_freq: dict[int, int] = field(
        default_factory=lambda: defaultdict(int)
    )


@dataclass(slots=True)
class _BoundaryEvidence:
    left_neighbors: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    right_neighbors: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    left_open_documents: int = 0
    right_open_documents: int = 0


@dataclass(slots=True)
class _FirstPass:
    candidates: dict[str, _Candidate] = field(default_factory=dict)
    active_terms: set[str] = field(default_factory=set)
    candidate_count: int = 0
    word_sequence_occurrences: dict[str, int] = field(
        default_factory=lambda: defaultdict(int)
    )
    word_sequence_opportunities: dict[int, int] = field(
        default_factory=lambda: defaultdict(int)
    )
    no_space_sequence_occurrences: dict[str, int] = field(
        default_factory=lambda: defaultdict(int)
    )
    no_space_sequence_opportunities: dict[int, int] = field(
        default_factory=lambda: defaultdict(int)
    )
    positive_fold_documents: dict[int, int] = field(
        default_factory=lambda: defaultdict(int)
    )
    background_fold_documents: dict[int, int] = field(
        default_factory=lambda: defaultdict(int)
    )


def weighted_log_odds_z(
    *,
    positive_freq: float,
    background_freq: float,
    positive_total: float,
    background_total: float,
    prior: float,
) -> float:
    """Signed log-odds-ratio z-score with an informative Dirichlet prior."""

    a = positive_freq + prior
    b = background_freq + prior
    a_rest = positive_total - positive_freq + prior
    b_rest = background_total - background_freq + prior
    delta = math.log(a / a_rest) - math.log(b / b_rest)
    variance = 1.0 / a + 1.0 / a_rest + 1.0 / b + 1.0 / b_rest
    return delta / math.sqrt(variance)


def mine_term_report(
    documents: list[MinedDocument],
    params: TermMiningParameters,
    *,
    tracked_terms: Iterable[str] = (),
) -> MiningReport:
    """Return selected terms plus an auditable outcome for every candidate."""

    positive = [
        document
        for document in documents
        if document.topic_score >= params.positive_threshold
    ]
    background = [
        document
        for document in documents
        if document.topic_score < params.background_threshold
    ]
    tracked = tuple(
        sorted({normalize_text(term) for term in tracked_terms if normalize_text(term)})
    )
    corpus_ready = bool(positive) and len(background) >= params.min_background_documents
    if not corpus_ready:
        outcomes = tuple(
            TermMiningOutcome(
                term=term,
                kind=None,
                reason=CORPUS_NOT_READY,
                qualified=False,
                selected=False,
                evidence=None,
            )
            for term in tracked
        )
        return MiningReport(
            corpus_ready=False,
            positive_documents=len(positive),
            background_documents=len(background),
            first_pass_candidate_count=0,
            second_pass_candidate_count=0,
            selected_terms=(),
            outcomes=outcomes,
            outcome_reason_counts=((CORPUS_NOT_READY, len(outcomes)),) if outcomes else (),
        )

    first = _first_pass(
        positive,
        background,
        params,
        tracked_terms=set(tracked),
    )
    positive_total = float(len(positive))
    background_total = float(len(background))
    provisional: dict[str, tuple[MinedTerm, str | None]] = {}
    second_pass_terms: set[str] = set()

    for term in sorted(first.candidates):
        candidate = first.candidates[term]
        positive_doc_rate = candidate.positive_doc_freq / positive_total
        background_doc_rate = candidate.background_doc_freq / background_total
        document_rate_lift = (
            (candidate.positive_doc_freq + 0.5) / (positive_total + 1.0)
        ) / ((candidate.background_doc_freq + 0.5) / (background_total + 1.0))
        score = weighted_log_odds_z(
            positive_freq=float(candidate.positive_doc_freq),
            background_freq=float(candidate.background_doc_freq),
            positive_total=positive_total,
            background_total=background_total,
            prior=params.prior_strength,
        )
        cohesion = _internal_cohesion(term, candidate, first)
        qualified_folds, eligible_folds = _qualified_folds(candidate, first, params)
        evidence = MinedTerm(
            term=term,
            kind=candidate.kind,
            score=round(score, 6),
            positive_doc_freq=candidate.positive_doc_freq,
            background_doc_freq=candidate.background_doc_freq,
            positive_occurrences=candidate.positive_occurrences,
            background_occurrences=candidate.background_occurrences,
            boundary_entropy=math.inf if candidate.kind != "no_space" else None,
            internal_cohesion=(
                math.inf if candidate.kind == "word" else round(cohesion, 6)
            ),
            positive_doc_rate=round(positive_doc_rate, 6),
            background_doc_rate=round(background_doc_rate, 6),
            document_rate_lift=round(document_rate_lift, 6),
            qualified_fold_count=qualified_folds,
            eligible_fold_count=eligible_folds,
            fixed_fold_stable=(
                eligible_folds >= params.min_stable_folds
                and qualified_folds >= params.min_stable_folds
            ),
        )
        reason = _first_pass_rejection_reason(evidence, params)
        provisional[term] = (evidence, reason)
        if reason is None and candidate.kind == "no_space":
            second_pass_terms.add(term)

    boundaries = _second_pass_boundaries(positive, second_pass_terms, params)
    qualified: list[MinedTerm] = []
    for term, (evidence, reason) in provisional.items():
        if reason is not None:
            continue
        if evidence.kind == "no_space":
            entropy = _min_boundary_entropy(
                boundaries.get(term, _BoundaryEvidence()),
                document_frequency=evidence.positive_doc_freq,
            )
            evidence = _replace_boundary_entropy(evidence, entropy)
            provisional[term] = (evidence, None)
            if entropy < params.min_boundary_entropy:
                provisional[term] = (evidence, LOW_BOUNDARY_ENTROPY)
                continue
        qualified.append(evidence)

    qualified.sort(
        key=lambda term: (
            -term.score,
            -term.document_rate_lift,
            _kind_rank(term.kind),
            -_finite_or_zero(term.internal_cohesion),
            term.term,
        )
    )
    selected_terms = tuple(qualified[: params.top_k])
    selected_keys = {term.term for term in selected_terms}
    qualified_keys = {term.term for term in qualified}
    outcomes: dict[str, TermMiningOutcome] = {}
    for term, (evidence, rejection_reason) in provisional.items():
        if term in qualified_keys:
            selected = term in selected_keys
            outcomes[term] = TermMiningOutcome(
                term=term,
                kind=evidence.kind,
                reason=SELECTED if selected else OUTSIDE_TOP_K,
                qualified=True,
                selected=selected,
                evidence=evidence,
            )
        else:
            outcomes[term] = TermMiningOutcome(
                term=term,
                kind=evidence.kind,
                reason=rejection_reason or LOW_BOUNDARY_ENTROPY,
                qualified=False,
                selected=False,
                evidence=evidence,
            )
    for term in tracked:
        outcomes.setdefault(
            term,
            TermMiningOutcome(
                term=term,
                kind=None,
                reason=NOT_OBSERVED,
                qualified=False,
                selected=False,
                evidence=None,
            ),
        )
    ordered_outcomes = tuple(outcomes[term] for term in sorted(outcomes))
    reasons = Counter(outcome.reason for outcome in ordered_outcomes)
    return MiningReport(
        corpus_ready=True,
        positive_documents=len(positive),
        background_documents=len(background),
        first_pass_candidate_count=first.candidate_count,
        second_pass_candidate_count=len(second_pass_terms),
        selected_terms=selected_terms,
        outcomes=ordered_outcomes,
        outcome_reason_counts=tuple(sorted(reasons.items())),
    )


def mine_terms(
    documents: list[MinedDocument],
    params: TermMiningParameters,
) -> list[MinedTerm]:
    """Return the bounded review-queue projection of :func:`mine_term_report`."""

    return list(mine_term_report(documents, params).selected_terms)


def _first_pass(
    positive: list[MinedDocument],
    background: list[MinedDocument],
    params: TermMiningParameters,
    *,
    tracked_terms: set[str],
) -> _FirstPass:
    result = _FirstPass()
    _accumulate_documents(
        positive,
        params,
        result,
        positive_side=True,
        tracked_terms=tracked_terms,
    )
    positive_total = len(positive)
    result.active_terms = {
        term
        for term, candidate in result.candidates.items()
        if term in tracked_terms
        or (
            candidate.positive_doc_freq >= params.min_positive_doc_freq
            and candidate.positive_doc_freq / positive_total
            >= params.min_positive_doc_rate
        )
    }
    result.active_terms.update(tracked_terms)
    _accumulate_documents(
        background,
        params,
        result,
        positive_side=False,
        tracked_terms=tracked_terms,
    )
    _accumulate_cohesion_sequences(positive, params, result)
    result.candidate_count = len(result.candidates)
    return result


def _accumulate_documents(
    documents: list[MinedDocument],
    params: TermMiningParameters,
    result: _FirstPass,
    *,
    positive_side: bool,
    tracked_terms: set[str],
) -> None:
    for document in documents:
        fold = _document_fold(document, params.fixed_fold_count)
        fold_totals = (
            result.positive_fold_documents
            if positive_side
            else result.background_fold_documents
        )
        fold_totals[fold] += 1
        seen: set[str] = set()
        for term, kind in _document_candidates(document.text, params):
            candidate = result.candidates.get(term)
            if candidate is None:
                if not positive_side and term not in tracked_terms:
                    continue
                candidate = _Candidate(kind=kind)
                result.candidates[term] = candidate
            if not positive_side and term not in result.active_terms:
                continue
            if positive_side:
                candidate.positive_occurrences += 1
                if term not in seen:
                    candidate.positive_doc_freq += 1
                    candidate.positive_fold_doc_freq[fold] += 1
            else:
                candidate.background_occurrences += 1
                if term not in seen:
                    candidate.background_doc_freq += 1
                    candidate.background_fold_doc_freq[fold] += 1
            seen.add(term)


def _document_candidates(text: str, params: TermMiningParameters):
    words = lexical_words(text)
    for word in words:
        if word.no_space:
            continue
        if len(grapheme_clusters(word.value)) >= params.min_word_length:
            yield word.value, "word"
    for phrase in word_phrases(
        text,
        min_words=params.min_phrase_words,
        max_words=params.max_phrase_words,
    ):
        yield phrase, "phrase"
    for word in compact_grapheme_runs(text):
        if not word.no_space:
            continue
        clusters = grapheme_clusters(word.value)
        for size in range(params.min_grapheme_ngram, params.max_grapheme_ngram + 1):
            if len(clusters) < size:
                break
            for start in range(len(clusters) - size + 1):
                gram = "".join(clusters[start : start + size])
                if _clusters_have_no_space(clusters[start : start + size]):
                    yield gram, "no_space"


def _accumulate_cohesion_sequences(
    documents: list[MinedDocument],
    params: TermMiningParameters,
    result: _FirstPass,
) -> None:
    needed_words, needed_no_space = _cohesion_components(result)
    for document in documents:
        words = lexical_words(document.text)
        result.word_sequence_opportunities[1] += len(words)
        for word in words:
            if word.value in needed_words:
                result.word_sequence_occurrences[word.value] += 1
        for size in range(2, params.max_phrase_words + 1):
            phrases = word_phrases(document.text, min_words=size, max_words=size)
            result.word_sequence_opportunities[size] += len(phrases)
            for phrase in phrases:
                if phrase in needed_words:
                    result.word_sequence_occurrences[phrase] += 1
        for word in compact_grapheme_runs(document.text):
            if not word.no_space:
                continue
            clusters = grapheme_clusters(word.value)
            for size in range(1, params.max_grapheme_ngram + 1):
                if len(clusters) < size:
                    break
                result.no_space_sequence_opportunities[size] += (
                    len(clusters) - size + 1
                )
                for start in range(len(clusters) - size + 1):
                    gram = "".join(clusters[start : start + size])
                    if gram in needed_no_space:
                        result.no_space_sequence_occurrences[gram] += 1


def _cohesion_components(first: _FirstPass) -> tuple[set[str], set[str]]:
    word_components: set[str] = set()
    no_space_components: set[str] = set()
    for term in first.active_terms:
        candidate = first.candidates.get(term)
        if candidate is None or candidate.kind == "word":
            continue
        if candidate.kind == "phrase":
            parts = term.split(" ")
            target = word_components
            joiner = " "
        else:
            parts = grapheme_clusters(term)
            target = no_space_components
            joiner = ""
        target.add(term)
        for index in range(1, len(parts)):
            target.add(joiner.join(parts[:index]))
            target.add(joiner.join(parts[index:]))
    return word_components, no_space_components


def _internal_cohesion(term: str, candidate: _Candidate, first: _FirstPass) -> float:
    if candidate.kind == "word":
        return math.inf
    if candidate.kind == "phrase":
        parts = term.split(" ")
        counts = first.word_sequence_occurrences
        opportunities = first.word_sequence_opportunities
        splits = (
            (
                " ".join(parts[:index]),
                " ".join(parts[index:]),
                index,
                len(parts) - index,
            )
            for index in range(1, len(parts))
        )
    else:
        parts = grapheme_clusters(term)
        counts = first.no_space_sequence_occurrences
        opportunities = first.no_space_sequence_opportunities
        splits = (
            (
                "".join(parts[:index]),
                "".join(parts[index:]),
                index,
                len(parts) - index,
            )
            for index in range(1, len(parts))
        )
    values = [
        _split_pmi(
            term_count=candidate.positive_occurrences,
            left_count=counts.get(left, 0),
            right_count=counts.get(right, 0),
            term_opportunities=opportunities.get(len(parts), 0),
            left_opportunities=opportunities.get(left_size, 0),
            right_opportunities=opportunities.get(right_size, 0),
        )
        for left, right, left_size, right_size in splits
    ]
    return min(values) if values else -math.inf


def _split_pmi(
    *,
    term_count: int,
    left_count: int,
    right_count: int,
    term_opportunities: int,
    left_opportunities: int,
    right_opportunities: int,
) -> float:
    if min(
        term_count,
        left_count,
        right_count,
        term_opportunities,
        left_opportunities,
        right_opportunities,
    ) <= 0:
        return -math.inf
    return math.log2(
        (term_count / term_opportunities)
        / ((left_count / left_opportunities) * (right_count / right_opportunities))
    )


def _first_pass_rejection_reason(
    evidence: MinedTerm,
    params: TermMiningParameters,
) -> str | None:
    if evidence.positive_doc_freq < params.min_positive_doc_freq:
        return INSUFFICIENT_POSITIVE_DOCUMENT_FREQUENCY
    if evidence.positive_doc_rate < params.min_positive_doc_rate:
        return LOW_POSITIVE_DOCUMENT_RATE
    if evidence.background_doc_rate > params.max_background_doc_rate:
        return HIGH_BACKGROUND_DOCUMENT_RATE
    if evidence.document_rate_lift < params.min_document_rate_lift:
        return LOW_DOCUMENT_RATE_LIFT
    if evidence.score <= 0.0:
        return NONPOSITIVE_LOG_ODDS
    if (
        evidence.kind != "word"
        and _finite_or_negative_infinity(evidence.internal_cohesion)
        < params.min_internal_cohesion
    ):
        return LOW_INTERNAL_COHESION
    return None


def _qualified_folds(
    candidate: _Candidate,
    first: _FirstPass,
    params: TermMiningParameters,
) -> tuple[int, int]:
    qualified = 0
    eligible = 0
    for fold in range(params.fixed_fold_count):
        positive_total = first.positive_fold_documents.get(fold, 0)
        background_total = first.background_fold_documents.get(fold, 0)
        if (
            positive_total < params.min_positive_doc_freq
            or background_total < params.min_background_documents
        ):
            continue
        eligible += 1
        positive_freq = candidate.positive_fold_doc_freq.get(fold, 0)
        background_freq = candidate.background_fold_doc_freq.get(fold, 0)
        positive_rate = positive_freq / positive_total
        background_rate = background_freq / background_total
        lift = ((positive_freq + 0.5) / (positive_total + 1.0)) / (
            (background_freq + 0.5) / (background_total + 1.0)
        )
        if (
            positive_freq >= params.min_positive_doc_freq
            and positive_rate >= params.min_positive_doc_rate
            and background_rate <= params.max_background_doc_rate
            and lift >= params.min_document_rate_lift
        ):
            qualified += 1
    return qualified, eligible


def _second_pass_boundaries(
    positive: list[MinedDocument],
    surviving_terms: set[str],
    params: TermMiningParameters,
) -> dict[str, _BoundaryEvidence]:
    evidence = {term: _BoundaryEvidence() for term in surviving_terms}
    if not surviving_terms:
        return evidence
    for document in positive:
        seen_left_neighbors: set[tuple[str, str]] = set()
        seen_right_neighbors: set[tuple[str, str]] = set()
        seen_left_boundaries: set[str] = set()
        seen_right_boundaries: set[str] = set()
        for word in compact_grapheme_runs(document.text):
            if not word.no_space:
                continue
            clusters = grapheme_clusters(word.value)
            for size in range(
                params.min_grapheme_ngram,
                params.max_grapheme_ngram + 1,
            ):
                if len(clusters) < size:
                    break
                for start in range(len(clusters) - size + 1):
                    term = "".join(clusters[start : start + size])
                    if term not in surviving_terms:
                        continue
                    left = clusters[start - 1] if start > 0 else ""
                    right_index = start + size
                    right = clusters[right_index] if right_index < len(clusters) else ""
                    item = evidence[term]
                    if left:
                        if (term, left) not in seen_left_neighbors:
                            item.left_neighbors[left] += 1
                            seen_left_neighbors.add((term, left))
                    elif term not in seen_left_boundaries:
                        item.left_open_documents += 1
                        seen_left_boundaries.add(term)
                    if right:
                        if (term, right) not in seen_right_neighbors:
                            item.right_neighbors[right] += 1
                            seen_right_neighbors.add((term, right))
                    elif term not in seen_right_boundaries:
                        item.right_open_documents += 1
                        seen_right_boundaries.add(term)
    return evidence


def _min_boundary_entropy(
    evidence: _BoundaryEvidence,
    *,
    document_frequency: int,
) -> float:
    return min(
        _side_boundary_entropy(
            evidence.left_neighbors,
            open_documents=evidence.left_open_documents,
            document_frequency=document_frequency,
        ),
        _side_boundary_entropy(
            evidence.right_neighbors,
            open_documents=evidence.right_open_documents,
            document_frequency=document_frequency,
        ),
    )


def _side_boundary_entropy(
    neighbors: dict[str, int],
    *,
    open_documents: int,
    document_frequency: int,
) -> float:
    if document_frequency > 0 and open_documents >= document_frequency:
        return math.inf
    if open_documents <= 0:
        return _entropy(neighbors)
    with_boundary = dict(neighbors)
    with_boundary["<boundary>"] = open_documents
    return _entropy(with_boundary)


def _entropy(counts: dict[str, int]) -> float:
    total = sum(counts.values())
    if total <= 0:
        return 0.0
    return -sum(
        (value / total) * math.log2(value / total)
        for value in counts.values()
    )


def _document_fold(document: MinedDocument, fold_count: int) -> int:
    digest = hashlib.sha256(document.document_key.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % fold_count


def _replace_boundary_entropy(term: MinedTerm, value: float) -> MinedTerm:
    return MinedTerm(
        term=term.term,
        kind=term.kind,
        score=term.score,
        positive_doc_freq=term.positive_doc_freq,
        background_doc_freq=term.background_doc_freq,
        positive_occurrences=term.positive_occurrences,
        background_occurrences=term.background_occurrences,
        boundary_entropy=round(value, 4),
        internal_cohesion=term.internal_cohesion,
        positive_doc_rate=term.positive_doc_rate,
        background_doc_rate=term.background_doc_rate,
        document_rate_lift=term.document_rate_lift,
        qualified_fold_count=term.qualified_fold_count,
        eligible_fold_count=term.eligible_fold_count,
        fixed_fold_stable=term.fixed_fold_stable,
    )


def _finite_or_zero(value: float | None) -> float:
    return value if value is not None and math.isfinite(value) else 0.0


def _clusters_have_no_space(clusters: Iterable[str]) -> bool:
    return any(is_no_space_char(char) for cluster in clusters for char in cluster)


def _finite_or_negative_infinity(value: float | None) -> float:
    return value if value is not None else -math.inf


def _kind_rank(kind: CandidateKind) -> int:
    # When statistical evidence is exactly tied, retain the more atomic and
    # reusable representation before adding a phrase built from the same words.
    return {"word": 0, "no_space": 1, "phrase": 2}[kind]


__all__ = [
    "CORPUS_NOT_READY",
    "MinedDocument",
    "MinedTerm",
    "MiningReport",
    "NOT_OBSERVED",
    "OUTSIDE_TOP_K",
    "SELECTED",
    "TermMiningOutcome",
    "TermMiningParameters",
    "mine_term_report",
    "mine_terms",
    "weighted_log_odds_z",
]
