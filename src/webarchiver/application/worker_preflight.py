from __future__ import annotations

from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.engine import Engine, make_url

from webarchiver.db.identifiers import safe_sql_identifier
from webarchiver.settings import Settings, get_settings


def build_worker_preflight(
    *,
    settings: Settings | None = None,
    check_db: bool = False,
    engine_factory=sa.create_engine,
) -> dict[str, object]:
    settings = settings or get_settings()
    trial_url = (settings.trial_database_url or "").strip()
    checks = {
        "trial_db_role_isolation_enabled": bool(settings.enable_trial_db_role_isolation),
        "trial_database_url_configured": bool(trial_url),
        "trial_db_role_name_configured": bool((settings.trial_db_role_name or "").strip()),
    }
    result: dict[str, object] = {
        "profile": "webarchiver-worker-preflight-v1",
        "status": "disabled" if not settings.enable_trial_db_role_isolation else "not_ready",
        "check_db": bool(check_db),
        "checks": checks,
        "trial_database_url": _safe_url(trial_url) if trial_url else None,
        "trial_db_role_name": settings.trial_db_role_name,
        "database": None,
        "reasons": [],
    }
    reasons: list[str] = []
    if not settings.enable_trial_db_role_isolation:
        reasons.append("trial DB role isolation is disabled")
        result["reasons"] = reasons
        return result
    if not trial_url:
        reasons.append("trial_database_url is required when trial DB role isolation is enabled")
        result["reasons"] = reasons
        return result
    if not check_db:
        result["status"] = "ready"
        reasons.append("trial DB URL is configured; database permission probe was skipped")
        result["reasons"] = reasons
        return result

    probe = _probe_trial_database(trial_url, engine_factory=engine_factory)
    result["database"] = probe
    if probe["status"] == "ready":
        result["status"] = "ready"
        reasons.append("trial database create/drop schema permissions verified")
    else:
        result["status"] = "not_ready"
        reasons.extend(str(reason) for reason in probe.get("reasons", []))
    result["reasons"] = reasons
    return result


def _probe_trial_database(trial_url: str, *, engine_factory) -> dict[str, object]:
    schema_name = safe_sql_identifier(f"webarchiver_preflight_{uuid4().hex[:16]}")
    engine: Engine | None = None
    try:
        engine = engine_factory(trial_url, future=True)
        if engine.dialect.name != "postgresql":
            return {
                "status": "not_ready",
                "dialect": engine.dialect.name,
                "reasons": ["trial database preflight currently requires PostgreSQL"],
            }
        with engine.begin() as connection:
            current_user = connection.execute(sa.text("SELECT current_user")).scalar()
            connection.execute(sa.text(f"CREATE SCHEMA {schema_name}"))
            connection.execute(sa.text(f"DROP SCHEMA {schema_name}"))
        return {
            "status": "ready",
            "dialect": "postgresql",
            "current_user": str(current_user),
            "schema_create_drop_verified": True,
        }
    except Exception as exc:  # noqa: BLE001 - preflight is an operator report.
        return {
            "status": "not_ready",
            "error_kind": type(exc).__name__,
            "message": str(exc)[:300],
            "reasons": ["trial database schema create/drop permission probe failed"],
        }
    finally:
        if engine is not None:
            engine.dispose()


def _safe_url(raw_url: str) -> str:
    try:
        return make_url(raw_url).render_as_string(hide_password=True)
    except Exception:
        return "<invalid-url>"
