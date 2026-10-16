"""Strict rollout policy for link learning and adaptive frontier decisions.

Parsing never fills in missing or malformed production values. Callers may
catch :class:`PolicyError` and use the documented disabled/high-recall
execution fallback.
"""

from __future__ import annotations

from dataclasses import asdict
from enum import Enum
import json
from pathlib import Path
from typing import Annotated

from pydantic import (
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    StrictStr,
    TypeAdapter,
    ValidationError,
    model_validator,
)
from pydantic.dataclasses import dataclass

from aichiver.config import validation_summary
from aichiver.feedback_limits import MAX_AGGREGATE_TOP_K
from aichiver.learning.scheduling.urgency import URGENCY_MAX
from aichiver.strict_json import strict_json_loads


_DEFAULT_POLICY_PATH = (
    Path(__file__).resolve().parents[4] / "config" / "topic-learning-policy.json"
)
_POLICY = ConfigDict(extra="forbid", allow_inf_nan=False)
_INT32_MAX = 2**31 - 1


class PolicyError(ValueError):
    """A policy cannot safely participate in a learning decision."""


class LearningMode(str, Enum):
    DISABLED = "disabled"
    SHADOW = "shadow"
    TRAINING = "training"
    ADMISSION = "admission"
    ACTIVE = "active"
    EXPANSION_ACTIVE = "expansion_active"

    @property
    def predicts(self) -> bool:
        return self is not LearningMode.DISABLED

    @property
    def updates(self) -> bool:
        return self in {
            LearningMode.TRAINING,
            LearningMode.ADMISSION,
            LearningMode.ACTIVE,
            LearningMode.EXPANSION_ACTIVE,
        }

    @property
    def changes_admission(self) -> bool:
        return self in {
            LearningMode.ADMISSION,
            LearningMode.ACTIVE,
            LearningMode.EXPANSION_ACTIVE,
        }

    @property
    def gates_sweep(self) -> bool:
        return self in {LearningMode.ACTIVE, LearningMode.EXPANSION_ACTIVE}

    @property
    def uses_expansion_value(self) -> bool:
        return self is LearningMode.EXPANSION_ACTIVE


@dataclass(frozen=True, slots=True, config=_POLICY)
class ValuePolicy:
    aggregate_top_k: StrictInt = Field(ge=1, le=MAX_AGGREGATE_TOP_K)
    aggregate_power: StrictFloat = Field(gt=1.0, le=16.0)
    aggregate_saturation: StrictFloat = Field(gt=0.0, le=100.0)
    lower_bound_expansion_floor: StrictFloat = Field(ge=0.0, le=1.0)
    weak_expansion_scale: StrictFloat = Field(ge=0.0, le=1.0)
    weak_expansion_min_weight: StrictFloat = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _ordered(self) -> ValuePolicy:
        if self.weak_expansion_min_weight > self.weak_expansion_scale:
            raise ValueError("weak_expansion_min_weight must not exceed weak_expansion_scale")
        return self


@dataclass(frozen=True, slots=True, config=_POLICY)
class AdmissionPolicy:
    threshold: StrictFloat = Field(ge=0.0, le=1.0)
    floor: StrictFloat = Field(ge=0.0, le=1.0)
    cold_exploration: StrictFloat = Field(ge=0.0, le=1.0)
    mature_exploration: StrictFloat = Field(gt=0.0, le=1.0)

    @model_validator(mode="after")
    def _ordered(self) -> AdmissionPolicy:
        if self.floor >= self.threshold:
            raise ValueError("floor must be lower than threshold")
        if self.mature_exploration > self.cold_exploration:
            raise ValueError("mature_exploration must not exceed cold_exploration")
        return self


@dataclass(frozen=True, slots=True, config=_POLICY)
class FastFeedbackPolicy:
    fast_feedback_probability: StrictFloat = Field(ge=0.0, lt=1.0)
    uniform_exploration_probability: StrictFloat = Field(ge=0.0, le=1.0)


@dataclass(frozen=True, slots=True, config=_POLICY)
class SweepPolicy:
    threshold_initial: StrictInt = Field(ge=0, le=URGENCY_MAX)
    threshold_min: StrictInt = Field(ge=0, le=URGENCY_MAX)
    target_fraction: StrictFloat = Field(gt=0.0, le=1.0)
    adapt_rate: StrictFloat = Field(gt=0.0, lt=1.0)
    deadband: StrictFloat = Field(ge=0.0, lt=1.0)
    min_change_factor: StrictFloat = Field(gt=0.0, le=1.0)
    max_change_factor: StrictFloat = Field(ge=1.0, le=100.0)
    interest_floor: StrictFloat = Field(ge=0.0, le=1.0)
    uncertainty_weight: StrictFloat = Field(ge=0.0, le=1.0)
    base_interval_seconds: StrictFloat = Field(gt=0.0, le=_INT32_MAX)
    completion_exponent: StrictFloat = Field(ge=0.0, le=16.0)
    urgency_scale: StrictFloat = Field(ge=0.0, le=_INT32_MAX)

    @model_validator(mode="after")
    def _ordered(self) -> SweepPolicy:
        if self.threshold_min > self.threshold_initial:
            raise ValueError("threshold_min must not exceed threshold_initial")
        return self

    @property
    def exact_state(self) -> str:
        """Return every scheduler input as canonical JSON, without a digest."""

        return json.dumps(
            {**asdict(self), "urgency_max": URGENCY_MAX},
            ensure_ascii=True,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )


@dataclass(frozen=True, slots=True, config=_POLICY)
class TopicLearningPolicy:
    version: Annotated[StrictStr, Field(pattern=r"^[!-~]{1,120}$")]
    mode: LearningMode
    value: ValuePolicy
    admission: AdmissionPolicy
    fast_feedback: FastFeedbackPolicy
    sweep: SweepPolicy

    @property
    def urgency_policy_state(self) -> str:
        return self.sweep.exact_state


_POLICY_ADAPTER = TypeAdapter(TopicLearningPolicy)


def load_topic_learning_policy(
    path: str | Path | None = None,
) -> TopicLearningPolicy:
    try:
        payload = strict_json_loads(
            Path(path or _DEFAULT_POLICY_PATH).read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise PolicyError(
            f"topic learning policy is unreadable: {type(exc).__name__}"
        ) from exc
    except ValueError as exc:
        raise PolicyError(f"topic learning policy is invalid: {exc}") from exc
    return topic_learning_policy_from_json(payload)


def topic_learning_policy_from_json(payload: object) -> TopicLearningPolicy:
    try:
        return _POLICY_ADAPTER.validate_python(payload)
    except ValidationError as exc:
        raise PolicyError(validation_summary(exc)) from None


__all__ = [
    "AdmissionPolicy",
    "FastFeedbackPolicy",
    "LearningMode",
    "PolicyError",
    "SweepPolicy",
    "TopicLearningPolicy",
    "ValuePolicy",
    "load_topic_learning_policy",
    "topic_learning_policy_from_json",
]
