from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

from webarchiver.site_ai.mcp_meta import SiteAiMetaTools
from webarchiver.site_ai.preflight import (
    _author_direct_schemas_ready,
    _build_direct_schemas_ready,
    _write_direct_schemas_ready,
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


def test_preflight_rejects_a_widened_write_direct_schema() -> None:
    definitions = {
        item["name"]: item
        for item in SiteAiMetaTools(
            SimpleNamespace(phase="write")
        ).mcp_tool_definitions()
    }
    assert _write_direct_schemas_ready(definitions) is True

    widened = deepcopy(definitions)
    widened["validate_codec"]["inputSchema"]["properties"]["detail"] = {
        "type": "string"
    }

    assert _write_direct_schemas_ready(widened) is False


def test_preflight_requires_an_empty_author_mcp_surface() -> None:
    definitions = {
        item["name"]: item
        for item in SiteAiMetaTools(
            SimpleNamespace(phase="author")
        ).mcp_tool_definitions()
    }
    assert _author_direct_schemas_ready(definitions) is True

    widened = {
        "validate_codec": {
            "inputSchema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {},
                "required": [],
            }
        }
    }
    assert _author_direct_schemas_ready(widened) is False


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
    assert result["checks"]["mcp_server_available"] is True
    assert result["mcp"]["checks"] == {
        "author_critical_path": True,
        "author_direct_schemas": True,
        "author_induction_blocked": True,
        "build_critical_path": True,
        "build_direct_schemas": True,
        "phase_scoped_direct_surface": True,
        "select_evidence_bootstrap": True,
        "write_critical_path": True,
        "write_direct_schemas": True,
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

    def runner(argv, **_kwargs):
        if argv[-1] == "--show-toplevel":
            return SimpleNamespace(returncode=0, stdout=str(repo), stderr="")
        return SimpleNamespace(returncode=0, stdout="b" * 40, stderr="")

    result = build_site_ai_agent_preflight(runner=runner)

    assert result["status"] == "not_ready"
    assert result["checks"]["low_privilege_db_url_configured"] is False
    assert "WEBARCHIVER_SITE_AI_AGENT_DATABASE_URL is not configured" in result["reasons"]
