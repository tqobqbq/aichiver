"""Shared result presentation and settlement for scheduled and explicit URL work."""
from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from site_package_sdk import ProcessUrlRequest, ProcessUrlResult
from aichiver.capture_identity import capture_finished_at, capture_id_wire
from aichiver.db.enums import GetUrlErrorKind
from aichiver.db.models import ApexDomain, GetUrlState, SweepState
from aichiver.db.models.base import DATABASE_PROJECT_SECOND
from aichiver.integer_limits import SIGNED_INT16_MAX
from aichiver.packages.contracts import CallObservations, call_failure
from aichiver.packages.failures import exception_error_kind
from aichiver.time import decode_project_second, encode_project_second, unix_seconds

FETCH_FACTS = (
    GetUrlState.last_fetch_attempted_at,
    GetUrlState.last_fetch_success_at,
    GetUrlState.last_http_status,
    GetUrlState.last_fetch_error_kind,
)


def process_result(result: ProcessUrlResult) -> dict:
    if not isinstance(result, ProcessUrlResult):
        raise TypeError("process_url must return ProcessUrlResult")
    payload = {"status": result.outcome}
    for name in ("reason_code", "retry_after_seconds", "error_kind"):
        if (value := getattr(result, name)) is not None:
            payload[name] = value
    captures = [{"capture_kind": ref.kind, "capture_id": capture_id_wire(ref.id),
                 "finished_at": unix_seconds(capture_finished_at(ref.id))} for ref in result.captures]
    if captures:
        payload["captures"] = captures
        payload.update(captures[0])
    return payload


def processing_outcome(
    result: ProcessUrlResult | Exception, observations: CallObservations,
) -> tuple[str | None, GetUrlErrorKind | None]:
    """Map confirmed results and call failures without changing lane transactions."""
    if isinstance(result, Exception):
        kind = call_failure(result, observations)
        if kind == "unsettled":
            return None, None
        if kind == "interrupted":
            return "cancelled", None
        return "failed", exception_error_kind(result)
    return result.outcome, GetUrlErrorKind(result.error_kind) if result.outcome == "failed" else None


def has_processing_facts(status: str, observations: CallObservations) -> bool:
    return status in {"completed", "skipped", "failed"} or observations.fetch_failure is not None


def write_processing_facts(
    db: Session, request: ProcessUrlRequest, baseline, *, status: str,
    observations: CallObservations, error_kind: GetUrlErrorKind | None,
    not_before: int | None = None,
) -> int | None:
    """Settle a confirmed call once in the caller's transaction; never commit here.

    Only GET has frontier state. Both request kinds can complete site work and
    contribute apex counts.
    """
    from aichiver.authoring.store import AuthoringJobRepository

    if not has_processing_facts(status, observations):
        return None
    processed = status in {"completed", "skipped", "failed"}
    fetch_failure = observations.fetch_failure
    state = None
    if processed:
        apex = db.get(ApexDomain, request.apex_domain_id, with_for_update=True)
        if request.method == "GET":
            # Explicit requests may overlap a scheduled call. Serialize their
            # confirmed completions instead of rejecting a newer processing fact.
            state = db.get(GetUrlState, request.url_id, with_for_update=True)
    if fetch_failure is not None:
        # Do not replace another call's fetch observation with our older failure.
        success = observations.committed_fetch_observation
        previous = tuple(baseline._mapping[column] for column in FETCH_FACTS) if success is None else (
            success.attempted_at, success.success_at, success.http_status, success.error_kind,
        )
        changed = db.execute(
            update(GetUrlState)
            .where(GetUrlState.url_id == request.url_id, *(
                column.is_not_distinct_from(value) for column, value in zip(FETCH_FACTS, previous)
            ))
            .values(last_fetch_attempted_at=fetch_failure.attempted_at, last_http_status=None,
                    last_fetch_error_kind=fetch_failure.error_kind)
            .execution_options(synchronize_session=False)
        ).rowcount
        if not changed:
            raise RuntimeError("fetch facts changed during the call")
    if not processed:
        return None
    if state is not None:
        if not_before is None:
            sweep_start = db.scalar(select(SweepState.sweep_started_at).where(SweepState.id == 1))
            not_before = 0 if sweep_start is None else encode_project_second(sweep_start)
        settled_at = decode_project_second(max(db.scalar(select(DATABASE_PROJECT_SECOND)), not_before))
        state.last_processing_attempted_at = settled_at
        if status == "failed":
            state.last_processing_error_kind = error_kind
            state.processing_consecutive_failures = min(state.processing_consecutive_failures + 1, SIGNED_INT16_MAX)
        else:
            state.last_processing_error_kind = None
            state.processing_consecutive_failures = 0
            if status == "completed":
                state.processing_completed_count += 1
    if status == "failed" and not observations.failure_count_owned and not observations.host_failure:
        apex.failure_count += 1
    elif status == "completed" and observations.http_status is not None and 200 <= observations.http_status < 300:
        apex.success_count += 1
    if state is not None:
        observations.settled_score = state.score
        observations.settled_page_pct = state.page_pct
    job = None
    topic_qualified = (
        apex.site_ai_package_id != 0
        or state is None
        or (state.response_kind is None and state.page_pct is None)
        or (state.page_pct is not None and state.score >= 10 and state.page_pct >= 950)
    )
    if (
        not observations.host_failure
        and topic_qualified
        and ((status == "completed" and observations.http_status is not None
              and 200 <= observations.http_status < 300)
             or (status == "failed" and apex.site_ai_package_id != 0))
    ):
        job = AuthoringJobRepository(db).maybe_create_automatic(apex)
    return None if job is None else job.job_id
