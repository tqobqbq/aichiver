from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.site_ai.mcp_meta import SiteAiMetaTools
from webarchiver.site_ai.preflight import (
    _codex_permission_profile_status,
    _build_direct_schemas_ready,
    _instruction_ancestry_status,
    _mcp_status,
    _provider_status,
    build_site_ai_agent_preflight,
)


@pytest.fixture(autouse=True)
def _successful_stdio_probe(monkeypatch) -> None:
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight.probe_mcp_stdio",
        lambda: {
            "profile": "webarchiver-site-ai-mcp-stdio-probe-v1",
            "status": "ok",
            "uses_real_llm": False,
            "transport": "stdio",
            "surface": {"status": "ok", "exact_surface": True},
        },
    )


def test_instruction_ancestry_probe_rejects_hidden_codex_documents(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "runtime"
    (tmp_path / "AGENTS.md").write_text("hidden", encoding="utf-8")
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight.site_ai_codex_anonymous_runtime_root",
        lambda: runtime_root,
    )

    result = _instruction_ancestry_status()

    assert result == {
        "status": "not_ready",
        "checked": True,
        "instruction_file_found": True,
    }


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

    missing_symbol = deepcopy(definitions)
    del missing_symbol["read_reference_file"]["inputSchema"]["properties"]["symbol"]
    assert _build_direct_schemas_ready(missing_symbol) is False

    optional_query = deepcopy(definitions)
    optional_query["search_reference_files"]["inputSchema"]["required"] = []
    assert _build_direct_schemas_ready(optional_query) is False

    missing_overwrite = deepcopy(definitions)
    del missing_overwrite["induce_page_codec"]["inputSchema"]["properties"][
        "overwrite"
    ]
    assert _build_direct_schemas_ready(missing_overwrite) is False

    unguarded_delete = deepcopy(definitions)
    unguarded_delete["delete_draft_files"]["inputSchema"]["properties"]["files"][
        "items"
    ]["required"] = ["path"]
    assert _build_direct_schemas_ready(unguarded_delete) is False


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


def test_preflight_mcp_surface_requires_real_stdio_handshake(monkeypatch) -> None:
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight.probe_mcp_stdio",
        lambda: {
            "profile": "webarchiver-site-ai-mcp-stdio-probe-v1",
            "status": "failed",
            "uses_real_llm": False,
            "transport": "stdio",
            "surface": {"status": "failed", "error": "timeout"},
        },
    )

    result = _mcp_status()

    assert result["status"] == "not_ready"
    assert result["checks"]["stdio_initialize_and_tools_list"] is False
    assert result["stdio"]["surface"] == {
        "status": "failed",
        "error": "timeout",
    }


def test_codex_permission_preflight_matches_read_only_supervisor(
    monkeypatch,
    tmp_path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[project]\nname='probe'\n")
    helper = tmp_path / "native-codex"
    captured: list[list[str]] = []
    canary_checks = {
        name: True
        for name in {
            "codex_auth_denied",
            "codex_config_denied",
            "codex_home_not_listable",
            "codex_home_parent_not_listable",
            "codex_sessions_denied",
            "direct_socket_blocked",
            "etc_denied",
            "native_helper_readable",
            "old_runtime_denied",
            "outside_marker_denied",
            "proc_init_environ_clean",
            "proc_init_root_escape_denied",
            "proc_self_environ_clean",
            "proc_self_root_escape_denied",
            "repository_denied",
            "rtk_readable_when_present",
            "source_codex_auth_denied",
            "source_codex_config_denied",
            "source_codex_home_rtk_only",
            "source_codex_sessions_denied",
            "workspace_create_blocked",
            "workspace_marker_write_blocked",
            "workspace_readable",
        }
    }

    monkeypatch.setattr(
        "webarchiver.site_ai.preflight._resolve_native_codex_helper",
        lambda _binary: helper,
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight._resolve_site_ai_codex_rtk_path",
        lambda: None,
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight._new_site_ai_codex_permission_profile",
        lambda: "webarchiver_site_ai_isolated_" + "a" * 32,
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight.agent_repo_root",
        lambda: str(repo),
    )

    def prepare_home(path, **_kwargs):
        Path(path).mkdir()
        return {}

    monkeypatch.setattr(
        "webarchiver.site_ai.preflight.prepare_site_ai_codex_home",
        prepare_home,
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight._assert_effective_site_ai_mcp_surface",
        lambda **_kwargs: None,
    )

    def runner(argv, **_kwargs):
        captured.append(argv)
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(canary_checks),
            stderr="",
        )

    result = _codex_permission_profile_status("/usr/bin/codex", runner=runner)

    assert result["status"] == "ready"
    assert result["checks"]["workspace_readable"] is True
    assert result["checks"]["workspace_marker_write_blocked"] is True
    assert result["checks"]["workspace_create_blocked"] is True
    config_values = [
        captured[0][index + 1]
        for index, value in enumerate(captured[0][:-1])
        if value == "-c"
    ]
    permission_config = next(
        value for value in config_values if value.startswith("permissions.")
    )
    assert '":workspace_roots"="read"' in permission_config
    assert '":workspace_roots"="write"' not in permission_config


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
        "stdio_initialize_and_tools_list": True,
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
