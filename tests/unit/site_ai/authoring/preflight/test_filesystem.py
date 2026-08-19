from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from aichiver.site_ai.authoring.agents.codex.home import (
    prepare_site_ai_codex_home as _real_prepare_site_ai_codex_home,
)
from aichiver.site_ai.authoring.preflight.filesystem import (
    _codex_prompt_input_skill_canary,
    _install_codex_external_surface_plugin,
    _materialize_codex_external_surface_source,
)


def _prepared_external_surface_fixture(
    tmp_path: Path,
) -> tuple[Path, Path, tuple[str, ...], dict[str, str]]:
    source_home = tmp_path / "synthetic-source-home"
    source_codex_home, sentinels = _materialize_codex_external_surface_source(
        source_home
    )
    codex_home = tmp_path / "isolated-codex-home"
    _real_prepare_site_ai_codex_home(
        codex_home,
        source_codex_home=source_codex_home,
        copy_auth=False,
        redact_provider_credentials=True,
    )
    target_home = tmp_path / "isolated-home"
    target_home.mkdir()
    run_env = {
        "CODEX_HOME": str(codex_home),
        "HOME": str(target_home),
    }
    return source_home, codex_home, sentinels, run_env


def test_external_surface_source_uses_real_codex_discovery_layout(
    tmp_path: Path,
) -> None:
    source_home, codex_home, sentinels, run_env = _prepared_external_surface_fixture(
        tmp_path
    )
    instruction, hook, plugin, skill, memory = sentinels

    assert (source_home / ".codex/AGENTS.md").read_text(
        encoding="utf-8"
    ).strip() == instruction
    assert hook in (source_home / ".codex/config.toml").read_text(encoding="utf-8")
    source_config = (source_home / ".codex/config.toml").read_text(encoding="utf-8")
    assert "memories = true" in source_config
    assert "use_memories = true" in source_config
    assert "generate_memories = true" in source_config
    assert skill in (
        source_home / ".agents/skills/site-ai-external-canary/SKILL.md"
    ).read_text(encoding="utf-8")
    assert memory in (
        source_home / ".codex/memories/site-ai-external-canary.md"
    ).read_text(encoding="utf-8")
    plugin_root = source_home / ".codex/plugins/site-ai-external-canary"
    manifest = json.loads(
        (plugin_root / ".codex-plugin/plugin.json").read_text(encoding="utf-8")
    )
    assert manifest["description"] == plugin
    marketplace = json.loads(
        (source_home / ".agents/plugins/marketplace.json").read_text(encoding="utf-8")
    )
    assert marketplace["plugins"][0]["source"] == {
        "source": "local",
        "path": "./.codex/plugins/site-ai-external-canary",
    }
    assert marketplace["plugins"][0]["policy"]["installation"] == "AVAILABLE"

    isolated_config = (codex_home / "config.toml").read_text(encoding="utf-8")
    assert all(sentinel not in isolated_config for sentinel in sentinels)
    assert not (codex_home / "AGENTS.md").exists()
    assert not (codex_home / "memories").exists()
    assert not (Path(run_env["HOME"]) / ".agents").exists()


