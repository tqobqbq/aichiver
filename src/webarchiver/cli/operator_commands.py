from __future__ import annotations

import json
from pathlib import Path

from webarchiver.ai.response_cache import ai_response_cache_clear_profile, ai_response_cache_maintenance_profile
from webarchiver.api.app import app
from webarchiver.api.route_inventory import build_route_inventory, write_route_inventory_markdown
from webarchiver.application.config_validation import validate_config
from webarchiver.application.readiness import build_ai_provider_status, build_readiness_snapshot
from webarchiver.application.script_doctor import build_script_doctor_report
from webarchiver.application.storage_lifecycle import (
    audit_artifact_storage,
    build_artifact_storage_health,
    cleanup_orphan_artifacts,
    repair_missing_artifact_storage_references,
)
from webarchiver.application.worker_preflight import build_worker_preflight
from webarchiver.cli.background import run_background_maintenance_daemon
from webarchiver.cli.gate import build_ai_provider_smoke, build_productization_gate, generate_secret_key
from webarchiver.cli.output import (
    _close_session,
    _commit_session,
    _public_settings_payload,
    _redact_secret_values,
    _rollback_session,
)
from webarchiver.db.schema_status import build_schema_status, reset_schema
from webarchiver.db.session import SessionLocal
from webarchiver.site_ai.preflight import build_site_ai_agent_preflight
from webarchiver.site_ai.template_tree.hot_path_profile import codec_hot_path_profile


def run_print_config(settings: object) -> None:
    print(json.dumps(_public_settings_payload(settings), indent=2))


def run_validate_config(settings: object) -> None:
    result = validate_config(settings)
    print(json.dumps(result, indent=2, sort_keys=True))
    if result.get("status") != "valid":
        raise SystemExit(1)


def run_route_inventory(args: object) -> None:
    result = (
        write_route_inventory_markdown(app, getattr(args, "output"))
        if getattr(args, "output")
        else {"routes": build_route_inventory(app)}
    )
    print(json.dumps(result, indent=2, sort_keys=True))


def run_ai_provider_status() -> None:
    print(json.dumps(build_ai_provider_status(), indent=2, sort_keys=True))


def run_ai_provider_smoke(args: object) -> None:
    smoke_result = build_ai_provider_smoke(mode=getattr(args, "mode"))
    print(json.dumps(smoke_result, indent=2, sort_keys=True))
    if smoke_result.get("status") == "error":
        raise SystemExit(1)


def run_ai_response_cache_maintenance(args: object) -> None:
    result = ai_response_cache_maintenance_profile(
        cache_dir=getattr(args, "cache_dir"),
        ttl_seconds=getattr(args, "ttl_seconds"),
        max_entry_bytes=getattr(args, "max_entry_bytes"),
        limit=getattr(args, "limit"),
        apply=getattr(args, "apply"),
    )
    print(json.dumps(result, indent=2, sort_keys=True))


def run_ai_response_cache_clear(args: object) -> None:
    if not getattr(args, "i_understand_cache_loss"):
        print(
            json.dumps(
                {
                    "status": "error",
                    "error_kind": "ConfirmationRequired",
                    "message": "Pass --i-understand-cache-loss to delete local JSON AI response cache entries.",
                },
                indent=2,
                sort_keys=True,
            )
        )
        raise SystemExit(2)
    result = ai_response_cache_clear_profile(cache_dir=getattr(args, "cache_dir"))
    print(json.dumps(result, indent=2, sort_keys=True))


def run_productization_gate() -> None:
    gate_result = build_productization_gate()
    print(json.dumps(gate_result, indent=2, sort_keys=True))
    if gate_result.get("status") != "ready":
        raise SystemExit(1)


def run_schema_drift_check() -> None:
    db = SessionLocal()
    try:
        result = build_schema_status(db.get_bind())
    finally:
        db.close()
    print(json.dumps(result, indent=2, sort_keys=True))


def run_reset_local_schema(args: object, *, archive_service: object) -> None:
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
    db = SessionLocal()
    try:
        schema_result = reset_schema(db.get_bind())
    finally:
        db.close()
    result: dict[str, object] = {"schema": schema_result}
    if getattr(args, "bootstrap"):
        db = SessionLocal()
        try:
            result["bootstrap"] = archive_service.bootstrap(db)
        finally:
            db.close()
    print(json.dumps(result, indent=2, sort_keys=True))


def run_generate_secret_key() -> None:
    print(json.dumps({"env": "WEBARCHIVER_SECRET_KEY", "value": generate_secret_key()}, indent=2, sort_keys=True))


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


def run_script_doctor(args: object) -> None:
    result = build_script_doctor_report(getattr(args, "script_path"))
    print(json.dumps(result, indent=2, sort_keys=True))
    if result.get("status") != "valid":
        raise SystemExit(1)


def run_storage_audit(args: object) -> None:
    db = SessionLocal()
    try:
        if getattr(args, "delete"):
            result = cleanup_orphan_artifacts(
                db,
                prefix=getattr(args, "prefix"),
                limit=getattr(args, "limit"),
                min_age_seconds=getattr(args, "min_age_seconds"),
            )
        else:
            result = audit_artifact_storage(db, prefix=getattr(args, "prefix"), limit=getattr(args, "limit"))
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


def run_worker_preflight(args: object, settings: object) -> None:
    result = build_worker_preflight(settings=settings, check_db=getattr(args, "check_db"))
    print(json.dumps(result, indent=2, sort_keys=True))
    if result.get("status") == "not_ready":
        raise SystemExit(1)


def run_site_ai_agent_preflight() -> None:
    result = build_site_ai_agent_preflight()
    print(json.dumps(result, indent=2, sort_keys=True))
    if result.get("status") != "ready":
        raise SystemExit(1)


def run_artifact_missing_reference_repair(args: object, parser: object) -> None:
    db = SessionLocal()
    try:
        result = repair_missing_artifact_storage_references(
            db,
            prefix=getattr(args, "prefix"),
            limit=getattr(args, "limit"),
            apply_repairs=getattr(args, "apply"),
        )
        _commit_session(db)
    except ValueError as exc:
        _rollback_session(db)
        parser.error(str(exc))
    except Exception:
        _rollback_session(db)
        raise
    finally:
        _close_session(db)
    print(json.dumps(result, indent=2, sort_keys=True))


def run_background_maintenance(args: object, parser: object) -> None:
    try:
        result = run_background_maintenance_daemon(
            max_run_seconds=getattr(args, "max_run_seconds"),
            force_enabled=not getattr(args, "respect_enabled_env"),
        )
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))


def run_codec_hot_path_profile(args: object, parser: object) -> None:
    try:
        html = Path(getattr(args, "html_file")).read_text(encoding="utf-8")
        result = codec_hot_path_profile(
            package_dir=getattr(args, "package_dir"),
            script_path=getattr(args, "script_path"),
            html=html,
            iterations=getattr(args, "iterations"),
            warmup=getattr(args, "warmup"),
            verify_round_trip=getattr(args, "verify_round_trip"),
        )
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))
