"""Sweep-driven crawl runner.

Replaces the projection/claim frontier: selection is the SweepFrontier's
discovery-order scan, mutual exclusion is process-local (single crawl process
per database), and outcomes are buffered facts flushed with the watermark.
Selected items are plain values, so selection and execution may live on
different threads and sessions.
"""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import UTC, datetime
from threading import RLock
from typing import AbstractSet

from sqlalchemy.orm import Session

from webarchiver.ai.online_model import update_expected_reward
from webarchiver.application import frontier_capture_result_evidence
from webarchiver.application.failure_payloads import exception_error_kind
from webarchiver.application.frontier_feedback import shaped_training_reward
from webarchiver.application.platform_failures import (
    exception_graph_contains,
    is_non_durable_platform_failure,
)
from webarchiver.application.script_execution import ScriptExecutionService
from webarchiver.application.script_execution_types import (
    ScriptExecutionResult,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
from webarchiver.application.sweep_frontier import (
    SweepFrontier,
    SweepItem,
    SweepOutcome,
    SweepPoll,
)
from webarchiver.candidate_discovery.fast_feedback import FAST_LANE, FastFeedbackTicket
from webarchiver.candidate_discovery.pending import PENDING_TRAINING_FEATURES
from webarchiver.capture.base import is_html_content_type
from webarchiver.capture.politeness import RateLimitDeferred
from webarchiver.db.enums import CaptureStatus
from webarchiver.db.models import ApexDomain, FullDomain, GetCapture, GetUrl
from webarchiver.replay.urlkey_index import (
    ReplayCaptureIdentityMismatchError,
    ReplayUrlkeyIndexPersistenceError,
)
from webarchiver.scheduler.domain_identity import extract_apex_domain
from webarchiver.script_runtime.binding import CaptureSettlementReceipt
from webarchiver.script_runtime.contracts import CaptureDeferred


_FAST_LANE_MISSING_TTL_SECONDS = 30.0
_FRONTIER_RUNTIME_LOCK = RLock()


def _discard_feedback_ticket(ticket: FastFeedbackTicket) -> None:
    if ticket.attempt_id is not None:
        PENDING_TRAINING_FEATURES.discard(
            ticket.url_id,
            attempt_id=ticket.attempt_id,
        )


def _authoritative_capture_error(
    db: Session,
    *,
    capture_id: int,
    expected_url_id: int,
) -> str | None:
    """Classify a verified GET Capture from database-owned outcome fields."""

    capture = (
        db.query(GetCapture)
        .filter(
            GetCapture.id == capture_id,
            GetCapture.is_deleted.is_(False),
        )
        .one_or_none()
    )
    if capture is None or int(capture.url_id) != int(expected_url_id):
        return "capture_identity_mismatch"
    if capture.status in {CaptureStatus.CHALLENGED, CaptureStatus.BLOCKED}:
        return "challenge_blocked"
    status = getattr(capture.status, "value", capture.status)
    if capture.status != CaptureStatus.COMPLETED:
        return f"capture_{str(status or 'unknown').casefold()}"
    http_status = capture.http_status
    if (
        not isinstance(http_status, int)
        or isinstance(http_status, bool)
        or not 200 <= http_status < 300
    ):
        return f"http_{http_status if isinstance(http_status, int) else 0}"
    artifact_id = capture.artifact_id
    if (
        not isinstance(artifact_id, int)
        or isinstance(artifact_id, bool)
        or artifact_id <= 0
    ):
        return "capture_artifact_missing"
    return None


class FrontierRunner:
    def __init__(
        self,
        *,
        script_execution: ScriptExecutionService | None = None,
        batch_size: int = 100,
        flush_every: int = 50,
        min_round_interval_seconds: float | None = None,
    ) -> None:
        if min_round_interval_seconds is None:
            from webarchiver.settings import get_settings

            min_round_interval_seconds = get_settings().sweep_min_round_interval_seconds
        self.script_execution = script_execution or ScriptExecutionService()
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

    def clear_runtime_frontier_queue(self) -> None:
        with _FRONTIER_RUNTIME_LOCK:
            self.sweep.clear()
            self._fast_lane_missing_since.clear()
            FAST_LANE.clear(clear_callback=PENDING_TRAINING_FEATURES.clear)

    def flush(self, db: Session) -> int:
        return self.sweep.flush(db)

    def run_next(
        self,
        db: Session,
        *,
        discover: bool | None = None,
        exclude_url_ids: AbstractSet[int] | None = None,
    ) -> dict[str, object] | None:
        if exclude_url_ids is None:
            selected = self.select_next(db)
            if selected is None:
                return None
        else:
            poll = self.poll_next(db, exclude_url_ids=exclude_url_ids)
            if poll.kind != "item" or poll.item is None:
                return None
            selected = poll.item
        try:
            if discover is None:
                return self.run_selected(db, selected)
            return self.run_selected(db, selected, discover=bool(discover))
        except BaseException as failure:
            # run_selected records every URL outcome itself; reaching here
            # means recording was pre-empted (e.g. the rollback raised).
            # Requeue the selection non-durably so the barrier cannot jam and
            # the persisted watermark cannot advance past an unverified
            # terminal result.
            self._recover_interrupted_selection(
                db,
                selected,
                attempted_at=datetime.now(UTC),
                failure=failure,
            )
            raise

    def select_next(self, db: Session) -> SweepItem | None:
        """Compatibility wrapper returning only item poll events."""

        poll = self.poll_next(db)
        return poll.item if poll.kind == "item" else None

    def poll_next(
        self,
        db: Session,
        *,
        exclude_url_ids: AbstractSet[int] | None = None,
    ) -> SweepPoll:
        with _FRONTIER_RUNTIME_LOCK:
            return self._poll_next(db, exclude_url_ids=exclude_url_ids)

    def _poll_next(
        self,
        db: Session,
        *,
        exclude_url_ids: AbstractSet[int] | None = None,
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
                return self.sweep.poll_next(db, exclude_url_ids=exclude_url_ids)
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
                registered = self.sweep.register_fast_lane(db, item)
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
                return self.sweep.poll_next(db, exclude_url_ids=exclude_url_ids)
            else:
                self._fast_lane_missing_since.pop(fast_id, None)
                _discard_feedback_ticket(ticket)

    def run_selected(
        self,
        db: Session,
        selected: SweepItem,
        *,
        discover: bool | None = None,
    ) -> dict[str, object]:
        """Execute one already-selected item and record its outcome."""

        run_now = datetime.now(UTC)
        try:
            execution_kwargs: dict[str, object] = {}
            if discover is not None:
                execution_kwargs["discover"] = bool(discover)
            result = self.script_execution.execute_url(
                db,
                url=selected.url,
                url_id=selected.url_id,
                **execution_kwargs,
            )
        except RateLimitDeferred as exc:
            # The routed script's reserve hook is authoritative: it may replace
            # the default policy, disable limiting, or implement its own URL
            # logic. Treat a rejection as a non-durable scheduling deferral and
            # atomically move the item to the ordinary FIFO tail. Remote GET
            # side effects may nevertheless already exist after an earlier
            # escalation tier.
            db.rollback()
            self.sweep.defer_selected_to_back(
                db,
                selected,
                SweepOutcome(url_id=selected.url_id, attempted_at=run_now, durable=False),
            )
            return self._payload(
                selected,
                status="rate_limited",
                error_kind="rate_limited",
                reason=_bounded_failure_reason(exc),
                retry_after_seconds=exc.decision.retry_after_seconds,
                rate_limit_cost=exc.decision.cost,
                sent_count=exc.sent_count,
            )
        except CaptureDeferred as exc:
            return self._defer_selected_non_durable(
                db,
                selected,
                run_now,
                status="capture_deferred",
                error_kind="capture_deferred",
                reason=exc.reason,
                retry_after_seconds=_retry_after_seconds(
                    exc.not_before,
                    now=run_now,
                ),
            )
        except ReplayCaptureIdentityMismatchError as exc:
            return self._defer_capture_identity_mismatch(
                db,
                selected,
                run_now,
                reason=_bounded_failure_reason(exc),
            )
        except Exception as exc:
            if is_non_durable_platform_failure(exc):
                replay_failure = exception_graph_contains(
                    exc,
                    ReplayUrlkeyIndexPersistenceError,
                )
                error_kind = (
                    "replay_persistence_failed"
                    if replay_failure
                    else "platform_persistence_failed"
                )
                return self._defer_selected_non_durable(
                    db,
                    selected,
                    run_now,
                    status=error_kind,
                    error_kind=error_kind,
                    reason=_bounded_failure_reason(exc),
                )
            if isinstance(exc, TrialExecutionError):
                db.rollback()
                payload = self._payload(
                    selected,
                    status="trial_failed",
                    error_kind=exc.error_kind,
                    reason=exc.reason,
                    package_id=exc.package_id,
                    trial_run_id=exc.trial_run_id,
                )
                self._record_failure(
                    db,
                    selected,
                    run_now,
                    error_kind=str(exc.error_kind),
                )
                return payload
            db.rollback()
            error_kind = exception_error_kind(exc)
            payload = self._payload(
                selected,
                status="failed",
                error_kind=error_kind,
                reason=_bounded_failure_reason(exc),
            )
            self._record_failure(db, selected, run_now, error_kind=error_kind)
            return payload
        except BaseException as failure:
            self._recover_interrupted_selection(
                db,
                selected,
                attempted_at=run_now,
                failure=failure,
            )
            raise

        if isinstance(result, TrialBlockedResult):
            # Quota/pending is not a URL outcome. Keep the URL in this round's
            # FIFO so neither an ordinary flush nor shutdown can move the
            # durable completion watermark past an unexecuted public capture.
            if selected.feedback_attempt_id is not None:
                PENDING_TRAINING_FEATURES.discard(
                    selected.url_id,
                    attempt_id=selected.feedback_attempt_id,
                )
            self.sweep.defer_selected_to_back(
                db,
                selected,
                SweepOutcome(url_id=selected.url_id, attempted_at=run_now, durable=False),
            )
            return self._payload(
                selected,
                status="blocked_trial_quota",
                error_kind="quota_exhausted",
                reason=result.reason,
                package_id=result.package_id,
                trial_run_id=result.trial_run_id,
            )

        if isinstance(result, TrialCapturedResult):
            # Trial governance succeeded, but its Capture+Replay rows live in
            # an isolated schema and are not a durable outcome for this public
            # URL. Keep the public selection pending in FIFO order.
            if selected.feedback_attempt_id is not None:
                PENDING_TRAINING_FEATURES.discard(
                    selected.url_id,
                    attempt_id=selected.feedback_attempt_id,
                )
            self.sweep.defer_selected_to_back(
                db,
                selected,
                SweepOutcome(
                    url_id=selected.url_id,
                    attempted_at=run_now,
                    durable=False,
                ),
            )
            return self._payload(
                selected,
                status=result.status,
                package_id=result.package_id,
                trial_run_id=result.trial_run_id,
            )

        if not isinstance(result, ScriptExecutionResult):
            raise RuntimeError("frontier run_next received an unsupported execution result type")

        capture_id = result.capture_id
        capture_kind = str(result.capture_kind or "").strip().lower()
        # The sweep owns GET URL rows.  A numerically equal PostUrl id is not
        # the same parent identity, and a capture-less result cannot advance a
        # successful GET watermark.
        if (
            not isinstance(capture_id, int)
            or isinstance(capture_id, bool)
            or capture_id <= 0
            or capture_kind != "get"
        ):
            return self._defer_capture_identity_mismatch(
                db,
                selected,
                run_now,
                reason="frontier execution did not return a GET capture for the selected URL",
            )
        capture_receipt = result.settlement_receipt
        if (
            not isinstance(capture_receipt, CaptureSettlementReceipt)
            or capture_receipt.capture.key != ("get", capture_id)
        ):
            return self._defer_selected_non_durable(
                db,
                selected,
                run_now,
                status="platform_persistence_failed",
                error_kind="platform_persistence_failed",
                reason="frontier execution did not return the matching GET settlement receipt",
            )

        result_dict = result.result if isinstance(result.result, dict) else {}
        evidence = frontier_capture_result_evidence.capture_result_evidence(
            result_dict,
            trusted_saved_record_count=result.saved_record_count,
        )
        payload = self._payload(
            selected,
            status="captured",
            script_path=result.script_path,
            script_id=result.script_id,
            capture_id=result.capture_id,
            capture_kind=result.capture_kind,
        )
        payload.update(evidence)

        authoritative_error = _authoritative_capture_error(
            db,
            capture_id=capture_id,
            expected_url_id=selected.url_id,
        )
        if authoritative_error == "capture_identity_mismatch":
            return self._defer_capture_identity_mismatch(
                db,
                selected,
                run_now,
                reason="frontier capture does not belong to the selected URL",
            )
        if authoritative_error is not None:
            payload["status"] = (
                "blocked" if authoritative_error == "challenge_blocked" else "failed"
            )
            payload["error_kind"] = authoritative_error
            payload["reason"] = authoritative_error
            self._record_failure(
                db,
                selected,
                run_now,
                error_kind=authoritative_error,
                capture_id=capture_id,
                capture_receipt=capture_receipt,
                write_url_state=False,
            )
            return payload

        if _escalation_outcome(evidence) in {"challenge", "blocked"}:
            payload["status"] = "blocked"
            payload["error_kind"] = "challenge_blocked"
            payload["reason"] = "anti_bot_challenge"
            self._record_failure(
                db,
                selected,
                run_now,
                error_kind="challenge_blocked",
                capture_id=capture_id,
                capture_receipt=capture_receipt,
                write_url_state=False,
            )
            return payload

        self._record_success(
            db,
            selected,
            run_now,
            result_dict=payload,
            capture_id=capture_id,
            capture_receipt=capture_receipt,
            write_url_state=False,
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

        row = db.query(GetUrl).filter(GetUrl.id == url_id).populate_existing().one_or_none()
        if row is None:
            return None, True
        if row.is_deleted or row.suppression_reason is not None:
            return None, False
        full_domain = db.get(FullDomain, row.full_domain_id)
        if full_domain is None:
            return None, False
        apex = (
            db.query(ApexDomain)
            .filter(ApexDomain.id == full_domain.apex_domain_id)
            .populate_existing()
            .one_or_none()
        )
        if apex is None or apex.status in ("paused", "banned"):
            return None, False
        return (
            SweepItem(
                url_id=row.id,
                url=row.original_url,
                apex_id=apex.id,
                topic_score=row.topic_score,
                apex_key=extract_apex_domain(row.original_url) or "",
            ),
            False,
        )

    def _record_success(
        self,
        db: Session,
        selected: SweepItem,
        run_now: datetime,
        *,
        result_dict: dict[str, object] | None,
        capture_id: int,
        capture_receipt: CaptureSettlementReceipt,
        write_url_state: bool = True,
    ) -> None:
        if result_dict is not None:
            _train_if_pending(
                selected.url_id,
                result_dict,
                attempt_id=selected.feedback_attempt_id,
            )
        elif selected.feedback_attempt_id is not None:
            PENDING_TRAINING_FEATURES.discard(
                selected.url_id,
                attempt_id=selected.feedback_attempt_id,
            )
        self.sweep.record_outcome(
            db,
            SweepOutcome(
                url_id=selected.url_id,
                attempted_at=run_now,
                capture_id=capture_id,
                write_url_state=write_url_state,
                capture_receipt=capture_receipt,
            ),
        )

    def _record_failure(
        self,
        db: Session,
        selected: SweepItem,
        run_now: datetime,
        *,
        error_kind: str,
        capture_id: int | None = None,
        capture_receipt: CaptureSettlementReceipt | None = None,
        write_url_state: bool = True,
    ) -> None:
        if selected.feedback_attempt_id is not None:
            PENDING_TRAINING_FEATURES.discard(
                selected.url_id,
                attempt_id=selected.feedback_attempt_id,
            )
        self.sweep.record_outcome(
            db,
            SweepOutcome(
                url_id=selected.url_id,
                attempted_at=run_now,
                error_kind=error_kind,
                capture_id=capture_id,
                write_url_state=write_url_state,
                capture_receipt=capture_receipt,
            ),
        )

    def _defer_capture_identity_mismatch(
        self,
        db: Session,
        selected: SweepItem,
        run_now: datetime,
        *,
        reason: str,
    ) -> dict[str, object]:
        """Keep a mismatched capture pending without advancing the watermark."""

        return self._defer_selected_non_durable(
            db,
            selected,
            run_now,
            status="invalid_capture_identity",
            error_kind="capture_identity_mismatch",
            reason=reason,
        )

    def _recover_interrupted_selection(
        self,
        db: Session,
        selected: SweepItem,
        *,
        attempted_at: datetime,
        failure: BaseException,
    ) -> None:
        recovery_failures: list[BaseException] = []
        try:
            db.rollback()
        except BaseException as rollback_failure:
            recovery_failures.append(rollback_failure)
        try:
            if selected.feedback_attempt_id is not None:
                PENDING_TRAINING_FEATURES.discard(
                    selected.url_id,
                    attempt_id=selected.feedback_attempt_id,
                )
            self.sweep.defer_selected_to_back(
                db,
                selected,
                SweepOutcome(
                    url_id=selected.url_id,
                    attempted_at=attempted_at,
                    durable=False,
                ),
            )
        except BaseException as requeue_failure:
            recovery_failures.append(requeue_failure)
        if recovery_failures:
            raise BaseExceptionGroup(
                "frontier execution and selection recovery both failed",
                [failure, *recovery_failures],
            ) from None

    def _defer_selected_non_durable(
        self,
        db: Session,
        selected: SweepItem,
        run_now: datetime,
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
        self.sweep.defer_selected_to_back(
            db,
            selected,
            SweepOutcome(
                url_id=selected.url_id,
                attempted_at=run_now,
                durable=False,
            ),
        )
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
        payload.update({key: value for key, value in fields.items() if value is not None})
        return payload


def _escalation_outcome(result: dict[str, object]) -> str | None:
    """Escalation lands nested: scripts copy the orchestrator's metadata to
    ``result["escalation"] = {"outcome": ...}`` (baseline_script_base)."""

    escalation = result.get("escalation")
    if not isinstance(escalation, dict):
        return None
    outcome = escalation.get("outcome")
    return str(outcome) if outcome else None


def _bounded_failure_reason(exc: BaseException, *, limit: int = 1000) -> str:
    message = str(exc) or type(exc).__name__
    return message[:limit]


def _retry_after_seconds(
    not_before: datetime | None,
    *,
    now: datetime,
) -> float | None:
    if not_before is None:
        return None
    normalized_not_before = (
        not_before.replace(tzinfo=UTC)
        if not_before.tzinfo is None
        else not_before.astimezone(UTC)
    )
    normalized_now = (
        now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
    )
    return max(0.0, (normalized_not_before - normalized_now).total_seconds())


def _train_if_pending(
    url_id: int,
    payload: dict[str, object],
    *,
    attempt_id: int | None = None,
) -> None:
    """The only training entry point: pending hit + HTML page score, else drop.

    The gate is hard: the payload must carry `page_topic_score` plus trusted
    script evidence that the capture is HTML. An explicit HTML content type is
    sufficient; header-less HTML uses the platform store's boolean evidence.
    """
    if attempt_id is None:
        return
    pending = PENDING_TRAINING_FEATURES.pop(url_id, attempt_id=attempt_id)
    if pending is None:
        return
    page_topic_score = payload.get("page_topic_score")
    if not isinstance(page_topic_score, int) or isinstance(page_topic_score, bool):
        return
    content_type = payload.get("content_type")
    explicitly_html = isinstance(content_type, str) and is_html_content_type(content_type)
    if payload.get("is_html_capture") is not True and not explicitly_html:
        return
    reward, components = shaped_training_reward(
        page_topic_score=page_topic_score,
        page_quality=payload.get("page_quality"),
        relevant_child_count=payload.get("relevant_child_count"),
    )
    calibration_paired = (
        pending.served_expected_reward is not None
        and pending.served_confidence is not None
    )
    payload["candidate_learning"] = {
        "profile": "fast-feedback-training-v2",
        "trained": True,
        "page_topic_score": page_topic_score,
        "reward": reward,
        "served_expected_reward": pending.served_expected_reward,
        "served_confidence": pending.served_confidence,
        "calibration_paired": calibration_paired,
        **components,
    }
    update_expected_reward(
        pending.x,
        reward,
        served_expected_reward=pending.served_expected_reward,
        served_confidence=pending.served_confidence,
    )


__all__ = ["FrontierRunner"]
