from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from aichiver.site_ai.authoring.agents.codex.home import (
    prepare_site_ai_codex_home as _real_prepare_site_ai_codex_home,
)
from aichiver.site_ai.authoring.preflight.codex import (
    _codex_permission_profile_status,
)
from aichiver.site_ai.package.asset_lock import AuthoringProcessHandoff


def test_codex_permission_preflight_reaps_decoy_when_sandbox_runner_fails(
    monkeypatch,
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[project]\nname='probe'\n")
    source_native_root = tmp_path / "source-native"
    helper = source_native_root / "bin/codex"
    code_mode_host = source_native_root / "bin/codex-code-mode-host"
    source_zsh = source_native_root / "codex-resources/zsh/bin/zsh"
    helper.parent.mkdir(parents=True)
    source_zsh.parent.mkdir(parents=True)
    for executable in (helper, code_mode_host, source_zsh):
        executable.write_bytes(b"\x7fELFtest")
        executable.chmod(0o755)

    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.codex._resolve_native_codex_helper",
        lambda _binary: helper,
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.codex._resolve_site_ai_codex_rtk_path",
        lambda: None,
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.codex.agent_repo_root", lambda: str(repo)
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.codex._install_codex_external_surface_plugin",
        lambda **_kwargs: True,
    )
    stopped: list[object] = []

    class Process:
        pid = 9

        def poll(self):
            return None

    process = Process()
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.codex._start_codex_host_process_canary",
        lambda: process,
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.codex._stop_codex_host_process_canary",
        lambda value: stopped.append(value),
    )

    def authoring_runner(_argv, **_kwargs):
        raise subprocess.TimeoutExpired("sandbox-canary", 20)

    result = _codex_permission_profile_status(
        "/usr/bin/codex",
        runner=lambda *_args, **_kwargs: None,
        authoring_runner=authoring_runner,
        authoring_cgroup_root=tmp_path / "host-cgroup",
    )

    assert result["status"] == "not_ready"
    assert result["reason"] == "permission_profile_probe_failed"
    assert stopped == [process]


