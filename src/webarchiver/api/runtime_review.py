from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from webarchiver.db.models import CrawlerScript
from webarchiver.script_runtime.helpers import get_script_trial_summary
from webarchiver.site_ai.trial_governance import package_for_script


class ReviewDashboardService:
    def get_script_trial_summary(self, db, script_id: int) -> dict[str, object]:
        return get_script_trial_summary(db, script_id)

    def build_review_dashboard(self, db, script_id: int, *, apex_domain_id: int) -> dict[str, object]:
        script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
        if script is None:
            raise LookupError("script not found")

        path = Path(script.script_path)
        source = path.read_text(encoding="utf-8") if path.exists() else None
        logic_summary = _logic_summary(source)
        trial_summary = self.get_script_trial_summary(db, script_id)
        site_ai_package = (
            package_for_script(db, apex_domain_id=apex_domain_id, script_id=script.id)
            if isinstance(db, Session)
            else None
        )
        payload = {
            "script": {
                "id": script.id,
                "script_path": script.script_path,
                "status": script.status.value,
                "is_active": script.is_active,
                "reviewed_at": script.reviewed_at.isoformat() if script.reviewed_at else None,
                "review_note": script.review_note,
            },
            "logic_summary": logic_summary,
            "trial_summary": trial_summary,
            "review_surface": {
                "has_source_file": bool(source),
                "has_specialized_bias": any(logic_summary.values()),
                "ready_for_review": trial_summary["successful_validated_trials"] > 0,
                "ready_for_ddl_enable": trial_summary["can_enable_real_ddl"],
            },
        }
        if site_ai_package is not None:
            payload["site_ai_package"] = {
                "id": site_ai_package.id,
                "status": site_ai_package.status,
                "apex_hostname": site_ai_package.apex_hostname,
                "consecutive_successes": site_ai_package.consecutive_successes,
                "rewrite_failures": site_ai_package.rewrite_failures,
                "change_plan": site_ai_package.change_plan_json or {},
            }
            payload["review_surface"]["site_ai_ready_for_review"] = site_ai_package.status == "candidate"
        return payload


def _logic_summary(source: str | None) -> dict[str, bool]:
    return {
        "thread_bias": bool(source and ("/thread/" in source or "/topic/" in source)),
        "article_bias": bool(source and ("/post/" in source or "/article/" in source)),
        "tag_bias": bool(source and "/tag/" in source),
        "archive_bias": bool(source and "/archive/" in source),
    }


__all__ = ["ReviewDashboardService"]
