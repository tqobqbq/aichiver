from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from webarchiver.db.models import ApexDomain, FullDomain, Url
from webarchiver.domain_stats import record_domain_failure, record_domain_success
from webarchiver.scheduler.path_heuristics import (
    LatestUrlState,
    PathHeuristicHints,
    evaluate_path_heuristics,
    is_retry_candidate,
    is_revisit_candidate,
)
from webarchiver.script_service import ScriptExecutionService, TrialBlockedResult, TrialCapturedResult, TrialExecutionError

_DOMAIN_QUOTA_WINDOW = timedelta(minutes=5)
_DOMAIN_QUOTA_LIMIT = 2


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


class FrontierRunner:
    def __init__(self) -> None:
        self.script_execution = ScriptExecutionService()

    def project_frontier(
        self,
        db: Session,
        *,
        limit: int | None = 500,
        include_suppressed: bool = False,
    ) -> list[RuntimeFrontierItem]:
        now = datetime.now(UTC)
        rows = self._candidate_rows(db)
        attempt_info = self._recent_domain_attempt_info(rows, now=now)
        projected = [
            item
            for item in (
                self._build_projection(
                    url_row,
                    full_domain,
                    apex_domain,
                    now=now,
                    recent_domain_attempt_count=attempt_info.get(apex_domain.id, (0, None))[0],
                    oldest_attempt_in_window=attempt_info.get(apex_domain.id, (0, None))[1],
                )
                for url_row, full_domain, apex_domain in rows
            )
            if include_suppressed or item.status != "suppressed"
        ]
        projected.sort(key=self._projection_sort_key)
        return projected[:limit] if limit is not None else projected

    def get_frontier_item(self, db: Session, frontier_id: int) -> RuntimeFrontierItem | None:
        now = datetime.now(UTC)
        all_rows = self._candidate_rows(db)
        attempt_info = self._recent_domain_attempt_info(all_rows, now=now)
        row = (
            db.query(Url, FullDomain, ApexDomain)
            .join(FullDomain, FullDomain.id == Url.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .filter(Url.id == frontier_id, Url.is_deleted.is_(False))
            .one_or_none()
        )
        if row is None:
            return None
        url_row, full_domain, apex_domain = row
        count, oldest = attempt_info.get(apex_domain.id, (0, None))
        return self._build_projection(
            url_row,
            full_domain,
            apex_domain,
            now=now,
            recent_domain_attempt_count=count,
            oldest_attempt_in_window=oldest,
        )

    def run_next(self, db: Session) -> dict[str, object] | None:
        projected = self.project_frontier(db, limit=100, include_suppressed=False)
        chosen = next((item for item in projected if item.eligible_by_domain), None)
        if chosen is None:
            return None

        now = datetime.now(UTC)
        attempt_count = chosen.attempt_count + 1

        chosen.url.last_attempted_at = now
        db.commit()

        try:
            result = self.script_execution.execute_url(db, url=chosen.url.original_url, url_id=chosen.url.id)
        except TrialExecutionError as e:
            db.commit()
            return {
                "status": "trial_failed",
                "package_id": e.package_id,
                "trial_run_id": e.trial_run_id,
                "error_kind": e.error_kind,
                "reason": e.reason,
            }
        except Exception as e:
            chosen.url.consecutive_failures += 1
            chosen.url.last_error_kind = type(e).__name__
            record_domain_failure(chosen.apex_domain, attempt_count=attempt_count, now=now)
            db.commit()
            raise

        if isinstance(result, TrialBlockedResult):
            db.commit()
            return {
                "status": "blocked_trial_quota",
                "package_id": result.package_id,
                "trial_run_id": result.trial_run_id,
                "blocked_url_id": result.blocked_url_id,
                "reason": result.reason,
            }

        if isinstance(result, TrialCapturedResult):
            db.commit()
            return {
                "status": result.status,
                "script_id": result.script_id,
                "script_path": result.script_path,
                "trial_run_id": result.trial_run_id,
            }

        if result.is_trial:
            db.commit()
            return {
                "status": "trial_captured",
                "capture_id": result.capture_id,
                "capture_kind": result.capture_kind,
                "script_id": result.script_id,
                "script_path": result.script_path,
                "trial_run_id": result.trial_run_id,
            }

        chosen.url.last_success_at = now
        chosen.url.last_capture_id = result.capture_id
        chosen.url.last_http_status = None
        chosen.url.last_error_kind = None
        chosen.url.consecutive_failures = 0
        record_domain_success(chosen.apex_domain, now=now)
        db.commit()

        return {
            "capture_id": result.capture_id,
            "capture_kind": result.capture_kind,
            "script_id": result.script_id,
            "script_path": result.script_path,
        }

    def _candidate_rows(self, db: Session) -> list[tuple[Url, FullDomain, ApexDomain]]:
        return (
            db.query(Url, FullDomain, ApexDomain)
            .join(FullDomain, FullDomain.id == Url.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .filter(Url.is_deleted.is_(False))
            .order_by(Url.id.asc())
            .all()
        )

    def _recent_domain_attempt_info(
        self,
        rows: list[tuple[Url, FullDomain, ApexDomain]],
        *,
        now: datetime,
    ) -> dict[int, tuple[int, datetime | None]]:
        info: dict[int, tuple[int, datetime | None]] = {}
        for url_row, _full_domain, apex_domain in rows:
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
        now: datetime,
        recent_domain_attempt_count: int,
        oldest_attempt_in_window: datetime | None,
    ) -> RuntimeFrontierItem:
        latest_state = LatestUrlState(
            last_attempted_at=url_row.last_attempted_at,
            last_success_at=url_row.last_success_at,
            last_capture_id=url_row.last_capture_id,
            last_http_status=url_row.last_http_status,
            last_error_kind=url_row.last_error_kind,
            consecutive_failures=url_row.consecutive_failures,
        )
        hints = evaluate_path_heuristics(url_row.original_url, latest_state=latest_state)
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
        eligible_by_domain = not over_quota and (apex_domain.cooldown_until is None or apex_domain.cooldown_until <= now)
        next_eligible = self._domain_next_eligible_at(
            cooldown_until=apex_domain.cooldown_until,
            over_quota=over_quota,
            oldest_attempt_in_window=oldest_attempt_in_window,
            now=now,
        )
        return RuntimeFrontierItem(
            frontier_id=url_row.id,
            url=url_row,
            full_domain=full_domain,
            apex_domain=apex_domain,
            hints=hints,
            status=self._projected_status(latest_state, hints, eligible_by_domain),
            eligible_by_domain=eligible_by_domain,
            next_eligible_at=next_eligible,
            attempt_count=url_row.consecutive_failures,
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
        if is_retry_candidate(latest_state):
            return "retry"
        if is_revisit_candidate(latest_state):
            return "revisit"
        return "queued"

    def _projection_sort_key(self, item: RuntimeFrontierItem) -> tuple[int, int, int, int, int]:
        return (
            0 if item.eligible_by_domain else 1,
            0 if item.hints.suppression_hint is None else 1,
            -item.hints.priority_hint,
            -int(item.hints.should_render_hint),
            item.frontier_id,
        )