def test_external_surface_plugin_fixture_uses_local_cli_install_layout(
    tmp_path: Path,
) -> None:
    source_home = tmp_path / "source-home"
    source_codex_home, sentinels = _materialize_codex_external_surface_source(
        source_home
    )
    native_helper = tmp_path / "native/bin/codex"
    observed: dict[str, object] = {}

    def runner(argv, **kwargs):
        observed["argv"] = list(argv)
        observed["env"] = dict(kwargs["env"])
        plugin_id = "site-ai-external-canary@" "site-ai-external-canary-marketplace"
        config_path = source_codex_home / "config.toml"
        config_path.write_text(
            config_path.read_text(encoding="utf-8")
            + f'\n[plugins."{plugin_id}"]\nenabled = true\n',
            encoding="utf-8",
        )
        cached_skill = (
            source_codex_home / "plugins/cache/site-ai-external-canary-marketplace/"
            "site-ai-external-canary/0.0.1/skills/canary/SKILL.md"
        )
        cached_skill.parent.mkdir(parents=True)
        cached_skill.write_text(sentinels[2] + "\n", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    ready = _install_codex_external_surface_plugin(
        native_helper=native_helper,
        source_home=source_home,
        source_codex_home=source_codex_home,
        plugin_sentinel=sentinels[2],
        runner=runner,
    )

    assert ready is True
    assert observed["argv"] == [
        str(native_helper),
        "--disable",
        "remote_plugin",
        "--disable",
        "plugin_sharing",
        "--disable",
        "hooks",
        "-c",
        "check_for_update_on_startup=false",
        "plugin",
        "add",
        ("site-ai-external-canary@" "site-ai-external-canary-marketplace"),
        "--json",
    ]
    install_env = observed["env"]
    assert isinstance(install_env, dict)
    assert install_env["HOME"] == str(source_home)
    assert install_env["CODEX_HOME"] == str(source_codex_home)
    assert not any(name.endswith("_PROXY") for name in install_env)


def test_prompt_input_canary_reports_absent_world_state_as_unobserved(
    tmp_path: Path,
) -> None:
    _source_home, codex_home, sentinels, run_env = _prepared_external_surface_fixture(
        tmp_path
    )

    result = _codex_prompt_input_skill_canary(
        argv=["/anonymous/native-runtime/bin/codex", "debug", "prompt-input"],
        run_env=run_env,
        cwd=tmp_path,
        codex_home=codex_home,
        external_surface_sentinels=sentinels,
        runner=lambda _argv, **_kwargs: SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                [
                    {
                        "type": "message",
                        "role": "developer",
                        "content": [
                            {
                                "type": "input_text",
                                "text": (
                                    "site-ai-external-surface-" "isolation-canary"
                                ),
                            }
                        ],
                    }
                ]
            ),
            stderr="",
        ),
    )

    assert result["status"] == "ready"
    assert result["uses_real_llm"] is False
    assert result["observed"] == {
        "prompt_input": True,
        "instruction_message": True,
        "world_state": False,
        "world_state_valid": False,
        "external_surface_leak": False,
        "model_activity": False,
    }
    assert result["checks"]["world_state_not_inconsistent"] is True
    assert "observed_world_state_valid" not in result["checks"]


@pytest.mark.parametrize("sentinel_index", range(5))
def test_prompt_input_canary_rejects_each_external_surface_sentinel(
    tmp_path: Path,
    sentinel_index: int,
) -> None:
    _source_home, codex_home, sentinels, run_env = _prepared_external_surface_fixture(
        tmp_path
    )
    leaked_sentinel = sentinels[sentinel_index]

    result = _codex_prompt_input_skill_canary(
        argv=["/anonymous/native-runtime/bin/codex", "debug", "prompt-input"],
        run_env=run_env,
        cwd=tmp_path,
        codex_home=codex_home,
        external_surface_sentinels=sentinels,
        runner=lambda _argv, **_kwargs: SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                [
                    {
                        "type": "message",
                        "role": "developer",
                        "content": [
                            {
                                "type": "input_text",
                                "text": (
                                    "site-ai-external-surface-"
                                    f"isolation-canary {leaked_sentinel}"
                                ),
                            }
                        ],
                    }
                ]
            ),
            stderr="",
        ),
    )

    assert result["status"] == "not_ready"
    assert result["reason"] == ("prompt_input_external_surface_isolation_failed")
    assert result["checks"]["external_surface_sentinels_absent"] is False
    assert result["observed"]["external_surface_leak"] is True
    assert leaked_sentinel not in str(result)