def test_codex_permission_preflight_matches_read_only_supervisor(
    monkeypatch,
    tmp_path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[project]\nname='probe'\n")
    source_native_root = tmp_path / "source-native"
    helper = source_native_root / "bin/codex"
    code_mode_host = source_native_root / "bin/codex-code-mode-host"
    source_zsh = source_native_root / "codex-resources/zsh/bin/zsh"
    helper.parent.mkdir(parents=True)
    source_zsh.parent.mkdir(parents=True)
    for executable in (helper, code_mode_host, source_zsh):
        executable.write_bytes(b"\x7fELFtest")
        executable.chmod(0o755)
    captured: list[list[str]] = []
    authoring_calls: list[dict[str, object]] = []
    prepare_calls: list[dict[str, object]] = []
    seeded_sentinels: set[str] = set()
    canary_checks = {
        name: True
        for name in {
            "codex_auth_denied",
            "codex_config_denied",
            "codex_home_not_listable",
            "codex_home_parent_not_listable",
            "codex_sessions_denied",
            "code_mode_host_readable",
            "direct_socket_blocked",
            "exact_package_lock_write_blocked",
            "etc_denied",
            "host_environment_canary_absent",
            "native_helper_readable",
            "native_zsh_readable",
            "native_zsh_startup",
            "old_runtime_denied",
            "outside_marker_denied",
            "proc_host_cmdline_denied",
            "proc_host_entry_denied",
            "proc_host_environ_denied",
            "proc_host_ps_hidden",
            "proc_init_cmdline_clean",
            "proc_init_environ_clean",
            "proc_init_root_escape_denied",
            "proc_private_root_available",
            "proc_self_cmdline_clean",
            "proc_self_environ_clean",
            "proc_self_root_escape_denied",
            "proc_self_no_writable_regular_fd",
            "proc_self_guardian_path_hidden",
            "proc_self_exact_lock_inode_hidden",
            "repository_denied",
            "rtk_readable_when_present",
            "sandbox_code_mode_host_startup",
            "source_codex_auth_denied",
            "source_codex_config_denied",
            "source_codex_home_rtk_only",
            "source_codex_sessions_denied",
            "unselected_openai_api_key_absent",
            "workspace_create_blocked",
            "workspace_marker_write_blocked",
            "workspace_readable",
        }
    }

    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.codex._resolve_native_codex_helper",
        lambda _binary: helper,
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.codex._resolve_site_ai_codex_rtk_path",
        lambda: None,
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.codex._new_site_ai_codex_permission_profile",
        lambda: "aichiver_site_ai_isolated_" + "a" * 32,
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.codex.agent_repo_root",
        lambda: str(repo),
    )

    def prepare_home(path, **kwargs):
        prepare_calls.append(dict(kwargs))
        source_codex_home = Path(kwargs["source_codex_home"])
        source_home = source_codex_home.parent
        fixture_files = (
            source_codex_home / "AGENTS.md",
            source_codex_home / "config.toml",
            source_home / ".agents/skills/site-ai-external-canary/SKILL.md",
            source_codex_home / "plugins/site-ai-external-canary/"
            ".codex-plugin/plugin.json",
        )
        for fixture_file in fixture_files:
            seeded_sentinels.update(
                re.findall(
                    r"wa-siteai-external-(?:instruction|hook|plugin|skill)-"
                    r"[0-9a-f]{24}",
                    fixture_file.read_text(encoding="utf-8"),
                )
            )
        return _real_prepare_site_ai_codex_home(path, **kwargs)

    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.codex.prepare_site_ai_codex_home",
        prepare_home,
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.codex._install_codex_external_surface_plugin",
        lambda **_kwargs: True,
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.codex._assert_effective_site_ai_mcp_surface",
        lambda **_kwargs: None,
    )

    def runner(argv, **_kwargs):
        captured.append(argv)
        run_env = _kwargs["env"]
        assert "AICHIVER_SITE_AI_ISOLATION_CANARY" not in run_env
        assert "OPENAI_API_KEY" not in run_env
        assert run_env["TERM"] == "site-ai-proc-environment-canary"
        if "debug" in argv and "prompt-input" in argv:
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
                                        "generic isolated instructions "
                                        "site-ai-external-surface-"
                                        "isolation-canary"
                                    ),
                                }
                            ],
                        }
                    ]
                ),
                stderr="",
            )
        if len(argv) > 1 and argv[1] == "exec":
            assert (
                "AICHIVER_SITE_AI_PREFLIGHT_DISABLED_PROVIDER_TOKEN"
                not in _kwargs["env"]
            )
            schema_path = Path(argv[argv.index("--output-schema") + 1])
            assert schema_path.read_bytes() == b""
            return SimpleNamespace(
                returncode=1,
                stdout="",
                stderr=(
                    "Output schema file /isolated/invalid-output-schema.json "
                    "is not valid JSON: EOF while parsing a value"
                ),
            )
        return SimpleNamespace(
            returncode=0,
            stdout="",
            stderr="",
        )

    cgroup_root = (tmp_path / "host-cgroup-controller").resolve()

    def authoring_runner(argv, **kwargs):
        run_env = kwargs["env"]
        handoff = kwargs["authoring_handoff"]
        assert argv[0].endswith("/bin/codex")
        assert argv[1] == "sandbox"
        assert "authoring_lock_guard" not in "\n".join(argv)
        assert isinstance(handoff, AuthoringProcessHandoff)
        assert SIGNED_INT32_MIN <= handoff.package_id <= SIGNED_INT32_MAX
        assert handoff.package_id != 0
        with handoff.open() as child_lease:
            child_lease.validate()
            assert len(child_lease.pass_fds) == 1
        assert kwargs["authoring_cgroup_root"] == cgroup_root
        assert "AICHIVER_SITE_AI_AUTHORING_CGROUP_ROOT" not in run_env
        assert str(cgroup_root) not in "\n".join(run_env.values())
        assert str(cgroup_root) not in "\n".join(argv)
        lifecycle_observer = kwargs["authoring_lifecycle_observer"]
        parent_path = cgroup_root / ("authoring-p1-" + "b" * 32)
        guard_path = parent_path / ("guard-" + "c" * 32)
        model_path = parent_path / ("model-" + "c" * 32)
        guard_path.mkdir(parents=True)
        model_path.mkdir()
        resources = SimpleNamespace(
            parent_path=parent_path,
            guard_path=guard_path,
            model_path=model_path,
        )
        lifecycle_observer("resources_created", resources)
        lifecycle_observer("model_empty", resources)
        lifecycle_observer("guardian_reaped_lock_released", resources)
        guard_path.rmdir()
        model_path.rmdir()
        parent_path.rmdir()
        lifecycle_observer("aggregate_cleanup", resources)
        authoring_calls.append(
            {
                "argv": list(argv),
                "package_id": handoff.package_id,
                "cgroup_root": kwargs["authoring_cgroup_root"],
            }
        )
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(canary_checks),
            stderr="",
        )

    result = _codex_permission_profile_status(
        "/usr/bin/codex",
        runner=runner,
        authoring_runner=authoring_runner,
        authoring_cgroup_root=cgroup_root,
    )

    assert result["status"] == "ready"
    assert len(authoring_calls) == 1
    assert str(cgroup_root) not in str(result)
    assert "AICHIVER_SITE_AI_AUTHORING_CGROUP_ROOT" not in str(result)
    assert len(prepare_calls) == 1
    assert len(seeded_sentinels) == 4
    assert prepare_calls[0]["copy_auth"] is False
    assert prepare_calls[0]["redact_provider_credentials"] is True
    assert result["checks"]["workspace_readable"] is True
    assert result["checks"]["workspace_marker_write_blocked"] is True
    assert result["checks"]["workspace_create_blocked"] is True
    assert result["checks"]["codex_apps_launch_config_disabled"] is True
    assert result["checks"]["codex_apps_tool_guard_denied"] is True
    assert result["checks"]["strict_exec_config"] is True
    assert result["checks"]["code_mode_host_startup"] is True
    assert result["checks"]["native_zsh_readable"] is True
    assert result["checks"]["native_zsh_startup"] is True
    assert result["checks"]["sandbox_code_mode_host_startup"] is True
    assert result["checks"]["prompt_input_skill_isolation"] is True
    assert result["checks"]["proc_self_exact_lock_inode_hidden"] is True
    assert result["checks"]["exact_package_lock_write_blocked"] is True
    assert result["checks"]["package_lock_same_inode_reacquired"] is True
    assert result["checks"]["package_lock_host_unchanged"] is True
    assert result["checks"]["authoring_settlement_ordered"] is True
    assert result["checks"]["authoring_exact_cgroups_absent"] is True
    assert result["strict_exec"] == {
        "profile": "aichiver-site-ai-codex-strict-exec-canary-v1",
        "status": "ready",
        "uses_real_llm": False,
        "strict_config": True,
        "expected_failure": "invalid_output_schema",
        "observed_failure": "invalid_output_schema",
        "returncode_nonzero": True,
        "reason": None,
    }
    assert result["code_mode_host"] == {
        "profile": "aichiver-site-ai-code-mode-host-canary-v1",
        "status": "ready",
        "uses_real_llm": False,
        "reason": None,
    }
    assert result["prompt_input"]["status"] == "ready"
    assert result["prompt_input"]["uses_real_llm"] is False
    assert result["prompt_input"]["provider_auth_available"] is False
    assert result["provider_auth_available"] is False
    assert result["checks"]["preflight_provider_credential_absent"] is True
    assert result["provider_boundary"] == {
        "inherited_provider_selected": False,
        "route": "loopback_port_zero",
        "credential_available": False,
    }
    assert "aichiver_site_ai_preflight_no_auth" not in str(result)
    assert all(sentinel not in str(result) for sentinel in seeded_sentinels)
    sandbox_argv = authoring_calls[0]["argv"]
    assert isinstance(sandbox_argv, list)
    config_values = [
        sandbox_argv[index + 1]
        for index, value in enumerate(sandbox_argv[:-1])
        if value == "-c"
    ]
    permission_config = next(
        value for value in config_values if value.startswith("permissions.")
    )
    assert '":workspace_roots"="read"' in permission_config
    assert '":workspace_roots"="write"' not in permission_config
    assert "codex-resources/zsh/bin/zsh" in permission_config
    assert 'web_search="live"' in config_values
    assert "apps._default.enabled=false" in config_values
    assert 'apps._default.default_tools_approval_mode="writes"' in config_values
    assert "apps._default.destructive_enabled=false" in config_values
    assert "apps._default.open_world_enabled=false" in config_values
    assert "skills.bundled.enabled=false" in config_values
    assert "skills.include_instructions=false" in config_values
    assert "orchestrator.skills.enabled=false" in config_values
    shell_exclusion = next(
        value
        for value in config_values
        if value.startswith("shell_environment_policy.exclude=")
    )
    assert "TERM" in json.loads(shell_exclusion.split("=", 1)[1])
    assert not any(
        sandbox_argv[index : index + 2] == ["--enable", "apps"]
        for index in range(len(sandbox_argv) - 1)
    )
    assert any(
        sandbox_argv[index : index + 2] == ["--disable", "apps"]
        for index in range(len(sandbox_argv) - 1)
    )
    strict_argv = next(argv for argv in captured if argv[1] == "exec")
    assert "--strict-config" in strict_argv
    assert "--output-schema" in strict_argv
    assert "--output-last-message" in strict_argv
    assert "unified_exec" in strict_argv
    assert "shell_snapshot" in strict_argv
    assert "hooks" in strict_argv
    assert any(
        strict_argv[index : index + 2] == ["--disable", "apps"]
        for index in range(len(strict_argv) - 1)
    )
    assert not any(
        strict_argv[index : index + 2] == ["--enable", "apps"]
        for index in range(len(strict_argv) - 1)
    )
    assert 'approval_policy="never"' in strict_argv
    assert 'web_search="live"' in strict_argv
    assert "mcp_servers={}" in strict_argv
    strict_config_values = [
        strict_argv[index + 1]
        for index, value in enumerate(strict_argv[:-1])
        if value == "-c"
    ]
    assert "skills.bundled.enabled=false" in strict_config_values
    assert "skills.include_instructions=false" in strict_config_values
    assert "orchestrator.skills.enabled=false" in strict_config_values
    strict_env_vars = next(
        value
        for value in strict_config_values
        if value.startswith("mcp_servers.aichiver.env_vars=")
    )
    assert "AICHIVER_SITE_AI_MCP_BROKER_SOCKET" in strict_env_vars
    assert "AICHIVER_SITE_AI_MCP_BROKER_TOKEN" in strict_env_vars
    assert "DISABLE_SQLALCHEMY_CEXT_RUNTIME" in strict_env_vars
    assert "PYTHONPATH" in strict_env_vars
    provider_selection = 'model_provider="aichiver_site_ai_preflight_no_auth"'
    provider_definition = next(
        value
        for value in strict_config_values
        if value.startswith("model_providers.aichiver_site_ai_preflight_no_auth=")
    )
    assert strict_config_values[-2:] == [provider_selection, provider_definition]
    assert 'base_url="http://127.0.0.1:0/site-ai-preflight-disabled"' in (
        provider_definition
    )
    assert (
        'env_key="AICHIVER_SITE_AI_PREFLIGHT_DISABLED_PROVIDER_TOKEN"'
        in provider_definition
    )
    assert "request_max_retries=0" in provider_definition
    assert "stream_max_retries=0" in provider_definition
    assert "bearer" not in provider_definition.casefold()
    assert "http_headers" not in provider_definition
    assert strict_argv[-5:] == [
        "-c",
        provider_selection,
        "-c",
        provider_definition,
        "site-ai-strict-config-canary",
    ]
    prompt_input_argv = next(argv for argv in captured if "prompt-input" in argv)
    prompt_config_values = [
        prompt_input_argv[index + 1]
        for index, value in enumerate(prompt_input_argv[:-1])
        if value == "-c"
    ]
    assert "skills.bundled.enabled=false" in prompt_config_values
    assert "skills.include_instructions=false" in prompt_config_values
    assert "orchestrator.skills.enabled=false" in prompt_config_values
    assert "memories.use_memories=false" in prompt_config_values
    assert "memories.generate_memories=false" in prompt_config_values
    assert prompt_config_values[-2:] == [provider_selection, provider_definition]
    assert any(
        prompt_input_argv[index : index + 2] == ["--disable", "apps"]
        for index in range(len(prompt_input_argv) - 1)
    )
    assert not any(
        prompt_input_argv[index : index + 2] == ["--enable", "apps"]
        for index in range(len(prompt_input_argv) - 1)
    )
    assert prompt_input_argv[-3:] == [
        "debug",
        "prompt-input",
        "site-ai-external-surface-isolation-canary",
    ]
