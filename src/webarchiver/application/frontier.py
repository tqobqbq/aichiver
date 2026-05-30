from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import RLock
from time import perf_counter
from typing import Any, Callable

from sqlalchemy import or_ as db_or
from sqlalchemy.orm import Session

from webarchiver.application import frontier_capture_result_evidence
from webarchiver.application import frontier_content_signature
from webarchiver.application import frontier_decision_audit
from webarchiver.application import frontier_projection_policy
from webarchiver.application import frontier_projection_summary
from webarchiver.application import frontier_revisit_policy
from webarchiver.application import frontier_robots_policy
from webarchiver.application import frontier_run_policy_evidence
from webarchiver.application import frontier_strategy_versions
from webarchiver.application.frontier_evidence import FrontierDecisionEvidence
from webarchiver.application.script_execution import (
    ScriptExecutionResult,
    ScriptExecutionService,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
from webarchiver.db.models import (
    ApexDomain,
    CrawlJob,
    FrontierAttempt,
    FrontierLearningEvent,
    FrontierStrategyVersion,
    FullDomain,
    TopicFrontierState,
    TopicScorerVersion,
    Url,
)
from webarchiver.replay.urlkey_index import upsert_replay_urlkey_capture_index
from webarchiver.scheduler.frontier_strategy import (
    DEFAULT_FRONTIER_STRATEGY,
    FrontierStrategyDescriptor,
    frontier_strategy_descriptor,
    frontier_strategy_descriptor_from_json,
    validate_frontier_strategy_descriptor_json,
)
from webarchiver.scheduler.path_heuristics import (
    LatestUrlState,
    PathHeuristicHints,
    evaluate_path_heuristics,
    is_retry_candidate,
    is_revisit_candidate,
)
from webarchiver.scheduler.url_identity import canonical_frontier_hash, canonical_frontier_key
from webarchiver.scoring.topic_link_scorer import TOPIC_LINK_SCORER_VERSION

_FRONTIER_REVISIT_DELAY = timedelta(days=7)
_FRONTIER_RETRY_DELAY = timedelta(hours=1)
_DEFAULT_PROJECTION_BATCH_SIZE = 5000
_DEFAULT_RUNTIME_QUEUE_BATCH_SIZE = 100
_RUN_NEXT_PROFILE = "runtime-frontier-queue-run-next-v1"
_RUN_NEXT_SOURCE = "runtime_frontier_queue"
_RUN_NEXT_DECISION_KIND = "runtime_queue_run_next"
_RUN_NEXT_LIMITATIONS = ["process_local_frontier_queue"]


def _runtime_error_kind(value: object) -> str:
    if not isinstance(value, str):
        return "runtime_error"
    text = value.strip()
    if not text or len(text) > 80:
        return "runtime_error"
    if any(marker in text.lower() for marker in ("://", "\n", "\r", "\t", " ")):
        return "runtime_error"
    if not all(character.isalnum() or character in {"_", ".", "-"} for character in text):
        return "runtime_error"
    return text


@dataclass(slots=True)
class RuntimeFrontierItem:
    frontier_id: int
    url: Url
    full_domain: FullDomain
    apex_domain: ApexDomain
    hints: PathHeuristicHints
    status: str
    eligible_by_domain: bool
    next_eligible_at: datetime | None
    attempt_count: int
    topic_hit_score: int = 0
    topic_uncertainty_score: int = 100
    topic_breakdown: dict[str, int] | None = None
    branch_yield_adjustment: int = 0
    branch_yield_score: int | None = None
    scorer_version: str = TOPIC_LINK_SCORER_VERSION
    frontier_state: TopicFrontierState | None = None
    canonical_key: str | None = None
    duplicate_of_frontier_id: int | None = None
    robots_policy_evidence: dict[str, object] | None = None


@dataclass(slots=True)
class _FrontierRow:
    url: Url
    full_domain: FullDomain
    apex_domain: ApexDomain
    frontier_state: TopicFrontierState | None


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
        self._runtime_queue_batch_size = runtime_queue_batch_size
        self._runtime_queue_refill_threshold = min(refill_threshold, runtime_queue_batch_size - 1)
        self._runtime_frontier_queue: deque[int] = deque()
        self._runtime_frontier_queue_seen: set[int] = set()
        self._runtime_frontier_inflight: set[int] = set()
        self._runtime_frontier_queue_after_url_id: int | None = None
        self._runtime_frontier_queue_lock = RLock()
        self._runtime_frontier_strategy = DEFAULT_FRONTIER_STRATEGY
        self._runtime_frontier_strategy_resolution: dict[str, object] | None = None
        self._runtime_frontier_strategy_source = "default"
        self._active_frontier_strategy_source = "default"

    def runtime_frontier_queue_status(self) -> dict[str, object]:
        with self._runtime_frontier_queue_lock:
            return {
                "profile": "runtime-frontier-queue-status-v1",
                "source": "process_local_memory",
                "queue_size": len(self._runtime_frontier_queue),
                "inflight_count": len(self._runtime_frontier_inflight),
                "batch_size": self._runtime_queue_batch_size,
                "refill_threshold": self._runtime_queue_refill_threshold,
                "after_url_id": self._runtime_frontier_queue_after_url_id,
                "ordering": "url_id_keyset_batches",
                "durable": False,
            }

    def clear_runtime_frontier_queue(self) -> None:
        with self._runtime_frontier_queue_lock:
            self._runtime_frontier_queue.clear()
            self._runtime_frontier_queue_seen.clear()
            self._runtime_frontier_inflight.clear()
            self._runtime_frontier_queue_after_url_id = None

    def refill_runtime_frontier_queue(self, db: Session, *, min_size: int | None = None) -> dict[str, object]:
        target_size = self._runtime_queue_batch_size if min_size is None else min_size
        if isinstance(target_size, bool) or target_size < 1:
            raise ValueError("runtime queue min_size must be >= 1")
        with self._runtime_frontier_queue_lock:
            return self._refill_runtime_frontier_queue_locked(db, min_size=target_size)

    def create_crawl_job(
        self,
        db: Session,
        *,
        name: str,
        topic: str | None = None,
        objective: str | None = None,
        seed_urls: list[str] | None = None,
        frontier_strategy: str = "single-topic-best-first",
        scorer_version: str | None = None,
        policy_snapshot: dict | None = None,
    ) -> CrawlJob:
        now = datetime.now(UTC)
        strategy = frontier_strategy_descriptor(frontier_strategy)
        job = CrawlJob(
            name=name.strip() or "frontier-job",
            status="active",
            topic=topic,
            objective=objective,
            seed_urls_json=list(seed_urls or []),
            frontier_strategy=strategy.name,
            scorer_version=scorer_version,
            policy_snapshot_json=policy_snapshot or strategy.to_policy_snapshot(),
            started_at=now,
        )
        db.add(job)
        db.commit()
        return job

    def list_crawl_jobs(self, db: Session, *, limit: int = 50) -> list[CrawlJob]:
        return db.query(CrawlJob).order_by(CrawlJob.id.desc()).limit(limit).all()

    def pause_crawl_job(self, db: Session, crawl_job_id: int) -> CrawlJob | None:
        job = self._get_crawl_job(db, crawl_job_id)
        if job is None:
            return None
        job.status = "paused"
        job.paused_at = datetime.now(UTC)
        db.commit()
        return job

    def resume_crawl_job(self, db: Session, crawl_job_id: int) -> CrawlJob | None:
        job = self._get_crawl_job(db, crawl_job_id)
        if job is None:
            return None
        job.status = "active"
        job.paused_at = None
        db.commit()
        return job

    def finish_crawl_job(self, db: Session, crawl_job_id: int, *, stop_reason: str | None = None) -> CrawlJob | None:
        job = self._get_crawl_job(db, crawl_job_id)
        if job is None:
            return None
        job.status = "finished"
        job.finished_at = datetime.now(UTC)
        job.stop_reason = stop_reason
        db.commit()
        return job

    def list_frontier_strategy_versions(self, db: Session, *, limit: int = 50) -> list[dict[str, object]]:
        rows = (
            db.query(FrontierStrategyVersion)
            .order_by(FrontierStrategyVersion.id.desc())
            .limit(limit)
            .all()
        )
        return [frontier_strategy_versions.serialize_strategy_version(row) for row in rows]

    def create_frontier_strategy_version(
        self,
        db: Session,
        *,
        name: str,
        version: str,
        descriptor_json: dict | None,
        created_by: str | None,
        metadata_json: dict | None,
    ) -> dict[str, object]:
        candidate = frontier_strategy_versions.candidate_inputs(
            name=name,
            version=version,
            descriptor_json=descriptor_json,
            metadata_json=metadata_json,
        )
        event = FrontierLearningEvent(
            **frontier_strategy_versions.candidate_created_event_kwargs(
                strategy_name=str(candidate["name"]),
                strategy_version=str(candidate["version"]),
                created_by=created_by,
            )
        )
        db.add(event)
        db.flush()
        strategy = FrontierStrategyVersion(
            name=str(candidate["name"]),
            version=str(candidate["version"]),
            status="candidate",
            descriptor_json=candidate["descriptor_json"],
            created_by_event_id=event.id,
            metadata_json=candidate["metadata_json"],
        )
        db.add(strategy)
        db.commit()
        return frontier_strategy_versions.serialize_strategy_version(strategy)

    def activate_frontier_strategy_version(
        self,
        db: Session,
        *,
        strategy_version_id: int,
        reviewer: str | None,
    ) -> dict[str, object] | None:
        strategy = db.query(FrontierStrategyVersion).filter(FrontierStrategyVersion.id == strategy_version_id).one_or_none()
        if strategy is None:
            return None
        frontier_strategy_versions.validate_supported_strategy_name(strategy.name)
        validate_frontier_strategy_descriptor_json(strategy.descriptor_json)
        now = datetime.now(UTC)
        active_rows = (
            db.query(FrontierStrategyVersion)
            .filter(FrontierStrategyVersion.name == strategy.name, FrontierStrategyVersion.status == "active")
            .all()
        )
        for row in active_rows:
            if row.id != strategy.id:
                row.status = "inactive"
        strategy.status = "active"
        strategy.activated_at = now
        db.add(
            FrontierLearningEvent(
                **frontier_strategy_versions.activated_event_kwargs(
                    strategy_id=int(strategy.id),
                    strategy_version=strategy.version,
                    reviewer=reviewer,
                    effective_at=now,
                )
            )
        )
        db.commit()
        self.clear_runtime_frontier_queue()
        return frontier_strategy_versions.serialize_strategy_version(strategy)

    def project_frontier(
        self,
        db: Session,
        *,
        limit: int | None = 500,
        include_suppressed: bool = False,
        _batch_size: int = _DEFAULT_PROJECTION_BATCH_SIZE,
    ) -> list[RuntimeFrontierItem]:
        rows = [row for row in (self._normalize_frontier_row(raw) for raw in self._candidate_rows(db, batch_size=_batch_size, include_suppressed=include_suppressed)) if row is not None]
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
                self._normalize_frontier_row(raw)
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

    def run_next(self, db: Session, *, crawl_job_id: int | None = None) -> dict[str, object] | None:
        run_now = datetime.now(UTC)
        selected, projected, queue_report = self.next_runtime_frontier_item(db)
        if selected is None:
            return None
        try:
            crawl_job = self._ensure_active_crawl_job(db, crawl_job_id=crawl_job_id, now=run_now)
            frontier_state = self._ensure_runtime_frontier_state(db, selected, now=run_now)
            if getattr(crawl_job, "scorer_version", None) is None:
                crawl_job.scorer_version = selected.scorer_version
            if frontier_state is not None:
                self._mark_frontier_selected(frontier_state, now=run_now)
            attempt = self._record_frontier_attempt(db, crawl_job=crawl_job, item=selected, frontier_state=frontier_state, now=run_now)
            selected.url.last_attempted_at = run_now
            self._flush_if_possible(db)
            execution_started_at = self._monotonic()
            try:
                result = self.script_execution.execute_url(db, url=selected.url.original_url, url_id=selected.url.id)
            except TrialExecutionError as exc:
                payload = self._trial_execution_error_payload(exc, item=selected, attempt=attempt)
                payload["runtime_frontier_queue"] = queue_report
                self._record_failure(db, selected, frontier_state, attempt, payload, status="trial_failed", error_kind=_runtime_error_kind(exc.error_kind), error_message=exc.reason, crawl_job=crawl_job, now=run_now, projected=projected)
                return payload
            except Exception as exc:
                payload = self._runtime_failure_payload(exc, item=selected, attempt=attempt)
                payload["runtime_frontier_queue"] = queue_report
                self._record_failure(db, selected, frontier_state, attempt, payload, status="failed", error_kind=type(exc).__name__, error_message=str(exc), crawl_job=crawl_job, now=run_now, projected=projected)
                return payload

            if isinstance(result, TrialBlockedResult):
                payload = {
                    "profile": _RUN_NEXT_PROFILE,
                    "source": _RUN_NEXT_SOURCE,
                    "status": "blocked_trial_quota",
                    "package_id": result.package_id,
                    "trial_run_id": result.trial_run_id,
                    "reason": result.reason,
                    "frontier_attempt_id": attempt.id,
                    "runtime_frontier_queue": queue_report,
                    "limitations": list(_RUN_NEXT_LIMITATIONS),
                }
                payload = self._with_run_policy_evidence(self._with_default_run_next_source(payload, _RUN_NEXT_SOURCE), selected)
                selected.url.last_error_kind = "blocked_trial_quota"
                if frontier_state is not None:
                    frontier_state.crawl_status = "blocked"
                    frontier_state.suppression_reason = "trial-quota-blocked"
                self._attach_frontier_decision_audit(payload, decision_kind=_RUN_NEXT_DECISION_KIND, projected=projected, selected=selected, status="blocked_trial_quota", reason=result.reason)
                self._finish_frontier_attempt(attempt, status="blocked_trial_quota", result=payload)
                db.commit()
                return payload

            if isinstance(result, TrialCapturedResult):
                payload = {
                    "profile": _RUN_NEXT_PROFILE,
                    "source": _RUN_NEXT_SOURCE,
                    "status": result.status,
                    "package_id": result.package_id,
                    "trial_run_id": result.trial_run_id,
                    "frontier_attempt_id": attempt.id,
                    "runtime_frontier_queue": queue_report,
                    "limitations": list(_RUN_NEXT_LIMITATIONS),
                }
                payload = self._with_run_policy_evidence(self._with_default_run_next_source(payload, _RUN_NEXT_SOURCE), selected)
                self._attach_frontier_decision_audit(payload, decision_kind=_RUN_NEXT_DECISION_KIND, projected=projected, selected=selected, status=result.status, reason="selected")
                self._record_success(db, selected, frontier_state, attempt, crawl_job, payload, status=result.status, now=run_now, execution_latency_ms=self._execution_latency_ms(execution_started_at))
                return payload

            if not isinstance(result, ScriptExecutionResult):
                raise RuntimeError("frontier run_next received an unsupported execution result type")
            execution_latency_ms = self._execution_latency_ms(execution_started_at)
            status = "trial_captured" if result.is_trial else "captured"
            payload = {
                "profile": _RUN_NEXT_PROFILE,
                "source": _RUN_NEXT_SOURCE,
                "status": status,
                "capture_id": result.capture_id,
                "capture_kind": result.capture_kind,
                "script_id": result.script_id,
                "script_path": result.script_path,
                "frontier_attempt_id": attempt.id,
                "execution_latency_ms": execution_latency_ms,
                "runtime_frontier_queue": queue_report,
                "limitations": list(_RUN_NEXT_LIMITATIONS),
            }
            if result.trial_run_id is not None:
                payload["trial_run_id"] = result.trial_run_id
            payload.update(frontier_capture_result_evidence.capture_result_evidence(result.result))
            payload = self._with_run_policy_evidence(self._with_default_run_next_source(payload, _RUN_NEXT_SOURCE), selected)
            self._attach_frontier_decision_audit(payload, decision_kind=_RUN_NEXT_DECISION_KIND, projected=projected, selected=selected, status=status, reason="selected")
            self._record_success(db, selected, frontier_state, attempt, crawl_job, payload, status=status, now=run_now, execution_latency_ms=execution_latency_ms)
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
        skipped_stale_ids: list[int] = []
        refill_reports: list[dict[str, object]] = []
        while True:
            with self._runtime_frontier_queue_lock:
                if len(self._runtime_frontier_queue) <= self._runtime_queue_refill_threshold:
                    refill_reports.append(
                        self._refill_runtime_frontier_queue_locked(
                            db,
                            min_size=self._runtime_queue_batch_size,
                        )
                    )
                if not self._runtime_frontier_queue:
                    report = self._runtime_queue_selection_report(
                        status="empty",
                        selected_frontier_id=None,
                        skipped_stale_ids=skipped_stale_ids,
                        refill_reports=refill_reports,
                    )
                    return None, [], report
                frontier_id = self._runtime_frontier_queue.popleft()
                self._runtime_frontier_queue_seen.discard(frontier_id)
                self._runtime_frontier_inflight.add(frontier_id)

            item = self.get_frontier_item(db, frontier_id)
            if item is not None and frontier_decision_audit.is_executable_projection(item):
                with self._runtime_frontier_queue_lock:
                    if len(self._runtime_frontier_queue) <= self._runtime_queue_refill_threshold:
                        refill_reports.append(
                            self._refill_runtime_frontier_queue_locked(
                                db,
                                min_size=self._runtime_queue_batch_size,
                            )
                        )
                projected = self._runtime_frontier_audit_snapshot(db, selected=item)
                report = self._runtime_queue_selection_report(
                    status="selected",
                    selected_frontier_id=item.frontier_id,
                    skipped_stale_ids=skipped_stale_ids,
                    refill_reports=refill_reports,
                )
                return item, projected, report

            with self._runtime_frontier_queue_lock:
                self._runtime_frontier_inflight.discard(frontier_id)
            skipped_stale_ids.append(frontier_id)

    def _finish_runtime_frontier_item(self, frontier_id: int) -> None:
        with self._runtime_frontier_queue_lock:
            self._runtime_frontier_inflight.discard(frontier_id)

    def _runtime_frontier_audit_snapshot(
        self,
        db: Session,
        *,
        selected: RuntimeFrontierItem,
    ) -> list[RuntimeFrontierItem]:
        snapshot_limit = frontier_decision_audit.candidate_snapshot_limit(self._runtime_frontier_strategy)
        queue_limit = max(0, snapshot_limit - 1)
        with self._runtime_frontier_queue_lock:
            queue_ids = list(self._runtime_frontier_queue)[:queue_limit]
        queue_items = [
            item
            for item in self._frontier_items_for_url_ids(db, queue_ids, include_suppressed=False)
            if frontier_decision_audit.is_executable_projection(item)
        ]
        return [selected, *queue_items]

    def _runtime_queue_selection_report(
        self,
        *,
        status: str,
        selected_frontier_id: int | None,
        skipped_stale_ids: list[int],
        refill_reports: list[dict[str, object]],
    ) -> dict[str, object]:
        with self._runtime_frontier_queue_lock:
            return {
                "profile": "runtime-frontier-queue-selection-v1",
                "source": "process_local_memory",
                "status": status,
                "selected_frontier_id": selected_frontier_id,
                "queue_size": len(self._runtime_frontier_queue),
                "inflight_count": len(self._runtime_frontier_inflight),
                "after_url_id": self._runtime_frontier_queue_after_url_id,
                "skipped_stale_count": len(skipped_stale_ids),
                "skipped_stale_ids": skipped_stale_ids[:25],
                "refills": refill_reports,
                "durable": False,
            }

    def _refill_runtime_frontier_queue_locked(self, db: Session, *, min_size: int) -> dict[str, object]:
        queue_size_before = len(self._runtime_frontier_queue)
        appended_count = 0
        rows_scanned = 0
        page_count = 0
        skipped_non_executable = 0
        skipped_duplicate = 0
        wrapped = False
        exhausted = False

        while len(self._runtime_frontier_queue) < min_size:
            rows = [
                row
                for row in (
                    self._normalize_frontier_row(raw)
                    for raw in self._candidate_rows_paginated(
                        db,
                        batch_size=self._runtime_queue_batch_size,
                        after_url_id=self._runtime_frontier_queue_after_url_id,
                        include_suppressed=False,
                    )
                )
                if row is not None
            ]
            page_count += 1
            if not rows:
                if self._runtime_frontier_queue_after_url_id is not None and not wrapped:
                    self._runtime_frontier_queue_after_url_id = None
                    wrapped = True
                    continue
                exhausted = True
                break

            rows_scanned += len(rows)
            self._runtime_frontier_queue_after_url_id = rows[-1].url.id
            projected = self._project_frontier_rows(
                db,
                rows,
                include_suppressed=False,
                sort_by_strategy=True,
            )
            for item in projected:
                if len(self._runtime_frontier_queue) >= min_size:
                    break
                if not frontier_decision_audit.is_executable_projection(item):
                    skipped_non_executable += 1
                    continue
                frontier_id = int(item.frontier_id)
                if frontier_id in self._runtime_frontier_queue_seen or frontier_id in self._runtime_frontier_inflight:
                    skipped_duplicate += 1
                    continue
                self._runtime_frontier_queue.append(frontier_id)
                self._runtime_frontier_queue_seen.add(frontier_id)
                appended_count += 1

        return {
            "profile": "runtime-frontier-queue-refill-v1",
            "source": "runtime_frontier_projection",
            "queue_storage": "process_local_memory",
            "ordering": "url_id_keyset_batches",
            "batch_size": self._runtime_queue_batch_size,
            "target_size": min_size,
            "queue_size_before": queue_size_before,
            "queue_size_after": len(self._runtime_frontier_queue),
            "appended_count": appended_count,
            "rows_scanned": rows_scanned,
            "page_count": page_count,
            "wrapped": wrapped,
            "exhausted": exhausted,
            "after_url_id": self._runtime_frontier_queue_after_url_id,
            "skipped_non_executable_count": skipped_non_executable,
            "skipped_duplicate_count": skipped_duplicate,
            "durable": False,
        }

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
                self._normalize_frontier_row(raw)
                for raw in (
                    db.query(Url, FullDomain, ApexDomain, TopicFrontierState)
                    .join(FullDomain, FullDomain.id == Url.full_domain_id)
                    .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
                    .outerjoin(TopicFrontierState, TopicFrontierState.url_id == Url.id)
                    .filter(Url.id.in_(ordered_ids), Url.is_deleted.is_(False))
                    .all()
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
        self._refresh_runtime_frontier_strategy(db)
        scorer_version = self._active_topic_scorer_version(db)
        frontier_state_by_url_id = {
            row.frontier_state.url_id: row.frontier_state for row in rows if row.frontier_state is not None
        }
        missing_source_url_ids = {
            int(row.frontier_state.discovery_source_url_id)
            for row in rows
            if row.frontier_state is not None
            and row.frontier_state.discovery_source_url_id is not None
            and row.frontier_state.discovery_source_url_id not in frontier_state_by_url_id
        }
        if missing_source_url_ids:
            try:
                source_states = (
                    db.query(TopicFrontierState)
                    .filter(TopicFrontierState.url_id.in_(missing_source_url_ids))
                    .all()
                )
            except Exception:
                source_states = []
            frontier_state_by_url_id.update(
                {
                    state.url_id: state
                    for state in source_states
                    if isinstance(state, TopicFrontierState) and state.url_id is not None
                }
            )
        now = datetime.now(UTC)
        projected = [
            item
            for item in (
                self._build_projection(
                    row.url,
                    row.full_domain,
                    row.apex_domain,
                    frontier_state=row.frontier_state,
                    source_frontier_state=frontier_state_by_url_id.get(row.frontier_state.discovery_source_url_id)
                    if row.frontier_state is not None
                    else None,
                    now=now,
                    scorer_version=scorer_version,
                )
                for row in rows
            )
            if include_suppressed or item.status != "suppressed"
        ]
        if sort_by_strategy:
            projected.sort(
                key=lambda item: frontier_projection_policy.projection_sort_key(
                    item,
                    ranking_factors=self._runtime_frontier_strategy.ranking_factors,
                )
            )
        return self._dedupe_projected_items(projected, include_suppressed=include_suppressed)

    def _candidate_rows(self, db: Session, *, batch_size: int, include_suppressed: bool) -> list[object]:
        query = (
            db.query(Url, FullDomain, ApexDomain, TopicFrontierState)
            .join(FullDomain, FullDomain.id == Url.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .outerjoin(TopicFrontierState, TopicFrontierState.url_id == Url.id)
            .filter(Url.is_deleted.is_(False))
        )
        if not include_suppressed:
            query = query.filter(
                db_or(ApexDomain.status.is_(None), ApexDomain.status.notin_(["banned", "paused"])),
                db_or(TopicFrontierState.id.is_(None), TopicFrontierState.suppression_reason.is_(None)),
                db_or(TopicFrontierState.id.is_(None), TopicFrontierState.crawl_status.in_(("queued", "retry", "revisit"))),
            )
        return query.order_by(TopicFrontierState.topic_score.desc().nullslast(), Url.id.asc()).limit(batch_size).all()

    def _candidate_rows_paginated(
        self,
        db: Session,
        *,
        batch_size: int,
        after_url_id: int | None,
        include_suppressed: bool,
    ) -> list[object]:
        query = (
            db.query(Url, FullDomain, ApexDomain, TopicFrontierState)
            .join(FullDomain, FullDomain.id == Url.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .outerjoin(TopicFrontierState, TopicFrontierState.url_id == Url.id)
            .filter(Url.is_deleted.is_(False))
        )
        if not include_suppressed:
            query = query.filter(
                db_or(ApexDomain.status.is_(None), ApexDomain.status.notin_(["banned", "paused"])),
                db_or(TopicFrontierState.id.is_(None), TopicFrontierState.suppression_reason.is_(None)),
                db_or(TopicFrontierState.id.is_(None), TopicFrontierState.crawl_status.in_(("queued", "retry", "revisit"))),
            )
        if after_url_id is not None:
            query = query.filter(Url.id > after_url_id)
        return query.order_by(Url.id.asc()).limit(batch_size).all()

    def _build_projection(
        self,
        url_row: Url,
        full_domain: FullDomain,
        apex_domain: ApexDomain,
        *,
        frontier_state: TopicFrontierState | None,
        source_frontier_state: TopicFrontierState | None,
        now: datetime,
        scorer_version: str,
    ) -> RuntimeFrontierItem:
        latest_state = LatestUrlState(
            last_attempted_at=url_row.last_attempted_at,
            last_success_at=url_row.last_success_at,
            last_capture_id=url_row.last_capture_id,
            last_http_status=url_row.last_http_status,
            last_error_kind=url_row.last_error_kind,
            consecutive_failures=url_row.consecutive_failures,
        )
        hints = self._evaluate_path_heuristics(url_row.original_url, latest_state=latest_state)
        hints = frontier_projection_policy.apply_rendering_policy(
            hints,
            rendering_policy=self._runtime_frontier_strategy.rendering_policy,
        )
        domain_policy_suppression = frontier_projection_policy.domain_policy_suppression(apex_domain)
        focus_suppression = frontier_projection_policy.focus_policy_suppression(
            frontier_state=frontier_state,
            source_frontier_state=source_frontier_state,
            focus_policy=self._runtime_frontier_strategy.focus_policy,
        )
        persisted_suppression = frontier_projection_policy.persisted_suppression(
            frontier_state=frontier_state,
            focus_suppression=focus_suppression,
        )
        if frontier_state is not None:
            hints = frontier_projection_policy.with_hint_overrides(
                hints,
                priority_hint=frontier_state.priority_score,
                suppression_hint=domain_policy_suppression or persisted_suppression,
                reason_tags=tuple(reason for reason in (domain_policy_suppression, persisted_suppression) if reason),
            )
        elif domain_policy_suppression is not None:
            hints = frontier_projection_policy.with_hint_overrides(
                hints,
                suppression_hint=domain_policy_suppression,
                reason_tags=(domain_policy_suppression,),
            )
        robots_policy_evidence = frontier_robots_policy.evidence_for_item(
            target_url=url_row.original_url,
            apex_domain=apex_domain,
            robots_policy=self._runtime_frontier_strategy.robots_policy,
        )
        robots_next_eligible = frontier_robots_policy.next_eligible_at(
            robots_policy_evidence,
            latest_attempt_in_window=url_row.last_attempted_at,
            domain_attempted_at=tuple(t for t in (url_row.last_attempted_at,) if t is not None),
            now=now,
            robots_policy=self._runtime_frontier_strategy.robots_policy,
        )
        next_eligible = None
        if robots_next_eligible is not None:
            next_eligible, robots_reason_tags = robots_next_eligible
            if hints.suppression_hint is None:
                hints = frontier_projection_policy.with_hint_overrides(hints, reason_tags=robots_reason_tags)
        if self._runtime_frontier_strategy.robots_policy.get("respect_allow_disallow") is True and robots_policy_evidence.get("status") == "disallowed":
            hints = frontier_projection_policy.with_hint_overrides(
                hints,
                suppression_hint=hints.suppression_hint or "robots-disallowed",
                reason_tags=("robots-disallowed",),
            )
        eligible_by_domain = domain_policy_suppression is None
        base_status = frontier_projection_policy.projected_status(
            latest_state=latest_state,
            hints=hints,
            eligible_by_domain=eligible_by_domain,
            is_retry_candidate=self._is_retry_candidate,
            is_revisit_candidate=self._is_revisit_candidate,
        )
        status = frontier_projection_policy.final_projected_status(
            base_status=base_status,
            frontier_state=frontier_state,
            hard_suppression=domain_policy_suppression,
            hints=hints,
            frontier_wait_until=None,
            robots_next_eligible=robots_next_eligible,
        )
        topic_breakdown = dict(frontier_state.score_breakdown_json or {}) if frontier_state is not None else None
        return RuntimeFrontierItem(
            frontier_id=url_row.id,
            url=url_row,
            full_domain=full_domain,
            apex_domain=apex_domain,
            hints=hints,
            status=status,
            eligible_by_domain=eligible_by_domain,
            next_eligible_at=next_eligible,
            attempt_count=url_row.consecutive_failures,
            topic_hit_score=frontier_state.topic_score if frontier_state is not None else 0,
            topic_uncertainty_score=frontier_state.uncertainty_score if frontier_state is not None else 100,
            topic_breakdown=topic_breakdown,
            scorer_version=scorer_version,
            frontier_state=frontier_state,
            robots_policy_evidence=robots_policy_evidence,
        )

    def _trial_execution_error_payload(
        self,
        exc: TrialExecutionError,
        *,
        item: RuntimeFrontierItem,
        attempt: FrontierAttempt,
    ) -> dict[str, object]:
        return self._with_run_policy_evidence(
            self._with_default_run_next_source(
                {
                    "profile": _RUN_NEXT_PROFILE,
                    "source": _RUN_NEXT_SOURCE,
                    "status": "trial_failed",
                    "package_id": exc.package_id,
                    "trial_run_id": exc.trial_run_id,
                    "error_kind": _runtime_error_kind(exc.error_kind),
                    "reason": exc.reason,
                    "frontier_attempt_id": attempt.id,
                    "limitations": list(_RUN_NEXT_LIMITATIONS),
                },
                _RUN_NEXT_SOURCE,
            ),
            item,
        )

    def _runtime_failure_payload(self, exc: Exception, *, item: RuntimeFrontierItem, attempt: FrontierAttempt) -> dict[str, object]:
        return self._with_run_policy_evidence(
            self._with_default_run_next_source(
                {
                    "profile": _RUN_NEXT_PROFILE,
                    "source": _RUN_NEXT_SOURCE,
                    "status": "failed",
                    "error_kind": type(exc).__name__,
                    "error": str(exc),
                    "frontier_attempt_id": attempt.id,
                    "limitations": list(_RUN_NEXT_LIMITATIONS),
                },
                _RUN_NEXT_SOURCE,
            ),
            item,
        )

    def _record_failure(
        self,
        db: Session,
        item: RuntimeFrontierItem,
        frontier_state: TopicFrontierState | None,
        attempt: FrontierAttempt,
        payload: dict[str, object],
        *,
        status: str,
        error_kind: str,
        error_message: str,
        crawl_job: CrawlJob,
        now: datetime,
        projected: list[RuntimeFrontierItem],
    ) -> None:
        item.url.consecutive_failures = (item.url.consecutive_failures or 0) + 1
        item.url.last_error_kind = error_kind
        if frontier_state is not None:
            self._mark_frontier_failure(frontier_state, now=now)
        self._attach_frontier_decision_audit(payload, decision_kind=_RUN_NEXT_DECISION_KIND, projected=projected, selected=item, status=status, reason=error_message)
        self._finish_frontier_attempt(attempt, status=status, result=payload, error_kind=error_kind, error_message=error_message)
        self._record_frontier_learning_event(
            db,
            event_type="frontier_attempt_failure",
            item=item,
            frontier_state=frontier_state,
            attempt=attempt,
            crawl_job=crawl_job,
            before_json={},
            after_json={"consecutive_failures": item.url.consecutive_failures},
            evidence_json={"result": payload},
            effective_at=now,
        )
        db.commit()

    def _record_success(
        self,
        db: Session,
        item: RuntimeFrontierItem,
        frontier_state: TopicFrontierState | None,
        attempt: FrontierAttempt,
        crawl_job: CrawlJob,
        payload: dict[str, object],
        *,
        status: str,
        now: datetime,
        execution_latency_ms: int,
    ) -> None:
        item.url.last_success_at = now
        capture_id = payload.get("capture_id")
        item.url.last_capture_id = int(capture_id) if isinstance(capture_id, int) and not isinstance(capture_id, bool) else None
        item.url.last_http_status = None
        item.url.last_error_kind = None
        item.url.consecutive_failures = 0
        item.apex_domain.crawl_count = (item.apex_domain.crawl_count or 0) + 1
        item.apex_domain.success_count = (item.apex_domain.success_count or 0) + 1
        if frontier_state is not None:
            self._mark_frontier_success(
                frontier_state,
                now=now,
                revisit_hint=getattr(item.hints, "revisit_hint", "normal"),
                content_signature=frontier_content_signature.content_signature(payload),
            )
        self._finish_frontier_attempt(attempt, status=status, result=payload)
        self._record_frontier_learning_event(
            db,
            event_type="frontier_attempt_success",
            item=item,
            frontier_state=frontier_state,
            attempt=attempt,
            crawl_job=crawl_job,
            before_json={},
            after_json={"execution_latency_ms": execution_latency_ms},
            evidence_json={"result": payload},
            effective_at=now,
        )
        db.commit()

    def _record_frontier_attempt(
        self,
        db: Session,
        *,
        crawl_job: CrawlJob,
        item: RuntimeFrontierItem,
        frontier_state: TopicFrontierState | None,
        now: datetime,
    ) -> FrontierAttempt:
        attempt = FrontierAttempt(
            crawl_job_id=crawl_job.id,
            url_id=item.url.id,
            topic_frontier_state_id=frontier_state.id if frontier_state is not None else None,
            status="selected",
            selected_priority=item.hints.priority_hint,
            selected_topic_score=item.topic_hit_score,
            selected_uncertainty_score=item.topic_uncertainty_score,
            selected_frontier_status=item.status,
            decision_reason=",".join(item.hints.reason_tags),
            started_at=now,
        )
        db.add(attempt)
        return attempt

    def _finish_frontier_attempt(
        self,
        attempt: FrontierAttempt,
        *,
        status: str,
        result: dict[str, object],
        error_kind: str | None = None,
        error_message: str | None = None,
    ) -> None:
        attempt.status = status
        attempt.result_json = result
        attempt.error_kind = error_kind
        attempt.error_message = error_message
        attempt.finished_at = datetime.now(UTC)

    def _frontier_attempt_decision_audits(
        self,
        attempts: list[FrontierAttempt],
        *,
        decision_kind: str | None = None,
        limit: int | None = None,
    ) -> list[FrontierDecisionEvidence]:
        rows: list[FrontierDecisionEvidence] = []
        for attempt in attempts:
            result = attempt.result_json if isinstance(getattr(attempt, "result_json", None), dict) else {}
            payload = result.get("frontier_decision_audit")
            if not isinstance(payload, dict):
                continue
            payload_decision_kind = str(payload.get("decision_kind") or "")
            if decision_kind is not None and payload_decision_kind != decision_kind:
                continue
            rows.append(
                FrontierDecisionEvidence(
                    id=getattr(attempt, "id", None),
                    decision_kind=payload_decision_kind or None,
                    status=str(payload.get("status") or getattr(attempt, "status", "") or "") or None,
                    reason=str(payload.get("reason") or getattr(attempt, "decision_reason", "") or "") or None,
                    selected_url_id=_int_or_default(payload.get("selected_url_id"), 0)
                    or _int_or_default(getattr(attempt, "url_id", None), 0)
                    or None,
                    selected_url=payload.get("selected_url") if isinstance(payload.get("selected_url"), str) else None,
                    selected_status=payload.get("selected_status") if isinstance(payload.get("selected_status"), str) else None,
                    decision_json=payload.get("decision_json") if isinstance(payload.get("decision_json"), dict) else {},
                    counts_json=payload.get("counts_json") if isinstance(payload.get("counts_json"), dict) else {},
                    result_json=payload.get("result_json") if isinstance(payload.get("result_json"), dict) else result,
                    created_at=getattr(attempt, "started_at", None) or getattr(attempt, "created_at", None),
                )
            )
            if limit is not None and len(rows) >= limit:
                break
        return rows

    def _attach_frontier_decision_audit(
        self,
        result: dict[str, object],
        *,
        decision_kind: str,
        projected: list[RuntimeFrontierItem],
        selected: RuntimeFrontierItem | None,
        status: str,
        reason: str | None,
    ) -> None:
        result["frontier_decision_audit"] = frontier_decision_audit.decision_audit_payload(
            decision_kind=decision_kind,
            projected=projected,
            selected=selected,
            status=status,
            reason=reason,
            result=result,
            strategy=self._runtime_frontier_strategy,
            strategy_audit_json=self._runtime_frontier_strategy_audit_json(),
        )

    def _record_frontier_learning_event(
        self,
        db: Session,
        *,
        event_type: str,
        item: RuntimeFrontierItem,
        frontier_state: TopicFrontierState | None,
        attempt: FrontierAttempt,
        crawl_job: CrawlJob,
        before_json: dict[str, object],
        after_json: dict[str, object],
        evidence_json: dict[str, object],
        effective_at: datetime,
    ) -> None:
        db.add(
            FrontierLearningEvent(
                event_type=event_type,
                source="auto",
                reviewed=False,
                url_id=item.url.id,
                topic_frontier_state_id=frontier_state.id if frontier_state is not None else None,
                frontier_attempt_id=attempt.id,
                crawl_job_id=crawl_job.id,
                scorer_version=item.scorer_version,
                policy_version=self._runtime_frontier_strategy.version,
                effective_at=effective_at,
                before_json=before_json,
                after_json=after_json,
                evidence_json=evidence_json,
            )
        )

    def _ensure_active_crawl_job(self, db: Session, *, crawl_job_id: int | None, now: datetime) -> CrawlJob:
        job: object | None = None
        try:
            query = db.query(CrawlJob)
            if crawl_job_id is not None:
                job = query.filter(CrawlJob.id == crawl_job_id).one_or_none()
            else:
                job = (
                    query.filter(CrawlJob.name == "default-frontier", CrawlJob.status == "active")
                    .order_by(CrawlJob.id.asc())
                    .one_or_none()
                )
        except Exception:
            job = None
        if isinstance(job, CrawlJob):
            if crawl_job_id is not None and job.status != "active":
                raise ValueError(f"crawl job {crawl_job_id} is not active")
            return job
        job = CrawlJob(
            name="default-frontier" if crawl_job_id is None else f"frontier-job-{crawl_job_id}",
            status="active",
            frontier_strategy=self._runtime_frontier_strategy.name,
            policy_snapshot_json=self._runtime_frontier_strategy.to_policy_snapshot(),
            started_at=now,
        )
        db.add(job)
        self._flush_if_possible(db)
        return job

    def _get_crawl_job(self, db: Session, crawl_job_id: int) -> CrawlJob | None:
        job = db.query(CrawlJob).filter(CrawlJob.id == crawl_job_id).one_or_none()
        return job if isinstance(job, CrawlJob) else None

    def _ensure_runtime_frontier_state(self, db: Session, item: RuntimeFrontierItem, *, now: datetime) -> TopicFrontierState | None:
        if item.frontier_state is not None:
            return item.frontier_state
        try:
            state = db.query(TopicFrontierState).filter(TopicFrontierState.url_id == item.url.id).one_or_none()
        except Exception:
            return None
        if isinstance(state, TopicFrontierState):
            item.frontier_state = state
            return state
        state = TopicFrontierState(
            url_id=item.url.id,
            discovered_at=now,
            discovery_depth=0,
            crawl_status="queued",
            priority_score=item.hints.priority_hint,
            topic_score=item.topic_hit_score,
            uncertainty_score=item.topic_uncertainty_score,
            score_breakdown_json=item.topic_breakdown,
            selected_count=0,
            success_count=0,
            failure_count=0,
        )
        db.add(state)
        self._flush_if_possible(db)
        item.frontier_state = state
        return state

    def _mark_frontier_selected(self, state: TopicFrontierState, *, now: datetime) -> None:
        state.last_selected_at = now
        state.selected_count = (state.selected_count or 0) + 1

    def _mark_frontier_success(
        self,
        state: TopicFrontierState,
        *,
        now: datetime,
        revisit_hint: str = "normal",
        content_signature: str | None = None,
    ) -> None:
        state.success_count = (state.success_count or 0) + 1
        state.crawl_status = "revisit"
        if content_signature is not None:
            state.last_content_signature = content_signature

    def _mark_frontier_failure(self, state: TopicFrontierState, *, now: datetime) -> None:
        state.failure_count = (state.failure_count or 0) + 1
        state.crawl_status = "retry"

    def _revisit_delay(self, revisit_hint: str) -> timedelta:
        return frontier_revisit_policy.revisit_delay(
            revisit_hint,
            refetch_policy=self._runtime_frontier_strategy.refetch_policy,
            default_delay=_FRONTIER_REVISIT_DELAY,
        )

    def _runtime_frontier_strategy_audit_json(self) -> dict[str, object]:
        payload = self._runtime_frontier_strategy.to_audit_json()
        if self._runtime_frontier_strategy_resolution is not None:
            payload["runtime_resolution"] = dict(self._runtime_frontier_strategy_resolution)
        return payload

    def _active_frontier_strategy(self, db: Session) -> FrontierStrategyDescriptor:
        self._runtime_frontier_strategy_resolution = None
        self._active_frontier_strategy_source = "default"
        try:
            row = (
                db.query(FrontierStrategyVersion)
                .filter(FrontierStrategyVersion.name == DEFAULT_FRONTIER_STRATEGY.name, FrontierStrategyVersion.status == "active")
                .order_by(FrontierStrategyVersion.activated_at.desc(), FrontierStrategyVersion.id.desc())
                .first()
            )
        except Exception:
            return DEFAULT_FRONTIER_STRATEGY
        if not isinstance(row, FrontierStrategyVersion):
            return DEFAULT_FRONTIER_STRATEGY
        try:
            validate_frontier_strategy_descriptor_json(row.descriptor_json)
        except ValueError as exc:
            self._active_frontier_strategy_source = "fallback_default"
            self._runtime_frontier_strategy_resolution = {
                "status": "fallback_to_default",
                "reason": "invalid_active_descriptor",
                "configured_strategy_version_id": row.id,
                "configured_strategy_version": row.version,
                "fallback_strategy_version": DEFAULT_FRONTIER_STRATEGY.version,
                "validation_error": str(exc),
            }
            return DEFAULT_FRONTIER_STRATEGY
        self._active_frontier_strategy_source = "database"
        return frontier_strategy_descriptor_from_json(name=row.name, version=row.version, descriptor_json=row.descriptor_json)

    def _refresh_runtime_frontier_strategy(self, db: Session) -> None:
        descriptor = self._active_frontier_strategy(db)
        if self._active_frontier_strategy_source == "database":
            self._runtime_frontier_strategy = descriptor
            self._runtime_frontier_strategy_source = "database"
        elif self._active_frontier_strategy_source == "fallback_default":
            self._runtime_frontier_strategy = descriptor
            self._runtime_frontier_strategy_source = "fallback_default"
        elif self._runtime_frontier_strategy_source == "database":
            self._runtime_frontier_strategy = descriptor
            self._runtime_frontier_strategy_source = "default"
        elif self._runtime_frontier_strategy.version == DEFAULT_FRONTIER_STRATEGY.version:
            self._runtime_frontier_strategy = descriptor
            self._runtime_frontier_strategy_source = "default"

    def _active_topic_scorer_version(self, db: Session) -> str:
        try:
            row = (
                db.query(TopicScorerVersion)
                .filter(TopicScorerVersion.scorer_kind == "rule_weighted_topic_link", TopicScorerVersion.status == "active")
                .order_by(TopicScorerVersion.activated_at.desc(), TopicScorerVersion.id.desc())
                .first()
            )
        except Exception:
            return TOPIC_LINK_SCORER_VERSION
        if isinstance(row, TopicScorerVersion) and row.version:
            return row.version
        return TOPIC_LINK_SCORER_VERSION

    def _with_run_policy_evidence(self, payload: dict[str, object], item: RuntimeFrontierItem) -> dict[str, object]:
        return frontier_run_policy_evidence.with_run_policy_evidence(
            payload=payload,
            item=item,
            strategy=self._runtime_frontier_strategy,
        )

    def _with_default_run_next_source(self, payload: dict[str, object], source: str) -> dict[str, object]:
        return frontier_run_policy_evidence.with_default_run_next_source(payload=payload, source=source)

    def _execution_latency_ms(self, started_at: float) -> int:
        return max(0, round((self._monotonic() - started_at) * 1000))

    def _normalize_frontier_row(self, row: object | None) -> _FrontierRow | None:
        if row is None:
            return None
        try:
            values = tuple(row)
        except TypeError:
            return None
        if len(values) == 4:
            url_row, full_domain, apex_domain, frontier_state = values
        elif len(values) == 3:
            url_row, full_domain, apex_domain = values
            frontier_state = None
        else:
            return None
        return _FrontierRow(url=url_row, full_domain=full_domain, apex_domain=apex_domain, frontier_state=frontier_state)

    def _dedupe_projected_items(self, items: list[RuntimeFrontierItem], *, include_suppressed: bool) -> list[RuntimeFrontierItem]:
        deduped: list[RuntimeFrontierItem] = []
        seen_keys: dict[str, int] = {}
        for item in items:
            canonical_key = canonical_frontier_key(item.url.original_url)
            item.canonical_key = canonical_key
            duplicate_cluster_key = canonical_frontier_hash(canonical_key)
            if item.frontier_state is not None and item.frontier_state.duplicate_cluster_key != duplicate_cluster_key:
                item.frontier_state.duplicate_cluster_key = duplicate_cluster_key
            duplicate_of_frontier_id = seen_keys.get(canonical_key)
            if duplicate_of_frontier_id is not None:
                if include_suppressed:
                    item.status = "suppressed"
                    item.eligible_by_domain = False
                    item.duplicate_of_frontier_id = duplicate_of_frontier_id
                    item.hints = PathHeuristicHints(
                        path_class=getattr(item.hints, "path_class", "other"),
                        priority_hint=item.hints.priority_hint,
                        revisit_hint=getattr(item.hints, "revisit_hint", "normal"),
                        suppression_hint="duplicate-canonical-url",
                        should_render_hint=item.hints.should_render_hint,
                        reason_tags=tuple(dict.fromkeys((*item.hints.reason_tags, "duplicate-canonical-url"))),
                    )
                    deduped.append(item)
                continue
            seen_keys[canonical_key] = item.frontier_id
            deduped.append(item)
        return deduped

    def _flush_if_possible(self, db: Session) -> None:
        flush = getattr(db, "flush", None)
        if callable(flush):
            flush()


def _int_or_default(value: object, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
