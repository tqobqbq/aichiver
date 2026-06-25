from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from webarchiver.db.models import ApexDomain, SiteAiPackage
from webarchiver.script_runtime.loader import load_script_module
from webarchiver.site_ai.review_assets import append_review_event
from webarchiver.site_ai.review_governance import record_production_review_decision


@dataclass(frozen=True, slots=True)
class AutonomyResourcePlan:
    schema_name: str
    role_name: str
    connection_limit: int
    statement_timeout_ms: int
    max_schema_bytes: int
    allowed_network_hosts: list[str]

    def review_payload(self) -> dict[str, object]:
        return {
            "profile": "site-ai-autonomy-resource-plan-v1",
            "schema_name": self.schema_name,
            "role_name": self.role_name,
            "connection_limit": self.connection_limit,
            "statement_timeout_ms": self.statement_timeout_ms,
            "max_schema_bytes": self.max_schema_bytes,
            "allowed_network_hosts": self.allowed_network_hosts,
            "ddl": self.ddl_statements(),
            "network_policy": {
                "mode": "platform_fetch_only",
                "allowed_hosts": self.allowed_network_hosts,
            },
        }

    def ddl_statements(self) -> list[str]:
        schema = _quote_identifier(self.schema_name)
        role = _quote_identifier(self.role_name)
        return [
            f"CREATE SCHEMA IF NOT EXISTS {schema}",
            f"CREATE ROLE {role} LOGIN CONNECTION LIMIT {self.connection_limit}",
            f"GRANT USAGE ON SCHEMA {schema} TO {role}",
            f"ALTER ROLE {role} SET statement_timeout = {self.statement_timeout_ms}",
        ]


def autonomy_resource_plan(package: SiteAiPackage) -> AutonomyResourcePlan:
    manifest = package.manifest_json if isinstance(package.manifest_json, dict) else {}
    autonomy = manifest.get("autonomy") if isinstance(manifest.get("autonomy"), dict) else {}
    schema_name = _identifier(str(autonomy.get("db_schema") or f"site_ai_{package.apex_hostname}_{package.id}"))
    role_name = _identifier(str(autonomy.get("db_role") or f"site_ai_{package.apex_hostname}_{package.id}_role"))
    return AutonomyResourcePlan(
        schema_name=schema_name,
        role_name=role_name,
        connection_limit=_positive_int(autonomy.get("connection_limit"), default=1),
        statement_timeout_ms=_positive_int(autonomy.get("statement_timeout_ms"), default=5000),
        max_schema_bytes=_positive_int(autonomy.get("max_schema_bytes"), default=1_073_741_824),
        allowed_network_hosts=[str(host) for host in autonomy.get("allowed_network_hosts", []) if str(host).strip()],
    )


def schema_size_bytes(db: Session, schema_name: str) -> int | None:
    bind = db.get_bind()
    if bind is None or bind.dialect.name != "postgresql":
        return None
    rows = db.execute(
        text(
            "select coalesce(sum(pg_total_relation_size(format('%I.%I', schemaname, tablename))), 0) "
            "from pg_tables where schemaname = :schema_name"
        ),
        {"schema_name": schema_name},
    ).first()
    return int(rows[0]) if rows is not None else 0


def enforce_autonomy_storage_limit(db: Session, *, package: SiteAiPackage) -> dict[str, object]:
    plan = autonomy_resource_plan(package)
    used = schema_size_bytes(db, plan.schema_name)
    payload: dict[str, object] = {
        "profile": "site-ai-autonomy-storage-limit-check-v1",
        "schema_name": plan.schema_name,
        "max_schema_bytes": plan.max_schema_bytes,
        "schema_size_bytes": used,
        "action": "not_available" if used is None else "continue",
    }
    if used is not None and used > plan.max_schema_bytes:
        record_production_review_decision(
            db,
            package_id=package.id,
            decision="freeze_and_rewrite",
            reviewer="autonomy_storage_monitor",
            note="autonomous schema size exceeded manifest limit",
        )
        apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one_or_none()
        if apex is not None:
            apex.status = "paused"
        payload["action"] = "freeze_and_rewrite"
    return payload


def apply_autonomy_resources(db: Session, *, package: SiteAiPackage) -> dict[str, object]:
    plan = autonomy_resource_plan(package)
    bind = db.get_bind()
    enabled = os.environ.get("WEBARCHIVER_SITE_AI_APPLY_AUTONOMY_DDL", "").strip().lower() in {"1", "true", "yes"}
    payload: dict[str, object] = {
        "profile": "site-ai-autonomy-resource-apply-v1",
        "enabled": enabled,
        "schema_name": plan.schema_name,
        "role_name": plan.role_name,
        "ddl": plan.ddl_statements(),
        "status": "skipped",
    }
    if not enabled:
        payload["reason"] = "ddl_apply_disabled"
        return payload
    if bind is None or bind.dialect.name != "postgresql":
        payload["reason"] = "postgresql_required"
        return payload
    for statement in plan.ddl_statements():
        db.execute(text(statement))
    payload["status"] = "applied"
    return payload


def run_autonomous_once(db: Session, *, package: SiteAiPackage) -> dict[str, object]:
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one_or_none()
    if package.status != "autonomous" or (apex is not None and apex.status == "paused"):
        return {
            "profile": "site-ai-autonomous-daemon-run-once-v1",
            "status": "held",
            "package_status": package.status,
            "apex_status": getattr(apex, "status", None),
        }
    manifest = package.manifest_json if isinstance(package.manifest_json, dict) else {}
    autonomy = manifest.get("autonomy") if isinstance(manifest.get("autonomy"), dict) else {}
    entrypoint = str(autonomy.get("daemon_entrypoint") or "scripts/autonomous_daemon.py:run_once")
    path_text, _, function_name = entrypoint.partition(":")
    function_name = function_name or "run_once"
    path = (Path(package.package_path) / path_text).resolve(strict=False)
    try:
        path.relative_to(Path(package.package_path).resolve(strict=False))
    except ValueError as exc:
        raise ValueError("autonomous daemon entrypoint escapes package root") from exc
    module = load_script_module(str(path))
    fn = getattr(module, function_name, None)
    if not callable(fn):
        raise ValueError("autonomous daemon entrypoint is not callable")
    result = fn()
    return {
        "profile": "site-ai-autonomous-daemon-run-once-v1",
        "status": "ran",
        "entrypoint": entrypoint,
        "result": result if isinstance(result, dict) else {"value": str(result)},
    }


def approve_autonomy(
    db: Session,
    *,
    package_id: int,
    review_note: str | None = None,
    resource_apply: dict[str, object] | None = None,
) -> SiteAiPackage:
    package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
    if package is None:
        raise LookupError("site AI package not found")
    if package.status != "approved":
        raise ValueError("site_ai autonomy requires an approved package")
    manifest = dict(package.manifest_json or {})
    autonomy = dict(manifest.get("autonomy") or {})
    if autonomy.get("enabled") is not True:
        raise ValueError("site_ai package manifest does not enable autonomy")
    package.status = "autonomous"
    package.review_note = review_note
    append_review_event(
        package.package_path,
        event="autonomy_approved",
        payload={"profile": "site-ai-autonomy-approval-v1", "review_note": review_note, "resource_apply": resource_apply or {}},
    )
    db.flush()
    return package


def _identifier(value: str) -> str:
    text = re.sub(r"[^a-zA-Z0-9_]+", "_", value.strip().lower()).strip("_")
    if not text:
        text = "site_ai"
    if text[0].isdigit():
        text = f"site_ai_{text}"
    return text[:63]


def _quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _positive_int(value: object, *, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default
