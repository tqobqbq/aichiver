"""Trusted in-process timing for the frozen WP-01 feature/model workload."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import os
import platform
import time
from typing import Mapping

from benchmarks.g2.learning_frontier.experiment import (
    ExperimentBindings,
    ExperimentConfig,
    prepare_throughput_workload,
)
from .experiment_artifacts import _json_clone

THROUGHPUT_EVIDENCE_PROFILE = "aichiver-learning-frontier-throughput-evidence-v1"
THROUGHPUT_RUN_SPEC_PROFILE = "aichiver-learning-frontier-throughput-run-spec-v1"
THROUGHPUT_ENVIRONMENT_PROFILE = "aichiver-learning-frontier-throughput-environment-v1"


@dataclass(frozen=True, slots=True)
class ThroughputRunSpec:
    sample_count: int = 5
    repetitions: int = 3
    warmup_repetitions: int = 1

    def __post_init__(self) -> None:
        _bounded_positive_int(self.sample_count, "sample_count", 100)
        _bounded_positive_int(self.repetitions, "repetitions", 100)
        _bounded_nonnegative_int(
            self.warmup_repetitions,
            "warmup_repetitions",
            100,
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "profile": THROUGHPUT_RUN_SPEC_PROFILE,
            "sample_count": self.sample_count,
            "repetitions": self.repetitions,
            "warmup_repetitions": self.warmup_repetitions,
        }


@dataclass(frozen=True, slots=True, init=False)
class ThroughputEvidence:
    """Runner-issued raw samples; callers cannot construct a filled DTO."""

    bindings: ExperimentBindings
    sealed_input_snapshot: tuple[dict[str, object], ...]
    workload_snapshot: dict[str, object]
    run_spec: ThroughputRunSpec
    environment: tuple[tuple[str, str | int], ...]
    candidate_count: int
    operation_count_per_sample: int
    elapsed_ns_samples: tuple[int, ...]

    @classmethod
    def _from_measurement(
        cls,
        *,
        bindings: ExperimentBindings,
        sealed_input_snapshot: tuple[dict[str, object], ...],
        workload_snapshot: dict[str, object],
        run_spec: ThroughputRunSpec,
        environment: Mapping[str, str | int],
        candidate_count: int,
        operation_count_per_sample: int,
        elapsed_ns_samples: tuple[int, ...],
    ) -> ThroughputEvidence:
        evidence = object.__new__(cls)
        values = {
            "bindings": deepcopy(bindings),
            "sealed_input_snapshot": deepcopy(sealed_input_snapshot),
            "workload_snapshot": deepcopy(workload_snapshot),
            "run_spec": run_spec,
            "environment": tuple(environment.items()),
            "candidate_count": candidate_count,
            "operation_count_per_sample": operation_count_per_sample,
            "elapsed_ns_samples": elapsed_ns_samples,
        }
        for field, value in values.items():
            object.__setattr__(evidence, field, value)
        return evidence

    @property
    def candidates_per_second(self) -> float:
        """Derive throughput; the evidence never accepts or stores this ratio."""

        return (
            self.operation_count_per_sample
            * len(self.elapsed_ns_samples)
            * 1_000_000_000
            / sum(self.elapsed_ns_samples)
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "profile": THROUGHPUT_EVIDENCE_PROFILE,
            "bindings": self.bindings.as_dict(),
            "sealed_input_snapshot": _json_clone(self.sealed_input_snapshot),
            "workload_snapshot": _json_clone(self.workload_snapshot),
            "run_spec": self.run_spec.as_dict(),
            "environment": dict(self.environment),
            "candidate_count": self.candidate_count,
            "operation_count_per_sample": self.operation_count_per_sample,
            "elapsed_ns_samples": list(self.elapsed_ns_samples),
        }


def run_learning_frontier_throughput(
    *,
    train_records: tuple[Mapping[str, object], ...],
    sealed_input: bytes,
    config: ExperimentConfig,
    expected_bindings: ExperimentBindings,
    run_spec: ThroughputRunSpec,
) -> ThroughputEvidence:
    """Rebuild, time, and issue evidence in one trusted in-process call."""

    if type(run_spec) is not ThroughputRunSpec:
        raise TypeError("run_spec must be a ThroughputRunSpec")
    workload = prepare_throughput_workload(
        train_records=train_records,
        sealed_input=sealed_input,
        config=config,
        expected_bindings=expected_bindings,
    )
    if workload.candidate_count <= 0:
        raise ValueError("throughput workload contains no candidates")
    for _ in range(run_spec.warmup_repetitions):
        workload.execute_once()
    samples: list[int] = []
    for _ in range(run_spec.sample_count):
        started = time.perf_counter_ns()
        for _ in range(run_spec.repetitions):
            workload.execute_once()
        elapsed = time.perf_counter_ns() - started
        if elapsed <= 0:
            raise RuntimeError("throughput timer did not advance")
        samples.append(elapsed)
    workload.assert_frozen()

    operation_count = workload.candidate_count * run_spec.repetitions
    return ThroughputEvidence._from_measurement(
        bindings=expected_bindings,
        sealed_input_snapshot=workload.sealed_input_snapshot,
        workload_snapshot=workload.workload_snapshot,
        run_spec=run_spec,
        environment=_environment_payload(),
        candidate_count=workload.candidate_count,
        operation_count_per_sample=operation_count,
        elapsed_ns_samples=tuple(samples),
    )


def _environment_payload() -> dict[str, str | int]:
    return {
        "profile": THROUGHPUT_ENVIRONMENT_PROFILE,
        "system": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "python_implementation": platform.python_implementation(),
        "python_version": platform.python_version(),
        "logical_cpu_count": os.cpu_count() or 0,
    }


def _bounded_positive_int(value: object, label: str, maximum: int) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 1 <= value <= maximum
    ):
        raise ValueError(f"{label} must be an integer in 1..{maximum}")
    return value


def _bounded_nonnegative_int(value: object, label: str, maximum: int) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value <= maximum
    ):
        raise ValueError(f"{label} must be an integer in 0..{maximum}")
    return value


__all__ = [
    "THROUGHPUT_ENVIRONMENT_PROFILE",
    "THROUGHPUT_EVIDENCE_PROFILE",
    "THROUGHPUT_RUN_SPEC_PROFILE",
    "ThroughputEvidence",
    "ThroughputRunSpec",
    "run_learning_frontier_throughput",
]
