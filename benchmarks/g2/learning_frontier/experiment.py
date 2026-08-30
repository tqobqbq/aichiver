"""WP-01 learning-frontier experiment use-case facade.

Implementation is split by trust boundary: canonical artifacts, raw authority
records, frozen replay, and sealed execution/reveal.  This module intentionally
contains only orchestration and the stable public surface.
"""

from __future__ import annotations

from collections.abc import Mapping

from .experiment_artifacts import (
    EXPERIMENT_CONFIG_PROFILE,
    EXPERIMENT_PROFILE,
    GROUPING_FIELDS,
    PAGE_LENGTHS,
    SEALED_GOLD_ROW_PROFILE,
    SEALED_INPUT_ROW_PROFILE,
    SEALED_OUTPUT_ROW_PROFILE,
    THROUGHPUT_WORKLOAD_PROFILE,
    ExperimentBindings,
    ExperimentConfig,
    ExperimentResult,
    _Unavailable,
    _code_digest,
    _feature_schema_digest,
    _json_digest,
    _unavailable,
    canonical_experiment_config_sha256,
    canonical_experiment_input_sha256,
    experiment_config_from_json,
    experiment_config_to_json,
    experiment_result_from_json,
    verify_experiment_result,
)
from .experiment_records import (
    _parse_rows,
    _require_split_contract,
    _snapshot_rows,
    validate_experiment_records,
)
from .experiment_replay import (
    PreparedThroughputWorkload,
    _create_models,
    _model_digest,
    _replay,
    _require_training_coverage,
    _require_validation_coverage,
    _train,
    _update_counts,
)
from .experiment_sealed import (
    join_sealed_learning_frontier_records,
    prepare_throughput_workload,
    run_sealed_learning_frontier_replay,
)


def run_learning_frontier_experiment(
    *,
    train_records: tuple[Mapping[str, object], ...],
    validation_records: tuple[Mapping[str, object], ...],
    config: ExperimentConfig,
) -> ExperimentResult:
    """Train once, freeze, and replay validation without any model mutation."""

    if type(config) is not ExperimentConfig:
        raise TypeError("config must be an ExperimentConfig")
    try:
        train_payloads, train_digest = _snapshot_rows(train_records, label="train")
        validation_payloads, validation_digest = _snapshot_rows(
            validation_records,
            label="validation",
        )
        train = _parse_rows(train_payloads, split="train")
        validation = _parse_rows(validation_payloads, split="validation")
        _require_split_contract(train, validation)

        config_digest = canonical_experiment_config_sha256(config)
        code_digest = _code_digest()
        feature_digest = _feature_schema_digest()
        models = _create_models(
            config,
            config_digest=config_digest,
            train_input_digest=train_digest,
        )
        training = _train(models, train, config=config)
        _require_training_coverage(training)
        frozen_model_digest = _model_digest(models)
        frozen_updates = _update_counts(models)

        metric_records, validation_diagnostics = _replay(
            models,
            validation,
            config=config,
        )
        if (
            _model_digest(models) != frozen_model_digest
            or _update_counts(models) != frozen_updates
        ):
            raise RuntimeError("validation replay mutated a frozen training model")
        _require_validation_coverage(validation_diagnostics)

        bindings = ExperimentBindings(
            config_sha256=config_digest,
            code_sha256=code_digest,
            feature_schema_sha256=feature_digest,
            train_input_sha256=train_digest,
            validation_input_sha256=validation_digest,
            model_sha256=frozen_model_digest,
            model_lineages=tuple(
                (name, family.lineage) for name, family in models.named()
            ),
            model_update_counts=frozen_updates,
        )
        diagnostics = {
            "training": training,
            "validation": validation_diagnostics,
            "strict_train_then_validation": True,
            "validation_model_digest_unchanged": True,
        }
        artifact = _json_digest(
            {
                "profile": EXPERIMENT_PROFILE,
                "bindings": bindings.as_dict(),
                "metric_records": metric_records,
                "diagnostics": diagnostics,
            }
        )
        return ExperimentResult(
            status="complete",
            reasons=(),
            bindings=bindings,
            metric_records=tuple(metric_records),
            diagnostics=diagnostics,
            artifact_sha256=artifact,
        )
    except _Unavailable as exc:
        return _unavailable(exc.code, str(exc))
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        return _unavailable("experiment_input_invalid", str(exc))


__all__ = [
    "EXPERIMENT_CONFIG_PROFILE",
    "EXPERIMENT_PROFILE",
    "SEALED_GOLD_ROW_PROFILE",
    "SEALED_INPUT_ROW_PROFILE",
    "SEALED_OUTPUT_ROW_PROFILE",
    "THROUGHPUT_WORKLOAD_PROFILE",
    "ExperimentBindings",
    "ExperimentConfig",
    "ExperimentResult",
    "PreparedThroughputWorkload",
    "GROUPING_FIELDS",
    "PAGE_LENGTHS",
    "canonical_experiment_config_sha256",
    "canonical_experiment_input_sha256",
    "experiment_config_from_json",
    "experiment_config_to_json",
    "experiment_result_from_json",
    "join_sealed_learning_frontier_records",
    "prepare_throughput_workload",
    "run_learning_frontier_experiment",
    "run_sealed_learning_frontier_replay",
    "validate_experiment_records",
    "verify_experiment_result",
]
