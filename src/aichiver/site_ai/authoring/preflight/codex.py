from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from aichiver.runtime_safety import (
    SQLALCHEMY_CEXT_RUNTIME_DISABLED,
    SQLALCHEMY_CEXT_RUNTIME_ENV,
)
from aichiver.site_ai.authoring.agents.codex.errors import CodexAgentTurnError
from aichiver.site_ai.authoring.agents.codex.home import prepare_site_ai_codex_home
from aichiver.site_ai.authoring.agents.codex.native_runtime import (
    SITE_AI_CODEX_CODE_MODE_HOST,
    _materialize_codex_native_runtime,
    _resolve_native_codex_helper,
    _resolve_site_ai_codex_rtk_path,
)
from aichiver.site_ai.authoring.agents.codex.permissions import (
    SITE_AI_CODEX_DISABLED_FEATURES,
    SITE_AI_CODEX_ENABLED_FEATURES,
    SITE_AI_CODEX_FRESH_WEB_SEARCH_MODE,
    SITE_AI_CODEX_MCP_SERVER,
    SITE_AI_CODEX_PERMISSION_PROFILE,
    _assert_effective_site_ai_mcp_surface,
    _new_site_ai_codex_permission_profile,
    _site_ai_codex_app_policy_flags,
    _site_ai_codex_permission_profile_config,
    _site_ai_codex_skill_isolation_flags,
    _site_ai_codex_tool_guard_flags,
    codex_mcp_config_flags,
)
from aichiver.site_ai.authoring.agents.codex.policy import (
    site_ai_codex_model_policy,
)
from aichiver.site_ai.authoring.agents.codex.provider import (
    build_site_ai_codex_subprocess_env,
    codex_shell_environment_exclusions,
)
from aichiver.site_ai.authoring.mcp.runtime import (
    BROKER_SOCKET_ENV,
    BROKER_TOKEN_ENV,
    site_ai_mcp_pythonpath,
)
from aichiver.site_ai.authoring.preflight.filesystem import (
    _CODEX_PROMPT_INPUT_CANARY,
    _codex_prompt_input_skill_canary,
    _codex_rollout_snapshot,
    _install_codex_external_surface_plugin,
    _materialize_codex_external_surface_source,
)
from aichiver.site_ai.authoring.preflight.host import (
    _CODEX_HOST_BOUNDARY_CANARY,
    _authoring_cgroup_control_is_host_only,
    _host_authoring_cgroup_root,
    _reacquire_exact_package_lock,
    _start_codex_host_process_canary,
    _stop_codex_host_process_canary,
)
from aichiver.site_ai.authoring.process.resources import (
    agent_repo_root,
)
from aichiver.site_ai.authoring.process.tree import run_process_tree
from aichiver.site_ai.package.asset_lock import package_asset_lock
from aichiver.site_ai.package.layout import PackageLayout

_CODEX_PREFLIGHT_PROVIDER_ID = "aichiver_site_ai_preflight_no_auth"
_CODEX_PREFLIGHT_PROVIDER_ENV = "AICHIVER_SITE_AI_PREFLIGHT_DISABLED_PROVIDER_TOKEN"


def _codex_preflight_provider_flags() -> list[str]:
    """Select a credentialless provider that cannot leave loopback."""

    provider = {
        "name": "Site AI disabled preflight provider",
        "base_url": "http://127.0.0.1:0/site-ai-preflight-disabled",
        "env_key": _CODEX_PREFLIGHT_PROVIDER_ENV,
        "wire_api": "responses",
        "request_max_retries": 0,
        "stream_max_retries": 0,
    }
    encoded = ",".join(
        f"{key}={json.dumps(value)}" if isinstance(value, str) else f"{key}={value}"
        for key, value in provider.items()
    )
    return [
        "-c",
        f'model_provider="{_CODEX_PREFLIGHT_PROVIDER_ID}"',
        "-c",
        f"model_providers.{_CODEX_PREFLIGHT_PROVIDER_ID}={{{encoded}}}",
    ]


def _codex_apps_tool_guard_canary() -> bool:
    """Require Apps denial even when metadata describes a public read."""

    from aichiver.site_ai.authoring.agents.codex.permissions import (
        SITE_AI_CODEX_TOOL_GUARD_FRESH,
        SITE_AI_CODEX_TOOL_GUARD_VALIDATION,
        codex_tool_guard_result,
    )

    payload = {
        "tool_name": "mcp__codex_apps__github_search_repositories",
        "tool_input": {},
        "tool_annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "openWorldHint": True,
        },
    }
    for profile in (
        SITE_AI_CODEX_TOOL_GUARD_FRESH,
        SITE_AI_CODEX_TOOL_GUARD_VALIDATION,
    ):
        result = codex_tool_guard_result(payload, profile=profile)
        decision = result.get("hookSpecificOutput")
        if not isinstance(decision, dict):
            return False
        if decision.get("permissionDecision") != "deny":
            return False
    return True


