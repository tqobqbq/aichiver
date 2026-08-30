"""Public, immutable snapshots returned by ``ctx.learning.status_lineage``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, TypeAlias

from aichiver.feedback_limits import (
    MAX_AGGREGATE_TOP_K,
    MAX_FAST_FEEDBACK_LANE_CAPACITY,
)
from aichiver.fixed_point import (
    require_exact_int,
    require_finite_number,
    require_unit_interval,
)
from aichiver.keyword_matcher import KeywordMatcherSnapshot


LearningFamily: TypeAlias = Literal[
    "page_direct",
    "html_link_direct",
    "html_link_one_hop_expansion",
]
LearningRuntimeMode: TypeAlias = Literal[
    "disabled",
    "shadow",
    "training",
    "admission",
    "active",
    "expansion_active",
]

_FAMILY_ORDER = {
    "page_direct": 0,
    "html_link_direct": 1,
    "html_link_one_hop_expansion": 2,
}


@dataclass(frozen=True, slots=True)
class LearningDecisionPolicy:
    """Operation-frozen rollout and discovery policy served by the owner."""

    mode: LearningRuntimeMode
    aggregate_top_k: int
    aggregate_power: float
    admission_threshold: float
    admission_floor: float
    cold_exploration: float
    mature_exploration: float
    uniform_exploration_probability: float
    feedback_capacity: int

    def __post_init__(self) -> None:
        if self.mode not in {
            "disabled",
            "shadow",
            "training",
            "admission",
            "active",
            "expansion_active",
        }:
            raise ValueError("unsupported learning runtime mode")
        _integer(
            self.aggregate_top_k,
            "aggregate_top_k",
            minimum=1,
            maximum=MAX_AGGREGATE_TOP_K,
        )
        power = require_finite_number(
            self.aggregate_power,
            label="aggregate_power",
        )
        if not 1.0 < power <= 16.0:
            raise ValueError(
                "aggregate_power must be greater than 1 and at most 16"
            )
        threshold = require_unit_interval(
            self.admission_threshold,
            label="admission_threshold",
        )
        floor = require_unit_interval(
            self.admission_floor,
            label="admission_floor",
        )
        cold = require_unit_interval(
            self.cold_exploration,
            label="cold_exploration",
        )
        mature = require_unit_interval(
            self.mature_exploration,
            label="mature_exploration",
        )
        require_unit_interval(
            self.uniform_exploration_probability,
            label="uniform_exploration_probability",
        )
        _integer(
            self.feedback_capacity,
            "feedback_capacity",
            minimum=1,
            maximum=MAX_FAST_FEEDBACK_LANE_CAPACITY,
        )
        if floor >= threshold:
            raise ValueError("admission_floor must be lower than threshold")
        if not 0.0 < mature <= cold:
            raise ValueError("exploration must satisfy 0 < mature <= cold")

    @property
    def predicts(self) -> bool:
        return self.mode != "disabled"

    @property
    def updates(self) -> bool:
        return self.mode in {
            "training",
            "admission",
            "active",
            "expansion_active",
        }

    @property
    def changes_admission(self) -> bool:
        return self.mode in {"admission", "active", "expansion_active"}

    @property
    def gates_sweep(self) -> bool:
        return self.mode in {"active", "expansion_active"}

    @property
    def uses_expansion_value(self) -> bool:
        return self.mode == "expansion_active"


@dataclass(frozen=True, slots=True)
class LearningFamilyLineage:
    family: LearningFamily
    model_lineage: str
    feature_schema_version: int
    calibration_contract: str
    served_update_counter: int

    def __post_init__(self) -> None:
        if self.family not in _FAMILY_ORDER:
            raise ValueError("unsupported learning model family")
        _bounded_text(self.model_lineage, "model_lineage", maximum_bytes=128)
        _integer(
            self.feature_schema_version,
            "feature_schema_version",
            minimum=0,
            maximum=2**31 - 1,
        )
        _bounded_text(
            self.calibration_contract,
            "calibration_contract",
            maximum_bytes=128,
        )
        _integer(
            self.served_update_counter,
            "served_update_counter",
            minimum=0,
            maximum=2**63 - 1,
        )


@dataclass(frozen=True, slots=True)
class LearningLineageSnapshot:
    """Bounded public status DTO; it grants no mutation or lease capability."""

    families: tuple[LearningFamilyLineage, ...] = ()
    decision_policy: LearningDecisionPolicy | None = None
    keyword_matcher: KeywordMatcherSnapshot | None = None

    def __post_init__(self) -> None:
        if type(self.families) is not tuple:
            raise TypeError("learning lineage families must be a tuple")
        if len(self.families) > len(_FAMILY_ORDER):
            raise ValueError("learning lineage contains too many families")
        if self.decision_policy is not None and type(
            self.decision_policy
        ) is not LearningDecisionPolicy:
            raise TypeError(
                "decision_policy must be LearningDecisionPolicy or None"
            )
        if self.keyword_matcher is not None and type(
            self.keyword_matcher
        ) is not KeywordMatcherSnapshot:
            raise TypeError(
                "keyword_matcher must be KeywordMatcherSnapshot or None"
            )
        previous = -1
        for item in self.families:
            if type(item) is not LearningFamilyLineage:
                raise TypeError(
                    "learning lineage items must be LearningFamilyLineage"
                )
            position = _FAMILY_ORDER[item.family]
            if position <= previous:
                raise ValueError(
                    "learning lineage families must be unique and canonical"
                )
            previous = position


def _integer(
    value: object,
    label: str,
    *,
    minimum: int,
    maximum: int,
) -> int:
    parsed = require_exact_int(value, label=label)
    if not minimum <= parsed <= maximum:
        raise ValueError(f"{label} must be in {minimum}..{maximum}")
    return parsed


def _bounded_text(value: object, label: str, *, maximum_bytes: int) -> str:
    if type(value) is not str or not value or value != value.strip():
        raise ValueError(f"{label} must be normalized non-empty text")
    if len(value.encode("utf-8")) > maximum_bytes:
        raise ValueError(f"{label} exceeds {maximum_bytes} UTF-8 bytes")
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError(f"{label} must not contain control characters")
    return value


__all__ = [
    "KeywordMatcherSnapshot",
    "LearningDecisionPolicy",
    "LearningFamily",
    "LearningFamilyLineage",
    "LearningLineageSnapshot",
    "LearningRuntimeMode",
]
