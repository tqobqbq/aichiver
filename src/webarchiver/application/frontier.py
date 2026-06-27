from __future__ import annotations

from datetime import UTC, datetime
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
from webarchiver.application import frontier_attempt_audit
from webarchiver.application.failure_payloads import exception_error_kind
from webarchiver.application.frontier_evidence import FrontierDecisionEvidence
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
from webarchiver.db.models import FrontierAttempt
from webarchiver.replay.urlkey_index import upsert_replay_urlkey_capture_index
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
    ) -> None:
        if isinstance(runtime_queue_batch_size, bool) or runtime_queue_batch_size < 1:
            raise ValueError("runtime_queue_batch_size must be >= 1")
        refill_threshold = runtime_queue_refill_threshold
        if refill_threshold is None:
            refill_threshold = runtime_queue_batch_size // 2
        if isinstance(refill_threshold, bool) or refill_threshold < 0:
            raise ValueError("runtime_queue_refill_threshold must be >= 0")
        self.script_execution = script_execution or ScriptExecutionService()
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
        rows = [
            row
            for row in (
                frontier_projection_service.normalize_frontier_row(raw)
                for raw in self._candidate_rows(
                    db,
                    batch_size=_batch_size,
                    include_suppressed=include_suppressed,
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
        rows = [
            row
            for row in (
                frontier_projection_service.normalize_frontier_row(raw)
                for raw in self._candidate_rows_paginated(
                    db,
                    batch_size=limit + 1,
                    after_url_id=after_url_id,
                    include_suppressed=include_suppressed,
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
            "counts": {
                "total": len(diagnostic_projected),
                "eligible": sum(1 for item in diagnostic_projected if frontier_decision_audit.is_executable_projection(item)),
                "blocked": sum(1 for item in diagnostic_projected if item.status == "blocked"),
                "suppressed": sum(1 for item in diagnostic_projected if item.status == "suppressed"),
            },
            "status_flow_summary": frontier_projection_summary.status_flow_summary(diagnostic_projected),
            "frontier_queue_summary": frontier_projection_summary.frontier_queue_summary(diagnostic_projected),
            "next_eligible_at": frontier_projection_summary.earliest_next_eligible_at(diagnostic_projected),
        }

    def run_next(self, db: Session) -> dict[str, object] | None:
        run_now = datetime.now(UTC)
        selected, projected, queue_report = self.next_runtime_frontier_item(db)
        if selected is None:
            return None
        try:
            frontier_state = frontier_run_state.ensure_runtime_frontier_state(db, selected, now=run_now)
            if frontier_state is not None:
                frontier_run_state.mark_frontier_selected(frontier_state, now=run_now)
            attempt = frontier_run_state.record_frontier_attempt(db, item=selected, frontier_state=frontier_state, now=run_now)
            selected.url.last_attempted_at = run_now
            frontier_run_state.flush_if_possible(db)
            execution_started_at = self._monotonic()
            try:
                result = self.script_execution.execute_url(db, url=selected.url.original_url, url_id=selected.url.id)
            except TrialExecutionError as exc:
                payload = frontier_run_payloads.trial_execution_error_payload(
                    exc,
                    item=selected,
                    attempt=attempt,
                    strategy=self._runtime_frontier_strategy,
                )
                payload["runtime_frontier_queue"] = queue_report
                self._attach_frontier_decision_audit(payload, projected=projected, selected=selected, status="trial_failed", reason=exc.reason)
                frontier_run_state.record_failure(
                    db,
                    item=selected,
                    frontier_state=frontier_state,
                    attempt=attempt,
                    payload=payload,
                    status="trial_failed",
                    error_kind=str(payload["error_kind"]),
                    error_message=exc.reason,
                )
                return payload
            except Exception as exc:
                payload = frontier_run_payloads.runtime_failure_payload(
                    exc,
                    item=selected,
                    attempt=attempt,
                    strategy=self._runtime_frontier_strategy,
                )
                payload["runtime_frontier_queue"] = queue_report
                self._attach_frontier_decision_audit(payload, projected=projected, selected=selected, status="failed", reason="runtime_execution_failed")
                frontier_run_state.record_failure(
                    db,
                    item=selected,
                    frontier_state=frontier_state,
                    attempt=attempt,
                    payload=payload,
                    status="failed",
                    error_kind=exception_error_kind(exc),
                    error_message=str(exc),
                )
                return payload

            if isinstance(result, TrialBlockedResult):
                payload = frontier_run_payloads.trial_blocked_payload(
                    result,
                    item=selected,
                    attempt=attempt,
                    queue_report=queue_report,
                    strategy=self._runtime_frontier_strategy,
                )
                self._attach_frontier_decision_audit(payload, projected=projected, selected=selected, status="blocked_trial_quota", reason=result.reason)
                frontier_run_state.finish_frontier_attempt(attempt, status="blocked_trial_quota", result=payload)
                db.commit()
                return payload

            if isinstance(result, TrialCapturedResult):
                payload = frontier_run_payloads.trial_captured_payload(
                    result,
                    item=selected,
                    attempt=attempt,
                    queue_report=queue_report,
                    strategy=self._runtime_frontier_strategy,
                )
                self._attach_frontier_decision_audit(payload, projected=projected, selected=selected, status=result.status, reason="selected")
                frontier_run_state.record_success(db, item=selected, frontier_state=frontier_state, attempt=attempt, payload=payload, status=result.status, now=run_now)
                return payload

            if not isinstance(result, ScriptExecutionResult):
                raise RuntimeError("frontier run_next received an unsupported execution result type")
            status = "trial_captured" if result.is_trial else "captured"
            payload = frontier_run_payloads.script_execution_payload(
                result,
                item=selected,
                attempt=attempt,
                queue_report=queue_report,
                execution_latency_ms=self._execution_latency_ms(execution_started_at),
                strategy=self._runtime_frontier_strategy,
            )
            escalation_outcome = _escalation_outcome(result.result)
            if escalation_outcome == "pending_human":
                payload["status"] = "pending_human"
                self._attach_frontier_decision_audit(payload, projected=projected, selected=selected, status="pending_human", reason="human_handoff")
                frontier_run_state.record_parked(db, item=selected, frontier_state=frontier_state, attempt=attempt, payload=payload, status="pending_human", now=run_now)
                return payload
            if escalation_outcome == "blocked":
                payload["status"] = "blocked"
                payload["error_kind"] = "challenge_blocked"
                payload["reason"] = "anti_bot_challenge"
                payload["next_action"] = "claim_handoff"
                self._attach_frontier_decision_audit(payload, projected=projected, selected=selected, status="blocked", reason="anti_bot_challenge")
                frontier_run_state.record_failure(
                    db,
                    item=selected,
                    frontier_state=frontier_state,
                    attempt=attempt,
                    payload=payload,
                    status="blocked",
                    error_kind="challenge_blocked",
                    error_message="capture blocked by anti-bot challenge",
                )
                return payload
            self._attach_frontier_decision_audit(payload, projected=projected, selected=selected, status=status, reason="selected")
            frontier_run_state.record_success(db, item=selected, frontier_state=frontier_state, attempt=attempt, payload=payload, status=status, now=run_now)
            if not result.is_trial:
                upsert_replay_urlkey_capture_index(db, capture_kind=str(result.capture_kind), capture_id=int(result.capture_id))
            return payload
        finally:
            self._finish_runtime_frontier_item(selected.frontier_id)

    def get_frontier_item(self, db: Session, frontier_id: int) -> RuntimeFrontierItem | None:
        items = self._frontier_items_for_url_ids(db, [frontier_id], include_suppressed=True)
        return items[0] if items else None

    def next_runtime_frontier_item(
        self,
        db: Session,
    ) -> tuple[RuntimeFrontierItem | None, list[RuntimeFrontierItem], dict[str, object]]:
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
            audit_snapshot=lambda selected: self._runtime_frontier_audit_snapshot(db, selected=selected),
        )

    def _finish_runtime_frontier_item(self, frontier_id: int) -> None:
        self._runtime_queue.finish(frontier_id)

    def _runtime_frontier_audit_snapshot(
        self,
        db: Session,
        *,
        selected: RuntimeFrontierItem,
    ) -> list[RuntimeFrontierItem]:
        snapshot_limit = frontier_decision_audit.candidate_snapshot_limit(self._runtime_frontier_strategy)
        queue_limit = max(0, snapshot_limit - 1)
        queue_ids = self._runtime_queue.snapshot_ids(limit=queue_limit)
        queue_items = [
            item
            for item in self._frontier_items_for_url_ids(db, queue_ids, include_suppressed=False)
            if frontier_decision_audit.is_executable_projection(item)
        ]
        return [selected, *queue_items]

    def _runtime_queue_load_rows(
        self,
        db: Session,
        *,
        batch_size: int,
        after_url_id: int | None,
    ) -> list[_FrontierRow]:
        return [
            row
            for row in (
                frontier_projection_service.normalize_frontier_row(raw)
                for raw in self._candidate_rows_paginated(
                    db,
                    batch_size=batch_size,
                    after_url_id=after_url_id,
                    include_suppressed=False,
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
        rows = [
            row
            for row in (
                frontier_projection_service.normalize_frontier_row(raw)
                for raw in frontier_repository.frontier_rows_for_url_ids(db, ordered_ids)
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
        self._refresh_runtime_frontier_strategy(db)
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

    def _candidate_rows(self, db: Session, *, batch_size: int, include_suppressed: bool) -> list[object]:
        return frontier_repository.candidate_rows(
            db,
            batch_size=batch_size,
            include_suppressed=include_suppressed,
        )

    def _candidate_rows_paginated(
        self,
        db: Session,
        *,
        batch_size: int,
        after_url_id: int | None,
        include_suppressed: bool,
    ) -> list[object]:
        return frontier_repository.candidate_rows_paginated(
            db,
            batch_size=batch_size,
            after_url_id=after_url_id,
            include_suppressed=include_suppressed,
        )

    def _frontier_attempt_decision_audits(
        self,
        attempts: list[FrontierAttempt],
        *,
        decision_kind: str | None = None,
        limit: int | None = None,
    ) -> list[FrontierDecisionEvidence]:
        return frontier_attempt_audit.decision_audits_from_attempts(
            attempts,
            decision_kind=decision_kind,
            limit=limit,
        )

    def _attach_frontier_decision_audit(
        self,
        result: dict[str, object],
        *,
        projected: list[RuntimeFrontierItem],
        selected: RuntimeFrontierItem | None,
        status: str,
        reason: str | None,
    ) -> None:
        frontier_run_payloads.attach_decision_audit(
            result,
            projected=projected,
            selected=selected,
            status=status,
            reason=reason,
            strategy=self._runtime_frontier_strategy,
            strategy_audit_json=self._runtime_frontier_strategy_audit_json(),
        )

    def _runtime_frontier_strategy_audit_json(self) -> dict[str, object]:
        return frontier_run_payloads.strategy_audit_json(
            self._runtime_frontier_strategy,
            source=self._runtime_frontier_strategy_source,
        )

    def _refresh_runtime_frontier_strategy(self, db: Session) -> None:
        self._runtime_frontier_strategy = DEFAULT_FRONTIER_STRATEGY
        self._runtime_frontier_strategy_source = "default"

    def _execution_latency_ms(self, started_at: float) -> int:
        return frontier_run_payloads.execution_latency_ms(
            started_at=started_at,
            finished_at=self._monotonic(),
        )
