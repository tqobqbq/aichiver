"""Evaluate and persist one Gate A-E dossier from sealed, typed evidence."""

from __future__ import annotations

import hashlib
import json
import math
import os
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .dataset import LearningFrontierInputError
from .evidence_producer import (
    AssertionEvidence,
    EvidenceBundle,
    MetricEvidence,
    produce_rollout_evidence,
)
from .rollout_catalog import (
    ASSERTION_CATALOG,
    METRIC_CATALOG,
    AssertionName,
    AssertionSpec,
    EvidenceSource,
    FrozenRolloutPolicy,
    GateName,
    MetricName,
    MetricSpec,
    MetricThreshold,
    SliceCategory,
    ThresholdDirection,
    validate_rollout_policy,
)
from .rollout_conformance import verify_rollout_code
from .rollout_statistics import (
    build_metric_series,
    inside_metric_domain,
    stratified_interval,
)
from .sealed import (
    SealedRegistry,
    SealedRunOutput,
    _decode_canonical_object,
    _read_regular,
    open_sealed_evaluation,
    verify_sealed_run_output,
)

if TYPE_CHECKING:
    from .experiment import ExperimentConfig


ROLLOUT_DOSSIER_PROFILE = "aichiver-learning-frontier-rollout-dossier-v2"
MAX_ROLLOUT_DOSSIER_BYTES = 64 * 1024 * 1024
_ROLLOUT_EVALUATION_TOKEN = object()


@dataclass(frozen=True, slots=True)
class DossierReason:
    code: str
    evidence: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "evidence": self.evidence,
            "message": self.message,
        }


@dataclass(frozen=True, slots=True)
class GateEvaluation:
    gate: GateName
    passed: bool
    reasons: tuple[DossierReason, ...]


@dataclass(frozen=True, slots=True)
class MetricObservation:
    metric: MetricName
    gate: GateName
    provenance: EvidenceSource
    slice_name: str
    sample_size: int
    status: str
    estimate: float | None
    confidence_lower: float | None
    confidence_upper: float | None
    pass_minimum: float | None
    pass_maximum: float | None

    def as_dict(self) -> dict[str, object]:
        return {
            "metric": self.metric.value,
            "gate": self.gate.value,
            "provenance": self.provenance.value,
            "slice_name": self.slice_name,
            "sample_size": self.sample_size,
            "status": self.status,
            "estimate": self.estimate,
            "confidence_lower": self.confidence_lower,
            "confidence_upper": self.confidence_upper,
            "pass_minimum": self.pass_minimum,
            "pass_maximum": self.pass_maximum,
        }


@dataclass(frozen=True, slots=True)
class AssertionObservation:
    assertion: AssertionName
    gate: GateName
    provenance: EvidenceSource
    sample_size: int
    status: str
    passed: bool | None

    def as_dict(self) -> dict[str, object]:
        return {
            "assertion": self.assertion.value,
            "gate": self.gate.value,
            "provenance": self.provenance.value,
            "sample_size": self.sample_size,
            "status": self.status,
            "passed": self.passed,
        }


@dataclass(frozen=True, slots=True)
class RolloutBindings:
    registry_sha256: str
    gold_index_sha256: str
    challenge_id: str
    challenge_sha256: str
    prepare_claim_sha256: str
    claim_sha256: str
    final_receipt_sha256: str
    dataset_manifest_sha256: str
    freeze_receipt_sha256: str
    frozen_test_sha256: str
    f0_report_sha256: str
    experiment_artifact_sha256: str
    experiment_bindings_sha256: str
    throughput_artifact_sha256: str
    throughput_environment_sha256: str
    experiment_code_sha256: str
    train_input_sha256: str
    validation_input_sha256: str
    input_sha256: str
    gold_sha256: str
    rollout_policy_sha256: str
    experiment_config_sha256: str
    code_sha256: str
    feature_schema_sha256: str
    model_sha256: str
    environment_sha256: str
    run_profile_sha256: str
    output_sha256: str
    payload_sha256: str
    runtime_trace_sha256: str

    def as_dict(self) -> dict[str, str]:
        return {
            name: getattr(self, name)
            for name in self.__dataclass_fields__
        }


