from __future__ import annotations


def _database_status(database_url: str | None) -> dict[str, object]:
    configured = bool(str(database_url or "").strip())
    return {
        "status": "ready" if configured else "not_ready",
        "setting": "database_url",
        "env": "AICHIVER_DATABASE_URL",
        "configured": configured,
    }
