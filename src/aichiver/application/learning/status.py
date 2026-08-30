"""Read-only projection of durable learning checkpoints and sweep state."""

from __future__ import annotations

from typing import Protocol

from sqlalchemy.orm import Session

from aichiver.db.models import SweepState
from aichiver.learning.discovery.policy import (
    LearningMode,
    PolicyError,
    load_topic_learning_policy,
)
from aichiver.learning.model.checkpoint import (
    FamilyCheckpointManifest,
    FamilyCheckpointUnavailable,
)
from aichiver.learning.model.families import MODEL_FAMILY_NAMES, ModelFamilyName
from aichiver.time import unix_seconds


class DurableCheckpointReader(Protocol):
    def read_manifest(
        self,
        name: ModelFamilyName,
    ) -> FamilyCheckpointManifest | FamilyCheckpointUnavailable | None: ...


class DurableLearningStatusService:
    """Expose committed facts only; live coordinator counters never enter here."""

    def snapshot(
        self,
        db: Session,
        *,
        checkpoints: DurableCheckpointReader | None,
    ) -> dict[str, object]:
        policy = _policy_status()
        return {
            "profile": "aichiver-durable-learning-status-v1",
            "policy": policy,
            "checkpoints": {
                "families": [
                    _checkpoint_status(checkpoints, name)
                    for name in MODEL_FAMILY_NAMES
                ]
            },
            "sweep": _sweep_status(db.get(SweepState, 1)),
            "feedback": {
                "durable_counts_available": False,
                "exact_expansion_count": None,
                "lower_bound_telemetry_count": None,
                "weak_expansion_count": None,
                "reason": "feedback counters are not part of a committed checkpoint",
            },
        }


def _policy_status() -> dict[str, object]:
    try:
        policy = load_topic_learning_policy()
    except PolicyError as exc:
        return {
            "available": False,
            "mode": LearningMode.DISABLED.value,
            "error_kind": type(exc).__name__,
        }
    mode = policy.mode
    return {
        "available": True,
        "version": policy.version,
        "mode": mode.value,
        "predict": mode.predicts,
        "update": mode.updates,
        "admission": mode.changes_admission,
        "ordinary_gate": mode.gates_sweep,
        "expansion_in_value": mode.uses_expansion_value,
    }


def _checkpoint_status(
    reader: DurableCheckpointReader | None,
    name: ModelFamilyName,
) -> dict[str, object]:
    if reader is None:
        return {"family": name.value, "state": "unconfigured"}
    try:
        manifest = reader.read_manifest(name)
    except (
        OSError,
        UnicodeError,
        TypeError,
        ValueError,
        OverflowError,
        RecursionError,
    ) as exc:
        return {
            "family": name.value,
            "state": "invalid",
            "error_kind": type(exc).__name__,
        }
    if manifest is None:
        return {"family": name.value, "state": "missing"}
    if type(manifest) is FamilyCheckpointUnavailable:
        return {
            "family": name.value,
            "state": "unavailable",
            "reason": "checkpoint-invalidated",
        }
    if manifest.sample_count == 0:
        return {
            "family": name.value,
            "state": "unavailable",
            "reason": "empty-family",
        }
    return {
        "family": name.value,
        "state": "committed",
        "generation": manifest.generation,
        "lineage": manifest.lineage,
        "feature_schema_version": manifest.feature_schema_version,
        "calibration_contract": manifest.calibration_contract,
        "sample_count": manifest.sample_count,
        "member_update_counts": list(manifest.member_update_counts),
        "family_model_digest": manifest.family_model_digest,
    }


def _sweep_status(row: SweepState | None) -> dict[str, object] | None:
    if row is None:
        return None
    cursor = int(row.cursor)
    fixed_tail = int(row.fixed_tail)
    return {
        "cursor": cursor,
        "fixed_tail": fixed_tail,
        "threshold_round": int(row.threshold_round),
        "urgency_policy_version": str(row.urgency_policy_version),
        "sweep_started_at": unix_seconds(row.sweep_started_at),
        "completion": (
            1.0 if fixed_tail == 0 else round(cursor / fixed_tail, 6)
        ),
    }


__all__ = [
    "DurableCheckpointReader",
    "DurableLearningStatusService",
]
