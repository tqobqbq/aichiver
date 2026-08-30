"""Read models for the operator overview use case."""

from __future__ import annotations

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from aichiver.db.models import ApexDomain, GetUrl, GetUrlState, SiteAiPackage


def frontier_queue_summary(db: Session) -> dict[str, object]:
    total, suppressed, failed = (
        db.query(
            func.count(GetUrl.id),
            func.count(GetUrlState.url_id).filter(
                GetUrlState.suppression_reason.is_not(None)
            ),
            func.count(GetUrlState.url_id).filter(
                GetUrlState.last_processing_error_kind.is_not(None)
            ),
        )
        .select_from(GetUrl)
        .outerjoin(GetUrlState, GetUrlState.url_id == GetUrl.id)
        .one()
    )
    total = int(total or 0)
    suppressed = int(suppressed or 0)
    failed = int(failed or 0)
    return {
        "total": total,
        "eligible": total - suppressed,
        "suppressed": suppressed,
        "failed": failed,
    }


def site_ai_operator_summary(db: Session) -> dict[str, object]:
    rows = (
        db.query(
            SiteAiPackage,
            func.count(ApexDomain.id)
            .filter(ApexDomain.site_ai_package_id == SiteAiPackage.id)
            .label("current_binding_count"),
            func.count(ApexDomain.id)
            .filter(ApexDomain.pending_site_ai_package_id == SiteAiPackage.id)
            .label("pending_binding_count"),
            func.count().over().label("package_count"),
            func.count()
            .filter(SiteAiPackage.is_active.is_(True))
            .over()
            .label("active_package_count"),
            func.count()
            .filter(SiteAiPackage.is_active.is_(False))
            .over()
            .label("updating_package_count"),
        )
        .outerjoin(
            ApexDomain,
            or_(
                ApexDomain.site_ai_package_id == SiteAiPackage.id,
                ApexDomain.pending_site_ai_package_id == SiteAiPackage.id,
            ),
        )
        .group_by(SiteAiPackage.id)
        .order_by(SiteAiPackage.id.desc())
        .limit(8)
        .all()
    )
    if rows:
        total = int(rows[0][3] or 0)
        status_counts = {
            status: count
            for status, count in (
                ("active", int(rows[0][4] or 0)),
                ("updating", int(rows[0][5] or 0)),
            )
            if count
        }
    else:
        total = 0
        status_counts = {}
    return {
        "total": total,
        "status_counts": status_counts,
        "packages": [
            {
                "id": package.id,
                "status": site_ai_package_status(package),
                "current_binding_count": int(current_count or 0),
                "pending_binding_count": int(pending_count or 0),
            }
            for package, current_count, pending_count, *_counts in rows
        ],
    }


def site_ai_package_status(row: SiteAiPackage) -> str:
    return "active" if row.is_active else "updating"


__all__ = [
    "frontier_queue_summary",
    "site_ai_operator_summary",
    "site_ai_package_status",
]