@dataclass(frozen=True, slots=True)
class RolloutEvaluation:
    bindings: RolloutBindings
    gates: tuple[GateEvaluation, ...]
    metrics: tuple[MetricObservation, ...]
    assertions: tuple[AssertionObservation, ...]
    _token: object = field(repr=False, compare=False)

    @property
    def sealed_rollout_passed(self) -> bool:
        return (
            self._token is _ROLLOUT_EVALUATION_TOKEN
            and _valid_dossier_census(self)
            and _all_observations_available_and_passing(self)
            and all(item.passed and not item.reasons for item in self.gates)
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "profile": ROLLOUT_DOSSIER_PROFILE,
            "bindings": self.bindings.as_dict(),
            "status": "passed" if self.sealed_rollout_passed else "failed",
            "sealed_rollout_passed": self.sealed_rollout_passed,
            "metrics": [item.as_dict() for item in self.metrics],
            "assertions": [item.as_dict() for item in self.assertions],
            "gates": {
                item.gate.value: {
                    "passed": item.passed,
                    "reasons": [reason.as_dict() for reason in item.reasons],
                }
                for item in self.gates
            },
        }

    @property
    def sha256(self) -> str:
        return _sha256(_canonical_json(self.as_dict()))


def write_rollout_dossier_once(
    path: str | Path,
    evaluation: RolloutEvaluation,
) -> str:
    """Durably persist one evaluator-created dossier without replacement."""

    if (
        type(evaluation) is not RolloutEvaluation
        or evaluation._token is not _ROLLOUT_EVALUATION_TOKEN
        or not _valid_dossier_census(evaluation)
    ):
        _error(
            "rollout_dossier_invalid",
            "only a verified evaluator result is writable",
        )
    encoded = _canonical_json(evaluation.as_dict())
    if len(encoded) > MAX_ROLLOUT_DOSSIER_BYTES:
        _error("rollout_dossier_too_large", "rollout dossier exceeds its byte bound")
    target = Path(path)
    if target.is_symlink() or target.exists():
        _error("rollout_dossier_exists", "rollout dossier path already exists")
    try:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = os.open(
            target,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0),
            0o600,
        )
    except FileExistsError:
        _error("rollout_dossier_exists", "rollout dossier path already exists")
    except OSError as exc:
        _error("rollout_dossier_unwritable", f"cannot create rollout dossier: {exc}")
    try:
        with os.fdopen(descriptor, "wb") as stream:
            if stream.write(encoded) != len(encoded):
                raise OSError("short write while writing rollout dossier")
            stream.flush()
            os.fsync(stream.fileno())
        directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except OSError as exc:
        _error(
            "rollout_dossier_unwritable",
            f"cannot durably write rollout dossier: {exc}",
        )
    load_and_verify_rollout_dossier(target, expected=evaluation)
    return _sha256(encoded)


def load_and_verify_rollout_dossier(
    path: str | Path,
    *,
    expected: RolloutEvaluation,
) -> RolloutEvaluation:
    """Verify durable dossier bytes against a freshly derived evaluation.

    Raw dossier rows never acquire evaluator authority by being decoded.  A
    caller must first reproduce the trusted evaluation from the sealed
    registry/output/policy chain; this verifier then proves that the bounded,
    canonical durable bytes are exactly that complete result.
    """

    if (
        type(expected) is not RolloutEvaluation
        or expected._token is not _ROLLOUT_EVALUATION_TOKEN
        or not _valid_dossier_census(expected)
    ):
        _error(
            "rollout_dossier_invalid",
            "dossier verification requires a freshly derived evaluator result",
        )
    raw = _read_regular(
        Path(path),
        label="rollout dossier",
        maximum=MAX_ROLLOUT_DOSSIER_BYTES,
        code="rollout_dossier_invalid",
    )
    try:
        _decode_canonical_object(
            raw,
            code="rollout_dossier_invalid",
            newline_terminated=False,
        )
    except LearningFrontierInputError as exc:
        if exc.code == "rollout_dossier_invalid":
            raise
        _error("rollout_dossier_invalid", str(exc))
    if raw != _canonical_json(expected.as_dict()):
        _error(
            "rollout_dossier_mismatch",
            "durable rollout dossier differs from the freshly derived evaluation",
        )
    return expected


