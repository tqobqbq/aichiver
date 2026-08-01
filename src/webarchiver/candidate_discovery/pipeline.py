from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin

from webarchiver.ai.online_model import predict_reward
from webarchiver.candidate_discovery.config import UrlFilterPolicy, cached_url_filter_policy
from webarchiver.candidate_discovery.fast_feedback import (
    FAST_LANE,
    FastFeedbackDecision,
    choose_fast_feedback,
)
from webarchiver.candidate_discovery.fast_feedback_policy import (
    RUNTIME_FAST_FEEDBACK_PROBABILITIES,
    FastFeedbackProbabilitySnapshot,
    static_probability_snapshot,
)
from webarchiver.candidate_discovery.frontier_gate import eligible_for_frontier
from webarchiver.candidate_discovery.hard_filters import apply_hard_filters
from webarchiver.candidate_discovery.pending import PENDING_TRAINING_FEATURES
from webarchiver.candidate_discovery.priority import fuse_priority
from webarchiver.candidate_discovery.rule_scorer import score_candidate
from webarchiver.candidate_discovery.types import (
    DiscoveredUrlStage,
    FastFeedbackClass,
    HtmlDiscoveryContext,
    UrlCandidate,
)
from webarchiver.parsing.links import extract_links
from webarchiver.scoring.scale import clamp_score
from webarchiver.scoring.topic_profile import TopicProfile
from webarchiver.script_runtime.url_pool import UrlWriteSetFull
from webarchiver.settings import get_settings

if TYPE_CHECKING:
    from selectolax.parser import HTMLParser


@dataclass(slots=True)
class DiscoveryIngestResult:
    discovered: list[dict[str, object]]
    fast_feedback_url_id: int | None
    diagnostics: list[dict[str, object]] = field(default_factory=list)
    fast_feedback: dict[str, object] = field(default_factory=dict)


def admit_probability(score: int, *, threshold: int, floor: int) -> float:
    """Score-to-probability admission: >=threshold certain, <floor never, linear between."""
    if score >= threshold:
        return 1.0
    if score < floor:
        return 0.0
    return (score - floor) / (threshold - floor)


