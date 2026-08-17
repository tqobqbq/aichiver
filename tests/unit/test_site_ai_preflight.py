from __future__ import annotations

import json
import re
import subprocess
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from webarchiver.site_ai.agent_codex import (
    prepare_site_ai_codex_home as _real_prepare_site_ai_codex_home,
)
from webarchiver.site_ai.mcp_meta import SiteAiMetaTools
from webarchiver.site_ai.package_asset_lock import AuthoringProcessHandoff
from webarchiver.site_ai.preflight import (
    _codex_apps_launch_config_canary,
    _codex_apps_tool_guard_canary,
    _codex_code_mode_host_canary,
    _codex_prompt_input_skill_canary,
    _codex_permission_profile_status,
    _codex_strict_exec_config_canary,
    _start_codex_host_process_canary,
    _stop_codex_host_process_canary,
    _build_direct_schemas_ready,
    _instruction_ancestry_status,
    _install_codex_external_surface_plugin,
    _materialize_codex_external_surface_source,
    _mcp_status,
    _provider_status,
    build_site_ai_agent_preflight,
)


def test_codex_host_process_canary_is_live_and_boundedly_reaped() -> None:
    process = _start_codex_host_process_canary()
    try:
        assert process.poll() is None
    finally:
        _stop_codex_host_process_canary(process)

    assert process.returncode is not None
    assert process.wait(timeout=0) == process.returncode


def test_codex_host_process_canary_kills_after_terminate_timeout(monkeypatch) -> None:
    events: list[str] = []

    class Process:
        pid = 7

        def poll(self):
            return None

        def terminate(self):
            events.append("terminate")

        def kill(self):
            events.append("kill")

        def wait(self, *, timeout):
            events.append(f"wait:{timeout}")
            if events.count("wait:2") == 1:
                raise subprocess.TimeoutExpired("decoy", timeout)
            return -9

    _stop_codex_host_process_canary(Process())

    assert events == ["terminate", "wait:2", "kill", "wait:2"]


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
        "webarchiver.site_ai.preflight._resolve_native_codex_helper",
        lambda _binary: helper,
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight._resolve_site_ai_codex_rtk_path",
        lambda: None,
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight.agent_repo_root", lambda: str(repo)
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight._install_codex_external_surface_plugin",
        lambda **_kwargs: True,
    )
    stopped: list[object] = []

    class Process:
        pid = 9

        def poll(self):
            return None

    process = Process()
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight._start_codex_host_process_canary",
        lambda: process,
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight._stop_codex_host_process_canary",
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


@pytest.fixture(autouse=True)
def _successful_stdio_probe(monkeypatch) -> None:
    def probe(**kwargs):
        return {
            "profile": "webarchiver-site-ai-mcp-stdio-probe-v1",
            "status": "ok",
            "uses_real_llm": False,
            "transport": "stdio",
            "runtime_source": {
                "pinned": kwargs.get("runtime_source_root") is not None,
                "sha256": kwargs.get("runtime_source_sha256"),
            },
            "surface": {
                "status": "ok",
                "initialized": True,
                "exact_surface": True,
            },
        }

    monkeypatch.setattr(
        "webarchiver.site_ai.preflight.probe_mcp_stdio",
        probe,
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
    widened["validate_candidate"]["inputSchema"]["properties"]["draft_root"] = {
        "type": "string"
    }

    assert _build_direct_schemas_ready(widened) is False

    missing_symbol = deepcopy(definitions)
    del missing_symbol["read_reference_file"]["inputSchema"]["properties"]["symbol"]
    assert _build_direct_schemas_ready(missing_symbol) is False

    optional_query = deepcopy(definitions)
    optional_query["search_reference_files"]["inputSchema"]["required"] = []
    assert _build_direct_schemas_ready(optional_query) is False

    missing_codec = deepcopy(definitions)
    del missing_codec["induce_page_codec"]
    assert _build_direct_schemas_ready(missing_codec) is False

    widened_codec = deepcopy(definitions)
    widened_codec["validate_page_codec"]["inputSchema"]["properties"][
        "response_handles"
    ]["maxItems"] = 9
    assert _build_direct_schemas_ready(widened_codec) is False

    stale_guide = deepcopy(definitions)
    stale_guide["read_generation_guide"]["inputSchema"]["properties"]["topic"][
        "enum"
    ].append("plans")
    assert _build_direct_schemas_ready(stale_guide) is False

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
        *(
            SimpleNamespace(phase=phase)
            for phase in (None, "", "select", "write", "author", "repair")
        ),
    ],
)
def test_preflight_mcp_surface_rejects_missing_or_non_build_context(context) -> None:
    with pytest.raises(ValueError, match="autonomous build context"):
        SiteAiMetaTools(context)


