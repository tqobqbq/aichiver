"""Plane-neutral direct and one-hop link-value primitives."""

from __future__ import annotations

from collections.abc import Iterable
import heapq
import math

from aichiver.feedback_limits import (
    MAX_AGGREGATE_TOP_K,
    MAX_FROZEN_CHILD_VALUES,
)
from aichiver.fixed_point import (
    clamp_unit_interval,
    require_exact_int,
    require_finite_number,
    require_unit_interval,
)


def url_value(direct: int | float, one_hop_expansion: int | float) -> float:
    """Combine direct and one-hop value without recursive propagation."""

    direct_value = _clamped_unit(direct, label="direct")
    expansion_value = _clamped_unit(
        one_hop_expansion,
        label="one_hop_expansion",
    )
    return _clamped_unit(
        1.0 - (1.0 - direct_value) * (1.0 - expansion_value),
        label="url_value",
    )


def aggregate_one_hop(
    values: Iterable[int | float],
    *,
    top_k: int,
    power: int | float,
    saturation: int | float,
) -> float:
    """Aggregate canonical-deduplicated direct-child values into E1."""

    limit, exponent = _power_contract(top_k=top_k, power=power)
    rate = _positive_number(saturation, label="saturation")
    selected = heapq.nlargest(
        limit,
        _clamped_values(values, label="child value"),
    )
    powered = math.fsum(value**exponent for value in selected)
    return _clamped_unit(
        -math.expm1(-rate * powered),
        label="one_hop_value",
    )


def top_dominance(
    values: tuple[int | float, ...],
    selected_index: int,
    *,
    top_k: int,
    power: int | float,
) -> float:
    """Return one selected prediction's share of the frozen Top-K mass."""

    if type(values) is not tuple:
        raise TypeError("values must be an immutable tuple")
    index = _selected_index(selected_index, len(values))
    limit, exponent = _power_contract(top_k=top_k, power=power)
    normalized = tuple(
        _clamped_unit(value, label="child value") for value in values
    )
    denominator = math.fsum(
        value**exponent for value in heapq.nlargest(limit, normalized)
    )
    if denominator == 0.0:
        return 0.0
    return _clamped_unit(
        normalized[index] ** exponent / denominator,
        label="top_dominance",
    )


def correct_one_hop_values(
    frozen_values: tuple[int | float, ...],
    selected_index: int,
    observed_direct: int | float,
) -> tuple[float, ...]:
    """Replace exactly one selected prediction with its observed direct value."""

    if type(frozen_values) is not tuple:
        raise TypeError("frozen_values must be an immutable tuple")
    if not 1 <= len(frozen_values) <= MAX_FROZEN_CHILD_VALUES:
        raise ValueError("frozen_values must be a bounded non-empty tuple")
    index = _selected_index(selected_index, len(frozen_values))
    corrected = [
        _clamped_unit(value, label="frozen child value")
        for value in frozen_values
    ]
    corrected[index] = _clamped_unit(
        observed_direct,
        label="observed_direct",
    )
    return tuple(corrected)


def weak_expansion_weight(
    parent_trust: int | float,
    child_trust: int | float,
    top_dominance: int | float,
    weak_scale: int | float,
) -> float:
    """Return the bounded sample weight for a weak top1 correction."""

    factors = (
        _clamped_unit(parent_trust, label="parent_trust"),
        _clamped_unit(child_trust, label="child_trust"),
        _clamped_unit(
            top_dominance,
            label="top_dominance",
        ),
        _clamped_unit(weak_scale, label="weak_scale"),
    )
    weight = 1.0
    for factor in factors:
        weight *= factor
    return _clamped_unit(weight, label="weak_expansion_weight")


def exact_expansion_weight(*label_trusts: int | float) -> float:
    """Return conservative trust for fully authoritative expansion labels.

    Exact supervision must not depend on the trust of the model being trained;
    doing so would make a cold model with trust zero unable to receive its
    first exact update.  Every argument is authoritative label trust, and the
    least trusted contributing label bounds the complete aggregate.
    """

    if not label_trusts:
        raise ValueError("exact expansion weight requires label trust")
    return min(
        require_unit_interval(value, label="label trust")
        for value in label_trusts
    )


def _power_contract(
    *,
    top_k: object,
    power: object,
) -> tuple[int, float]:
    top_k = require_exact_int(top_k, label="top_k")
    if not 1 <= top_k <= MAX_AGGREGATE_TOP_K:
        raise ValueError(f"top_k must be in 1..{MAX_AGGREGATE_TOP_K}")
    exponent = require_finite_number(power, label="power")
    if exponent <= 1.0:
        raise ValueError("power must be greater than one")
    return top_k, exponent


def _clamped_values(
    values: Iterable[int | float],
    *,
    label: str,
) -> Iterable[float]:
    if isinstance(values, (str, bytes)):
        raise TypeError("values must be an iterable of numbers")
    try:
        iterator = iter(values)
    except TypeError as exc:
        raise TypeError("values must be an iterable of numbers") from exc
    for value in iterator:
        yield _clamped_unit(value, label=label)


def _selected_index(value: object, length: int) -> int:
    value = require_exact_int(value, label="selected_index")
    if not 0 <= value < length:
        raise IndexError("selected_index is outside the frozen values")
    return value


def _positive_number(value: object, *, label: str) -> float:
    result = require_finite_number(value, label=label)
    if result <= 0.0:
        raise ValueError(f"{label} must be positive")
    return result


def _clamped_unit(value: object, *, label: str) -> float:
    return clamp_unit_interval(value, label=label)


__all__ = [
    "aggregate_one_hop",
    "correct_one_hop_values",
    "exact_expansion_weight",
    "top_dominance",
    "url_value",
    "weak_expansion_weight",
]
