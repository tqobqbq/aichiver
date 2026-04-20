from __future__ import annotations

from collections import Counter

from sqlalchemy.orm import Session

from webarchiver.frontier_runner import FrontierRunner

_SCHEDULER_STATUSES = ("queued", "blocked", "retry", "revisit")


def build_readiness_snapshot(db: Session) -> dict[str, object]:
    projected_items = FrontierRunner().project_frontier(db, limit=500, include_suppressed=True)

    status_counts = {status: 0 for status in _SCHEDULER_STATUSES}
    suppression_counts: Counter[str] = Counter()
    active_cooldown_domains: set[int] = set()

    for item in projected_items:
        if item.status in status_counts:
            status_counts[item.status] += 1

        suppression_hint = item.hints.suppression_hint
        if suppression_hint is not None:
            suppression_counts[suppression_hint] += 1

        if not item.eligible_by_domain and item.next_eligible_at is not None:
            domain_id = getattr(item.apex_domain, "id", None)
            active_cooldown_domains.add(id(item.apex_domain) if domain_id is None else domain_id)

    scheduler = {
        "frontier_item_count": len(projected_items),
        "status_counts": status_counts,
        "suppression_counts": dict(suppression_counts),
        "cooldown_domain_count": len(active_cooldown_domains),
        "projection_available": True,
        "domain_budget_visible": True,
    }
    checks = {
        "scheduler_projection_available": scheduler["projection_available"],
        "scheduler_domain_budget_visible": scheduler["domain_budget_visible"],
        "governance_trial_surface_available": False,
        "governance_active_selection_visible": False,
        "phase2_attachment_points_documented": True,
    }

    return {
        "scheduler": scheduler,
        "governance": {},
        "readiness_summary": {
            "status": "not_ready",
            "reasons": [],
            "checks": checks,
        },
    }
