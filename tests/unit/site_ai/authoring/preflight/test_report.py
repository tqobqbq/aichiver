from __future__ import annotations

from types import SimpleNamespace

from aichiver.site_ai.authoring.preflight.report import build_site_ai_agent_preflight


def test_site_ai_agent_preflight_ready(monkeypatch, tmp_path) -> None:
    repo = tmp_path / "repo"
    reference = tmp_path / "reference"
    run_root = tmp_path / ".aichiver-site-ai" / "runs"
    repo.mkdir()
    reference.mkdir()
    reference_sha256 = "d" * 64
    monkeypatch.setenv("AICHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.providers.shutil.which",
        lambda binary: f"/usr/bin/{binary}",
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.paths.agent_repo_root", lambda: str(repo)
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.paths.authoring_run_root",
        lambda: str(run_root),
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.providers._codex_permission_profile_status",
        lambda _binary, **_kwargs: {
            "status": "ready",
            "profile": "aichiver_site_ai_isolated",
            "checks": {"physical_boundary": True},
        },
    )

    def runner(argv, **_kwargs):
        if argv[-1] == "--show-toplevel":
            return SimpleNamespace(returncode=0, stdout=str(repo), stderr="")
        return SimpleNamespace(returncode=0, stdout="a" * 40, stderr="")

    result = build_site_ai_agent_preflight(
        "postgresql://site_ai_data:secret@db/aichiver",
        agent_reference_root=reference,
        agent_reference_sha256=reference_sha256,
        runner=runner,
        authoring_cgroup_root=tmp_path / "host-cgroup",
    )

    assert result["status"] == "ready"
    assert result["checks"]["cli_provider_ready"] is True
    assert result["checks"]["mcp_server_available"] is True
    assert result["mcp"]["checks"] == {
        "build_surface_exact": True,
        "build_direct_schemas": True,
        "unknown_context_phase_rejected": True,
        "missing_context_phase_rejected": True,
        "stdio_runtime_source_binding": True,
        "stdio_initialize_and_tools_list": True,
    }
    assert result["mcp"]["stdio_restart"] == {
        "attempts": 2,
        "all_ready": True,
    }
    assert result["mcp"]["runtime_source"] == {
        "pinned": True,
        "sha256": reference_sha256,
    }
    assert result["checks"]["database_url_configured"] is True
    assert result["checks"]["draft_root_outside_repo"] is True
    assert "quota" not in result
    assert "secret" not in str(result)


def test_site_ai_agent_preflight_reports_missing_database_url(
    monkeypatch, tmp_path
) -> None:
    repo = tmp_path / "repo"
    run_root = tmp_path / ".aichiver-site-ai" / "runs"
    repo.mkdir()
    monkeypatch.setenv("AICHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.providers.shutil.which",
        lambda _binary: "/usr/bin/codex",
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.paths.agent_repo_root", lambda: str(repo)
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.paths.authoring_run_root",
        lambda: str(run_root),
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.providers._codex_permission_profile_status",
        lambda _binary, **_kwargs: {
            "status": "ready",
            "profile": "aichiver_site_ai_isolated",
            "checks": {"physical_boundary": True},
        },
    )

    def runner(argv, **_kwargs):
        if argv[-1] == "--show-toplevel":
            return SimpleNamespace(returncode=0, stdout=str(repo), stderr="")
        return SimpleNamespace(returncode=0, stdout="b" * 40, stderr="")

    result = build_site_ai_agent_preflight(
        None,
        runner=runner,
        authoring_cgroup_root=tmp_path / "host-cgroup",
    )

    assert result["status"] == "not_ready"
    assert result["checks"]["database_url_configured"] is False
    assert "AICHIVER_DATABASE_URL is not configured" in result["reasons"]
