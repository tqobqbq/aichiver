from __future__ import annotations

from collections.abc import Callable
import os
import secrets
import shutil
import subprocess

from webarchiver.application.readiness import build_ai_provider_status, build_readiness_snapshot
from webarchiver.cli.output import _redact_secret_values, _sanitize_public_payload
from webarchiver.db.schema_status import build_schema_status
from webarchiver.db.session import SessionLocal
from webarchiver.settings import get_settings
from webarchiver.site_ai.preflight import build_site_ai_agent_preflight


def build_ai_provider_smoke(*, mode: str = "version", runner: Callable[[], object] | None = None) -> dict[str, object]:
    """Smoke-check the local CLI agent (codex/claude) with an explicit probe mode."""
    if mode == "site-ai-agent-preflight":
        preflight = build_site_ai_agent_preflight(
            get_settings().site_ai_data_database_url
        )
        return {
            "status": "ok" if preflight.get("status") == "ready" else "error",
            "stage": "site_ai_agent_preflight",
            "summary_present": preflight.get("status") == "ready",
            "site_ai_agent_preflight": preflight,
        }
    if mode == "small-prompt":
        return {
            "status": "error",
            "stage": "small_prompt",
            "error_kind": "UnsupportedProbe",
            "message": "small-prompt AI provider smoke is not implemented for the local CLI transport",
            "summary_present": False,
        }
    if mode != "version":
        raise ValueError("mode must be version, small-prompt, or site-ai-agent-preflight")
    provider_name = (os.environ.get("WEBARCHIVER_LLM_CLI_PROVIDER") or "codex").strip().lower() or "codex"
    binary = "claude" if provider_name == "claude" else "codex"
    binary_path = shutil.which(binary)
    provider_status = {"transport": "cli", "provider_name": provider_name, "binary": binary, "binary_path": binary_path}
    if binary_path is None:
        return {
            "status": "error",
            "stage": "which",
            "error_kind": "BinaryNotFound",
            "message": f"{binary} not found on PATH",
            "summary_present": False,
            "provider_status": provider_status,
        }
    probe = runner or (lambda: subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=30))
    try:
        proc = probe()
    except Exception as exc:
        return {
            "status": "error",
            "stage": "version",
            "error_kind": type(exc).__name__,
            "message": _redact_secret_values(str(exc)),
            "summary_present": False,
            "provider_status": provider_status,
        }
    version = (getattr(proc, "stdout", "") or "").strip() or (getattr(proc, "stderr", "") or "").strip()
    if getattr(proc, "returncode", 1) != 0 or not version:
        return {
            "status": "error",
            "stage": "version",
            "error_kind": "ProbeFailed",
            "message": _redact_secret_values(version)[:300],
            "summary_present": False,
            "provider_status": provider_status,
        }
    return {
        "status": "ok",
        "stage": "version",
        "transport": "cli",
        "provider_name": provider_name,
        "version": version[:200],
        "summary_present": True,
        "provider_status": provider_status,
    }

def generate_secret_key() -> str:
    return secrets.token_urlsafe(32)

def build_productization_gate(
    *,
    provider_status_fn=build_ai_provider_status,
    smoke_fn=build_ai_provider_smoke,
    schema_status_fn=None,
    readiness_snapshot_fn=None,
) -> dict[str, object]:
    provider_status = provider_status_fn()
    smoke = smoke_fn()
    try:
        schema_status = (schema_status_fn or _build_schema_status_for_gate)()
    except Exception as exc:
        schema_status = {
            "status": "error",
            "error_kind": type(exc).__name__,
            "message": _redact_secret_values(str(exc)),
        }
    try:
        readiness = (readiness_snapshot_fn or _build_readiness_snapshot_for_gate)()
    except Exception as exc:
        readiness = {
            "status": "error",
            "error_kind": type(exc).__name__,
            "message": _redact_secret_values(str(exc)),
        }
    ai_provider_configured = (
        isinstance(provider_status, dict)
        and provider_status.get("status") == "configured"
        and bool(provider_status.get("api_key_configured"))
    )
    ai_provider_version_smoke = (
        isinstance(smoke, dict)
        and smoke.get("status") != "error"
        and smoke.get("stage") == "version"
        and bool(smoke.get("summary_present"))
    )
    schema_ready = isinstance(schema_status, dict) and schema_status.get("status") == "ready"
    readiness_snapshot_ready = _readiness_snapshot_ready(readiness)
    checks = {
        "ai_provider_configured": ai_provider_configured,
        "ai_provider_version_smoke": ai_provider_version_smoke,
        "schema_ready": schema_ready,
        "readiness_snapshot_ready": readiness_snapshot_ready,
    }
    reasons: list[str] = []
    if not ai_provider_configured:
        reasons.append("AI provider is not configured")
    if not ai_provider_version_smoke:
        reasons.append("AI provider version smoke failed")
    if not schema_ready:
        reasons.append("Database schema is not current")
    if not readiness_snapshot_ready:
        reasons.append("Readiness snapshot failed" if _is_error_payload(readiness) else "Readiness snapshot is not ready")
    if not reasons:
        reasons.append("Productization gate checks are ready")
    return {
        "status": "ready" if all(checks.values()) else "not_ready",
        "checks": checks,
        "reasons": reasons,
        "ai_provider": _sanitize_public_payload(provider_status),
        "ai_provider_smoke": _sanitize_public_payload(smoke),
        "schema": _sanitize_public_payload(schema_status),
        "readiness": _sanitize_public_payload(readiness),
    }

def _build_schema_status_for_gate() -> dict[str, object]:
    db = SessionLocal()
    try:
        return build_schema_status(db.connection())
    finally:
        db.close()

def _build_readiness_snapshot_for_gate() -> dict[str, object]:
    db = SessionLocal()
    try:
        return build_readiness_snapshot(db)
    finally:
        db.close()

def _readiness_snapshot_ready(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    summary = payload.get("readiness_summary")
    return isinstance(summary, dict) and summary.get("status") == "ready"

def _is_error_payload(payload: object) -> bool:
    return isinstance(payload, dict) and payload.get("status") == "error"

__all__ = ["build_ai_provider_smoke", "build_productization_gate", "generate_secret_key"]