def evaluate_sealed_rollout(
    *,
    registry: SealedRegistry,
    run_output: SealedRunOutput,
    input_path: str | Path,
    experiment_config: ExperimentConfig,
    policy: FrozenRolloutPolicy,
) -> RolloutEvaluation:
    """Verify, derive, and evaluate one complete sealed rollout."""

    validate_rollout_policy(policy)
    if type(run_output) is not SealedRunOutput:
        _error("sealed_output_invalid", "dossier requires a SealedRunOutput")
    reasons: dict[GateName, list[DossierReason]] = {gate: [] for gate in GateName}
    metric_observations: list[MetricObservation] = []
    assertion_observations: list[AssertionObservation] = []
    try:
        verify_sealed_run_output(run_output, registry=registry)
        _verify_registry_binding(registry, run_output)
        _verify_config(experiment_config, run_output)
        if run_output.challenge.rollout_policy_sha256 != policy.sha256:
            _error(
                "rollout_policy_mismatch",
                "policy differs from registered challenge",
            )
        verify_rollout_code(run_output.challenge.code_sha256)
        evaluation_input = open_sealed_evaluation(
            registry=registry,
            run_output=run_output,
            input_path=input_path,
        )
        evidence = produce_rollout_evidence(
            sealed_evaluation=evaluation_input,
            experiment_config=experiment_config,
        )
        metric_evidence, assertion_evidence = _index_evidence(evidence)
    except (
        AttributeError,
        LearningFrontierInputError,
        OSError,
        OverflowError,
        RecursionError,
        TypeError,
        ValueError,
    ) as exc:
        _all(
            reasons,
            getattr(exc, "code", "rollout_dossier_invalid"),
            "dossier",
            str(exc),
        )
        metric_observations.extend(_missing_metric_observations(policy, "invalid"))
        assertion_observations.extend(
            _missing_assertion_observations(policy, "invalid")
        )
        return _evaluation(
            run_output,
            policy,
            reasons,
            metric_observations,
            assertion_observations,
        )

    _validate_page_slices(policy, evidence.page_slices, reasons)
    metric_specs = {item.name: item for item in METRIC_CATALOG}
    for threshold in policy.metrics:
        spec = metric_specs[threshold.metric]
        item = metric_evidence.get((threshold.metric, threshold.slice_name))
        if item is None:
            _one(
                reasons,
                spec.gate,
                "missing_derived_metric_evidence",
                threshold.metric.value,
                f"no {spec.source.value} facts for {threshold.slice_name}",
            )
            metric_observations.append(
                _missing_metric_observation(spec, threshold, "missing")
            )
            continue
        if item.provenance != spec.source.value:
            _one(
                reasons,
                spec.gate,
                "metric_provenance_mismatch",
                threshold.metric.value,
                "derived evidence has the wrong provenance",
            )
            metric_observations.append(
                _missing_metric_observation(spec, threshold, "invalid")
            )
            continue
        try:
            metric_observations.append(
                _evaluate_metric(
                    spec,
                    threshold,
                    item,
                    policy,
                    run_output.challenge_sha256,
                    reasons,
                )
            )
        except (
            LearningFrontierInputError,
            OverflowError,
            RecursionError,
            TypeError,
            ValueError,
        ) as exc:
            _one(
                reasons,
                spec.gate,
                getattr(exc, "code", "derived_metric_invalid"),
                threshold.metric.value,
                str(exc),
            )
            metric_observations.append(
                _missing_metric_observation(spec, threshold, "invalid")
            )

    assertion_specs = {item.name: item for item in ASSERTION_CATALOG}
    for threshold in policy.assertions:
        spec = assertion_specs[threshold.assertion]
        item = assertion_evidence.get(threshold.assertion)
        if item is None:
            _one(
                reasons,
                spec.gate,
                "missing_derived_assertion_evidence",
                threshold.assertion.value,
                f"no {spec.source.value} facts",
            )
            assertion_observations.append(
                _missing_assertion_observation(spec, "missing")
            )
            continue
        if item.provenance != spec.source.value:
            _one(
                reasons,
                spec.gate,
                "assertion_provenance_mismatch",
                threshold.assertion.value,
                "derived evidence has the wrong provenance",
            )
            assertion_observations.append(
                _missing_assertion_observation(spec, "invalid")
            )
            continue
        if item.sample_size < threshold.minimum_sample_size:
            _one(
                reasons,
                spec.gate,
                "insufficient_assertion_sample_size",
                threshold.assertion.value,
                "derived cases are below the frozen minimum",
            )
        if not item.passed:
            _one(
                reasons,
                spec.gate,
                "behavioral_assertion_failed",
                threshold.assertion.value,
                "derived runtime/sealed facts violate the invariant",
            )
        assertion_observations.append(
            AssertionObservation(
                threshold.assertion,
                spec.gate,
                spec.source,
                item.sample_size,
                "available",
                item.passed,
            )
        )
    return _evaluation(
        run_output,
        policy,
        reasons,
        metric_observations,
        assertion_observations,
    )


