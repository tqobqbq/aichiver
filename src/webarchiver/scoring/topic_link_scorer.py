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


def score_topic_link(profile: TopicProfile, features: LinkFeatures) -> TopicLinkScore:
    topic_terms = (*profile.aliases, *profile.transliterations, *profile.approved_terms, profile.canonical_name)
    source_page_bonus = 0
    if features.source_page_score > 0:
        source_page_bonus = min(features.source_page_score // 10, 15)

    breakdown = {
        "anchor_match": 0,
        "surrounding_text_match": 0,
        "url_token_match": 0,
        "approved_term_match": 0,
        "main_region_bonus": 0,
        "footer_penalty": 0,
        "negative_term_penalty": 0,
        "source_page_bonus": source_page_bonus,
    }

    if any_term_matches(features.anchor_text, topic_terms):
        breakdown["anchor_match"] = 40
    if any_term_matches(features.surrounding_text, topic_terms):
        breakdown["surrounding_text_match"] = 25
    if any_term_matches(features.target_url_text, topic_terms):
        breakdown["url_token_match"] = 20
    if any_term_matches(features.anchor_text, profile.approved_terms) or any_term_matches(
        features.surrounding_text, profile.approved_terms
    ):
        breakdown["approved_term_match"] = 10
    if features.dom_region == "main":
        breakdown["main_region_bonus"] = 10
    if features.dom_region == "footer":
        breakdown["footer_penalty"] = -20
    if (
        any_term_matches(features.anchor_text, profile.negative_terms)
        or any_term_matches(features.surrounding_text, profile.negative_terms)
    ):
        breakdown["negative_term_penalty"] = -35

    hit_score = max(0, sum(breakdown.values()))
    uncertainty_score = max(0, 100 - min(max(hit_score, 0), 100))
    return TopicLinkScore(hit_score=hit_score, uncertainty_score=uncertainty_score, breakdown=breakdown)
