from __future__ import annotations

from sqlalchemy.orm import Session


def build_readiness_snapshot(_db: Session) -> dict[str, object]:
    return {
        "scheduler": {},
        "governance": {},
        "readiness_summary": {
            "status": "not_ready",
            "reasons": [],
            "checks": {},
        },
    }
