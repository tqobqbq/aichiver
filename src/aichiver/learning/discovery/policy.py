"""Strict rollout policy for link learning and adaptive frontier decisions.

Parsing never fills in missing or malformed production values. Callers may
catch :class:`PolicyError` and use the documented disabled/high-recall
execution fallback.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
import hashlib
import json
import math
from pathlib import Path
from typing import Any

from aichiver.feedback_limits import (
    MAX_AGGREGATE_TOP_K,
    MAX_FAST_FEEDBACK_BURST,
    MAX_FAST_FEEDBACK_LANE_CAPACITY,
)
from aichiver.learning.scheduling.urgency import URGENCY_MAX
from aichiver.strict_json import strict_json_loads


_DEFAULT_POLICY_PATH = (
    Path(__file__).resolve().parents[4] / "config" / "topic-learning-policy.json"
)

TOPIC_LEARNING_POLICY_FIELDS = frozenset(
    {"version", "mode", "value", "admission", "fast_feedback", "sweep"}
)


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


@dataclass(frozen=True, slots=True)
class ValuePolicy:
    aggregate_top_k: int
    aggregate_power: float
    aggregate_saturation: float
    lower_bound_expansion_floor: float
    weak_expansion_scale: float
    weak_expansion_min_weight: float


@dataclass(frozen=True, slots=True)
class AdmissionPolicy:
    threshold: float
    floor: float
    cold_exploration: float
    mature_exploration: float


@dataclass(frozen=True, slots=True)
class FastFeedbackPolicy:
    uniform_exploration_probability: float
    capacity: int
    max_burst: int


@dataclass(frozen=True, slots=True)
class SweepPolicy:
    urgency_max: int
    threshold_initial: int
    threshold_min: int
    target_fraction: float
    adapt_rate: float
    deadband: float
    min_change_factor: float
    max_change_factor: float
    interest_floor: float
    uncertainty_weight: float
    base_interval_seconds: float
    completion_exponent: float
    urgency_scale: float

    @property
    def stable_digest(self) -> str:
        """Digest every scheduler input that must stay frozen within a round."""

        payload = json.dumps(
            asdict(self),
            ensure_ascii=True,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("ascii")
        return hashlib.sha256(payload).hexdigest()[:32]


@dataclass(frozen=True, slots=True)
class TopicLearningPolicy:
    version: str
    mode: LearningMode
    value: ValuePolicy
    admission: AdmissionPolicy
    fast_feedback: FastFeedbackPolicy
    sweep: SweepPolicy

    @property
    def urgency_policy_version(self) -> str:
        return self.sweep.stable_digest


def load_topic_learning_policy(
    path: str | Path | None = None,
) -> TopicLearningPolicy:
    try:
        payload = strict_json_loads(
            Path(path or _DEFAULT_POLICY_PATH).read_text(encoding="utf-8")
        )
    except PolicyError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise PolicyError(
            f"topic learning policy is unreadable: {type(exc).__name__}"
        ) from exc
    except ValueError as exc:
        raise PolicyError(f"topic learning policy is invalid: {exc}") from exc
    return topic_learning_policy_from_json(payload)


def topic_learning_policy_from_json(payload: object) -> TopicLearningPolicy:
    root = _exact_object(payload, TOPIC_LEARNING_POLICY_FIELDS, "$")
    version = _text(root["version"], "version", maximum_bytes=120)
    try:
        mode = LearningMode(_text(root["mode"], "mode", maximum_bytes=32))
    except ValueError as exc:
        raise PolicyError("mode is unsupported") from exc

    value_raw = _exact_object(
        root["value"],
        {
            "aggregate_top_k",
            "aggregate_power",
            "aggregate_saturation",
            "lower_bound_expansion_floor",
            "weak_expansion_scale",
            "weak_expansion_min_weight",
        },
        "value",
    )
    value = ValuePolicy(
        aggregate_top_k=_integer(
            value_raw["aggregate_top_k"],
            "value.aggregate_top_k",
            minimum=1,
            maximum=MAX_AGGREGATE_TOP_K,
        ),
        aggregate_power=_number(
            value_raw["aggregate_power"],
            "value.aggregate_power",
            minimum=1.000_001,
            maximum=16.0,
        ),
        aggregate_saturation=_number(
            value_raw["aggregate_saturation"],
            "value.aggregate_saturation",
            minimum=1e-9,
            maximum=100.0,
        ),
        lower_bound_expansion_floor=_probability(
            value_raw["lower_bound_expansion_floor"],
            "value.lower_bound_expansion_floor",
        ),
        weak_expansion_scale=_probability(
            value_raw["weak_expansion_scale"], "value.weak_expansion_scale"
        ),
        weak_expansion_min_weight=_probability(
            value_raw["weak_expansion_min_weight"],
            "value.weak_expansion_min_weight",
        ),
    )
    if value.weak_expansion_min_weight > value.weak_expansion_scale:
        raise PolicyError(
            "value.weak_expansion_min_weight must not exceed weak_expansion_scale"
        )

    admission_raw = _exact_object(
        root["admission"],
        {"threshold", "floor", "cold_exploration", "mature_exploration"},
        "admission",
    )
    admission = AdmissionPolicy(
        threshold=_probability(admission_raw["threshold"], "admission.threshold"),
        floor=_probability(admission_raw["floor"], "admission.floor"),
        cold_exploration=_probability(
            admission_raw["cold_exploration"], "admission.cold_exploration"
        ),
        mature_exploration=_probability(
            admission_raw["mature_exploration"], "admission.mature_exploration"
        ),
    )
    if admission.floor >= admission.threshold:
        raise PolicyError("admission.floor must be lower than admission.threshold")
    if not 0.0 < admission.mature_exploration <= admission.cold_exploration:
        raise PolicyError(
            "admission exploration values must satisfy "
            "0 < mature_exploration <= cold_exploration"
        )

    fast_raw = _exact_object(
        root["fast_feedback"],
        {"uniform_exploration_probability", "capacity", "max_burst"},
        "fast_feedback",
    )
    fast_feedback = FastFeedbackPolicy(
        uniform_exploration_probability=_probability(
            fast_raw["uniform_exploration_probability"],
            "fast_feedback.uniform_exploration_probability",
        ),
        capacity=_integer(
            fast_raw["capacity"],
            "fast_feedback.capacity",
            minimum=1,
            maximum=MAX_FAST_FEEDBACK_LANE_CAPACITY,
        ),
        max_burst=_integer(
            fast_raw["max_burst"],
            "fast_feedback.max_burst",
            minimum=1,
            maximum=MAX_FAST_FEEDBACK_BURST,
        ),
    )
    if fast_feedback.max_burst > fast_feedback.capacity:
        raise PolicyError("fast_feedback.max_burst must not exceed capacity")

    sweep_raw = _exact_object(
        root["sweep"],
        {
            "urgency_max",
            "threshold_initial",
            "threshold_min",
            "target_fraction",
            "adapt_rate",
            "deadband",
            "min_change_factor",
            "max_change_factor",
            "interest_floor",
            "uncertainty_weight",
            "base_interval_seconds",
            "completion_exponent",
            "urgency_scale",
        },
        "sweep",
    )
    sweep = SweepPolicy(
        urgency_max=_integer(
            sweep_raw["urgency_max"],
            "sweep.urgency_max",
            minimum=1,
            maximum=2**31 - 1,
        ),
        threshold_initial=_integer(
            sweep_raw["threshold_initial"],
            "sweep.threshold_initial",
            minimum=0,
            maximum=2**31 - 1,
        ),
        threshold_min=_integer(
            sweep_raw["threshold_min"],
            "sweep.threshold_min",
            minimum=0,
            maximum=2**31 - 1,
        ),
        target_fraction=_probability(
            sweep_raw["target_fraction"], "sweep.target_fraction"
        ),
        adapt_rate=_number(
            sweep_raw["adapt_rate"],
            "sweep.adapt_rate",
            minimum=1e-9,
            maximum=0.999_999,
        ),
        deadband=_probability(sweep_raw["deadband"], "sweep.deadband"),
        min_change_factor=_number(
            sweep_raw["min_change_factor"],
            "sweep.min_change_factor",
            minimum=1e-9,
            maximum=1.0,
        ),
        max_change_factor=_number(
            sweep_raw["max_change_factor"],
            "sweep.max_change_factor",
            minimum=1.0,
            maximum=100.0,
        ),
        interest_floor=_probability(
            sweep_raw["interest_floor"], "sweep.interest_floor"
        ),
        uncertainty_weight=_number(
            sweep_raw["uncertainty_weight"],
            "sweep.uncertainty_weight",
            minimum=0.0,
            maximum=1.0,
        ),
        base_interval_seconds=_number(
            sweep_raw["base_interval_seconds"],
            "sweep.base_interval_seconds",
            minimum=1e-9,
            maximum=float(2**31 - 1),
        ),
        completion_exponent=_number(
            sweep_raw["completion_exponent"],
            "sweep.completion_exponent",
            minimum=0.0,
            maximum=16.0,
        ),
        urgency_scale=_number(
            sweep_raw["urgency_scale"],
            "sweep.urgency_scale",
            minimum=0.0,
            maximum=float(2**31 - 1),
        ),
    )
    if not 0.0 < sweep.target_fraction <= 1.0:
        raise PolicyError("sweep.target_fraction must be in (0, 1]")
    if sweep.deadband >= 1.0:
        raise PolicyError("sweep.deadband must be in [0, 1)")
    if sweep.urgency_max != URGENCY_MAX:
        raise PolicyError(f"sweep.urgency_max must equal {URGENCY_MAX}")
    if sweep.threshold_min > sweep.threshold_initial:
        raise PolicyError(
            "sweep.threshold_min must not exceed threshold_initial"
        )
    if sweep.threshold_initial > sweep.urgency_max:
        raise PolicyError("sweep.threshold_initial must not exceed urgency_max")
    if sweep.max_change_factor < sweep.min_change_factor:
        raise PolicyError(
            "sweep.max_change_factor must not be lower than min_change_factor"
        )

    return TopicLearningPolicy(
        version=version,
        mode=mode,
        value=value,
        admission=admission,
        fast_feedback=fast_feedback,
        sweep=sweep,
    )


def _exact_object(
    value: object,
    fields: set[str] | frozenset[str],
    path: str,
) -> dict[str, Any]:
    if not isinstance(value, dict) or any(type(key) is not str for key in value):
        raise PolicyError(f"{path} must be an object")
    missing = sorted(fields - set(value))
    unknown = sorted(set(value) - fields)
    if unknown:
        raise PolicyError(f"{path} has unknown fields: {', '.join(unknown)}")
    if missing:
        raise PolicyError(f"{path} is missing fields: {', '.join(missing)}")
    return value


def _text(value: object, path: str, *, maximum_bytes: int) -> str:
    if type(value) is not str or not value or value != value.strip():
        raise PolicyError(f"{path} must be canonical non-empty text")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise PolicyError(f"{path} must be valid UTF-8") from exc
    if size > maximum_bytes or any(ord(character) < 32 for character in value):
        raise PolicyError(f"{path} is outside its text bounds")
    return value


def _integer(value: object, path: str, *, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise PolicyError(
            f"{path} must be an integer in [{minimum}, {maximum}]"
        )
    return value


def _number(value: object, path: str, *, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PolicyError(f"{path} must be a finite number")
    result = float(value)
    if not math.isfinite(result) or not minimum <= result <= maximum:
        raise PolicyError(f"{path} must be in [{minimum}, {maximum}]")
    return result


def _probability(value: object, path: str) -> float:
    return _number(value, path, minimum=0.0, maximum=1.0)


__all__ = [
    "AdmissionPolicy",
    "FastFeedbackPolicy",
    "LearningMode",
    "PolicyError",
    "SweepPolicy",
    "TOPIC_LEARNING_POLICY_FIELDS",
    "TopicLearningPolicy",
    "ValuePolicy",
    "load_topic_learning_policy",
    "topic_learning_policy_from_json",
]
