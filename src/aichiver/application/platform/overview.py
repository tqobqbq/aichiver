"""Read models for the operator overview use case."""

from __future__ import annotations

from sqlalchemy.orm import Session

from aichiver.db.models import ApexDomain, GetUrl, GetUrlState, SiteAiPackage
from aichiver.time import unix_seconds


def frontier_queue_summary(db: Session) -> dict[str, object]:
    total = db.query(GetUrl).count()
    suppressed = (
        db.query(GetUrlState)
        .filter(GetUrlState.suppression_reason.is_not(None))
        .count()
    )
    failed = (
        db.query(GetUrlState)
        .filter(GetUrlState.last_processing_error_kind.is_not(None))
        .count()
    )
    return {
        "total": total,
        "eligible": total - suppressed,
        "suppressed": suppressed,
        "failed": failed,
    }


def site_ai_operator_summary(db: Session) -> dict[str, object]:
    rows = db.query(SiteAiPackage).order_by(SiteAiPackage.id.desc()).limit(12).all()
    status_counts: dict[str, int] = {}
    for row in rows:
        status = site_ai_package_status(row)
        status_counts[status] = status_counts.get(status, 0) + 1
    return {
        "total": len(rows),
        "status_counts": dict(sorted(status_counts.items())),
        "packages": [
            {
                "id": row.id,
                "status": site_ai_package_status(row),
                "current_binding_count": (
                    db.query(ApexDomain)
                    .filter(ApexDomain.site_ai_package_id == row.id)
                    .count()
                ),
                "pending_binding_count": (
                    db.query(ApexDomain)
                    .filter(ApexDomain.pending_site_ai_package_id == row.id)
                    .count()
                ),
                "updated_at": unix_seconds(row.updated_at),
            }
            for row in rows[:8]
        ],
    }


def site_ai_package_status(row: SiteAiPackage) -> str:
    return "active" if row.is_active else "updating"


__all__ = [
    "frontier_queue_summary",
    "site_ai_operator_summary",
    "site_ai_package_status",
]
