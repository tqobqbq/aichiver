from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.application.readiness import build_readiness_snapshot
from webarchiver.db.models import (
    ApexDomain,
    GetCapture,
    GetUrl,
    LlmJob,
    PostCapture,
    SiteAiPackage,
)
from webarchiver.time import unix_seconds

router = APIRouter(prefix="/api/overview", tags=["overview"])
_RUNTIME_SURFACE_KEYS = (
    "ai_provider",
    "solver_adapters",
    "sandbox_provider",
    "storage",
    "proxy_pool",
    "credential_encryption",
)
_RUNTIME_BAD_STATUSES = {"error", "not_configured", "not_ready", "unsupported"}
_RUNTIME_WARN_STATUSES = {"degraded", "needs_attention", "needs_review", "unknown", "warning"}


@router.get("")
def system_overview(db: Session = Depends(db_session)) -> dict[str, object]:
    packages = db.query(SiteAiPackage).all()
    recent_packages = db.query(SiteAiPackage).order_by(SiteAiPackage.id.desc()).limit(10).all()
    recent_domains = db.query(ApexDomain).order_by(ApexDomain.id.desc()).limit(10).all()
    recent_frontier = (
        db.query(GetUrl)
        .filter(GetUrl.is_deleted.is_(False), GetUrl.suppression_reason.is_(None))
        .order_by(GetUrl.id.desc())
        .limit(10)
        .all()
    )
    governance = {
        "active_package_count": sum(1 for row in packages if row.is_active),
        "updating_package_count": sum(1 for row in packages if not row.is_active),
        "waiting_apex_count": db.query(ApexDomain).filter(ApexDomain.site_ai_package_waiting.is_(True)).count(),
        "unfinished_job_count": db.query(LlmJob).count(),
    }
    return {
        "counts": {
            "site_ai_packages": len(packages),
            "unfinished_site_ai_jobs": db.query(LlmJob).count(),
            "apex_domains": db.query(ApexDomain).count(),
            "frontier_items": db.query(GetUrl).filter(GetUrl.is_deleted.is_(False)).count(),
            "get_captures": db.query(GetCapture).count(),
            "post_captures": db.query(PostCapture).count(),
        },
        "recent": {
            "packages": [
                {
                    "id": row.id,
                    "status": _site_ai_package_status(row),
                }
                for row in recent_packages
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
                    "id": row.id,
                    "url_id": row.id,
                    "url": row.original_url,
                    "topic_score": row.topic_score,
                    "last_error_kind": row.last_error_kind,
                    "consecutive_failures": row.consecutive_failures,
                }
                for row in recent_frontier
            ],
        },
        "governance": governance,
    }


@router.get("/operator")
def operator_dashboard(db: Session = Depends(db_session)) -> dict[str, object]:
    readiness = build_readiness_snapshot(db)
    return {
        "schema": _operator_schema(readiness),
        "readiness": _operator_readiness(readiness),
        "runtime": _operator_runtime(readiness),
        "frontier": {
            "queue": _frontier_queue_summary(db),
            "runtime_queue": {},
        },
        "site_ai": _site_ai_operator_summary(db),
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


def _storage_runtime_item(storage: dict[str, object]) -> dict[str, str]:
    if "valid_physical_pack_count" in storage:
        return _runtime_item(
            "Artifact storage",
            storage.get("status"),
            _join_detail(
                storage.get("storage_backend"),
                f"{storage.get('artifact_file_row_count', 0)} pack metadata rows",
                f"{storage.get('valid_physical_pack_count', 0)} valid packs",
                f"{storage.get('physical_orphan_pack_paths_count', 0)} physical orphan packs",
                f"{storage.get('missing_pack_file_ids_count', 0)} missing packs",
            ),
        )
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


def _frontier_queue_summary(db: Session) -> dict[str, object]:
    total = db.query(GetUrl).filter(GetUrl.is_deleted.is_(False)).count()
    suppressed = (
        db.query(GetUrl)
        .filter(GetUrl.is_deleted.is_(False), GetUrl.suppression_reason.is_not(None))
        .count()
    )
    failed = (
        db.query(GetUrl)
        .filter(GetUrl.is_deleted.is_(False), GetUrl.last_error_kind.is_not(None))
        .count()
    )
    return {
        "total": total,
        "eligible": total - suppressed,
        "suppressed": suppressed,
        "failed": failed,
    }


def _site_ai_operator_summary(db: Session) -> dict[str, object]:
    rows = db.query(SiteAiPackage).order_by(SiteAiPackage.id.desc()).limit(12).all()
    status_counts: dict[str, int] = {}
    for row in rows:
        status = _site_ai_package_status(row)
        status_counts[status] = status_counts.get(status, 0) + 1
    return {
        "total": len(rows),
        "status_counts": dict(sorted(status_counts.items())),
        "packages": [
            {
                "id": row.id,
                "status": _site_ai_package_status(row),
                "current_binding_count": db.query(ApexDomain).filter(ApexDomain.site_ai_package_id == row.id).count(),
                "pending_binding_count": db.query(ApexDomain).filter(ApexDomain.pending_site_ai_package_id == row.id).count(),
                "updated_at": unix_seconds(row.updated_at),
            }
            for row in rows[:8]
        ],
    }


def _site_ai_package_status(row: SiteAiPackage) -> str:
    return "active" if row.is_active else "updating"
