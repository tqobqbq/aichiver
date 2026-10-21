"""Plane-neutral direct and one-hop link-value primitives."""

from __future__ import annotations

from collections.abc import Iterable
import heapq
import math

from aichiver.fixed_point import clamp_unit_interval as _unit


def url_value(direct: float, one_hop_expansion: float) -> float:
    """Combine direct and one-hop value without recursive propagation."""

    return _unit(1.0 - (1.0 - _unit(direct)) * (1.0 - _unit(one_hop_expansion)))


DISCOVERY_SCHEDULING_WEIGHT = 0.5


def scheduling_value(direct: float, one_hop: float = 0.0, discovery: float = 0.0) -> float:
    """A useful entrance adds bounded scheduling value, never observed E1."""

    return url_value(url_value(direct, one_hop), DISCOVERY_SCHEDULING_WEIGHT * _unit(discovery))


def aggregate_one_hop(values: Iterable[float], *, top_k: int, power: float, saturation: float) -> float:
    """Aggregate canonical-deduplicated direct-child values into E1."""

    powered = math.fsum(value**power for value in heapq.nlargest(top_k, map(_unit, values)))
    return _unit(-math.expm1(-saturation * powered))


def top_dominance(values: tuple[float, ...], selected_index: int, *, top_k: int, power: float) -> float:
    """Return one selected prediction's share of the frozen Top-K mass."""

    normalized = tuple(map(_unit, values))
    denominator = math.fsum(value**power for value in heapq.nlargest(top_k, normalized))
    if denominator == 0.0:
        return 0.0
    return _unit(normalized[selected_index] ** power / denominator)


def correct_one_hop_values(
    frozen_values: tuple[float, ...], selected_index: int, observed_direct: float,
) -> tuple[float, ...]:
    """Replace exactly one selected prediction with its observed direct value."""

    corrected = list(map(_unit, frozen_values))
    corrected[selected_index] = _unit(observed_direct)
    return tuple(corrected)


def weak_expansion_weight(
    parent_trust: float, child_trust: float, top_dominance: float, weak_scale: float,
) -> float:
    """Return the bounded sample weight for a weak top1 correction."""

    return _unit(math.prod(map(_unit, (parent_trust, child_trust, top_dominance, weak_scale))))


def exact_expansion_weight(*label_trusts: float) -> float:
    """Return conservative trust for fully authoritative expansion labels.

    Exact supervision must not depend on the trust of the model being trained;
    doing so would make a cold model with trust zero unable to receive its
    first exact update.  Every argument is authoritative label trust, and the
    least trusted contributing label bounds the complete aggregate.
    """

    return min(label_trusts)


__all__ = [
    "DISCOVERY_SCHEDULING_WEIGHT",
    "scheduling_value",
    "aggregate_one_hop",
    "correct_one_hop_values",
    "exact_expansion_weight",
    "top_dominance",
    "url_value",
    "weak_expansion_weight",
]
