"""Read models for the operator overview use case."""

from __future__ import annotations

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from aichiver.db.models import ApexDomain, SiteAiPackage

SITE_AI_PACKAGE_ROW_LIMIT = 8


def site_ai_package_rows(db: Session) -> list[dict[str, object]]:
    """List the newest packages with their apex bindings, for display only.

    Package scale counts live in the shared display-counts read model; this
    query only shapes the rows the overview page renders.
    """

    rows = (
        db.query(
            SiteAiPackage,
            func.count(ApexDomain.id)
            .filter(ApexDomain.site_ai_package_id == SiteAiPackage.id)
            .label("current_binding_count"),
            func.count(ApexDomain.id)
            .filter(ApexDomain.pending_site_ai_package_id == SiteAiPackage.id)
            .label("pending_binding_count"),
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
        .limit(SITE_AI_PACKAGE_ROW_LIMIT)
        .all()
    )
    return [
        {
            "id": package.id,
            "status": "active" if package.is_active else "updating",
            "current_binding_count": int(current_count or 0),
            "pending_binding_count": int(pending_count or 0),
        }
        for package, current_count, pending_count in rows
    ]


__all__ = ["SITE_AI_PACKAGE_ROW_LIMIT", "site_ai_package_rows"]
