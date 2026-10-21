"""Read models for the operator overview use case."""
from sqlalchemy.orm import Session
from aichiver.packages.console.queries import list_package_records

SITE_AI_PACKAGE_ROW_LIMIT = 8


def site_ai_package_rows(db: Session) -> list[dict[str, object]]:
    return [
        {"id": record.row.id, "status": record.state,
         "current_binding_count": record.current_count, "pending_binding_count": record.pending_count}
        for record in list_package_records(db, status=None, before_id=None, limit=SITE_AI_PACKAGE_ROW_LIMIT).rows
    ]


__all__ = ["SITE_AI_PACKAGE_ROW_LIMIT", "site_ai_package_rows"]
