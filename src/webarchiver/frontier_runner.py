from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from webarchiver.db.enums import FrontierStatus
from webarchiver.db.models import ApexDomain, CrawlFrontier, FullDomain, Url
from webarchiver.domain_stats import current_budget_score, item_backoff_minutes
from webarchiver.script_service import ScriptExecutionService


class FrontierRunner:
    def __init__(self) -> None:
        self.script_execution = ScriptExecutionService()

    def run_next(self, db: Session) -> dict[str, object] | None:
        now = datetime.now(UTC)
        items = (
            db.query(CrawlFrontier, Url, FullDomain, ApexDomain)
            .join(Url, Url.id == CrawlFrontier.url_id)
            .join(FullDomain, FullDomain.id == Url.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .filter(
                CrawlFrontier.status == FrontierStatus.QUEUED,
                CrawlFrontier.is_deleted.is_(False),
                ((CrawlFrontier.next_eligible_at.is_(None)) | (CrawlFrontier.next_eligible_at <= now)),
                ((ApexDomain.cooldown_until.is_(None)) | (ApexDomain.cooldown_until <= now)),
            )
            .order_by(CrawlFrontier.should_render.desc(), CrawlFrontier.suggested_priority.desc(), CrawlFrontier.id.asc())
            .limit(50)
            .all()
        )
        if not items:
            return None

        chosen_item = None
        seen_apex_domains: set[int] = set()
        for item, url_row, full_domain, apex_domain in items:
            if apex_domain.id not in seen_apex_domains:
                chosen_item = (item, url_row, apex_domain)
                break
            seen_apex_domains.add(apex_domain.id)
        if chosen_item is None:
            item, url_row, _full_domain, apex_domain = items[0]
        else:
            item, url_row, apex_domain = chosen_item

        item.status = FrontierStatus.CLAIMED
        item.attempt_count += 1
        db.commit()
        try:
            result = self.script_execution.execute_url(db, url=url_row.original_url)
        except Exception:
            item.status = FrontierStatus.FAILED
            item.next_eligible_at = now + timedelta(minutes=min(60, item_backoff_minutes(item.attempt_count)))
            apex_domain.failure_count += 1
            score = current_budget_score(apex_domain)
            apex_domain.cooldown_until = now + timedelta(
                minutes=min(60, max(3, item_backoff_minutes(item.attempt_count) + max(0, 60 - score) // 10))
            )
            db.commit()
            raise
        item.status = FrontierStatus.FETCHED
        apex_domain.success_count += 1
        score = current_budget_score(apex_domain)
        short_pause = 30 if score < 55 else 15 if score < 65 else 5
        apex_domain.cooldown_until = now + timedelta(seconds=short_pause)
        db.commit()
        return {
            "capture_id": result.capture_id,
            "capture_kind": result.capture_kind,
            "script_id": result.script_id,
            "script_path": result.script_path,
        }
