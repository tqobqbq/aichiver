from __future__ import annotations

from types import SimpleNamespace

from unittest.mock import MagicMock, patch


def test_generate_secret_key_returns_urlsafe_secret() -> None:
    from aichiver.cli.gate import generate_secret_key

    secret = generate_secret_key()

    assert len(secret) >= 32
    assert "\n" not in secret
    assert " " not in secret
    assert secret not in {
        "change-me-in-production",
        "replace-with-at-least-32-random-characters",
    }


def test_generate_multipart_boundary_returns_high_entropy_token() -> None:
    from aichiver.request_identity import (
        generate_multipart_boundary,
        validate_multipart_boundary,
    )

    first = generate_multipart_boundary()
    second = generate_multipart_boundary()

    assert first != second
    assert len(first) == 64
    assert validate_multipart_boundary(first, fixed=True) == first


def _ready_execution_snapshot() -> dict[str, object]:
    return {
        "execution_readiness": {
            "profile": "aichiver-execution-readiness-v1",
            "plane": "execution",
            "status": "ready",
            "checks": {"production_secret_configured": True},
            "reasons": ["ready"],
        }
    }


def _ready_authoring_provider() -> dict[str, object]:
    return {
        "status": "configured",
        "provider_name": "codex",
        "transport_available": True,
    }


def _ready_authoring_smoke() -> dict[str, object]:
    return {"status": "ok", "stage": "version", "summary_present": True}


def test_productization_gate_reports_ready_execution_and_authoring_planes() -> None:
    from aichiver.cli.gate import build_productization_gate

    gate = build_productization_gate(
        provider_status_fn=MagicMock(return_value=_ready_authoring_provider()),
        smoke_fn=MagicMock(return_value=_ready_authoring_smoke()),
        schema_status_fn=MagicMock(return_value={"status": "ready"}),
        execution_readiness_snapshot_fn=MagicMock(
            return_value=_ready_execution_snapshot()
        ),
    )

    assert gate["profile"] == "aichiver-productization-gate-v2"
    assert gate["status"] == "ready"
    assert gate["degraded"] is False
    assert gate["planes"] == {
        "execution": {
            "status": "ready",
            "checks": {"schema_ready": True, "execution_readiness_ready": True},
            "reasons": ["Accepted-package execution gate is ready"],
        },
        "authoring": {
            "status": "ready",
            "checks": {
                "provider_transport_available": True,
                "provider_version_smoke_ready": True,
            },
            "reasons": ["Authoring provider diagnostics are ready"],
        },
    }


def test_authoring_smoke_failure_degrades_but_does_not_block_execution() -> None:
    from aichiver.cli.gate import build_productization_gate

    smoke = {
        "status": "error",
        "stage": "version",
        "message": "provider failed with sk-" + ("a" * 24),
        "api_key": "must-not-leak",
    }
    gate = build_productization_gate(
        provider_status_fn=MagicMock(return_value=_ready_authoring_provider()),
        smoke_fn=MagicMock(return_value=smoke),
        schema_status_fn=MagicMock(return_value={"status": "ready"}),
        execution_readiness_snapshot_fn=MagicMock(
            return_value=_ready_execution_snapshot()
        ),
    )

    assert gate["status"] == "ready"
    assert gate["degraded"] is True
    assert gate["planes"]["execution"]["status"] == "ready"
    assert gate["planes"]["authoring"]["status"] == "not_ready"
    assert "must-not-leak" not in str(gate)
    assert "sk-" + ("a" * 24) not in str(gate)


def test_productization_gate_requires_ready_execution_snapshot() -> None:
    from aichiver.cli.gate import build_productization_gate

    snapshot = {
        "execution_readiness": {
            "status": "not_ready",
            "checks": {"production_secret_configured": False},
        }
    }
    gate = build_productization_gate(
        provider_status_fn=MagicMock(return_value=_ready_authoring_provider()),
        smoke_fn=MagicMock(return_value=_ready_authoring_smoke()),
        schema_status_fn=MagicMock(return_value={"status": "ready"}),
        execution_readiness_snapshot_fn=MagicMock(return_value=snapshot),
    )

    assert gate["status"] == "not_ready"
    assert gate["planes"]["execution"]["checks"] == {
        "schema_ready": True,
        "execution_readiness_ready": False,
    }
    assert gate["reasons"] == ["Execution is not ready"]
    assert gate["execution_readiness"] == snapshot


