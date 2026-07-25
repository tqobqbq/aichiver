from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from webarchiver.site_ai.mcp_meta import SiteAiMetaTools
from webarchiver.site_ai.preflight import (
    _build_direct_schemas_ready,
    _provider_status,
    build_site_ai_agent_preflight,
)


def test_preflight_rejects_a_widened_build_validation_schema() -> None:
    definitions = {
        item["name"]: item
        for item in SiteAiMetaTools(
            SimpleNamespace(phase="build")
        ).mcp_tool_definitions()
    }
    assert _build_direct_schemas_ready(definitions) is True

    widened = deepcopy(definitions)
    widened["validate_draft"]["inputSchema"]["properties"]["draft_root"] = {
        "type": "string"
    }

    assert _build_direct_schemas_ready(widened) is False


@pytest.mark.parametrize(
    "context",
    [
        None,
        SimpleNamespace(),
        *(SimpleNamespace(phase=phase) for phase in (None, "", "select", "write", "author", "repair")),
    ],
)
def test_preflight_mcp_surface_rejects_missing_or_non_build_context(context) -> None:
    with pytest.raises(ValueError, match="autonomous build context"):
        SiteAiMetaTools(context)


def test_site_ai_agent_preflight_ready(monkeypatch, tmp_path) -> None:
    repo = tmp_path / "repo"
    run_root = tmp_path / ".webarchiver-site-ai" / "runs"
    repo.mkdir()
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_AGENT_DATABASE_URL", "postgresql://site_ai_agent:secret@db/webarchiver")
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setattr("webarchiver.site_ai.preflight.shutil.which", lambda binary: f"/usr/bin/{binary}")
    monkeypatch.setattr("webarchiver.site_ai.preflight.agent_repo_root", lambda: str(repo))
    monkeypatch.setattr("webarchiver.site_ai.preflight.agent_run_root", lambda: str(run_root))
    monkeypatch.setattr("webarchiver.site_ai.preflight._agent_max_drafts", lambda: 4)
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight._codex_permission_profile_status",
        lambda _binary, runner: {
            "status": "ready",
            "profile": "webarchiver_site_ai_isolated",
            "checks": {"physical_boundary": True},
        },
    )

    def runner(argv, **_kwargs):
        if argv[-1] == "--show-toplevel":
            return SimpleNamespace(returncode=0, stdout=str(repo), stderr="")
        return SimpleNamespace(returncode=0, stdout="a" * 40, stderr="")

    result = build_site_ai_agent_preflight(runner=runner)

    assert result["status"] == "ready"
    assert result["checks"]["cli_provider_ready"] is True
    assert result["checks"]["mcp_server_available"] is True
    assert result["mcp"]["checks"] == {
        "build_surface_exact": True,
        "build_direct_schemas": True,
        "unknown_context_phase_rejected": True,
        "missing_context_phase_rejected": True,
        "legacy_phase_env_rejected": True,
    }
    assert result["checks"]["low_privilege_db_url_configured"] is True
    assert result["checks"]["draft_root_outside_repo"] is True
    assert result["quota"]["available"] == 4
    assert "secret" not in str(result)


def test_site_ai_agent_preflight_reports_missing_low_privilege_db(monkeypatch, tmp_path) -> None:
    repo = tmp_path / "repo"
    run_root = tmp_path / ".webarchiver-site-ai" / "runs"
    repo.mkdir()
    monkeypatch.delenv("WEBARCHIVER_SITE_AI_AGENT_DATABASE_URL", raising=False)
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setattr("webarchiver.site_ai.preflight.shutil.which", lambda _binary: "/usr/bin/codex")
    monkeypatch.setattr("webarchiver.site_ai.preflight.agent_repo_root", lambda: str(repo))
    monkeypatch.setattr("webarchiver.site_ai.preflight.agent_run_root", lambda: str(run_root))
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight._codex_permission_profile_status",
        lambda _binary, runner: {
            "status": "ready",
            "profile": "webarchiver_site_ai_isolated",
            "checks": {"physical_boundary": True},
        },
    )

    def runner(argv, **_kwargs):
        if argv[-1] == "--show-toplevel":
            return SimpleNamespace(returncode=0, stdout=str(repo), stderr="")
        return SimpleNamespace(returncode=0, stdout="b" * 40, stderr="")

    result = build_site_ai_agent_preflight(runner=runner)

    assert result["status"] == "not_ready"
    assert result["checks"]["low_privilege_db_url_configured"] is False
    assert "WEBARCHIVER_SITE_AI_AGENT_DATABASE_URL is not configured" in result["reasons"]


def test_codex_provider_is_not_ready_when_permission_profile_fails(monkeypatch) -> None:
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight.shutil.which",
        lambda _binary: "/usr/bin/codex",
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight._codex_permission_profile_status",
        lambda _binary, runner: {
            "status": "not_ready",
            "profile": "webarchiver_site_ai_isolated",
            "reason": "native_codex_helper_unavailable",
        },
    )

    result = _provider_status(runner=lambda *_args, **_kwargs: None)

    assert result["status"] == "not_ready"
    assert result["reason"] == "codex_permission_profile_unavailable"
    assert result["permission_profile"]["reason"] == "native_codex_helper_unavailable"


def test_claude_provider_fails_closed_without_verified_write_boundary(monkeypatch) -> None:
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "claude")
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight.shutil.which",
        lambda _binary: "/usr/bin/claude",
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight._codex_permission_profile_status",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("Codex profile probe must not run")
        ),
    )

    result = _provider_status(runner=lambda *_args, **_kwargs: None)

    assert result["status"] == "not_ready"
    assert result["reason"] == "verified_os_write_isolation_unavailable"
    assert result["workspace_write"] == {
        "profile": "webarchiver-claude-workspace-write-v1",
        "status": "not_ready",
        "workspace_write_enabled": False,
        "os_write_boundary_verified": False,
        "canary_verified": False,
        "fail_closed": True,
        "reason": "verified_os_write_isolation_unavailable",
    }
    assert "permission_profile" not in result


def test_claude_provider_uses_the_configured_binary(monkeypatch) -> None:
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "claude")
    monkeypatch.setenv("WEBARCHIVER_CLAUDE_BIN", "/opt/claude/bin/claude1")
    observed: list[str] = []

    def which(binary: str) -> str:
        observed.append(binary)
        return binary

    monkeypatch.setattr("webarchiver.site_ai.preflight.shutil.which", which)

    result = _provider_status(runner=lambda *_args, **_kwargs: None)

    assert observed == ["/opt/claude/bin/claude1"]
    assert result["binary"] == "/opt/claude/bin/claude1"
    assert result["binary_path"] == "/opt/claude/bin/claude1"
