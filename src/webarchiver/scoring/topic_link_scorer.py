from __future__ import annotations

from dataclasses import dataclass

from webarchiver.scoring.link_features import LinkFeatures
from webarchiver.scoring.scale import clamp_score
from webarchiver.scoring.topic_terms import any_term_matches
from webarchiver.scoring.topic_profile import TopicProfile


BOILERPLATE_CONTEXT_REGIONS = {"nav", "aside", "sidebar", "related", "comment"}


@dataclass(frozen=True, slots=True)
class TopicLinkScore:
    hit_score: int
    rule_gap_score: int
    breakdown: dict[str, int]
    feature_log: dict[str, object]


@dataclass(frozen=True, slots=True)
class TopicScorerParameters:
    weights: dict[str, int]


DEFAULT_TOPIC_SCORER_PARAMETERS = TopicScorerParameters(
    weights={
        "anchor_match": 40,
        "surrounding_text_match": 25,
        "approved_term_match": 10,
        "main_region_bonus": 10,
        "footer_penalty": -20,
        "boilerplate_region_penalty": -15,
        "negative_term_penalty": -35,
        "source_page_bonus_cap": 15,
    },
)


def score_topic_link(profile: TopicProfile, features: LinkFeatures) -> TopicLinkScore:
    return score_topic_link_with_parameters(profile, features, DEFAULT_TOPIC_SCORER_PARAMETERS)


def score_topic_link_with_parameters(
    profile: TopicProfile,
    features: LinkFeatures,
    parameters: TopicScorerParameters,
) -> TopicLinkScore:
    topic_terms = (*profile.aliases, *profile.transliterations, *profile.approved_terms, profile.canonical_name)
    source_page_bonus = 0
    if features.source_page_score > 0:
        source_page_bonus = min(features.source_page_score // 10, _weight(parameters, "source_page_bonus_cap"))

    breakdown = {
        "anchor_match": 0,
        "surrounding_text_match": 0,
        "approved_term_match": 0,
        "main_region_bonus": 0,
        "footer_penalty": 0,
        "boilerplate_region_penalty": 0,
        "negative_term_penalty": 0,
        "source_page_bonus": source_page_bonus,
    }
    if any_term_matches(features.anchor_text, topic_terms):
        breakdown["anchor_match"] = _weight(parameters, "anchor_match")
    if any_term_matches(features.surrounding_text, topic_terms):
        breakdown["surrounding_text_match"] = _weight(parameters, "surrounding_text_match")
    if any_term_matches(features.anchor_text, profile.approved_terms) or any_term_matches(
        features.surrounding_text, profile.approved_terms
    ):
        breakdown["approved_term_match"] = _weight(parameters, "approved_term_match")
    if features.dom.region in {"main", "article"}:
        breakdown["main_region_bonus"] = _weight(parameters, "main_region_bonus")
    if features.dom.region == "footer":
        breakdown["footer_penalty"] = _weight(parameters, "footer_penalty")
    if features.dom.region in BOILERPLATE_CONTEXT_REGIONS:
        breakdown["boilerplate_region_penalty"] = _weight(parameters, "boilerplate_region_penalty")
    if (
        any_term_matches(features.anchor_text, profile.negative_terms)
        or any_term_matches(features.surrounding_text, profile.negative_terms)
    ):
        breakdown["negative_term_penalty"] = _weight(parameters, "negative_term_penalty")
    hit_score = clamp_score(sum(breakdown.values()))
    rule_gap_score = 100 - hit_score
    return TopicLinkScore(
        hit_score=hit_score,
        rule_gap_score=rule_gap_score,
        breakdown=breakdown,
        feature_log=_feature_log(features, breakdown),
    )


def _weight(parameters: TopicScorerParameters, key: str) -> int:
    return parameters.weights.get(key, 0)


def _feature_log(
    features: LinkFeatures,
    breakdown: dict[str, int],
) -> dict[str, object]:
    return {
        "dom_region": features.dom.region,
        "dom_path": features.dom.tag_path,
        "container_tag": features.dom.container_tag,
        "link_position": features.dom.link_position,
        "container_link_count": features.dom.link_count_bucket,
        "container_text_length": features.dom.container_text_length_bucket,
        "source_page_score": features.source_page_score,
        "matched_signals": [key for key, value in breakdown.items() if value != 0],
    }
