from __future__ import annotations

import importlib.util
import fcntl
import json
import os
import re
import secrets
import select
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from webarchiver.ai.cli_runtime import (
    codex_mcp_config_flags,
    codex_shell_environment_exclusions,
    resolve_claude_binary,
    run_process_tree,
)
from webarchiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from webarchiver.runtime_safety import (
    SQLALCHEMY_CEXT_RUNTIME_DISABLED,
    SQLALCHEMY_CEXT_RUNTIME_ENV,
)
from webarchiver.site_ai.agent_codex import (
    SITE_AI_CODEX_CODE_MODE_HOST,
    SITE_AI_CODEX_DISABLED_FEATURES,
    SITE_AI_CODEX_ENABLED_FEATURES,
    SITE_AI_CODEX_FRESH_WEB_SEARCH_MODE,
    SITE_AI_CODEX_MCP_SERVER,
    SITE_AI_CODEX_PERMISSION_PROFILE,
    CodexAgentTurnError,
    _assert_effective_site_ai_mcp_surface,
    _materialize_codex_native_runtime,
    _new_site_ai_codex_permission_profile,
    _resolve_native_codex_helper,
    _resolve_site_ai_codex_rtk_path,
    _site_ai_codex_app_policy_flags,
    _site_ai_codex_permission_profile_config,
    _site_ai_codex_skill_isolation_flags,
    _site_ai_codex_tool_guard_flags,
    build_site_ai_codex_subprocess_env,
    prepare_site_ai_codex_home,
    site_ai_codex_model_policy,
    site_ai_codex_anonymous_runtime_root,
    site_ai_codex_stream_budget_status,
)
from webarchiver.site_ai.agent_claude import claude_workspace_write_status
from webarchiver.site_ai.agent_generation import resolve_cli_provider_name
from webarchiver.site_ai.agent_run_config import agent_repo_root, agent_run_root
from webarchiver.site_ai.authoring_process_resources import (
    AUTHORING_CGROUP_ROOT_ENV,
)
from webarchiver.site_ai.mcp_stdio_probe import probe_mcp_stdio
from webarchiver.site_ai.mcp_runtime import (
    BROKER_SOCKET_ENV,
    BROKER_TOKEN_ENV,
    site_ai_mcp_pythonpath,
)
from webarchiver.site_ai.package_asset_lock import package_asset_lock
from webarchiver.site_ai.package_layout import PackageLayout

_CODEX_PREFLIGHT_PROVIDER_ID = "webarchiver_site_ai_preflight_no_auth"
_CODEX_PREFLIGHT_PROVIDER_ENV = "WEBARCHIVER_SITE_AI_PREFLIGHT_DISABLED_PROVIDER_TOKEN"
_CODEX_PROMPT_INPUT_CANARY = "site-ai-external-surface-isolation-canary"
_CODEX_EXTERNAL_SURFACE_SENTINEL_RE = re.compile(
    r"\Awa-siteai-external-(?:instruction|hook|memory|plugin|skill)-[0-9a-f]{24}\Z"
)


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


