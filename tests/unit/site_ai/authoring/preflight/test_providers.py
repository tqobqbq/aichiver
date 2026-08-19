from __future__ import annotations

from pathlib import Path

import pytest

from aichiver.site_ai.authoring.preflight.providers import (
    _provider_status,
    build_authoring_provider_status,
)


def test_authoring_provider_status_is_a_lightweight_transport_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AICHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.providers.shutil.which",
        lambda binary: f"/usr/bin/{binary}",
    )

    assert build_authoring_provider_status() == {
        "status": "configured",
        "transport": "cli",
        "provider_name": "codex",
        "binary": "codex",
        "binary_path": "/usr/bin/codex",
        "transport_available": True,
    }


def test_authoring_provider_status_rejects_an_unknown_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AICHIVER_LLM_CLI_PROVIDER", "unknown")

    assert build_authoring_provider_status() == {
        "status": "not_configured",
        "transport": "cli",
        "provider_name": "unknown",
        "binary": None,
        "binary_path": None,
        "transport_available": False,
        "reason": "unsupported_cli_provider",
    }


def test_codex_provider_is_not_ready_when_permission_profile_fails(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("AICHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.providers.shutil.which",
        lambda _binary: "/usr/bin/codex",
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.providers._codex_permission_profile_status",
        lambda _binary, **_kwargs: {
            "status": "not_ready",
            "profile": "aichiver_site_ai_isolated",
            "reason": "native_codex_helper_unavailable",
        },
    )

    result = _provider_status(
        runner=lambda *_args, **_kwargs: None,
        authoring_cgroup_root=tmp_path / "host-cgroup",
    )

    assert result["status"] == "not_ready"
    assert result["reason"] == "codex_permission_profile_unavailable"
    assert result["permission_profile"]["reason"] == "native_codex_helper_unavailable"


def test_codex_provider_requires_explicit_host_cgroup_root(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    inherited_root = tmp_path / "inherited-must-not-be-used"
    monkeypatch.setenv("AICHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setenv(
        "AICHIVER_SITE_AI_AUTHORING_CGROUP_ROOT",
        str(inherited_root),
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.providers.shutil.which",
        lambda _binary: "/usr/bin/codex",
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.providers._codex_permission_profile_status",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("profile probe must not run without a host-only root")
        ),
    )

    result = _provider_status(runner=lambda *_args, **_kwargs: None)

    assert result["status"] == "not_ready"
    assert result["reason"] == "codex_permission_profile_unavailable"
    assert result["permission_profile"]["reason"] == (
        "authoring_cgroup_root_unavailable"
    )
    assert str(inherited_root) not in str(result)
    assert "AICHIVER_SITE_AI_AUTHORING_CGROUP_ROOT" not in str(result)


def test_codex_provider_preflight_rejects_unprojectable_stream_tool_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AICHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setenv(
        "AICHIVER_SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS",
        "257",
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.providers.shutil.which",
        lambda _binary: "/usr/bin/codex",
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.providers._codex_permission_profile_status",
        lambda _binary, **_kwargs: {
            "status": "ready",
            "profile": "aichiver_site_ai_isolated",
            "checks": {"physical_boundary": True},
        },
    )

    result = _provider_status(runner=lambda *_args, **_kwargs: None)

    assert result["status"] == "not_ready"
    assert result["reason"] == "codex_stream_budget_unavailable"
    assert result["stream_budget"]["configured"] is False
    assert result["stream_budget"]["invalid_fields"] == ["completed_tool_calls"]
    assert "completed_tool_calls" not in result["stream_budget"]["limits"]
    assert "257" not in str(result)


def test_time_only_preflight_reports_no_non_time_generation_limits(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("AICHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setenv(
        "AICHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    monkeypatch.setenv(
        "AICHIVER_SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS",
        "257",
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.providers.shutil.which",
        lambda _binary: "/usr/bin/codex",
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.providers._codex_permission_profile_status",
        lambda _binary, **_kwargs: {
            "status": "ready",
            "profile": "aichiver_site_ai_isolated",
            "checks": {"physical_boundary": True},
        },
    )

    result = _provider_status(
        runner=lambda *_args, **_kwargs: None,
        authoring_cgroup_root=tmp_path / "host-cgroup",
    )

    assert result["status"] == "ready"
    assert result["stream_budget"]["enforcement_mode"] == "telemetry_only"
    assert result["stream_budget"]["limits"] == {}
    assert result["stream_budget"]["selection_sources"] == {}
    assert result["stream_budget"]["substantive_progress_timeout_seconds"] is None


def test_claude_provider_fails_closed_without_verified_write_boundary(
    monkeypatch,
) -> None:
    monkeypatch.setenv("AICHIVER_LLM_CLI_PROVIDER", "claude")
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.providers.shutil.which",
        lambda _binary: "/usr/bin/claude",
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.providers._codex_permission_profile_status",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("Codex profile probe must not run")
        ),
    )

    result = _provider_status(runner=lambda *_args, **_kwargs: None)

    assert result["status"] == "not_ready"
    assert result["reason"] == "verified_os_write_isolation_unavailable"
    assert result["workspace_write"] == {
        "profile": "aichiver-claude-workspace-write-v1",
        "status": "not_ready",
        "workspace_write_enabled": False,
        "os_write_boundary_verified": False,
        "canary_verified": False,
        "fail_closed": True,
        "reason": "verified_os_write_isolation_unavailable",
    }
    assert "permission_profile" not in result


def test_claude_provider_uses_the_configured_binary(monkeypatch) -> None:
    monkeypatch.setenv("AICHIVER_LLM_CLI_PROVIDER", "claude")
    monkeypatch.setenv("AICHIVER_CLAUDE_BIN", "/opt/claude/bin/claude1")
    observed: list[str] = []

    def which(binary: str) -> str:
        observed.append(binary)
        return binary

    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.providers.shutil.which", which
    )

    result = _provider_status(runner=lambda *_args, **_kwargs: None)

    assert observed == ["/opt/claude/bin/claude1"]
    assert result["binary"] == "/opt/claude/bin/claude1"
    assert result["binary_path"] == "/opt/claude/bin/claude1"
