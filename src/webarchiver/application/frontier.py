"""Sweep-driven crawl runner.

Replaces the projection/claim frontier: selection is the SweepFrontier's
discovery-order scan, mutual exclusion is process-local (single crawl process
per database), and outcomes are buffered facts flushed with the watermark.
Selected items are plain values, so selection and execution may live on
different threads and sessions.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from threading import RLock
from typing import AbstractSet, Callable, Iterator

from sqlalchemy import case, update
from sqlalchemy.orm import Session

from webarchiver.application.failure_payloads import exception_error_kind
from webarchiver.application.platform_failures import (
    exception_graph_contains,
    is_non_durable_platform_failure,
)
from webarchiver.application.routed_execution import AdmittedPackageExecution
from webarchiver.application.sweep_frontier import (
    SweepFrontier,
    SweepItem,
    SweepPoll,
)
from webarchiver.candidate_discovery.fast_feedback import FAST_LANE, FastFeedbackTicket
from webarchiver.candidate_discovery.pending import PENDING_TRAINING_FEATURES
from webarchiver.capture.politeness import RateLimitDeferred
from webarchiver.db.enums import ApexDomainStatus
from webarchiver.db.models import ApexDomain, FullDomain, GetUrl, SweepCompletion
from webarchiver.integer_limits import SIGNED_INT16_MAX
from webarchiver.route_packages.execution_context import (
    ExecutionScope,
    bind_execution_scope,
)
from webarchiver.route_packages.routing import (
    RouteAdmission,
    RouteDecision,
    RouteReason,
    GlobalExecutionScope,
    RouteSelectionScope,
)
from webarchiver.site_ai.errors import SiteAiPlatformExecutionError
from webarchiver.site_ai.db_broker import PlatformResult
from webarchiver.storage.shared import persisted_url_identity

_FAST_LANE_MISSING_TTL_SECONDS = 30.0
_FRONTIER_RUNTIME_LOCK = RLock()


class _SweepSelectionChanged(RuntimeError):
    """The selected URL no longer matches its durable scheduling snapshot."""


@dataclass(frozen=True, slots=True)
class RoutedSweepPoll:
    """One gate-protected sweep observation and, for an item, its admission."""

    poll: SweepPoll | None
    admission: RouteAdmission[object] | None = None
    blocked: RouteDecision | None = None
    reason: RouteReason | None = None
    _route_scope: ExecutionScope | None = field(
        default=None,
        repr=False,
        compare=False,
    )
    _execution_scope: ExecutionScope | None = field(
        default=None,
        repr=False,
        compare=False,
    )

    def __post_init__(self) -> None:
        item = self.poll is not None and self.poll.kind == "item"
        if self.blocked is not None:
            if (
                self.blocked
                not in {
                    RouteDecision.MAINTENANCE,
                    RouteDecision.INDETERMINATE,
                }
                or self.poll is not None
                or self.admission is not None
            ):
                raise ValueError("invalid pre-selection route block")
            return
        if self.poll is None:
            raise ValueError("an unblocked routed poll requires a sweep event")
        if item != (self.admission is not None):
            raise ValueError("only an item poll has a route admission")
        if item and (self._route_scope is None or self._execution_scope is None):
            raise ValueError("an item poll must retain its route and execution scopes")

    @property
    def item(self) -> SweepItem | None:
        return self.poll.item if self.poll is not None else None

    @property
    def execution_scope(self) -> ExecutionScope:
        scope = self._execution_scope
        if scope is None:
            raise RuntimeError("routed sweep poll has no execution scope")
        return scope

    def assert_active(self) -> None:
        route_scope = self._route_scope
        if route_scope is None:
            raise RuntimeError("routed sweep poll no longer has an active route scope")
        route_scope.assert_active()
        admission = self.admission
        if admission is not None and admission.decision is RouteDecision.RUN:
            admission.assert_active()


def _discard_feedback_ticket(ticket: FastFeedbackTicket) -> None:
    if ticket.attempt_id is not None:
        PENDING_TRAINING_FEATURES.discard(
            ticket.url_id,
            attempt_id=ticket.attempt_id,
        )


class FrontierRunner:
    def __init__(
        self,
        *,
        package_execution: AdmittedPackageExecution,
        batch_size: int = 100,
        flush_every: int = 50,
        min_round_interval_seconds: float | None = None,
    ) -> None:
        if min_round_interval_seconds is None:
            from webarchiver.settings import get_settings

            min_round_interval_seconds = get_settings().sweep_min_round_interval_seconds
        if package_execution is None:
            raise TypeError("package_execution is required")
        self.package_execution = package_execution
        self.sweep = SweepFrontier(
            batch_size=batch_size,
            flush_every=flush_every,
            min_round_interval_seconds=min_round_interval_seconds,
        )
        # A producer publishes fast feedback inside its surrounding capture
        # transaction, so another Session can briefly see the id before its row.
        # Bound that retry state: rollback/commit failure must not leave a ghost
        # id permanently occupying the volatile lane.
        self._fast_lane_missing_since: dict[int, float] = {}

    def runtime_frontier_queue_status(self) -> dict[str, object]:
        return self.sweep.status()

    def execution_scope(self) -> GlobalExecutionScope:
        return self.package_execution.execution_scope()

    def clear_runtime_frontier_queue(self) -> None:
        with _FRONTIER_RUNTIME_LOCK:
            self.sweep.clear()
            self._fast_lane_missing_since.clear()
            FAST_LANE.clear(clear_callback=PENDING_TRAINING_FEATURES.clear)

    def flush(
        self,
        db: Session,
        *,
        global_scope: GlobalExecutionScope | None = None,
    ) -> int:
        """Flush cursor state only while a fresh global shared lease is held."""

        with self.package_execution.admissions.selection_scope(
            global_scope=global_scope
        ) as scope:
            if not scope.can_select:
                return 0
            return self.sweep.flush(db, before_commit=scope.assert_active)

    def run_next(
        self,
        db: Session,
        *,
        discover: bool | None = None,
        exclude_url_ids: AbstractSet[int] | None = None,
        global_scope: GlobalExecutionScope | None = None,
    ) -> dict[str, object] | None:
        with self.route_next(
            db,
            exclude_url_ids=exclude_url_ids,
            global_scope=global_scope,
        ) as routed:
            if routed.item is None:
                return None
            try:
                return self.run_routed(db, routed, discover=discover)
            except BaseException as failure:
                self._recover_interrupted_selection(
                    db,
                    routed.item,
                    failure=failure,
                )
                raise

    @contextmanager
    def route_next(
        self,
        db: Session,
        *,
        exclude_url_ids: AbstractSet[int] | None = None,
        global_scope: GlobalExecutionScope | None = None,
    ) -> Iterator[RoutedSweepPoll]:
        """Hold global/package shared gates from before selection through use."""

        with self.package_execution.admissions.selection_scope(
            global_scope=global_scope
        ) as scope:
            if not scope.can_select:
                yield RoutedSweepPoll(
                    poll=None,
                    blocked=scope.decision,
                    reason=scope.reason,
                )
                return
            yield self._route_in_scope(
                db,
                scope,
                execution_scope=global_scope or scope,
                exclude_url_ids=exclude_url_ids,
            )

    @contextmanager
    def route_next_session(
        self,
        session_factory: Callable[[], Session],
        *,
        exclude_url_ids: AbstractSet[int] | None = None,
    ) -> Iterator[RoutedSweepPoll]:
        """Acquire the global gate before creating the selection Session."""

        with self.package_execution.admissions.selection_scope() as scope:
            if not scope.can_select:
                yield RoutedSweepPoll(
                    poll=None,
                    blocked=scope.decision,
                    reason=scope.reason,
                )
                return
            with bind_execution_scope(scope):
                db = session_factory()
                try:
                    routed = self._route_in_scope(
                        db,
                        scope,
                        execution_scope=scope,
                        exclude_url_ids=exclude_url_ids,
                    )
                except BaseException as failure:
                    try:
                        db.close()
                    except BaseException as close_failure:
                        raise BaseExceptionGroup(
                            "frontier selection and Session cleanup both failed",
                            [failure, close_failure],
                        ) from None
                    raise
                try:
                    db.close()
                except BaseException as failure:
                    if routed.item is not None:
                        self._abandon_selection(routed.item)
                    raise SiteAiPlatformExecutionError(
                        "frontier selection Session did not close cleanly"
                    ) from failure
            yield routed

    def _route_in_scope(
        self,
        db: Session,
        scope: RouteSelectionScope[object],
        *,
        execution_scope: ExecutionScope,
        exclude_url_ids: AbstractSet[int] | None,
    ) -> RoutedSweepPoll:
        with _FRONTIER_RUNTIME_LOCK:
            poll = self._poll_next(
                db,
                exclude_url_ids=exclude_url_ids,
                before_commit=scope.assert_active,
            )
        admission = None
        if poll.kind == "item" and poll.item is not None:
            try:
                admission = scope.admit(poll.item.apex_id)
                db.rollback()
            except BaseException as failure:
                self._recover_interrupted_selection(
                    db,
                    poll.item,
                    failure=failure,
                )
                raise
        else:
            db.rollback()
        return RoutedSweepPoll(
            poll=poll,
            admission=admission,
            _route_scope=scope,
            _execution_scope=execution_scope,
        )

    def _poll_next(
        self,
        db: Session,
        *,
        exclude_url_ids: AbstractSet[int] | None = None,
        before_commit: Callable[[], None],
    ) -> SweepPoll:
        """Poll fast lane first, then return the sweep's explicit event.

        A fast-feedback notification for an id already attempted in the
        caller's current admission cycle is discarded: after a rate-limit
        deferral that item is already present at the ordinary FIFO tail and
        must not jump ahead of the cycle boundary again.
        """

        while True:
            ticket = FAST_LANE.pop_ticket()
            if ticket is None:
                return self.sweep.poll_next(
                    db,
                    exclude_url_ids=exclude_url_ids,
                    before_commit=before_commit,
                )
            fast_id = ticket.url_id
            if exclude_url_ids is not None and fast_id in exclude_url_ids:
                _discard_feedback_ticket(ticket)
                continue
            item, retry_missing = self._fast_lane_item(db, fast_id)
            if item is not None:
                self._fast_lane_missing_since.pop(fast_id, None)
                item = replace(
                    item,
                    feedback_attempt_id=ticket.attempt_id,
                )
                registered = self.sweep.register_fast_lane(
                    db,
                    item,
                    before_commit=before_commit,
                )
                if registered is not None:
                    return registered
                _discard_feedback_ticket(ticket)
            elif retry_missing:
                # Discovery publishes the fast id inside the surrounding
                # capture transaction. Another selection session may observe
                # the notification just before that GetUrl commit. Put only a
                # genuinely missing row back; suppressed/deleted/paused rows
                # are definitive rejections and must not spin forever.
                now_mono = time.monotonic()
                missing_since = self._fast_lane_missing_since.setdefault(
                    fast_id,
                    now_mono,
                )
                if now_mono - missing_since < _FAST_LANE_MISSING_TTL_SECONDS:
                    if not FAST_LANE.requeue(ticket):
                        self._fast_lane_missing_since.pop(fast_id, None)
                        _discard_feedback_ticket(ticket)
                else:
                    self._fast_lane_missing_since.pop(fast_id, None)
                    _discard_feedback_ticket(ticket)
                return self.sweep.poll_next(
                    db,
                    exclude_url_ids=exclude_url_ids,
                    before_commit=before_commit,
                )
            else:
                self._fast_lane_missing_since.pop(fast_id, None)
                _discard_feedback_ticket(ticket)

    def run_routed(
        self,
        db: Session,
        routed: RoutedSweepPoll,
        *,
        discover: bool | None = None,
    ) -> dict[str, object]:
        """Settle one selection while its route scope remains held."""

        selected = routed.item
        admission = routed.admission
        if selected is None or admission is None:
            raise ValueError("routed execution requires an admitted sweep item")
        if routed.poll is None:
            raise ValueError("routed execution requires a sweep round")
        run_now = datetime.now(UTC)
        if admission.decision is RouteDecision.CANCELLED:
            try:
                db.rollback()
                self._record_cancellation(
                    db,
                    selected,
                    run_now=run_now,
                    before_commit=routed.assert_active,
                )
                return self._payload(
                    selected,
                    status="cancelled",
                    package_id=admission.package_id,
                    reason=admission.reason.value,
                )
            except BaseException as failure:
                self._recover_interrupted_selection(
                    db,
                    selected,
                    failure=failure,
                )
                raise
        if admission.decision is RouteDecision.INDETERMINATE:
            try:
                return self._defer_selected_non_durable(
                    db,
                    selected,
                    status="routing_indeterminate",
                    error_kind="routing_indeterminate",
                    reason=admission.reason.value,
                )
            except BaseException as failure:
                self._recover_interrupted_selection(
                    db,
                    selected,
                    failure=failure,
                )
                raise
        if admission.decision is not RouteDecision.RUN:
            raise SiteAiPlatformExecutionError(
                f"unsupported route decision: {admission.decision.value}"
            )

        try:
            changed = self._selection_change(db, selected)
            if changed is not None:
                db.rollback()
                self._record_cancellation(
                    db,
                    selected,
                    run_now=run_now,
                    before_commit=routed.assert_active,
                )
                return self._payload(
                    selected,
                    status="cancelled",
                    package_id=admission.package_id,
                    reason=changed,
                )
            request: dict[str, object] = {
                "kind": "frontier",
                "entrypoint": "fetch",
                "url": selected.url,
                "url_id": selected.url_id,
                "apex_domain_id": selected.apex_id,
                "apex_hostname": selected.apex_hostname,
            }
            if discover is not None:
                request["discover"] = bool(discover)
            db.rollback()

            def settle_success(transaction: object, _value: object) -> None:
                finished_at = datetime.now(UTC)
                _broker_settle_success(
                    transaction,
                    selected,
                    finished_at=finished_at,
                )

            result = self.package_execution.execute_admitted(
                admission,
                request,
                before_commit=settle_success,
            )
        except RateLimitDeferred as exc:
            # The platform transport reserve is authoritative. Treat a
            # rejection as a non-durable scheduling deferral and
            # atomically move the item to the ordinary FIFO tail. Remote GET
            # side effects may nevertheless already exist after an earlier
            # escalation tier.
            db.rollback()
            self.sweep.defer_selected_to_back(selected)
            return self._payload(
                selected,
                status="rate_limited",
                error_kind="rate_limited",
                reason=_bounded_failure_reason(exc),
                retry_after_seconds=exc.decision.retry_after_seconds,
                rate_limit_cost=exc.decision.cost,
                sent_count=exc.sent_count,
            )
        except Exception as exc:
            if exception_graph_contains(exc, _SweepSelectionChanged):
                db.rollback()
                self._record_cancellation(
                    db,
                    selected,
                    run_now=run_now,
                    before_commit=routed.assert_active,
                )
                return self._payload(
                    selected,
                    status="cancelled",
                    package_id=admission.package_id,
                    reason="sweep_selection_changed",
                )
            if is_non_durable_platform_failure(exc):
                return self._defer_selected_non_durable(
                    db,
                    selected,
                    status="platform_persistence_failed",
                    error_kind="platform_persistence_failed",
                    reason=_bounded_failure_reason(exc),
                )
            db.rollback()
            error_kind = exception_error_kind(exc)
            payload = self._payload(
                selected,
                status="failed",
                error_kind=error_kind,
                reason=_bounded_failure_reason(exc),
            )
            self._record_failure(
                db,
                selected,
                run_now=run_now,
                error_kind=error_kind,
                before_commit=routed.assert_active,
            )
            return payload
        except BaseException as failure:
            self._recover_interrupted_selection(
                db,
                selected,
                failure=failure,
            )
            raise

        payload = self._payload(
            selected,
            status="completed",
            package_id=admission.package_id,
        )
        # ``None`` is a meaningful, successful router return and must not be
        # removed by the optional-field filtering in ``_payload``.  JSON and
        # bytes remain in memory for the immediate caller only.
        payload["result"] = result.value
        self._record_success(
            db,
            selected,
            before_commit=routed.assert_active,
        )
        return payload

    # -- internals ----------------------------------------------------------

    @staticmethod
    def _fast_lane_item(db: Session, url_id: int) -> tuple[SweepItem | None, bool]:
        """Re-validate a fast-lane id against the same gates as the sweep refill.

        The row is force-refreshed: with ``expire_on_commit=False`` the
        long-lived selection session may hold a stale identity-map copy, and
        an operator suppression must win over the fast lane. The boolean result
        is true only when the row is not visible yet and should be retried after
        the producer transaction has had a chance to commit.
        """

        row = (
            db.query(GetUrl)
            .filter(GetUrl.id == url_id)
            .populate_existing()
            .one_or_none()
        )
        if row is None:
            return None, True
        if row.is_deleted or row.suppression_reason is not None:
            return None, False
        full_domain = (
            db.query(FullDomain)
            .filter(FullDomain.id == row.full_domain_id)
            .populate_existing()
            .one_or_none()
        )
        if full_domain is None or full_domain.is_deleted:
            return None, False
        apex = (
            db.query(ApexDomain)
            .filter(ApexDomain.id == full_domain.apex_domain_id)
            .populate_existing()
            .one_or_none()
        )
        if (
            apex is None
            or apex.is_deleted
            or apex.status
            in (
                ApexDomainStatus.PAUSED,
                ApexDomainStatus.BANNED,
            )
        ):
            return None, False
        return (
            SweepItem(
                url_id=row.id,
                url=row.original_url,
                apex_id=apex.id,
                apex_hostname=str(apex.apex_hostname),
                topic_score=row.topic_score,
                last_attempted_at=_as_utc(row.last_attempted_at),
            ),
            False,
        )

    def _record_success(
        self,
        db: Session,
        selected: SweepItem,
        *,
        before_commit: Callable[[], None],
    ) -> None:
        if selected.feedback_attempt_id is not None:
            PENDING_TRAINING_FEATURES.discard(
                selected.url_id,
                attempt_id=selected.feedback_attempt_id,
            )
        self.sweep.record_completion(
            db,
            selected.url_id,
            before_commit=before_commit,
        )

    def _record_cancellation(
        self,
        db: Session,
        selected: SweepItem,
        *,
        run_now: datetime,
        before_commit: Callable[[], None],
    ) -> None:
        _persist_platform_completion(
            db,
            selected,
            kind="cancelled",
            finished_at=run_now,
            before_commit=before_commit,
        )
        if selected.feedback_attempt_id is not None:
            PENDING_TRAINING_FEATURES.discard(
                selected.url_id,
                attempt_id=selected.feedback_attempt_id,
            )
        self.sweep.record_completion(
            db,
            selected.url_id,
            before_commit=before_commit,
        )

    @staticmethod
    def _selection_change(db: Session, selected: SweepItem) -> str | None:
        row = (
            db.query(
                GetUrl.original_url,
                GetUrl.last_attempted_at,
                GetUrl.is_deleted,
                GetUrl.suppression_reason,
                FullDomain.is_deleted,
                ApexDomain.is_deleted,
                ApexDomain.status,
            )
            .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .filter(
                GetUrl.id == selected.url_id,
                ApexDomain.id == selected.apex_id,
            )
            .populate_existing()
            .one_or_none()
        )
        if row is None:
            return "selection_missing"
        if (
            bool(row[2])
            or row[3] is not None
            or bool(row[4])
            or bool(row[5])
            or row[6]
            in {
                ApexDomainStatus.PAUSED,
                ApexDomainStatus.BANNED,
            }
        ):
            return "selection_ineligible"
        if persisted_url_identity(selected.url) != persisted_url_identity(str(row[0])):
            return "selection_identity_changed"
        if _as_utc(row[1]) != _as_utc(selected.last_attempted_at):
            return "selection_schedule_changed"
        return None

    def _record_failure(
        self,
        db: Session,
        selected: SweepItem,
        *,
        run_now: datetime,
        error_kind: str,
        before_commit: Callable[[], None],
    ) -> None:
        _persist_platform_completion(
            db,
            selected,
            kind="failed",
            finished_at=run_now,
            error_kind=error_kind,
            before_commit=before_commit,
        )
        if selected.feedback_attempt_id is not None:
            PENDING_TRAINING_FEATURES.discard(
                selected.url_id,
                attempt_id=selected.feedback_attempt_id,
            )
        self.sweep.record_completion(
            db,
            selected.url_id,
            before_commit=before_commit,
        )

    def _recover_interrupted_selection(
        self,
        db: Session,
        selected: SweepItem,
        *,
        failure: BaseException,
    ) -> None:
        recovery_failures: list[BaseException] = []
        try:
            db.rollback()
        except BaseException as rollback_failure:
            recovery_failures.append(rollback_failure)
        try:
            self._abandon_selection(selected)
        except BaseException as requeue_failure:
            recovery_failures.append(requeue_failure)
        if recovery_failures:
            raise BaseExceptionGroup(
                "frontier execution and selection recovery both failed",
                [failure, *recovery_failures],
            ) from None

    def _abandon_selection(self, selected: SweepItem) -> None:
        if selected.feedback_attempt_id is not None:
            PENDING_TRAINING_FEATURES.discard(
                selected.url_id,
                attempt_id=selected.feedback_attempt_id,
            )
        self.sweep.defer_selected_to_back(selected)

    def _defer_selected_non_durable(
        self,
        db: Session,
        selected: SweepItem,
        *,
        status: str,
        error_kind: str,
        reason: str,
        retry_after_seconds: float | None = None,
    ) -> dict[str, object]:
        """Release and requeue a result that cannot safely settle the URL."""

        db.rollback()
        if selected.feedback_attempt_id is not None:
            PENDING_TRAINING_FEATURES.discard(
                selected.url_id,
                attempt_id=selected.feedback_attempt_id,
            )
        self.sweep.defer_selected_to_back(selected)
        return self._payload(
            selected,
            status=status,
            error_kind=error_kind,
            reason=reason,
            retry_after_seconds=retry_after_seconds,
        )

    @staticmethod
    def _payload(selected: SweepItem, **fields: object) -> dict[str, object]:
        payload: dict[str, object] = {
            "url": selected.url,
            "url_id": selected.url_id,
            "topic_score": selected.topic_score,
        }
        payload.update(
            {key: value for key, value in fields.items() if value is not None}
        )
        return payload


def _bounded_failure_reason(exc: BaseException, *, limit: int = 1000) -> str:
    message = str(exc) or type(exc).__name__
    return message[:limit]


def _persist_platform_completion(
    db: Session,
    selected: SweepItem,
    *,
    kind: str,
    finished_at: datetime,
    error_kind: str | None = None,
    before_commit: Callable[[], None],
) -> None:
    """Atomically persist a platform-settled outcome and its marker."""

    existing = db.get(SweepCompletion, selected.url_id)
    if existing is not None:
        db.rollback()
        return

    if kind == "failed":
        statement = (
            update(GetUrl)
            .where(
                GetUrl.id == selected.url_id,
                GetUrl.is_deleted.is_(False),
                GetUrl.suppression_reason.is_(None),
                _expected_attempt_predicate(selected.last_attempted_at),
            )
            .values(
                last_attempted_at=finished_at,
                last_error_kind=error_kind,
                consecutive_failures=case(
                    (
                        GetUrl.consecutive_failures < SIGNED_INT16_MAX,
                        GetUrl.consecutive_failures + 1,
                    ),
                    else_=SIGNED_INT16_MAX,
                ),
            )
        )
        if db.execute(statement).rowcount != 1:
            db.rollback()
            raise _SweepSelectionChanged(
                "sweep selection changed before failure settlement"
            )
    elif kind != "cancelled":
        db.rollback()
        raise ValueError(f"unsupported platform completion kind: {kind!r}")

    db.add(SweepCompletion(url_id=selected.url_id))
    _commit_platform_completion(db, before_commit=before_commit)


def _broker_settle_success(
    transaction: object,
    selected: SweepItem,
    *,
    finished_at: datetime,
) -> None:
    """Persist URL success and its marker in the authored broker transaction."""

    execute = getattr(transaction, "control_execute", None)
    if not callable(execute):
        raise SiteAiPlatformExecutionError(
            "router transaction has no platform settlement lane"
        )
    update_result = execute(
        """
        UPDATE ONLY public.get_urls
        SET last_attempted_at = %(finished_at)s,
            last_success_at = %(finished_at)s,
            last_error_kind = NULL,
            consecutive_failures = 0
        WHERE id = %(url_id)s
          AND is_deleted = false
          AND suppression_reason IS NULL
          AND last_attempted_at IS NOT DISTINCT FROM %(expected_last_attempted_at)s
        """,
        {
            "finished_at": finished_at,
            "url_id": selected.url_id,
            "expected_last_attempted_at": selected.last_attempted_at,
        },
    )
    if type(update_result) is not PlatformResult:
        raise SiteAiPlatformExecutionError(
            "router transaction returned an invalid settlement result"
        )
    if update_result.rowcount != 1:
        raise _SweepSelectionChanged("sweep selection changed during package execution")

    marker_result = execute(
        """
        INSERT INTO public.sweep_completions (url_id)
        VALUES (%(url_id)s)
        ON CONFLICT (url_id) DO NOTHING
        """,
        {"url_id": selected.url_id},
    )
    if type(marker_result) is not PlatformResult:
        raise SiteAiPlatformExecutionError(
            "router transaction returned an invalid settlement result"
        )
    if marker_result.rowcount != 1:
        raise _SweepSelectionChanged("sweep selection already has a completion marker")


def _expected_attempt_predicate(expected: datetime | None):
    if expected is None:
        return GetUrl.last_attempted_at.is_(None)
    return GetUrl.last_attempted_at == expected


def _commit_platform_completion(
    db: Session,
    *,
    before_commit: Callable[[], None],
) -> None:
    try:
        before_commit()
        db.commit()
    except BaseException as failure:
        try:
            db.rollback()
        except BaseException as rollback_failure:
            raise BaseExceptionGroup(
                "sweep completion commit and rollback both failed",
                [failure, rollback_failure],
            ) from None
        raise SiteAiPlatformExecutionError(
            "sweep completion commit outcome is unavailable"
        ) from failure


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


__all__ = ["FrontierRunner", "RoutedSweepPoll"]
