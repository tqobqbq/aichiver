from __future__ import annotations

from dataclasses import dataclass

from webarchiver.scoring.link_features import LinkFeatures
from webarchiver.topic_profile import TopicProfile
from webarchiver.topic_terms import any_term_matches


TOPIC_LINK_SCORER_VERSION = "topic-link-rule-v1"


@dataclass(frozen=True, slots=True)
class TopicLinkScore:
    hit_score: int
    uncertainty_score: int
    breakdown: dict[str, int]


@dataclass(frozen=True, slots=True)
class TopicScorerParameters:
    version: str
    weights: dict[str, int]
    thresholds: dict[str, int]


def score_topic_link(profile: TopicProfile, features: LinkFeatures) -> TopicLinkScore:
    from webarchiver.scoring.topic_scorer_versions import DEFAULT_TOPIC_SCORER_PARAMETERS

    return score_topic_link_with_parameters(profile, features, DEFAULT_TOPIC_SCORER_PARAMETERS)


def score_topic_link_with_parameters(
    profile: TopicProfile, features: LinkFeatures, parameters: TopicScorerParameters
) -> TopicLinkScore:
    topic_terms = (*profile.aliases, *profile.transliterations, *profile.approved_terms, profile.canonical_name)
    source_page_bonus = 0
    if features.source_page_score > 0:
        source_page_bonus = min(features.source_page_score // 10, _weight(parameters, "source_page_bonus_cap"))

    breakdown = {
        "anchor_match": 0,
        "surrounding_text_match": 0,
        "url_token_match": 0,
        "approved_term_match": 0,
        "main_region_bonus": 0,
        "footer_penalty": 0,
        "negative_term_penalty": 0,
        "source_page_bonus": source_page_bonus,
        "trap_penalty": 0,
    }

    if any_term_matches(features.anchor_text, topic_terms):
        breakdown["anchor_match"] = _weight(parameters, "anchor_match")
    if any_term_matches(features.surrounding_text, topic_terms):
        breakdown["surrounding_text_match"] = _weight(parameters, "surrounding_text_match")
    if any_term_matches(features.target_url_text, topic_terms):
        breakdown["url_token_match"] = _weight(parameters, "url_token_match")
    if any_term_matches(features.anchor_text, profile.approved_terms) or any_term_matches(
        features.surrounding_text, profile.approved_terms
    ):
        breakdown["approved_term_match"] = _weight(parameters, "approved_term_match")
    if features.dom_region == "main":
        breakdown["main_region_bonus"] = _weight(parameters, "main_region_bonus")
    if features.dom_region == "footer":
        breakdown["footer_penalty"] = _weight(parameters, "footer_penalty")
    if (
        any_term_matches(features.anchor_text, profile.negative_terms)
        or any_term_matches(features.surrounding_text, profile.negative_terms)
    ):
        breakdown["negative_term_penalty"] = _weight(parameters, "negative_term_penalty")
    if features.looks_like_trap:
        breakdown["trap_penalty"] = _weight(parameters, "trap_penalty")

    hit_score = max(0, sum(breakdown.values()))
    uncertainty_score = max(0, 100 - min(max(hit_score, 0), 100))
    return TopicLinkScore(hit_score=hit_score, uncertainty_score=uncertainty_score, breakdown=breakdown)


def _weight(parameters: TopicScorerParameters, key: str) -> int:
    return parameters.weights.get(key, 0)