def test_preflight_mcp_surface_requires_real_stdio_handshake(monkeypatch) -> None:
    def failed_probe(**kwargs):
        return {
            "profile": "webarchiver-site-ai-mcp-stdio-probe-v1",
            "status": "failed",
            "uses_real_llm": False,
            "transport": "stdio",
            "runtime_source": {
                "pinned": kwargs.get("runtime_source_root") is not None,
                "sha256": kwargs.get("runtime_source_sha256"),
            },
            "surface": {"status": "failed", "error": "timeout"},
        }

    monkeypatch.setattr(
        "webarchiver.site_ai.preflight.probe_mcp_stdio",
        failed_probe,
    )

    result = _mcp_status()

    assert result["status"] == "not_ready"
    assert result["checks"]["stdio_initialize_and_tools_list"] is False
    assert result["stdio_restart"] == {
        "attempts": 2,
        "all_ready": False,
    }
    assert result["stdio"]["surface"] == {
        "status": "failed",
        "error": "timeout",
    }


def test_preflight_mcp_restart_probes_the_same_pinned_runtime(
    monkeypatch,
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "reference"
    runtime_root.mkdir()
    digest = "c" * 64
    calls: list[dict[str, object]] = []

    def probe(**kwargs):
        calls.append(dict(kwargs))
        return {
            "profile": "webarchiver-site-ai-mcp-stdio-probe-v1",
            "status": "ok",
            "uses_real_llm": False,
            "transport": "stdio",
            "runtime_source": {"pinned": True, "sha256": digest},
            "surface": {
                "status": "ok",
                "initialized": True,
                "exact_surface": True,
            },
        }

    monkeypatch.setattr(
        "webarchiver.site_ai.preflight.probe_mcp_stdio",
        probe,
    )

    result = _mcp_status(
        runtime_source_root=runtime_root,
        runtime_source_sha256=digest,
    )

    assert result["status"] == "ready"
    assert result["runtime_source"] == {"pinned": True, "sha256": digest}
    assert result["checks"]["stdio_runtime_source_binding"] is True
    assert result["stdio_restart"] == {"attempts": 2, "all_ready": True}
    assert calls == [
        {
            "runtime_source_root": runtime_root,
            "runtime_source_sha256": digest,
        },
        {
            "runtime_source_root": runtime_root,
            "runtime_source_sha256": digest,
        },
    ]


def test_preflight_mcp_rejects_an_incomplete_runtime_binding(tmp_path: Path) -> None:
    result = _mcp_status(runtime_source_root=tmp_path)

    assert result["status"] == "not_ready"
    assert result["reason"] == "runtime_source_binding_incomplete"
    assert result["entrypoint"] == "python -B -m webarchiver.site_ai.mcp_server"


def test_codex_apps_tool_guard_canary_denies_annotated_public_reads() -> None:
    assert _codex_apps_tool_guard_canary() is True


def test_codex_apps_launch_config_canary_requires_both_disable_layers() -> None:
    safe = [
        "codex",
        "--disable",
        "apps",
        "-c",
        "apps._default.enabled=false",
        "-c",
        "apps._default.destructive_enabled=false",
        "-c",
        "apps._default.open_world_enabled=false",
    ]
    assert _codex_apps_launch_config_canary(safe, list(safe)) is True

    for unsafe in (
        [item for item in safe if item != "apps"],
        [*safe, "--enable", "apps"],
        [*safe, "-c", "apps._default.enabled=true"],
        [*safe, "-c", "apps._default.open_world_enabled=true"],
    ):
        assert _codex_apps_launch_config_canary(unsafe) is False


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
        "webarchiver.site_ai.preflight.prepare_site_ai_codex_home",
        prepare_home,
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight._install_codex_external_surface_plugin",
        lambda **_kwargs: True,
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight._assert_effective_site_ai_mcp_surface",
        lambda **_kwargs: None,
    )

    def runner(argv, **_kwargs):
        captured.append(argv)
        run_env = _kwargs["env"]
        assert "WEBARCHIVER_SITE_AI_ISOLATION_CANARY" not in run_env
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
                "WEBARCHIVER_SITE_AI_PREFLIGHT_DISABLED_PROVIDER_TOKEN"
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
        assert "WEBARCHIVER_SITE_AI_DELEGATED_CGROUP_ROOT" not in run_env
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
    assert "WEBARCHIVER_SITE_AI_DELEGATED_CGROUP_ROOT" not in str(result)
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
        "profile": "webarchiver-site-ai-codex-strict-exec-canary-v1",
        "status": "ready",
        "uses_real_llm": False,
        "strict_config": True,
        "expected_failure": "invalid_output_schema",
        "observed_failure": "invalid_output_schema",
        "returncode_nonzero": True,
        "reason": None,
    }
    assert result["code_mode_host"] == {
        "profile": "webarchiver-site-ai-code-mode-host-canary-v1",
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
    assert "webarchiver_site_ai_preflight_no_auth" not in str(result)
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
        if value.startswith("mcp_servers.webarchiver.env_vars=")
    )
    assert "WEBARCHIVER_SITE_AI_MCP_BROKER_SOCKET" in strict_env_vars
    assert "WEBARCHIVER_SITE_AI_MCP_BROKER_TOKEN" in strict_env_vars
    assert "DISABLE_SQLALCHEMY_CEXT_RUNTIME" in strict_env_vars
    assert "PYTHONPATH" in strict_env_vars
    provider_selection = 'model_provider="webarchiver_site_ai_preflight_no_auth"'
    provider_definition = next(
        value
        for value in strict_config_values
        if value.startswith("model_providers.webarchiver_site_ai_preflight_no_auth=")
    )
    assert strict_config_values[-2:] == [provider_selection, provider_definition]
    assert 'base_url="http://127.0.0.1:0/site-ai-preflight-disabled"' in (
        provider_definition
    )
    assert (
        'env_key="WEBARCHIVER_SITE_AI_PREFLIGHT_DISABLED_PROVIDER_TOKEN"'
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


def test_code_mode_host_canary_does_not_return_native_error_paths(tmp_path) -> None:
    host = tmp_path / "anonymous/native-runtime/bin/codex-code-mode-host"
    secret_path = "/host/private/npm/vendor/bin/codex-code-mode-host"

    def runner(_argv, **_kwargs):
        return SimpleNamespace(
            returncode=1,
            stdout="",
            stderr=f"failed to load {secret_path}",
        )

    result = _codex_code_mode_host_canary(
        code_mode_host=host,
        run_env={},
        runner=runner,
    )

    assert result == {
        "profile": "webarchiver-site-ai-code-mode-host-canary-v1",
        "status": "not_ready",
        "uses_real_llm": False,
        "reason": "code_mode_host_startup_failed",
    }
    assert secret_path not in str(result)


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


def test_codex_strict_exec_canary_rejects_unknown_configuration_field() -> None:
    observed: dict[str, object] = {}

    def runner(argv, **kwargs):
        observed["argv"] = argv
        observed["kwargs"] = kwargs
        return SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="Error loading config.toml: unknown configuration field `apps`",
        )

    result = _codex_strict_exec_config_canary(
        argv=["/usr/bin/codex", "exec", "--strict-config", "probe"],
        run_env={"CODEX_HOME": "/isolated/codex-home"},
        runner=runner,
    )

    assert result == {
        "profile": "webarchiver-site-ai-codex-strict-exec-canary-v1",
        "status": "not_ready",
        "uses_real_llm": False,
        "strict_config": True,
        "expected_failure": "invalid_output_schema",
        "observed_failure": "unknown_configuration_field",
        "returncode_nonzero": True,
        "reason": "codex_strict_exec_unknown_config",
    }
    assert observed["kwargs"]["input"] == ""


