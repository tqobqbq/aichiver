"""Strict topic-learning policy: page model, frontier tiers and pruning, labeling, recrawl.

Parsing never fills in missing or malformed production values.
"""

from __future__ import annotations

from dataclasses import asdict
import json
import math
from pathlib import Path
from typing import Annotated

from pydantic import ConfigDict, Field, StrictFloat, StrictInt, StrictStr, TypeAdapter, ValidationError, model_validator
from pydantic.dataclasses import dataclass

from aichiver.config import validation_summary
from aichiver.learning.scheduling.urgency import URGENCY_MAX
from aichiver.strict_json import strict_json_loads

_DEFAULT_POLICY_PATH = Path(__file__).resolve().parents[3] / "config" / "topic-learning-policy.json"
_POLICY = ConfigDict(extra="forbid", allow_inf_nan=False)
_INT32_MAX = 2**31 - 1
Unit = Annotated[StrictFloat, Field(ge=0.0, le=1.0)]


class PolicyError(ValueError):
    """A policy cannot safely participate in a learning decision."""


@dataclass(frozen=True, slots=True, config=_POLICY)
class ModelPolicy:
    prior_intercept: Annotated[StrictFloat, Field(ge=-20.0, le=0.0)]
    intercept_variance: Annotated[StrictFloat, Field(gt=0.0, le=100.0)]
    weight_variance_total: Annotated[StrictFloat, Field(gt=0.0, le=100.0)]
    standardize_pages: Annotated[StrictInt, Field(ge=2, le=1_000_000)]
    percentile_window: Annotated[StrictInt, Field(ge=100, le=1_000_000)]


@dataclass(frozen=True, slots=True, config=_POLICY)
class FrontierPolicy:
    """Parent percentiles (0–1) decide tiers and admission of discovered links."""

    t1_pct: Unit
    t3_pct: Unit
    prune_pct: Unit
    random_admission: Unit
    resource_pct: Unit
    attachment_pct: Unit
    new_lane_restart_seconds: Annotated[StrictFloat, Field(gt=0.0, le=86_400.0)]
    recrawl_share: Annotated[StrictFloat, Field(ge=0.0, lt=1.0)]

    @model_validator(mode="after")
    def _ordered(self) -> FrontierPolicy:
        if not self.t3_pct <= self.prune_pct < self.t1_pct:
            raise ValueError("percentiles must satisfy t3_pct <= prune_pct < t1_pct")
        return self


@dataclass(frozen=True, slots=True, config=_POLICY)
class LabelingPolicy:
    """Label about ``rate`` of fetched pages; arm shares sum to one."""

    rate: Annotated[StrictFloat, Field(gt=0.0, le=1.0)]
    epistemic: Unit
    value: Unit
    random: Unit
    audit: Unit
    warm_labels: Annotated[StrictInt, Field(ge=0, le=100_000)]
    window: Annotated[StrictInt, Field(ge=10, le=1_000_000)]
    max_pending: Annotated[StrictInt, Field(ge=1, le=10_000)]

    @model_validator(mode="after")
    def _shares(self) -> LabelingPolicy:
        if not math.isclose(self.epistemic + self.value + self.random + self.audit, 1.0, abs_tol=1e-9):
            raise ValueError("labeling arm shares must sum to 1")
        return self


@dataclass(frozen=True, slots=True, config=_POLICY)
class SweepPolicy:
    threshold_initial: Annotated[StrictInt, Field(ge=0, le=URGENCY_MAX)]
    threshold_min: Annotated[StrictInt, Field(ge=0, le=URGENCY_MAX)]
    target_fraction: Annotated[StrictFloat, Field(gt=0.0, le=1.0)]
    adapt_rate: Annotated[StrictFloat, Field(gt=0.0, lt=1.0)]
    deadband: Annotated[StrictFloat, Field(ge=0.0, lt=1.0)]
    min_change_factor: Annotated[StrictFloat, Field(gt=0.0, le=1.0)]
    max_change_factor: Annotated[StrictFloat, Field(ge=1.0, le=100.0)]
    interest_floor: Unit
    uncertainty_weight: Unit
    base_interval_seconds: Annotated[StrictFloat, Field(gt=0.0, le=_INT32_MAX)]
    completion_exponent: Annotated[StrictFloat, Field(ge=0.0, le=16.0)]
    urgency_scale: Annotated[StrictFloat, Field(ge=0.0, le=_INT32_MAX)]

    @model_validator(mode="after")
    def _ordered(self) -> SweepPolicy:
        if self.threshold_min > self.threshold_initial:
            raise ValueError("threshold_min must not exceed threshold_initial")
        return self

    @property
    def exact_state(self) -> str:
        """Every recrawl scheduler input as canonical JSON."""
        return json.dumps({**asdict(self), "urgency_max": URGENCY_MAX},
                          ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True, slots=True, config=_POLICY)
class TopicLearningPolicy:
    version: Annotated[StrictStr, Field(pattern=r"^[!-~]{1,120}$")]
    model: ModelPolicy
    frontier: FrontierPolicy
    labeling: LabelingPolicy
    sweep: SweepPolicy


_POLICY_ADAPTER = TypeAdapter(TopicLearningPolicy)


def load_topic_learning_policy(path: str | Path | None = None) -> TopicLearningPolicy:
    try:
        payload = strict_json_loads(Path(path or _DEFAULT_POLICY_PATH).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise PolicyError(f"topic learning policy is unreadable: {type(exc).__name__}") from exc
    except ValueError as exc:
        raise PolicyError(f"topic learning policy is invalid: {exc}") from exc
    return topic_learning_policy_from_json(payload)


def topic_learning_policy_from_json(payload: object) -> TopicLearningPolicy:
    try:
        return _POLICY_ADAPTER.validate_python(payload)
    except ValidationError as exc:
        raise PolicyError(validation_summary(exc)) from None


__all__ = [
    "FrontierPolicy", "LabelingPolicy", "ModelPolicy", "PolicyError", "SweepPolicy",
    "TopicLearningPolicy", "load_topic_learning_policy", "topic_learning_policy_from_json",
]