def test_productization_gate_reports_schema_drift() -> None:
    from aichiver.cli.gate import build_productization_gate

    schema = {"status": "not_ready", "current_revision": None}
    gate = build_productization_gate(
        provider_status_fn=MagicMock(return_value=_ready_authoring_provider()),
        smoke_fn=MagicMock(return_value=_ready_authoring_smoke()),
        schema_status_fn=MagicMock(return_value=schema),
        execution_readiness_snapshot_fn=MagicMock(
            return_value=_ready_execution_snapshot()
        ),
    )

    assert gate["status"] == "not_ready"
    assert gate["planes"]["execution"]["checks"]["schema_ready"] is False
    assert gate["reasons"] == ["Database schema is not current"]
    assert gate["schema"] == schema


def test_productization_gate_returns_structured_execution_readiness_error() -> None:
    from aichiver.cli.gate import build_productization_gate

    gate = build_productization_gate(
        provider_status_fn=MagicMock(return_value=_ready_authoring_provider()),
        smoke_fn=MagicMock(return_value=_ready_authoring_smoke()),
        schema_status_fn=MagicMock(return_value={"status": "ready"}),
        execution_readiness_snapshot_fn=MagicMock(
            side_effect=RuntimeError("database unavailable for sk-" + ("a" * 24))
        ),
    )

    assert gate["status"] == "not_ready"
    assert gate["reasons"] == ["Execution readiness snapshot failed"]
    assert gate["execution_readiness"] == {
        "status": "error",
        "error_kind": "RuntimeError",
        "message": "database unavailable for [REDACTED]",
    }


def test_provider_probe_exception_only_degrades_authoring_plane() -> None:
    from aichiver.cli.gate import build_productization_gate

    gate = build_productization_gate(
        provider_status_fn=MagicMock(side_effect=OSError("provider unavailable")),
        smoke_fn=MagicMock(side_effect=OSError("smoke unavailable")),
        schema_status_fn=MagicMock(return_value={"status": "ready"}),
        execution_readiness_snapshot_fn=MagicMock(
            return_value=_ready_execution_snapshot()
        ),
    )

    assert gate["status"] == "ready"
    assert gate["degraded"] is True
    assert gate["planes"]["execution"]["status"] == "ready"
    assert gate["planes"]["authoring"]["status"] == "not_ready"


def test_build_ai_provider_smoke_reports_cli_version(monkeypatch) -> None:
    from aichiver.cli.gate import build_ai_provider_smoke

    monkeypatch.setenv("AICHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setattr(
        "aichiver.cli.gate.shutil.which", lambda binary: "/usr/bin/codex"
    )
    result = build_ai_provider_smoke(
        runner=lambda: SimpleNamespace(
            returncode=0, stdout="codex 0.137.0\n", stderr=""
        )
    )
    assert result["status"] == "ok"
    assert result["summary_present"] is True
    assert result["transport"] == "cli"
    assert result["version"] == "codex 0.137.0"
    assert result["provider_status"]["binary"] == "codex"


def test_build_ai_provider_smoke_reports_missing_binary(monkeypatch) -> None:
    from aichiver.cli.gate import build_ai_provider_smoke

    monkeypatch.setenv("AICHIVER_LLM_CLI_PROVIDER", "claude")
    monkeypatch.setattr("aichiver.cli.gate.shutil.which", lambda binary: None)
    result = build_ai_provider_smoke()
    assert result["status"] == "error"
    assert result["stage"] == "which"
    assert result["summary_present"] is False
    assert result["provider_status"]["binary"] == "claude"


def test_build_ai_provider_smoke_reports_small_prompt_as_unsupported() -> None:
    from aichiver.cli.gate import build_ai_provider_smoke

    result = build_ai_provider_smoke(mode="small-prompt")

    assert result["status"] == "error"
    assert result["stage"] == "small_prompt"
    assert result["error_kind"] == "UnsupportedProbe"
    assert result["summary_present"] is False


def test_build_ai_provider_smoke_can_run_site_ai_agent_preflight() -> None:
    from aichiver.cli.gate import build_ai_provider_smoke

    with patch(
        "aichiver.cli.gate.build_site_ai_agent_preflight",
        return_value={"status": "ready"},
    ):
        result = build_ai_provider_smoke(mode="site-ai-agent-preflight")

    assert result["status"] == "ok"
    assert result["stage"] == "site_ai_agent_preflight"
    assert result["summary_present"] is True


def test_build_ai_provider_smoke_redacts_secret_shaped_failure_messages(
    monkeypatch,
) -> None:
    from aichiver.cli.gate import build_ai_provider_smoke

    monkeypatch.setattr(
        "aichiver.cli.gate.shutil.which", lambda binary: "/usr/bin/codex"
    )
    leaked_key = "sk-" + "a" * 40

    def boom():
        raise RuntimeError(f"boom {leaked_key}")

    result = build_ai_provider_smoke(runner=boom)
    assert result["status"] == "error"
    assert result["summary_present"] is False
    assert leaked_key not in str(result)
