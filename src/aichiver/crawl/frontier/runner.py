"""The single URL queue and the caller's post-package processing transaction."""

from __future__ import annotations

from collections.abc import Callable
import time
from threading import RLock

from sqlalchemy import Select, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from site_package_sdk import ProcessUrlRequest, ProcessUrlResult
from aichiver.crawl.frontier.state import (
    PURE_ID_FRONTIER_POLICY,
    SWEEP_START_CURSOR,
    FrontierCoordinatorState,
    FrontierSelection,
    FrontierSweepPolicy,
)
from aichiver.db.models import ApexDomain, FullDomain, GetUrl, GetUrlState, SiteAiPackage, SweepState
from aichiver.db.models.base import DATABASE_PROJECT_SECOND, SignedInt64
from aichiver.infra.postgres_locks import CoordinatorLeadership
from aichiver.integer_limits import SIGNED_INT16_MAX
from aichiver.learning.scheduling.urgency import UrlUrgencyState
from aichiver.packages.contracts import (
    CallObservations,
    PackageCallCancelled,
    PackageCallTimedOut,
    PackageDraining,
    PackageUnavailable,
)
from aichiver.packages.context.packages import APEX_ROUTABLE
from aichiver.packages.failures import exception_error_kind
from aichiver.packages.runtime import PackageRuntime
from aichiver.time import decode_project_second, encode_project_second
from aichiver.url_identity import reconstruct_persisted_url

# The call reached no outcome: leave this round without processing facts.
_INTERRUPTED = (PackageCallCancelled, PackageCallTimedOut, PackageDraining, PackageUnavailable)
_PROCESSED = frozenset({"completed", "skipped", "failed"})
_FETCH_FACTS = (
    GetUrlState.last_fetch_attempted_at,
    GetUrlState.last_fetch_success_at,
    GetUrlState.last_http_status,
    GetUrlState.last_fetch_error_kind,
)