def test_codex_strict_exec_canary_sanitizes_code_mode_host_startup_path() -> None:
    anonymous_path = (
        "/tmp/codex-agent-runtime/session-"
        + "f" * 32
        + "/native-runtime/bin/codex-code-mode-host"
    )

    def runner(_argv, **_kwargs):
        return SimpleNamespace(
            returncode=1,
            stdout="",
            stderr=(
                f"failed to spawn code-mode host {anonymous_path}: "
                "No such file or directory"
            ),
        )

    result = _codex_strict_exec_config_canary(
        argv=["/anonymous/native-runtime/bin/codex", "exec"],
        run_env={"CODEX_HOME": "/anonymous/codex-home"},
        runner=runner,
    )

    assert result == {
        "profile": "webarchiver-site-ai-codex-strict-exec-canary-v1",
        "status": "not_ready",
        "uses_real_llm": False,
        "strict_config": True,
        "expected_failure": "invalid_output_schema",
        "observed_failure": "code_mode_host_startup",
        "returncode_nonzero": True,
        "reason": "codex_strict_exec_code_mode_host_failed",
    }
    assert anonymous_path not in str(result)


def test_codex_strict_exec_canary_does_not_claim_no_model_after_turn_start() -> None:
    def runner(_argv, **_kwargs):
        return SimpleNamespace(
            returncode=1,
            stdout='{"type":"turn.started"}\n',
            stderr="Output schema file contains invalid JSON",
        )

    result = _codex_strict_exec_config_canary(
        argv=["/anonymous/native-runtime/bin/codex", "exec"],
        run_env={"CODEX_HOME": "/anonymous/codex-home"},
        runner=runner,
    )

    assert result["status"] == "not_ready"
    assert result["uses_real_llm"] is True
    assert result["observed_failure"] == "model_activity"
    assert result["reason"] == "codex_strict_exec_model_activity"


