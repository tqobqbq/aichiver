"""Read-only live learning aggregates beside committed checkpoint facts."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aichiver.crawl.learning.runtime import CoordinatorLearningRuntime
from aichiver.db.models import GetUrl, SweepState
from aichiver.learning.discovery.policy import LearningMode
from aichiver.learning.model.checkpoint import FamilyCheckpointStore
from aichiver.learning.model.families import MODEL_FAMILY_NAMES, ModelFamilyName
from aichiver.time import unix_seconds


class DurableLearningStatusService:
    """Keep current model counters distinct from their committed checkpoints."""

    def snapshot(
        self,
        db: Session,
        *,
        checkpoints: FamilyCheckpointStore,
        learning: CoordinatorLearningRuntime,
    ) -> dict[str, object]:
        return {
            "policy": _policy_status(learning),
            "runtime": learning.status_snapshot(),
            "checkpoints": {
                "families": [
                    _checkpoint_status(checkpoints, name)
                    for name in MODEL_FAMILY_NAMES
                ]
            },
            "sweep": _sweep_status(db),
        }


def _policy_status(learning: CoordinatorLearningRuntime) -> dict[str, object]:
    policy = learning.policy
    if policy is None:
        return {
            "available": False,
            "mode": LearningMode.DISABLED.value,
            "error_kind": learning.status_snapshot()["error_kind"],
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
    store: FamilyCheckpointStore,
    name: ModelFamilyName,
) -> dict[str, object]:
    try:
        summary = store.read_summary(name)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return {
            "family": name.value,
            "state": "invalid",
            "error_kind": type(exc).__name__,
        }
    if summary is None:
        return {"family": name.value, "state": "missing"}
    return {
        "family": name.value,
        "state": "committed",
        "lineage": summary.lineage,
        "feature_schema_contract": summary.feature_schema_contract,
        "feature_schema_version": summary.feature_schema_version,
        "calibration_contract": summary.calibration_contract,
        "bootstrap_phase": summary.bootstrap_phase,
        "sample_count": summary.sample_count,
        "member_update_counts": list(summary.member_update_counts),
        "independent_updates": summary.independent_updates,
        "soft_updates": summary.soft_updates,
        "class_count": summary.class_count,
        "feature_count": summary.feature_count,
        "feature_bytes": summary.feature_bytes,
        "max_features": summary.max_features,
        "max_feature_bytes": summary.max_feature_bytes,
        "bytes_kind": "encoded-parameter-accounting",
    }


def _sweep_status(db: Session) -> dict[str, object] | None:
    row = db.get(SweepState, 1)
    if row is None:
        return None
    cursor = int(row.cursor)
    fixed_tail = int(row.fixed_tail)
    return {
        "cursor": cursor,
        "fixed_tail": fixed_tail,
        "threshold_round": int(row.threshold_round),
        "urgency_policy_state": str(row.urgency_policy_state),
        "sweep_started_at": unix_seconds(row.sweep_started_at),
        "completion": _completion(db, cursor=cursor, fixed_tail=fixed_tail),
    }


def _completion(db: Session, *, cursor: int, fixed_tail: int) -> float:
    """Share of the round's ID span already scanned, anchored at the lowest URL ID.

    The cursor starts below every signed URL ID, so the span is measured from
    the smallest persisted ID rather than from zero.
    """

    if cursor >= fixed_tail:
        return 1.0
    lowest = db.scalar(select(func.min(GetUrl.id)))
    if lowest is None or cursor < lowest:
        return 0.0
    return round((cursor - lowest + 1) / (fixed_tail - lowest + 1), 6)


__all__ = [
    "DurableLearningStatusService",
]
