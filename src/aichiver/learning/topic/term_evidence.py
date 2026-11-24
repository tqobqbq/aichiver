"""Bounded topic-term proposals with strictly subsequent label evidence.

A positive observation proposes terms; the discovery observation never enters
validation counts. A term is validated when its hit rate among later positive
observations is at least ``min_lift`` times its hit rate in a fixed, label-free
reference sample of ordinary pages, each rate at its conservative Wilson bound.
The threshold belongs to the reference size: a term absent from the sample is
bounded by about 1/n. Irrelevant labels carry no term evidence, because the
pages chosen for labeling are not a sample of the pages a crawl meets.

Only exact retained strings and aggregate counters survive; no text, document
IDs or replay state. Rates describe incoming labeled observations, not unique
pages or populations.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
import hashlib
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
    min_lift: int = 100

    def __post_init__(self) -> None:
        if any(type(value) is not int or value <= 0 for value in asdict(self).values()):
            raise ValueError("term evidence limits must be positive integers")


@dataclass(slots=True)
class TermEvidence:
    source: str
    priority: float
    birth: int  # positive observations up to and including the proposing one
    hits: int = 0  # later positive observations containing the term
    reference_hits: int | None = None  # reference pages containing it, counted at min_positive_hits, capped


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
    their ratio is neither a calibrated confidence nor a significance test.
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
    return -row["lift"], -row["positive_hits"], -len(row["term"]), row["term"]


class TermCandidateEvidence:
    def __init__(self, fixed: Iterable[str] = (), primary: Iterable[str] = (), reference: Iterable[str] = (),
                 parameters: EvidenceParameters | None = None):
        """``fixed`` terms are never proposed, nor is a fragment of a ``primary`` name.

        ``reference`` holds the prepared texts of the reference pages; without
        them no term can be validated.
        """
        self.fixed = tuple(sorted(set(fixed)))
        self.primary = tuple(sorted(set(primary)))
        self.reference = tuple(reference)
        self.reference_key = hashlib.sha256("\0".join(self.reference).encode("utf-8")).hexdigest()
        self.parameters = parameters or EvidenceParameters()
        self.exposure = 0
        self.terms: dict[str, TermEvidence] = {}
        self.evictions = 0

    def observe(self, text: str, proposals, excluded: Iterable[str] = ()) -> None:
        """Consume the already normalized/bounded text of one positive label; proposals are transient.

        Existing terms are matched before admitting anything from this positive.
        The caller supplies only independent categorical labels, never predictions.
        """
        if not text.strip():
            return
        proposals = tuple(proposals)
        matches = matched_terms(text, self.terms.keys() | {p.term for p in proposals})
        for term in matches:
            if (state := self.terms.get(term)) is not None:
                state.hits += 1
                if state.hits == self.parameters.min_positive_hits:
                    state.reference_hits = self._reference_hits(term)
        self.exposure += 1
        excluded = set(excluded)
        for proposal in proposals:
            term = proposal.term
            if (term not in matches or term in excluded or term in self.terms or term in self.fixed
                    or any(term in name for name in self.primary)):
                continue
            self.terms[term] = TermEvidence(source=proposal.source, priority=proposal.priority, birth=self.exposure)
        self._prune()

    def _reference_hits(self, term: str) -> int:
        """Reference pages containing the term; counting stops once no later evidence could reach ``min_lift``."""
        hits = 0
        for page in self.reference:
            if matched_terms(page, (term,)):
                hits += 1
                if wilson(hits, len(self.reference))[1] * self.parameters.min_lift > 1.0:
                    break
        return hits

    def discard(self, term: str) -> None:
        self.terms.pop(term, None)

    def evidence(self, term: str) -> dict[str, object]:
        row = {
            "term": term, "evidence_status": "unobserved", "proposal_source": None,
            "discovery_positive_hits": 0, "positive_hits": 0, "positive_exposure": 0, "positive_rate": None,
            "reference_hits": None, "reference_pages": len(self.reference), "lift": None,
        }
        state = self.terms.get(term)
        if state is None:
            return row
        exposure = self.exposure - state.birth
        lift = None
        if state.reference_hits is not None:
            lift = wilson(state.hits, exposure)[0] / wilson(state.reference_hits, len(self.reference))[1]
        return row | {
            "evidence_status": "contrasting" if lift is not None and lift >= self.parameters.min_lift else "pending",
            "proposal_source": state.source,
            "discovery_positive_hits": 1,
            "positive_hits": state.hits, "positive_exposure": exposure,
            "positive_rate": state.hits / exposure if exposure else None,
            "reference_hits": state.reference_hits, "lift": lift,
        }

    def contrasting_terms(self) -> tuple[str, ...]:
        """Terms far more frequent in later positives than in ordinary pages, strongest first."""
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
            -self.terms[row["term"]].priority, -(row["lift"] or 0.), -row["positive_hits"], row["term"],
        ))
        limit = max(0, min(int(limit), 1_000))
        return {
            "items": manual + contrasting[:limit], "candidate_total": len(contrasting),
            "pending_items": pending[:limit], "pending_total": len(pending),
            "evidence": {
                "kind": "later_positive_observations_against_reference_pages",
                "positive_observations": self.exposure, "reference_pages": len(self.reference),
                "min_positive_hits": self.parameters.min_positive_hits, "min_lift": self.parameters.min_lift,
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
            self.terms[term].hits, self.terms[term].priority, self.terms[term].birth, term,
        ))
        for term in ordered:
            if len(self.terms) <= self.parameters.candidate_limit and size <= self.parameters.candidate_bytes:
                break
            size -= self._cost(term)
            del self.terms[term]
            self.evictions += 1

    def to_payload(self) -> dict[str, object]:
        return {
            "version": 2, "parameters": asdict(self.parameters), "fixed": list(self.fixed),
            "primary": list(self.primary), "reference": self.reference_key,
            "exposure": self.exposure, "evictions": self.evictions,
            "terms": {term: asdict(state) for term, state in sorted(self.terms.items())},
        }

    @classmethod
    def from_payload(cls, payload: Mapping, reference: Iterable[str] = ()) -> TermCandidateEvidence:
        if payload["version"] != 2:
            raise ValueError("unsupported term evidence checkpoint")
        result = cls(payload["fixed"], payload["primary"], reference, EvidenceParameters(**payload["parameters"]))
        if payload["reference"] != result.reference_key:
            raise ValueError("term evidence was counted against another reference sample")
        result.exposure, result.evictions = payload["exposure"], payload["evictions"]
        if any(type(n) is not int or n < 0 for n in (result.exposure, result.evictions)):
            raise ValueError("invalid term evidence counters")
        for term, raw in payload["terms"].items():
            state = TermEvidence(**raw)
            counted = [] if state.reference_hits is None else [state.reference_hits]
            if (not term or len(term.encode("utf-8")) > 512 or "\n" in term
                    or any(type(n) is not int or n < 0 for n in (state.birth, state.hits, *counted))
                    or state.hits > result.exposure - state.birth
                    or bool(counted) != (state.hits >= result.parameters.min_positive_hits)
                    or any(n > len(result.reference) for n in counted)):
                raise ValueError("invalid term evidence window")
            result.terms[term] = state
        if (len(result.terms) > result.parameters.candidate_limit
                or sum(result._cost(t) for t in result.terms) > result.parameters.candidate_bytes):
            raise ValueError("term evidence exceeds capacity")
        return result

    def stats(self) -> dict[str, int]:
        return {"candidate_count": len(self.terms), "updates": self.exposure,
                "evictions": self.evictions,
                "logical_state_bytes": sum(self._cost(t) for t in self.terms)}