def test_site_ai_agent_preflight_ready(monkeypatch, tmp_path) -> None:
    repo = tmp_path / "repo"
    reference = tmp_path / "reference"
    run_root = tmp_path / ".webarchiver-site-ai" / "runs"
    repo.mkdir()
    reference.mkdir()
    reference_sha256 = "d" * 64
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight.shutil.which",
        lambda binary: f"/usr/bin/{binary}",
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight.agent_repo_root", lambda: str(repo)
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight.agent_run_root", lambda: str(run_root)
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight._codex_permission_profile_status",
        lambda _binary, **_kwargs: {
            "status": "ready",
            "profile": "webarchiver_site_ai_isolated",
            "checks": {"physical_boundary": True},
        },
    )

    def runner(argv, **_kwargs):
        if argv[-1] == "--show-toplevel":
            return SimpleNamespace(returncode=0, stdout=str(repo), stderr="")
        return SimpleNamespace(returncode=0, stdout="a" * 40, stderr="")

    result = build_site_ai_agent_preflight(
        "postgresql://site_ai_data:secret@db/webarchiver",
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
    assert result["checks"]["site_ai_data_database_url_configured"] is True
    assert result["checks"]["draft_root_outside_repo"] is True
    assert "quota" not in result
    assert "secret" not in str(result)


def test_site_ai_agent_preflight_reports_missing_low_privilege_db(
    monkeypatch, tmp_path
) -> None:
    repo = tmp_path / "repo"
    run_root = tmp_path / ".webarchiver-site-ai" / "runs"
    repo.mkdir()
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight.shutil.which", lambda _binary: "/usr/bin/codex"
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight.agent_repo_root", lambda: str(repo)
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight.agent_run_root", lambda: str(run_root)
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight._codex_permission_profile_status",
        lambda _binary, **_kwargs: {
            "status": "ready",
            "profile": "webarchiver_site_ai_isolated",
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
    assert result["checks"]["site_ai_data_database_url_configured"] is False
    assert (
        "WEBARCHIVER_SITE_AI_DATA_DATABASE_URL is not configured" in result["reasons"]
    )


def test_codex_provider_is_not_ready_when_permission_profile_fails(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight.shutil.which",
        lambda _binary: "/usr/bin/codex",
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight._codex_permission_profile_status",
        lambda _binary, **_kwargs: {
            "status": "not_ready",
            "profile": "webarchiver_site_ai_isolated",
            "reason": "native_codex_helper_unavailable",
        },
    )

    result = _provider_status(
        runner=lambda *_args, **_kwargs: None,
        authoring_cgroup_root=tmp_path / "host-cgroup",
    )

    assert result["status"] == "not_ready"
    assert result["reason"] == "codex_permission_profile_unavailable"
    assert result["permission_profile"]["reason"] == "native_codex_helper_unavailable"


def test_codex_provider_requires_explicit_host_cgroup_root(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    inherited_root = tmp_path / "inherited-must-not-be-used"
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_DELEGATED_CGROUP_ROOT",
        str(inherited_root),
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight.shutil.which",
        lambda _binary: "/usr/bin/codex",
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight._codex_permission_profile_status",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("profile probe must not run without a host-only root")
        ),
    )

    result = _provider_status(runner=lambda *_args, **_kwargs: None)

    assert result["status"] == "not_ready"
    assert result["reason"] == "codex_permission_profile_unavailable"
    assert result["permission_profile"]["reason"] == (
        "authoring_cgroup_root_unavailable"
    )
    assert str(inherited_root) not in str(result)
    assert "WEBARCHIVER_SITE_AI_DELEGATED_CGROUP_ROOT" not in str(result)


def test_codex_provider_preflight_rejects_unprojectable_stream_tool_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS",
        "257",
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight.shutil.which",
        lambda _binary: "/usr/bin/codex",
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight._codex_permission_profile_status",
        lambda _binary, **_kwargs: {
            "status": "ready",
            "profile": "webarchiver_site_ai_isolated",
            "checks": {"physical_boundary": True},
        },
    )

    result = _provider_status(runner=lambda *_args, **_kwargs: None)

    assert result["status"] == "not_ready"
    assert result["reason"] == "codex_stream_budget_unavailable"
    assert result["stream_budget"]["configured"] is False
    assert result["stream_budget"]["invalid_fields"] == ["completed_tool_calls"]
    assert "completed_tool_calls" not in result["stream_budget"]["limits"]
    assert "257" not in str(result)


def test_time_only_preflight_reports_no_non_time_generation_limits(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "time_only",
    )
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS",
        "257",
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight.shutil.which",
        lambda _binary: "/usr/bin/codex",
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.preflight._codex_permission_profile_status",
        lambda _binary, **_kwargs: {
            "status": "ready",
            "profile": "webarchiver_site_ai_isolated",
            "checks": {"physical_boundary": True},
        },
    )

    result = _provider_status(
        runner=lambda *_args, **_kwargs: None,
        authoring_cgroup_root=tmp_path / "host-cgroup",
    )

    assert result["status"] == "ready"
    assert result["stream_budget"]["enforcement_mode"] == "telemetry_only"
    assert result["stream_budget"]["limits"] == {}
    assert result["stream_budget"]["selection_sources"] == {}
    assert result["stream_budget"]["substantive_progress_timeout_seconds"] is None


def test_claude_provider_fails_closed_without_verified_write_boundary(
    monkeypatch,
) -> None:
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