class DiscoveredUrlIngestor:
    def __init__(
        self,
        *,
        policy: UrlFilterPolicy | None = None,
        rng: random.Random | None = None,
        probability_provider: Callable[[], FastFeedbackProbabilitySnapshot] | None = None,
    ) -> None:
        injected_policy = policy is not None
        self.policy = policy or cached_url_filter_policy()
        self.rng = rng or random.Random()
        if probability_provider is not None:
            self._probability_provider = probability_provider
        elif injected_policy:
            snapshot = static_probability_snapshot(self.policy.fast_feedback_probabilities)
            self._probability_provider = lambda: snapshot
        else:
            self._probability_provider = RUNTIME_FAST_FEEDBACK_PROBABILITIES.snapshot

    def ingest_html_links(
        self,
        ctx: Any,
        *,
        source_url: str,
        html: str,
        topic_profile: TopicProfile | None,
        source_page_score: int,
        document: HTMLParser | None = None,
        extract_candidates: Callable[[HtmlDiscoveryContext], list[UrlCandidate]] | None = None,
        evaluate_candidate: Callable[
            [UrlCandidate, HtmlDiscoveryContext], UrlCandidate
        ]
        | None = None,
    ) -> DiscoveryIngestResult:
        if not html:
            return DiscoveryIngestResult(
                discovered=[],
                fast_feedback_url_id=None,
                diagnostics=[{"stage": "extract", "status": "skipped", "reason": "empty_html"}],
            )
        context = HtmlDiscoveryContext(
            source_url=source_url,
            html=html,
            source_page_score=source_page_score,
            topic_profile=topic_profile,
            policy=self.policy,
            preparsed_document=document,
        )
        extractor = extract_candidates or extract_html_url_candidates
        evaluator = evaluate_candidate or evaluate_html_url_candidate
        candidates = extractor(context)
        scored = self._evaluate_html_candidates(candidates, context=context, evaluator=evaluator)
        admitted = self._admit(ctx, scored)
        fast_feedback_url_id, fast_feedback = self._select_fast_feedback(ctx, admitted)
        return DiscoveryIngestResult(
            discovered=[self._serialize_candidate(candidate) for candidate in admitted],
            fast_feedback_url_id=fast_feedback_url_id,
            diagnostics=self._diagnose_candidates(
                scored,
                fast_feedback_url_id=fast_feedback_url_id,
            ),
            fast_feedback=fast_feedback.as_dict(),
        )

    def ingest_network_urls(
        self,
        ctx: Any,
        *,
        raw_urls: list[object],
        source_page_score: int = 0,
    ) -> DiscoveryIngestResult:
        candidates: list[UrlCandidate] = []
        seen: set[str] = set()
        seen_canonical: set[str] = set()
        for raw_url in raw_urls:
            if not isinstance(raw_url, str) or not raw_url or raw_url in seen:
                continue
            seen.add(raw_url)
            candidate = UrlCandidate(
                url=raw_url,
                source_url=raw_url,
                source_attr="network",
                source_selector="playwright",
                raw_value=raw_url,
            )
            candidate = apply_hard_filters(candidate, self.policy)
            _mark_canonical_duplicate(candidate, seen_canonical)
            if candidate.accepted:
                self._score_as_asset(candidate, source_page_score)
            candidates.append(candidate)
        admitted = self._admit(ctx, candidates)
        return DiscoveryIngestResult(
            discovered=[self._serialize_candidate(candidate) for candidate in admitted],
            fast_feedback_url_id=None,
            diagnostics=self._diagnose_candidates(
                candidates,
                fast_feedback_url_id=None,
                extract_stage="network_extract",
            ),
        )

    def _evaluate_html_candidates(
        self,
        candidates: list[UrlCandidate],
        *,
        context: HtmlDiscoveryContext,
        evaluator: Callable[[UrlCandidate, HtmlDiscoveryContext], UrlCandidate],
    ) -> list[UrlCandidate]:
        scored: list[UrlCandidate] = []
        for candidate in candidates:
            candidate = evaluator(candidate, context)
            if not isinstance(candidate, UrlCandidate):
                raise TypeError("evaluate_url_candidate must return UrlCandidate")
            scored.append(candidate)
        _mark_weaker_canonical_duplicates(scored)
        return scored

    def _score_as_asset(self, candidate: UrlCandidate, source_page_score: int) -> None:
        """Assets ride their source page's relevance, minus the fetch cost."""
        asset_score = clamp_score(source_page_score - self.policy.asset_cost_penalty)
        candidate.score.priority_score = asset_score
        candidate.score.rule_score = asset_score

    def _admit(self, ctx: Any, scored: list[UrlCandidate]) -> list[UrlCandidate]:
        """Probability admission into `urls`; hard-rejected candidates never enter."""
        admitted: list[UrlCandidate] = []
        candidates = sorted(
            (candidate for candidate in scored if candidate.accepted),
            key=lambda candidate: -candidate.score.priority_score,
        )
        banded: list[tuple[UrlCandidate, float]] = []
        for candidate in candidates:
            probability = admit_probability(
                candidate.score.priority_score,
                threshold=self.policy.admit_threshold,
                floor=self.policy.admit_floor,
            )
            if probability >= 1.0:
                self._ingest_admitted(ctx, candidate, admitted, probabilistic=False)
            elif probability <= 0.0:
                candidate.admission_reason = "below-floor"
            else:
                banded.append((candidate, probability))
        # The [L,T) band draws in random order: consuming the quota by rank
        # would spend it just under the threshold and censor the low tail.
        self.rng.shuffle(banded)
        quota = self.policy.probabilistic_admit_per_page
        for candidate, probability in banded:
            if quota <= 0:
                candidate.admission_reason = "probability-quota-exhausted"
            elif self.rng.random() >= probability:
                candidate.admission_reason = "probability-not-selected"
            elif self._ingest_admitted(ctx, candidate, admitted, probabilistic=True):
                quota -= 1
        if admitted:
            self._flush_discovered_urls(ctx, admitted, force=True)
            unresolved = [
                candidate
                for candidate in admitted
                if not _is_persisted_url_id(candidate.url_id)
            ]
            if unresolved:
                raise RuntimeError("discovery batch completed without persisted URL ids")
        return admitted

    def _ingest_admitted(
        self,
        ctx: Any,
        candidate: UrlCandidate,
        admitted: list[UrlCandidate],
        *,
        probabilistic: bool,
    ) -> bool:
        limit = min(
            self.policy.page_admit_safety_limit,
            int(get_settings().max_link_candidates_per_page),
        )
        if len(admitted) >= limit:
            candidate.admission_reason = "safety-limit"
            return False
        if not eligible_for_frontier(ctx, candidate.url):
            candidate.admission_reason = "domain-gate"
            return False
        try:
            staged = ctx.ingest_discovered_url(
                candidate.url,
                score=candidate.score.priority_score,
                topic_score=candidate.score.relevance_score,
                uncertainty=candidate.score.uncertainty_score,
            )
        except UrlWriteSetFull:
            self._flush_discovered_urls(ctx, admitted, force=True)
            staged = ctx.ingest_discovered_url(
                candidate.url,
                score=candidate.score.priority_score,
                topic_score=candidate.score.relevance_score,
                uncertainty=candidate.score.uncertainty_score,
            )
        if not isinstance(staged, DiscoveredUrlStage):
            raise TypeError("ingest_discovered_url must return DiscoveredUrlStage")
        if not staged.accepted:
            candidate.admission_reason = "ingest-skipped"
            return False
        candidate.url = staged.canonical_url
        candidate.url_id = staged.url_id
        candidate.fast_feedback_class = staged.fast_feedback_class
        candidate.admission_reason = "probabilistic" if probabilistic else "score-threshold"
        admitted.append(candidate)
        self._flush_discovered_urls(ctx, admitted, force=False)
        return True

    def _flush_discovered_urls(
        self,
        ctx: Any,
        admitted: list[UrlCandidate],
        *,
        force: bool,
    ) -> None:
        unresolved = [
            candidate
            for candidate in admitted
            if not _is_persisted_url_id(candidate.url_id)
        ]
        if not unresolved:
            return
        flush = getattr(ctx, "flush_discovered_urls", None)
        if not callable(flush):
            return
        if not force:
            should_flush = getattr(ctx, "should_flush_discovered_urls", None)
            if not callable(should_flush) or not should_flush():
                return
        flush(unresolved)
        _preserve_first_page_history_class(admitted)
        if any(not _is_persisted_url_id(candidate.url_id) for candidate in unresolved):
            raise RuntimeError("discovery batch completed without persisted URL ids")

    def _select_fast_feedback(
        self,
        ctx: Any,
        admitted: list[UrlCandidate],
    ) -> tuple[int | None, FastFeedbackDecision]:
        """Publish the lane id and its served snapshot as one handoff."""
        _ = ctx
        decision = choose_fast_feedback(
            admitted,
            policy=self.policy,
            rng=self.rng,
            probabilities=self._probability_provider(),
        )
        choice = decision.candidate
        if choice is None or choice.url_id is None:
            return None, decision
        def prepare() -> int | None:
            pending = PENDING_TRAINING_FEATURES.put(
                choice.url_id,
                x=choice.score.feature_vector,
                served_expected_reward=choice.score.ml_score,
                served_confidence=choice.score.ml_confidence,
            )
            return pending.attempt_id if pending is not None else None

        if FAST_LANE.push(choice.url_id, prepare=prepare):
            return choice.url_id, replace(decision, reason="published")
        return None, replace(decision, reason="publish_rejected")

    def _serialize_candidate(self, candidate: UrlCandidate) -> dict[str, object]:
        return {
            "url": candidate.url,
            "url_id": candidate.url_id,
            "source_attr": candidate.source_attr,
            "source_selector": candidate.source_selector,
            "reason": f"discovered_{candidate.source_attr}",
            "admission": candidate.admission_reason,
            "fast_feedback_class": (
                candidate.fast_feedback_class.value if candidate.fast_feedback_class else None
            ),
            "priority_score": candidate.score.priority_score,
            "topic_score": candidate.score.relevance_score,
            "uncertainty_score": candidate.score.uncertainty_score,
            "ml_confidence": candidate.score.ml_confidence,
            "ml_evidence_count": candidate.score.ml_evidence_count,
            "ml_feature_coverage": candidate.score.ml_feature_coverage,
            "ml_channel_coverage": candidate.score.ml_channel_coverage,
            "ml_estimated_accuracy": candidate.score.ml_estimated_accuracy,
        }

    def _diagnose_candidates(
        self,
        candidates: list[UrlCandidate],
        *,
        fast_feedback_url_id: int | None,
        extract_stage: str = "extract",
    ) -> list[dict[str, object]]:
        return [
            _candidate_diagnostic(
                candidate,
                fast_feedback_url_id=fast_feedback_url_id,
                extract_stage=extract_stage,
            )
            for candidate in candidates
        ]


