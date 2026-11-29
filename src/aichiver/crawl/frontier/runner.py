"""The single URL queue and the caller's post-package processing transaction."""

from __future__ import annotations

from collections.abc import Callable
import time
from threading import RLock

from sqlalchemy import Select, func, literal, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from site_package_sdk import ProcessUrlRequest
from aichiver.crawl.processing import (
    FETCH_FACTS, has_processing_facts, process_result, processing_outcome, write_processing_facts,
)
from aichiver.crawl.frontier.state import (
    RECRAWL_ALL_POLICY,
    SWEEP_START_CURSOR,
    FrontierCoordinatorState,
    FrontierSelection,
    FrontierSweepPolicy,
    Lane,
)
from aichiver.db.models import ApexDomain, FullDomain, GetUrl, GetUrlState, SiteAiPackage, SweepState
from aichiver.db.models.base import DATABASE_PROJECT_SECOND, SignedInt64
from aichiver.db.enums import GetUrlErrorKind
from aichiver.infra.postgres_locks import CoordinatorLeadership
from aichiver.learning.scheduling.urgency import UrlUrgencyState
from aichiver.packages.contracts import CallDeferred, CallObservations
from aichiver.packages.routing import APEX_PROCESSABLE
from aichiver.db.models import CaptureRequest
from aichiver.packages.failures import bounded_call_error
from aichiver.packages.runtime import PackageRuntime
from aichiver.time import decode_project_second, encode_project_second
from aichiver.url_identity import reconstruct_persisted_url


