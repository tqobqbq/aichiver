"""Evidence-only trust composition for learning predictions."""

from __future__ import annotations

from aichiver.fixed_point import clamp_unit_interval


def model_trust(
    global_readiness: int | float,
    feature_support: int | float,
    calibration: int | float,
    agreement: int | float,
) -> float:
    """Multiply independent readiness, support, calibration, and agreement."""

    factors = (
        clamp_unit_interval(global_readiness, label="global_readiness"),
        clamp_unit_interval(feature_support, label="feature_support"),
        clamp_unit_interval(calibration, label="calibration"),
        clamp_unit_interval(agreement, label="agreement"),
    )
    trust = 1.0
    for factor in factors:
        trust *= factor
    return clamp_unit_interval(trust, label="model_trust")


__all__ = ["model_trust"]
