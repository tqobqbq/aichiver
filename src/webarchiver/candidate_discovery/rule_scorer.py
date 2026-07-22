from __future__ import annotations

from webarchiver.candidate_discovery.features import hashed_feature_vector
from webarchiver.candidate_discovery.types import CandidateScore, UrlCandidate
from webarchiver.scoring.link_features import compute_features
from webarchiver.scoring.scale import clamp_score
from webarchiver.scoring.topic_link_scorer import score_topic_link
from webarchiver.scoring.topic_profile import TopicProfile


DOM_DISCOVERY_SCORES = {
    "main": 10,
    "article": 10,
    "body": 5,
    "related": 3,
}


def score_candidate(
    candidate: UrlCandidate,
    *,
    topic_profile: TopicProfile | None,
    source_page_score: int,
) -> UrlCandidate:
    relevance = 0
    breakdown: dict[str, int] = {}
    feature_log: dict[str, object] = {}
    if topic_profile is not None:
        link_features = compute_features(
            anchor_text=candidate.anchor_text,
            surrounding_text=candidate.surrounding_text,
            dom=candidate.dom,
            source_page_score=source_page_score,
        )
        topic_score = score_topic_link(topic_profile, link_features)
        relevance = topic_score.hit_score
        breakdown = dict(topic_score.breakdown)
        feature_log = dict(topic_score.feature_log)

    discovery = _discovery_score(candidate)
    rule_score = clamp_score(relevance + discovery)
    candidate.score = CandidateScore(
        relevance_score=relevance,
        discovery_score=discovery,
        rule_score=rule_score,
        priority_score=rule_score,
        # Statistical uncertainty belongs to the online model.  A rule hit is
        # a deterministic prior, not evidence that the model has been trained.
        uncertainty_score=100,
        breakdown={**breakdown, "discovery_score": discovery},
        feature_log={**feature_log, "discovery_score": discovery},
    )
    candidate.score.feature_vector = hashed_feature_vector(candidate, source_page_score=source_page_score)
    return candidate


def _discovery_score(candidate: UrlCandidate) -> int:
    region = candidate.dom.region if candidate.dom is not None else "unknown"
    return DOM_DISCOVERY_SCORES.get(region, 0)
