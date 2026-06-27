from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import archive_service
from webarchiver.application.readiness import build_readiness_snapshot
from webarchiver.db.models import (
    ApexDomain,
    CrawlerScript,
    FrontierAttempt,
    GetCapture,
    PendingHumanChallenge,
    PostCapture,
    ScriptTrial,
    SiteAiPackage,
)

router = APIRouter(prefix="/api/overview", tags=["overview"])
service = archive_service

_SCRIPT_STATUSES = ("trial", "validated", "active")
_RUNTIME_SURFACE_KEYS = (
    "ai_provider",
    "solver_adapters",
    "sandbox_provider",
    "storage",
    "worker",
    "proxy_pool",
    "credential_encryption",
)
_RUNTIME_BAD_STATUSES = {"error", "not_configured", "not_ready", "unsupported"}
_RUNTIME_WARN_STATUSES = {"degraded", "needs_attention", "needs_review", "unknown", "warning"}


def _serialize_reason_tags(reason_tags: tuple[str, ...]) -> str | None:
    if not reason_tags:
        return None
    return ",".join(reason_tags)


def _isoformat(value: object) -> str | None:
    return value.isoformat() if value else None


def _status_value(value: object) -> str:
    return getattr(value, "value", value)


def _status_counts(rows: list[object], statuses: tuple[str, ...]) -> dict[str, int]:
    counts = {status: 0 for status in statuses}
    for row in rows:
        status = _status_value(row.status)
        if status in counts:
            counts[status] += 1
    return counts


def _script_status_counts(rows: list[object]) -> dict[str, int]:
    return _status_counts(rows, _SCRIPT_STATUSES)


@router.get("")
def system_overview(db: Session = Depends(db_session)) -> dict[str, object]:
    all_scripts = db.query(CrawlerScript).all()
    recent_scripts = db.query(CrawlerScript).order_by(CrawlerScript.id.desc()).limit(10).all()
    recent_domains = db.query(ApexDomain).order_by(ApexDomain.id.desc()).limit(10).all()
    recent_frontier = service.frontier_runner.project_frontier(db, limit=10, include_suppressed=False)
    recent_trials = db.query(ScriptTrial).order_by(ScriptTrial.id.desc()).limit(10).all()
    governance = {
        "active_script_count": sum(1 for row in all_scripts if row.is_active),
        "status_counts": _script_status_counts(all_scripts),
    }
    return {
        "counts": {
            "scripts": db.query(CrawlerScript).count(),
            "apex_domains": db.query(ApexDomain).count(),
            "frontier_items": len(recent_frontier),
            "get_captures": db.query(GetCapture).count(),
            "post_captures": db.query(PostCapture).count(),
        },
        "recent": {
            "scripts": [
                {
                    "id": row.id,
                    "script_path": row.script_path,
                    "status": _status_value(row.status),
                    "is_active": row.is_active,
                }
                for row in recent_scripts
            ],
            "domains": [
                {
                    "id": row.id,
                    "apex_hostname": row.apex_hostname,
                    "success_count": row.success_count,
                    "failure_count": row.failure_count,
                }
                for row in recent_domains
            ],
            "frontier": [
                {
                    "id": row.frontier_id,
                    "url_id": row.url.id,
                    "status": row.status,
                    "attempt_count": row.attempt_count,
                    "reason": _serialize_reason_tags(row.hints.reason_tags),
                }
                for row in recent_frontier
            ],
            "trials": [
                {
                    "id": row.id,
                    "script_id": row.script_id,
                    "capture_kind": row.capture_kind,
                    "success": row.success,
                    "self_validation_passed": row.self_validation_passed,
                    "created_at": _isoformat(row.created_at),
                }
                for row in recent_trials
            ],
        },
        "governance": governance,
    }


@router.get("/operator")
def operator_dashboard(db: Session = Depends(db_session)) -> dict[str, object]:
    readiness = build_readiness_snapshot(db)
    projected = service.frontier_runner.project_frontier(db, limit=100, include_suppressed=True)
    return {
        "schema": _operator_schema(readiness),
        "readiness": _operator_readiness(readiness),
        "runtime": _operator_runtime(readiness),
        "frontier": {
            "queue": _frontier_queue_summary(projected),
            "runtime_queue": service.frontier_runner.runtime_frontier_queue_status(),
            "latest_attempts": [
                _serialize_frontier_attempt(row)
                for row in db.query(FrontierAttempt).order_by(FrontierAttempt.id.desc()).limit(8).all()
            ],
        },
        "site_ai": _site_ai_operator_summary(db.query(SiteAiPackage).order_by(SiteAiPackage.id.desc()).limit(12).all()),
        "handoff": _handoff_operator_summary(
            db.query(PendingHumanChallenge)
            .filter(PendingHumanChallenge.status.in_(("pending", "claimed")))
            .order_by(PendingHumanChallenge.created_at.asc(), PendingHumanChallenge.id.asc())
            .limit(12)
            .all()
        ),
    }