def _mark_canonical_duplicate(candidate: UrlCandidate, seen_canonical: set[str]) -> None:
    if not candidate.accepted or not candidate.canonical_key:
        return
    if candidate.canonical_key in seen_canonical:
        candidate.decision = "hard_rejected"
        candidate.reject_reason = "duplicate-canonical-url"
    else:
        seen_canonical.add(candidate.canonical_key)


def _mark_weaker_canonical_duplicates(candidates: list[UrlCandidate]) -> None:
    """Keep the strongest HTML occurrence after every occurrence is evaluated.

    The same target often appears in navigation and main content. Deduplicating
    during extraction would discard the later DOM evidence before a script can
    judge it, so HTML candidates compete only after their structure-aware
    scores are available.
    """

    winners: dict[str, UrlCandidate] = {}
    for candidate in candidates:
        if not candidate.accepted or not candidate.canonical_key:
            continue
        current = winners.get(candidate.canonical_key)
        if current is None:
            winners[candidate.canonical_key] = candidate
            continue
        if _candidate_evidence_rank(candidate) > _candidate_evidence_rank(current):
            _reject_as_canonical_duplicate(current)
            winners[candidate.canonical_key] = candidate
        else:
            _reject_as_canonical_duplicate(candidate)


def _candidate_evidence_rank(candidate: UrlCandidate) -> tuple[int, int, int]:
    return (
        candidate.score.priority_score,
        candidate.score.relevance_score,
        candidate.score.discovery_score,
    )


