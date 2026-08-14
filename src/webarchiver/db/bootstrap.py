from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.db.concurrency import add_or_get_on_conflict
from webarchiver.db.models import SiteAiPackage


DEFAULT_SITE_AI_PACKAGE_ID = 0


def ensure_default_site_ai_package(db: Session) -> SiteAiPackage:
    """Create the immutable default routing identity, or verify it is healthy."""

    def lookup() -> SiteAiPackage | None:
        return db.get(SiteAiPackage, DEFAULT_SITE_AI_PACKAGE_ID)

    row = lookup()
    if row is None:
        row = add_or_get_on_conflict(
            db,
            SiteAiPackage(id=DEFAULT_SITE_AI_PACKAGE_ID, is_active=True),
            lookup,
        )
    if row.is_active is not True:
        raise RuntimeError("default site AI package 0 must exist with status active")
    return row


def bootstrap_database(db: Session) -> dict[str, int]:
    """Atomically seed required rows after the fresh baseline is installed."""

    try:
        default_package = ensure_default_site_ai_package(db)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {
        "default_package_id": int(default_package.id),
    }


__all__ = [
    "DEFAULT_SITE_AI_PACKAGE_ID",
    "bootstrap_database",
    "ensure_default_site_ai_package",
]
