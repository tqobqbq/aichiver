"""Read-only startup policy, the committed page-model checkpoint, and sweep facts."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from aichiver.crawl.frontier.operator import frontier_sweep
from aichiver.crawl.learning.runtime import CoordinatorLearningRuntime
from aichiver.db.models import GetUrl


def learning_status_snapshot(db: Session, *, learning: CoordinatorLearningRuntime) -> dict[str, object]:
    """Read durable facts without consulting the live model counters."""
    policy, failure, checkpoint = learning.policy, learning.failure, learning.checkpoint_path
    state = "committed" if checkpoint.exists() else "missing"
    if state == "missing" and learning.pretrained_path is not None and learning.pretrained_path.exists():
        checkpoint = learning.pretrained_path
        state = "pretrained"
    return {
        "policy": {
            "available": policy is not None,
            "version": None if policy is None else policy.version,
            "learning_enabled": learning.enabled,
            "error": None if failure is None else str(failure)[:500],
        },
        "checkpoint": {
            "state": state,
            "bytes": checkpoint.stat().st_size if state != "missing" else None,
        },
        "sweep": _sweep_status(db),
    }


def _sweep_status(db: Session) -> dict[str, object] | None:
    sweep = frontier_sweep(db)
    if sweep is None:
        return None
    return {
        **sweep,
        "completion": _completion(db, cursor=sweep["persisted_cursor"], fixed_tail=sweep["fixed_tail"]),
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
    "learning_status_snapshot",
]
