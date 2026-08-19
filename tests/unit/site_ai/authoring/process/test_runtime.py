from __future__ import annotations

import pytest

from aichiver.site_ai.authoring.process.runtime import (
    CliRuntimeConfigError,
    build_sandbox_provider_status,
    resolve_sandbox_provider,
    wrap_with_sandbox,
)


def test_resolve_sandbox_provider_defaults_to_none(monkeypatch) -> None:
    monkeypatch.delenv("AICHIVER_LLM_CLI_SANDBOX_PROVIDER", raising=False)
    assert resolve_sandbox_provider() == "none"
    assert resolve_sandbox_provider("none") == "none"


def test_resolve_sandbox_provider_rejects_known_but_unimplemented() -> None:
    with pytest.raises(CliRuntimeConfigError, match="not enabled in v1"):
        resolve_sandbox_provider("bubblewrap")
    with pytest.raises(CliRuntimeConfigError, match="not enabled in v1"):
        resolve_sandbox_provider("container")


def test_resolve_sandbox_provider_rejects_unknown() -> None:
    with pytest.raises(CliRuntimeConfigError, match="unknown"):
        resolve_sandbox_provider("firejail")


def test_wrap_with_sandbox_is_identity_for_none() -> None:
    argv = ["codex", "exec", "-"]
    assert wrap_with_sandbox(argv, provider="none") == argv


def test_build_sandbox_provider_status_reports_supported_none() -> None:
    assert build_sandbox_provider_status("none") == {
        "profile": "aichiver-outer-sandbox-provider-v1",
        "status": "configured",
        "provider": "none",
        "outer_sandbox_enabled": False,
        "fail_closed": True,
        "runtime_boundary": "local_process_cli",
        "supported_providers": ["none"],
        "known_providers": ["bubblewrap", "container", "none"],
        "limitations": [
            "outer_sandbox_provider_none_only",
            "no_os_container_sandbox",
            "no_global_network_egress_policy",
        ],
    }


def test_build_sandbox_provider_status_reports_known_unsupported_provider() -> None:
    status = build_sandbox_provider_status("container")

    assert status["status"] == "unsupported"
    assert status["provider"] == "container"
    assert status["outer_sandbox_enabled"] is False
    assert status["fail_closed"] is True
    assert "unsupported_outer_sandbox_provider_fail_closed" in status["limitations"]
    assert status["error_kind"] == "CliRuntimeConfigError"