def _index_evidence(
    bundle: EvidenceBundle,
) -> tuple[
    dict[tuple[MetricName, str], MetricEvidence],
    dict[AssertionName, AssertionEvidence],
]:
    metrics: dict[tuple[MetricName, str], MetricEvidence] = {}
    for item in bundle.metrics:
        try:
            name = MetricName(item.metric)
        except ValueError:
            _error(
                "derived_evidence_invalid",
                f"unknown derived metric: {item.metric}",
            )
        key = name, item.slice_name
        if key in metrics:
            _error(
                "derived_evidence_invalid",
                f"duplicate derived metric: {item.metric}",
            )
        metrics[key] = item
    assertions: dict[AssertionName, AssertionEvidence] = {}
    for item in bundle.assertions:
        try:
            name = AssertionName(item.assertion)
        except ValueError:
            _error(
                "derived_evidence_invalid",
                f"unknown derived assertion: {item.assertion}",
            )
        if name in assertions:
            _error(
                "derived_evidence_invalid",
                f"duplicate derived assertion: {item.assertion}",
            )
        assertions[name] = item
    return metrics, assertions


def _evaluate_metric(
    spec: MetricSpec,
    threshold: MetricThreshold,
    evidence: MetricEvidence,
    policy: FrozenRolloutPolicy,
    challenge_sha256: str,
    reasons: dict[GateName, list[DossierReason]],
) -> MetricObservation:
    evidence_name = f"{spec.name.value}:{threshold.slice_name}"
    if len(evidence.data) < threshold.minimum_sample_size:
        _one(
            reasons,
            spec.gate,
            "insufficient_sample_size",
            evidence_name,
            "derived samples are below the frozen minimum",
        )
    strata: dict[str, int] = defaultdict(int)
    for item in evidence.data:
        strata[item.stratum] += 1
    if any(count < 2 for count in strata.values()):
        _one(
            reasons,
            spec.gate,
            "insufficient_stratum_sample_size",
            evidence_name,
            "every bootstrap stratum requires at least two immutable cases",
        )
    estimate, lower, upper = stratified_interval(
        build_metric_series(evidence, spec, threshold),
        policy.confidence,
        salt=f"{challenge_sha256}:{evidence_name}",
    )
    if not all(
        inside_metric_domain(value, spec)
        for value in (estimate, lower, upper)
    ):
        _error(
            "derived_metric_invalid",
            "metric estimate is outside its theoretical domain",
        )
    if spec.direction is ThresholdDirection.MINIMUM:
        passed = (
            estimate >= float(threshold.pass_minimum)
            and lower >= float(threshold.pass_minimum)
        )
    elif spec.direction is ThresholdDirection.MAXIMUM:
        passed = (
            estimate <= float(threshold.pass_maximum)
            and upper <= float(threshold.pass_maximum)
        )
    else:
        passed = (
            estimate >= float(threshold.pass_minimum)
            and estimate <= float(threshold.pass_maximum)
            and lower >= float(threshold.pass_minimum)
            and upper <= float(threshold.pass_maximum)
        )
    if not passed:
        _one(
            reasons,
            spec.gate,
            "frozen_metric_failed",
            evidence_name,
            f"recomputed {estimate:g} [{lower:g}, {upper:g}] misses threshold",
        )
    return MetricObservation(
        metric=spec.name,
        gate=spec.gate,
        provenance=spec.source,
        slice_name=threshold.slice_name,
        sample_size=len(evidence.data),
        status="available",
        estimate=estimate,
        confidence_lower=lower,
        confidence_upper=upper,
        pass_minimum=threshold.pass_minimum,
        pass_maximum=threshold.pass_maximum,
    )


