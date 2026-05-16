from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4

from sqlalchemy.orm import Session

from webarchiver.application.script_execution import (
    ScriptExecutionService,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
from webarchiver.db.models import (
    ApexDomain,
    BranchYieldMetric,
    CrawlJob,
    FrontierAttempt,
    FrontierDecisionAudit,
    FrontierLease,
    FrontierLearningEvent,
    FullDomain,
    HostBudgetState,
    TopicFrontierState,
    Url,
)
from webarchiver.domain_stats import record_domain_failure, record_domain_success
from webarchiver.scheduler.path_heuristics import (
    LatestUrlState,
    PathHeuristicHints,
    evaluate_path_heuristics,
    is_retry_candidate,
    is_revisit_candidate,
)
from webarchiver.scoring.topic_link_scorer import TOPIC_LINK_SCORER_VERSION

_DOMAIN_QUOTA_WINDOW = timedelta(minutes=5)
_DOMAIN_QUOTA_LIMIT = 2
_FRONTIER_LEASE_TTL = timedelta(minutes=10)
_FRONTIER_RETRY_DELAY = timedelta(hours=1)
_FRONTIER_REVISIT_DELAY = timedelta(days=7)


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
    frontier_state: TopicFrontierState | None = None


@dataclass(slots=True)
class _FrontierRow:
    url: Url
    full_domain: FullDomain
    apex_domain: ApexDomain
    frontier_state: TopicFrontierState | None


def _domain_policy_suppression(apex_domain: ApexDomain) -> str | None:
    status = str(getattr(apex_domain, "status", "active") or "active").strip().lower()
    if status == "banned":
        return "domain-banned"
    if status == "paused":
        return "domain-paused"
    return None


class FrontierRunner:
    def __init__(
        self,
        *,
        script_execution: ScriptExecutionService | None = None,
        evaluate_path_heuristics_fn: Callable[[str, LatestUrlState], Any] = evaluate_path_heuristics,
        record_domain_failure_fn: Callable[..., None] = record_domain_failure,
        record_domain_success_fn: Callable[..., None] = record_domain_success,
        is_retry_candidate_fn: Callable[[LatestUrlState], bool] = is_retry_candidate,
        is_revisit_candidate_fn: Callable[[LatestUrlState], bool] = is_revisit_candidate,
    ) -> None:
        self.script_execution = script_execution or ScriptExecutionService()
        self._evaluate_path_heuristics = evaluate_path_heuristics_fn
        self._record_domain_failure = record_domain_failure_fn
        self._record_domain_success = record_domain_success_fn
        self._is_retry_candidate = is_retry_candidate_fn
        self._is_revisit_candidate = is_revisit_candidate_fn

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
        job = CrawlJob(
            name=name.strip() or "frontier-job",
            status="active",
            topic=topic,
            objective=objective,
            seed_urls_json=list(seed_urls or []),
            frontier_strategy=frontier_strategy,
            scorer_version=scorer_version,
            policy_snapshot_json=policy_snapshot,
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

    def finish_crawl_job(
        self,
        db: Session,
        crawl_job_id: int,
        *,
        stop_reason: str | None = None,
    ) -> CrawlJob | None:
        job = self._get_crawl_job(db, crawl_job_id)
        if job is None:
            return None
        job.status = "finished"
        job.finished_at = datetime.now(UTC)
        job.stop_reason = stop_reason
        db.commit()
        return job

    def project_frontier(
        self,
        db: Session,
        *,
        limit: int | None = 500,
        include_suppressed: bool = False,
    ) -> list[RuntimeFrontierItem]:
        now = datetime.now(UTC)
        raw_rows = self._candidate_rows(db)
        rows = [row for row in (self._normalize_frontier_row(raw_row) for raw_row in raw_rows) if row is not None]
        attempt_info = self._recent_domain_attempt_info(rows, now=now)
        branch_yield_by_host = self._branch_yield_by_host(db)
        projected = [
            item
            for item in (
                self._build_projection(
                    row.url,
                    row.full_domain,
                    row.apex_domain,
                    frontier_state=row.frontier_state,
                    now=now,
                    recent_domain_attempt_count=attempt_info.get(row.apex_domain.id, (0, None))[0],
                    oldest_attempt_in_window=attempt_info.get(row.apex_domain.id, (0, None))[1],
                    branch_yield_by_host=branch_yield_by_host,
                )
                for row in rows
            )
            if include_suppressed or item.status != "suppressed"
        ]
        projected.sort(key=self._projection_sort_key)
        projected = self._dedupe_projected_items(projected, include_suppressed=include_suppressed)
        return projected[:limit] if limit is not None else projected

    def get_frontier_item(self, db: Session, frontier_id: int) -> RuntimeFrontierItem | None:
        now = datetime.now(UTC)
        raw_rows = self._candidate_rows(db)
        all_rows = [row for row in (self._normalize_frontier_row(raw_row) for raw_row in raw_rows) if row is not None]
        attempt_info = self._recent_domain_attempt_info(all_rows, now=now)
        row = self._normalize_frontier_row(
            db.query(Url, FullDomain, ApexDomain, TopicFrontierState)
            .join(FullDomain, FullDomain.id == Url.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .outerjoin(TopicFrontierState, TopicFrontierState.url_id == Url.id)
            .filter(Url.id == frontier_id, Url.is_deleted.is_(False))
            .one_or_none()
        )
        if row is None:
            return None
        count, oldest = attempt_info.get(row.apex_domain.id, (0, None))
        branch_yield_by_host = self._branch_yield_by_host(db)
        return self._build_projection(
            row.url,
            row.full_domain,
            row.apex_domain,
            frontier_state=row.frontier_state,
            now=now,
            recent_domain_attempt_count=count,
            oldest_attempt_in_window=oldest,
            branch_yield_by_host=branch_yield_by_host,
        )

    def next_decision(self, db: Session) -> dict[str, object]:
        projected = self.project_frontier(db, limit=100, include_suppressed=True)
        selected = next((item for item in projected if self._is_executable_projection(item)), None)
        if selected is not None:
            status = "selected"
            reason = "selected"
        elif projected:
            status = "blocked"
            reason = "no_eligible_candidates"
        else:
            status = "empty"
            reason = "no_candidates"
        return {
            "status": status,
            "reason": reason,
            "selected": self._serialize_decision_item(selected) if selected is not None else None,
            "counts": {
                "total": len(projected),
                "eligible": sum(1 for item in projected if self._is_executable_projection(item)),
                "blocked": sum(1 for item in projected if item.status == "blocked"),
                "suppressed": sum(1 for item in projected if item.status == "suppressed"),
            },
            "next_eligible_at": self._earliest_next_eligible_at(projected),
        }

    def run_next(self, db: Session, *, crawl_job_id: int | None = None) -> dict[str, object] | None:
        projected = self.project_frontier(db, limit=100, include_suppressed=False)
        executable = [item for item in projected if self._is_executable_projection(item)]
        now = datetime.now(UTC)
        crawl_job: CrawlJob | None = None
        if crawl_job_id is not None:
            crawl_job = self._ensure_active_crawl_job(db, crawl_job_id=crawl_job_id, now=now)
        chosen: RuntimeFrontierItem | None = None
        host_budget_state: HostBudgetState | None = None
        for item in executable:
            candidate_budget = self._ensure_host_budget_state(db, item.apex_domain)
            if self._host_budget_has_capacity(candidate_budget):
                chosen = item
                host_budget_state = candidate_budget
                break
        if chosen is None:
            reason = "host_budget_concurrency" if executable else "no_eligible_candidates" if projected else "no_candidates"
            self._record_decision_audit(
                db,
                decision_kind="run_next",
                projected=projected,
                selected=None,
                status="no_eligible",
                reason=reason,
                result={"status": "no_eligible", "reason": reason},
            )
            db.commit()
            return None

        attempt_count = chosen.attempt_count + 1
        if crawl_job is None:
            crawl_job = self._ensure_active_crawl_job(db, crawl_job_id=None, now=now)
        frontier_state = self._ensure_runtime_frontier_state(db, chosen, now=now)
        if frontier_state is not None:
            self._mark_frontier_selected(frontier_state, now=now)
        self._claim_host_budget_capacity(host_budget_state)
        lease = self._claim_frontier_lease(chosen, now=now)
        db.add(lease)
        self._flush_if_possible(db)
        attempt = self._record_frontier_attempt(
            db,
            crawl_job=crawl_job,
            item=chosen,
            frontier_state=frontier_state,
            lease=lease,
            host_budget_state=host_budget_state,
            now=now,
        )
        self._flush_if_possible(db)

        chosen.url.last_attempted_at = now
        db.commit()

        try:
            result = self.script_execution.execute_url(db, url=chosen.url.original_url, url_id=chosen.url.id)
        except TrialExecutionError as exc:
            payload = {
                "status": "trial_failed",
                "package_id": exc.package_id,
                "trial_run_id": exc.trial_run_id,
                "error_kind": exc.error_kind,
                "reason": exc.reason,
            }
            self._record_decision_audit(
                db,
                decision_kind="run_next",
                projected=projected,
                selected=chosen,
                status="trial_failed",
                reason=exc.reason,
                result=payload,
            )
            self._finish_frontier_attempt(
                attempt,
                status="trial_failed",
                result=payload,
                error_kind=exc.error_kind,
                error_message=exc.reason,
            )
            self._release_host_budget_capacity(host_budget_state)
            self._finish_frontier_lease(lease, status="failed", result=payload)
            db.commit()
            return payload
        except Exception as exc:
            payload = {"status": "failed", "error_kind": type(exc).__name__, "error": str(exc)}
            chosen.url.consecutive_failures += 1
            chosen.url.last_error_kind = type(exc).__name__
            if frontier_state is not None:
                self._mark_frontier_failure(frontier_state, now=now)
            self._record_domain_failure(chosen.apex_domain, attempt_count=attempt_count, now=now)
            before_budget = self._host_budget_state_snapshot(host_budget_state)
            self._mark_host_budget_failure(host_budget_state, chosen.apex_domain, now=now)
            self._release_host_budget_capacity(host_budget_state)
            after_budget = self._host_budget_state_snapshot(host_budget_state)
            self._record_decision_audit(
                db,
                decision_kind="run_next",
                projected=projected,
                selected=chosen,
                status="failed",
                reason=type(exc).__name__,
                result=payload,
            )
            self._finish_frontier_attempt(
                attempt,
                status="failed",
                result=payload,
                error_kind=type(exc).__name__,
                error_message=str(exc),
            )
            self._record_frontier_learning_event(
                db,
                event_type="frontier_attempt_failure",
                item=chosen,
                frontier_state=frontier_state,
                attempt=attempt,
                crawl_job=crawl_job,
                host_budget_state=host_budget_state,
                before_json={"host_budget": before_budget},
                after_json={"host_budget": after_budget},
                evidence_json={"result": payload},
                effective_at=now,
            )
            self._finish_frontier_lease(lease, status="failed", result=payload)
            db.commit()
            raise

        if isinstance(result, TrialBlockedResult):
            payload = {
                "status": "blocked_trial_quota",
                "package_id": result.package_id,
                "trial_run_id": result.trial_run_id,
                "blocked_url_id": result.blocked_url_id,
                "reason": result.reason,
            }
            self._record_decision_audit(
                db,
                decision_kind="run_next",
                projected=projected,
                selected=chosen,
                status="blocked_trial_quota",
                reason=result.reason,
                result=payload,
            )
            self._finish_frontier_attempt(attempt, status="blocked_trial_quota", result=payload)
            self._release_host_budget_capacity(host_budget_state)
            self._finish_frontier_lease(lease, status="blocked", result=payload)
            db.commit()
            return payload

        if isinstance(result, TrialCapturedResult):
            payload = {
                "status": result.status,
                "package_id": result.package_id,
                "trial_run_id": result.trial_run_id,
            }
            self._record_decision_audit(
                db,
                decision_kind="run_next",
                projected=projected,
                selected=chosen,
                status=result.status,
                reason="selected",
                result=payload,
            )
            self._finish_frontier_attempt(attempt, status=result.status, result=payload)
            self._release_host_budget_capacity(host_budget_state)
            self._finish_frontier_lease(lease, status="completed", result=payload)
            db.commit()
            return payload

        if result.is_trial:
            payload = {
                "status": "trial_captured",
                "capture_id": result.capture_id,
                "capture_kind": result.capture_kind,
                "script_id": result.script_id,
                "script_path": result.script_path,
                "trial_run_id": result.trial_run_id,
            }
            self._record_decision_audit(
                db,
                decision_kind="run_next",
                projected=projected,
                selected=chosen,
                status="trial_captured",
                reason="selected",
                result=payload,
            )
            self._finish_frontier_attempt(attempt, status="trial_captured", result=payload)
            self._release_host_budget_capacity(host_budget_state)
            self._finish_frontier_lease(lease, status="completed", result=payload)
            db.commit()
            return payload

        chosen.url.last_success_at = now
        chosen.url.last_capture_id = result.capture_id
        chosen.url.last_http_status = None
        chosen.url.last_error_kind = None
        chosen.url.consecutive_failures = 0
        if frontier_state is not None:
            self._mark_frontier_success(frontier_state, now=now)
        self._record_domain_success(chosen.apex_domain, now=now)
        before_budget = self._host_budget_state_snapshot(host_budget_state)
        self._mark_host_budget_success(host_budget_state, chosen.apex_domain, now=now)
        self._release_host_budget_capacity(host_budget_state)
        after_budget = self._host_budget_state_snapshot(host_budget_state)
        payload = {
            "capture_id": result.capture_id,
            "capture_kind": result.capture_kind,
            "script_id": result.script_id,
            "script_path": result.script_path,
        }
        self._record_decision_audit(
            db,
            decision_kind="run_next",
            projected=projected,
            selected=chosen,
            status="captured",
            reason="selected",
            result=payload,
        )
        self._finish_frontier_attempt(attempt, status="captured", result=payload)
        self._record_frontier_learning_event(
            db,
            event_type="frontier_attempt_success",
            item=chosen,
            frontier_state=frontier_state,
            attempt=attempt,
            crawl_job=crawl_job,
            host_budget_state=host_budget_state,
            before_json={"host_budget": before_budget},
            after_json={"host_budget": after_budget},
            evidence_json={"result": payload},
            effective_at=now,
        )
        self._finish_frontier_lease(lease, status="completed", result=payload)
        db.commit()

        return payload

    def _candidate_rows(self, db: Session) -> list[object]:
        return (
            db.query(Url, FullDomain, ApexDomain, TopicFrontierState)
            .join(FullDomain, FullDomain.id == Url.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .outerjoin(TopicFrontierState, TopicFrontierState.url_id == Url.id)
            .filter(Url.is_deleted.is_(False))
            .order_by(Url.id.asc())
            .all()
        )

    def _recent_domain_attempt_info(
        self,
        rows: list[_FrontierRow],
        *,
        now: datetime,
    ) -> dict[int, tuple[int, datetime | None]]:
        info: dict[int, tuple[int, datetime | None]] = {}
        for row in rows:
            url_row = row.url
            apex_domain = row.apex_domain
            if url_row.last_attempted_at is None:
                continue
            if now - url_row.last_attempted_at > _DOMAIN_QUOTA_WINDOW:
                continue
            count, oldest = info.get(apex_domain.id, (0, None))
            if oldest is None or url_row.last_attempted_at < oldest:
                oldest = url_row.last_attempted_at
            info[apex_domain.id] = (count + 1, oldest)
        return info

    def _domain_is_over_quota(self, *, recent_domain_attempt_count: int) -> bool:
        return recent_domain_attempt_count >= _DOMAIN_QUOTA_LIMIT

    def _domain_next_eligible_at(
        self,
        *,
        cooldown_until: datetime | None,
        over_quota: bool,
        oldest_attempt_in_window: datetime | None,
        now: datetime,
    ) -> datetime | None:
        if not over_quota and (cooldown_until is None or cooldown_until <= now):
            return None
        candidates: list[datetime] = []
        if cooldown_until is not None and cooldown_until > now:
            candidates.append(cooldown_until)
        if over_quota and oldest_attempt_in_window is not None:
            candidates.append(oldest_attempt_in_window + _DOMAIN_QUOTA_WINDOW)
        return max(candidates) if candidates else None

    def _build_projection(
        self,
        url_row: Url,
        full_domain: FullDomain,
        apex_domain: ApexDomain,
        *,
        frontier_state: TopicFrontierState | None = None,
        now: datetime,
        recent_domain_attempt_count: int,
        oldest_attempt_in_window: datetime | None,
        branch_yield_by_host: dict[str, int] | None = None,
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
        over_quota = self._domain_is_over_quota(recent_domain_attempt_count=recent_domain_attempt_count)
        if over_quota:
            reason_tags = tuple(dict.fromkeys((*hints.reason_tags, "domain-quota-window")))
            hints = PathHeuristicHints(
                path_class=getattr(hints, "path_class", "other"),
                priority_hint=hints.priority_hint,
                revisit_hint=getattr(hints, "revisit_hint", "normal"),
                suppression_hint="domain-quota-window",
                should_render_hint=hints.should_render_hint,
                reason_tags=reason_tags,
            )
        domain_policy_suppression = _domain_policy_suppression(apex_domain)
        if domain_policy_suppression is not None:
            reason_tags = tuple(dict.fromkeys((*hints.reason_tags, domain_policy_suppression)))
            hints = PathHeuristicHints(
                path_class=getattr(hints, "path_class", "other"),
                priority_hint=hints.priority_hint,
                revisit_hint=getattr(hints, "revisit_hint", "normal"),
                suppression_hint=domain_policy_suppression,
                should_render_hint=hints.should_render_hint,
                reason_tags=reason_tags,
            )
        hard_suppression = domain_policy_suppression or ("domain-quota-window" if over_quota else None)
        persisted_suppression = frontier_state.suppression_reason if frontier_state is not None else None
        if frontier_state is not None:
            extra_reasons = tuple(reason for reason in (hard_suppression, persisted_suppression) if reason is not None)
            reason_tags = tuple(dict.fromkeys((*hints.reason_tags, *extra_reasons)))
            hints = PathHeuristicHints(
                path_class=getattr(hints, "path_class", "other"),
                priority_hint=frontier_state.priority_score,
                revisit_hint=getattr(hints, "revisit_hint", "normal"),
                suppression_hint=hard_suppression or persisted_suppression,
                should_render_hint=hints.should_render_hint,
                reason_tags=reason_tags,
            )
        eligible_by_domain = (
            domain_policy_suppression is None
            and not over_quota
            and (apex_domain.cooldown_until is None or apex_domain.cooldown_until <= now)
        )
        next_eligible = None
        if domain_policy_suppression is None:
            next_eligible = self._domain_next_eligible_at(
                cooldown_until=apex_domain.cooldown_until,
                over_quota=over_quota,
                oldest_attempt_in_window=oldest_attempt_in_window,
                now=now,
            )
        frontier_next_eligible = self._frontier_next_eligible_at(frontier_state, now=now)
        if frontier_next_eligible is not None:
            next_eligible = max(
                candidate for candidate in (next_eligible, frontier_next_eligible) if candidate is not None
            )
        status = self._projected_status(latest_state, hints, eligible_by_domain)
        if frontier_state is not None and hard_suppression is None:
            status = frontier_state.crawl_status
        if frontier_next_eligible is not None and hard_suppression is None:
            status = "blocked"
        branch_yield_adjustment = self._branch_yield_adjustment(
            branch_yield_by_host or {},
            getattr(apex_domain, "apex_hostname", None),
        )
        topic_breakdown = (
            dict(frontier_state.score_breakdown_json or {}) if frontier_state is not None else None
        )
        if branch_yield_adjustment != 0:
            if topic_breakdown is None:
                topic_breakdown = {}
            topic_breakdown["branch_yield_adjustment"] = branch_yield_adjustment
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
            branch_yield_adjustment=branch_yield_adjustment,
            frontier_state=frontier_state,
        )

    def _projected_status(
        self,
        latest_state: LatestUrlState,
        hints: PathHeuristicHints,
        eligible_by_domain: bool,
    ) -> str:
        if hints.suppression_hint == "domain-quota-window":
            return "blocked"
        if hints.suppression_hint is not None:
            return "suppressed"
        if not eligible_by_domain:
            return "blocked"
        if self._is_retry_candidate(latest_state):
            return "retry"
        if self._is_revisit_candidate(latest_state):
            return "revisit"
        return "queued"

    def _projection_sort_key(self, item: RuntimeFrontierItem) -> tuple[int, int, int, int, int, int, int]:
        return (
            0 if item.eligible_by_domain else 1,
            0 if item.hints.suppression_hint is None else 1,
            -(item.topic_hit_score + item.branch_yield_adjustment),
            -item.topic_uncertainty_score,
            -item.hints.priority_hint,
            -int(item.hints.should_render_hint),
            item.frontier_id,
        )

    def _branch_yield_by_host(
        self,
        db: Session,
        scorer_version: str = TOPIC_LINK_SCORER_VERSION,
    ) -> dict[str, int]:
        try:
            rows = (
                db.query(BranchYieldMetric)
                .filter(
                    BranchYieldMetric.scope_type == "host",
                    BranchYieldMetric.scorer_version == scorer_version,
                )
                .order_by(BranchYieldMetric.yield_score.desc())
                .limit(1000)
                .all()
            )
            return {row.scope_key: row.yield_score for row in rows}
        except (AttributeError, TypeError):
            return {}

    def _branch_yield_adjustment(self, branch_yield_by_host: dict[str, int], host_key: str | None) -> int:
        if host_key is None:
            return 0
        raw = branch_yield_by_host.get(host_key, 0)
        return max(-10, min(10, round(raw / 8)))

    def _is_executable_projection(self, item: RuntimeFrontierItem) -> bool:
        return (
            item.eligible_by_domain
            and item.next_eligible_at is None
            and item.status in {"queued", "retry", "revisit"}
            and item.hints.suppression_hint is None
        )

    def _serialize_decision_item(self, item: RuntimeFrontierItem) -> dict[str, object]:
        return {
            "frontier_id": item.frontier_id,
            "url_id": item.url.id,
            "url": item.url.original_url,
            "status": item.status,
            "suggested_priority": item.hints.priority_hint,
            "reason": ",".join(item.hints.reason_tags) if item.hints.reason_tags else None,
            "should_render": item.hints.should_render_hint,
            "suppression_hint": item.hints.suppression_hint,
            "next_eligible_at": item.next_eligible_at.isoformat() if item.next_eligible_at else None,
            "attempt_count": item.attempt_count,
            "topic_hit_score": getattr(item, "topic_hit_score", 0),
            "topic_uncertainty_score": getattr(item, "topic_uncertainty_score", 100),
            "topic_breakdown": getattr(item, "topic_breakdown", None) or {},
        }

    def _earliest_next_eligible_at(self, items: list[RuntimeFrontierItem]) -> str | None:
        next_times = [item.next_eligible_at for item in items if item.next_eligible_at is not None]
        if not next_times:
            return None
        return min(next_times).isoformat()

    def _record_decision_audit(
        self,
        db: Session,
        *,
        decision_kind: str,
        projected: list[RuntimeFrontierItem],
        selected: RuntimeFrontierItem | None,
        status: str,
        reason: str | None,
        result: dict[str, object],
    ) -> None:
        db.add(
            FrontierDecisionAudit(
                decision_kind=decision_kind,
                status=status,
                reason=reason,
                selected_url_id=selected.url.id if selected is not None else None,
                selected_url=selected.url.original_url if selected is not None else None,
                selected_status=selected.status if selected is not None else None,
                decision_json={
                    "selected": self._serialize_decision_item(selected) if selected is not None else None,
                    "next_eligible_at": self._earliest_next_eligible_at(projected),
                },
                counts_json=self._frontier_counts(projected),
                result_json=result,
            )
        )

    def _ensure_active_crawl_job(
        self,
        db: Session,
        *,
        crawl_job_id: int | None,
        now: datetime,
    ) -> CrawlJob:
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
            frontier_strategy="single-topic-best-first",
            started_at=now,
        )
        db.add(job)
        self._flush_if_possible(db)
        return job

    def _get_crawl_job(self, db: Session, crawl_job_id: int) -> CrawlJob | None:
        job = db.query(CrawlJob).filter(CrawlJob.id == crawl_job_id).one_or_none()
        return job if isinstance(job, CrawlJob) else None

    def _record_frontier_attempt(
        self,
        db: Session,
        *,
        crawl_job: CrawlJob,
        item: RuntimeFrontierItem,
        frontier_state: TopicFrontierState | None,
        lease: FrontierLease,
        host_budget_state: HostBudgetState,
        now: datetime,
    ) -> FrontierAttempt:
        attempt = FrontierAttempt(
            crawl_job_id=crawl_job.id,
            url_id=item.url.id,
            topic_frontier_state_id=frontier_state.id if frontier_state is not None else None,
            frontier_lease_id=lease.id,
            status="selected",
            selected_priority=item.hints.priority_hint,
            selected_topic_score=item.topic_hit_score,
            selected_uncertainty_score=item.topic_uncertainty_score,
            selected_frontier_status=item.status,
            decision_reason=",".join(item.hints.reason_tags) if item.hints.reason_tags else None,
            host_budget_snapshot_json=self._host_budget_snapshot(item, host_budget_state=host_budget_state),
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

    def _ensure_host_budget_state(self, db: Session, apex_domain: ApexDomain) -> HostBudgetState:
        state: object | None = None
        try:
            state = (
                db.query(HostBudgetState)
                .filter(HostBudgetState.apex_domain_id == apex_domain.id)
                .one_or_none()
            )
        except Exception:
            state = None
        if isinstance(state, HostBudgetState):
            return state
        state = HostBudgetState(
            apex_domain_id=apex_domain.id,
            host_key=apex_domain.apex_hostname,
            status=str(getattr(apex_domain, "status", "active") or "active"),
            cooldown_until=apex_domain.cooldown_until,
            recent_success_count=getattr(apex_domain, "success_count", 0) or 0,
            recent_failure_count=getattr(apex_domain, "failure_count", 0) or 0,
            crawl_count=getattr(apex_domain, "crawl_count", 0) or 0,
            in_flight_count=0,
            allowed_concurrency=1,
        )
        db.add(state)
        self._flush_if_possible(db)
        return state

    def _mark_host_budget_success(
        self,
        state: HostBudgetState,
        apex_domain: ApexDomain,
        *,
        now: datetime,
    ) -> None:
        state.status = str(getattr(apex_domain, "status", "active") or "active")
        state.cooldown_until = apex_domain.cooldown_until
        state.crawl_count = (state.crawl_count or 0) + 1
        state.recent_success_count = (state.recent_success_count or 0) + 1
        state.last_success_at = now
        state.last_policy_update_source = "frontier_success"

    def _mark_host_budget_failure(
        self,
        state: HostBudgetState,
        apex_domain: ApexDomain,
        *,
        now: datetime,
    ) -> None:
        state.status = str(getattr(apex_domain, "status", "active") or "active")
        state.cooldown_until = apex_domain.cooldown_until
        state.crawl_count = (state.crawl_count or 0) + 1
        state.recent_failure_count = (state.recent_failure_count or 0) + 1
        state.last_failure_at = now
        state.last_policy_update_source = "frontier_failure"

    def _host_budget_has_capacity(self, state: HostBudgetState) -> bool:
        allowed = max(1, state.allowed_concurrency or 1)
        return (state.in_flight_count or 0) < allowed

    def _claim_host_budget_capacity(self, state: HostBudgetState) -> None:
        state.in_flight_count = (state.in_flight_count or 0) + 1

    def _release_host_budget_capacity(self, state: HostBudgetState) -> None:
        state.in_flight_count = max(0, (state.in_flight_count or 0) - 1)

    def _host_budget_snapshot(
        self,
        item: RuntimeFrontierItem,
        *,
        host_budget_state: HostBudgetState,
    ) -> dict[str, object]:
        cooldown_until = item.apex_domain.cooldown_until
        return {
            "host_budget_state_id": host_budget_state.id,
            "apex_domain_id": item.apex_domain.id,
            "apex_hostname": item.apex_domain.apex_hostname,
            "status": str(getattr(item.apex_domain, "status", "active") or "active"),
            "cooldown_until": cooldown_until.isoformat() if cooldown_until is not None else None,
            "eligible_by_domain": item.eligible_by_domain,
            "next_eligible_at": item.next_eligible_at.isoformat() if item.next_eligible_at is not None else None,
            "in_flight_count": host_budget_state.in_flight_count,
            "allowed_concurrency": host_budget_state.allowed_concurrency,
        }

    def _host_budget_state_snapshot(self, state: HostBudgetState) -> dict[str, object]:
        cooldown_until = state.cooldown_until
        return {
            "host_budget_state_id": state.id,
            "apex_domain_id": state.apex_domain_id,
            "host_key": state.host_key,
            "status": state.status,
            "cooldown_until": cooldown_until.isoformat() if cooldown_until is not None else None,
            "crawl_count": state.crawl_count,
            "recent_success_count": state.recent_success_count,
            "recent_failure_count": state.recent_failure_count,
            "in_flight_count": state.in_flight_count,
            "allowed_concurrency": state.allowed_concurrency,
            "last_policy_update_source": state.last_policy_update_source,
        }

    def _record_frontier_learning_event(
        self,
        db: Session,
        *,
        event_type: str,
        item: RuntimeFrontierItem,
        frontier_state: TopicFrontierState | None,
        attempt: FrontierAttempt,
        crawl_job: CrawlJob,
        host_budget_state: HostBudgetState,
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
                host_budget_state_id=host_budget_state.id,
                effective_at=effective_at,
                before_json=before_json,
                after_json=after_json,
                evidence_json=evidence_json,
            )
        )

    def _flush_if_possible(self, db: Session) -> None:
        flush = getattr(db, "flush", None)
        if callable(flush):
            flush()

    def _claim_frontier_lease(self, item: RuntimeFrontierItem, *, now: datetime) -> FrontierLease:
        return FrontierLease(
            url_id=item.url.id,
            url=item.url.original_url,
            lease_token=uuid4().hex,
            status="claimed",
            expires_at=now + _FRONTIER_LEASE_TTL,
        )

    def _finish_frontier_lease(
        self,
        lease: FrontierLease,
        *,
        status: str,
        result: dict[str, object],
    ) -> None:
        lease.status = status
        lease.finished_at = datetime.now(UTC)
        lease.result_json = result

    def expire_stale_leases(
        self,
        db: Session,
        *,
        now: datetime | None = None,
        limit: int = 100,
    ) -> list[FrontierLease]:
        now = now or datetime.now(UTC)
        leases = (
            db.query(FrontierLease)
            .filter(FrontierLease.status == "claimed", FrontierLease.expires_at <= now)
            .order_by(FrontierLease.expires_at.asc(), FrontierLease.id.asc())
            .limit(limit)
            .all()
        )
        result = {
            "status": "expired",
            "reason": "lease_expired",
            "expired_at": now.isoformat(),
        }
        for lease in leases:
            lease.status = "expired"
            lease.finished_at = now
            lease.result_json = result
            self._expire_attempts_for_stale_lease(db, lease, result=result, now=now)
        db.commit()
        return leases

    def _expire_attempts_for_stale_lease(
        self,
        db: Session,
        lease: FrontierLease,
        *,
        result: dict[str, object],
        now: datetime,
    ) -> None:
        attempts = (
            db.query(FrontierAttempt)
            .filter(FrontierAttempt.frontier_lease_id == lease.id, FrontierAttempt.status == "selected")
            .all()
        )
        for attempt in attempts:
            attempt.status = "expired"
            attempt.finished_at = now
            attempt.result_json = result
            self._release_host_budget_from_attempt_snapshot(db, attempt)

    def _release_host_budget_from_attempt_snapshot(self, db: Session, attempt: FrontierAttempt) -> None:
        snapshot = attempt.host_budget_snapshot_json if isinstance(attempt.host_budget_snapshot_json, dict) else {}
        host_budget_state_id = snapshot.get("host_budget_state_id")
        if host_budget_state_id is None:
            return
        state = db.query(HostBudgetState).filter(HostBudgetState.id == host_budget_state_id).one_or_none()
        if not isinstance(state, HostBudgetState):
            return
        self._release_host_budget_capacity(state)
        state.last_policy_update_source = "lease_reclaim"

    def _frontier_counts(self, items: list[RuntimeFrontierItem]) -> dict[str, int]:
        return {
            "total": len(items),
            "eligible": sum(1 for item in items if self._is_executable_projection(item)),
            "blocked": sum(1 for item in items if item.status == "blocked"),
            "suppressed": sum(1 for item in items if item.status == "suppressed"),
        }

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
        return _FrontierRow(
            url=url_row,
            full_domain=full_domain,
            apex_domain=apex_domain,
            frontier_state=frontier_state,
        )

    def _frontier_next_eligible_at(
        self,
        state: TopicFrontierState | None,
        *,
        now: datetime,
    ) -> datetime | None:
        if state is None:
            return None
        if state.crawl_status == "retry" and state.retry_after is not None and state.retry_after > now:
            return state.retry_after
        if state.crawl_status == "revisit" and state.revisit_after is not None and state.revisit_after > now:
            return state.revisit_after
        return None

    def _ensure_runtime_frontier_state(
        self,
        db: Session,
        item: RuntimeFrontierItem,
        *,
        now: datetime,
    ) -> TopicFrontierState | None:
        if item.frontier_state is not None:
            return item.frontier_state
        try:
            state = db.query(TopicFrontierState).filter(TopicFrontierState.url_id == item.url.id).one_or_none()
        except Exception:
            return None
        if state is not None:
            return state if isinstance(state, TopicFrontierState) else None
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
        item.frontier_state = state
        return state

    def _mark_frontier_selected(self, state: TopicFrontierState, *, now: datetime) -> None:
        state.last_selected_at = now
        state.selected_count = (state.selected_count or 0) + 1

    def _mark_frontier_success(self, state: TopicFrontierState, *, now: datetime) -> None:
        state.success_count = (state.success_count or 0) + 1
        state.crawl_status = "revisit"
        state.retry_after = None
        state.revisit_after = now + _FRONTIER_REVISIT_DELAY

    def _mark_frontier_failure(self, state: TopicFrontierState, *, now: datetime) -> None:
        state.failure_count = (state.failure_count or 0) + 1
        state.crawl_status = "retry"
        state.retry_after = now + _FRONTIER_RETRY_DELAY
        state.revisit_after = None

    def _dedupe_projected_items(
        self,
        items: list[RuntimeFrontierItem],
        *,
        include_suppressed: bool,
    ) -> list[RuntimeFrontierItem]:
        deduped: list[RuntimeFrontierItem] = []
        seen_keys: set[str] = set()
        for item in items:
            canonical_key = _canonical_frontier_key(item.url.original_url)
            if canonical_key in seen_keys:
                if include_suppressed:
                    deduped.append(
                        RuntimeFrontierItem(
                            frontier_id=item.frontier_id,
                            url=item.url,
                            full_domain=item.full_domain,
                            apex_domain=item.apex_domain,
                            hints=PathHeuristicHints(
                                path_class=getattr(item.hints, "path_class", "other"),
                                priority_hint=item.hints.priority_hint,
                                revisit_hint=getattr(item.hints, "revisit_hint", "normal"),
                                suppression_hint="duplicate-canonical-url",
                                should_render_hint=item.hints.should_render_hint,
                                reason_tags=tuple(
                                    dict.fromkeys((*item.hints.reason_tags, "duplicate-canonical-url"))
                                ),
                            ),
                            status="suppressed",
                            eligible_by_domain=False,
                            next_eligible_at=item.next_eligible_at,
                            attempt_count=item.attempt_count,
                            topic_hit_score=item.topic_hit_score,
                            topic_uncertainty_score=item.topic_uncertainty_score,
                            topic_breakdown=item.topic_breakdown,
                            branch_yield_adjustment=item.branch_yield_adjustment,
                            frontier_state=item.frontier_state,
                        )
                    )
                continue
            seen_keys.add(canonical_key)
            deduped.append(item)
        return deduped


def _canonical_frontier_key(url: str) -> str:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    hostname = (parts.hostname or "").lower()
    port = parts.port
    netloc = hostname
    if port is not None and not _is_default_port(scheme, port):
        netloc = f"{netloc}:{port}"
    path = parts.path or "/"
    if path != "/":
        path = path.rstrip("/") or "/"
    query_items = [
        (key.lower(), value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in {"fbclid", "gclid", "dclid"}
    ]
    query = urlencode(sorted(query_items))
    return urlunsplit((scheme, netloc, path, query, ""))


def _is_default_port(scheme: str, port: int) -> bool:
    return (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