def _operator_schema(readiness: dict[str, object]) -> dict[str, object]:
    schema = readiness.get("db_schema")
    if not isinstance(schema, dict):
        return {"status": "unknown", "reasons": ["schema status unavailable"]}
    return {
        "status": schema.get("status") or "unknown",
        "revision": schema.get("current_revision"),
        "expected_revision": schema.get("expected_revision"),
        "fingerprint": schema.get("metadata_fingerprint"),
        "reasons": list(schema.get("reasons") or []),
    }


def _operator_readiness(readiness: dict[str, object]) -> dict[str, object]:
    summary = readiness.get("readiness_summary")
    if not isinstance(summary, dict):
        return {"status": "unknown", "reasons": ["readiness summary unavailable"], "checks": {}}
    return {
        "status": summary.get("status") or "unknown",
        "reasons": list(summary.get("reasons") or []),
        "checks": summary.get("checks") if isinstance(summary.get("checks"), dict) else {},
    }


def _operator_runtime(readiness: dict[str, object]) -> dict[str, object]:
    if not any(isinstance(readiness.get(key), dict) for key in _RUNTIME_SURFACE_KEYS):
        items = [_runtime_item("Runtime checks", "unknown", "schema readiness stopped runtime probes")]
        return {"status": _runtime_rollup_status(items), "items": items}
    items = [
        _ai_provider_runtime_item(_dict(readiness.get("ai_provider"))),
        _sandbox_runtime_item(_dict(readiness.get("sandbox_provider"))),
        _solver_runtime_item(_dict(readiness.get("solver_adapters"))),
        _proxy_runtime_item(_dict(readiness.get("proxy_pool"))),
        _credential_runtime_item(_dict(readiness.get("credential_encryption"))),
        _worker_runtime_item(_dict(readiness.get("worker"))),
        _storage_runtime_item(_dict(readiness.get("storage"))),
    ]
    return {"status": _runtime_rollup_status(items), "items": items}


def _runtime_item(primary: str, status: object, secondary: str | None) -> dict[str, str]:
    return {
        "primary": primary,
        "status": str(status or "unknown"),
        "secondary": secondary or "status unavailable",
    }


def _ai_provider_runtime_item(provider: dict[str, object]) -> dict[str, str]:
    binary = provider.get("binary")
    binary_detail = f"{binary} binary {'found' if provider.get('binary_path') else 'missing'}" if binary else None
    return _runtime_item(
        "AI provider",
        provider.get("status"),
        _join_detail(provider.get("provider_name"), provider.get("transport"), binary_detail),
    )


def _sandbox_runtime_item(sandbox: dict[str, object]) -> dict[str, str]:
    outer = "outer sandbox on" if sandbox.get("outer_sandbox_enabled") else "outer sandbox off"
    fail_closed = "fail-closed" if sandbox.get("fail_closed") else "not fail-closed"
    return _runtime_item(
        "Outer sandbox",
        sandbox.get("status"),
        _join_detail(sandbox.get("provider"), sandbox.get("runtime_boundary"), outer, fail_closed),
    )


def _solver_runtime_item(solvers: dict[str, object]) -> dict[str, str]:
    plugins = solvers.get("plugins") if isinstance(solvers.get("plugins"), list) else []
    selected = solvers.get("selected") if isinstance(solvers.get("selected"), dict) else {}
    configured_count = sum(1 for plugin in plugins if isinstance(plugin, dict) and plugin.get("configured"))
    enabled_count = sum(1 for plugin in plugins if isinstance(plugin, dict) and plugin.get("enabled"))
    status = "ready" if enabled_count else "disabled" if plugins else "unknown"
    return _runtime_item(
        "Solver adapters",
        status,
        _join_detail(
            f"cloudflare {selected.get('cloudflare') or 'off'}",
            f"captcha {selected.get('captcha') or 'off'}",
            f"{configured_count} configured",
        ),
    )


def _proxy_runtime_item(proxy_pool: dict[str, object]) -> dict[str, str]:
    return _runtime_item(
        "Proxy pool",
        proxy_pool.get("status"),
        _join_detail(
            f"{proxy_pool.get('available_count', 0)} available",
            f"{proxy_pool.get('enabled_count', 0)} enabled",
            f"{proxy_pool.get('total_count', 0)} total",
            proxy_pool.get("reason"),
        ),
    )


