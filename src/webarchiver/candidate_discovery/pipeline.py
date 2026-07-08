from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

from selectolax.parser import HTMLParser

from webarchiver.ai.online_model import predict_expected_reward
from webarchiver.candidate_discovery.config import UrlFilterPolicy, cached_url_filter_policy
from webarchiver.candidate_discovery.fast_feedback import FAST_LANE, choose_fast_feedback
from webarchiver.candidate_discovery.frontier_gate import apex_domain_id, eligible_for_frontier
from webarchiver.candidate_discovery.hard_filters import apply_hard_filters, is_asset_url
from webarchiver.candidate_discovery.pending import PENDING_TRAINING_FEATURES
from webarchiver.candidate_discovery.rule_scorer import score_candidate
from webarchiver.candidate_discovery.types import UrlCandidate
from webarchiver.parsing.links import extract_links
from webarchiver.scoring.scale import clamp_score
from webarchiver.scoring.topic_link_scorer import TopicScorerParameters
from webarchiver.scoring.topic_profile import TopicProfile


@dataclass(slots=True)
class DiscoveryIngestResult:
    discovered: list[dict[str, object]]
    fast_feedback_url_id: int | None
    diagnostics: list[dict[str, object]] = field(default_factory=list)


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
    ) -> None:
        self.policy = policy or cached_url_filter_policy()
        self.rng = rng or random.Random()

    def ingest_html_links(
        self,
        ctx: Any,
        *,
        source_url: str,
        html: str,
        topic_profile: TopicProfile | None,
        scorer_parameters: TopicScorerParameters,
        source_page_score: int,
    ) -> DiscoveryIngestResult:
        if not html:
            return DiscoveryIngestResult(
                discovered=[],
                fast_feedback_url_id=None,
                diagnostics=[{"stage": "extract", "status": "skipped", "reason": "empty_html"}],
            )
        candidates = self._build_candidates(source_url, html)
        scored = self._score_candidates(
            candidates,
            topic_profile=topic_profile,
            scorer_parameters=scorer_parameters,
            source_page_score=source_page_score,
        )
        admitted = self._admit(ctx, scored)
        fast_feedback_url_id = self._select_fast_feedback(ctx, admitted)
        return DiscoveryIngestResult(
            discovered=[self._serialize_candidate(candidate) for candidate in admitted],
            fast_feedback_url_id=fast_feedback_url_id,
            diagnostics=self._diagnose_candidates(scored, fast_feedback_url_id=fast_feedback_url_id),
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
            diagnostics=self._diagnose_candidates(candidates, fast_feedback_url_id=None, extract_stage="network_extract"),
        )

    def _build_candidates(self, source_url: str, html: str) -> list[UrlCandidate]:
        candidates: list[UrlCandidate] = []
        seen: set[str] = set()
        for link in extract_links(source_url, html):
            if link.raw_href.strip().startswith("#") or link.target_url in seen:
                continue
            seen.add(link.target_url)
            candidates.append(
                UrlCandidate(
                    url=link.target_url,
                    source_url=source_url,
                    source_attr="href",
                    source_selector="a[href]",
                    raw_value=link.raw_href,
                    anchor_text=link.anchor_text,
                    surrounding_text=link.surrounding_text,
                    dom_region=link.dom_region,
                    rel=link.rel,
                )
            )
        tree = HTMLParser(html)
        for selector, attr in (("img[src]", "src"), ("script[src]", "src"), ("link[href]", "href"), ("iframe[src]", "src")):
            for node in tree.css(selector):
                value = node.attributes.get(attr)
                if not value or str(value).strip().startswith("#"):
                    continue
                absolute_url = urljoin(source_url, value)
                if absolute_url in seen:
                    continue
                seen.add(absolute_url)
                candidates.append(
                    UrlCandidate(
                        url=absolute_url,
                        source_url=source_url,
                        source_attr=attr,
                        source_selector=selector,
                        raw_value=value,
                    )
                )
        return candidates

    def _score_candidates(
        self,
        candidates: list[UrlCandidate],
        *,
        topic_profile: TopicProfile | None,
        scorer_parameters: TopicScorerParameters,
        source_page_score: int,
    ) -> list[UrlCandidate]:
        scored: list[UrlCandidate] = []
        seen_canonical: set[str] = set()
        for candidate in candidates:
            candidate = apply_hard_filters(candidate, self.policy)
            _mark_canonical_duplicate(candidate, seen_canonical)
            if candidate.rejected:
                scored.append(candidate)
                continue
            if is_asset_url(candidate.url, self.policy):
                self._score_as_asset(candidate, source_page_score)
            else:
                candidate = score_candidate(
                    candidate,
                    topic_profile=topic_profile,
                    scorer_parameters=scorer_parameters,
                    source_page_score=source_page_score,
                )
                candidate.score.ml_score = predict_expected_reward(candidate.score.feature_vector)
                candidate.score.priority_score = clamp_score(candidate.score.rule_score + candidate.score.ml_score * 20.0)
            scored.append(candidate)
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
            key=lambda candidate: (-candidate.score.priority_score, candidate.url),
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
        return admitted

    def _ingest_admitted(
        self,
        ctx: Any,
        candidate: UrlCandidate,
        admitted: list[UrlCandidate],
        *,
        probabilistic: bool,
    ) -> bool:
        if len(admitted) >= self.policy.page_admit_safety_limit:
            candidate.admission_reason = "safety-limit"
            return False
        if not eligible_for_frontier(ctx, candidate.url):
            candidate.admission_reason = "domain-gate"
            return False
        url_row = ctx.ingest_discovered_url(candidate.url, method_name="get")
        url_id = getattr(url_row, "id", None)
        if url_id is None:
            candidate.admission_reason = "ingest-skipped"
            return False
        candidate.url_id = int(url_id)
        candidate.admission_reason = "probabilistic" if probabilistic else "score-threshold"
        url_row.score = candidate.score.priority_score
        url_row.topic_score = candidate.score.relevance_score
        url_row.uncertainty = candidate.score.uncertainty_score
        admitted.append(candidate)
        return True

    def _select_fast_feedback(self, ctx: Any, admitted: list[UrlCandidate]) -> int | None:
        """push_front must succeed before the features are cached — order is the contract."""
        choice = choose_fast_feedback(admitted, policy=self.policy, rng=self.rng)
        if choice is None or choice.url_id is None:
            return None
        if not FAST_LANE.push(choice.url_id):
            return None
        PENDING_TRAINING_FEATURES.put(
            choice.url_id,
            apex_domain_id=apex_domain_id(ctx, choice.url),
            x=choice.score.feature_vector,
        )
        return choice.url_id

    def _serialize_candidate(self, candidate: UrlCandidate) -> dict[str, object]:
        return {
            "url": candidate.url,
            "url_id": candidate.url_id,
            "source_attr": candidate.source_attr,
            "source_selector": candidate.source_selector,
            "reason": f"discovered_{candidate.source_attr}",
            "admission": candidate.admission_reason,
            "priority_score": candidate.score.priority_score,
            "topic_score": candidate.score.relevance_score,
            "uncertainty_score": candidate.score.uncertainty_score,
        }

    def _diagnose_candidates(
        self,
        candidates: list[UrlCandidate],
        *,
        fast_feedback_url_id: int | None,
        extract_stage: str = "extract",
    ) -> list[dict[str, object]]:
        return [
            _candidate_diagnostic(candidate, fast_feedback_url_id=fast_feedback_url_id, extract_stage=extract_stage)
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


def _candidate_diagnostic(
    candidate: UrlCandidate,
    *,
    fast_feedback_url_id: int | None,
    extract_stage: str,
) -> dict[str, object]:
    admitted = candidate.url_id is not None
    if candidate.rejected:
        score_step: dict[str, object] = {
            "stage": "score",
            "status": "skipped",
            "reason": candidate.reject_reason or "rejected",
        }
    else:
        score_step = {
            "stage": "score",
            "status": "scored",
            "reason": "rule_ml_scored",
            "rule_score": candidate.score.rule_score,
            "ml_score": candidate.score.ml_score,
        }
    return {
        "url": candidate.url,
        "raw_value": candidate.raw_value,
        "source_attr": candidate.source_attr,
        "source_selector": candidate.source_selector,
        "decision": candidate.decision,
        "reject_reason": candidate.reject_reason,
        "penalties": list(candidate.penalty_reasons),
        "priority_score": candidate.score.priority_score,
        "topic_score": candidate.score.relevance_score,
        "uncertainty_score": candidate.score.uncertainty_score,
        "admitted": admitted,
        "admission_reason": candidate.admission_reason,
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