class FrontierRunner:
    """Use one resident Runtime, then commit the caller's processing facts.

    Only the leader writes ``sweep_state``, so cursor flushes and rollovers are
    plain writes. A failed or uncertain settlement releases its selection: the
    URL's own ``last_processing_attempted_at`` decides whether a later scan
    processes it again, so execution is at least once.
    """

    def __init__(
        self,
        *,
        package_runtime: PackageRuntime,
        session_factory: Callable[[], Session],
        leadership: CoordinatorLeadership | None = None,
        batch_size: int = 100,
        flush_every: int = 1_024,
        flush_interval_seconds: float = 30.0,
        min_sweep_interval_seconds: float = 0.0,
        sweep_policy: FrontierSweepPolicy | None = None,
        fast_feedback: object | None = None,
    ) -> None:
        self.package_runtime = package_runtime
        self.session_factory = session_factory
        self.leadership = leadership
        self.batch_size = batch_size
        self.flush_every = flush_every
        self.flush_interval_seconds = flush_interval_seconds
        self.min_sweep_interval_seconds = min_sweep_interval_seconds
        self.sweep_policy = sweep_policy or PURE_ID_FRONTIER_POLICY
        self.fast_feedback = fast_feedback
        self._lock = RLock()
        self._state: FrontierCoordinatorState | None = None
        self._settled_since_flush = 0
        self._last_flush_monotonic = self._sweep_started_monotonic = time.monotonic()
        if fast_feedback is not None:
            fast_feedback.bind_fast_ingress(self.enqueue_fast)

    def status(self) -> dict[str, object] | None:
        """The process-local round, or None before the first selection."""
        with self._lock:
            state = self._state
            if state is None:
                return None
            return {
                "sweep_started_at": state.sweep_started_at,
                "fixed_tail": state.fixed_tail,
                "scan_cursor": state.scan_cursor,
                "safe_cursor": state.safe_cursor,
                "durable_cursor": state.durable_cursor,
                "threshold_round": state.threshold_round,
                "recovered_round": state.round_stats.recovered_round,
                "considered_count": state.round_stats.considered_count,
                "selected_count": state.round_stats.selected_count,
                "queue_size": state.queue_size,
                "in_flight_count": state.in_flight_count,
            }

    def enqueue_fast(self, url_id: int) -> bool:
        """Put a committed, still eligible URL at the front of the queue."""
        with self._lock, self.session_factory() as db:
            state = self._ensure_state(db)
            eligible = db.scalar(_eligible(select(GetUrl.id), state.sweep_started_at).where(GetUrl.id == url_id))
            return eligible is not None and state.enqueue_fast(url_id, now_monotonic=time.monotonic())

    def run_next(self, db: Session, *, deadline_monotonic: float | None = None) -> dict[str, object] | None:
        selection = self.reserve_next(db)
        return None if selection is None else self.execute(db, selection, deadline_monotonic=deadline_monotonic)

    def reserve_next(self, db: Session) -> FrontierSelection | None:
        with self._lock:
            self._assert_leader()
            state = self._ensure_state(db)
            now = time.monotonic()
            selection = state.dispatch_next()
            if selection is None:
                self._scan(db, state, now)
                selection = state.dispatch_next()
            if selection is None and state.exhausted:
                self._flush_locked(db, force=True)
                if now - self._sweep_started_monotonic >= self.min_sweep_interval_seconds:
                    self._rollover(db, state)
            return selection

    def execute(
        self, db: Session, selection: FrontierSelection, *, deadline_monotonic: float | None = None,
    ) -> dict[str, object]:
        row = db.execute(
            _eligible(select(
                GetUrl.is_https, GetUrl.path, FullDomain.subdomain, ApexDomain.id.label("apex_domain_id"),
                ApexDomain.apex_hostname, ApexDomain.site_ai_package_id,
                GetUrlState.last_processing_attempted_at, *_FETCH_FACTS,
            ), selection.sweep_started_at).where(GetUrl.id == selection.url_id)
        ).one_or_none()
        db.rollback()
        if row is None:
            return self._release(db, selection, {"url_id": selection.url_id, "status": "excluded"})
        url = reconstruct_persisted_url(
            apex_hostname=row.apex_hostname, subdomain=row.subdomain, is_https=row.is_https, path=row.path,
        )
        request = ProcessUrlRequest(
            url=url, url_id=selection.url_id, apex_domain_id=row.apex_domain_id, apex_hostname=row.apex_hostname,
        )
        observations = CallObservations()
        failure: Exception | None = None
        retry_after: int | None = None
        try:
            timeout = None if deadline_monotonic is None else deadline_monotonic - time.monotonic()
            if timeout is not None and timeout <= 0:
                raise PackageCallTimedOut("frontier action deadline expired")
            result = self.package_runtime.call(
                row.site_ai_package_id, "router", "process_url", {"request": request},
                url=url, timeout=timeout, observations=observations,
            )
            if not isinstance(result, ProcessUrlResult):
                raise TypeError("process_url must return ProcessUrlResult")
        except BaseException as exc:
            self._discard_fast(selection.url_id)
            if not isinstance(exc, Exception):
                with self._lock:
                    self._state.requeue(selection)
                raise
            if isinstance(exc, _INTERRUPTED):
                payload: dict[str, object] = {"status": "cancelled", "error": _bounded_failure(exc)}
                retry_after = 1
            else:
                failure = exc
                payload = {"status": "failed", "error": _bounded_failure(exc)}
        else:
            payload = {"status": result.outcome}
            if result.reason_code is not None:
                payload["reason_code"] = result.reason_code
            if result.outcome == "deferred":
                retry_after = payload["retry_after_seconds"] = result.retry_after_seconds
        try:
            job_id = self._write_facts(db, selection, row, str(payload["status"]), observations, failure)
        except Exception as exc:
            db.rollback()
            payload, retry_after = {"status": "settlement_failed", "error": _bounded_failure(exc)}, None
        else:
            if job_id is not None:
                payload["automatic_authoring_job_id"] = job_id
        return self._release(db, selection, {"url_id": selection.url_id, **payload}, retry_after_seconds=retry_after)

    def flush(self, db: Session) -> None:
        with self._lock:
            self._flush_locked(db, force=True)

    def reset(self) -> None:
        """Forget the in-memory round after an operator reset deleted it."""
        with self._lock:
            self._state = None
            self._settled_since_flush = 0
            self._clear_fast_round()

    def _write_facts(
        self, db: Session, selection: FrontierSelection, row, status: str,
        observations: CallObservations, failure: Exception | None,
    ) -> int | None:
        """The package has already committed; write only the coordinator's facts."""
        from aichiver.authoring.store import AuthoringJobRepository

        processed = status in _PROCESSED
        fetch_failure = observations.fetch_failure
        if not processed and fetch_failure is None:
            return None
        self._assert_leader()
        if processed:
            apex = db.get(ApexDomain, row.apex_domain_id, with_for_update=True)
            state = db.get(GetUrlState, selection.url_id, with_for_update=True)
            if state.last_processing_attempted_at != row.last_processing_attempted_at:
                raise RuntimeError("processing facts changed during the call")
        if fetch_failure is not None:
            # Advance the baseline only over this call's own committed fetch success.
            success = observations.committed_fetch_success
            baseline = tuple(row._mapping[column] for column in _FETCH_FACTS) if success is None else (
                success.attempted_at, success.attempted_at, success.http_status, None,
            )
            changed = db.execute(
                update(GetUrlState)
                .where(GetUrlState.url_id == selection.url_id, *(
                    column.is_not_distinct_from(value) for column, value in zip(_FETCH_FACTS, baseline)
                ))
                .values(
                    last_fetch_attempted_at=fetch_failure.attempted_at, last_http_status=None,
                    last_fetch_error_kind=fetch_failure.error_kind,
                )
                .execution_options(synchronize_session=False)
            ).rowcount
            if not changed:
                raise RuntimeError("fetch facts changed during the call")
        job = None
        if processed:
            settled_at = decode_project_second(max(db.scalar(select(DATABASE_PROJECT_SECOND)), selection.sweep_started_at))
            state.last_processing_attempted_at = settled_at
            if status == "failed":
                state.last_processing_error_kind = exception_error_kind(failure)
                state.processing_consecutive_failures = min(
                    state.processing_consecutive_failures + 1, SIGNED_INT16_MAX,
                )
                apex.failure_count += 1
            else:
                state.last_processing_error_kind = None
                state.processing_consecutive_failures = 0
                if status == "completed":
                    state.last_processing_success_at = settled_at
                    state.processing_completed_count += 1
                    apex.success_count += 1
            if status != "skipped":
                job = AuthoringJobRepository(db).maybe_create_automatic(apex)
        db.commit()
        return None if job is None else job.job_id

    def _release(
        self, db: Session, selection: FrontierSelection, payload: dict[str, object], *,
        retry_after_seconds: int | None = None,
    ) -> dict[str, object]:
        with self._lock:
            if retry_after_seconds is None:
                self._state.settle(selection)
            else:
                self._state.defer(
                    selection, retry_after_seconds=retry_after_seconds, now_monotonic=time.monotonic(),
                )
            self._settled_since_flush += 1
            self._flush_locked(db)
        return payload

    def _ensure_state(self, db: Session) -> FrontierCoordinatorState:
        if self._state is not None:
            return self._state
        row = db.get(SweepState, 1)
        policy = self.sweep_policy
        if row is not None and row.urgency_policy_state == policy.urgency_policy_state:
            state = FrontierCoordinatorState(
                durable_cursor=row.cursor, sweep_started_at=encode_project_second(row.sweep_started_at),
                fixed_tail=row.fixed_tail, threshold_round=row.threshold_round,
                urgency_policy_state=row.urgency_policy_state, recovered_round=True,
            )
            db.rollback()
        else:
            # No round yet, or one written for another policy: start afresh.
            state = FrontierCoordinatorState(durable_cursor=SWEEP_START_CURSOR, **self._new_round(
                db, None if row is None else encode_project_second(row.sweep_started_at),
                policy.threshold_initial,
            ))
        self._state = state
        self._last_flush_monotonic = self._sweep_started_monotonic = time.monotonic()
        return state

    def _scan(self, db: Session, state: FrontierCoordinatorState, now_monotonic: float) -> None:
        if state.scan_cursor >= state.fixed_tail:
            return
        rows = db.execute(
            _eligible(select(
                GetUrl.id, GetUrlState.score, GetUrlState.uncertainty, GetUrlState.processing_completed_count,
                GetUrlState.last_processing_attempted_at, GetUrlState.last_fetch_attempted_at,
            ), state.sweep_started_at)
            # The round-start sentinel is outside INTEGER; bind as BIGINT.
            .where(GetUrl.id > literal(state.scan_cursor, SignedInt64), GetUrl.id <= state.fixed_tail)
            .order_by(GetUrl.id)
            .limit(self.batch_size)
        ).all()
        db.rollback()
        selected: list[int] = []
        considered = 0
        for row in rows:
            if state.is_pending(row.id):
                continue
            considered += 1
            if row.last_processing_attempted_at is None or self.sweep_policy.fetch_urgency(UrlUrgencyState(
                score=row.score, uncertainty=row.uncertainty,
                processing_completed_count=row.processing_completed_count,
                last_processing_attempted_at=encode_project_second(row.last_processing_attempted_at),
                last_fetch_attempted_at=(
                    None if row.last_fetch_attempted_at is None
                    else encode_project_second(row.last_fetch_attempted_at)
                ),
                sweep_started_at=state.sweep_started_at,
            )) >= state.threshold_round:
                selected.append(row.id)
        state.observe_scan(
            selected, scanned_through=rows[-1].id if len(rows) == self.batch_size else state.fixed_tail,
            considered_count=considered, now_monotonic=now_monotonic,
        )

    def _flush_locked(self, db: Session, *, force: bool = False) -> None:
        state = self._state
        now = time.monotonic()
        if state is None or state.safe_cursor <= state.durable_cursor or not force and (
            self._settled_since_flush < self.flush_every
            and now - self._last_flush_monotonic < self.flush_interval_seconds
        ):
            return
        self._assert_leader()
        db.rollback()
        db.execute(update(SweepState).where(SweepState.id == 1).values(cursor=state.safe_cursor))
        db.commit()
        state.durable_cursor = state.safe_cursor
        self._settled_since_flush = 0
        self._last_flush_monotonic = now

    def _rollover(self, db: Session, state: FrontierCoordinatorState) -> None:
        # An uncertain COMMIT needs no readback: retrying overwrites a landed
        # round that nothing has been dispatched from yet.
        state.start_next_sweep(**self._new_round(
            db, state.sweep_started_at, self.sweep_policy.next_threshold(state.round_stats),
        ))
        self._last_flush_monotonic = self._sweep_started_monotonic = time.monotonic()

    def _new_round(self, db: Session, previous_started_at: int | None, threshold_round: int) -> dict[str, object]:
        """Commit a round over every URL that exists now and return its facts."""
        db.rollback()
        self._assert_leader()
        self._clear_fast_round()
        now = db.scalar(select(DATABASE_PROJECT_SECOND))
        maximum = db.scalar(select(func.max(GetUrl.id)))
        facts = {
            # Strictly later than the previous round, even if the clock did not advance.
            "sweep_started_at": now if previous_started_at is None else max(now, previous_started_at + 1),
            "fixed_tail": SWEEP_START_CURSOR if maximum is None else maximum,
            "threshold_round": threshold_round,
            "urgency_policy_state": self.sweep_policy.urgency_policy_state,
        }
        values = {
            **facts, "cursor": SWEEP_START_CURSOR,
            "sweep_started_at": decode_project_second(facts["sweep_started_at"]),
        }
        db.execute(
            insert(SweepState).values(id=1, **values)
            .on_conflict_do_update(index_elements=[SweepState.id], set_=values)
        )
        db.commit()
        return facts

    def _discard_fast(self, url_id: int) -> None:
        if self.fast_feedback is not None:
            self.fast_feedback.discard_fast(url_id)

    def _clear_fast_round(self) -> None:
        if self.fast_feedback is not None:
            self.fast_feedback.clear_fast()

    def _assert_leader(self) -> None:
        if self.leadership is not None:
            self.leadership.assert_held()


def _eligible(query: Select, sweep_started_at: int) -> Select:
    """Join the routing chain and keep URLs this round may still process."""
    return (
        query.select_from(GetUrl)
        .join(GetUrlState, GetUrlState.url_id == GetUrl.id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .join(SiteAiPackage, SiteAiPackage.id == ApexDomain.site_ai_package_id)
        .where(
            GetUrlState.suppression_reason.is_(None),
            APEX_ROUTABLE,
            or_(
                GetUrlState.last_processing_attempted_at.is_(None),
                GetUrlState.last_processing_attempted_at < decode_project_second(sweep_started_at),
            ),
        )
    )


def _bounded_failure(failure: BaseException) -> str:
    return f"{type(failure).__name__}: {failure}"[:500]


__all__ = ["FrontierRunner"]