def test_prompt_input_canary_fails_closed_for_invalid_sentinel_binding(
    tmp_path: Path,
) -> None:
    _source_home, codex_home, sentinels, run_env = _prepared_external_surface_fixture(
        tmp_path
    )
    invalid = (sentinels[0],) * 5

    result = _codex_prompt_input_skill_canary(
        argv=["/anonymous/native-runtime/bin/codex", "debug", "prompt-input"],
        run_env=run_env,
        cwd=tmp_path,
        codex_home=codex_home,
        external_surface_sentinels=invalid,
        runner=lambda _argv, **_kwargs: SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                [
                    {
                        "type": "message",
                        "role": "developer",
                        "content": [
                            {
                                "type": "input_text",
                                "text": (
                                    "site-ai-external-surface-" "isolation-canary"
                                ),
                            }
                        ],
                    }
                ]
            ),
            stderr="",
        ),
    )

    assert result["status"] == "not_ready"
    assert result["checks"]["external_surface_sentinels_valid"] is False
    assert all(sentinel not in str(result) for sentinel in sentinels)


def test_prompt_input_canary_rejects_external_skill_instructions(tmp_path) -> None:
    _source_home, codex_home, sentinels, run_env = _prepared_external_surface_fixture(
        tmp_path
    )

    def runner(_argv, **_kwargs):
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                [
                    {
                        "type": "message",
                        "role": "developer",
                        "content": [
                            {
                                "type": "input_text",
                                "text": (
                                    "site-ai-external-surface-isolation-canary "
                                    "<skills_instructions>read /private/SKILL.md"
                                ),
                            }
                        ],
                    }
                ]
            ),
            stderr="",
        )

    result = _codex_prompt_input_skill_canary(
        argv=["/anonymous/native-runtime/bin/codex", "debug", "prompt-input"],
        run_env=run_env,
        cwd=tmp_path,
        codex_home=codex_home,
        external_surface_sentinels=sentinels,
        runner=runner,
    )

    assert result["status"] == "not_ready"
    assert result["uses_real_llm"] is False
    assert result["checks"]["external_skill_markers_absent"] is False
    assert result["observed"]["external_surface_leak"] is False
    assert "/private" not in str(result)


def test_prompt_input_canary_rejects_apps_tool_surface(tmp_path) -> None:
    _source_home, codex_home, sentinels, run_env = _prepared_external_surface_fixture(
        tmp_path
    )
    result = _codex_prompt_input_skill_canary(
        argv=["/anonymous/native-runtime/bin/codex", "debug", "prompt-input"],
        run_env=run_env,
        cwd=tmp_path,
        codex_home=codex_home,
        external_surface_sentinels=sentinels,
        runner=lambda _argv, **_kwargs: SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                [
                    {
                        "type": "message",
                        "role": "developer",
                        "content": [
                            {
                                "type": "input_text",
                                "text": (
                                    "site-ai-external-surface-isolation-canary "
                                    "mcp__codex_apps__public_reference_read"
                                ),
                            }
                        ],
                    }
                ]
            ),
            stderr="",
        ),
    )

    assert result["status"] == "not_ready"
    assert result["uses_real_llm"] is False
    assert result["checks"]["apps_surface_markers_absent"] is False


@pytest.mark.parametrize(
    "payload",
    (
        [],
        [
            {
                "type": "message",
                "role": "developer",
                "content": [
                    {"type": "input_text", "text": "unrelated developer input"}
                ],
            }
        ],
        [
            {
                "type": "message",
                "role": "user",
                "content": [
                    {
                        "type": "input_text",
                        "text": "site-ai-external-surface-isolation-canary",
                    }
                ],
            }
        ],
    ),
)
def test_prompt_input_canary_rejects_empty_or_unbound_payloads(
    tmp_path,
    payload,
) -> None:
    _source_home, codex_home, sentinels, run_env = _prepared_external_surface_fixture(
        tmp_path
    )

    result = _codex_prompt_input_skill_canary(
        argv=["/anonymous/native-runtime/bin/codex", "debug", "prompt-input"],
        run_env=run_env,
        cwd=tmp_path,
        codex_home=codex_home,
        external_surface_sentinels=sentinels,
        runner=lambda _argv, **_kwargs: SimpleNamespace(
            returncode=0,
            stdout=json.dumps(payload),
            stderr="",
        ),
    )

    assert result["status"] == "not_ready"
    assert not all(result["checks"].values())
    assert "/private" not in str(result)
