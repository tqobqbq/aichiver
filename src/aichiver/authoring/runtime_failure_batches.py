"""Collect Package 0's unknown failures into hourly, revision-scoped diagnoses."""

from __future__ import annotations

from collections.abc import Callable
from collections import Counter
from datetime import UTC, datetime, timedelta
import json
import re

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from aichiver.authoring.state import JobSnapshot, UNFINISHED_JOB_STATES
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.models import LlmJob, RuntimeFailureEvent, SiteAiPackage
from aichiver.packages.source.current import PACKAGE_ZERO_REVISION


RUNTIME_FAILURE_BATCH_INTERVAL = timedelta(hours=1)
# The prompt carries a bounded digest; evidence_query reads every event.
_BATCH_GROUPS = 10
_GROUP_SAMPLES = 2
_TRACEBACK_CHARACTERS = 4000
_FRAME = re.compile(r'^  File "[^"]+", line \d+, in .+$', re.MULTILINE)


def _pending():
    return (
        RuntimeFailureEvent.package_id == 0,
        RuntimeFailureEvent.diagnosis_job_id.is_(None),
        RuntimeFailureEvent.superseded_at.is_(None),
    )


def enqueue_due_package_zero_failures(
    session_factory: Callable[[], Session], *, now: datetime | None = None,
) -> JobSnapshot | None:
    """Atomically bind a due batch; leave new events pending while a job exists."""
    now = now or datetime.now(UTC)
    with session_factory() as db:
        oldest = db.scalar(select(func.min(RuntimeFailureEvent.occurred_at)).where(*_pending()))
        if oldest is None or now - oldest < RUNTIME_FAILURE_BATCH_INTERVAL:
            return None
        package = db.scalar(select(SiteAiPackage).where(SiteAiPackage.id == 0).with_for_update())
        if package is None:
            return None
        if db.scalar(select(LlmJob.id).where(
            LlmJob.target_package_id == 0, LlmJob.state.in_(UNFINISHED_JOB_STATES),
        ).limit(1)) is not None:
            return None
        revision = package.current_commit_oid or PACKAGE_ZERO_REVISION
        db.execute(update(RuntimeFailureEvent).where(
            *_pending(), RuntimeFailureEvent.revision != revision,
        ).values(superseded_at=now))
        current = (*_pending(), RuntimeFailureEvent.revision == revision)
        oldest = db.scalar(select(func.min(RuntimeFailureEvent.occurred_at)).where(*current))
        if oldest is None or now - oldest < RUNTIME_FAILURE_BATCH_INTERVAL:
            db.commit()
            return None
        job = AuthoringJobRepository(db).runtime_failure(
            0, revision, apex_domain_id=None,
            context={"type": "RuntimeFailureBatch", "message": "Hourly Package 0 diagnosis"},
        )
        if job is None:
            db.commit()
            return None
        # The package row lock serializes competing flushes. This UPDATE takes
        # one statement snapshot: later arrivals remain unassigned for a new batch.
        db.execute(update(RuntimeFailureEvent).where(
            *current, RuntimeFailureEvent.occurred_at <= now,
        ).values(diagnosis_job_id=job.job_id))
        row = db.get(LlmJob, job.job_id)
        context = json.loads(row.runtime_error)
        context.update(_batch_evidence(db, job.job_id))
        row.runtime_error = json.dumps(context, ensure_ascii=False, allow_nan=False)
        db.flush()
        result = AuthoringJobRepository(db).get_job(job.job_id)
        db.commit()
        return result


def _batch_evidence(db: Session, job_id: int) -> dict[str, object]:
    """Group the batch by failure signature, keeping a few bounded samples of each."""
    selected = RuntimeFailureEvent.diagnosis_job_id == job_id
    events = db.scalars(select(RuntimeFailureEvent).where(selected).order_by(
        RuntimeFailureEvent.occurred_at, RuntimeFailureEvent.id,
    )).all()
    groups: dict[tuple[str, str | None], list[RuntimeFailureEvent]] = {}
    for event in events:
        groups.setdefault(_signature(event.context), []).append(event)
    ranked = sorted(groups.items(), key=lambda item: -len(item[1]))
    return {
        "type": "RuntimeFailureBatch",
        "message": f"{len(events)} unknown failures in Package 0 require one shared-code diagnosis.",
        "event_count": len(events),
        "first_event_at": events[0].occurred_at.isoformat(),
        "last_event_at": events[-1].occurred_at.isoformat(),
        "error_types": dict(Counter(event.context["type"] for event in events)),
        "evidence_table": RuntimeFailureEvent.__tablename__,
        "diagnosis_job_id": str(job_id),
        "evidence_query": "SELECT * FROM runtime_failure_events WHERE diagnosis_job_id = :diagnosis_job_id ORDER BY occurred_at, id",
        "groups": [
            {
                "type": error_type, "last_frame": frame, "count": len(members),
                "first_event_at": members[0].occurred_at.isoformat(),
                "last_event_at": members[-1].occurred_at.isoformat(),
                "samples": [_sample(event) for event in members[:_GROUP_SAMPLES]],
            }
            for (error_type, frame), members in ranked[:_BATCH_GROUPS]
        ],
        "omitted_groups": max(0, len(ranked) - _BATCH_GROUPS),
    }


def _signature(context: dict[str, object]) -> tuple[str, str | None]:
    """The error type and its innermost frame: one fix usually removes the whole group."""
    frames = _FRAME.findall(str(context.get("traceback") or ""))
    return str(context["type"]), frames[-1] if frames else None


def _sample(event: RuntimeFailureEvent) -> dict[str, object]:
    context = dict(event.context)
    context["traceback"] = str(context.get("traceback") or "")[-_TRACEBACK_CHARACTERS:]
    return {"event_id": str(event.id), "occurred_at": event.occurred_at.isoformat(),
            "apex_domain_id": event.apex_domain_id, **context}


__all__ = ["RUNTIME_FAILURE_BATCH_INTERVAL", "enqueue_due_package_zero_failures"]