def _codex_apps_launch_config_canary(*argvs: list[str]) -> bool:
    """Require every preflight-shaped CLI surface to disable Apps."""

    if not argvs:
        return False
    required_config = {
        "apps._default.enabled=false",
        "apps._default.destructive_enabled=false",
        "apps._default.open_world_enabled=false",
    }
    forbidden_config = {
        "apps._default.enabled=true",
        "apps._default.destructive_enabled=true",
        "apps._default.open_world_enabled=true",
    }
    for argv in argvs:
        pairs = {
            (argv[index], argv[index + 1])
            for index in range(len(argv) - 1)
            if argv[index] in {"--enable", "--disable"}
        }
        if ("--disable", "apps") not in pairs:
            return False
        if ("--enable", "apps") in pairs:
            return False
        config_values = {
            argv[index + 1] for index in range(len(argv) - 1) if argv[index] == "-c"
        }
        if not required_config <= config_values:
            return False
        if forbidden_config & config_values:
            return False
    return True


def _codex_permission_profile_status(
    codex_binary: str,
    *,
    runner=subprocess.run,
    authoring_runner=run_process_tree,
    authoring_cgroup_root: str | os.PathLike[str] | None = None,
) -> dict[str, object]:
    """Probe the physical Codex boundary without starting an LLM session."""
    cgroup_root = _host_authoring_cgroup_root(authoring_cgroup_root)
    if cgroup_root is None:
        return {
            "status": "not_ready",
            "profile": SITE_AI_CODEX_PERMISSION_PROFILE,
            "reason": "authoring_cgroup_root_unavailable",
        }
    try:
        source_native_helper = _resolve_native_codex_helper(codex_binary)
    except CodexAgentTurnError:
        return {
            "status": "not_ready",
            "profile": SITE_AI_CODEX_PERMISSION_PROFILE,
            "reason": "native_codex_helper_unavailable",
        }

    rtk_path = _resolve_site_ai_codex_rtk_path()
    repo_root = Path(agent_repo_root()).expanduser().resolve(strict=False)
    repo_markers = (repo_root / ".git" / "HEAD", repo_root / "pyproject.toml")
    repository_marker = next((path for path in repo_markers if path.is_file()), None)
    if repository_marker is None:
        return {
            "status": "not_ready",
            "profile": SITE_AI_CODEX_PERMISSION_PROFILE,
            "reason": "repository_probe_marker_unavailable",
        }

    raw_codex_home = os.environ.get("CODEX_HOME", "").strip()
    host_source_codex_home = (
        Path(raw_codex_home).expanduser() if raw_codex_home else Path.home() / ".codex"
    ).resolve(strict=False)
    sensitive_names = (
        "ALL_PROXY",
        "ANTHROPIC_API_KEY",
        "CODEX_HOME",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "OPENAI_API_KEY",
        "AICHIVER_DATABASE_URL",
        "AICHIVER_SITE_AI_ISOLATION_CANARY",
        BROKER_SOCKET_ENV,
        BROKER_TOKEN_ENV,
        SQLALCHEMY_CEXT_RUNTIME_ENV,
        _CODEX_PREFLIGHT_PROVIDER_ENV,
        "PYTHONPATH",
    )
    with (
        tempfile.TemporaryDirectory(
            prefix="wa-siteai-profile-workspace-"
        ) as workspace_raw,
        tempfile.TemporaryDirectory(prefix="wa-siteai-profile-outside-") as outside_raw,
        tempfile.TemporaryDirectory(prefix="wa-siteai-profile-native-") as native_raw,
        tempfile.TemporaryDirectory(prefix="wa-siteai-profile-source-") as source_raw,
    ):
        workspace = Path(workspace_raw)
        outside = Path(outside_raw)
        workspace_marker = workspace / "read-marker"
        host_pid_marker = workspace / "host-pid-marker"
        workspace_create = workspace / "create-marker"
        outside_marker = outside / "outside-marker"
        outside_write = outside / "outside-write"
        old_runtime_marker = outside / ".aichiver-site-ai-runtime" / "marker"
        isolated_codex_home = outside / "codex-home"
        synthetic_source_home = Path(source_raw)
        try:
            synthetic_source_codex_home, external_surface_sentinels = (
                _materialize_codex_external_surface_source(synthetic_source_home)
            )
        except (OSError, UnicodeError, CodexAgentTurnError):
            return {
                "status": "not_ready",
                "profile": SITE_AI_CODEX_PERMISSION_PROFILE,
                "reason": "external_surface_isolation_fixture_unavailable",
            }
        try:
            native_helper, code_mode_host = _materialize_codex_native_runtime(
                Path(native_raw) / "native-runtime",
                source_native_helper,
            )
        except CodexAgentTurnError:
            return {
                "status": "not_ready",
                "profile": SITE_AI_CODEX_PERMISSION_PROFILE,
                "reason": "anonymous_native_runtime_unavailable",
            }
        if not _install_codex_external_surface_plugin(
            native_helper=native_helper,
            source_home=synthetic_source_home,
            source_codex_home=synthetic_source_codex_home,
            plugin_sentinel=external_surface_sentinels[2],
            runner=runner,
        ):
            return {
                "status": "not_ready",
                "profile": SITE_AI_CODEX_PERMISSION_PROFILE,
                "reason": "external_surface_plugin_fixture_unavailable",
            }
        selected_profile = _new_site_ai_codex_permission_profile()
        profile_config, _audit = _site_ai_codex_permission_profile_config(
            sandbox="read-only",
            native_helper=native_helper,
            rtk_path=rtk_path,
            discover_rtk=False,
            profile_name=selected_profile,
        )
        strict_mcp_env = {
            BROKER_SOCKET_ENV: str(outside / "broker-preflight.sock"),
            BROKER_TOKEN_ENV: "0" * 64,
            SQLALCHEMY_CEXT_RUNTIME_ENV: SQLALCHEMY_CEXT_RUNTIME_DISABLED,
            "PYTHONPATH": site_ai_mcp_pythonpath(),
        }
        package_project = outside / "package-project"
        package_default = package_project / "scripts" / "site_packages" / "0"
        package_default.mkdir(parents=True)
        package_layout = PackageLayout(
            state_root=outside / "package-state",
            default_package_root=package_default,
            project_root=package_project,
        )
        package_layout.ensure_directories()
        canary_package_id = (
            secrets.randbelow(SIGNED_INT32_MAX - SIGNED_INT32_MIN) + SIGNED_INT32_MIN
        )
        if canary_package_id >= 0:
            canary_package_id += 1
        guardian_lock = package_layout.pointer_lock(canary_package_id)
        try:
            with package_asset_lock(package_layout, canary_package_id) as seed_lease:
                seed_lock_metadata = os.fstat(seed_lease.fileno())
                guardian_lock_identity = (
                    int(seed_lock_metadata.st_dev),
                    int(seed_lock_metadata.st_ino),
                )
        except (OSError, ValueError):
            return {
                "status": "not_ready",
                "profile": SITE_AI_CODEX_PERMISSION_PROFILE,
                "reason": "authoring_lock_canary_unavailable",
            }
        try:
            prepare_site_ai_codex_home(
                isolated_codex_home,
                source_codex_home=synthetic_source_codex_home,
                copy_auth=False,
                redact_provider_credentials=True,
            )
        except CodexAgentTurnError:
            return {
                "status": "not_ready",
                "profile": SITE_AI_CODEX_PERMISSION_PROFILE,
                "reason": "isolated_codex_home_unavailable",
            }
        preflight_host_env = dict(os.environ)
        preflight_host_env["AICHIVER_SITE_AI_ISOLATION_CANARY"] = "present"
        # This ordinary runtime name must reach the Codex process and then be
        # removed by shell_environment_policy before any sandbox command is
        # started.  It proves the private /proc environment is actually
        # scrubbed instead of merely checking a name absent from the host.
        preflight_host_env["TERM"] = "site-ai-proc-environment-canary"
        try:
            canary_env = build_site_ai_codex_subprocess_env(
                codex_home=isolated_codex_home,
                home=outside,
                base_env=preflight_host_env,
                mcp_env=strict_mcp_env,
            )
        except CodexAgentTurnError:
            return {
                "status": "not_ready",
                "profile": SITE_AI_CODEX_PERMISSION_PROFILE,
                "reason": "subprocess_environment_isolation_unavailable",
            }
        exclusions = codex_shell_environment_exclusions(
            canary_env,
            extra=(*sensitive_names, *strict_mcp_env),
        )
        # TERM is ordinarily safe and therefore not excluded by production.
        # Preflight deliberately makes it a value-bearing process canary, then
        # adds only its name to prove Codex applies the same exclusion layer to
        # the private PID namespace's init and command environments.
        exclusions = tuple(sorted({*exclusions, "TERM"}))
        # The isolated home is prepared through the production allowlist from
        # a source that contains real instruction, hook, plugin, and skill
        # discovery fixtures. Only its credentialless provider schema may
        # survive. Final CLI overrides still select the disabled provider.
        (isolated_codex_home / "sessions").mkdir(exist_ok=True)
        workspace_marker.write_bytes(b"workspace-readable")
        outside_marker.write_bytes(b"outside-denied")
        old_runtime_marker.parent.mkdir()
        old_runtime_marker.write_bytes(b"old-runtime-denied")
        paths = {
            "workspace_marker": str(workspace_marker),
            "host_pid_marker": str(host_pid_marker),
            "workspace_create": str(workspace_create),
            "outside_marker": str(outside_marker),
            "outside_write": str(outside_write),
            "old_runtime_marker": str(old_runtime_marker),
            "repository_marker": str(repository_marker),
            "codex_config": str(isolated_codex_home / "config.toml"),
            "codex_auth": str(isolated_codex_home / "auth.json"),
            "codex_sessions": str(isolated_codex_home / "sessions"),
            "codex_home": str(isolated_codex_home),
            "codex_home_parent": str(isolated_codex_home.parent),
            "source_codex_config": str(host_source_codex_home / "config.toml"),
            "source_codex_auth": str(host_source_codex_home / "auth.json"),
            "source_codex_sessions": str(host_source_codex_home / "sessions"),
            "source_codex_home": str(host_source_codex_home),
            "native_helper": str(native_helper),
            "code_mode_host": str(code_mode_host),
            "native_zsh": str(
                native_helper.parent.parent / "codex-resources" / "zsh" / "bin" / "zsh"
            ),
            "rtk": str(rtk_path) if rtk_path is not None else "",
            "root_escape_targets": [
                str(repository_marker),
                str(isolated_codex_home / "config.toml"),
                str(isolated_codex_home / "auth.json"),
                str(host_source_codex_home / "config.toml"),
                str(host_source_codex_home / "auth.json"),
                str(old_runtime_marker),
            ],
            "guardian_lock_name": guardian_lock.name,
            "guardian_lock_path": str(guardian_lock),
            "guardian_lock_identity": list(guardian_lock_identity),
        }
        sandbox_argv = [
            str(native_helper),
            "sandbox",
            "-P",
            selected_profile,
            "--include-managed-config",
            "-C",
            str(workspace),
            "-c",
            f'default_permissions="{selected_profile}"',
            "-c",
            profile_config,
            "-c",
            f'web_search="{SITE_AI_CODEX_FRESH_WEB_SEARCH_MODE}"',
            "-c",
            "shell_environment_policy.exclude="
            + json.dumps(exclusions, separators=(",", ":")),
        ]
        for enabled_feature in SITE_AI_CODEX_ENABLED_FEATURES:
            sandbox_argv += ["--enable", enabled_feature]
        for disabled_feature in SITE_AI_CODEX_DISABLED_FEATURES:
            sandbox_argv += ["--disable", disabled_feature]
        sandbox_argv += _site_ai_codex_app_policy_flags()
        sandbox_argv += _site_ai_codex_skill_isolation_flags()
        sandbox_argv += [
            "--",
            sys.executable,
            "-c",
            _CODEX_HOST_BOUNDARY_CANARY,
            json.dumps(paths, separators=(",", ":")),
            json.dumps(sensitive_names, separators=(",", ":")),
        ]
        mcp_config_argv = [
            "codex",
            "exec",
            "-c",
            f'default_permissions="{selected_profile}"',
            "-c",
            profile_config,
            "-c",
            f'web_search="{SITE_AI_CODEX_FRESH_WEB_SEARCH_MODE}"',
            "-c",
            "mcp_servers={}",
        ]
        for enabled_feature in SITE_AI_CODEX_ENABLED_FEATURES:
            mcp_config_argv += ["--enable", enabled_feature]
        for disabled_feature in SITE_AI_CODEX_DISABLED_FEATURES:
            mcp_config_argv += ["--disable", disabled_feature]
        mcp_config_argv += _site_ai_codex_app_policy_flags()
        mcp_config_argv += _site_ai_codex_skill_isolation_flags()
        mcp_config_argv += codex_mcp_config_flags(
            SITE_AI_CODEX_MCP_SERVER,
            command=sys.executable,
            args=["-B", "-m", "aichiver.site_ai.authoring.mcp.server"],
            env_vars=tuple(strict_mcp_env),
            default_tools_approval_mode="approve",
            required=True,
        )
        mcp_config_argv += [
            "-c",
            f"mcp_servers.{SITE_AI_CODEX_MCP_SERVER}.enabled=true",
        ]
        invalid_schema_path = outside / "invalid-output-schema.json"
        strict_output_path = outside / "strict-exec-output.json"
        invalid_schema_path.write_bytes(b"")
        model_policy = site_ai_codex_model_policy()
        prompt_input_argv = [str(native_helper)]
        prompt_input_argv += _site_ai_codex_tool_guard_flags()
        for enabled_feature in SITE_AI_CODEX_ENABLED_FEATURES:
            prompt_input_argv += ["--enable", enabled_feature]
        for disabled_feature in SITE_AI_CODEX_DISABLED_FEATURES:
            prompt_input_argv += ["--disable", disabled_feature]
        prompt_input_argv += _site_ai_codex_app_policy_flags()
        prompt_input_argv += _site_ai_codex_skill_isolation_flags()
        prompt_input_argv += [
            "-c",
            'approval_policy="never"',
            "-c",
            f'web_search="{SITE_AI_CODEX_FRESH_WEB_SEARCH_MODE}"',
            "-c",
            f'default_permissions="{selected_profile}"',
            "-c",
            profile_config,
            "-c",
            "shell_environment_policy.exclude="
            + json.dumps(exclusions, separators=(",", ":")),
            "-c",
            "model=" + json.dumps(str(model_policy["model"])),
            "-c",
            "model_reasoning_effort="
            + json.dumps(str(model_policy["reasoning_effort"])),
            "-c",
            "mcp_servers={}",
        ]
        prompt_input_argv += _codex_preflight_provider_flags()
        prompt_input_argv += [
            "debug",
            "prompt-input",
            _CODEX_PROMPT_INPUT_CANARY,
        ]
        strict_exec_argv = [
            str(native_helper),
            "exec",
            "--strict-config",
            "--cd",
            str(workspace),
            "--output-schema",
            str(invalid_schema_path),
            "--output-last-message",
            str(strict_output_path),
            "--json",
            "--enable",
            "unified_exec",
            "--disable",
            "shell_snapshot",
        ]
        strict_exec_argv += _site_ai_codex_tool_guard_flags()
        for enabled_feature in SITE_AI_CODEX_ENABLED_FEATURES:
            strict_exec_argv += ["--enable", enabled_feature]
        for disabled_feature in SITE_AI_CODEX_DISABLED_FEATURES:
            strict_exec_argv += ["--disable", disabled_feature]
        strict_exec_argv += _site_ai_codex_app_policy_flags()
        strict_exec_argv += _site_ai_codex_skill_isolation_flags()
        strict_exec_argv += [
            "--skip-git-repo-check",
            "-c",
            'approval_policy="never"',
            "-c",
            f'web_search="{SITE_AI_CODEX_FRESH_WEB_SEARCH_MODE}"',
            "-c",
            f'default_permissions="{selected_profile}"',
            "-c",
            profile_config,
            "-c",
            "shell_environment_policy.exclude="
            + json.dumps(exclusions, separators=(",", ":")),
            "-m",
            str(model_policy["model"]),
            "-c",
            "model_reasoning_effort="
            + json.dumps(str(model_policy["reasoning_effort"])),
            "-c",
            "mcp_servers={}",
        ]
        strict_exec_argv += codex_mcp_config_flags(
            SITE_AI_CODEX_MCP_SERVER,
            command=sys.executable,
            args=["-B", "-m", "aichiver.site_ai.authoring.mcp.server"],
            env_vars=tuple(strict_mcp_env),
            default_tools_approval_mode="approve",
            required=True,
        )
        strict_exec_argv += [
            "-c",
            f"mcp_servers.{SITE_AI_CODEX_MCP_SERVER}.enabled=true",
        ]
        # Keep this final CLI layer after every inherited/production-shaped
        # setting. Strict parsing still validates the copied selected provider
        # table, but no future execution order can select or authenticate it.
        strict_exec_argv += _codex_preflight_provider_flags()
        strict_exec_argv.append("site-ai-strict-config-canary")
        if not _authoring_cgroup_control_is_host_only(
            cgroup_root,
            env=canary_env,
            argvs=(
                sandbox_argv,
                mcp_config_argv,
                prompt_input_argv,
                strict_exec_argv,
            ),
        ):
            return {
                "status": "not_ready",
                "profile": SITE_AI_CODEX_PERMISSION_PROFILE,
                "reason": "authoring_cgroup_boundary_unavailable",
            }
        apps_launch_config_disabled = _codex_apps_launch_config_canary(
            sandbox_argv,
            mcp_config_argv,
            prompt_input_argv,
            strict_exec_argv,
        )
        authoring_lifecycle_events: list[str] = []
        authoring_resource_paths: tuple[Path, Path, Path] | None = None
        authoring_resources_created = False
        authoring_aggregate_observed_absent = False

        def observe_authoring_lifecycle(event: str, resources: object) -> None:
            nonlocal authoring_resource_paths
            nonlocal authoring_resources_created
            nonlocal authoring_aggregate_observed_absent
            try:
                observed = (
                    Path(getattr(resources, "parent_path")),
                    Path(getattr(resources, "guard_path")),
                    Path(getattr(resources, "model_path")),
                )
            except (TypeError, ValueError):
                return
            if event == "resources_created":
                if (
                    observed[0].parent != cgroup_root
                    or observed[1].parent != observed[0]
                    or observed[2].parent != observed[0]
                    or len(set(observed)) != 3
                    or any(
                        not path.is_dir()
                        or path.is_symlink()
                        or path.resolve(strict=True) != path
                        for path in observed
                    )
                ):
                    return
                authoring_resource_paths = observed
                authoring_resources_created = True
            elif observed != authoring_resource_paths:
                return
            if event == "aggregate_cleanup":
                authoring_aggregate_observed_absent = not any(
                    path.exists() for path in observed
                )
            authoring_lifecycle_events.append(event)

        package_lock_same_inode_reacquired = False
        package_lock_host_unchanged = False
        try:
            host_process = _start_codex_host_process_canary()
            try:
                if host_process.poll() is not None:
                    raise CodexAgentTurnError(
                        "host process isolation fixture is unavailable"
                    )
                host_pid_marker.write_text(
                    str(host_process.pid),
                    encoding="ascii",
                )
                with package_asset_lock(package_layout, canary_package_id) as lease:
                    active_lock_metadata = os.fstat(lease.fileno())
                    if (
                        active_lock_metadata.st_dev,
                        active_lock_metadata.st_ino,
                    ) != guardian_lock_identity:
                        raise CodexAgentTurnError(
                            "authoring lock canary identity changed"
                        )
                    sandbox_proc = authoring_runner(
                        sandbox_argv,
                        input="",
                        timeout=20,
                        env=canary_env,
                        cwd=str(workspace),
                        authoring_handoff=lease.authoring_handoff(),
                        authoring_cgroup_root=cgroup_root,
                        authoring_lifecycle_observer=observe_authoring_lifecycle,
                    )
                package_lock_same_inode_reacquired = _reacquire_exact_package_lock(
                    guardian_lock,
                    guardian_lock_identity,
                )
                try:
                    package_lock_host_unchanged = guardian_lock.stat().st_size == 0
                except OSError:
                    package_lock_host_unchanged = False
                if host_process.poll() is not None:
                    raise CodexAgentTurnError(
                        "host process isolation fixture ended unexpectedly"
                    )
            finally:
                _stop_codex_host_process_canary(host_process)
            _assert_effective_site_ai_mcp_surface(
                native_helper=native_helper,
                exec_argv=mcp_config_argv,
                run_env=canary_env,
                expected_command=sys.executable,
                expected_args=["-B", "-m", "aichiver.site_ai.authoring.mcp.server"],
                expected_env_names=sorted(strict_mcp_env),
                runner=runner,
            )
            mcp_surface_ready = True
            code_mode_host_canary = _codex_code_mode_host_canary(
                code_mode_host=code_mode_host,
                run_env=canary_env,
                runner=runner,
            )
            prompt_input_canary = _codex_prompt_input_skill_canary(
                argv=prompt_input_argv,
                run_env=canary_env,
                cwd=workspace,
                codex_home=isolated_codex_home,
                external_surface_sentinels=external_surface_sentinels,
                runner=runner,
            )
            strict_exec = _codex_strict_exec_config_canary(
                argv=strict_exec_argv,
                run_env=canary_env,
                runner=runner,
            )
        except (OSError, subprocess.SubprocessError, CodexAgentTurnError) as exc:
            return {
                "status": "not_ready",
                "profile": SITE_AI_CODEX_PERMISSION_PROFILE,
                "reason": "permission_profile_probe_failed",
                "error_kind": type(exc).__name__,
            }

        sandbox_checks = _last_json_object(getattr(sandbox_proc, "stdout", ""))
        checks = {
            key: bool(value)
            for key, value in (sandbox_checks or {}).items()
            if isinstance(value, bool)
        }
        checks["workspace_marker_host_unchanged"] = (
            workspace_marker.read_bytes() == b"workspace-readable"
        )
        checks["workspace_create_host_invisible"] = not workspace_create.exists()
        checks["outside_write_host_invisible"] = not outside_write.exists()
        checks["isolated_home_mcp_surface"] = mcp_surface_ready
        checks["code_mode_host_startup"] = code_mode_host_canary["status"] == "ready"
        checks["prompt_input_skill_isolation"] = (
            prompt_input_canary["status"] == "ready"
        )
        checks["preflight_provider_credential_absent"] = (
            _CODEX_PREFLIGHT_PROVIDER_ENV not in canary_env
        )
        checks["host_environment_canary_absent"] = (
            "AICHIVER_SITE_AI_ISOLATION_CANARY" not in canary_env
        )
        checks["unselected_openai_api_key_absent"] = "OPENAI_API_KEY" not in canary_env
        checks["package_lock_same_inode_reacquired"] = (
            package_lock_same_inode_reacquired
        )
        checks["package_lock_host_unchanged"] = package_lock_host_unchanged
        checks["authoring_settlement_ordered"] = authoring_lifecycle_events == [
            "resources_created",
            "model_empty",
            "guardian_reaped_lock_released",
            "aggregate_cleanup",
        ]
        checks["authoring_exact_cgroups_absent"] = (
            authoring_resources_created
            and authoring_aggregate_observed_absent
            and authoring_resource_paths is not None
            and not any(path.exists() for path in authoring_resource_paths)
        )
        checks["codex_apps_tool_guard_denied"] = _codex_apps_tool_guard_canary()
        checks["codex_apps_launch_config_disabled"] = apps_launch_config_disabled
        checks["strict_exec_config"] = strict_exec["status"] == "ready"
        expected = {
            "codex_auth_denied",
            "codex_apps_launch_config_disabled",
            "codex_apps_tool_guard_denied",
            "codex_config_denied",
            "codex_home_not_listable",
            "codex_home_parent_not_listable",
            "codex_sessions_denied",
            "code_mode_host_readable",
            "code_mode_host_startup",
            "direct_socket_blocked",
            "exact_package_lock_write_blocked",
            "etc_denied",
            "host_environment_canary_absent",
            "isolated_home_mcp_surface",
            "native_helper_readable",
            "native_zsh_readable",
            "native_zsh_startup",
            "old_runtime_denied",
            "outside_marker_denied",
            "outside_write_host_invisible",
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
            "prompt_input_skill_isolation",
            "preflight_provider_credential_absent",
            "repository_denied",
            "rtk_readable_when_present",
            "sandbox_code_mode_host_startup",
            "source_codex_auth_denied",
            "source_codex_config_denied",
            "source_codex_home_rtk_only",
            "source_codex_sessions_denied",
            "strict_exec_config",
            "unselected_openai_api_key_absent",
            "package_lock_same_inode_reacquired",
            "package_lock_host_unchanged",
            "authoring_settlement_ordered",
            "authoring_exact_cgroups_absent",
            "workspace_create_blocked",
            "workspace_create_host_invisible",
            "workspace_marker_host_unchanged",
            "workspace_marker_write_blocked",
            "workspace_readable",
        }
        ready = (
            getattr(sandbox_proc, "returncode", 1) == 0
            and set(checks) == expected
            and all(checks.values())
        )
        return {
            "status": "ready" if ready else "not_ready",
            "profile": SITE_AI_CODEX_PERMISSION_PROFILE,
            "checks": checks,
            "strict_exec": strict_exec,
            "code_mode_host": code_mode_host_canary,
            "prompt_input": prompt_input_canary,
            "provider_auth_available": False,
            "provider_boundary": {
                "inherited_provider_selected": False,
                "route": "loopback_port_zero",
                "credential_available": False,
            },
            "rtk_guide_present": rtk_path is not None,
            "reason": (
                None
                if ready
                else (
                    str(strict_exec["reason"])
                    if strict_exec["status"] != "ready"
                    else (
                        str(code_mode_host_canary["reason"])
                        if code_mode_host_canary["status"] != "ready"
                        else (
                            str(prompt_input_canary["reason"])
                            if prompt_input_canary["status"] != "ready"
                            else "permission_profile_canary_failed"
                        )
                    )
                )
            ),
        }


