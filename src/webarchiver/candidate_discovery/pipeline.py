from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

from selectolax.parser import HTMLParser

from webarchiver.candidate_discovery.config import UrlFilterPolicy, cached_url_filter_policy
from webarchiver.candidate_discovery.exploration import choose_probe
from webarchiver.candidate_discovery.frontier_gate import apex_domain_id, eligible_for_frontier
from webarchiver.candidate_discovery.hard_filters import apply_hard_filters
from webarchiver.ai.online_model import predict_expected_reward
from webarchiver.candidate_discovery.pending import PENDING_PROBES
from webarchiver.candidate_discovery.rule_scorer import score_candidate
from webarchiver.candidate_discovery.types import UrlCandidate
from webarchiver.parsing.links import extract_links
from webarchiver.scoring.topic_link_scorer import TopicScorerParameters
from webarchiver.scoring.topic_profile import TopicProfile


@dataclass(slots=True)
class DiscoveryIngestResult:
    discovered: list[dict[str, object]]
    accepted_count: int
    probe_url_id: int | None
    diagnostics: list[dict[str, object]] = field(default_factory=list)


class DiscoveredUrlIngestor:
    def __init__(
        self,
        *,
        policy: UrlFilterPolicy | None = None,
        rng: random.Random | None = None,
        ensure_frontier_state_fn: Any | None = None,
    ) -> None:
        self.policy = policy or cached_url_filter_policy()
        self.rng = rng or random.Random()
        self.ensure_frontier_state_fn = ensure_frontier_state_fn

    def ingest_html_links(
        self,
        ctx: Any,
        *,
        capture_id: int,
        source_url: str,
        html: str,
        topic_profile: TopicProfile | None,
        scorer_parameters: TopicScorerParameters,
        source_page_score: int,
    ) -> DiscoveryIngestResult:
        if not html:
            return DiscoveryIngestResult(
                discovered=[],
                accepted_count=0,
                probe_url_id=None,
                diagnostics=[{"stage": "extract", "status": "skipped", "reason": "empty_html"}],
            )
        candidates = self._build_candidates(source_url, html)
        scored = self._score_candidates(
            candidates,
            topic_profile=topic_profile,
            scorer_parameters=scorer_parameters,
            source_page_score=source_page_score,
        )
        accepted = self._accepted_candidates(scored)
        probe = choose_probe(scored, policy=self.policy, rng=self.rng)
        admitted = _dedupe_candidates([*accepted, *([probe] if probe is not None else [])])
        frontier_url_ids, accepted_count, probe_url_id = self._ingest_candidates(
            ctx,
            admitted,
            capture_id=capture_id,
            source_capture_kind="get",
            accepted_urls={candidate.url for candidate in accepted},
            probe=probe,
        )
        return DiscoveryIngestResult(
            discovered=[self._serialize_candidate(candidate) for candidate in admitted if candidate.url in frontier_url_ids],
            accepted_count=accepted_count,
            probe_url_id=probe_url_id,
            diagnostics=self._diagnose_candidates(
                scored,
                accepted_urls={candidate.url for candidate in accepted},
                admitted_urls=set(frontier_url_ids),
                probe=probe,
            ),
        )

    def ingest_network_urls(
        self,
        ctx: Any,
        *,
        raw_urls: list[object],
        source_capture_id: int | None,
    ) -> DiscoveryIngestResult:
        candidates: list[UrlCandidate] = []
        seen: set[str] = set()
        for raw_url in raw_urls:
            if not isinstance(raw_url, str) or not raw_url:
                continue
            if raw_url in seen:
                continue
            seen.add(raw_url)
            candidate = UrlCandidate(
                url=raw_url,
                source_url=raw_url,
                source_attr="network",
                source_selector="playwright",
                raw_value=raw_url,
                suggested_priority=35,
            )
            candidate = apply_hard_filters(candidate, self.policy)
            candidate.score.priority_score = 35 if candidate.decision == "accepted" else 0
            candidate.score.rule_score = candidate.score.priority_score
            candidates.append(candidate)
        accepted = self._accepted_candidates(candidates)
        frontier_url_ids, accepted_count, _probe_url_id = self._ingest_candidates(
            ctx,
            accepted,
            capture_id=source_capture_id,
            source_capture_kind="get",
            accepted_urls={candidate.url for candidate in accepted},
            probe=None,
        )
        return DiscoveryIngestResult(
            discovered=[self._serialize_candidate(candidate) for candidate in accepted if candidate.url in frontier_url_ids],
            accepted_count=accepted_count,
            probe_url_id=None,
            diagnostics=self._diagnose_candidates(
                candidates,
                accepted_urls={candidate.url for candidate in accepted},
                admitted_urls=set(frontier_url_ids),
                probe=None,
                extract_stage="network_extract",
            ),
        )

    def _build_candidates(self, source_url: str, html: str) -> list[UrlCandidate]:
        link_context_by_url: dict[str, dict[str, str | None]] = {}
        for link in extract_links(source_url, html):
            link_context_by_url.setdefault(
                link.target_url,
                {
                    "anchor_text": link.anchor_text,
                    "surrounding_text": link.surrounding_text,
                    "dom_region": link.dom_region,
                    "rel": link.rel,
                },
            )
        tree = HTMLParser(html)
        candidates: list[UrlCandidate] = []
        seen: set[str] = set()
        for selector, attr in (("a[href]", "href"), ("img[src]", "src"), ("script[src]", "src"), ("link[href]", "href"), ("iframe[src]", "src")):
            for node in tree.css(selector):
                value = node.attributes.get(attr)
                if str(value).strip().startswith("#"):
                    continue
                if not value:
                    continue
                absolute_url = urljoin(source_url, value)
                if absolute_url in seen:
                    continue
                seen.add(absolute_url)
                context = link_context_by_url.get(absolute_url, {})
                candidates.append(
                    UrlCandidate(
                        url=absolute_url,
                        source_url=source_url,
                        source_attr=attr,
                        source_selector=selector,
                        raw_value=value,
                        anchor_text=context.get("anchor_text"),
                        surrounding_text=context.get("surrounding_text"),
                        dom_region=context.get("dom_region"),
                        rel=context.get("rel"),
                        suggested_priority=50 if attr == "href" else 25 if attr == "src" else 20,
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
            if candidate.canonical_key and candidate.canonical_key in seen_canonical:
                candidate.decision = "soft_rejected"
                candidate.reject_reason = "duplicate-canonical-url"
            if candidate.canonical_key:
                seen_canonical.add(candidate.canonical_key)
            candidate = score_candidate(
                candidate,
                topic_profile=topic_profile,
                scorer_parameters=scorer_parameters,
                source_page_score=source_page_score,
            )
            ml_score = predict_expected_reward(candidate.score.feature_vector)
            candidate.score.ml_score = ml_score
            candidate.score.priority_score = max(
                0,
                round(candidate.score.rule_score + ml_score * 20.0),
            )
            scored.append(candidate)
        return scored

    def _accepted_candidates(self, candidates: list[UrlCandidate]) -> list[UrlCandidate]:
        accepted = [candidate for candidate in candidates if candidate.decision == "accepted"]
        accepted.sort(key=lambda candidate: (-candidate.score.priority_score, candidate.url))
        return accepted[: self.policy.accepted_per_page_limit]

    def _ingest_candidates(
        self,
        ctx: Any,
        candidates: list[UrlCandidate],
        *,
        capture_id: int | None,
        source_capture_kind: str,
        accepted_urls: set[str],
        probe: UrlCandidate | None,
    ) -> tuple[dict[str, int], int, int | None]:
        url_ids: dict[str, int] = {}
        accepted_count = 0
        probe_url_id = None
        for candidate in candidates:
            is_accepted = candidate.url in accepted_urls
            is_probe = probe is not None and candidate.url == probe.url
            if not is_accepted and is_probe and not eligible_for_frontier(ctx, candidate.url):
                continue
            url_row = ctx.ingest_discovered_url(candidate.url, method_name="get")
            url_id = getattr(url_row, "id", None)
            if url_id is None:
                continue
            if not eligible_for_frontier(ctx, candidate.url):
                continue
            if is_probe:
                candidate.score.priority_score = max(candidate.score.priority_score, 10_000)
            url_ids[candidate.url] = int(url_id)
            _ensure_topic_frontier_state(
                ctx,
                url_id=int(url_id),
                capture_id=capture_id,
                source_capture_kind=source_capture_kind,
                candidate=candidate,
                metadata_extra={"candidate_probe": {"decision": candidate.decision, "reject_reason": candidate.reject_reason}} if is_probe else None,
                ensure_frontier_state_fn=self.ensure_frontier_state_fn,
            )
            if is_accepted:
                accepted_count += 1
            if is_probe:
                probe_url_id = int(url_id)
                PENDING_PROBES.put(
                    int(url_id),
                    apex_domain_id=apex_domain_id(ctx, candidate.url),
                    x=candidate.score.feature_vector,
                )
        return url_ids, accepted_count, probe_url_id

    def _serialize_candidate(self, candidate: UrlCandidate) -> dict[str, object]:
        item: dict[str, object] = {
            "url": candidate.url,
            "source_attr": candidate.source_attr,
            "source_selector": candidate.source_selector,
            "suggested_priority": candidate.suggested_priority,
            "reason": f"discovered_{candidate.source_attr}",
            "decision": candidate.decision,
            "priority_score": candidate.score.priority_score,
        }
        if candidate.reject_reason is not None:
            item["reject_reason"] = candidate.reject_reason
        if candidate.score.relevance_score > 0:
            item["topic_evidence"] = {
                "hit_score": candidate.score.relevance_score,
                "uncertainty_score": candidate.score.uncertainty_score,
                "breakdown": candidate.score.breakdown,
                "feature_log": candidate.score.feature_log,
            }
        return item

    def _diagnose_candidates(
        self,
        candidates: list[UrlCandidate],
        *,
        accepted_urls: set[str],
        admitted_urls: set[str],
        probe: UrlCandidate | None,
        extract_stage: str = "extract",
    ) -> list[dict[str, object]]:
        return [
            _candidate_diagnostic(
                candidate,
                accepted=candidate.url in accepted_urls,
                admitted=candidate.url in admitted_urls,
                probe=probe is not None and candidate.url == probe.url,
                extract_stage=extract_stage,
            )
            for candidate in candidates
        ]


def _ensure_topic_frontier_state(
    ctx: Any,
    *,
    url_id: int,
    capture_id: int | None,
    source_capture_kind: str,
    candidate: UrlCandidate,
    metadata_extra: dict[str, object] | None = None,
    ensure_frontier_state_fn: Any | None = None,
) -> None:
    metadata = dict(metadata_extra or {})
    if ensure_frontier_state_fn is None:
        return
    ensure_frontier_state_fn(
        db=getattr(ctx, "db", None),
        url_id=url_id,
        discovered_at=None,
        discovery_depth=1,
        discovery_source_capture_kind=source_capture_kind,
        discovery_source_capture_id=capture_id,
        priority_score=candidate.score.priority_score,
        topic_score=candidate.score.relevance_score,
        uncertainty_score=candidate.score.uncertainty_score,
        score_breakdown_json=candidate.score.breakdown or None,
        feature_log_json={**candidate.score.feature_log, **metadata} if candidate.score.feature_log or metadata else None,
    )


def _dedupe_candidates(candidates: list[UrlCandidate]) -> list[UrlCandidate]:
    deduped: list[UrlCandidate] = []
    seen: set[str] = set()
    for candidate in candidates:
        if candidate.url in seen:
            continue
        seen.add(candidate.url)
        deduped.append(candidate)
    return deduped


def _candidate_diagnostic(
    candidate: UrlCandidate,
    *,
    accepted: bool,
    admitted: bool,
    probe: bool,
    extract_stage: str,
) -> dict[str, object]:
    reject_reason = candidate.reject_reason
    return {
        "url": candidate.url,
        "raw_value": candidate.raw_value,
        "source_attr": candidate.source_attr,
        "source_selector": candidate.source_selector,
        "decision": candidate.decision,
        "reject_reason": reject_reason,
        "priority_score": candidate.score.priority_score,
        "topic_score": candidate.score.relevance_score,
        "uncertainty_score": candidate.score.uncertainty_score,
        "accepted": accepted,
        "probe": probe,
        "frontier_admitted": admitted,
        "steps": [
            {
                "stage": extract_stage,
                "status": "candidate",
                "reason": f"discovered_{candidate.source_attr}",
            },
            {
                "stage": "normalize_filter",
                "status": candidate.decision,
                "reason": reject_reason or "passed",
            },
            {
                "stage": "score",
                "status": "scored",
                "reason": "rule_ml_scored",
                "rule_score": candidate.score.rule_score,
                "ml_score": candidate.score.ml_score,
            },
            {
                "stage": "rank",
                "status": "accepted" if accepted else "not_accepted",
                "reason": "within_accepted_limit" if accepted else reject_reason or "below_accepted_limit",
            },
            {
                "stage": "probe",
                "status": "selected" if probe else "not_selected",
                "reason": "exploration_probe" if probe else "not_probe",
            },
            {
                "stage": "frontier_admission",
                "status": "admitted" if admitted else "not_admitted",
                "reason": "frontier_state_created" if admitted else _not_admitted_reason(candidate, accepted=accepted, probe=probe),
            },
        ],
    }


def _not_admitted_reason(candidate: UrlCandidate, *, accepted: bool, probe: bool) -> str:
    if candidate.reject_reason:
        return candidate.reject_reason
    if not accepted and not probe:
        return "not_selected_for_admission"
    return "frontier_gate_or_ingest_skipped"
