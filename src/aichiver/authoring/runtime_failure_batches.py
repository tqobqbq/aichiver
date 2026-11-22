"""Collect Package 0's unknown failures into hourly, revision-scoped diagnoses."""

from __future__ import annotations

from collections.abc import Callable
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import json
import re

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from aichiver.authoring.state import JobSnapshot, UNFINISHED_JOB_STATES
from aichiver.authoring.store import AuthoringJobRepository
from aichiver.db.models import AuthoringWorkflow, RuntimeFailureEvent, SiteAiPackage
from aichiver.packages.source.current import PACKAGE_ZERO_REVISION


RUNTIME_FAILURE_BATCH_INTERVAL = timedelta(hours=1)
# The prompt carries bounded samples; evidence_query reads every event.
_BATCH_GROUPS = 10
_GROUP_SAMPLES = 2
_TRACEBACK_CHARACTERS = 4000
_FRAME = re.compile(r'^  File "[^"]+", line \d+, in .+$', re.MULTILINE)


def _pending():
    return (
        RuntimeFailureEvent.diagnosis_job_id.is_(None),
        RuntimeFailureEvent.superseded_at.is_(None),
    )


def package_zero_failure_delay(session_factory: Callable[[], Session]) -> float | None:
    """Next batch deadline; committed failures and writer completion also wake the scheduler."""
    with session_factory() as db:
        if db.scalar(select(AuthoringWorkflow.id).where(
            AuthoringWorkflow.target_package_id == 0, AuthoringWorkflow.state.in_(UNFINISHED_JOB_STATES),
        ).limit(1)) is not None:
            return None
        oldest = db.scalar(select(func.min(RuntimeFailureEvent.occurred_at)).where(*_pending()))
    if oldest is None:
        return None
    return max(0.0, (oldest + RUNTIME_FAILURE_BATCH_INTERVAL - datetime.now(UTC)).total_seconds())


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
        if db.scalar(select(AuthoringWorkflow.id).where(
            AuthoringWorkflow.target_package_id == 0, AuthoringWorkflow.state.in_(UNFINISHED_JOB_STATES),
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
            context={},
        )
        if job is None:
            db.commit()
            return None
        # The package row lock serializes competing flushes. This UPDATE takes
        # one statement snapshot: later arrivals remain unassigned for a new batch.
        db.execute(update(RuntimeFailureEvent).where(
            *current, RuntimeFailureEvent.occurred_at <= now,
        ).values(diagnosis_job_id=job.job_id))
        row = db.get(AuthoringWorkflow, job.job_id)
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
    events = db.scalars(
        select(RuntimeFailureEvent).where(selected).order_by(
            RuntimeFailureEvent.occurred_at, RuntimeFailureEvent.id,
        ).execution_options(yield_per=128)
    )
    groups: dict[tuple[str, str | None], _FailureGroup] = {}
    event_count = 0
    first_event_at = last_event_at = None
    error_types: Counter[str] = Counter()
    for event in events:
        event_count += 1
        if first_event_at is None:
            first_event_at = event.occurred_at
        last_event_at = event.occurred_at
        error_types[event.context["type"]] += 1
        signature = _signature(event.context)
        group = groups.get(signature)
        if group is None:
            group = groups[signature] = _FailureGroup(event.occurred_at, event.occurred_at)
        group.count += 1
        group.last_event_at = event.occurred_at
        if len(group.samples) < _GROUP_SAMPLES:
            group.samples.append(_sample(event))
    if first_event_at is None:
        raise RuntimeError("runtime failure diagnosis batch has no events")
    ranked = sorted(groups.items(), key=lambda item: -item[1].count)
    return {
        "type": "RuntimeFailureBatch",
        "message": f"{event_count} unknown failures in Package 0 require one shared-code diagnosis.",
        "event_count": event_count,
        "first_event_at": first_event_at.isoformat(),
        "last_event_at": last_event_at.isoformat(),
        "error_types": dict(error_types),
        "evidence_table": RuntimeFailureEvent.__tablename__,
        "diagnosis_job_id": str(job_id),
        "evidence_query": "SELECT * FROM runtime_failure_events WHERE diagnosis_job_id = :diagnosis_job_id ORDER BY occurred_at, id",
        "groups": [
            {
                "type": error_type, "last_frame": frame, "count": group.count,
                "first_event_at": group.first_event_at.isoformat(),
                "last_event_at": group.last_event_at.isoformat(),
                "samples": group.samples,
            }
            for (error_type, frame), group in ranked[:_BATCH_GROUPS]
        ],
        "omitted_groups": max(0, len(ranked) - _BATCH_GROUPS),
    }


@dataclass(slots=True)
class _FailureGroup:
    first_event_at: datetime
    last_event_at: datetime
    count: int = 0
    samples: list[dict[str, object]] = field(default_factory=list)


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