def _reject_as_canonical_duplicate(candidate: UrlCandidate) -> None:
    candidate.decision = "hard_rejected"
    candidate.reject_reason = "duplicate-canonical-url"


def extract_html_url_candidates(context: HtmlDiscoveryContext) -> list[UrlCandidate]:
    """Extract transient URL candidates while retaining link/DOM evidence."""

    candidates: list[UrlCandidate] = []
    for link in extract_links(
        context.source_url,
        context.html,
        document=context.document,
    ):
        if link.raw_href.strip().startswith("#"):
            continue
        candidates.append(
            UrlCandidate(
                url=link.target_url,
                source_url=context.source_url,
                source_attr="href",
                source_selector="a[href]",
                raw_value=link.raw_href,
                anchor_text=link.anchor_text,
                surrounding_text=link.surrounding_text,
                dom=link.dom,
            )
        )
    for selector, attr in (
        ("img[src]", "src"),
        ("script[src]", "src"),
        ("link[href]", "href"),
        ("iframe[src]", "src"),
    ):
        for node in context.document.css(selector):
            value = node.attributes.get(attr)
            if not value or str(value).strip().startswith("#"):
                continue
            absolute_url = urljoin(context.source_url, value)
            candidates.append(
                UrlCandidate(
                    url=absolute_url,
                    source_url=context.source_url,
                    source_attr=attr,
                    source_selector=selector,
                    raw_value=value,
                )
            )
    return candidates


def evaluate_html_url_candidate(
    candidate: UrlCandidate,
    context: HtmlDiscoveryContext,
) -> UrlCandidate:
    """Score visible link evidence independently from the URL safety gate."""

    if candidate.source_selector != "a[href]":
        candidate = apply_hard_filters(candidate, context.policy)
        if candidate.rejected:
            return candidate
        asset_score = clamp_score(
            context.source_page_score - context.policy.asset_cost_penalty
        )
        candidate.score.priority_score = asset_score
        candidate.score.rule_score = asset_score
        return candidate
    candidate = score_candidate(
        candidate,
        topic_profile=context.topic_profile,
        source_page_score=context.source_page_score,
    )
    prediction = predict_reward(candidate.score.feature_vector)
    candidate.score.ml_score = prediction.expected_reward
    candidate.score.ml_confidence = prediction.confidence
    candidate.score.ml_evidence_count = prediction.evidence_count
    candidate.score.ml_feature_coverage = prediction.feature_coverage
    candidate.score.ml_channel_coverage = dict(prediction.channel_coverage)
    candidate.score.ml_estimated_accuracy = prediction.estimated_accuracy
    candidate.score.uncertainty_score = round((1.0 - prediction.confidence) * 100)
    candidate.score.priority_score = fuse_priority(
        candidate.score.rule_score,
        candidate.score.ml_score,
        confidence=candidate.score.ml_confidence,
        scale=context.policy.ml_priority_scale,
    )
    # Safety filtering is deliberately last: it may prevent a fetch, but it
    # must not erase the DOM-only topic judgment or turn it into a negative.
    return apply_hard_filters(candidate, context.policy)


