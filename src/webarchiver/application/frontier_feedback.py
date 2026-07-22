from __future__ import annotations

def int_or_default(value: object, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def training_reward(page_topic_score: int) -> float:
    """Map a 0-100 page topic score onto the FTRL reward scale."""
    if page_topic_score >= 70:
        return 1.0
    if page_topic_score >= 40:
        return 0.4
    return 0.0


_NOISY_TEMPLATE_RATIO = 0.5
_UNREADABLE_FACTOR = 0.4
_NOISY_FACTOR = 0.6
_HUB_CREDIT_STRONG = 0.4
_HUB_CREDIT_WEAK = 0.2
_HUB_STRONG_CHILDREN = 3


def quality_factor(page_quality: object) -> float:
    """Discount factor from the page's readability evidence.

    A keyword-stuffed search/faceted page scores high on term counting but
    reads as boilerplate; without this factor it trains the model toward
    traps. Missing or malformed evidence never discounts (fail open).
    """
    if not isinstance(page_quality, dict):
        return 1.0
    readable = page_quality.get("is_probably_readable")
    if readable is False:
        return _UNREADABLE_FACTOR
    ratio = page_quality.get("template_noise_ratio")
    if isinstance(ratio, (int, float)) and not isinstance(ratio, bool) and ratio >= _NOISY_TEMPLATE_RATIO:
        return _NOISY_FACTOR
    return 1.0


def hub_credit(relevant_child_count: object) -> float:
    """Expander credit: a page whose own text is off-topic still deserves
    reward when it linked to rule-relevant children, else FTRL is trained to
    avoid hubs and starves discovery. Capped below a true topical hit (1.0).
    Counts come from the visible anchor/context and DOM rule score only, never
    ml_score, so the model cannot inflate its own reward."""
    count = int_or_default(relevant_child_count, 0)
    if count <= 0:
        return 0.0
    if count >= _HUB_STRONG_CHILDREN:
        return _HUB_CREDIT_STRONG
    return _HUB_CREDIT_WEAK


def shaped_training_reward(
    *,
    page_topic_score: int,
    page_quality: object,
    relevant_child_count: object,
    duplicate: bool = False,
) -> tuple[float, dict[str, object]]:
    """Map page evidence to the bounded FTRL reward scale.

    Quality discounts only the topic term-count reward — hub credit already
    presumes a low-content page, discounting it twice would erase it.
    Duplicate content is an explicit negative signal when supplied by a
    caller that has an exact-content duplicate decision; the default keeps
    the reward path fail-open while that evidence remains shadow-only.
    """
    topic_reward = training_reward(page_topic_score)
    factor = quality_factor(page_quality)
    credit = hub_credit(relevant_child_count)
    reward = 0.0 if duplicate else max(topic_reward * factor, credit)
    components: dict[str, object] = {
        "topic_reward": topic_reward,
        "quality_factor": factor,
        "hub_credit": credit,
        "duplicate": duplicate,
    }
    return round(reward, 4), components


def page_quality_evidence(readability_signal: object) -> dict[str, object] | None:
    """Deprecated shim: re-homed to extract.readable_text.page_quality_evidence."""
    from webarchiver.extract.readable_text import page_quality_evidence as _impl

    return _impl(readability_signal)


__all__ = [
    "hub_credit",
    "int_or_default",
    "page_quality_evidence",
    "quality_factor",
    "shaped_training_reward",
    "training_reward",
]
