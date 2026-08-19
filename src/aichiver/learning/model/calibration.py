"""Checkpoint-bound online-model calibration telemetry."""

from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock, RLock


FORMAT_VERSION = 2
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

    def observe(self, prediction: float, outcome: float) -> None:
        _MetricBin.observe(self, prediction, outcome)
        self.bins[_bin_index(prediction, len(self.bins))].observe(prediction, outcome)

    def payload(self) -> dict[str, object]:
        payload: dict[str, object] = _MetricBin.payload(self)
        payload["bins"] = [item.payload() for item in self.bins]
        return payload


class CalibrationTelemetry:
    """Prediction-time calibration state persisted independently from WAFT.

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
        self._save_lock = Lock()
        self.reset()

    @property
    def bin_count(self) -> int:
        return self._bin_count

    def reset(self) -> None:
        with self._lock:
            self.total_updates = 0
            self.reward_unpaired_updates = 0
            self.direction_unpaired_updates = 0
            self.last_model_update_count = 0
            self.reward = _MetricAccumulator.empty(self._bin_count)
            self.direction = _MetricAccumulator.empty(self._bin_count)

    def observe_update(
        self,
        *,
        expected_reward: float | None,
        confidence: float | None,
        reward: float,
        model_update_count: int,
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
            return served_reward is not None and served_confidence is not None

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
                "reward_paired_updates": reward_paired,
                "reward_unpaired_updates": self.reward_unpaired_updates,
                "direction_paired_updates": direction_paired,
                "direction_unpaired_updates": self.direction_unpaired_updates,
                "last_model_update_count": self.last_model_update_count,
                "reward": {**reward_report, "count": reward_paired},
                "direction": {
                    "count": direction_paired,
                    "accuracy": _mean(self.direction.outcome_sum, direction_paired),
                    "confidence_mean": _mean(self.direction.prediction_sum, direction_paired),
                    "brier": _mean(self.direction.squared_error_sum, direction_paired),
                    "ece": _expected_calibration_error(self.direction),
                    "bins": direction_bins,
                },
            }

    def save(
        self,
        path: str | Path,
        *,
        feature_schema_version: int,
        model_update_count: int,
        model_digest: str,
    ) -> None:
        checkpoint_count = _required_nonnegative_int(
            model_update_count,
            name="model_update_count",
        )
        target = Path(path)
        with self._save_lock:
            with self._lock:
                payload = {
                    "format_version": FORMAT_VERSION,
                    "feature_schema_version": int(feature_schema_version),
                    "model_update_count": checkpoint_count,
                    "model_digest": _required_digest(model_digest),
                    "bin_count": self._bin_count,
                    "total_updates": self.total_updates,
                    "reward_unpaired_updates": self.reward_unpaired_updates,
                    "direction_unpaired_updates": self.direction_unpaired_updates,
                    "last_model_update_count": self.last_model_update_count,
                    "reward": self.reward.payload(),
                    "direction": self.direction.payload(),
                }
            _atomic_json_write(target, payload)

    def load(
        self,
        path: str | Path,
        *,
        feature_schema_version: int,
        model_update_count: int,
        model_digest: str,
    ) -> bool:
        try:
            payload = json.loads(Path(path).read_text(encoding="utf-8"))
            state = _decode_payload(
                payload,
                feature_schema_version=feature_schema_version,
                model_update_count=model_update_count,
                model_digest=model_digest,
                bin_count=self._bin_count,
            )
        except (OSError, UnicodeError, TypeError, ValueError):
            state = None
        if state is None:
            self.reset()
            return False
        with self._lock:
            (
                self.total_updates,
                self.reward_unpaired_updates,
                self.direction_unpaired_updates,
                self.last_model_update_count,
                self.reward,
                self.direction,
            ) = state
        return True


def calibration_sidecar_path(model_path: str | Path) -> Path:
    return Path(f"{Path(model_path)}.calibration.json")


def _decode_payload(
    payload: object,
    *,
    feature_schema_version: int,
    model_update_count: int,
    model_digest: str,
    bin_count: int,
) -> tuple[int, int, int, int, _MetricAccumulator, _MetricAccumulator] | None:
    if not isinstance(payload, dict) or set(payload) != {
        "format_version",
        "feature_schema_version",
        "model_update_count",
        "model_digest",
        "bin_count",
        "total_updates",
        "reward_unpaired_updates",
        "direction_unpaired_updates",
        "last_model_update_count",
        "reward",
        "direction",
    }:
        return None
    if (
        _exact_int(payload.get("format_version")) != FORMAT_VERSION
        or _exact_int(payload.get("feature_schema_version")) != feature_schema_version
        or _exact_int(payload.get("model_update_count")) != model_update_count
        or payload.get("model_digest") != _required_digest(model_digest)
        or _exact_int(payload.get("bin_count")) != bin_count
    ):
        return None
    total = _nonnegative_int(payload.get("total_updates"))
    reward_unpaired = _nonnegative_int(payload.get("reward_unpaired_updates"))
    direction_unpaired = _nonnegative_int(payload.get("direction_unpaired_updates"))
    last_update = _nonnegative_int(payload.get("last_model_update_count"))
    if (
        total is None
        or reward_unpaired is None
        or direction_unpaired is None
        or last_update is None
        or reward_unpaired > total
        or direction_unpaired > total
        or total > model_update_count
        or direction_unpaired < reward_unpaired
        or last_update > model_update_count
    ):
        return None
    reward_paired = total - reward_unpaired
    direction_paired = total - direction_unpaired
    reward = _decode_accumulator(payload.get("reward"), bin_count, reward_paired)
    direction = _decode_accumulator(
        payload.get("direction"),
        bin_count,
        direction_paired,
        binary_outcomes=True,
    )
    if reward is None or direction is None:
        return None
    return total, reward_unpaired, direction_unpaired, last_update, reward, direction


def _decode_accumulator(
    payload: object,
    bin_count: int,
    expected_count: int,
    *,
    binary_outcomes: bool = False,
) -> _MetricAccumulator | None:
    if not isinstance(payload, dict) or set(payload) != {
        "count",
        "prediction_sum",
        "outcome_sum",
        "absolute_error_sum",
        "squared_error_sum",
        "bins",
    }:
        return None
    decoded = _decode_metric(payload, binary_outcomes=binary_outcomes, allow_bins=True)
    if decoded is None:
        return None
    raw_bins = payload.get("bins")
    if not isinstance(raw_bins, list) or len(raw_bins) != bin_count:
        return None
    bins: list[_MetricBin] = []
    for index, raw in enumerate(raw_bins):
        item = _decode_metric(raw, binary_outcomes=binary_outcomes)
        if item is None:
            return None
        if item.count:
            prediction_mean = item.prediction_sum / item.count
            lower = index / bin_count
            upper = (index + 1) / bin_count
            if prediction_mean < lower - 1e-12 or prediction_mean > upper + 1e-12:
                return None
        bins.append(item)
    if decoded.count != expected_count or sum(item.count for item in bins) != expected_count:
        return None
    for field_name in (
        "prediction_sum",
        "outcome_sum",
        "absolute_error_sum",
        "squared_error_sum",
    ):
        if not _close(
            getattr(decoded, field_name),
            sum(getattr(item, field_name) for item in bins),
        ):
            return None
    return _MetricAccumulator(
        count=decoded.count,
        prediction_sum=decoded.prediction_sum,
        outcome_sum=decoded.outcome_sum,
        absolute_error_sum=decoded.absolute_error_sum,
        squared_error_sum=decoded.squared_error_sum,
        bins=bins,
    )


def _decode_metric(
    payload: object,
    *,
    binary_outcomes: bool = False,
    allow_bins: bool = False,
) -> _MetricBin | None:
    expected_keys = {
        "count",
        "prediction_sum",
        "outcome_sum",
        "absolute_error_sum",
        "squared_error_sum",
    }
    if not isinstance(payload, dict) or set(payload) != expected_keys | ({"bins"} if allow_bins else set()):
        return None
    count = _nonnegative_int(payload.get("count"))
    values = tuple(
        _finite_nonnegative(payload.get(name))
        for name in (
            "prediction_sum",
            "outcome_sum",
            "absolute_error_sum",
            "squared_error_sum",
        )
    )
    if count is None or any(value is None or value > count + 1e-6 for value in values):
        return None
    prediction_sum, outcome_sum, absolute_error_sum, squared_error_sum = values
    if (
        (count == 0 and any(not _close(value, 0.0) for value in values))
        or (binary_outcomes and not _close(outcome_sum, round(outcome_sum)))
        or abs(prediction_sum - outcome_sum) > absolute_error_sum + 1e-9
        or squared_error_sum > absolute_error_sum + 1e-9
        or (count and squared_error_sum + 1e-9 < absolute_error_sum**2 / count)
    ):
        return None
    return _MetricBin(count, values[0], values[1], values[2], values[3])


def _atomic_json_write(target: Path, payload: dict[str, object]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, tmp_name = tempfile.mkstemp(
        dir=target.parent,
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.close(descriptor)
        except OSError:
            pass
        Path(tmp_name).unlink(missing_ok=True)
        raise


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
    parsed = _nonnegative_int(value)
    if parsed is None:
        raise ValueError(f"{name} must be a nonnegative integer")
    return parsed


def _required_digest(value: object) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError("model_digest must be a lowercase SHA-256 digest")
    return value


def _nonnegative_int(value: object) -> int | None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        return None
    return value


def _exact_int(value: object) -> int | None:
    return value if type(value) is int else None


def _finite_nonnegative(value: object) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    numeric = float(value)
    return numeric if math.isfinite(numeric) and numeric >= 0.0 else None


def _bin_index(value: float, bin_count: int) -> int:
    return min(bin_count - 1, int(value * bin_count))


def _mean(total: float, count: int) -> float:
    return 0.0 if count <= 0 else float(total) / count


def _close(left: float, right: float) -> bool:
    return math.isclose(left, right, rel_tol=1e-12, abs_tol=1e-12)


__all__ = [
    "CalibrationTelemetry",
    "calibration_sidecar_path",
]