def _candidate_diagnostic(
    candidate: UrlCandidate,
    *,
    fast_feedback_url_id: int | None,
    extract_stage: str,
) -> dict[str, object]:
    admitted = _is_persisted_url_id(candidate.url_id)
    has_topic_score = bool(candidate.score.feature_vector)
    if candidate.rejected and not has_topic_score:
        score_step: dict[str, object] = {
            "stage": "score",
            "status": "skipped",
            "reason": candidate.reject_reason or "rejected",
        }
    else:
        score_step = {
            "stage": "score",
            "status": "scored" if candidate.accepted else "scored_then_rejected",
            "reason": (
                "rule_ml_scored"
                if candidate.accepted
                else "rule_ml_scored_before_safety_gate"
            ),
            "rule_score": candidate.score.rule_score,
            "ml_score": candidate.score.ml_score,
            "ml_confidence": candidate.score.ml_confidence,
            "ml_evidence_count": candidate.score.ml_evidence_count,
            "ml_feature_coverage": candidate.score.ml_feature_coverage,
            "ml_channel_coverage": candidate.score.ml_channel_coverage,
            "ml_estimated_accuracy": candidate.score.ml_estimated_accuracy,
        }
    return {
        "url": candidate.url,
        "raw_value": candidate.raw_value,
        "source_attr": candidate.source_attr,
        "source_selector": candidate.source_selector,
        "dom_region": candidate.dom.region if candidate.dom else None,
        "decision": candidate.decision,
        "reject_reason": candidate.reject_reason,
        "priority_score": candidate.score.priority_score,
        "topic_score": candidate.score.relevance_score,
        "uncertainty_score": candidate.score.uncertainty_score,
        "ml_confidence": candidate.score.ml_confidence,
        "ml_evidence_count": candidate.score.ml_evidence_count,
        "ml_feature_coverage": candidate.score.ml_feature_coverage,
        "ml_channel_coverage": candidate.score.ml_channel_coverage,
        "ml_estimated_accuracy": candidate.score.ml_estimated_accuracy,
        "admitted": admitted,
        "admission_reason": candidate.admission_reason,
        "fast_feedback_class": (
            candidate.fast_feedback_class.value if candidate.fast_feedback_class else None
        ),
        "fast_feedback": admitted and candidate.url_id == fast_feedback_url_id,
        "steps": [
            {
                "stage": extract_stage,
                "status": "candidate",
                "reason": f"discovered_{candidate.source_attr}",
            },
            {
                "stage": "normalize_filter",
                "status": candidate.decision,
                "reason": candidate.reject_reason or "passed",
            },
            score_step,
            {
                "stage": "admission",
                "status": "admitted" if admitted else "not_admitted",
                "reason": candidate.admission_reason or candidate.reject_reason or "not_admitted",
            },
        ],
    }


def _is_persisted_url_id(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _preserve_first_page_history_class(candidates: list[UrlCandidate]) -> None:
    """Keep one target's pre-page history stable across bounded flushes.

    Route scripts can canonicalize two distinct source URLs to one persisted
    URL id.  Without this reconciliation, the first batch would classify a new
    target as ``NEW`` while a later batch would see the row inserted by this
    same page and misclassify the alias as ``EXISTING_UNFETCHED``.
    """

    first_class_by_url_id: dict[int, FastFeedbackClass | None] = {}
    for candidate in candidates:
        url_id = candidate.url_id
        if not _is_persisted_url_id(url_id):
            continue
        assert isinstance(url_id, int)
        if url_id not in first_class_by_url_id:
            first_class_by_url_id[url_id] = candidate.fast_feedback_class
            continue
        first_class = first_class_by_url_id[url_id]
        if first_class is not None:
            candidate.fast_feedback_class = first_class
