"""Bounded topic-term proposals with strictly subsequent label evidence.

The discovery observation never enters validation counts. Only exact retained
strings and aggregate counters survive; no text, document IDs or replay state.
Rates describe incoming labeled observations, not unique pages or populations.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
import math

import regex

from aichiver.extract.primitives.lexical import _term_boundaries

_LATIN_COMPOUND = regex.compile(r"[\p{Latin}\p{M}\p{N}]+(?:[-‐'’][\p{Latin}\p{M}\p{N}]+)+")


@dataclass(frozen=True, slots=True)
class EvidenceParameters:
    candidate_limit: int = 8_192
    candidate_bytes: int = 2 * 1_024 * 1_024
    observation_chars: int = 8_192
    proposals_per_positive: int = 512
    min_positive_hits: int = 2
    min_negative_exposure: int = 8

    def __post_init__(self) -> None:
        if any(type(value) is not int or value <= 0 for value in asdict(self).values()):
            raise ValueError("term evidence limits must be positive integers")


@dataclass(slots=True)
class TermEvidence:
    source: str
    priority: float
    birth: tuple[int, int]
    hits: list[int] = field(default_factory=lambda: [0, 0])


def term_spans(text: str, terms: Iterable[str], *, first_only: bool = False):
    """Exact spans using the same Latin compounds as proposal-time atoms."""
    boundaries = None
    for term in terms:
        start = text.find(term)
        if start >= 0 and boundaries is None:
            boundaries = _term_boundaries(text)
            for match in _LATIN_COMPOUND.finditer(text):
                boundaries[match.start() + 1:match.end()] = b"\0" * (match.end() - match.start() - 1)
        while start >= 0:
            if boundaries[start] and boundaries[start + len(term)]:
                yield term, start, start + len(term)
                if first_only:
                    break
            start = text.find(term, start + 1)


def matched_terms(text: str, terms: Iterable[str]) -> set[str]:
    """One exact hit per observation, respecting full graphemes/Latin atoms."""
    return {term for term, _, _ in term_spans(text, terms, first_only=True)}


def wilson(hits: int, total: int) -> tuple[float, float]:
    """Individual Wilson bounds, used only as a conservative ranking heuristic.

    Selection, repeated pages and correlated sites violate coverage assumptions;
    their difference is neither a calibrated confidence nor a significance test.
    """
    if not total:
        return 0.0, 1.0
    z2 = 1.645 ** 2
    rate = hits / total
    denominator = 1.0 + z2 / total
    center = (rate + z2 / (2 * total)) / denominator
    radius = math.sqrt(z2 * (rate * (1 - rate) / total + z2 / (4 * total ** 2))) / denominator
    return max(0.0, center - radius), min(1.0, center + radius)


def _contrast_order(row: Mapping[str, object]) -> tuple:
    return -row["contrast_margin"], -row["positive_hits"], -len(row["term"]), row["term"]


class TermCandidateEvidence:
    def __init__(self, fixed: Iterable[str] = (), parameters: EvidenceParameters | None = None):
        self.fixed = tuple(sorted(set(fixed)))
        self.parameters = parameters or EvidenceParameters()
        self.exposure = [0, 0]
        self.terms: dict[str, TermEvidence] = {}
        self.evictions = 0

    def observe(self, text: str, *, positive: bool, proposals, excluded: Iterable[str] = ()) -> None:
        """Consume already normalized/bounded text; proposals are transient.

        Existing terms are matched before admitting anything from this positive.
        The caller supplies only independent categorical labels, never predictions.
        """
        if not text.strip():
            return
        index = 0 if positive else 1
        proposals = tuple(proposals) if positive else ()
        matches = matched_terms(text, self.terms.keys() | {p.term for p in proposals})
        for term in matches:
            if term in self.terms:
                self.terms[term].hits[index] += 1
        self.exposure[index] += 1
        if not positive:
            return
        excluded = set(excluded)
        for proposal in proposals:
            term = proposal.term
            if term not in matches or term in excluded or term in self.terms or any(term in fixed for fixed in self.fixed):
                continue
            self.terms[term] = TermEvidence(
                source=proposal.source, priority=proposal.priority,
                birth=tuple(self.exposure),
            )
        self._prune()

    def discard(self, term: str) -> None:
        self.terms.pop(term, None)

    def evidence(self, term: str) -> dict[str, object]:
        state = self.terms.get(term)
        if state is None:
            return {
                "term": term, "evidence_status": "unobserved", "proposal_source": None,
                "discovery_positive_hits": 0, "positive_hits": 0, "negative_hits": 0,
                "positive_exposure": 0, "negative_exposure": 0,
                "positive_rate": None, "negative_rate": None, "rate_difference": None,
                "contrast_margin": None,
            }
        pos, neg = state.hits
        np_, nn = (a - b for a, b in zip(self.exposure, state.birth))
        pos_rate, neg_rate = pos / np_ if np_ else None, neg / nn if nn else None
        difference = pos_rate - neg_rate if np_ and nn else None
        margin = wilson(pos, np_)[0] - wilson(neg, nn)[1] if np_ and nn else None
        qualified = (pos >= self.parameters.min_positive_hits
                     and nn >= self.parameters.min_negative_exposure
                     and margin is not None and margin > 0)
        return {
            "term": term,
            "evidence_status": "contrasting" if qualified else "pending",
            "proposal_source": state.source,
            "discovery_positive_hits": 1,
            "positive_hits": pos, "negative_hits": neg,
            "positive_exposure": np_, "negative_exposure": nn,
            "positive_rate": pos_rate, "negative_rate": neg_rate,
            "rate_difference": difference, "contrast_margin": margin,
        }

    def contrasting_terms(self) -> tuple[str, ...]:
        """Terms whose later labels separate positives from negatives, strongest first."""
        rows = [row for term in self.terms if (row := self.evidence(term))["evidence_status"] == "contrasting"]
        return tuple(row["term"] for row in sorted(rows, key=_contrast_order))

    def candidates(self, decisions: Mapping[str, str] | None = None, limit: int = 50) -> dict[str, object]:
        decisions = decisions or {}
        manual, contrasting, pending = [], [], []
        for term in self.terms.keys() | decisions.keys():
            row = self.evidence(term)
            decision = decisions.get(term)
            row["status"] = decision or row["evidence_status"]
            if decision:
                manual.append(row)
            elif row["evidence_status"] == "contrasting":
                contrasting.append(row)
            else:
                pending.append(row)
        manual.sort(key=lambda row: row["term"])
        contrasting.sort(key=_contrast_order)
        pending.sort(key=lambda row: (
            -self.terms[row["term"]].priority,
            -(row["contrast_margin"] if row["contrast_margin"] is not None else -1.),
            -row["positive_hits"], row["term"],
        ))
        limit = max(0, min(int(limit), 1_000))
        return {
            "items": manual + contrasting[:limit], "candidate_total": len(contrasting),
            "pending_items": pending[:limit], "pending_total": len(pending),
            "evidence": {
                "kind": "subsequent_labeled_observations",
                "positive_observations": self.exposure[0], "negative_observations": self.exposure[1],
                "min_positive_hits": self.parameters.min_positive_hits,
                "min_negative_exposure": self.parameters.min_negative_exposure,
            },
        }

    def _cost(self, term: str) -> int:
        return len(term.encode("utf-8")) + 128

    def _prune(self) -> None:
        size = sum(self._cost(term) for term in self.terms)
        if len(self.terms) <= self.parameters.candidate_limit and size <= self.parameters.candidate_bytes:
            return
        # Preserve subsequent positive support, then stronger proposal sources.
        # An evicted/reintroduced string starts a new validation window.
        ordered = sorted(self.terms, key=lambda term: (
            self.terms[term].hits[0], self.terms[term].priority,
            sum(self.terms[term].birth), term,
        ))
        for term in ordered:
            if len(self.terms) <= self.parameters.candidate_limit and size <= self.parameters.candidate_bytes:
                break
            size -= self._cost(term)
            del self.terms[term]
            self.evictions += 1

    def to_payload(self) -> dict[str, object]:
        return {
            "version": 1, "parameters": asdict(self.parameters), "fixed": list(self.fixed),
            "exposure": list(self.exposure), "evictions": self.evictions,
            "terms": {term: asdict(state) for term, state in sorted(self.terms.items())},
        }

    @classmethod
    def from_payload(cls, payload: Mapping) -> TermCandidateEvidence:
        if payload["version"] != 1:
            raise ValueError("unsupported term evidence checkpoint")
        result = cls(payload["fixed"], EvidenceParameters(**payload["parameters"]))
        result.exposure = list(payload["exposure"])
        result.evictions = payload["evictions"]
        if (len(result.exposure) != 2
                or any(type(n) is not int or n < 0 for n in result.exposure)
                or type(result.evictions) is not int or result.evictions < 0):
            raise ValueError("invalid term evidence counters")
        for term, raw in payload["terms"].items():
            state = TermEvidence(**raw)
            state.birth, state.hits = tuple(state.birth), list(state.hits)
            if (not term or len(term.encode("utf-8")) > 512 or "\n" in term
                    or len(state.birth) != 2 or len(state.hits) != 2
                    or any(type(n) is not int or n < 0 for n in (*state.birth, *state.hits))
                    or any(b > e or h > e - b for b, h, e in zip(state.birth, state.hits, result.exposure))):
                raise ValueError("invalid term evidence window")
            result.terms[term] = state
        if (len(result.terms) > result.parameters.candidate_limit
                or sum(result._cost(t) for t in result.terms) > result.parameters.candidate_bytes):
            raise ValueError("term evidence exceeds capacity")
        return result

    def stats(self) -> dict[str, int]:
        return {"candidate_count": len(self.terms), "updates": sum(self.exposure),
                "evictions": self.evictions,
                "logical_state_bytes": sum(self._cost(t) for t in self.terms)}
