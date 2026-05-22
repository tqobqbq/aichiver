from __future__ import annotations

from typing import Any

from webarchiver.scoring.topic_link_scorer import TOPIC_LINK_SCORER_VERSION, TopicScorerParameters


DEFAULT_TOPIC_SCORER_PARAMETERS = TopicScorerParameters(
    version=TOPIC_LINK_SCORER_VERSION,
    weights={
        "anchor_match": 40,
        "surrounding_text_match": 25,
        "url_token_match": 20,
        "approved_term_match": 10,
        "main_region_bonus": 10,
        "footer_penalty": -20,
        "boilerplate_region_penalty": -15,
        "negative_term_penalty": -35,
        "source_page_bonus_cap": 15,
        "trap_penalty": 0,
        "graph_inlink_bonus_cap": 0,
    },
    thresholds={
        "strong": 70,
        "weak": 35,
        "irrelevant": 20,
    },
)


def scorer_parameters_from_json(data: dict[str, Any]) -> TopicScorerParameters:
    weights = dict(DEFAULT_TOPIC_SCORER_PARAMETERS.weights)
    for key, value in _mapping(data.get("weights")).items():
        lower = 0 if key == "source_page_bonus_cap" else -100
        weights[key] = _bounded_int(value, lower, 100, weights.get(key, 0))

    thresholds = dict(DEFAULT_TOPIC_SCORER_PARAMETERS.thresholds)
    for key, value in _mapping(data.get("thresholds")).items():
        thresholds[key] = _bounded_int(value, 0, 100, thresholds.get(key, 0))

    version = data.get("version", DEFAULT_TOPIC_SCORER_PARAMETERS.version)
    if not isinstance(version, str) or not version:
        version = DEFAULT_TOPIC_SCORER_PARAMETERS.version

    return TopicScorerParameters(version=version, weights=weights, thresholds=thresholds)


def scorer_parameters_to_json(parameters: TopicScorerParameters) -> dict[str, object]:
    return {
        "version": parameters.version,
        "weights": dict(parameters.weights),
        "thresholds": dict(parameters.thresholds),
    }


def _mapping(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    return {str(key): item for key, item in value.items()}


def _bounded_int(value: object, lower: int, upper: int, fallback: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = fallback
    return max(lower, min(upper, parsed))