def _missing_metric_observation(
    spec: MetricSpec,
    threshold: MetricThreshold,
    status: str,
) -> MetricObservation:
    return MetricObservation(
        spec.name,
        spec.gate,
        spec.source,
        threshold.slice_name,
        0,
        status,
        None,
        None,
        None,
        threshold.pass_minimum,
        threshold.pass_maximum,
    )


def _missing_metric_observations(
    policy: FrozenRolloutPolicy,
    status: str,
) -> tuple[MetricObservation, ...]:
    specs = {item.name: item for item in METRIC_CATALOG}
    return tuple(
        _missing_metric_observation(specs[item.metric], item, status)
        for item in policy.metrics
    )


def _missing_assertion_observation(
    spec: AssertionSpec,
    status: str,
) -> AssertionObservation:
    return AssertionObservation(spec.name, spec.gate, spec.source, 0, status, None)


def _missing_assertion_observations(
    policy: FrozenRolloutPolicy,
    status: str,
) -> tuple[AssertionObservation, ...]:
    specs = {item.name: item for item in ASSERTION_CATALOG}
    return tuple(
        _missing_assertion_observation(specs[item.assertion], status)
        for item in policy.assertions
    )


def _verify_config(config: ExperimentConfig, output: SealedRunOutput) -> None:
    from .experiment import ExperimentConfig, canonical_experiment_config_sha256

    if type(config) is not ExperimentConfig:
        _error("rollout_config_invalid", "dossier requires an ExperimentConfig")
    if (
        canonical_experiment_config_sha256(config)
        != output.challenge.experiment_config_sha256
    ):
        _error(
            "rollout_config_mismatch",
            "experiment config does not match sealed identity",
        )


def _verify_registry_binding(
    registry: SealedRegistry,
    output: SealedRunOutput,
) -> None:
    if type(registry) is not SealedRegistry or registry != output.registry:
        _error(
            "sealed_registry_mismatch",
            "dossier output does not belong to the trusted sealed registry",
        )


def _validate_page_slices(
    policy: FrozenRolloutPolicy,
    actual: frozenset[tuple[str, str]],
    reasons: dict[GateName, list[DossierReason]],
) -> None:
    categories = {category for category, _name in actual}
    if not {SliceCategory.SHORT.value, SliceCategory.NOISY.value}.issubset(
        categories
    ):
        _one(
            reasons,
            GateName.B,
            "sealed_slice_manifest_incomplete",
            "page",
            "sealed records do not enumerate short and noisy slices",
        )
    for spec in METRIC_CATALOG:
        if not spec.page_slices:
            continue
        frozen = {
            (item.slice_category.value, item.slice_name)
            for item in policy.metrics
            if item.metric is spec.name
        }
        if frozen != actual:
            _one(
                reasons,
                spec.gate,
                "frozen_slice_manifest_mismatch",
                spec.name.value,
                "frozen page slices do not exactly match sealed records",
            )