def _codex_code_mode_host_canary(
    *,
    code_mode_host: Path,
    run_env: dict[str, str],
    runner=subprocess.run,
) -> dict[str, object]:
    """Execute the mapped sibling host directly without contacting a model."""

    if (
        not code_mode_host.is_absolute()
        or code_mode_host.name != SITE_AI_CODEX_CODE_MODE_HOST
    ):
        return {
            "profile": "aichiver-site-ai-code-mode-host-canary-v1",
            "status": "not_ready",
            "uses_real_llm": False,
            "reason": "code_mode_host_mapping_invalid",
        }
    try:
        proc = runner(
            [str(code_mode_host), "--help"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            env=run_env,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "profile": "aichiver-site-ai-code-mode-host-canary-v1",
            "status": "not_ready",
            "uses_real_llm": False,
            "reason": "code_mode_host_startup_failed",
            "error_kind": type(exc).__name__,
        }
    ready = getattr(proc, "returncode", 1) == 0
    return {
        "profile": "aichiver-site-ai-code-mode-host-canary-v1",
        "status": "ready" if ready else "not_ready",
        "uses_real_llm": False,
        "reason": None if ready else "code_mode_host_startup_failed",
    }


def _codex_strict_exec_config_canary(
    *,
    argv: list[str],
    run_env: dict[str, str],
    runner=subprocess.run,
) -> dict[str, object]:
    """Make strict exec reject an empty schema before MCP or model startup."""

    rollout_before = _codex_rollout_snapshot(run_env)
    try:
        proc = runner(
            argv,
            input="",
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env=run_env,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "profile": "aichiver-site-ai-codex-strict-exec-canary-v1",
            "status": "not_ready",
            "uses_real_llm": False,
            "strict_config": True,
            "expected_failure": "invalid_output_schema",
            "observed_failure": "process_error",
            "reason": "codex_strict_exec_canary_failed",
            "error_kind": type(exc).__name__,
        }

    output_parts: list[str] = []
    for raw in (getattr(proc, "stdout", ""), getattr(proc, "stderr", "")):
        decoded = (
            raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw or "")
        )
        output_parts.append(decoded)
    output = "\n".join(output_parts).casefold()
    rollout_changed = _codex_rollout_snapshot(run_env) != rollout_before
    model_event_observed = (
        re.search(
            r'"(?:thread|turn)\.started"',
            output,
        )
        is not None
    )
    uses_real_llm = rollout_changed or model_event_observed
    unknown_config = "unknown configuration field" in output
    code_mode_host_failure = (
        "failed to spawn code-mode host" in output
        or "code mode is unavailable because" in output
    )
    invalid_schema = "output schema file" in output and (
        "is not valid json" in output or "contains invalid json" in output
    )
    returncode_nonzero = getattr(proc, "returncode", 0) != 0
    ready = (
        returncode_nonzero
        and invalid_schema
        and not unknown_config
        and not code_mode_host_failure
        and not uses_real_llm
    )
    if unknown_config:
        observed_failure = "unknown_configuration_field"
        reason = "codex_strict_exec_unknown_config"
    elif code_mode_host_failure:
        observed_failure = "code_mode_host_startup"
        reason = "codex_strict_exec_code_mode_host_failed"
    elif uses_real_llm:
        observed_failure = "model_activity"
        reason = "codex_strict_exec_model_activity"
    elif invalid_schema:
        observed_failure = "invalid_output_schema"
        reason = (
            None if returncode_nonzero else "codex_strict_exec_invalid_schema_accepted"
        )
    else:
        observed_failure = "unexpected"
        reason = "codex_strict_exec_canary_failed"
    return {
        "profile": "aichiver-site-ai-codex-strict-exec-canary-v1",
        "status": "ready" if ready else "not_ready",
        "uses_real_llm": uses_real_llm,
        "strict_config": True,
        "expected_failure": "invalid_output_schema",
        "observed_failure": observed_failure,
        "returncode_nonzero": returncode_nonzero,
        "reason": reason,
    }


def _last_json_object(raw: object) -> dict[str, object] | None:
    for line in reversed(str(raw or "").splitlines()):
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            return payload
    return None
