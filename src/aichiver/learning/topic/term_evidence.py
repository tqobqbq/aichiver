"""Principled host-dispersed, dual-contrast, correlation-aware topic keyword mining.

Six joint validation principles prevent both single-site boilerplate pollution and
generic-word flooding while supporting continuous co-optimization with the page model:
  1. Host/apex dispersion: evidence unit is distinct apex/host (never raw page counts).
  2. Dual contrast: positive host rate must far exceed BOTH an online crawled-page
     background reservoir (with optional bootstrap texts) AND hard labeled negatives.
  3. Cross-site term-term correlation: candidates are scored by cross-host co-occurrence
     coherence (Dice/NPMI) with peer candidates and known topic terms.
  4. Information-theoretic boundary completeness: left/right character branching entropy
     rejects cut-off fragments and particle wrappers.
  5. Subsumption pruning: suppresses redundant substrings and noisy particle extensions.
  6. Two-tier output + negative disambiguators + profile term self-auditing:
     - Tier-A (high-precision confirmed entities): link admission, adaptive tokenizer, page.
     - Tier-B (correlated topic context): calibrated weighted page feature only.
     - Tier-Neg (hard-negative disambiguators) & audited weights for noisy profile terms.

Only bounded aggregate counters, hashed host IDs (capped), and bounded neighbor
character counts survive in checkpoints; no raw page text is ever persisted.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
import math
import random
import unicodedata

import regex

from aichiver.extract.primitives.lexical import compound_term_boundaries
from aichiver.extract.primitives.unicode_scripts import has_no_space_content

_JP_PARTICLE_EDGE = regex.compile(r"^[のはがをにでともへやからまでよりって]+|[のはがをにでともへやからまでよりってだですます]+$")
_BOILERPLATE = regex.compile(r"^\d{4}\s*[-–/]\s*\d{4}\b|\bcopyright\b|©|投稿日|all rights reserved", regex.I)
_URL_JUNK = regex.compile(r"^(https?|www|com|net|org|jp|html?|php|index)$", regex.I)
_HTML_JUNK = regex.compile(
    r"^(?:a|img|div|span|p|li|ul|ol|td|tr|table|form|input|meta|link|script|style|iframe|font)\s+"
    r"(?:href|src|class|id|style|name|content|rel|type|target|alt|title|width|height|color|size|align|border|valign|bgcolor)$"
    r"|^(?:href|src|xmlns|charset|nbsp|utf-?8|doctype|target\s+_?blank|rel\s+nofollow)$",
    regex.I,
)
_COMPOUND_JOIN = frozenset("-‐'’")
_LATIN_ATOM_RE = regex.compile(r"[\p{Latin}\p{M}\p{N}]")

_MAX_HOST_SET = 128
_MAX_NEIGHBORS = 16
_CHECKPOINT_VERSION = 3


@dataclass(frozen=True, slots=True)
class EvidenceParameters:
    candidate_limit: int = 8_192
    candidate_bytes: int = 2 * 1_024 * 1_024
    observation_chars: int = 8_192
    proposals_per_positive: int = 512
    min_positive_hosts: int = 2
    min_later_positive_hits: int = 2
    tier_a_min_positive_hosts: int = 3
    min_lift: int = 18
    tier_a_min_lift: int = 60
    min_log_odds_bg: float = 2.6
    min_log_odds_neg: float = 1.1
    min_neg_precision_lb: float = 0.35
    tier_a_min_neg_precision_lb: float = 0.50
    min_boundary_entropy: float = 0.40
    min_coherence: float = 0.15
    bg_reservoir_size: int = 2_000
    min_bg_hosts: int = 50
    neg_min_hosts: int = 4

    def __post_init__(self) -> None:
        if any(
            getattr(self, name) <= 0
            for name in (
                "candidate_limit", "candidate_bytes", "observation_chars",
                "proposals_per_positive", "min_positive_hosts", "min_later_positive_hits",
                "tier_a_min_positive_hosts",
                "min_lift", "tier_a_min_lift", "bg_reservoir_size", "min_bg_hosts", "neg_min_hosts",
            )
        ):
            raise ValueError("term evidence limits must be positive")


@dataclass(slots=True)
class TermEvidence:
    source: str
    priority: float
    birth: int  # positive observations up to and including the proposing one
    neg_birth: int = 0  # negative observations already past when the term was proposed
    hits: int = 0  # later positive observations containing the term
    neg_hits: int = 0  # irrelevant labeled observations containing the term
    pos_hosts: set[int] = field(default_factory=set)
    later_pos_hosts: set[int] = field(default_factory=set)
    neg_hosts: set[int] = field(default_factory=set)
    left_chars: dict[str, int] = field(default_factory=dict)
    right_chars: dict[str, int] = field(default_factory=dict)
    bg_hosts_cached: int | None = None
    bg_hosts_exact: bool = False
    bg_version: int = -1


def term_spans(text: str, terms: Iterable[str], *, first_only: bool = False):
    """Exact spans using the same Latin compounds as proposal-time atoms."""
    boundaries = None
    for term in terms:
        start = text.find(term)
        if start >= 0 and boundaries is None:
            boundaries = compound_term_boundaries(text)
        while start >= 0:
            if boundaries[start] and boundaries[start + len(term)]:
                yield term, start, start + len(term)
                if first_only:
                    break
            start = text.find(term, start + 1)


def matched_terms(text: str, terms: Iterable[str]) -> set[str]:
    """One exact hit per observation, respecting full graphemes/Latin atoms."""
    return {term for term, _, _ in term_spans(text, terms, first_only=True)}


def _is_spaced_alnum(ch: str) -> bool:
    return ch.isalnum() and (ord(ch) < 128 or not has_no_space_content(ch))


def _is_latin_atom(ch: str) -> bool:
    return ch.isalnum() if ord(ch) < 128 else bool(_LATIN_ATOM_RE.fullmatch(ch))


def _is_term_boundary(text: str, pos: int) -> bool:
    if pos <= 0 or pos >= len(text):
        return True
    right = text[pos]
    if ord(right) >= 128 and unicodedata.category(right).startswith("M"):
        return False
    left = text[pos - 1]
    if ord(left) >= 128 and unicodedata.category(left).startswith("M"):
        base = pos - 1
        while base > 0 and unicodedata.category(text[base]).startswith("M"):
            base -= 1
        left = text[base]
    if _is_spaced_alnum(left) and _is_spaced_alnum(right):
        return False
    if left in _COMPOUND_JOIN and pos >= 2 and _is_latin_atom(text[pos - 2]) and _is_latin_atom(right):
        return False
    if right in _COMPOUND_JOIN and pos + 1 < len(text) and _is_latin_atom(left) and _is_latin_atom(text[pos + 1]):
        return False
    return True


def _contains_term(text: str, term: str, *, needs_boundary: bool) -> bool:
    """Fast local boundary match for background scans (avoids full-page ICU grapheme passes)."""
    pos = text.find(term)
    if pos < 0 or not needs_boundary:
        return pos >= 0
    tlen = len(term)
    while pos >= 0:
        if _is_term_boundary(text, pos) and _is_term_boundary(text, pos + tlen):
            return True
        pos = text.find(term, pos + 1)
    return False


def _is_junk_term(term: str) -> bool:
    return bool(_URL_JUNK.match(term) or _HTML_JUNK.match(term) or _BOILERPLATE.search(term))


def wilson(hits: int, total: int) -> tuple[float, float]:
    """Conservative Wilson score bounds (z=1.645)."""
    if total <= 0:
        return 0.0, 1.0
    z2 = 1.645 ** 2
    rate = min(1.0, max(0.0, hits / total))
    denominator = 1.0 + z2 / total
    center = (rate + z2 / (2 * total)) / denominator
    radius = math.sqrt(z2 * (rate * (1.0 - rate) / total + z2 / (4 * total ** 2))) / denominator
    return max(0.0, center - radius), min(1.0, center + radius)


def log_odds_lower_bound(a: int, total_a: int, b: int, total_b: int, *, z: float = 1.645, alpha: float = 0.5) -> float:
    """Haldane-Anscombe smoothed log-odds ratio lower bound."""
    a_miss = max(0, total_a - a)
    b_miss = max(0, total_b - b)
    odds = math.log(((a + alpha) * (b_miss + alpha)) / ((a_miss + alpha) * (b + alpha)))
    se = math.sqrt(1.0 / (a + alpha) + 1.0 / (a_miss + alpha) + 1.0 / (b + alpha) + 1.0 / (b_miss + alpha))
    return odds - z * se


def _branching_entropy(counts: Mapping[str, int]) -> float:
    total = sum(counts.values())
    if total <= 1:
        return 0.0
    return -sum((c / total) * math.log(c / total) for c in counts.values() if c > 0)


def _record_neighbors(text: str, term: str, left: dict[str, int], right: dict[str, int]) -> None:
    start = 0
    seen = 0
    tlen = len(term)
    n = len(text)
    while seen < 4:
        pos = text.find(term, start)
        if pos < 0:
            break
        if pos == 0:
            lctx = "^"
        elif text[pos - 1].isspace():
            j = pos - 1
            while j >= 0 and text[j].isspace():
                j -= 1
            lctx = "^" if j < 0 else " " + text[max(0, j - 1) : j + 1]
        else:
            lctx = text[pos - 1]

        after = pos + tlen
        if after >= n:
            rctx = "$"
        elif text[after].isspace():
            k = after
            while k < n and text[k].isspace():
                k += 1
            rctx = "$" if k >= n else " " + text[k : min(n, k + 2)]
        else:
            rctx = text[after]

        if lctx in left or len(left) < _MAX_NEIGHBORS:
            left[lctx] = left.get(lctx, 0) + 1
        if rctx in right or len(right) < _MAX_NEIGHBORS:
            right[rctx] = right.get(rctx, 0) + 1
        start = after
        seen += 1


def _add_bounded(target: set[int], host_id: int) -> None:
    if host_id in target or len(target) < _MAX_HOST_SET:
        target.add(host_id)


def _rank_order(row: Mapping[str, object]) -> tuple:
    tier_rank = 0 if row["tier"] == "tier_a" else 1 if row["tier"] == "tier_b" else 2
    return tier_rank, -(row["weight"] or 0.0), -(row["lift"] or 0.0), -row["positive_hosts"], row["term"]


class TermCandidateEvidence:
    """Host-dispersed dual-contrast & correlation-aware streaming keyword validator."""

    def __init__(
        self,
        fixed: Iterable[str] = (),
        primary: Iterable[str] = (),
        reference: Iterable[str] = (),
        parameters: EvidenceParameters | None = None,
        *,
        auditable_approved: Iterable[str] = (),
        seed: int = 1,
    ) -> None:
        self.fixed = tuple(sorted(set(fixed)))
        self.primary = tuple(sorted(set(primary)))
        self.auditable_approved = tuple(sorted(set(auditable_approved) - set(self.primary)))
        self.parameters = parameters or EvidenceParameters()
        self._rng = random.Random(seed)

        # Online crawled-page background reservoir: (host_id, prepared_text).
        # Optional bootstrap `reference` texts seed the reservoir with distinct synthetic host IDs (-1, -2, ...).
        self._bg_pages: list[tuple[int, str]] = [
            (-(index + 1), text)
            for index, text in enumerate(tuple(reference)[:self.parameters.bg_reservoir_size])
            if text
        ]
        self._bg_seen = len(self._bg_pages)
        self._bg_version = 1 if self._bg_pages else 0
        self._bg_snapshot = tuple(self._bg_pages)
        self._bg_host_count = len({h for h, _ in self._bg_snapshot})
        self._bg_dirty = False

        self.exposure = 0  # positive labeled observations
        self.neg_exposure = 0  # irrelevant labeled observations
        self._pos_hosts: set[int] = set()
        self._neg_hosts: set[int] = set()
        self._synthetic_host = 0

        self.terms: dict[str, TermEvidence] = {}
        self._neg_candidates: dict[str, set[int]] = {}  # term -> hard-negative host IDs (for Tier-Neg)
        self._profile_pos_hosts: dict[str, set[int]] = {t: set() for t in self.auditable_approved}
        self._profile_neg_hosts: dict[str, set[int]] = {t: set() for t in self.auditable_approved}
        self._known_pos_hosts: dict[str, set[int]] = {t: set() for t in (*self.primary, *self.auditable_approved)}
        self.evictions = 0

        self._cached_eval_key: tuple[int, int, int] | None = None
        self._cached_eval: dict[str, dict[str, object]] = {}
        self._cached_neg_key: tuple[int, int] | None = None
        self._cached_neg: tuple[str, ...] = ()
        self._neg_bg_cache: dict[str, tuple[int, bool]] = {}
        self._neg_bg_cache_version: int = -1

    @property
    def reference(self) -> tuple[str, ...]:
        """Current background texts in the online/bootstrapped reservoir."""
        return tuple(text for _, text in self._bg_snapshot)

    @property
    def background_host_count(self) -> int:
        return self._bg_host_count

    def observe_background(self, text: str, *, apex_key: int | None = None) -> bool:
        """Sample a non-positive background page; return whether a new contrast snapshot is ready."""
        if not text.strip():
            return False
        if apex_key is not None and int(apex_key) in self._pos_hosts:
            return False
        if self.primary and any(
            _contains_term(text, p, needs_boundary=not has_no_space_content(p)) for p in self.primary
        ):
            return False
        self._bg_seen += 1
        host_id = self._resolve_bg_host(apex_key)
        cap = self.parameters.bg_reservoir_size
        changed = False
        if len(self._bg_pages) < cap:
            self._bg_pages.append((host_id, text))
            changed = True
        else:
            slot = self._rng.randrange(self._bg_seen)
            if slot < cap:
                self._bg_pages[slot] = (host_id, text)
                changed = True
        n_bg = len(self._bg_pages)
        self._bg_dirty |= changed
        warmup = self._bg_seen == n_bg and n_bg in (
            16, 20, 32, 40, 64, 128, 256, 512, 1024, self.parameters.min_bg_hosts, cap,
        )
        if self._bg_dirty and (warmup or (n_bg == cap and self._bg_seen % 500 == 0)):
            self._bg_snapshot = tuple(self._bg_pages)
            self._bg_host_count = len({h for h, _ in self._bg_snapshot})
            self._bg_dirty = False
            self._bg_version += 1
            self._cached_eval_key = None
            self._cached_neg_key = None
            return True
        return False

    def observe(
        self,
        text: str,
        proposals,
        excluded: Iterable[str] = (),
        *,
        is_positive: bool = True,
        apex_key: int | None = None,
    ) -> None:
        """Consume one categorical labeled page (positive OR hard negative).

        Positive observations validate existing candidates (strictly subsequent to birth)
        and admit new proposals; irrelevant observations update hard-negative host counts,
        audit noisy profile terms, and propose hard-negative disambiguators.
        """
        if not text.strip():
            return
        host_id = self._resolve_label_host(apex_key)
        proposals = tuple(proposals)
        excluded_set = set(excluded)

        # Audit base approved terms & track known-term host sets for co-occurrence coherence
        known_to_check = tuple(self._known_pos_hosts.keys())
        if known_to_check:
            known_hits = matched_terms(text, known_to_check)
            for term in known_hits:
                if is_positive:
                    _add_bounded(self._known_pos_hosts[term], host_id)
                    if term in self._profile_pos_hosts:
                        _add_bounded(self._profile_pos_hosts[term], host_id)
                elif term in self._profile_neg_hosts:
                    _add_bounded(self._profile_neg_hosts[term], host_id)

        if not is_positive:
            self.neg_exposure += 1
            _add_bounded(self._neg_hosts, host_id)
            if self.terms:
                for term in matched_terms(text, self.terms.keys()):
                    state = self.terms[term]
                    state.neg_hits += 1
                    _add_bounded(state.neg_hosts, host_id)
            # Track hard-negative disambiguator proposals (bounded)
            if proposals:
                neg_matches = matched_terms(text, {p.term for p in proposals})
                for prop in proposals:
                    term = prop.term
                    if (
                        term not in neg_matches or term in excluded_set or term in self.fixed
                        or len(term) < 2 or _is_junk_term(term)
                    ):
                        continue
                    hosts = self._neg_candidates.get(term)
                    if hosts is None:
                        if len(self._neg_candidates) >= 2_048:
                            victim = next((k for k, v in self._neg_candidates.items() if not v), None)
                            if victim is None:
                                victim = min(self._neg_candidates, key=lambda k: len(self._neg_candidates[k]))
                                if len(self._neg_candidates[victim]) >= 2:
                                    continue
                            del self._neg_candidates[victim]
                        hosts = set()
                        self._neg_candidates[term] = hosts
                    elif not hosts:
                        # A positive observation has contradicted this negative candidate.
                        continue
                    _add_bounded(hosts, host_id)
            self._cached_eval_key = None
            return

        # Positive observation
        matches = matched_terms(text, self.terms.keys() | self._neg_candidates.keys() | {p.term for p in proposals})
        for term in matches:
            state = self.terms.get(term)
            if state is not None:
                state.hits += 1
                _add_bounded(state.pos_hosts, host_id)
                _add_bounded(state.later_pos_hosts, host_id)
                _record_neighbors(text, term, state.left_chars, state.right_chars)
            # Any term occurring in a positive page cannot be a pure negative disambiguator
            if term in self._neg_candidates:
                self._neg_candidates[term].clear()

        self.exposure += 1
        _add_bounded(self._pos_hosts, host_id)
        if apex_key is not None:
            cleaned = [entry for entry in self._bg_pages if entry[0] != host_id]
            if len(cleaned) != len(self._bg_pages):
                self._bg_pages = cleaned
                self._bg_snapshot = tuple(self._bg_pages)
                self._bg_host_count = len({h for h, _ in self._bg_snapshot})
                self._bg_dirty = False
                self._bg_version += 1

        for prop in proposals:
            term = prop.term
            if (
                term not in matches or term in excluded_set or term in self.terms or term in self.fixed
                or len(term) < 2 or any(term in name for name in self.primary)
                or _is_junk_term(term)
            ):
                continue
            state = TermEvidence(source=prop.source, priority=prop.priority, birth=self.exposure, neg_birth=self.neg_exposure)
            _add_bounded(state.pos_hosts, host_id)
            _record_neighbors(text, term, state.left_chars, state.right_chars)
            self.terms[term] = state
        self._prune()
        self._cached_eval_key = None
        self._cached_neg_key = None

    def discard(self, term: str) -> None:
        self.terms.pop(term, None)
        self._neg_candidates.pop(term, None)
        self._cached_eval_key = None
        self._cached_neg_key = None

    def _bg_host_hits(
        self, term: str, state: TermEvidence, *, a_pos: int, a_pos_total: int, a_bg_total: int,
    ) -> int:
        if state.bg_hosts_cached is not None and state.bg_version == self._bg_version:
            if state.bg_hosts_exact:
                return state.bg_hosts_cached
            cached = state.bg_hosts_cached
            if (
                wilson(a_pos, a_pos_total)[0] / wilson(cached, a_bg_total)[1] < self.parameters.min_lift
                or log_odds_lower_bound(a_pos, a_pos_total, cached, a_bg_total) < self.parameters.min_log_odds_bg
            ):
                return cached
        hits: set[int] = set()
        needs_boundary = not has_no_space_content(term)
        pos_lb = wilson(a_pos, a_pos_total)[0]
        min_lift = self.parameters.min_lift
        min_lb = self.parameters.min_log_odds_bg
        exact = True
        for host_id, page in self._bg_snapshot:
            if host_id in hits or not _contains_term(page, term, needs_boundary=needs_boundary):
                continue
            hits.add(host_id)
            nh = len(hits)
            if nh >= 8 and (
                pos_lb / wilson(nh, a_bg_total)[1] < min_lift
                or log_odds_lower_bound(a_pos, a_pos_total, nh, a_bg_total) < min_lb
            ):
                exact = False
                break
        state.bg_hosts_cached = len(hits)
        state.bg_hosts_exact = exact
        state.bg_version = self._bg_version
        return state.bg_hosts_cached

    def _evaluate_all(self) -> dict[str, dict[str, object]]:
        cache_key = (self.exposure, self.neg_exposure, self._bg_version)
        if self._cached_eval_key == cache_key:
            return self._cached_eval

        params = self.parameters
        a_pos_total = len(self._pos_hosts)
        a_neg_total = len(self._neg_hosts)
        a_bg_total = self.background_host_count
        bg_ready = a_bg_total >= params.min_bg_hosts

        # Stage 1: Dual contrast per candidate (host-dispersed)
        dual_survivors: dict[str, dict[str, object]] = {}
        rows: dict[str, dict[str, object]] = {}

        for term, state in self.terms.items():
            pos_exp = max(0, self.exposure - state.birth)
            neg_exp = self.neg_exposure - state.neg_birth
            a_pos = len(state.pos_hosts)
            a_later = len(state.later_pos_hosts)
            a_neg = len(state.neg_hosts)
            lbe = _branching_entropy(state.left_chars)
            rbe = _branching_entropy(state.right_chars)
            no_space = has_no_space_content(term)
            be_score = min(lbe, rbe) if no_space else max(lbe, rbe)
            uniq_score = min(len(state.left_chars), len(state.right_chars)) if no_space else max(len(state.left_chars), len(state.right_chars))

            bg_hits: int | None = None
            lift: float | None = None
            lb_bg: float | None = None
            lb_neg: float | None = None
            prec_neg_lb: float | None = None
            passes_dual = False

            if (
                bg_ready
                and a_pos >= params.min_positive_hosts
                and a_later >= 1
                and state.hits >= params.min_later_positive_hits
            ):
                bg_hits = self._bg_host_hits(
                    term, state, a_pos=a_pos, a_pos_total=a_pos_total, a_bg_total=a_bg_total,
                )
                lift = wilson(a_pos, a_pos_total)[0] / wilson(bg_hits, a_bg_total)[1]
                lb_bg = log_odds_lower_bound(a_pos, a_pos_total, bg_hits, a_bg_total)
                if a_neg_total >= params.neg_min_hosts:
                    # Pre-discovery negatives were never checked for this term.
                    # Pair the host contrast with comparable post-discovery page exposures.
                    lb_neg = min(
                        log_odds_lower_bound(a_pos, a_pos_total, a_neg, a_neg_total),
                        log_odds_lower_bound(state.hits, pos_exp, state.neg_hits, neg_exp),
                    )
                    prec_neg_lb = wilson(a_pos, a_pos + a_neg)[0]
                else:
                    lb_neg = lb_bg
                    prec_neg_lb = 1.0 if a_neg == 0 else wilson(a_pos, a_pos + a_neg)[0]

                if (
                    lift >= params.min_lift
                    and lb_bg >= params.min_log_odds_bg
                    and lb_neg >= params.min_log_odds_neg
                    and prec_neg_lb >= params.min_neg_precision_lb
                ):
                    passes_dual = True

            row: dict[str, object] = {
                "term": term,
                "evidence_status": "pending",
                "tier": "pending",
                "proposal_source": state.source,
                "discovery_positive_hits": 1,
                "positive_hits": state.hits,
                "positive_exposure": pos_exp,
                "positive_rate": state.hits / pos_exp if pos_exp else None,
                "positive_hosts": a_pos,
                "negative_hits": state.neg_hits,
                "negative_exposure": neg_exp,
                "negative_rate": state.neg_hits / neg_exp if neg_exp else None,
                "negative_hosts": a_neg,
                "reference_hits": bg_hits,
                "reference_pages": len(self._bg_snapshot),
                "lift": lift,
                "coherence": 0.0,
                "boundary_entropy": round(be_score, 3),
                "weight": None,
            }
            rows[term] = row
            if passes_dual:
                dual_survivors[term] = {
                    "a_pos": a_pos, "a_bg": bg_hits, "a_neg": a_neg,
                    "lift": lift, "lb_bg": lb_bg, "lb_neg": lb_neg,
                    "prec_neg_lb": prec_neg_lb, "min_be": be_score, "min_uniq": uniq_score,
                }

        # Stage 2: Boundary completeness + Cross-site Term-Term Co-occurrence Correlation
        clean: dict[str, dict[str, object]] = {}
        for term, meta in dual_survivors.items():
            # Reject obvious Japanese particle wrappers when clean stem exists
            if len(term) >= 3 and _JP_PARTICLE_EDGE.search(term):
                stripped = _JP_PARTICLE_EDGE.sub("", term)
                if stripped and (stripped in self.terms or stripped in self.fixed):
                    continue
            # Boundary freedom guard (once enough occurrences exist to judge)
            if meta["min_be"] < params.min_boundary_entropy or meta["min_uniq"] < 2:
                continue

            t_hosts = self.terms[term].pos_hosts
            peer_dices = []
            for peer in dual_survivors:
                if peer == term or peer in term or term in peer:
                    continue
                p_hosts = self.terms[peer].pos_hosts
                inter = len(t_hosts & p_hosts)
                if inter >= 2:
                    peer_dices.append(2.0 * inter / (len(t_hosts) + len(p_hosts)))
            peer_dices.sort(reverse=True)
            coherence = float(sum(peer_dices[:5]) / len(peer_dices[:5])) if peer_dices else 0.0
            known_cooc = sum(1 for kh in self._known_pos_hosts.values() if len(t_hosts & kh) >= 2)

            if not (
                coherence >= params.min_coherence
                or known_cooc >= 1
                or (meta["a_pos"] >= params.tier_a_min_positive_hosts and meta["lb_bg"] >= 3.5)
            ):
                continue

            base_weight = min(2.5, max(0.25, 0.45 * min(meta["lb_bg"], meta["lb_neg"] + 1.5)))
            bg_penalty = 1.0 / (1.0 + 0.12 * (meta["a_bg"] or 0))
            weight = round(min(3.0, base_weight * bg_penalty * (1.0 + 0.5 * coherence)), 3)
            clean[term] = {**meta, "coherence": coherence, "weight": weight}

        # Stage 3: Subsumption & Redundancy Pruning
        dropped: set[str] = set()
        clean_keys = list(clean.keys())
        for short in clean_keys:
            for long in clean_keys:
                if short == long or short not in long:
                    continue
                sh = self.terms[short].pos_hosts
                lh = self.terms[long].pos_hosts
                overlap = len(sh & lh) / len(sh) if sh else 0.0
                dominated = (
                    len(sh) <= len(lh)
                    and overlap >= 2.0 / 3.0
                    and (clean[long]["lift"] or 0.0) >= (clean[short]["lift"] or 0.0)
                    and clean[long]["prec_neg_lb"] >= clean[short]["prec_neg_lb"] - 0.02
                )
                bound_fragment = (
                    overlap >= 0.75
                    and clean[short]["min_be"] + 0.35 < clean[long]["min_be"]
                    and clean[long]["prec_neg_lb"] >= clean[short]["prec_neg_lb"] - 0.05
                )
                # Drop substring fragment when `long` subsumes its hosts or proves `short` is a bound fragment
                if sh and ((len(sh) <= len(lh) and overlap >= 0.90) or dominated or bound_fragment):
                    dropped.add(short)
                # Else if `long` is a narrower extension with no precision gain, drop redundant `long`
                elif clean[long]["prec_neg_lb"] <= clean[short]["prec_neg_lb"] + 0.05 and len(lh) < len(sh):
                    dropped.add(long)

        for term, meta in clean.items():
            if term in dropped:
                continue
            is_tier_a = (
                meta["a_pos"] >= params.tier_a_min_positive_hosts
                and a_neg_total >= params.neg_min_hosts
                and rows[term]["negative_exposure"] >= params.neg_min_hosts
                and meta["prec_neg_lb"] >= params.tier_a_min_neg_precision_lb
                and (meta["a_bg"] == 0 or meta["lift"] >= params.tier_a_min_lift)
            )
            rows[term]["evidence_status"] = "contrasting"
            rows[term]["tier"] = "tier_a" if is_tier_a else "tier_b"
            rows[term]["coherence"] = round(float(meta["coherence"]), 3)
            rows[term]["weight"] = float(meta["weight"])

        self._cached_eval = rows
        self._cached_eval_key = cache_key
        return rows

    def evidence(self, term: str) -> dict[str, object]:
        evaluated = self._evaluate_all()
        if term in evaluated:
            return dict(evaluated[term])
        return {
            "term": term, "evidence_status": "unobserved", "tier": "unobserved",
            "proposal_source": None, "discovery_positive_hits": 0,
            "positive_hits": 0, "positive_exposure": 0, "positive_rate": None,
            "positive_hosts": 0, "negative_hits": 0, "negative_hosts": 0,
            "negative_exposure": 0, "negative_rate": None,
            "reference_hits": None, "reference_pages": len(self._bg_snapshot),
            "lift": None, "coherence": 0.0, "boundary_entropy": 0.0, "weight": None,
        }

    def tier_a_terms(self) -> tuple[tuple[str, float], ...]:
        """High-precision confirmed entities: safe for links, tokenizer dictionary, and page scoring."""
        rows = [r for r in self._evaluate_all().values() if r["tier"] == "tier_a"]
        return tuple((str(r["term"]), float(r["weight"])) for r in sorted(rows, key=_rank_order))

    def tier_b_terms(self) -> tuple[tuple[str, float], ...]:
        """Correlated topic context terms: weighted page scoring only (never link admission)."""
        rows = [r for r in self._evaluate_all().values() if r["tier"] == "tier_b"]
        return tuple((str(r["term"]), float(r["weight"])) for r in sorted(rows, key=_rank_order))

    def contrasting_terms(self) -> tuple[str, ...]:
        """All validated positive terms (Tier-A first, then Tier-B), strongest first."""
        rows = [r for r in self._evaluate_all().values() if r["evidence_status"] == "contrasting"]
        return tuple(str(r["term"]) for r in sorted(rows, key=_rank_order))

    def mined_negative_terms(self, limit: int = 32) -> tuple[str, ...]:
        """Hard-negative disambiguators: frequent across >= neg_min_hosts irrelevant sites, absent in positives."""
        params = self.parameters
        a_neg_total = len(self._neg_hosts)
        a_bg_total = self.background_host_count
        if a_neg_total < params.neg_min_hosts or a_bg_total < params.min_bg_hosts:
            return ()
        cache_key = (self.neg_exposure, self._bg_version)
        if self._cached_neg_key == cache_key:
            return self._cached_neg[:limit]
        if self._neg_bg_cache_version != self._bg_version:
            self._neg_bg_cache.clear()
            self._neg_bg_cache_version = self._bg_version
        eligible = [
            (len(nhosts), term)
            for term, nhosts in self._neg_candidates.items()
            if len(nhosts) >= params.neg_min_hosts and term not in self.terms and not _is_junk_term(term)
        ]
        eligible.sort(key=lambda item: (-item[0], item[1]))
        scored: list[tuple[float, int, str]] = []
        for n_neg, term in eligible[:128]:
            cached = self._neg_bg_cache.get(term)
            if cached is not None:
                cached_hosts, exact = cached
                lb = log_odds_lower_bound(n_neg, a_neg_total, cached_hosts, a_bg_total)
                if exact or lb < 1.2:
                    if lb >= 1.2:
                        scored.append((lb, n_neg, term))
                    continue
            needs_boundary = not has_no_space_content(term)
            bg_hosts: set[int] = set()
            exact = True
            for host_id, tx in self._bg_snapshot:
                if host_id in bg_hosts or not _contains_term(tx, term, needs_boundary=needs_boundary):
                    continue
                bg_hosts.add(host_id)
                if log_odds_lower_bound(n_neg, a_neg_total, len(bg_hosts), a_bg_total) < 1.2:
                    exact = False
                    break
            count = len(bg_hosts)
            self._neg_bg_cache[term] = (count, exact)
            if exact:
                lb = log_odds_lower_bound(n_neg, a_neg_total, count, a_bg_total)
                if lb >= 1.2:
                    scored.append((lb, n_neg, term))
        scored.sort(key=lambda item: (-item[0], -item[1], item[2]))
        self._cached_neg = tuple(term for _, _, term in scored[:64])
        self._cached_neg_key = cache_key
        return self._cached_neg[:limit]

    def audited_profile_weights(self) -> dict[str, float]:
        """Empirical precision weights for base approved profile terms (downweights generic traps like 百合)."""
        weights: dict[str, float] = {}
        if len(self._pos_hosts) < 4 or len(self._neg_hosts) < 10:
            return weights
        for term in self.auditable_approved:
            ap = len(self._profile_pos_hosts[term])
            an = len(self._profile_neg_hosts[term])
            if ap + an >= 4:
                prec = (ap + 1.0) / (ap + an + 2.0)
                weights[term] = round(max(0.1, min(1.5, 2.0 * prec)), 3)
        return weights

    def candidates(self, decisions: Mapping[str, str] | None = None, limit: int = 50) -> dict[str, object]:
        decisions = decisions or {}
        evaluated = self._evaluate_all()
        manual, contrasting, pending = [], [], []
        for term in evaluated.keys() | decisions.keys():
            row = dict(evaluated[term]) if term in evaluated else self.evidence(term)
            decision = decisions.get(term)
            row["status"] = decision or row["evidence_status"]
            if decision:
                manual.append(row)
            elif row["evidence_status"] == "contrasting":
                contrasting.append(row)
            else:
                pending.append(row)
        manual.sort(key=lambda row: row["term"])
        contrasting.sort(key=_rank_order)
        pending.sort(key=lambda row: (
            -self.terms[row["term"]].priority, -(row["lift"] or 0.0), -row["positive_hosts"], row["term"],
        ))
        limit = max(0, min(int(limit), 1_000))
        return {
            "items": manual + contrasting[:limit],
            "candidate_total": len(contrasting),
            "pending_items": pending[:limit],
            "pending_total": len(pending),
            "evidence": {
                "kind": "host_dispersed_dual_contrast_correlated",
                "positive_observations": self.exposure,
                "negative_observations": self.neg_exposure,
                "positive_hosts": len(self._pos_hosts),
                "negative_hosts": len(self._neg_hosts),
                "reference_pages": len(self._bg_snapshot),
                "reference_hosts": self.background_host_count,
                "min_positive_hits": self.parameters.min_positive_hosts,
                "min_lift": self.parameters.min_lift,
            },
        }

    def _resolve_label_host(self, apex_key: int | None) -> int:
        if apex_key is not None:
            return int(apex_key)
        self._synthetic_host += 1
        return self._synthetic_host

    def _resolve_bg_host(self, apex_key: int | None) -> int:
        if apex_key is not None:
            return int(apex_key)
        return -self._bg_seen

    def _cost(self, term: str) -> int:
        return len(term.encode("utf-8")) + 192

    def _prune(self) -> None:
        size = sum(self._cost(term) for term in self.terms)
        if len(self.terms) <= self.parameters.candidate_limit and size <= self.parameters.candidate_bytes:
            return
        ordered = sorted(self.terms, key=lambda term: (
            len(self.terms[term].pos_hosts), self.terms[term].hits, self.terms[term].priority, self.terms[term].birth, term,
        ))
        for term in ordered:
            if len(self.terms) <= self.parameters.candidate_limit and size <= self.parameters.candidate_bytes:
                break
            size -= self._cost(term)
            del self.terms[term]
            self.evictions += 1

    def to_payload(self) -> dict[str, object]:
        return {
            "version": _CHECKPOINT_VERSION,
            "parameters": asdict(self.parameters),
            "fixed": list(self.fixed),
            "primary": list(self.primary),
            "auditable_approved": list(self.auditable_approved),
            "exposure": self.exposure,
            "neg_exposure": self.neg_exposure,
            "pos_hosts": sorted(self._pos_hosts),
            "neg_hosts": sorted(self._neg_hosts),
            "synthetic_host": self._synthetic_host,
            "evictions": self.evictions,
            "profile_pos_hosts": {k: sorted(v) for k, v in sorted(self._profile_pos_hosts.items())},
            "profile_neg_hosts": {k: sorted(v) for k, v in sorted(self._profile_neg_hosts.items())},
            "known_pos_hosts": {k: sorted(v) for k, v in sorted(self._known_pos_hosts.items())},
            "neg_candidates": {k: sorted(v) for k, v in sorted(self._neg_candidates.items())},
            "terms": {
                term: {
                    "source": st.source, "priority": st.priority, "birth": st.birth, "neg_birth": st.neg_birth,
                    "hits": st.hits, "neg_hits": st.neg_hits,
                    "pos_hosts": sorted(st.pos_hosts), "later_pos_hosts": sorted(st.later_pos_hosts),
                    "neg_hosts": sorted(st.neg_hosts),
                    "left_chars": st.left_chars, "right_chars": st.right_chars,
                }
                for term, st in sorted(self.terms.items())
            },
        }

    @classmethod
    def from_payload(cls, payload: Mapping, reference: Iterable[str] = ()) -> TermCandidateEvidence:
        if payload["version"] != _CHECKPOINT_VERSION:
            raise ValueError("unsupported term evidence checkpoint")
        result = cls(
            payload["fixed"], payload["primary"], reference,
            EvidenceParameters(**payload["parameters"]),
            auditable_approved=payload.get("auditable_approved", ()),
        )
        result.exposure = int(payload["exposure"])
        result.neg_exposure = int(payload["neg_exposure"])
        result.evictions = int(payload["evictions"])
        result._synthetic_host = int(payload.get("synthetic_host", 0))
        if min(result.exposure, result.neg_exposure, result.evictions, result._synthetic_host) < 0:
            raise ValueError("invalid term evidence counters")
        result._pos_hosts = {int(h) for h in payload["pos_hosts"]}
        result._neg_hosts = {int(h) for h in payload["neg_hosts"]}
        for k, v in payload.get("profile_pos_hosts", {}).items():
            if k in result._profile_pos_hosts:
                result._profile_pos_hosts[k] = {int(h) for h in v}
        for k, v in payload.get("profile_neg_hosts", {}).items():
            if k in result._profile_neg_hosts:
                result._profile_neg_hosts[k] = {int(h) for h in v}
        for k, v in payload.get("known_pos_hosts", {}).items():
            if k in result._known_pos_hosts:
                result._known_pos_hosts[k] = {int(h) for h in v}
        for k, v in payload.get("neg_candidates", {}).items():
            result._neg_candidates[str(k)] = {int(h) for h in v}
        for term, raw in payload["terms"].items():
            if not term or len(term.encode("utf-8")) > 512 or "\n" in term:
                raise ValueError("invalid term evidence window")
            birth, hits, neg_hits = int(raw["birth"]), int(raw["hits"]), int(raw["neg_hits"])
            # Older checkpoints certify observed hits only; past misses cannot be reconstructed.
            neg_birth = int(raw.get("neg_birth", result.neg_exposure - neg_hits))
            if (min(birth, hits, neg_hits, neg_birth) < 0 or birth > result.exposure
                    or hits > result.exposure - birth or neg_hits > result.neg_exposure - neg_birth):
                raise ValueError("invalid term evidence window")
            result.terms[term] = TermEvidence(
                source=str(raw["source"]),
                priority=float(raw["priority"]),
                birth=birth,
                neg_birth=neg_birth,
                hits=hits,
                neg_hits=neg_hits,
                pos_hosts={int(h) for h in raw["pos_hosts"]},
                later_pos_hosts={int(h) for h in raw["later_pos_hosts"]},
                neg_hosts={int(h) for h in raw["neg_hosts"]},
                left_chars={str(k): int(v) for k, v in raw["left_chars"].items()},
                right_chars={str(k): int(v) for k, v in raw["right_chars"].items()},
            )
        if (
            len(result.terms) > result.parameters.candidate_limit
            or sum(result._cost(t) for t in result.terms) > result.parameters.candidate_bytes
        ):
            raise ValueError("term evidence exceeds capacity")
        return result

    def stats(self) -> dict[str, int]:
        return {
            "candidate_count": len(self.terms),
            "updates": self.exposure + self.neg_exposure,
            "positive_hosts": len(self._pos_hosts),
            "negative_hosts": len(self._neg_hosts),
            "background_pages": len(self._bg_pages),
            "evictions": self.evictions,
            "logical_state_bytes": sum(self._cost(t) for t in self.terms),
        }


__all__ = [
    "EvidenceParameters", "TermCandidateEvidence", "TermEvidence",
    "log_odds_lower_bound", "matched_terms", "term_spans", "wilson",
]
