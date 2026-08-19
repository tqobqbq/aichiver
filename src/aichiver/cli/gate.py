from __future__ import annotations

from collections.abc import Callable
import os
import secrets
import shutil
import subprocess

from aichiver.application.platform.readiness import build_readiness_snapshot
from aichiver.cli.output import _redact_secret_values, _sanitize_public_payload
from aichiver.db.schema_status import build_schema_status
from aichiver.db.session import SessionLocal
from aichiver.settings import get_settings
from aichiver.site_ai.authoring.preflight.report import build_site_ai_agent_preflight
from aichiver.site_ai.authoring.preflight.providers import (
    build_authoring_provider_status,
)


def build_ai_provider_smoke(
    *, mode: str = "version", runner: Callable[[], object] | None = None
) -> dict[str, object]:
    """Smoke-check the local CLI agent (codex/claude) with an explicit probe mode."""
    if mode == "site-ai-agent-preflight":
        preflight = build_site_ai_agent_preflight(get_settings().database_url)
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
        raise ValueError(
            "mode must be version, small-prompt, or site-ai-agent-preflight"
        )
    provider_name = (
        os.environ.get("AICHIVER_LLM_CLI_PROVIDER") or "codex"
    ).strip().lower() or "codex"
    binary = "claude" if provider_name == "claude" else "codex"
    binary_path = shutil.which(binary)
    provider_status = {
        "transport": "cli",
        "provider_name": provider_name,
        "binary": binary,
        "binary_path": binary_path,
    }
    if binary_path is None:
        return {
            "status": "error",
            "stage": "which",
            "error_kind": "BinaryNotFound",
            "message": f"{binary} not found on PATH",
            "summary_present": False,
            "provider_status": provider_status,
        }
    probe = runner or (
        lambda: subprocess.run(
            [binary, "--version"], capture_output=True, text=True, timeout=30
        )
    )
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
    version = (getattr(proc, "stdout", "") or "").strip() or (
        getattr(proc, "stderr", "") or ""
    ).strip()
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
    provider_status_fn=build_authoring_provider_status,
    smoke_fn=build_ai_provider_smoke,
    schema_status_fn=None,
    execution_readiness_snapshot_fn=None,
) -> dict[str, object]:
    try:
        provider_status = provider_status_fn()
    except Exception as exc:
        provider_status = _diagnostic_error(exc)
    try:
        smoke = smoke_fn()
    except Exception as exc:
        smoke = _diagnostic_error(exc)
    try:
        schema_status = (schema_status_fn or _build_schema_status_for_gate)()
    except Exception as exc:
        schema_status = _diagnostic_error(exc)
    try:
        execution_readiness = (
            execution_readiness_snapshot_fn
            or _build_execution_readiness_snapshot_for_gate
        )()
    except Exception as exc:
        execution_readiness = _diagnostic_error(exc)

    provider_transport_available = (
        isinstance(provider_status, dict)
        and provider_status.get("status") == "configured"
        and bool(provider_status.get("transport_available"))
    )
    provider_version_smoke_ready = (
        isinstance(smoke, dict)
        and smoke.get("status") != "error"
        and smoke.get("stage") == "version"
        and bool(smoke.get("summary_present"))
    )
    schema_ready = (
        isinstance(schema_status, dict) and schema_status.get("status") == "ready"
    )
    execution_readiness_ready = _execution_readiness_ready(execution_readiness)
    execution_checks = {
        "schema_ready": schema_ready,
        "execution_readiness_ready": execution_readiness_ready,
    }
    authoring_checks = {
        "provider_transport_available": provider_transport_available,
        "provider_version_smoke_ready": provider_version_smoke_ready,
    }
    execution_reasons: list[str] = []
    if not schema_ready:
        execution_reasons.append("Database schema is not current")
    if not execution_readiness_ready:
        execution_reasons.append(
            "Execution readiness snapshot failed"
            if _is_error_payload(execution_readiness)
            else "Execution is not ready"
        )
    if not execution_reasons:
        execution_reasons.append("Accepted-package execution gate is ready")

    authoring_reasons: list[str] = []
    if not provider_transport_available:
        authoring_reasons.append("Authoring provider transport is unavailable")
    if not provider_version_smoke_ready:
        authoring_reasons.append("Authoring provider version smoke failed")
    if not authoring_reasons:
        authoring_reasons.append("Authoring provider diagnostics are ready")

    execution_ready = all(execution_checks.values())
    authoring_ready = all(authoring_checks.values())
    return {
        "profile": "aichiver-productization-gate-v2",
        "status": "ready" if execution_ready else "not_ready",
        "degraded": not authoring_ready,
        "reasons": execution_reasons,
        "planes": {
            "execution": {
                "status": "ready" if execution_ready else "not_ready",
                "checks": execution_checks,
                "reasons": execution_reasons,
            },
            "authoring": {
                "status": "ready" if authoring_ready else "not_ready",
                "checks": authoring_checks,
                "reasons": authoring_reasons,
            },
        },
        "authoring_provider": _sanitize_public_payload(provider_status),
        "authoring_provider_smoke": _sanitize_public_payload(smoke),
        "schema": _sanitize_public_payload(schema_status),
        "execution_readiness": _sanitize_public_payload(execution_readiness),
    }


def _build_schema_status_for_gate() -> dict[str, object]:
    db = SessionLocal()
    try:
        return build_schema_status(db.connection())
    finally:
        db.close()


def _build_execution_readiness_snapshot_for_gate() -> dict[str, object]:
    db = SessionLocal()
    try:
        return build_readiness_snapshot(db)
    finally:
        db.close()


def _execution_readiness_ready(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    summary = payload.get("execution_readiness")
    return isinstance(summary, dict) and summary.get("status") == "ready"


def _diagnostic_error(error: Exception) -> dict[str, object]:
    return {
        "status": "error",
        "error_kind": type(error).__name__,
        "message": _redact_secret_values(str(error)),
    }


def _is_error_payload(payload: object) -> bool:
    return isinstance(payload, dict) and payload.get("status") == "error"


__all__ = [
    "build_ai_provider_smoke",
    "build_productization_gate",
    "generate_secret_key",
]
