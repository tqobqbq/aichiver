"""Bounded, forward-only word learning from transient fast-feedback text.

Only aggregate word, boundary and local co-occurrence statistics survive an
observation. Direct association and one-step propagated association are kept
separate: borrowed evidence never becomes another observation or label.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field

import regex

from aichiver.extract.primitives.lexical import grapheme_spans, lexical_words, normalize_text, term_occurrence_spans
from aichiver.learning.topic.term_tokens import MAX_TERM_BYTES, MAX_TERM_CODEPOINTS, tokenize_text


Probabilities = tuple[float, float, float]
_ZERO: Probabilities = (0.0, 0.0, 0.0)
_CONTENT = regex.compile(r"[\p{L}\p{N}]")
_PAYLOAD_VERSION = 1


@dataclass(frozen=True, slots=True)
class LexiconParameters:
    candidate_limit: int = 8_192
    candidate_bytes: int = 2 * 1_024 * 1_024
    active_limit: int = 4_096
    active_bytes: int = 128 * 1_024
    decision_limit: int = 512
    decision_bytes: int = 64 * 1_024
    neighbors_per_term: int = 8
    boundaries_per_term: int = 8
    max_observation_chars: int = 8_192
    max_observation_terms: int = 512
    max_occurrences: int = 65_536
    half_life_observations: float = 512.0
    prune_support: float = 0.25
    enter_support: float = 3.0
    exit_support: float = 1.5
    min_cohesion: float = 0.15
    soft_weight: float = 0.2
    propagation_weight: float = 0.35
    initial_fusion_weight: float = 0.15
    max_fusion_weight: float = 0.5
    fusion_learning_rate: float = 0.05

    def __post_init__(self) -> None:
        for name in (
            "candidate_limit", "candidate_bytes", "decision_limit", "decision_bytes",
            "neighbors_per_term", "boundaries_per_term", "max_observation_chars",
            "max_observation_terms", "max_occurrences",
        ):
            if not isinstance(getattr(self, name), int) or getattr(self, name) <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if min(self.active_limit, self.active_bytes) < 0:
            raise ValueError("active capacity cannot be negative")
        if not 0 < self.prune_support < self.exit_support < self.enter_support:
            raise ValueError("support thresholds must satisfy prune < exit < enter")
        if not math.isfinite(self.half_life_observations) or self.half_life_observations <= 0:
            raise ValueError("half life must be positive")
        for name in ("min_cohesion", "soft_weight", "propagation_weight"):
            if not 0 <= getattr(self, name) <= 1:
                raise ValueError(f"{name} must be in 0..1")
        if not 0 <= self.initial_fusion_weight <= self.max_fusion_weight <= 1:
            raise ValueError("invalid fusion weight bounds")
        if not 0 < self.fusion_learning_rate <= 1:
            raise ValueError("invalid fusion learning rate")


@dataclass(slots=True)
class _Term:
    support: float = 0.0
    occurrences: float = 0.0
    word_support: float = 0.0
    soft: Probabilities = _ZERO
    labeled: Probabilities = _ZERO
    start_soft: Probabilities = _ZERO
    start_labeled: Probabilities = _ZERO
    left: dict[str, float] = field(default_factory=dict)
    right: dict[str, float] = field(default_factory=dict)
    neighbors: dict[str, float] = field(default_factory=dict)
    split: tuple[str, str] | None = None
    active: bool = False


@dataclass(frozen=True, slots=True)
class LexiconPrediction:
    """A transient served prediction, sufficient for online fusion feedback."""

    base_probabilities: Probabilities
    probabilities: Probabilities
    lexical_score: float
    fusion_weight: float


@dataclass(slots=True)
class _Observation:
    count: int = 0
    word: bool = False
    left: set[str] = field(default_factory=set)
    right: set[str] = field(default_factory=set)
    split: tuple[str, str] | None = None
    position: int = 0


class StreamingLexicon:
    """Exact term identities, finite state, no document or sample history."""

    def __init__(
        self,
        parameters: LexiconParameters | None = None,
        *,
        anchor_scores: Mapping[str, float] | None = None,
    ) -> None:
        self.parameters = parameters or LexiconParameters()
        self.anchors = {
            _term(term): max(-2.0, min(2.0, _finite(score)))
            for term, score in (anchor_scores or {}).items()
        }
        if len(self.anchors) > 4_096 or _text_bytes(self.anchors) > 128 * 1_024:
            raise ValueError("anchor vocabulary exceeds its bound")
        self.terms: dict[str, _Term] = {}
        self.decisions: dict[str, str] = {}
        self.soft_exposure: Probabilities = _ZERO
        self.labeled_exposure: Probabilities = _ZERO
        self.observations = 0
        self.fusion_weight = self.parameters.initial_fusion_weight
        self.fusion_feedback_count = 0
        self.fusion_feedback_weight = 0.0
        self.base_error_sum = 0.0
        self.fused_error_sum = 0.0
        self._active_cache: tuple[str, ...] = ()
        self._scores_cache: tuple[tuple[str, float], ...] | None = None
        self._score_lookup: dict[str, float] = {}

    def observe(
        self,
        text: str,
        probabilities: Probabilities,
        *,
        labeled: bool = False,
        weight: float = 1.0,
    ) -> None:
        """Consume one fast observation; never call this for ordinary captures.

        probabilities must be the pre-update base prediction, or the independent
        target when labeled=True. A page contributes at most one support unit
        and three occurrences per term, regardless of its repeated navigation.
        """

        probabilities = _probabilities(probabilities)
        weight = _weight(weight)
        observed = self._extract(text)
        if not observed:
            return
        self._decay()
        before_soft, before_labeled = self.soft_exposure, self.labeled_exposure
        amount = weight * (1.0 if labeled else self.parameters.soft_weight)
        masses = _scale(probabilities, amount)
        if labeled:
            self.labeled_exposure = _add(self.labeled_exposure, masses)
        else:
            self.soft_exposure = _add(self.soft_exposure, masses)
        self.observations += 1

        for term, observation in observed.items():
            if self.decisions.get(term) == "veto":
                continue
            state = self.terms.setdefault(
                term, _Term(start_soft=before_soft, start_labeled=before_labeled),
            )
            state.support += 1.0
            state.occurrences += min(3, observation.count)
            state.word_support += float(observation.word)
            state.split = observation.split or state.split
            if labeled:
                state.labeled = _add(state.labeled, masses)
            else:
                state.soft = _add(state.soft, masses)
            for side in ("left", "right"):
                counts = getattr(state, side)
                for boundary in sorted(getattr(observation, side)):
                    counts[boundary] = counts.get(boundary, 0.0) + 1.0
                _trim_counts(counts, self.parameters.boundaries_per_term)

        # Local neighbors, using one representative position per term. Each
        # directed pair is counted once per observation, never once per repeat.
        ordered = sorted(
            ((term, item.position) for term, item in observed.items() if term in self.terms),
            key=lambda item: (item[1], item[0]),
        )
        for index, (term, position) in enumerate(ordered):
            state = self.terms[term]
            for other, other_position in ordered[max(0, index - 4):index + 5]:
                if other == term or abs(position - other_position) > 96:
                    continue
                if term in other or other in term:
                    continue
                state.neighbors[other] = state.neighbors.get(other, 0.0) + 1.0
            _trim_counts(state.neighbors, self.parameters.neighbors_per_term)
        self._prune()
        self._select_active()

    def active_terms(self) -> tuple[str, ...]:
        return self._active_cache

    def direct_scores(self) -> dict[str, float]:
        scores = dict(self.anchors)
        for term, state in self.terms.items():
            soft = _association(state.soft, _subtract(self.soft_exposure, state.start_soft))
            labeled = _association(state.labeled, _subtract(self.labeled_exposure, state.start_labeled))
            independent = sum(state.labeled) / (sum(state.labeled) + 3.0)
            scores[term] = scores.get(term, (
                independent * labeled + (1.0 - independent) * 0.5 * soft
            ))
        return scores

    def scores(self) -> tuple[tuple[str, float], ...]:
        """One step only: every neighbor reads the same direct-score snapshot."""

        if self._scores_cache is not None:
            return self._scores_cache
        direct = self.direct_scores()
        result = []
        for term in self.active_terms():
            state = self.terms[term]
            numerator = denominator = 0.0
            for neighbor, support in state.neighbors.items():
                if support < 2.0 or neighbor not in direct:
                    continue
                neighbor_state = self.terms.get(neighbor)
                reliability = (
                    1.0 if neighbor in self.anchors else
                    neighbor_state.support / (neighbor_state.support + 3.0)
                )
                association_weight = min(support, state.support) * reliability
                numerator += association_weight * direct[neighbor]
                denominator += association_weight
            propagated = numerator / (3.0 + denominator)
            result.append((term, _clip(direct.get(term, 0.0) + self.parameters.propagation_weight * propagated, 3.0)))
        self._scores_cache = tuple(result)
        self._score_lookup = dict(result)
        return self._scores_cache

    def fuse(self, probabilities: Probabilities, text: str) -> LexiconPrediction:
        matched = {span.term for span in term_occurrence_spans(text, self.active_terms())}
        return self.fuse_terms(probabilities, matched)

    def fuse_terms(self, probabilities: Probabilities, terms: Iterable[str]) -> LexiconPrediction:
        base = _probabilities(probabilities)
        self.scores()
        scores = self._score_lookup
        values = sorted(
            (scores[term] for term in set(terms) if term in scores),
            key=lambda value: (-abs(value), value),
        )[:4]
        lexical_score = _clip(sum(values) / max(1, len(values)), 2.0)
        related = base[0] + base[1]
        if not lexical_score or related <= 0.0 or related >= 1.0:
            final = base
        else:
            adjusted = _sigmoid(math.log(related / (1.0 - related)) + self.fusion_weight * lexical_score)
            final = (adjusted * base[0] / related, adjusted * base[1] / related, 1.0 - adjusted)
        return LexiconPrediction(base, final, lexical_score, self.fusion_weight)

    def update_fusion(
        self, prediction: LexiconPrediction, target: Probabilities, *, weight: float = 1.0,
    ) -> None:
        """Only independent feedback may calibrate the served fusion."""

        target = _probabilities(target)
        weight = _weight(weight)
        if not weight:
            return
        expected = target[0] + target[1]
        served = prediction.probabilities[0] + prediction.probabilities[1]
        base = prediction.base_probabilities[0] + prediction.base_probabilities[1]
        self.base_error_sum += weight * (base - expected) ** 2
        self.fused_error_sum += weight * (served - expected) ** 2
        self.fusion_feedback_count += 1
        self.fusion_feedback_weight += weight
        gradient = (served - expected) * prediction.lexical_score
        self.fusion_weight = max(0.0, min(
            self.parameters.max_fusion_weight,
            self.fusion_weight - self.parameters.fusion_learning_rate * weight * gradient,
        ))

    def review(self, term: str, decision: str) -> None:
        term = _term(term)
        if decision not in {"pin", "veto", "clear"}:
            raise ValueError("decision must be pin, veto or clear")
        if term in self.anchors:
            raise ValueError("edit the topic profile to change a fixed topic term")
        updated = dict(self.decisions)
        if decision == "clear":
            updated.pop(term, None)
        else:
            updated[term] = decision
        if len(updated) > self.parameters.decision_limit or _text_bytes(updated) > self.parameters.decision_bytes:
            raise ValueError("manual word decisions exceed their capacity; clear an existing decision")
        pinned = [item for item, value in updated.items() if value == "pin"]
        if len(pinned) > self.parameters.active_limit or _text_bytes(pinned) > self.parameters.active_bytes:
            raise ValueError("pinned vocabulary exceeds active capacity")
        if len(pinned) > self.parameters.candidate_limit or sum(len(item.encode("utf-8")) + 128 for item in pinned) > self.parameters.candidate_bytes:
            raise ValueError("pinned vocabulary exceeds word pool capacity")
        self.decisions = updated
        if decision == "veto":
            self.terms.pop(term, None)
        elif decision == "pin":
            self.terms.setdefault(term, _Term(
                start_soft=self.soft_exposure, start_labeled=self.labeled_exposure,
            ))
        self._prune()
        self._select_active()

    def candidates(self, limit: int = 50) -> list[dict[str, object]]:
        direct = self.direct_scores()
        scores = dict(self.scores())
        rows = []
        for term in set(self.terms) | set(self.decisions):
            state = self.terms.get(term, _Term())
            decision = self.decisions.get(term)
            rows.append({
                "term": term,
                "status": decision or ("active" if state.active else "candidate"),
                "support": state.support,
                "occurrences": state.occurrences,
                "independent_support": sum(state.labeled),
                "soft_support": sum(state.soft),
                "cohesion": self._cohesion(term, state),
                "boundary_entropy": min(_entropy(state.left), _entropy(state.right)),
                "direct_score": direct.get(term, 0.0),
                "score": scores.get(term, direct.get(term, 0.0)),
            })
        rows.sort(key=lambda row: (
            row["status"] not in {"pin", "veto"}, -float(row["support"]), str(row["term"]),
        ))
        return rows[:max(0, min(int(limit), 1_000))]

    def to_payload(self) -> dict[str, object]:
        return {
            "version": _PAYLOAD_VERSION,
            "parameters": asdict(self.parameters),
            "anchors": dict(sorted(self.anchors.items())),
            "terms": {term: asdict(state) for term, state in sorted(self.terms.items())},
            "decisions": dict(sorted(self.decisions.items())),
            "soft_exposure": self.soft_exposure,
            "labeled_exposure": self.labeled_exposure,
            "observations": self.observations,
            "fusion_weight": self.fusion_weight,
            "fusion_feedback_count": self.fusion_feedback_count,
            "fusion_feedback_weight": self.fusion_feedback_weight,
            "base_error_sum": self.base_error_sum,
            "fused_error_sum": self.fused_error_sum,
        }

    def status_snapshot(self) -> dict[str, object]:
        """Bounded aggregate health metrics; byte accounting is not heap RSS."""
        active = self.active_terms()
        weight = self.fusion_feedback_weight
        return {
            "observations": self.observations,
            "candidate_count": len(self.terms),
            "candidate_bytes": self._state_bytes(),
            "candidate_limit": self.parameters.candidate_limit,
            "candidate_bytes_limit": self.parameters.candidate_bytes,
            "active_count": len(active),
            "active_bytes": _text_bytes(active),
            "active_limit": self.parameters.active_limit,
            "active_bytes_limit": self.parameters.active_bytes,
            "decision_count": len(self.decisions),
            "decision_bytes": _text_bytes(self.decisions),
            "decision_limit": self.parameters.decision_limit,
            "decision_bytes_limit": self.parameters.decision_bytes,
            "soft_exposure": self.soft_exposure,
            "independent_exposure": self.labeled_exposure,
            "fusion_weight": self.fusion_weight,
            "fusion_feedback_count": self.fusion_feedback_count,
            "fusion_feedback_weight": weight,
            "base_related_brier": self.base_error_sum / weight if weight else None,
            "fused_related_brier": self.fused_error_sum / weight if weight else None,
            "bytes_kind": "encoded-state-accounting",
        }

    @classmethod
    def from_payload(cls, payload: Mapping[str, object]) -> StreamingLexicon:
        if payload["version"] != _PAYLOAD_VERSION:
            raise ValueError("unsupported streaming lexicon checkpoint")
        result = cls(LexiconParameters(**payload["parameters"]), anchor_scores=payload["anchors"])
        for name in ("soft_exposure", "labeled_exposure"):
            setattr(result, name, _masses(payload[name]))
        for name in ("observations", "fusion_feedback_count"):
            value = payload[name]
            if not isinstance(value, int) or value < 0:
                raise ValueError(f"invalid {name}")
            setattr(result, name, value)
        for name in ("fusion_weight", "fusion_feedback_weight", "base_error_sum", "fused_error_sum"):
            value = _finite(payload[name])
            if value < 0:
                raise ValueError(f"invalid {name}")
            setattr(result, name, value)
        if result.fusion_weight > result.parameters.max_fusion_weight:
            raise ValueError("invalid fusion weight")
        decisions = {_term(term): decision for term, decision in payload["decisions"].items()}
        if any(decision not in {"pin", "veto"} for decision in decisions.values()):
            raise ValueError("invalid manual word decision")
        if len(decisions) > result.parameters.decision_limit or _text_bytes(decisions) > result.parameters.decision_bytes:
            raise ValueError("manual decisions exceed capacity")
        result.decisions = decisions
        for term, raw in payload["terms"].items():
            term = _term(term)
            state = _Term(**raw)
            for name in ("support", "occurrences", "word_support"):
                value = _finite(getattr(state, name))
                if value < 0:
                    raise ValueError("negative word support")
                setattr(state, name, value)
            for name in ("soft", "labeled", "start_soft", "start_labeled"):
                setattr(state, name, _masses(getattr(state, name)))
            if state.split is not None:
                state.split = tuple(_term(item) for item in state.split)
                if len(state.split) != 2:
                    raise ValueError("invalid word split")
            for name, bound in (("left", result.parameters.boundaries_per_term), ("right", result.parameters.boundaries_per_term), ("neighbors", result.parameters.neighbors_per_term)):
                values = getattr(state, name)
                if len(values) > bound or any(not isinstance(key, str) or len(key.encode("utf-8")) > MAX_TERM_BYTES for key in values):
                    raise ValueError("word relation exceeds capacity")
                setattr(state, name, {key: _weight(value) for key, value in values.items()})
            result.terms[term] = state
        if len(result.terms) > result.parameters.candidate_limit or result._state_bytes() > result.parameters.candidate_bytes:
            raise ValueError("word pool exceeds capacity")
        if any(term in result.terms for term, decision in decisions.items() if decision == "veto"):
            raise ValueError("vetoed word exists in word pool")
        result._select_active()
        return result

    def _extract(self, text: str) -> dict[str, _Observation]:
        text = _bounded_text(normalize_text(text, preserve_newlines=True), self.parameters.max_observation_chars)
        if not text:
            return {}
        words = lexical_words(text, preserve_newlines=True)
        spans = {(word.start, word.end) for word in words}
        word_ends = sorted({word.end for word in words})
        # Occurrence clocks and boundary offsets must use the tokenizer's ICU
        # graphemes; regex may implement a different Unicode segmentation version.
        graphemes = tuple(grapheme_spans(text))
        units = [end for start, end in graphemes if _CONTENT.search(text[start:end])]
        left_edges = {end: text[start:end] for start, end in graphemes}
        right_edges = {start: text[start:end] for start, end in graphemes}
        observed: dict[str, _Observation] = {}
        # Common ICU words enter first; the candidate budget then has room for
        # unknown original spans. Both paths retain exact strings and offsets.
        for word in _spread(words, self.parameters.max_observation_terms // 2):
            if len(word.value) <= MAX_TERM_CODEPOINTS and len(word.value.encode("utf-8")) <= MAX_TERM_BYTES:
                item = observed.setdefault(word.value, _Observation(word=True, position=word.start))
                item.count += 1
                item.left.add(left_edges.get(word.start - int(text[word.start - 1:word.start] == " "), "^"))
                item.right.add(right_edges.get(word.end + int(text[word.end:word.end + 1] == " "), "$"))
        base_terms = set(observed)
        remaining = self.parameters.max_observation_terms - len(observed)
        targets = (2, 3, 4, 6, 8, 12)[:remaining]
        position_slots = max(1, remaining // max(1, len(targets)))
        representatives: dict[tuple[int, int], tuple[tuple[float, int, str], str]] = {}
        tokenized = tokenize_text(text, tracked_terms=self.anchors)
        stride = max(1, math.ceil(tokenized.units * 32 / self.parameters.max_occurrences))
        for index, occurrence in enumerate(tokenized.occurrences):
            if not targets:
                break
            if index % stride and occurrence.end_unit != tokenized.units:
                continue
            if occurrence.term in base_terms:
                continue
            end = units[occurrence.end_unit - 1]
            size = occurrence.end_unit - bisect_right(units, end - len(occurrence.term))
            length_slot = min(range(len(targets)), key=lambda index: abs(size - targets[index]))
            position_slot = round((occurrence.end_unit - 1) * (position_slots - 1) / max(1, tokenized.units - 1))
            center = 1 + position_slot * (tokenized.units - 1) / max(1, position_slots - 1)
            priority = (abs(occurrence.end_unit - center), abs(size - targets[length_slot]), occurrence.term)
            slot = (position_slot, length_slot)
            previous = representatives.get(slot)
            if previous is None or priority < previous[0]:
                representatives[slot] = (priority, occurrence.term)
        selected = base_terms | {term for _, term in representatives.values()}
        # Count only the bounded, position/length-balanced selection. A second
        # lazy pass recovers its real occurrences and boundaries without a
        # document contribution ledger or an unbounded candidate map.
        for occurrence in tokenized.occurrences:
            term = occurrence.term
            if term not in selected:
                continue
            end = units[occurrence.end_unit - 1]
            start = end - len(term)
            item = observed.setdefault(term, _Observation(position=start))
            if (start, end) not in spans or term not in base_terms:
                item.count += 1
            item.word |= (start, end) in spans
            item.left.add(left_edges.get(start - int(text[start - 1:start] == " "), "^"))
            item.right.add(right_edges.get(end + int(text[end:end + 1] == " "), "$"))
            # Pick an actual ICU boundary, never an arbitrary codepoint inside
            # a Thai combining sequence. Single ICU words need no split test.
            if item.split is None and not item.word:
                low, high = bisect_right(word_ends, start), bisect_left(word_ends, end)
                if low < high:
                    offset = min(high - 1, max(low, bisect_left(word_ends, (start + end) / 2)))
                    middle = min(word_ends[max(low, offset - 1):offset + 1], key=lambda position: abs((start + end) / 2 - position))
                    left, right = text[start:middle].strip(), text[middle:end].strip()
                    if left and right:
                        item.split = (left, right)
        return {term: item for term, item in observed.items() if item.count or item.word}

    def _decay(self) -> None:
        factor = 2 ** (-1.0 / self.parameters.half_life_observations)
        self.soft_exposure = _scale(self.soft_exposure, factor)
        self.labeled_exposure = _scale(self.labeled_exposure, factor)
        for state in self.terms.values():
            for name in ("support", "occurrences", "word_support"):
                setattr(state, name, getattr(state, name) * factor)
            for name in ("soft", "labeled", "start_soft", "start_labeled"):
                setattr(state, name, _scale(getattr(state, name), factor))
            for name in ("left", "right", "neighbors"):
                values = getattr(state, name)
                for key in tuple(values):
                    values[key] *= factor
                    if values[key] < self.parameters.prune_support:
                        del values[key]

    def _cohesion(self, term: str, state: _Term) -> float:
        if state.word_support >= state.support / 2 and state.support:
            return 1.0
        if state.split is None:
            return 0.0
        parts = [self.terms.get(part) for part in state.split]
        if any(part is None or not part.support for part in parts):
            return 0.0
        # Conservative containment cohesion, computed from the same decaying
        # stream; never described as PMI or a significance probability.
        return min(1.0, state.support / max(part.support for part in parts))

    def _select_active(self) -> None:
        params = self.parameters
        ranked = []
        for term, state in self.terms.items():
            if term in self.anchors:
                state.active = False
                continue
            pinned = self.decisions.get(term) == "pin"
            threshold = params.exit_support if state.active else params.enter_support
            cohesion = self._cohesion(term, state)
            # Dictionary words bypass phrase discovery. An unknown span seen
            # only in one fixed context remains a candidate: repeating that
            # sentence cannot establish which of its fragments is a word.
            word = bool(state.support and state.word_support >= state.support / 2)
            diverse = max(_entropy(state.left), _entropy(state.right)) >= 0.5
            eligible = state.support >= threshold and cohesion >= params.min_cohesion and (word or diverse)
            if pinned or eligible:
                quality = cohesion + min(_entropy(state.left), _entropy(state.right)) / 4
                ranked.append((not pinned, -(state.support * quality), term))
            state.active = False
        count = size = 0
        for _, _, term in sorted(ranked):
            term_size = len(term.encode("utf-8")) + 1
            if count >= params.active_limit or size + term_size > params.active_bytes:
                continue
            self.terms[term].active = True
            count += 1
            size += term_size
        self._active_cache = tuple(sorted(term for term, state in self.terms.items() if state.active))
        self._scores_cache = None
        self._score_lookup = {}

    def _state_bytes(self) -> int:
        return sum(_entry_bytes(term, state) for term, state in self.terms.items())

    def _prune(self) -> None:
        removable = sorted(
            ((state.support, term) for term, state in self.terms.items() if self.decisions.get(term) != "pin"),
        )
        for support, term in removable:
            if support < self.parameters.prune_support:
                del self.terms[term]
        costs = {term: _entry_bytes(term, state) for term, state in self.terms.items()}
        total = sum(costs.values())
        for _, term in removable:
            if len(self.terms) <= self.parameters.candidate_limit and total <= self.parameters.candidate_bytes:
                break
            if term in self.terms:
                self.terms.pop(term)
                total -= costs[term]
        # Fixed words survive, but optional relation detail does not bypass
        # the byte limit when only pinned entries remain in a tiny pool.
        if total > self.parameters.candidate_bytes:
            for term, state in sorted(self.terms.items(), key=lambda item: -_entry_bytes(*item)):
                before = _entry_bytes(term, state)
                state.left.clear()
                state.right.clear()
                state.neighbors.clear()
                state.split = None
                total -= before - _entry_bytes(term, state)
                if total <= self.parameters.candidate_bytes:
                    break
        retained = set(self.terms) | set(self.anchors)
        for state in self.terms.values():
            state.neighbors = {term: weight for term, weight in state.neighbors.items() if term in retained}


def _association(masses: Probabilities, exposure: Probabilities) -> float:
    positive, background = masses[0] + masses[1], masses[2]
    positive_exposure, background_exposure = exposure[0] + exposure[1], exposure[2]
    if min(positive_exposure, background_exposure) < 0.25:
        return 0.0
    positive_rate = (positive + 0.5) / (positive_exposure + 1.0)
    background_rate = (background + 0.5) / (background_exposure + 1.0)
    support = sum(masses)
    return _clip(math.log(positive_rate / background_rate), 4.0) * support / (support + 1.0)


def _text_bytes(terms: Iterable[str]) -> int:
    return sum(len(term.encode("utf-8")) + 1 for term in terms)


def _entry_bytes(term: str, state: _Term) -> int:
    return (
        len(term.encode("utf-8")) + 128
        + sum(len(key.encode("utf-8")) + 16 for values in (state.left, state.right, state.neighbors) for key in values)
        + sum(len(part.encode("utf-8")) for part in (state.split or ()))
    )


def _bounded_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit < 4:
        return ""
    width = max(1, (limit - 3) // 4)
    words = lexical_words(text, preserve_newlines=True)
    starts, ends = [word.start for word in words], [word.end for word in words]
    parts = []
    for start in (0, (len(text) - width) // 3, 2 * (len(text) - width) // 3, len(text) - width):
        first, last = bisect_left(starts, start), bisect_right(ends, start + width) - 1
        if first <= last:
            parts.append(text[starts[first]:ends[last]])
    return "\n".join(parts)


def _spread(items, limit: int):
    if len(items) <= limit:
        return items
    return tuple(items[index * (len(items) - 1) // max(1, limit - 1)] for index in range(limit))


def _trim_counts(counts: dict[str, float], limit: int) -> None:
    for key in sorted(counts, key=lambda item: (-counts[item], item))[limit:]:
        del counts[key]


def _entropy(counts: Mapping[str, float]) -> float:
    total = sum(counts.values())
    return -sum((count / total) * math.log2(count / total) for count in counts.values()) if total else 0.0


def _term(value: str) -> str:
    normalized = normalize_text(value, preserve_newlines=True)
    if not normalized or "\n" in normalized or not _CONTENT.search(normalized):
        raise ValueError("word must contain letters or numbers and no line break")
    if len(normalized) > MAX_TERM_CODEPOINTS or len(normalized.encode("utf-8")) > MAX_TERM_BYTES:
        raise ValueError("word exceeds its size bound")
    return normalized


def _finite(value: object) -> float:
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("value must be finite")
    return value


def _weight(value: object) -> float:
    value = _finite(value)
    if value < 0:
        raise ValueError("weight cannot be negative")
    return value


def _masses(values: Iterable[float]) -> Probabilities:
    result = tuple(_weight(value) for value in values)
    if len(result) != 3:
        raise ValueError("three class masses are required")
    return result


def _probabilities(values: Iterable[float]) -> Probabilities:
    values = _masses(values)
    if not math.isclose(sum(values), 1.0, abs_tol=1e-6):
        raise ValueError("three probabilities must sum to one")
    return values


def _scale(values: Probabilities, factor: float) -> Probabilities:
    return tuple(value * factor for value in values)


def _add(left: Probabilities, right: Probabilities) -> Probabilities:
    return tuple(a + b for a, b in zip(left, right))


def _subtract(left: Probabilities, right: Probabilities) -> Probabilities:
    return tuple(max(0.0, a - b) for a, b in zip(left, right))


def _clip(value: float, magnitude: float) -> float:
    return max(-magnitude, min(magnitude, value))


def _sigmoid(value: float) -> float:
    return 1.0 / (1.0 + math.exp(-value))