def _evaluation(
    output: SealedRunOutput,
    policy: FrozenRolloutPolicy,
    reasons: dict[GateName, list[DossierReason]],
    metrics: list[MetricObservation],
    assertions: list[AssertionObservation],
) -> RolloutEvaluation:
    challenge = output.challenge
    return RolloutEvaluation(
        RolloutBindings(
            registry_sha256=output.registry.sha256,
            gold_index_sha256=output.registry.gold_index_sha256,
            challenge_id=challenge.challenge_id,
            challenge_sha256=challenge.sha256,
            prepare_claim_sha256=challenge.prepare_claim_sha256,
            claim_sha256=output.claim_sha256,
            final_receipt_sha256=output.final_receipt_sha256,
            dataset_manifest_sha256=challenge.dataset_manifest_sha256,
            freeze_receipt_sha256=challenge.freeze_receipt_sha256,
            frozen_test_sha256=challenge.frozen_test_sha256,
            f0_report_sha256=challenge.f0_report_sha256,
            experiment_artifact_sha256=challenge.experiment_artifact_sha256,
            experiment_bindings_sha256=challenge.experiment_bindings_sha256,
            throughput_artifact_sha256=challenge.throughput_artifact_sha256,
            throughput_environment_sha256=(
                challenge.throughput_environment_sha256
            ),
            experiment_code_sha256=challenge.experiment_code_sha256,
            train_input_sha256=challenge.train_input_sha256,
            validation_input_sha256=challenge.validation_input_sha256,
            input_sha256=challenge.input_sha256,
            gold_sha256=challenge.gold_sha256,
            rollout_policy_sha256=policy.sha256,
            experiment_config_sha256=challenge.experiment_config_sha256,
            code_sha256=challenge.code_sha256,
            feature_schema_sha256=challenge.feature_schema_sha256,
            model_sha256=challenge.model_sha256,
            environment_sha256=challenge.environment_sha256,
            run_profile_sha256=challenge.run_profile_sha256,
            output_sha256=output.output_sha256,
            payload_sha256=output.payload_sha256,
            runtime_trace_sha256=output.runtime_trace_sha256,
        ),
        tuple(
            GateEvaluation(gate, not reasons[gate], tuple(reasons[gate]))
            for gate in GateName
        ),
        tuple(sorted(metrics, key=lambda item: (item.metric.value, item.slice_name))),
        tuple(sorted(assertions, key=lambda item: item.assertion.value)),
        _ROLLOUT_EVALUATION_TOKEN,
    )


def _valid_dossier_census(evaluation: RolloutEvaluation) -> bool:
    gates = [item.gate for item in evaluation.gates]
    if (
        len(gates) != len(GateName)
        or len(set(gates)) != len(gates)
        or set(gates) != set(GateName)
    ):
        return False
    metric_specs = {item.name: item for item in METRIC_CATALOG}
    metric_keys = [(item.metric, item.slice_name) for item in evaluation.metrics]
    if (
        len(metric_keys) != len(set(metric_keys))
        or {item.metric for item in evaluation.metrics} != set(MetricName)
        or any(
            item.gate is not metric_specs[item.metric].gate
            or item.provenance is not metric_specs[item.metric].source
            for item in evaluation.metrics
        )
    ):
        return False
    assertion_specs = {item.name: item for item in ASSERTION_CATALOG}
    assertion_names = [item.assertion for item in evaluation.assertions]
    return (
        len(assertion_names) == len(AssertionName)
        and len(set(assertion_names)) == len(assertion_names)
        and set(assertion_names) == set(AssertionName)
        and all(
            item.gate is assertion_specs[item.assertion].gate
            and item.provenance is assertion_specs[item.assertion].source
            for item in evaluation.assertions
        )
    )


def _all_observations_available_and_passing(
    evaluation: RolloutEvaluation,
) -> bool:
    return all(
        item.status == "available"
        and item.sample_size >= 2
        and _finite(item.estimate)
        and _finite(item.confidence_lower)
        and _finite(item.confidence_upper)
        for item in evaluation.metrics
    ) and all(
        item.status == "available"
        and item.sample_size >= 2
        and item.passed is True
        for item in evaluation.assertions
    )


def _one(
    reasons: dict[GateName, list[DossierReason]],
    gate: GateName,
    code: str,
    evidence: str,
    message: str,
) -> None:
    reasons[gate].append(DossierReason(code, evidence, message))


def _all(
    reasons: dict[GateName, list[DossierReason]],
    code: str,
    evidence: str,
    message: str,
) -> None:
    for gate in GateName:
        _one(reasons, gate, code, evidence, message)


def _finite(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
    )


def _canonical_json(payload: object) -> bytes:
    return json.dumps(
        payload,
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _error(code: str, message: str) -> None:
    raise LearningFrontierInputError(code, message)


__all__ = [
    "ROLLOUT_DOSSIER_PROFILE",
    "RolloutEvaluation",
    "evaluate_sealed_rollout",
    "load_and_verify_rollout_dossier",
    "write_rollout_dossier_once",
]
