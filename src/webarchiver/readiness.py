from __future__ import annotations

from sqlalchemy.orm import Session


def build_readiness_snapshot(_db: Session) -> dict[str, object]:
    section = {
        "status": "not_ready",
        "reasons": [],
        "checks": [],
    }
    return {
        "scheduler": dict(section),
        "governance": dict(section),
        "readiness_summary": dict(section),
    }
