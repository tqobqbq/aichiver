from __future__ import annotations

from pathlib import Path

from aichiver.site_ai.authoring.agents.codex.permissions import (
    SITE_AI_CODEX_TOOL_GUARD_FRESH,
    _site_ai_codex_permission_profile_config,
    codex_tool_guard_result,
)


def test_native_profile_grants_direct_files_network_and_database_socket() -> None:
    config, audit = _site_ai_codex_permission_profile_config(
        sandbox="workspace-write",
        native_helper=Path("/opt/codex/bin/codex"),
        discover_rtk=False,
        profile_name="aichiver_site_ai_direct_0123456789abcdef",
        network_enabled=True,
        additional_read_paths=(Path("/srv/aichiver/source"), Path("/srv/packfiles")),
        additional_write_paths=(Path("/srv/proposals/current"),),
        allowed_network_domains=("*",),
        allowed_unix_sockets=(Path("/var/run/postgresql/.s.PGSQL.5432"),),
    )

    assert '"/srv/aichiver/source"="read"' in config
    assert '"/srv/packfiles"="read"' in config
    assert '"/srv/proposals/current"="write"' in config
    assert '"/run/postgresql/.s.PGSQL.5432"="read"' in config
    assert 'domains={"*"="allow"}' in config
    assert 'unix_sockets={"/run/postgresql/.s.PGSQL.5432"="allow"}' in config
    assert audit["workspace_access"] == "write"
    assert audit["direct_network_enabled"] is True
    assert audit["additional_read_paths"] == 2
    assert audit["additional_write_paths"] == 1
    assert audit["custom_mcp_servers"] == 0


def test_tool_guard_exposes_only_direct_exec_and_web_search() -> None:
    for name in ("exec", "web_search"):
        assert codex_tool_guard_result(
            {"tool_name": name},
            profile=SITE_AI_CODEX_TOOL_GUARD_FRESH,
        ) == {}

    for name in (
        "mcp__aichiver__anything",
        "mcp__codex_apps__github",
        "apply_patch",
        "write_stdin",
    ):
        result = codex_tool_guard_result(
            {"tool_name": name},
            profile=SITE_AI_CODEX_TOOL_GUARD_FRESH,
        )
        assert result["hookSpecificOutput"]["permissionDecision"] == "deny"
