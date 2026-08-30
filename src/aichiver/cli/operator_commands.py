from __future__ import annotations

import json
from pathlib import Path

import sqlalchemy as sa

from aichiver.api.inventory import build_route_inventory, write_route_inventory_markdown
from aichiver.application.artifact_storage.health import build_artifact_storage_health
from aichiver.application.artifact_storage.inventory import audit_artifact_storage
from aichiver.application.platform.config_validation import validate_config
from aichiver.application.platform.readiness import build_readiness_snapshot
from aichiver.cli.gate import (
    build_ai_provider_smoke,
    build_productization_gate,
)
from aichiver.cli.output import (
    _public_settings_payload,
    _redact_secret_values,
)
from aichiver.db.schema_status import build_schema_status, reset_schema
from aichiver.db.session import SessionLocal
from aichiver.request_identity import generate_multipart_boundary
from aichiver.execution_gates.context import current_execution_scope
from aichiver.settings import get_settings
from aichiver.site_ai.authoring.generation.capabilities import (
    project_direct_authoring_capabilities,
)
from aichiver.site_ai.authoring.preflight.report import build_site_ai_agent_preflight
from aichiver.site_ai.authoring.preflight.providers import (
    build_authoring_provider_status,
)


def run_print_config(settings: object) -> None:
    print(json.dumps(_public_settings_payload(settings), indent=2))


def run_validate_config(settings: object) -> None:
    result = validate_config(settings)
    print(json.dumps(result, indent=2, sort_keys=True))
    if result.get("status") != "valid":
        raise SystemExit(1)


def run_route_inventory(args: object) -> None:
    from aichiver.composition.api_application import build_api_application

    app = build_api_application()
    result = (
        write_route_inventory_markdown(app, getattr(args, "output"))
        if getattr(args, "output")
        else {"routes": build_route_inventory(app)}
    )
    print(json.dumps(result, indent=2, sort_keys=True))


def run_ai_provider_status() -> None:
    print(json.dumps(build_authoring_provider_status(), indent=2, sort_keys=True))


def run_ai_provider_smoke() -> None:
    smoke_result = build_ai_provider_smoke()
    print(json.dumps(smoke_result, indent=2, sort_keys=True))
    if smoke_result.get("status") == "error":
        raise SystemExit(1)



def run_productization_gate() -> None:
    gate_result = build_productization_gate()
    print(json.dumps(gate_result, indent=2, sort_keys=True))
    if gate_result.get("status") != "ready":
        raise SystemExit(1)


def run_database_status() -> None:
    db = SessionLocal()
    try:
        row = (
            db.execute(
                sa.text(
                    "SELECT current_database() AS database_name, "
                    "session_user AS session_role, current_user AS current_role, "
                    "current_schema() AS schema_name, "
                    "current_setting('server_version') AS postgresql_version, "
                    "current_setting('server_version_num')::integer "
                    "AS postgresql_version_num"
                )
            )
            .mappings()
            .one()
        )
    finally:
        db.close()
    print(
        json.dumps(
            {
                "status": "ready",
                "database": str(row["database_name"]),
                "session_role": str(row["session_role"]),
                "current_role": str(row["current_role"]),
                "schema": str(row["schema_name"]),
                "postgresql_version": str(row["postgresql_version"]),
                "postgresql_version_num": int(row["postgresql_version_num"]),
            },
            indent=2,
            sort_keys=True,
        )
    )


def run_schema_drift_check() -> None:
    db = SessionLocal()
    try:
        result = build_schema_status(db.connection())
    finally:
        db.close()
    print(json.dumps(result, indent=2, sort_keys=True))


def require_reset_local_schema_confirmation(args: object) -> None:
    if not getattr(args, "i_understand_data_loss"):
        print(
            json.dumps(
                {
                    "status": "error",
                    "error_kind": "ConfirmationRequired",
                    "message": "Pass --i-understand-data-loss to drop and recreate the configured schema.",
                },
                indent=2,
                sort_keys=True,
            )
        )
        raise SystemExit(2)


def run_reset_local_schema(
    args: object,
    *,
    bootstrap_service: object | None,
) -> None:
    db = SessionLocal()
    try:
        bind = db.get_bind()
        with bind.connect() as connection:
            schema_result = reset_schema(
                connection,
                execution_scope=current_execution_scope(),
            )
    finally:
        db.close()
    result: dict[str, object] = {"schema": schema_result}
    if getattr(args, "bootstrap"):
        if bootstrap_service is None:
            raise TypeError("bootstrap_service is required when bootstrap is enabled")
        db = SessionLocal()
        try:
            result["bootstrap"] = bootstrap_service.bootstrap(db)
        finally:
            db.close()
    print(json.dumps(result, indent=2, sort_keys=True))



def run_generate_multipart_boundary() -> None:
    print(
        json.dumps(
            {
                "env": "AICHIVER_MULTIPART_BOUNDARY",
                "value": generate_multipart_boundary(),
            },
            indent=2,
            sort_keys=True,
        )
    )


def run_readiness_snapshot() -> None:
    db = SessionLocal()
    exit_code = 0
    try:
        result = build_readiness_snapshot(db)
    except Exception as exc:
        exit_code = 1
        result = {
            "status": "error",
            "command": "readiness-snapshot",
            "error_kind": type(exc).__name__,
            "message": _redact_secret_values(str(exc)),
        }
    finally:
        db.close()
    print(json.dumps(result, indent=2, sort_keys=True))
    if exit_code:
        raise SystemExit(exit_code)


def run_storage_audit(args: object) -> None:
    db = SessionLocal()
    try:
        result = audit_artifact_storage(
            db, prefix=getattr(args, "prefix"), limit=getattr(args, "limit")
        )
    finally:
        db.close()
    print(json.dumps(result, indent=2, sort_keys=True))


def run_storage_health(args: object) -> None:
    db = SessionLocal()
    try:
        result = build_artifact_storage_health(db, prefix=getattr(args, "prefix"))
    finally:
        db.close()
    print(json.dumps(result, indent=2, sort_keys=True))


def run_site_ai_agent_preflight() -> None:
    settings = get_settings()
    capabilities = project_direct_authoring_capabilities(
        application_dsn=settings.database_url,
        local_artifact_root=settings.local_artifact_root,
        project_root=Path(__file__).resolve().parents[3],
    )
    result = build_site_ai_agent_preflight(
        capabilities,
        authoring_cgroup_root=settings.site_ai_authoring_cgroup_root,
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    if result.get("status") != "ready":
        raise SystemExit(1)
