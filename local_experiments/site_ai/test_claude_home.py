import json

from local_experiments.site_ai.claude_home import prepare_claude_home


def test_home_retains_inference_inputs_without_inheriting_instructions_or_history(tmp_path, monkeypatch):
    monkeypatch.delenv("CODEX_CA_CERTIFICATE", raising=False)
    source = tmp_path / "original"
    source.mkdir()
    (source / "settings.json").write_text(json.dumps({
        "env": {"ANTHROPIC_BASE_URL": "https://provider.invalid"},
        "alwaysThinkingEnabled": True,
        "ultracode": True,
        "modelSettings": {"haiku": {"effortLevel": "low"}},
        "hooks": {"SessionStart": "unapproved instruction"},
    }))
    (source / ".credentials.json").write_text('{"fake_auth":"test"}')
    (source / "CLAUDE.md").write_text("prior experiment answer")
    (source / "history.jsonl").write_text("old session")
    target = tmp_path / "round"

    assert prepare_claude_home(target, source=source) == {"CLAUDE_CONFIG_DIR": str(target)}
    settings = json.loads((target / "settings.json").read_text())
    assert settings == {
        "env": {"ANTHROPIC_BASE_URL": "https://provider.invalid"},
        "alwaysThinkingEnabled": True,
        "ultracode": False,
        "autoMemoryEnabled": False,
    }
    assert (target / ".credentials.json").read_bytes() == (source / ".credentials.json").read_bytes()
    assert {path.name for path in target.iterdir()} == {"settings.json", ".credentials.json"}