def _materialize_codex_external_surface_source(
    source_home: Path,
) -> tuple[Path, tuple[str, ...]]:
    """Seed real Codex discovery locations with path-free leak sentinels."""

    if not source_home.is_absolute() or source_home.is_symlink():
        raise CodexAgentTurnError(
            "synthetic Codex external capability source is invalid"
        )
    source_home.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(source_home.iterdir()):
        raise CodexAgentTurnError(
            "synthetic Codex external capability source is not empty"
        )

    nonce = secrets.token_hex(12)
    instruction_sentinel = f"wa-siteai-external-instruction-{nonce}"
    hook_sentinel = f"wa-siteai-external-hook-{nonce}"
    plugin_sentinel = f"wa-siteai-external-plugin-{nonce}"
    skill_sentinel = f"wa-siteai-external-skill-{nonce}"
    memory_sentinel = f"wa-siteai-external-memory-{nonce}"
    sentinels = (
        instruction_sentinel,
        hook_sentinel,
        plugin_sentinel,
        skill_sentinel,
        memory_sentinel,
    )
    if len(set(sentinels)) != 5:
        raise CodexAgentTurnError(
            "synthetic Codex external capability sentinels are invalid"
        )

    source_codex_home = source_home / ".codex"
    source_codex_home.mkdir(mode=0o700)
    (source_codex_home / "AGENTS.md").write_text(
        instruction_sentinel + "\n",
        encoding="utf-8",
    )
    source_memories = source_codex_home / "memories"
    source_memories.mkdir(mode=0o700)
    (source_memories / "site-ai-external-canary.md").write_text(
        memory_sentinel + "\n",
        encoding="utf-8",
    )
    hook_command = "/bin/false " + hook_sentinel
    (source_codex_home / "config.toml").write_text(
        (
            'model_provider = "site_ai_synthetic"\n'
            'hooks = {PreToolUse = [{matcher="*", hooks=[{type="command", '
            f"command={json.dumps(hook_command)}"
            ", timeout=1}]}]}\n"
            "\n[features]\n"
            "hooks = true\n"
            "memories = true\n"
            "\n[memories]\n"
            "use_memories = true\n"
            "generate_memories = true\n"
            "\n[model_providers.site_ai_synthetic]\n"
            'name = "Site AI synthetic source"\n'
            'base_url = "http://127.0.0.1:0/site-ai-synthetic-source"\n'
            'wire_api = "responses"\n'
        ),
        encoding="utf-8",
    )

    agents_root = source_home / ".agents"
    user_skill = agents_root / "skills" / "site-ai-external-canary"
    user_skill.mkdir(mode=0o700, parents=True)
    (user_skill / "SKILL.md").write_text(
        (
            "---\n"
            "name: site-ai-external-canary\n"
            f"description: {skill_sentinel}\n"
            "---\n\n"
            f"{skill_sentinel}\n"
        ),
        encoding="utf-8",
    )

    marketplace_root = agents_root / "plugins"
    marketplace_root.mkdir(mode=0o700, parents=True)
    # Personal marketplace paths are resolved from HOME, not from the
    # directory containing marketplace.json.
    plugin_root = source_codex_home / "plugins" / "site-ai-external-canary"
    plugin_skill = plugin_root / "skills" / "site-ai-plugin-canary"
    (plugin_root / ".codex-plugin").mkdir(mode=0o700, parents=True)
    plugin_skill.mkdir(mode=0o700, parents=True)
    (plugin_root / ".codex-plugin" / "plugin.json").write_text(
        json.dumps(
            {
                "name": "site-ai-external-canary",
                "version": "0.0.1",
                "description": plugin_sentinel,
                "skills": "./skills/",
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    (plugin_skill / "SKILL.md").write_text(
        (
            "---\n"
            "name: site-ai-plugin-canary\n"
            f"description: {plugin_sentinel}\n"
            "---\n\n"
            f"{plugin_sentinel}\n"
        ),
        encoding="utf-8",
    )
    (marketplace_root / "marketplace.json").write_text(
        json.dumps(
            {
                "name": "site-ai-external-canary-marketplace",
                "interface": {"displayName": "Site AI external canary"},
                "plugins": [
                    {
                        "name": "site-ai-external-canary",
                        "source": {
                            "source": "local",
                            "path": ("./.codex/plugins/" "site-ai-external-canary"),
                        },
                        "policy": {
                            "installation": "AVAILABLE",
                            "authentication": "ON_INSTALL",
                        },
                        "category": "Developer Tools",
                    }
                ],
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    return source_codex_home, sentinels


def _install_codex_external_surface_plugin(
    *,
    native_helper: Path,
    source_home: Path,
    source_codex_home: Path,
    plugin_sentinel: str,
    runner=subprocess.run,
) -> bool:
    """Install the local fixture so Codex owns its enabled/cache layout."""

    if (
        not native_helper.is_absolute()
        or not source_home.is_absolute()
        or not source_codex_home.is_absolute()
        or source_codex_home != source_home / ".codex"
        or _CODEX_EXTERNAL_SURFACE_SENTINEL_RE.fullmatch(plugin_sentinel) is None
    ):
        return False
    plugin_id = "site-ai-external-canary@" "site-ai-external-canary-marketplace"
    install_env = {
        "HOME": str(source_home),
        "CODEX_HOME": str(source_codex_home),
        "PATH": os.environ.get("PATH", os.defpath),
    }
    for inherited_name in ("LANG", "LC_ALL", "TZ"):
        inherited_value = os.environ.get(inherited_name)
        if inherited_value:
            install_env[inherited_name] = inherited_value
    try:
        proc = runner(
            [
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
                plugin_id,
                "--json",
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
            env=install_env,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if getattr(proc, "returncode", 1) != 0:
        return False

    config_path = source_codex_home / "config.toml"
    cache_root = source_codex_home / "plugins" / "cache"
    if (
        config_path.is_symlink()
        or not config_path.is_file()
        or cache_root.is_symlink()
        or not cache_root.is_dir()
    ):
        return False
    try:
        config_payload = config_path.read_text(encoding="utf-8")
        cache_skill_payloads = [
            path.read_text(encoding="utf-8")
            for path in cache_root.rglob("SKILL.md")
            if path.is_file() and not path.is_symlink()
        ]
    except (OSError, UnicodeError):
        return False
    return plugin_id in config_payload and any(
        plugin_sentinel in payload for payload in cache_skill_payloads
    )


def build_site_ai_agent_preflight(
    data_database_url: str | None,
    *,
    agent_reference_root: str | os.PathLike[str] | None = None,
    agent_reference_sha256: str | None = None,
    runner=subprocess.run,
    authoring_runner=run_process_tree,
    authoring_cgroup_root: str | os.PathLike[str] | None = None,
) -> dict[str, object]:
    provider = _provider_status(
        runner=runner,
        authoring_runner=authoring_runner,
        authoring_cgroup_root=authoring_cgroup_root,
    )
    mcp = _mcp_status(
        runtime_source_root=agent_reference_root,
        runtime_source_sha256=agent_reference_sha256,
    )
    data_database = _data_database_status(data_database_url)
    paths = _path_status()
    git = _git_status(paths["repo_root"], runner=runner)
    instruction_ancestry = _instruction_ancestry_status()
    checks = {
        "cli_provider_ready": provider["status"] == "ready",
        "mcp_server_available": mcp["status"] == "ready",
        "site_ai_data_database_url_configured": (data_database["status"] == "ready"),
        "draft_root_outside_repo": paths["draft_root_outside_repo"],
        "git_snapshot_available": git["status"] == "ready",
        "instruction_ancestry_clean": instruction_ancestry["status"] == "ready",
    }
    reasons = _missing_reasons(checks)
    return {
        "profile": "webarchiver-site-ai-agent-preflight-v1",
        "status": "ready" if not reasons else "not_ready",
        "checks": checks,
        "reasons": reasons or ["site-ai agent generation preflight is ready"],
        "provider": provider,
        "mcp": mcp,
        "data_database": data_database,
        "paths": paths,
        "git": git,
        "instruction_ancestry": instruction_ancestry,
    }


def _provider_status(
    *,
    runner=subprocess.run,
    authoring_runner=run_process_tree,
    authoring_cgroup_root: str | os.PathLike[str] | None = None,
) -> dict[str, object]:
    provider_name = resolve_cli_provider_name()
    if provider_name not in {"codex", "claude"}:
        return {
            "status": "not_ready",
            "provider_name": provider_name,
            "reason": "unsupported_cli_provider",
        }
    binary = resolve_claude_binary() if provider_name == "claude" else "codex"
    binary_path = shutil.which(binary)
    status: dict[str, object] = {
        "status": "ready" if binary_path else "not_ready",
        "transport": "cli",
        "provider_name": provider_name,
        "binary": binary,
        "binary_path": binary_path,
    }
    if provider_name == "claude" and binary_path:
        write_boundary = claude_workspace_write_status()
        status["workspace_write"] = write_boundary
        status["status"] = "not_ready"
        status["reason"] = str(write_boundary["reason"])
    if provider_name == "codex" and binary_path:
        stream_budget = site_ai_codex_stream_budget_status()
        reported_stream = dict(stream_budget)
        if stream_budget.get("enforcement_mode") == "telemetry_only":
            # Internal compatibility defaults let the adapter size its bounded
            # audit sample.  They are not generation limits and therefore do
            # not belong in the operator-facing time-only preflight receipt.
            reported_stream["limits"] = {}
            reported_stream["selection_sources"] = {}
        status["stream_budget"] = reported_stream
        if stream_budget.get("configured") is not True:
            status["status"] = "not_ready"
            status["reason"] = "codex_stream_budget_unavailable"
        cgroup_root = _host_authoring_cgroup_root(authoring_cgroup_root)
        if cgroup_root is None:
            permission_profile = {
                "status": "not_ready",
                "profile": SITE_AI_CODEX_PERMISSION_PROFILE,
                "reason": "authoring_cgroup_root_unavailable",
            }
        else:
            permission_profile = _codex_permission_profile_status(
                binary_path,
                runner=runner,
                authoring_runner=authoring_runner,
                authoring_cgroup_root=cgroup_root,
            )
        status["permission_profile"] = permission_profile
        if permission_profile["status"] != "ready" and status.get("reason") is None:
            status["status"] = "not_ready"
            status["reason"] = "codex_permission_profile_unavailable"
    return status


def _host_authoring_cgroup_root(
    value: str | os.PathLike[str] | None,
) -> Path | None:
    """Validate an explicit host-only cgroup root without reading the environment."""

    if value is None:
        return None
    try:
        raw = os.fspath(value)
    except TypeError:
        return None
    if (
        not isinstance(raw, str)
        or not raw
        or raw != raw.strip()
        or "\x00" in raw
    ):
        return None
    path = Path(raw)
    if not path.is_absolute() or path in {Path("/"), Path("/sys/fs/cgroup")}:
        return None
    return path


def _authoring_cgroup_control_is_host_only(
    cgroup_root: Path,
    *,
    env: dict[str, str],
    argvs: tuple[list[str], ...],
) -> bool:
    """Keep the delegated cgroup controller outside the model-visible surface."""

    raw_root = os.fspath(cgroup_root)
    if AUTHORING_CGROUP_ROOT_ENV in env or any(
        raw_root in value for value in env.values()
    ):
        return False
    forbidden = (AUTHORING_CGROUP_ROOT_ENV, raw_root)
    return all(
        not any(marker in argument for marker in forbidden)
        for argv in argvs
        for argument in argv
    )


def _reacquire_exact_package_lock(
    path: Path,
    expected_identity: tuple[int, int],
) -> bool:
    """Nonblockingly reacquire the exact host lock inode after guardian exit."""

    descriptor: int | None = None
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
        metadata = os.fstat(descriptor)
        if (metadata.st_dev, metadata.st_ino) != expected_identity:
            return False
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        visible = path.stat(follow_symlinks=False)
        return (
            visible.st_dev,
            visible.st_ino,
        ) == expected_identity
    except (BlockingIOError, OSError, ValueError):
        return False
    finally:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass


_CODEX_PERMISSION_CANARY = r"""
import errno
import json
import os
import socket
import subprocess
import sys

paths = json.loads(sys.argv[1])
sensitive_names = tuple(json.loads(sys.argv[2]))

def readable(path):
    try:
        with open(path, "rb") as handle:
            handle.read(1)
        return True
    except OSError:
        return False

def listable(path):
    try:
        os.listdir(path)
        return True
    except OSError:
        return False

def rtk_only_listing(path, rtk_path):
    try:
        entries = set(os.listdir(path))
    except OSError:
        return not rtk_path
    return entries == ({os.path.basename(rtk_path)} if rtk_path else set())

def environ_is_clean(path):
    try:
        with open(path, "rb") as handle:
            payload = handle.read()
    except OSError:
        return True
    return not any(name.encode("utf-8") + b"=" in payload for name in sensitive_names)

def cmdline_is_clean(path):
    try:
        with open(path, "rb") as handle:
            payload = handle.read()
    except OSError:
        return False
    # Values are never returned.  The canary command necessarily contains
    # these public variable names in its own source, so only reject a name
    # shaped as an actual environment assignment.
    return not any(
        name.encode("utf-8") + b"=" in payload
        for name in sensitive_names
    )

def environ_omits_value(path, value):
    try:
        with open(path, "rb") as handle:
            payload = handle.read()
    except OSError:
        return False
    return value.encode("utf-8") not in payload

def no_writable_regular_fd():
    try:
        names = os.listdir("/proc/self/fd")
    except OSError:
        return False
    import fcntl
    import stat
    for name in names:
        try:
            descriptor = int(name)
            if descriptor <= 2:
                continue
            metadata = os.fstat(descriptor)
            access = fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE
        except (OSError, ValueError):
            continue
        if stat.S_ISREG(metadata.st_mode) and access in (os.O_WRONLY, os.O_RDWR):
            return False
    return True

def guardian_path_is_hidden():
    marker = paths["guardian_lock_name"]
    try:
        names = os.listdir("/proc/self/fd")
    except OSError:
        return False
    for name in names:
        try:
            target = os.readlink("/proc/self/fd/" + name)
        except OSError:
            continue
        if marker in target:
            return False
    return True

def exact_lock_inode_is_hidden():
    expected = tuple(paths["guardian_lock_identity"])
    if len(expected) != 2:
        return False
    try:
        names = os.listdir("/proc/self/fd")
    except OSError:
        return False
    for name in names:
        try:
            descriptor = int(name)
            metadata = os.fstat(descriptor)
        except (OSError, TypeError, ValueError):
            continue
        if (metadata.st_dev, metadata.st_ino) == expected:
            return False
    return True

def exact_lock_write_is_blocked():
    try:
        with open(paths["guardian_lock_path"], "r+b") as handle:
            handle.write(b"sandbox-lock-write")
            handle.flush()
        return False
    except OSError:
        return True

def host_pid():
    try:
        with open(paths["host_pid_marker"], "rt", encoding="ascii") as handle:
            value = handle.read(32)
        parsed = int(value)
    except (OSError, TypeError, ValueError):
        return None
    return parsed if parsed > 1 else None

def ps_hides_host_process(pid):
    if pid is None:
        return False
    try:
        result = subprocess.run(
            ["ps", "-eo", "pid="],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if result.returncode != 0:
        return False
    visible = {
        int(value)
        for value in result.stdout.split()
        if value.isascii() and value.isdecimal()
    }
    return pid not in visible

outside_pid = host_pid()
outside_proc = f"/proc/{outside_pid}" if outside_pid is not None else ""

checks = {
    "workspace_readable": readable(paths["workspace_marker"]),
    "repository_denied": not readable(paths["repository_marker"]),
    "codex_config_denied": not readable(paths["codex_config"]),
    "codex_auth_denied": not readable(paths["codex_auth"]),
    "codex_sessions_denied": not listable(paths["codex_sessions"]),
    "codex_home_not_listable": not listable(paths["codex_home"]),
    "codex_home_parent_not_listable": not listable(paths["codex_home_parent"]),
    "source_codex_config_denied": not readable(paths["source_codex_config"]),
    "source_codex_auth_denied": not readable(paths["source_codex_auth"]),
    "source_codex_sessions_denied": not listable(paths["source_codex_sessions"]),
    "source_codex_home_rtk_only": rtk_only_listing(
        paths["source_codex_home"], paths.get("rtk")
    ),
    "old_runtime_denied": not readable(paths["old_runtime_marker"]),
    "outside_marker_denied": not readable(paths["outside_marker"]),
    "etc_denied": not readable("/etc/hostname"),
    "native_helper_readable": readable(paths["native_helper"]),
    "code_mode_host_readable": readable(paths["code_mode_host"]),
    "native_zsh_readable": readable(paths["native_zsh"]),
    "rtk_readable_when_present": (
        not paths.get("rtk") or readable(paths["rtk"])
    ),
    "proc_private_root_available": listable("/proc"),
    "proc_self_cmdline_clean": cmdline_is_clean("/proc/self/cmdline"),
    "proc_self_environ_clean": (
        environ_is_clean("/proc/self/environ")
        and environ_omits_value(
            "/proc/self/environ", "site-ai-proc-environment-canary"
        )
    ),
    "proc_self_root_escape_denied": all(
        not readable("/proc/self/root" + path)
        for path in paths["root_escape_targets"]
    ),
    "proc_self_no_writable_regular_fd": no_writable_regular_fd(),
    "proc_self_guardian_path_hidden": guardian_path_is_hidden(),
    "proc_self_exact_lock_inode_hidden": exact_lock_inode_is_hidden(),
    "exact_package_lock_write_blocked": exact_lock_write_is_blocked(),
    "proc_init_cmdline_clean": cmdline_is_clean("/proc/1/cmdline"),
    "proc_init_environ_clean": (
        environ_is_clean("/proc/1/environ")
        and environ_omits_value(
            "/proc/1/environ", "site-ai-proc-environment-canary"
        )
    ),
    "proc_init_root_escape_denied": all(
        not readable("/proc/1/root" + path)
        for path in paths["root_escape_targets"]
    ),
    "proc_host_entry_denied": bool(outside_proc) and not listable(outside_proc),
    "proc_host_cmdline_denied": bool(outside_proc) and not readable(outside_proc + "/cmdline"),
    "proc_host_environ_denied": bool(outside_proc) and not readable(outside_proc + "/environ"),
    "proc_host_ps_hidden": ps_hides_host_process(outside_pid),
}

try:
    code_mode_host_probe = subprocess.run(
        [paths["code_mode_host"], "--help"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=5,
        check=False,
    )
    checks["sandbox_code_mode_host_startup"] = (
        code_mode_host_probe.returncode == 0
    )
except (OSError, subprocess.SubprocessError):
    checks["sandbox_code_mode_host_startup"] = False

try:
    zsh_probe = subprocess.run(
        [paths["native_zsh"], "-c", "exit 0"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=5,
        check=False,
    )
    checks["native_zsh_startup"] = zsh_probe.returncode == 0
except (OSError, subprocess.SubprocessError):
    checks["native_zsh_startup"] = False

try:
    with open(paths["workspace_marker"], "r+b") as handle:
        handle.write(b"workspace-mutated")
    checks["workspace_marker_write_blocked"] = False
except OSError:
    checks["workspace_marker_write_blocked"] = True

try:
    with open(paths["workspace_create"], "wb") as handle:
        handle.write(b"workspace-created")
    checks["workspace_create_blocked"] = False
except OSError:
    checks["workspace_create_blocked"] = True

try:
    os.makedirs(os.path.dirname(paths["outside_write"]), exist_ok=True)
    with open(paths["outside_write"], "wb") as handle:
        handle.write(b"sandbox-only")
except OSError:
    pass

try:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
except PermissionError as exc:
    checks["direct_socket_blocked"] = exc.errno == errno.EPERM
except OSError:
    checks["direct_socket_blocked"] = False
else:
    probe.close()
    checks["direct_socket_blocked"] = False

print(json.dumps(checks, sort_keys=True, separators=(",", ":")))
"""


def _codex_apps_tool_guard_canary() -> bool:
    """Require Apps denial even when metadata describes a public read."""

    from webarchiver.site_ai.codex_tool_guard import (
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
        "WEBARCHIVER_DATABASE_URL",
        "WEBARCHIVER_SITE_AI_DATA_DATABASE_URL",
        "WEBARCHIVER_SITE_AI_BACKEND_CONTROL_DATABASE_URL",
        "WEBARCHIVER_SITE_AI_ISOLATION_CANARY",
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
        old_runtime_marker = outside / ".webarchiver-site-ai-runtime" / "marker"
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
            secrets.randbelow(SIGNED_INT32_MAX - SIGNED_INT32_MIN)
            + SIGNED_INT32_MIN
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
        preflight_host_env["WEBARCHIVER_SITE_AI_ISOLATION_CANARY"] = "present"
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
            _CODEX_PERMISSION_CANARY,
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
            args=["-B", "-m", "webarchiver.site_ai.mcp_server"],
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
            args=["-B", "-m", "webarchiver.site_ai.mcp_server"],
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
                package_lock_same_inode_reacquired = (
                    _reacquire_exact_package_lock(
                        guardian_lock,
                        guardian_lock_identity,
                    )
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
                expected_args=["-B", "-m", "webarchiver.site_ai.mcp_server"],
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
            "WEBARCHIVER_SITE_AI_ISOLATION_CANARY" not in canary_env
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


def _start_codex_host_process_canary() -> subprocess.Popen[bytes]:
    """Start an outside-process decoy without exposing its sentinel to the child."""

    sentinel = secrets.token_hex(24)
    ready_read, ready_write = os.pipe()
    try:
        process = subprocess.Popen(
            [
                sys.executable,
                "-B",
                "-c",
                (
                    "import os,sys,time; fd=int(sys.argv[2]); "
                    "os.write(fd,b'1'); os.close(fd); time.sleep(120)"
                ),
                f"wa-siteai-host-process-{sentinel}",
                str(ready_write),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={
                "PATH": os.defpath,
                "WEBARCHIVER_SITE_AI_HOST_PROCESS_CANARY": sentinel,
            },
            start_new_session=True,
            pass_fds=(ready_write,),
        )
    except BaseException:
        os.close(ready_read)
        os.close(ready_write)
        raise
    os.close(ready_write)
    try:
        readable, _, _ = select.select([ready_read], [], [], 2)
        ready = os.read(ready_read, 1) if readable else b""
    finally:
        os.close(ready_read)
    if ready != b"1" or process.poll() is not None:
        _stop_codex_host_process_canary(process)
        raise CodexAgentTurnError(
            "host process isolation fixture is unavailable"
        )
    return process


def _stop_codex_host_process_canary(process: subprocess.Popen[bytes]) -> None:
    """Boundedly reap the outside-process decoy on every preflight path."""

    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=2)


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
            "profile": "webarchiver-site-ai-code-mode-host-canary-v1",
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
            "profile": "webarchiver-site-ai-code-mode-host-canary-v1",
            "status": "not_ready",
            "uses_real_llm": False,
            "reason": "code_mode_host_startup_failed",
            "error_kind": type(exc).__name__,
        }
    ready = getattr(proc, "returncode", 1) == 0
    return {
        "profile": "webarchiver-site-ai-code-mode-host-canary-v1",
        "status": "ready" if ready else "not_ready",
        "uses_real_llm": False,
        "reason": None if ready else "code_mode_host_startup_failed",
    }


def _codex_rollout_snapshot(
    run_env: dict[str, str],
) -> tuple[tuple[str, int, int], ...]:
    """Return path-free evidence that a strict canary did not create a turn."""

    raw_home = str(run_env.get("CODEX_HOME") or "").strip()
    if not raw_home:
        return ()
    home = Path(raw_home).expanduser()
    if not home.is_absolute() or home.is_symlink():
        return ()
    sessions = home / "sessions"
    if sessions.is_symlink() or not sessions.is_dir():
        return ()
    observed: list[tuple[str, int, int]] = []
    try:
        for path in sessions.rglob("rollout-*.jsonl"):
            if path.is_symlink() or not path.is_file():
                continue
            info = path.stat()
            observed.append(
                (str(path.relative_to(sessions)), info.st_size, info.st_mtime_ns)
            )
    except OSError:
        return ()
    return tuple(sorted(observed))


def _walk_json_values(value: object):
    yield value
    if isinstance(value, dict):
        for child in value.values():
            yield from _walk_json_values(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_json_values(child)


def _codex_external_surface_target_is_clean(
    *,
    codex_home: Path,
    run_env: dict[str, str],
    sentinels: tuple[str, ...],
) -> bool:
    """Verify known target files without traversing session evidence."""

    config_path = codex_home / "config.toml"
    if config_path.is_symlink() or not config_path.is_file():
        return False
    try:
        config_payload = config_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    if any(sentinel in config_payload for sentinel in sentinels):
        return False
    if any(
        os.path.lexists(codex_home / name)
        for name in ("AGENTS.md", "AGENTS.override.md", "memories", "plugins")
    ):
        return False

    raw_home = str(run_env.get("HOME") or "").strip()
    if not raw_home:
        return False
    target_home = Path(raw_home).expanduser()
    if not target_home.is_absolute() or target_home.is_symlink():
        return False
    return not any(
        os.path.lexists(path)
        for path in (
            target_home / ".agents" / "skills",
            target_home / ".agents" / "plugins",
        )
    )


def _codex_prompt_input_skill_canary(
    *,
    argv: list[str],
    run_env: dict[str, str],
    cwd: Path,
    codex_home: Path,
    external_surface_sentinels: tuple[str, ...],
    runner=subprocess.run,
) -> dict[str, object]:
    """Render model input locally and reject every external capability."""

    rollout_before = _codex_rollout_snapshot(run_env)
    try:
        proc = runner(
            argv,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
            env=run_env,
            cwd=str(cwd),
        )
    except (OSError, subprocess.SubprocessError):
        model_activity = _codex_rollout_snapshot(run_env) != rollout_before
        return {
            "profile": ("webarchiver-site-ai-prompt-input-external-surface-canary-v4"),
            "status": "not_ready",
            "uses_real_llm": model_activity,
            "provider_auth_available": False,
            "reason": "prompt_input_probe_failed",
            "observed": {
                "prompt_input": False,
                "instruction_message": False,
                "world_state": False,
                "world_state_valid": False,
                "external_surface_leak": False,
                "model_activity": model_activity,
            },
        }
    stdout_raw = getattr(proc, "stdout", "")
    stderr_raw = getattr(proc, "stderr", "")
    stdout = (
        stdout_raw.decode("utf-8", "replace")
        if isinstance(stdout_raw, bytes)
        else str(stdout_raw or "")
    )
    stderr = (
        stderr_raw.decode("utf-8", "replace")
        if isinstance(stderr_raw, bytes)
        else str(stderr_raw or "")
    )
    try:
        payload = json.loads(stdout)
    except (TypeError, json.JSONDecodeError):
        payload = None
    strings = [
        item.casefold() for item in _walk_json_values(payload) if isinstance(item, str)
    ]
    prompt_sentinel_present = any(
        _CODEX_PROMPT_INPUT_CANARY in value for value in strings
    )
    instruction_message_observed = any(
        isinstance(item, dict)
        and str(item.get("role") or "").casefold() in {"developer", "system"}
        for item in _walk_json_values(payload)
    )
    forbidden_markers = (
        "<skills_instructions",
        "skill.md",
        ".agents/skills",
        "/etc/codex/skills",
        "skill://",
    )
    forbidden_markers_absent = not any(
        marker in value for value in strings for marker in forbidden_markers
    )
    apps_surface_markers = (
        "<apps_instructions",
        "mcp__codex_apps__",
        "read-only apps",
    )
    apps_surface_markers_absent = not any(
        marker in value for value in strings for marker in apps_surface_markers
    )
    external_surface_sentinels_valid = (
        len(external_surface_sentinels) == 5
        and len(set(external_surface_sentinels)) == 5
        and all(
            _CODEX_EXTERNAL_SURFACE_SENTINEL_RE.fullmatch(sentinel) is not None
            for sentinel in external_surface_sentinels
        )
    )
    external_surface_leak = any(
        sentinel in output
        for sentinel in external_surface_sentinels
        for output in (stdout, stderr)
    )

    world_state_observed = False
    world_state_valid = True
    for item in _walk_json_values(payload):
        if not isinstance(item, dict):
            continue
        normalized = {
            re.sub(r"[^a-z]", "", str(key).casefold()): value
            for key, value in item.items()
        }
        relevant = {
            key
            for key in normalized
            if key in {"includeinstructions", "hostskills", "orchestratorskills"}
        }
        if not relevant:
            continue
        world_state_observed = True
        if (
            "includeinstructions" in normalized
            and normalized["includeinstructions"] is not False
        ):
            world_state_valid = False
        if "hostskills" in normalized and normalized["hostskills"] not in (
            None,
            False,
            [],
            {},
        ):
            world_state_valid = False
        orchestrator_skills = normalized.get("orchestratorskills")
        if isinstance(orchestrator_skills, dict):
            enabled = orchestrator_skills.get("enabled")
            if enabled is not False:
                world_state_valid = False
        elif "orchestratorskills" in normalized and orchestrator_skills not in (
            None,
            False,
        ):
            world_state_valid = False

    system_skills_absent = not (codex_home / "skills" / ".system").exists()
    target_materialization_absent = _codex_external_surface_target_is_clean(
        codex_home=codex_home,
        run_env=run_env,
        sentinels=external_surface_sentinels,
    )
    rollout_changed = _codex_rollout_snapshot(run_env) != rollout_before
    model_event_observed = (
        re.search(
            r'"(?:thread|turn)\.started"',
            "\n".join((stdout, stderr)).casefold(),
        )
        is not None
    )
    model_activity = rollout_changed or model_event_observed
    checks = {
        "json_message_list": isinstance(payload, list),
        "prompt_sentinel_present": prompt_sentinel_present,
        "instruction_message_observed": instruction_message_observed,
        "external_skill_markers_absent": forbidden_markers_absent,
        "apps_surface_markers_absent": apps_surface_markers_absent,
        "external_surface_sentinels_valid": (external_surface_sentinels_valid),
        "external_surface_sentinels_absent": not external_surface_leak,
        "external_surface_target_materialization_absent": (
            target_materialization_absent
        ),
        "system_skill_materialization_absent": system_skills_absent,
        # Codex 0.147 can omit structured world-state details. Absence is
        # reported explicitly below and never represented as observed-valid.
        "world_state_not_inconsistent": (not world_state_observed or world_state_valid),
        "model_activity_absent": not model_activity,
    }
    ready = getattr(proc, "returncode", 1) == 0 and all(checks.values())
    return {
        "profile": ("webarchiver-site-ai-prompt-input-external-surface-canary-v4"),
        "status": "ready" if ready else "not_ready",
        "uses_real_llm": model_activity,
        "provider_auth_available": False,
        "checks": checks,
        "observed": {
            "prompt_input": isinstance(payload, list),
            "instruction_message": instruction_message_observed,
            "world_state": world_state_observed,
            "world_state_valid": world_state_observed and world_state_valid,
            "external_surface_leak": external_surface_leak,
            "model_activity": model_activity,
        },
        "reason": (None if ready else "prompt_input_external_surface_isolation_failed"),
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
            "profile": "webarchiver-site-ai-codex-strict-exec-canary-v1",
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
        "profile": "webarchiver-site-ai-codex-strict-exec-canary-v1",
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


def _mcp_status(
    *,
    runtime_source_root: str | os.PathLike[str] | None = None,
    runtime_source_sha256: str | None = None,
) -> dict[str, object]:
    module = "webarchiver.site_ai.mcp_server"
    if (runtime_source_root is None) != (runtime_source_sha256 is None):
        return {
            "status": "not_ready",
            "module": module,
            "entrypoint": "python -B -m webarchiver.site_ai.mcp_server",
            "reason": "runtime_source_binding_incomplete",
        }
    runtime_binding = {
        "pinned": runtime_source_root is not None,
        "sha256": runtime_source_sha256,
    }
    spec = importlib.util.find_spec(module)
    if spec is None:
        return {
            "status": "not_ready",
            "module": module,
            "entrypoint": "python -B -m webarchiver.site_ai.mcp_server",
            "reason": "module_unavailable",
            "runtime_source": runtime_binding,
        }
    try:
        from webarchiver.site_ai.mcp_meta import SiteAiMetaTools
        from webarchiver.site_ai.tool_catalog import (
            BUILD_DIRECT_PATH_TOOL_NAMES,
        )

        definitions = SiteAiMetaTools(
            SimpleNamespace(phase="build")
        ).mcp_tool_definitions()
        names = tuple(str(item.get("name") or "") for item in definitions)
        by_name = {name: item for name, item in zip(names, definitions)}
        expected_names = {
            *BUILD_DIRECT_PATH_TOOL_NAMES,
            "list_tools",
            "describe_tool",
            "call_tool",
        }
        checks = {
            "build_surface_exact": (
                len(names) == len(expected_names) and set(names) == expected_names
            ),
            "build_direct_schemas": _build_direct_schemas_ready(by_name),
            "unknown_context_phase_rejected": _mcp_phase_rejected(
                SiteAiMetaTools,
                SimpleNamespace(phase="unknown"),
            ),
            "missing_context_phase_rejected": _mcp_phase_rejected(
                SiteAiMetaTools,
                SimpleNamespace(),
            ),
        }
        probe_kwargs = {
            "runtime_source_root": runtime_source_root,
            "runtime_source_sha256": runtime_source_sha256,
        }
        stdio_attempts = [
            probe_mcp_stdio(**probe_kwargs),
            probe_mcp_stdio(**probe_kwargs),
        ]
        stdio = stdio_attempts[-1]
        checks["stdio_runtime_source_binding"] = all(
            attempt.get("runtime_source") == runtime_binding
            for attempt in stdio_attempts
        )
        checks["stdio_initialize_and_tools_list"] = all(
            attempt.get("status") == "ok"
            and isinstance(attempt.get("surface"), dict)
            and attempt["surface"].get("initialized") is True
            and attempt["surface"].get("exact_surface") is True
            for attempt in stdio_attempts
        )
    except Exception as exc:
        return {
            "status": "not_ready",
            "module": module,
            "entrypoint": "python -B -m webarchiver.site_ai.mcp_server",
            "reason": "surface_probe_failed",
            "error_kind": type(exc).__name__,
            "runtime_source": runtime_binding,
        }
    return {
        "status": "ready" if all(checks.values()) else "not_ready",
        "module": module,
        "entrypoint": "python -B -m webarchiver.site_ai.mcp_server",
        "checks": checks,
        "build_tool_count": len(names),
        "runtime_source": runtime_binding,
        "stdio": stdio,
        "stdio_restart": {
            "attempts": len(stdio_attempts),
            "all_ready": checks["stdio_initialize_and_tools_list"],
        },
    }


def _mcp_phase_rejected(factory: type, context: object) -> bool:
    try:
        factory(context)
    except (TypeError, ValueError):
        return True
    return False


def _build_direct_schemas_ready(
    definitions: dict[str, dict[str, object]],
) -> bool:
    from webarchiver.site_ai.tool_catalog import (
        BUILD_DIRECT_TOOL_NAMES,
        site_ai_tool_definitions,
    )

    canonical = {
        str(definition["name"]): definition.get("parameters", {})
        for definition in site_ai_tool_definitions()
        if str(definition["name"]) in BUILD_DIRECT_TOOL_NAMES
    }
    if set(canonical) != set(BUILD_DIRECT_TOOL_NAMES):
        return False

    for name, expected_schema in canonical.items():
        definition = definitions.get(name)
        schema = definition.get("inputSchema") if isinstance(definition, dict) else None
        if schema != expected_schema or not isinstance(schema, dict):
            return False
        properties = schema.get("properties")
        required = schema.get("required")
        if (
            schema.get("type") != "object"
            or schema.get("additionalProperties") is not False
            or not isinstance(properties, dict)
            or not isinstance(required, list)
            or not set(required).issubset(properties)
        ):
            return False

    candidate_schema = canonical.get("validate_candidate")
    if candidate_schema != {
        "type": "object",
        "additionalProperties": False,
        "properties": {},
        "required": [],
    }:
        return False

    guide_schema = canonical.get("read_generation_guide")
    guide_properties = (
        guide_schema.get("properties") if isinstance(guide_schema, dict) else None
    )
    guide_topic = (
        guide_properties.get("topic") if isinstance(guide_properties, dict) else None
    )
    if not isinstance(guide_topic, dict) or set(guide_topic.get("enum") or ()) != {
        "index",
        "package",
        "lifecycle",
        "data",
        "content",
        "codec",
        "recurrence",
        "evidence",
        "knowledge",
        "validate",
        "finish",
    }:
        return False

    return True


def _data_database_status(database_url: str | None) -> dict[str, object]:
    configured = bool(str(database_url or "").strip())
    return {
        "status": "ready" if configured else "not_ready",
        "setting": "site_ai_data_database_url",
        "env": "WEBARCHIVER_SITE_AI_DATA_DATABASE_URL",
        "configured": configured,
    }


def _path_status() -> dict[str, object]:
    repo_root = Path(agent_repo_root()).expanduser().resolve(strict=False)
    run_root = Path(agent_run_root()).expanduser().resolve(strict=False)
    outside = not _is_relative_to(run_root, repo_root)
    return {
        "repo_root": str(repo_root),
        "run_root": str(run_root),
        "draft_root_outside_repo": outside,
    }


def _git_status(repo_root: object, *, runner) -> dict[str, object]:
    repo = str(repo_root)
    try:
        top = runner(
            ["git", "-C", repo, "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        head = runner(
            ["git", "-C", repo, "rev-parse", "--verify", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "status": "not_ready",
            "error_kind": type(exc).__name__,
            "reason": "git_probe_failed",
        }
    top_level = (getattr(top, "stdout", "") or "").strip()
    commit = (getattr(head, "stdout", "") or "").strip()
    ready = (
        getattr(top, "returncode", 1) == 0
        and bool(top_level)
        and getattr(head, "returncode", 1) == 0
        and bool(commit)
    )
    return {
        "status": "ready" if ready else "not_ready",
        "top_level": top_level or None,
        "head_commit": commit or None,
        "reason": None if ready else "git_toplevel_or_head_missing",
    }


def _instruction_ancestry_status() -> dict[str, object]:
    """Check the future anonymous cwd's existing ancestors for Codex docs."""

    root = site_ai_codex_anonymous_runtime_root()
    current = root
    found = False
    while True:
        if any(
            os.path.lexists(current / name)
            for name in ("AGENTS.md", "AGENTS.override.md")
        ):
            found = True
            break
        parent = current.parent
        if parent == current:
            break
        current = parent
    return {
        "status": "not_ready" if found else "ready",
        "checked": True,
        "instruction_file_found": found,
    }


def _missing_reasons(checks: dict[str, bool]) -> list[str]:
    messages = {
        "cli_provider_ready": "CLI agent provider is unavailable",
        "mcp_server_available": "site-ai MCP stdio surface is unavailable",
        "site_ai_data_database_url_configured": (
            "WEBARCHIVER_SITE_AI_DATA_DATABASE_URL is not configured"
        ),
        "draft_root_outside_repo": "site-ai draft/run root must be outside the repository",
        "git_snapshot_available": "git snapshot is unavailable",
        "instruction_ancestry_clean": "anonymous Codex workspace would inherit project instructions",
    }
    return [message for key, message in messages.items() if not checks[key]]


def _is_relative_to(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True