class FrontierRunner:
    """Use one resident Runtime, then commit the caller's processing facts.

    Never-attempted URLs come from the new lane in frontier-rank order;
    attempted URLs come back through the recrawl round. Only the leader writes
    ``sweep_state``, so cursor flushes and rollovers are plain writes. A failed
    or uncertain settlement releases its selection: the URL's own
    ``last_processing_attempted_at`` decides whether a later scan processes it
    again, so execution is at least once.
    """

    def __init__(
        self,
        *,
        package_runtime: PackageRuntime,
        session_factory: Callable[[], Session],
        leadership: CoordinatorLeadership,
        batch_size: int = 100,
        flush_every: int = 1_024,
        flush_interval_seconds: float = 30.0,
        min_sweep_interval_seconds: float = 0.0,
        sweep_policy: FrontierSweepPolicy | None = None,
        new_lane_restart_seconds: float = 60.0,
        recrawl_share: float = 0.2,
    ) -> None:
        self.package_runtime = package_runtime
        self.session_factory = session_factory
        self.leadership = leadership
        self.batch_size = batch_size
        self.flush_every = flush_every
        self.flush_interval_seconds = flush_interval_seconds
        self.min_sweep_interval_seconds = min_sweep_interval_seconds
        self.sweep_policy = sweep_policy or RECRAWL_ALL_POLICY
        self.new_lane_restart_seconds = new_lane_restart_seconds
        self.recrawl_share = recrawl_share
        self._lock = RLock()
        self._state: FrontierCoordinatorState | None = None
        self._status_snapshot: dict[str, object] | None = None
        self._settled_since_flush = 0
        self._last_flush_monotonic = self._sweep_started_monotonic = time.monotonic()

    def status(self) -> dict[str, object] | None:
        """Lock-free latest round snapshot, or None before the first selection."""
        return self._status_snapshot

    def _publish_status(self) -> None:
        state = self._state
        if state is None:
            self._status_snapshot = None
            return
        self._status_snapshot = {
            "sweep_started_at": state.sweep_started_at,
            "fixed_tail": state.fixed_tail,
            "scan_cursor": state.scan_cursor,
            "safe_cursor": state.safe_cursor,
            "durable_cursor": state.durable_cursor,
            "threshold_round": state.threshold_round,
            "recovered_round": state.round_stats.recovered_round,
            "considered_count": state.round_stats.considered_count,
            "selected_count": state.round_stats.selected_count,
            "new_lane": {
                "queue_size": state.queue_size(Lane.NEW),
                "in_flight_count": state.in_flight_count(Lane.NEW),
                "exhausted": state.new_exhausted,
            },
            "recrawl_lane": {
                "queue_size": state.queue_size(Lane.RECRAWL),
                "in_flight_count": state.in_flight_count(Lane.RECRAWL),
            },
            "cooled_apex_count": len(state.cooled_apexes(time.monotonic())),
        }

    def prioritize(self, url_id: int) -> bool:
        """Put a committed, still eligible URL at the front of the new lane."""
        with self._lock, self.session_factory() as db:
            state = self._ensure_state(db)
            eligible = db.scalar(_eligible(select(GetUrl.id), state.sweep_started_at).where(GetUrl.id == url_id))
            db.rollback()
            ok = eligible is not None and state.prioritize(url_id, now_monotonic=time.monotonic())
            self._publish_status()
            return ok

    def run_next(self, db: Session, *, deadline_monotonic: float | None = None) -> dict[str, object] | None:
        selection = self.reserve_next(db)
        return None if selection is None else self.execute(db, selection, deadline_monotonic=deadline_monotonic)

    def _busy_packages(self) -> set[int]:
        busy_fn = getattr(self.package_runtime, "busy_packages", None)
        return busy_fn() if callable(busy_fn) else set()

    def reserve_next(self, db: Session) -> FrontierSelection | None:
        with self._lock:
            self._assert_leader()
            state = self._ensure_state(db)
            now = time.monotonic()
            if (state.new_started_monotonic is None
                    or now - state.new_started_monotonic >= self.new_lane_restart_seconds):
                state.restart_new_lane(now)
            busy_pkgs = self._busy_packages()
            busy_apx = state.busy_apexes(1)
            cooled_apx = state.cooled_apexes(now)
            skip_apx = busy_apx | cooled_apx
            if not state.queue_size(Lane.NEW) and not state.new_exhausted:
                self._scan_new(db, state, now)
            if (
                not state.new_exhausted
                and (busy_pkgs or skip_apx)
                and not state.has_dispatchable(
                    Lane.NEW, busy_packages=busy_pkgs, excluded_apexes=cooled_apx, max_in_flight_per_apex=1,
                )
            ):
                self._scan_new(
                    db, state, now,
                    exclude_packages=busy_pkgs, exclude_apexes=skip_apx, advance_cursor=False,
                )
            if (
                not state.queue_size(Lane.RECRAWL)
                and state.scan_cursor < state.fixed_tail
                and state.wants_recrawl(
                    busy_packages=busy_pkgs, excluded_apexes=cooled_apx, max_in_flight_per_apex=1,
                )
            ):
                self._scan_recrawl(db, state, now, excluded_apexes=cooled_apx)
            selection = state.dispatch_next(
                busy_packages=busy_pkgs, excluded_apexes=cooled_apx, max_in_flight_per_apex=1,
            )
            if state.recrawl_exhausted:
                self._flush_locked(db, force=True)
                if now - self._sweep_started_monotonic >= self.min_sweep_interval_seconds:
                    self._rollover(db, state)
            self._publish_status()
            return selection

    def execute(
        self, db: Session, selection: FrontierSelection, *, deadline_monotonic: float | None = None,
    ) -> dict[str, object]:
        row = db.execute(
            _eligible(select(
                GetUrl.is_https, GetUrl.path, FullDomain.subdomain, ApexDomain.id.label("apex_domain_id"),
                ApexDomain.apex_hostname, ApexDomain.site_ai_package_id,
                GetUrlState.response_kind, GetUrlState.discovered_kind,
                *FETCH_FACTS,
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
        retry_after: int | None = None
        try:
            result = self.package_runtime.call(
                row.site_ai_package_id, "router", "process_url", {"request": request},
                url=url, deadline_monotonic=deadline_monotonic, observations=observations,
            )
            if isinstance(result, CallDeferred):
                return self._release(db, selection, {
                    "url_id": selection.url_id, "status": "pending", "route_state": result.state,
                })
            payload = process_result(result)
            processing_status, processing_error_kind = processing_outcome(result, observations)
            retry_after = result.retry_after_seconds
        except BaseException as exc:
            if not isinstance(exc, Exception):
                with self._lock:
                    self._state.requeue(selection)
                raise
            processing_status, processing_error_kind = processing_outcome(exc, observations)
            payload = {
                "status": "settlement_failed" if processing_status is None else processing_status,
                "error": bounded_call_error(exc),
            }
            if processing_status == "cancelled":
                # No outcome: leave this round without processing facts.
                retry_after = 1
        try:
            job_id = (None if processing_status is None else
                      self._write_facts(db, selection, request, row, processing_status, observations, processing_error_kind))
        except Exception as exc:
            db.rollback()
            payload, retry_after = {"status": "settlement_failed", "error": bounded_call_error(exc)}, None
        else:
            if job_id is not None:
                payload["automatic_authoring_job_id"] = job_id
        site_outcome = _apex_site_outcome(processing_status, observations, processing_error_kind)
        is_404 = (
            processing_status not in {None, "cancelled"}
            and not observations.host_failure
            and observations.fetch_failure is None
            and observations.http_status == 404
        )
        low_rel: bool | None = None
        if row.site_ai_package_id == 0 and observations.settled_page_pct is not None and observations.settled_score is not None:
            low_rel = observations.settled_score < 5 and observations.settled_page_pct < 800
        return self._release(
            db, selection, {"url_id": selection.url_id, **payload},
            retry_after_seconds=retry_after,
            apex_outcome=(row.apex_domain_id, site_outcome, is_404, low_rel),
        )

    def flush(self, db: Session) -> None:
        with self._lock:
            self._flush_locked(db, force=True)

    def reset(self) -> None:
        """Forget the in-memory round after an operator reset deleted it."""
        with self._lock:
            self._state = None
            self._settled_since_flush = 0
            self._publish_status()

    def _write_facts(
        self, db: Session, selection: FrontierSelection, request: ProcessUrlRequest, row, status: str,
        observations: CallObservations, processing_error_kind: GetUrlErrorKind | None,
    ) -> int | None:
        if not has_processing_facts(status, observations):
            return None
        self._assert_leader()
        job_id = write_processing_facts(
            db, request, row, status=status, observations=observations,
            error_kind=processing_error_kind, not_before=selection.sweep_started_at,
        )
        db.commit()
        return job_id

    def _release(
        self, db: Session, selection: FrontierSelection, payload: dict[str, object], *,
        retry_after_seconds: int | None = None,
        apex_outcome: tuple[int, bool | None, bool, bool | None] | None = None,
    ) -> dict[str, object]:
        with self._lock:
            now = time.monotonic()
            if apex_outcome is not None:
                apex_id, site_failure, is_404, low_rel = apex_outcome
                if site_failure is not None:
                    self._state.record_apex_outcome(
                        apex_id, site_failure=site_failure, now_monotonic=now,
                    )
                elif is_404:
                    self._state.record_apex_404(apex_id, now_monotonic=now)
                if low_rel is not None:
                    self._state.record_apex_relevance(
                        apex_id, low_relevance=low_rel, now_monotonic=now,
                    )
            if retry_after_seconds is None:
                self._state.settle(selection)
            else:
                self._state.defer(
                    selection, retry_after_seconds=retry_after_seconds, now_monotonic=now,
                )
            self._settled_since_flush += 1
            self._flush_locked(db)
            self._publish_status()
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
                urgency_policy_state=row.urgency_policy_state, recrawl_share=self.recrawl_share,
                recovered_round=True,
            )
            db.rollback()
        else:
            # No round yet, or one written for another policy: start afresh.
            state = FrontierCoordinatorState(
                durable_cursor=SWEEP_START_CURSOR, recrawl_share=self.recrawl_share, **self._new_round(
                    db, None if row is None else encode_project_second(row.sweep_started_at),
                    policy.threshold_initial,
                ),
            )
        self._state = state
        self._last_flush_monotonic = self._sweep_started_monotonic = time.monotonic()
        return state

    def _scan_new(
        self,
        db: Session,
        state: FrontierCoordinatorState,
        now_monotonic: float,
        *,
        exclude_packages: set[int] = frozenset(),
        exclude_apexes: set[int] = frozenset(),
        advance_cursor: bool = True,
    ) -> None:
        rank, url_id = state.new_cursor
        query = (
            _eligible(
                select(
                    GetUrlState.frontier_rank, GetUrlState.url_id,
                    ApexDomain.site_ai_package_id, ApexDomain.id.label("apex_domain_id"),
                ),
                state.sweep_started_at,
            )
            # Repeat the partial index predicate so the planner can use it.
            .where(
                GetUrlState.last_processing_attempted_at.is_(None), GetUrlState.admitted,
                tuple_(GetUrlState.frontier_rank, GetUrlState.url_id) > tuple_(
                    literal(rank), literal(url_id, SignedInt64),
                ),
            )
        )
        if exclude_packages:
            query = query.where(ApexDomain.site_ai_package_id.notin_(sorted(exclude_packages)))
        if exclude_apexes:
            query = query.where(ApexDomain.id.notin_(sorted(exclude_apexes)))
        rows = db.execute(
            query.order_by(GetUrlState.frontier_rank, GetUrlState.url_id).limit(self.batch_size)
        ).all()
        db.rollback()
        state.observe_new_scan(
            [(row.frontier_rank, row.url_id, row.site_ai_package_id, row.apex_domain_id) for row in rows],
            exhausted=len(rows) < self.batch_size, now_monotonic=now_monotonic,
            advance_cursor=advance_cursor,
        )

    def _scan_recrawl(
        self,
        db: Session,
        state: FrontierCoordinatorState,
        now_monotonic: float,
        *,
        excluded_apexes: set[int] = frozenset(),
    ) -> None:
        rows = db.execute(
            _eligible(select(
                GetUrl.id, GetUrlState.score, GetUrlState.processing_completed_count,
                GetUrlState.processing_consecutive_failures,
                GetUrlState.last_processing_attempted_at, GetUrlState.last_fetch_attempted_at,
                ApexDomain.site_ai_package_id, ApexDomain.id.label("apex_domain_id"),
            ), state.sweep_started_at)
            # The round-start sentinel is outside INTEGER; bind as BIGINT.
            .where(
                GetUrlState.last_processing_attempted_at.is_not(None),
                GetUrl.id > literal(state.scan_cursor, SignedInt64), GetUrl.id <= state.fixed_tail,
            )
            .order_by(GetUrl.id)
            .limit(self.batch_size)
        ).all()
        db.rollback()
        selected: list[int] = []
        targets: dict[int, tuple[int, int]] = {}
        considered = 0
        for row in rows:
            if state.is_pending(row.id) or row.apex_domain_id in excluded_apexes:
                continue
            considered += 1
            if self.sweep_policy.fetch_urgency(UrlUrgencyState(
                score=row.score,
                processing_completed_count=row.processing_completed_count,
                last_processing_attempted_at=encode_project_second(row.last_processing_attempted_at),
                last_fetch_attempted_at=(
                    None if row.last_fetch_attempted_at is None
                    else encode_project_second(row.last_fetch_attempted_at)
                ),
                sweep_started_at=state.sweep_started_at,
                processing_consecutive_failures=row.processing_consecutive_failures,
            )) >= state.threshold_round:
                selected.append(row.id)
                targets[row.id] = (row.site_ai_package_id, row.apex_domain_id)
        state.observe_recrawl_scan(
            selected, scanned_through=rows[-1].id if len(rows) == self.batch_size else state.fixed_tail,
            considered_count=considered, now_monotonic=now_monotonic, targets=targets,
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

    def _assert_leader(self) -> None:
        self.leadership.assert_held()


_SITE_FAILURE_HTTP_STATUSES = frozenset({403, 410, 429, 502, 503, 504})
_SITE_FAILURE_ERROR_KINDS = frozenset({GetUrlErrorKind.NETWORK_ERROR, GetUrlErrorKind.TIMEOUT})


def _apex_site_outcome(
    processing_status: str | None,
    observations: CallObservations,
    processing_error_kind: GetUrlErrorKind | None,
) -> bool | None:
    """Return True on site-wide transport/WAF/rate-limit failure, False on healthy 2xx/3xx, None if neutral."""
    if processing_status in {None, "cancelled"} or observations.host_failure:
        return None
    if observations.fetch_failure is not None or processing_error_kind in _SITE_FAILURE_ERROR_KINDS:
        return True
    status = observations.http_status
    if status is None:
        return None
    if status in _SITE_FAILURE_HTTP_STATUSES:
        return True
    if 200 <= status < 400:
        return False
    return None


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
            GetUrlState.admitted.is_(True),
            APEX_PROCESSABLE,
            ~select(CaptureRequest.id).where(
                CaptureRequest.method == "GET", CaptureRequest.url_id == GetUrl.id,
                CaptureRequest.state.in_(("pending", "running")),
            ).exists(),
            or_(
                GetUrlState.last_processing_attempted_at.is_(None),
                GetUrlState.last_processing_attempted_at < decode_project_second(sweep_started_at),
            ),
        )
    )


__all__ = ["FrontierRunner"]