def _credential_runtime_item(credential: dict[str, object]) -> dict[str, str]:
    return _runtime_item(
        "Credential encryption",
        credential.get("status"),
        _join_detail(
            f"{credential.get('active_credential_count', 0)} stored",
            credential.get("key_source") or credential.get("reason"),
        ),
    )


def _worker_runtime_item(worker: dict[str, object]) -> dict[str, str]:
    checks = worker.get("checks") if isinstance(worker.get("checks"), dict) else {}
    isolation = "trial isolation on" if checks.get("trial_db_role_isolation_enabled") else "trial isolation off"
    reasons = worker.get("reasons") if isinstance(worker.get("reasons"), list) else []
    first_reason = str(reasons[0]) if reasons else None
    return _runtime_item(
        "Worker preflight",
        worker.get("status"),
        _join_detail(isolation, first_reason),
    )


def _storage_runtime_item(storage: dict[str, object]) -> dict[str, str]:
    return _runtime_item(
        "Artifact storage",
        storage.get("status"),
        _join_detail(
            storage.get("storage_backend"),
            f"{storage.get('referenced_key_count', 0)} referenced",
            f"{storage.get('stored_key_count', 0)} stored",
            f"{storage.get('orphan_count', 0)} orphan",
            f"{storage.get('missing_reference_count', 0)} missing",
        ),
    )


def _runtime_rollup_status(items: list[dict[str, str]]) -> str:
    statuses = {item["status"] for item in items}
    if statuses & _RUNTIME_BAD_STATUSES:
        return "not_ready"
    if statuses & _RUNTIME_WARN_STATUSES:
        return "needs_review"
    return "ready"


def _dict(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _join_detail(*parts: object) -> str:
    return " / ".join(str(part) for part in parts if part not in (None, ""))


def _frontier_queue_summary(items: list[object]) -> dict[str, object]:
    status_counts: dict[str, int] = {}
    for item in items:
        status = str(getattr(item, "status", "unknown") or "unknown")
        status_counts[status] = status_counts.get(status, 0) + 1
    return {
        "total": len(items),
        "eligible": sum(1 for item in items if _frontier_item_ready(item)),
        "status_counts": dict(sorted(status_counts.items())),
        "items": [
            {
                "url_id": item.url.id,
                "status": item.status,
                "priority": item.hints.priority_hint,
                "reason": _serialize_reason_tags(item.hints.reason_tags),
                "attempt_count": item.attempt_count,
                "next_eligible_at": _isoformat(getattr(item, "next_eligible_at", None)),
            }
            for item in items[:8]
        ],
    }


def _frontier_item_ready(item: object) -> bool:
    hints = getattr(item, "hints", None)
    return (
        getattr(item, "status", None) in {"queued", "retry", "revisit"}
        and getattr(item, "eligible_by_domain", False) is True
        and getattr(item, "next_eligible_at", None) is None
        and getattr(hints, "suppression_hint", None) is None
    )


def _serialize_frontier_attempt(row: FrontierAttempt) -> dict[str, object]:
    result = row.result_json if isinstance(row.result_json, dict) else {}
    return {
        "id": row.id,
        "url_id": row.url_id,
        "status": row.status,
        "error_kind": row.error_kind,
        "started_at": _isoformat(row.started_at),
        "finished_at": _isoformat(row.finished_at),
        "capture_kind": result.get("capture_kind"),
        "capture_id": result.get("capture_id"),
    }


def _site_ai_operator_summary(rows: list[SiteAiPackage]) -> dict[str, object]:
    status_counts: dict[str, int] = {}
    for row in rows:
        status_counts[row.status] = status_counts.get(row.status, 0) + 1
    return {
        "total": len(rows),
        "status_counts": dict(sorted(status_counts.items())),
        "packages": [
            {
                "id": row.id,
                "apex_hostname": row.apex_hostname,
                "status": row.status,
                "consecutive_successes": row.consecutive_successes,
                "production_success_count": row.production_success_count,
                "reviewed_at": _isoformat(row.reviewed_at),
            }
            for row in rows[:8]
        ],
    }


def _handoff_operator_summary(rows: list[PendingHumanChallenge]) -> dict[str, object]:
    status_counts: dict[str, int] = {}
    for row in rows:
        status_counts[row.status] = status_counts.get(row.status, 0) + 1
    return {
        "pending_count": len(rows),
        "status_counts": dict(sorted(status_counts.items())),
        "items": [
            {
                "id": row.id,
                "apex_domain_id": row.apex_domain_id,
                "challenge_kind": row.challenge_kind,
                "status": row.status,
                "claimed_at": _isoformat(row.claimed_at),
                "expires_at": _isoformat(row.expires_at),
            }
            for row in rows[:8]
        ],
    }
