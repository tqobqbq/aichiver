from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path

import pytest

from local_experiments.site_ai.codex_home import prepare_codex_home


def _source(root: Path) -> Path:
    source = root / "operator-codex"
    source.mkdir()
    source.joinpath("config.toml").write_text('''
model = "operator-model"
model_provider = "selected"
model_reasoning_effort = "high"
service_tier = "default"
web_search = "live"
sandbox_mode = "danger-full-access"
developer_instructions = "private operator instructions"
model_instructions_file = "/private/prompt.md"
[features]
fast_mode = true
hooks = true
[model_providers.selected]
name = "Local provider"
base_url = "https://provider.invalid/v1"
env_key = "SELECTED_API_KEY"
wire_api = "responses"
[model_providers.unselected]
name = "Do not inherit"
[mcp_servers.private]
command = "private-mcp"
[hooks]
Stop = []
[plugins.private]
enabled = true
''', encoding="utf-8")
    source.joinpath("auth.json").write_text(json.dumps({"token": "private-auth"}), encoding="utf-8")
    source.joinpath("AGENTS.md").write_text("Private instructions", encoding="utf-8")
    source.joinpath("sessions").mkdir()
    source.joinpath("sessions", "prior.jsonl").write_text("Prior answer", encoding="utf-8")
    skill = source / "skills" / ".system" / "skill-creator"
    skill.mkdir(parents=True)
    skill.joinpath("SKILL.md").write_text("Private skill", encoding="utf-8")
    return source


def test_anonymous_home_preserves_provider_without_prior_context(tmp_path: Path) -> None:
    source = _source(tmp_path)
    source.joinpath(".env").write_text('''codex() (
  export CODEX_CA_CERTIFICATE='/system/ca.pem'
  HTTP_PROXY=http://provider-proxy:1234 \\
  HTTPS_PROXY=http://provider-proxy:1234 \\
  command codex "$@"
)
printf 'must never execute this file' > /somewhere
''', encoding="utf-8")
    original_home = os.environ.get("HOME")
    destination = tmp_path / "round" / "codex-home"
    environment = prepare_codex_home(destination, source=source, environment={
        "SELECTED_API_KEY": "private-key", "UNRELATED_SECRET": "not copied",
        "HOME": "/do-not-change", "HTTP_PROXY": "http://old-proxy:1",
    })
    config = tomllib.loads(destination.joinpath("config.toml").read_text())
    assert config["model"] == "operator-model"
    assert config["model_reasoning_effort"] == "high"
    assert config["service_tier"] == "default"
    assert config["web_search"] == "live"
    assert set(config["model_providers"]) == {"selected"}
    assert config["model_providers"]["selected"]["env_key"] == "SELECTED_API_KEY"
    assert not {"hooks", "mcp_servers", "plugins", "developer_instructions", "model_instructions_file"} & config.keys()
    assert config["project_doc_max_bytes"] == 0
    assert config["memories"] == {"generate_memories": False, "use_memories": False}
    assert config["features"]["hooks"] is False
    assert {"path": str(destination / "skills" / ".system" / "skill-creator"), "enabled": False} in config["skills"]["config"]
    assert {"path": str(destination / "skills" / ".system" / "skill-creator" / "SKILL.md"), "enabled": False} in config["skills"]["config"]
    assert environment == {
        "CODEX_HOME": str(destination), "SELECTED_API_KEY": "private-key",
        "HTTP_PROXY": "http://provider-proxy:1234", "HTTPS_PROXY": "http://provider-proxy:1234",
        "CODEX_CA_CERTIFICATE": "/system/ca.pem",
    }
    assert set(path.name for path in destination.iterdir()) == {"auth.json", "config.toml"}
    assert destination.joinpath("auth.json").read_bytes() == source.joinpath("auth.json").read_bytes()
    assert destination.stat().st_mode & 0o777 == 0o700
    assert destination.joinpath("auth.json").stat().st_mode & 0o777 == 0o600
    assert os.environ.get("HOME") == original_home


def test_rounds_have_independent_homes_and_do_not_reset_resumable_state(tmp_path: Path) -> None:
    source = _source(tmp_path)
    first = tmp_path / "first"
    second = tmp_path / "second"
    prepare_codex_home(first, source=source, environment={})
    first.joinpath("sessions").mkdir()
    session = first / "sessions" / "current.jsonl"
    session.write_text("same-round continuation", encoding="utf-8")
    prepare_codex_home(second, source=source, environment={})
    assert not second.joinpath("sessions").exists()
    with pytest.raises(FileExistsError):
        prepare_codex_home(first, source=source, environment={})
    assert session.read_text() == "same-round continuation"


def test_transport_wrapper_cannot_execute_substitution(tmp_path: Path) -> None:
    source = _source(tmp_path)
    marker = tmp_path / "executed"
    source.joinpath(".env").write_text(f'HTTP_PROXY="$(touch {marker})"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="literal"):
        prepare_codex_home(tmp_path / "round", source=source, environment={})
    assert not marker.exists()
    assert not tmp_path.joinpath("round").exists()


def test_symlinked_user_skills_disable_both_alias_and_resolved_paths(tmp_path: Path) -> None:
    source = _source(tmp_path)
    target = tmp_path / "external-skill"
    target.mkdir()
    target.joinpath("SKILL.md").write_text("Extra context", encoding="utf-8")
    alias = source / "skills" / "linked-skill"
    alias.symlink_to(target, target_is_directory=True)
    destination = tmp_path / "round"
    prepare_codex_home(destination, source=source, environment={})
    config = tomllib.loads(destination.joinpath("config.toml").read_text())
    disabled = {item["path"] for item in config["skills"]["config"] if item["enabled"] is False}
    assert str(alias / "SKILL.md") in disabled
    assert str(target / "SKILL.md") in disabled
