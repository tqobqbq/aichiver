from __future__ import annotations

from pathlib import Path

from aichiver.site_ai.authoring.generation.capabilities import (
    DirectAuthoringCapabilities,
)
from aichiver.site_ai.authoring.preflight import report


def _capabilities(tmp_path: Path) -> DirectAuthoringCapabilities:
    source = tmp_path / "source"
    approved = tmp_path / "approved"
    packfiles = tmp_path / "packfiles"
    for path in (source, approved, packfiles):
        path.mkdir()
    return DirectAuthoringCapabilities(
        application_dsn="postgresql://author:secret@db/aichiver",
        artifact_packfile_root=packfiles,
        approved_knowledge_root=approved,
        source_read_paths=(source,),
    )


def _paths(monkeypatch) -> None:
    monkeypatch.setattr(
        report,
        "_path_status",
        lambda: {"run_root_outside_repo": True},
    )
    monkeypatch.setattr(
        report,
        "_instruction_ancestry_status",
        lambda: {"status": "ready"},
    )


def test_site_ai_agent_preflight_requires_observed_direct_capabilities(
    monkeypatch,
    tmp_path: Path,
) -> None:
    capabilities = _capabilities(tmp_path)
    _paths(monkeypatch)
    monkeypatch.setattr(
        report,
        "_provider_status",
        lambda **_kwargs: {
            "status": "ready",
            "permission_profile": {
                "status": "ready",
                "checks": {
                    "direct_production_sql": True,
                    "candidate_workspace_writable": True,
                    "direct_network_enabled": True,
                    "custom_mcp_servers_absent": True,
                    "raw_packfile_path_available": True,
                },
            },
        },
    )

    result = report.build_site_ai_agent_preflight(
        capabilities,
        authoring_cgroup_root=tmp_path / "host-cgroup",
    )

    assert result["status"] == "ready"
    assert all(result["checks"].values())
    assert result["database"]["configured"] is True
    assert "secret" not in repr(result)


def test_site_ai_agent_preflight_does_not_treat_dsn_presence_as_sql_proof(
    monkeypatch,
    tmp_path: Path,
) -> None:
    capabilities = _capabilities(tmp_path)
    _paths(monkeypatch)
    monkeypatch.setattr(
        report,
        "_provider_status",
        lambda **_kwargs: {
            "status": "not_ready",
            "permission_profile": {
                "status": "not_ready",
                "checks": {
                    "direct_production_sql": False,
                    "candidate_workspace_writable": True,
                    "direct_network_enabled": True,
                    "custom_mcp_servers_absent": True,
                    "raw_packfile_path_available": True,
                },
            },
        },
    )

    result = report.build_site_ai_agent_preflight(
        capabilities,
        authoring_cgroup_root=tmp_path / "host-cgroup",
    )

    assert result["database"]["configured"] is True
    assert result["checks"]["direct_production_sql"] is False
    assert result["status"] == "not_ready"
    assert "application DSN is not usable inside Codex sandbox" in result["reasons"]
