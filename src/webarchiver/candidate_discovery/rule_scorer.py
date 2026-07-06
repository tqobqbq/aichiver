from __future__ import annotations

from webarchiver.candidate_discovery.features import hashed_feature_vector
from webarchiver.candidate_discovery.types import CandidateScore, UrlCandidate
from webarchiver.scoring.link_features import compute_features
from webarchiver.scoring.scale import clamp_score
from webarchiver.scoring.topic_link_scorer import TopicScorerParameters, score_topic_link_with_parameters
from webarchiver.scoring.topic_profile import TopicProfile


DISCOVERY_PATH_TOKENS = ("/topic/", "/tag/", "/author/", "/archive/", "/forum", "/board", "/thread/")

PENALTY_WEIGHTS = {
    "search-results": 30,
    "nofollow": 10,
    "query-heavy": 10,
    "repeated-path": 10,
}


def score_candidate(
    candidate: UrlCandidate,
    *,
    topic_profile: TopicProfile | None,
    scorer_parameters: TopicScorerParameters,
    source_page_score: int,
) -> UrlCandidate:
    relevance = 0
    uncertainty = 100
    breakdown: dict[str, int] = {}
    feature_log: dict[str, object] = {}
    if topic_profile is not None:
        link_features = compute_features(
            source_url=candidate.source_url,
            target_url=candidate.url,
            anchor_text=candidate.anchor_text,
            surrounding_text=candidate.surrounding_text,
            dom_region=candidate.dom_region,
            source_page_score=source_page_score,
        )
        topic_score = score_topic_link_with_parameters(topic_profile, link_features, scorer_parameters)
        relevance = topic_score.hit_score
        uncertainty = topic_score.uncertainty_score
        breakdown = dict(topic_score.breakdown)
        feature_log = dict(topic_score.feature_log)

    discovery = _discovery_score(candidate)
    cost_penalty = _cost_penalty(candidate)
    rule_score = clamp_score(relevance + discovery - cost_penalty)
    candidate.score = CandidateScore(
        relevance_score=relevance,
        discovery_score=discovery,
        cost_penalty=cost_penalty,
        rule_score=rule_score,
        priority_score=rule_score,
        uncertainty_score=uncertainty,
        breakdown={**breakdown, "discovery_score": discovery, "cost_penalty": -cost_penalty},
        feature_log={**feature_log, "discovery_score": discovery, "penalties": list(candidate.penalty_reasons)},
    )
    candidate.score.feature_vector = hashed_feature_vector(candidate, source_page_score=source_page_score)
    return candidate


def _discovery_score(candidate: UrlCandidate) -> int:
    path = candidate.url.lower()
    score = 0
    if any(token in path for token in DISCOVERY_PATH_TOKENS):
        score += 20
    if candidate.dom_region == "main":
        score += 8
    if candidate.source_attr == "href":
        score += 5
    return score


def _cost_penalty(candidate: UrlCandidate) -> int:
    return sum(PENALTY_WEIGHTS.get(reason, 10) for reason in candidate.penalty_reasons)
