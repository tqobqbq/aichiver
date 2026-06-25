from __future__ import annotations

from types import SimpleNamespace

from webarchiver.site_ai.preflight import build_site_ai_agent_preflight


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

    def runner(argv, **_kwargs):
        if argv[-1] == "--show-toplevel":
            return SimpleNamespace(returncode=0, stdout=str(repo), stderr="")
        return SimpleNamespace(returncode=0, stdout="a" * 40, stderr="")

    result = build_site_ai_agent_preflight(runner=runner)

    assert result["status"] == "ready"
    assert result["checks"]["cli_provider_ready"] is True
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

    def runner(argv, **_kwargs):
        if argv[-1] == "--show-toplevel":
            return SimpleNamespace(returncode=0, stdout=str(repo), stderr="")
        return SimpleNamespace(returncode=0, stdout="b" * 40, stderr="")

    result = build_site_ai_agent_preflight(runner=runner)

    assert result["status"] == "not_ready"
    assert result["checks"]["low_privilege_db_url_configured"] is False
    assert "WEBARCHIVER_SITE_AI_AGENT_DATABASE_URL is not configured" in result["reasons"]
