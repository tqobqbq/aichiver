from __future__ import annotations

from dataclasses import dataclass

from webarchiver.scoring.link_features import LinkFeatures
from webarchiver.scoring.topic_terms import any_term_matches
from webarchiver.scoring.topic_profile import TopicProfile


TOPIC_LINK_SCORER_VERSION = "topic-link-rule-v1"
BOILERPLATE_CONTEXT_REGIONS = {"nav", "aside", "sidebar", "related", "comment"}


@dataclass(frozen=True, slots=True)
class TopicLinkScore:
    hit_score: int
    uncertainty_score: int
    breakdown: dict[str, int]
    feature_log: dict[str, object]


@dataclass(frozen=True, slots=True)
class TopicScorerParameters:
    version: str
    weights: dict[str, int]
    thresholds: dict[str, int]


def score_topic_link(profile: TopicProfile, features: LinkFeatures) -> TopicLinkScore:
    from webarchiver.scoring.topic_scorer_versions import DEFAULT_TOPIC_SCORER_PARAMETERS

    return score_topic_link_with_parameters(profile, features, DEFAULT_TOPIC_SCORER_PARAMETERS)


def score_topic_link_with_parameters(
    profile: TopicProfile,
    features: LinkFeatures,
    parameters: TopicScorerParameters,
    *,
    graph_features: dict[str, object] | None = None,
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
        "boilerplate_region_penalty": 0,
        "negative_term_penalty": 0,
        "source_page_bonus": source_page_bonus,
        "trap_penalty": 0,
    }
    graph_adjustment = _graph_priority_adjustment(graph_features, parameters=parameters)
    if graph_adjustment is not None:
        breakdown["graph_inlink_bonus"] = int(graph_adjustment["bonus"])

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
    if features.dom_region in BOILERPLATE_CONTEXT_REGIONS:
        breakdown["boilerplate_region_penalty"] = _weight(parameters, "boilerplate_region_penalty")
    if (
        any_term_matches(features.anchor_text, profile.negative_terms)
        or any_term_matches(features.surrounding_text, profile.negative_terms)
    ):
        breakdown["negative_term_penalty"] = _weight(parameters, "negative_term_penalty")
    if features.looks_like_trap:
        breakdown["trap_penalty"] = _weight(parameters, "trap_penalty")

    hit_score = max(0, sum(breakdown.values()))
    uncertainty_score = max(0, 100 - min(max(hit_score, 0), 100))
    return TopicLinkScore(
        hit_score=hit_score,
        uncertainty_score=uncertainty_score,
        breakdown=breakdown,
        feature_log=_feature_log(features, breakdown, graph_adjustment=graph_adjustment),
    )


def _weight(parameters: TopicScorerParameters, key: str) -> int:
    return parameters.weights.get(key, 0)


def _feature_log(
    features: LinkFeatures,
    breakdown: dict[str, int],
    *,
    graph_adjustment: dict[str, object] | None = None,
) -> dict[str, object]:
    payload = {
        "same_domain": features.same_domain,
        "likely_content_path": features.likely_content_path,
        "looks_like_trap": features.looks_like_trap,
        "dom_region": features.dom_region,
        "source_page_score": features.source_page_score,
        "matched_signals": [key for key, value in breakdown.items() if value != 0],
    }
    if graph_adjustment is not None:
        payload["graph_feature_version"] = graph_adjustment["graph_feature_version"]
        payload["graph_priority_adjustment"] = {
            key: value for key, value in graph_adjustment.items() if key != "graph_feature_version"
        }
    return payload


def _graph_priority_adjustment(
    graph_features: dict[str, object] | None,
    *,
    parameters: TopicScorerParameters,
) -> dict[str, object] | None:
    if not isinstance(graph_features, dict):
        return None
    target = graph_features.get("target")
    if not isinstance(target, dict):
        return None
    cap = max(0, _weight(parameters, "graph_inlink_bonus_cap"))
    if cap <= 0:
        return None
    in_degree = _nonnegative_int(target.get("in_degree"))
    observation_count = _nonnegative_int(target.get("observation_count"))
    max_topic_score = _nonnegative_int(target.get("max_topic_score"))
    bonus = min(cap, in_degree + observation_count // 10 + max_topic_score // 50)
    if bonus <= 0:
        return None
    return {
        "graph_feature_version": str(graph_features.get("graph_feature_version") or "unknown"),
        "profile": "graphx-inspired-topic-link-graph-priority-adjustment-v1",
        "source": "precomputed_topic_graph_features",
        "target_url_id": _nonnegative_int(target.get("target_url_id")),
        "in_degree": in_degree,
        "observation_count": observation_count,
        "max_topic_score": max_topic_score,
        "bonus": bonus,
        "cap": cap,
        "raw_url_persisted": False,
    }


def _nonnegative_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, parsed)
