"""Trusted in-process timing for the frozen WP-01 feature/model workload."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
import platform
import time
from typing import Mapping

from benchmarks.g2.learning_frontier.experiment import (
    ExperimentBindings,
    ExperimentConfig,
    prepare_throughput_workload,
)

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
    sealed_input_sha256: str
    workload_sha256: str
    run_spec: ThroughputRunSpec
    run_spec_sha256: str
    environment: tuple[tuple[str, str | int], ...]
    environment_sha256: str
    candidate_count: int
    operation_count_per_sample: int
    elapsed_ns_samples: tuple[int, ...]
    artifact_sha256: str

    @classmethod
    def _from_measurement(
        cls,
        *,
        bindings: ExperimentBindings,
        sealed_input_sha256: str,
        workload_sha256: str,
        run_spec: ThroughputRunSpec,
        run_spec_sha256: str,
        environment: Mapping[str, str | int],
        environment_sha256: str,
        candidate_count: int,
        operation_count_per_sample: int,
        elapsed_ns_samples: tuple[int, ...],
        artifact_sha256: str,
    ) -> ThroughputEvidence:
        evidence = object.__new__(cls)
        values = {
            "bindings": bindings,
            "sealed_input_sha256": sealed_input_sha256,
            "workload_sha256": workload_sha256,
            "run_spec": run_spec,
            "run_spec_sha256": run_spec_sha256,
            "environment": tuple(environment.items()),
            "environment_sha256": environment_sha256,
            "candidate_count": candidate_count,
            "operation_count_per_sample": operation_count_per_sample,
            "elapsed_ns_samples": elapsed_ns_samples,
            "artifact_sha256": artifact_sha256,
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
            "sealed_input_sha256": self.sealed_input_sha256,
            "workload_sha256": self.workload_sha256,
            "run_spec": self.run_spec.as_dict(),
            "run_spec_sha256": self.run_spec_sha256,
            "environment": dict(self.environment),
            "environment_sha256": self.environment_sha256,
            "candidate_count": self.candidate_count,
            "operation_count_per_sample": self.operation_count_per_sample,
            "elapsed_ns_samples": list(self.elapsed_ns_samples),
            "artifact_sha256": self.artifact_sha256,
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

    spec_payload = run_spec.as_dict()
    spec_digest = _digest(spec_payload)
    environment = _environment_payload()
    environment_digest = _digest(environment)
    operation_count = workload.candidate_count * run_spec.repetitions
    content = {
        "profile": THROUGHPUT_EVIDENCE_PROFILE,
        "bindings": expected_bindings.as_dict(),
        "sealed_input_sha256": workload.sealed_input_sha256,
        "workload_sha256": workload.workload_sha256,
        "run_spec": spec_payload,
        "run_spec_sha256": spec_digest,
        "environment": environment,
        "environment_sha256": environment_digest,
        "candidate_count": workload.candidate_count,
        "operation_count_per_sample": operation_count,
        "elapsed_ns_samples": samples,
    }
    return ThroughputEvidence._from_measurement(
        bindings=expected_bindings,
        sealed_input_sha256=workload.sealed_input_sha256,
        workload_sha256=workload.workload_sha256,
        run_spec=run_spec,
        run_spec_sha256=spec_digest,
        environment=environment,
        environment_sha256=environment_digest,
        candidate_count=workload.candidate_count,
        operation_count_per_sample=operation_count,
        elapsed_ns_samples=tuple(samples),
        artifact_sha256=_digest(content),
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


def _digest(value: object) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")
    return hashlib.sha256(payload).hexdigest()


__all__ = [
    "THROUGHPUT_ENVIRONMENT_PROFILE",
    "THROUGHPUT_EVIDENCE_PROFILE",
    "THROUGHPUT_RUN_SPEC_PROFILE",
    "ThroughputEvidence",
    "ThroughputRunSpec",
    "run_learning_frontier_throughput",
]
