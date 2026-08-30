"""Heuristic reward shaping used only by the readable-text benchmark."""

from __future__ import annotations


def _int_or_default(value: object, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def training_reward(page_topic_score: int) -> float:
    if page_topic_score >= 70:
        return 1.0
    if page_topic_score >= 40:
        return 0.4
    return 0.0


def quality_factor(page_quality: object) -> float:
    if not isinstance(page_quality, dict):
        return 1.0
    if page_quality.get("is_probably_readable") is False:
        return 0.4
    ratio = page_quality.get("template_noise_ratio")
    if isinstance(ratio, (int, float)) and not isinstance(ratio, bool) and ratio >= 0.5:
        return 0.6
    return 1.0


def hub_credit(relevant_child_count: object) -> float:
    count = _int_or_default(relevant_child_count, 0)
    if count <= 0:
        return 0.0
    if count >= 3:
        return 0.4
    return 0.2


def shaped_training_reward(
    *,
    page_topic_score: int,
    page_quality: object,
    relevant_child_count: object,
) -> tuple[float, dict[str, object]]:
    topic_reward = training_reward(page_topic_score)
    factor = quality_factor(page_quality)
    credit = hub_credit(relevant_child_count)
    reward = max(topic_reward * factor, credit)
    return round(reward, 4), {
        "topic_reward": topic_reward,
        "quality_factor": factor,
        "hub_credit": credit,
    }
