from __future__ import annotations

from datetime import UTC, datetime, timedelta
from time import perf_counter
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.application import frontier_decision_audit
from webarchiver.application import frontier_projection_policy
from webarchiver.application import frontier_projection_summary
from webarchiver.application import frontier_projection_service
from webarchiver.application import frontier_repository
from webarchiver.application import frontier_run_payloads
from webarchiver.application import frontier_run_state
from webarchiver.application.failure_payloads import exception_error_kind
from webarchiver.application.frontier_runtime_queue import RuntimeFrontierQueue
from webarchiver.application.frontier_types import (
    FrontierRow as _FrontierRow,
    RuntimeFrontierItem,
    escalation_outcome as _escalation_outcome,
)
from webarchiver.application.script_execution import ScriptExecutionService
from webarchiver.application.script_execution_types import (
    ScriptExecutionResult,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
from webarchiver.replay.urlkey_index import upsert_replay_urlkey_capture_index
from webarchiver.settings import get_settings
from webarchiver.scheduler.frontier_strategy import (
    DEFAULT_FRONTIER_STRATEGY,
)
from webarchiver.scheduler.path_heuristics import (
    LatestUrlState,
    evaluate_path_heuristics,
    is_retry_candidate,
    is_revisit_candidate,
)

_DEFAULT_PROJECTION_BATCH_SIZE = 5000
_DEFAULT_RUNTIME_QUEUE_BATCH_SIZE = 100


class FrontierRunner:
    def __init__(
        self,
        *,
        script_execution: ScriptExecutionService | None = None,
        evaluate_path_heuristics_fn: Callable[[str, LatestUrlState], Any] = evaluate_path_heuristics,
        is_retry_candidate_fn: Callable[[LatestUrlState], bool] = is_retry_candidate,
        is_revisit_candidate_fn: Callable[[LatestUrlState], bool] = is_revisit_candidate,
        monotonic_fn: Callable[[], float] = perf_counter,
        runtime_queue_batch_size: int = _DEFAULT_RUNTIME_QUEUE_BATCH_SIZE,
        runtime_queue_refill_threshold: int | None = None,
        claim_ttl_seconds: float | None = None,
    ) -> None:
        if isinstance(runtime_queue_batch_size, bool) or runtime_queue_batch_size < 1:
            raise ValueError("runtime_queue_batch_size must be >= 1")
        refill_threshold = runtime_queue_refill_threshold
        if refill_threshold is None:
            refill_threshold = runtime_queue_batch_size // 2
        if isinstance(refill_threshold, bool) or refill_threshold < 0:
            raise ValueError("runtime_queue_refill_threshold must be >= 0")
        resolved_claim_ttl = (
            get_settings().frontier_claim_ttl_seconds
            if claim_ttl_seconds is None
            else claim_ttl_seconds
        )
        if (
            isinstance(resolved_claim_ttl, bool)
            or not isinstance(resolved_claim_ttl, (int, float))
            or resolved_claim_ttl <= 0
        ):
            raise ValueError("claim_ttl_seconds must be > 0")
        self.script_execution = script_execution or ScriptExecutionService()
        self._claim_ttl_seconds = float(resolved_claim_ttl)
        self._evaluate_path_heuristics = evaluate_path_heuristics_fn
        self._is_retry_candidate = is_retry_candidate_fn
        self._is_revisit_candidate = is_revisit_candidate_fn
        self._monotonic = monotonic_fn
        self._runtime_queue = RuntimeFrontierQueue(
            batch_size=runtime_queue_batch_size,
            refill_threshold=min(refill_threshold, runtime_queue_batch_size - 1),
        )
        self._runtime_frontier_strategy = DEFAULT_FRONTIER_STRATEGY
        self._runtime_frontier_strategy_source = "default"

    def runtime_frontier_queue_status(self) -> dict[str, object]:
        return self._runtime_queue.status()

    def clear_runtime_frontier_queue(self) -> None:
        self._runtime_queue.clear()

    def refill_runtime_frontier_queue(self, db: Session, *, min_size: int | None = None) -> dict[str, object]:
        target_size = self._runtime_queue.batch_size if min_size is None else min_size
        if isinstance(target_size, bool) or target_size < 1:
            raise ValueError("runtime queue min_size must be >= 1")
        return self._runtime_queue.refill(
            min_size=target_size,
            load_rows=lambda batch_size, after_url_id: self._runtime_queue_load_rows(
                db,
                batch_size=batch_size,
                after_url_id=after_url_id,
            ),
            project_rows=lambda rows: self._project_frontier_rows(
                db,
                rows,
                include_suppressed=False,
                sort_by_strategy=True,
            ),
            is_executable=frontier_decision_audit.is_executable_projection,
            sort_key=self._runtime_queue_sort_key,
        )

    def project_frontier(
        self,
        db: Session,
        *,
        limit: int | None = 500,
        include_suppressed: bool = False,
        _batch_size: int = _DEFAULT_PROJECTION_BATCH_SIZE,
    ) -> list[RuntimeFrontierItem]:
        self._recover_expired_unsafe_post_claims(db)
        rows = [
            row
            for row in (
                frontier_projection_service.normalize_frontier_row(raw)
                for raw in frontier_repository.candidate_rows(
                    db,
                    batch_size=_batch_size,
                    include_suppressed=include_suppressed,
                    claim_expired_before=self._claim_expired_before(),
                )
            )
            if row is not None
        ]
        projected = self._project_frontier_rows(
            db,
            rows,
            include_suppressed=include_suppressed,
            sort_by_strategy=True,
        )
        return projected[:limit] if limit is not None else projected

    def project_frontier_page(
        self,
        db: Session,
        *,
        after_url_id: int | None = None,
        limit: int = 100,
        include_suppressed: bool = True,
    ) -> dict[str, object]:
        if limit < 1:
            raise ValueError("frontier page limit must be >= 1")
        if limit > 1000:
            raise ValueError("frontier page limit must be <= 1000")
        if after_url_id is not None and after_url_id < 0:
            raise ValueError("after_url_id must be >= 0")
        self._recover_expired_unsafe_post_claims(db)
        rows = [
            row
            for row in (
                frontier_projection_service.normalize_frontier_row(raw)
                for raw in frontier_repository.candidate_rows_paginated(
                    db,
                    batch_size=limit + 1,
                    after_url_id=after_url_id,
                    include_suppressed=include_suppressed,
                    claim_expired_before=self._claim_expired_before(),
                )
            )
            if row is not None
        ]
        page_rows = rows[:limit]
        projected = self._project_frontier_rows(db, page_rows, include_suppressed=include_suppressed)
        items = [frontier_decision_audit.serialize_decision_item(item) for item in projected]
        return {
            "profile": "projection-frontier-page-v1",
            "source": "runtime_frontier_projection",
            "ordering": "url_id_keyset",
            "after_url_id": after_url_id,
            "limit": limit,
            "include_suppressed": include_suppressed,
            "truncated": len(rows) > limit,
            "has_more": len(rows) > limit,
            "next_cursor": page_rows[-1].url.id if page_rows else after_url_id,
            "items": items,
            "limitations": ["runtime_projection_only"],
        }

    def next_decision(self, db: Session) -> dict[str, object]:
        executable_projected = self.project_frontier(db, limit=100, include_suppressed=False)
        diagnostic_projected = self.project_frontier(db, limit=100, include_suppressed=True)
        selected = next(
            (item for item in executable_projected if frontier_decision_audit.is_executable_projection(item)),
            None,
        )
        status, reason = ("selected", "selected") if selected is not None else (("blocked", "no_eligible_candidates") if diagnostic_projected else ("empty", "no_candidates"))
        return {
            "status": status,
            "reason": reason,
            "selected": frontier_decision_audit.serialize_decision_item(selected) if selected is not None else None,
            "strategy": self._runtime_frontier_strategy_audit_json(),
            "counts": frontier_decision_audit.frontier_counts(diagnostic_projected),
            "status_flow_summary": frontier_projection_summary.status_flow_summary(diagnostic_projected),
            "frontier_queue_summary": frontier_projection_summary.frontier_queue_summary(diagnostic_projected),
        }

    def run_next(self, db: Session) -> dict[str, object] | None:
        while True:
            run_now = datetime.now(UTC)
            selected, queue_report = self.next_runtime_frontier_item(db)
            if selected is None:
                return None
            try:
                claimed = self._claim_frontier_item(
                    db,
                    selected,
                    claimed_at=run_now,
                )
            except Exception:
                self._runtime_queue.finish(selected.frontier_id)
                raise
            if claimed:
                break
            # A different process committed the lease after our projection.
            # Drop this process-local entry and select again.
            self._runtime_queue.finish(selected.frontier_id)

        try:
            execution_started_at = self._monotonic()
            unsafe_post = self._is_unsafe_post(selected)
            try:
                result = self.script_execution.execute_url(
                    db,
                    url=selected.url.original_url,
                    url_id=selected.url.id,
                )
            except TrialExecutionError as exc:
                rollback = getattr(db, "rollback", None)
                if callable(rollback):
                    rollback()
                payload = frontier_run_payloads.trial_execution_error_payload(
                    exc,
                    item=selected,
                    strategy=self._runtime_frontier_strategy,
                )
                payload["runtime_frontier_queue"] = queue_report
                if unsafe_post:
                    self._park_unsafe_post_unknown(
                        db,
                        item=selected,
                        payload=payload,
                        now=run_now,
                    )
                else:
                    frontier_run_state.record_failure(
                        db,
                        item=selected,
                        payload=payload,
                        error_kind=str(payload["error_kind"]),
                    )
                return payload

            if isinstance(result, TrialBlockedResult):
                # Quota/pending is not a terminal URL outcome. Release the
                # durable lease so a later run can retry after the trial TTL.
                payload = frontier_run_payloads.trial_blocked_payload(
                    result,
                    item=selected,
                    queue_report=queue_report,
                    strategy=self._runtime_frontier_strategy,
                )
                selected.url.state = "queued"
                db.commit()
                return payload

            if isinstance(result, TrialCapturedResult):
                payload = frontier_run_payloads.trial_captured_payload(
                    result,
                    item=selected,
                    queue_report=queue_report,
                    strategy=self._runtime_frontier_strategy,
                )
                frontier_run_state.record_success(
                    db,
                    item=selected,
                    payload=payload,
                    now=run_now,
                    state=(
                        "post_completed"
                        if unsafe_post
                        else "fetched"
                    ),
                )
                return payload

            if not isinstance(result, ScriptExecutionResult):
                raise RuntimeError(
                    "frontier run_next received an unsupported execution result type"
                )
            payload = frontier_run_payloads.script_execution_payload(
                result,
                item=selected,
                queue_report=queue_report,
                execution_latency_ms=self._execution_latency_ms(execution_started_at),
                strategy=self._runtime_frontier_strategy,
            )
            escalation_outcome = _escalation_outcome(result.result)
            if escalation_outcome == "pending_human":
                payload["status"] = "pending_human"
                frontier_run_state.record_parked(
                    db,
                    item=selected,
                    payload=payload,
                    status="pending_human",
                    now=run_now,
                )
                return payload
            if escalation_outcome == "blocked":
                payload["status"] = "blocked"
                payload["error_kind"] = "challenge_blocked"
                payload["reason"] = "anti_bot_challenge"
                payload["next_action"] = "claim_handoff"
                if unsafe_post:
                    self._park_unsafe_post_unknown(
                        db,
                        item=selected,
                        payload=payload,
                        now=run_now,
                    )
                else:
                    frontier_run_state.record_failure(
                        db,
                        item=selected,
                        payload=payload,
                        error_kind="challenge_blocked",
                    )
                return payload
            frontier_run_state.record_success(
                db,
                item=selected,
                payload=payload,
                now=run_now,
                state=(
                    "post_completed"
                    if unsafe_post
                    else "fetched"
                ),
            )
            if not result.is_trial:
                upsert_replay_urlkey_capture_index(
                    db,
                    capture_kind=str(result.capture_kind),
                    capture_id=int(result.capture_id),
                )
            return payload
        except Exception as exc:
            rollback = getattr(db, "rollback", None)
            if callable(rollback):
                rollback()
            payload = frontier_run_payloads.runtime_failure_payload(
                exc,
                item=selected,
                strategy=self._runtime_frontier_strategy,
            )
            payload["runtime_frontier_queue"] = queue_report
            if self._is_unsafe_post(selected):
                self._park_unsafe_post_unknown(
                    db,
                    item=selected,
                    payload=payload,
                    now=run_now,
                )
            else:
                frontier_run_state.record_failure(
                    db,
                    item=selected,
                    payload=payload,
                    error_kind=exception_error_kind(exc),
                )
            return payload
        finally:
            self._runtime_queue.finish(selected.frontier_id)

    def _claim_frontier_item(
        self,
        db: Session,
        selected: RuntimeFrontierItem,
        *,
        claimed_at: datetime,
    ) -> bool:
        if isinstance(db, Session):
            return frontier_repository.claim_url(
                db,
                url_id=selected.url.id,
                claimed_at=claimed_at,
                claim_expired_before=self._claim_expired_before(claimed_at),
                expected_state=selected.url.state,
                expected_last_attempted_at=selected.url.last_attempted_at,
            )

        # Lightweight dependency-injection test doubles have no SQL engine.
        # Preserve the same visible lease boundary for those callers.
        selected.url.state = "inflight"
        selected.url.last_attempted_at = claimed_at
        db.commit()
        return True

    def _claim_expired_before(
        self,
        now: datetime | None = None,
    ) -> datetime:
        return (now or datetime.now(UTC)) - timedelta(
            seconds=self._claim_ttl_seconds
        )

    def get_frontier_item(self, db: Session, frontier_id: int) -> RuntimeFrontierItem | None:
        items = self._frontier_items_for_url_ids(db, [frontier_id], include_suppressed=True)
        return items[0] if items else None

    def next_runtime_frontier_item(
        self,
        db: Session,
    ) -> tuple[RuntimeFrontierItem | None, dict[str, object]]:
        return self._runtime_queue.select(
            load_rows=lambda batch_size, after_url_id: self._runtime_queue_load_rows(
                db,
                batch_size=batch_size,
                after_url_id=after_url_id,
            ),
            project_rows=lambda rows: self._project_frontier_rows(
                db,
                rows,
                include_suppressed=False,
                sort_by_strategy=True,
            ),
            is_executable=frontier_decision_audit.is_executable_projection,
            sort_key=self._runtime_queue_sort_key,
            get_item=lambda frontier_id: self.get_frontier_item(db, frontier_id),
        )

    def _runtime_queue_load_rows(
        self,
        db: Session,
        *,
        batch_size: int,
        after_url_id: int | None,
    ) -> list[_FrontierRow]:
        self._recover_expired_unsafe_post_claims(db)
        return [
            row
            for row in (
                frontier_projection_service.normalize_frontier_row(raw)
                for raw in frontier_repository.candidate_rows_paginated(
                    db,
                    batch_size=batch_size,
                    after_url_id=after_url_id,
                    include_suppressed=False,
                    claim_expired_before=self._claim_expired_before(),
                )
            )
            if row is not None
        ]

    def _runtime_queue_sort_key(self, item: RuntimeFrontierItem) -> tuple[int, ...]:
        return frontier_projection_policy.projection_sort_key(
            item,
            ranking_factors=self._runtime_frontier_strategy.ranking_factors,
        )

    def _frontier_items_for_url_ids(
        self,
        db: Session,
        url_ids: list[int],
        *,
        include_suppressed: bool,
    ) -> list[RuntimeFrontierItem]:
        ordered_ids = [url_id for url_id in dict.fromkeys(int(url_id) for url_id in url_ids) if url_id > 0]
        if not ordered_ids:
            return []
        self._recover_expired_unsafe_post_claims(db)
        rows = [
            row
            for row in (
                frontier_projection_service.normalize_frontier_row(raw)
                for raw in frontier_repository.frontier_rows_for_url_ids(
                    db,
                    ordered_ids,
                    claim_expired_before=self._claim_expired_before(),
                )
            )
            if row is not None
        ]
        projected = self._project_frontier_rows(db, rows, include_suppressed=include_suppressed)
        by_url_id = {item.url.id: item for item in projected}
        return [by_url_id[url_id] for url_id in ordered_ids if url_id in by_url_id]

    def _project_frontier_rows(
        self,
        db: Session,
        rows: list[_FrontierRow],
        *,
        include_suppressed: bool,
        sort_by_strategy: bool = False,
    ) -> list[RuntimeFrontierItem]:
        return frontier_projection_service.project_frontier_rows(
            db,
            rows,
            include_suppressed=include_suppressed,
            strategy=self._runtime_frontier_strategy,
            evaluate_path_heuristics=self._evaluate_path_heuristics,
            is_retry_candidate=self._is_retry_candidate,
            is_revisit_candidate=self._is_revisit_candidate,
            sort_by_strategy=sort_by_strategy,
        )

    def _recover_expired_unsafe_post_claims(self, db: Session) -> int:
        if not isinstance(db, Session):
            return 0
        return frontier_repository.park_expired_unsafe_post_claims(
            db,
            claim_expired_before=self._claim_expired_before(),
        )

    @staticmethod
    def _is_unsafe_post(item: RuntimeFrontierItem) -> bool:
        return (
            item.url.request_body_id is not None
            and not bool(getattr(item.url, "request_retry_safe", False))
        )

    @staticmethod
    def _park_unsafe_post_unknown(
        db: Session,
        *,
        item: RuntimeFrontierItem,
        payload: dict[str, object],
        now: datetime,
    ) -> None:
        payload.update(
            status="pending_human",
            error_kind="unsafe_post_outcome_unknown",
            reason="unsafe_post_requires_manual_review",
            next_action="review_remote_outcome",
        )
        item.url.last_error_kind = "unsafe_post_outcome_unknown"
        frontier_run_state.record_parked(
            db,
            item=item,
            payload=payload,
            status="pending_human",
            now=now,
        )

    def _runtime_frontier_strategy_audit_json(self) -> dict[str, object]:
        return frontier_run_payloads.strategy_audit_json(
            self._runtime_frontier_strategy,
            source=self._runtime_frontier_strategy_source,
        )

    def _execution_latency_ms(self, started_at: float) -> int:
        return frontier_run_payloads.execution_latency_ms(
            started_at=started_at,
            finished_at=self._monotonic(),
        )
