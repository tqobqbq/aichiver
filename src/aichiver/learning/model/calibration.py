"""Online-model calibration telemetry, checkpointed with its model family."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from threading import RLock


FORMAT_VERSION = 4
DEFAULT_BIN_COUNT = 10
DIRECTION_THRESHOLD = 0.5


@dataclass(slots=True)
class _MetricBin:
    count: int = 0
    prediction_sum: float = 0.0
    outcome_sum: float = 0.0
    absolute_error_sum: float = 0.0
    squared_error_sum: float = 0.0

    def observe(self, prediction: float, outcome: float) -> None:
        error = prediction - outcome
        self.count += 1
        self.prediction_sum += prediction
        self.outcome_sum += outcome
        self.absolute_error_sum += abs(error)
        self.squared_error_sum += error * error

    def report(self) -> dict[str, int | float]:
        return {
            "count": self.count,
            "prediction_mean": _mean(self.prediction_sum, self.count),
            "outcome_mean": _mean(self.outcome_sum, self.count),
            "mae": _mean(self.absolute_error_sum, self.count),
            "mse": _mean(self.squared_error_sum, self.count),
        }

    def payload(self) -> dict[str, int | float]:
        return {
            "count": self.count,
            "prediction_sum": self.prediction_sum,
            "outcome_sum": self.outcome_sum,
            "absolute_error_sum": self.absolute_error_sum,
            "squared_error_sum": self.squared_error_sum,
        }


@dataclass(slots=True)
class _MetricAccumulator(_MetricBin):
    bins: list[_MetricBin] = field(default_factory=list)

    @classmethod
    def empty(cls, bin_count: int) -> _MetricAccumulator:
        return cls(bins=[_MetricBin() for _ in range(bin_count)])

    @classmethod
    def from_payload(cls, payload: Mapping[str, object]) -> _MetricAccumulator:
        bins = [_MetricBin(**item) for item in payload["bins"]]
        return cls(**{**payload, "bins": bins})

    def observe(self, prediction: float, outcome: float) -> None:
        _MetricBin.observe(self, prediction, outcome)
        self.bins[_bin_index(prediction, len(self.bins))].observe(prediction, outcome)

    def payload(self) -> dict[str, object]:
        payload: dict[str, object] = _MetricBin.payload(self)
        payload["bins"] = [item.payload() for item in self.bins]
        return payload


class CalibrationTelemetry:
    """Prediction-time calibration state.

    Reward calibration compares the served expected reward with the later
    continuous shaped reward. Direction calibration compares served confidence
    with whether the served reward direction was correct at the 0.5 threshold.
    Missing served snapshots are counted but never replaced by update-time
    predictions.
    """

    def __init__(self, *, bin_count: int = DEFAULT_BIN_COUNT) -> None:
        if not isinstance(bin_count, int) or isinstance(bin_count, bool) or bin_count <= 0:
            raise ValueError("bin_count must be a positive integer")
        self._bin_count = bin_count
        self._lock = RLock()
        self.reset()

    @property
    def bin_count(self) -> int:
        return self._bin_count

    def reset(self) -> None:
        with self._lock:
            self.total_updates = 0
            self.soft_updates = 0
            self.reward_unpaired_updates = 0
            self.direction_unpaired_updates = 0
            self.last_model_update_count = 0
            self.reward = _MetricAccumulator.empty(self._bin_count)
            self.direction = _MetricAccumulator.empty(self._bin_count)
            self.classes = [_MetricAccumulator.empty(self._bin_count) for _ in range(3)]
            self.class_log_loss_sum = 0.0

    @property
    def independent_updates(self) -> int:
        with self._lock:
            return self.total_updates - self.soft_updates

    def observe_update(
        self,
        *,
        expected_reward: float | None,
        confidence: float | None,
        reward: float,
        model_update_count: int,
        independent_label: bool = True,
        class_probabilities: tuple[float, float, float] | None = None,
        class_target: tuple[float, float, float] | None = None,
    ) -> bool:
        bounded_reward = _bounded_unit(reward, name="reward")
        served_reward = _optional_bounded_unit(expected_reward)
        served_confidence = _optional_bounded_unit(confidence)
        with self._lock:
            self.total_updates += 1
            self.last_model_update_count = max(
                self.last_model_update_count,
                _required_nonnegative_int(model_update_count, name="model_update_count"),
            )
            if not independent_label:
                self.soft_updates += 1
                return False
            if served_reward is None:
                self.reward_unpaired_updates += 1
            else:
                self.reward.observe(served_reward, bounded_reward)

            if served_reward is None or served_confidence is None:
                self.direction_unpaired_updates += 1
            else:
                direction_correct = float(
                    (served_reward >= DIRECTION_THRESHOLD)
                    == (bounded_reward >= DIRECTION_THRESHOLD)
                )
                self.direction.observe(served_confidence, direction_correct)
            if class_probabilities is not None and class_target is not None:
                for metric, prediction, target in zip(self.classes, class_probabilities, class_target, strict=True):
                    metric.observe(prediction, target)
                    self.class_log_loss_sum -= target * math.log(max(prediction, 1e-15))
            return served_reward is not None and served_confidence is not None

    def direction_calibration(self) -> tuple[int, float]:
        """The evidence count and calibration error needed for serving trust."""

        with self._lock:
            return self.direction.count, _expected_calibration_error(self.direction)

    def report(self) -> dict[str, object]:
        with self._lock:
            reward_report = self.reward.report()
            reward_report["bins"] = [item.report() for item in self.reward.bins]
            direction_bins = [
                {
                    "count": item.count,
                    "confidence_mean": _mean(item.prediction_sum, item.count),
                    "accuracy": _mean(item.outcome_sum, item.count),
                    "brier": _mean(item.squared_error_sum, item.count),
                }
                for item in self.direction.bins
            ]
            reward_paired = self.reward.count
            direction_paired = self.direction.count
            return {
                "format_version": FORMAT_VERSION,
                "bin_count": self._bin_count,
                "total_updates": self.total_updates,
                "independent_updates": self.independent_updates,
                "soft_updates": self.soft_updates,
                "reward_paired_updates": reward_paired,
                "reward_unpaired_updates": self.reward_unpaired_updates,
                "direction_paired_updates": direction_paired,
                "direction_unpaired_updates": self.direction_unpaired_updates,
                "last_model_update_count": self.last_model_update_count,
                "reward": {**reward_report, "count": reward_paired},
                "classes": {
                    "count": self.classes[0].count,
                    "brier": sum(_mean(item.squared_error_sum, item.count) for item in self.classes),
                    "log_loss": _mean(self.class_log_loss_sum, self.classes[0].count),
                    "per_class": {
                        name: {**item.report(), "ece": _expected_calibration_error(item)}
                        for name, item in zip(("strong", "weak", "irrelevant"), self.classes, strict=True)
                    },
                },
                "direction": {
                    "count": direction_paired,
                    "accuracy": _mean(self.direction.outcome_sum, direction_paired),
                    "confidence_mean": _mean(self.direction.prediction_sum, direction_paired),
                    "brier": _mean(self.direction.squared_error_sum, direction_paired),
                    "ece": _expected_calibration_error(self.direction),
                    "bins": direction_bins,
                },
            }

    def payload(self) -> dict[str, object]:
        """Return the complete state a family checkpoint persists."""

        with self._lock:
            return {
                "total_updates": self.total_updates,
                "soft_updates": self.soft_updates,
                "reward_unpaired_updates": self.reward_unpaired_updates,
                "direction_unpaired_updates": self.direction_unpaired_updates,
                "last_model_update_count": self.last_model_update_count,
                "reward": self.reward.payload(),
                "direction": self.direction.payload(),
                "classes": [item.payload() for item in self.classes],
                "class_log_loss_sum": self.class_log_loss_sum,
            }

    @classmethod
    def from_payload(cls, payload: Mapping[str, object]) -> CalibrationTelemetry:
        """Restore the state written by :meth:`payload`."""

        telemetry = cls()
        telemetry.total_updates = payload["total_updates"]
        telemetry.soft_updates = payload["soft_updates"]
        telemetry.reward_unpaired_updates = payload["reward_unpaired_updates"]
        telemetry.direction_unpaired_updates = payload["direction_unpaired_updates"]
        telemetry.last_model_update_count = payload["last_model_update_count"]
        telemetry.reward = _MetricAccumulator.from_payload(payload["reward"])
        telemetry.direction = _MetricAccumulator.from_payload(payload["direction"])
        telemetry.classes = [_MetricAccumulator.from_payload(item) for item in payload["classes"]]
        telemetry.class_log_loss_sum = payload["class_log_loss_sum"]
        if len(telemetry.classes) != 3 or not 0 <= telemetry.soft_updates <= telemetry.total_updates:
            raise ValueError("invalid independent calibration counts")
        if telemetry.reward.count + telemetry.reward_unpaired_updates != telemetry.independent_updates:
            raise ValueError("reward counts do not match independent updates")
        if telemetry.direction.count + telemetry.direction_unpaired_updates != telemetry.independent_updates:
            raise ValueError("direction counts do not match independent updates")
        bin_counts = {len(item.bins) for item in (telemetry.reward, telemetry.direction, *telemetry.classes)}
        if bin_counts != {telemetry.bin_count}:
            raise ValueError("calibration bins do not match the bin count")
        return telemetry


def _expected_calibration_error(accumulator: _MetricAccumulator) -> float:
    if accumulator.count <= 0:
        return 0.0
    return sum(
        (item.count / accumulator.count)
        * abs(_mean(item.prediction_sum, item.count) - _mean(item.outcome_sum, item.count))
        for item in accumulator.bins
        if item.count
    )


def _bounded_unit(value: object, *, name: str) -> float:
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be finite") from exc
    if not math.isfinite(numeric):
        raise ValueError(f"{name} must be finite")
    return max(0.0, min(1.0, numeric))


def _optional_bounded_unit(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(numeric) or not 0.0 <= numeric <= 1.0:
        return None
    return numeric


def _required_nonnegative_int(value: object, *, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{name} must be a nonnegative integer")
    return value


def _bin_index(value: float, bin_count: int) -> int:
    return min(bin_count - 1, int(value * bin_count))


def _mean(total: float, count: int) -> float:
    return 0.0 if count <= 0 else float(total) / count


__all__ = [
    "CalibrationTelemetry",
]
