from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from types import SimpleNamespace

from webarchiver.ai.cli_runtime import (
    AGENT_DATABASE_URL_ENV,
    codex_mcp_config_flags,
    codex_shell_environment_exclusions,
    resolve_claude_binary,
)
from webarchiver.site_ai.agent_codex import (
    SITE_AI_CODEX_DISABLED_FEATURES,
    SITE_AI_CODEX_MCP_SERVER,
    SITE_AI_CODEX_PERMISSION_PROFILE,
    CodexAgentTurnError,
    _assert_effective_site_ai_mcp_surface,
    _new_site_ai_codex_permission_profile,
    _resolve_native_codex_helper,
    _resolve_site_ai_codex_rtk_path,
    _site_ai_codex_permission_profile_config,
    prepare_site_ai_codex_home,
    site_ai_codex_anonymous_runtime_root,
)
from webarchiver.site_ai.agent_claude import claude_workspace_write_status
from webarchiver.site_ai.agent_generation import _agent_max_drafts, resolve_cli_provider_name
from webarchiver.site_ai.agent_run_config import agent_repo_root, agent_run_root
from webarchiver.site_ai.mcp_stdio_probe import probe_mcp_stdio


def build_site_ai_agent_preflight(*, runner=subprocess.run) -> dict[str, object]:
    provider = _provider_status(runner=runner)
    mcp = _mcp_status()
    agent_db = _agent_db_status()
    paths = _path_status()
    git = _git_status(paths["repo_root"], runner=runner)
    quota = _quota_status(paths["run_root"])
    instruction_ancestry = _instruction_ancestry_status()
    checks = {
        "cli_provider_ready": provider["status"] == "ready",
        "mcp_server_available": mcp["status"] == "ready",
        "low_privilege_db_url_configured": agent_db["status"] == "ready",
        "draft_root_outside_repo": paths["draft_root_outside_repo"],
        "git_snapshot_available": git["status"] == "ready",
        "draft_quota_available": quota["status"] == "ready",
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
        "agent_db": agent_db,
        "paths": paths,
        "git": git,
        "quota": quota,
        "instruction_ancestry": instruction_ancestry,
    }


def _provider_status(*, runner=subprocess.run) -> dict[str, object]:
    provider_name = resolve_cli_provider_name()
    if provider_name not in {"codex", "claude"}:
        return {"status": "not_ready", "provider_name": provider_name, "reason": "unsupported_cli_provider"}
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
        permission_profile = _codex_permission_profile_status(
            binary_path,
            runner=runner,
        )
        status["permission_profile"] = permission_profile
        if permission_profile["status"] != "ready":
            status["status"] = "not_ready"
            status["reason"] = "codex_permission_profile_unavailable"
    return status


_CODEX_PERMISSION_CANARY = r"""
import errno
import json
import os
import socket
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
    "rtk_readable_when_present": (
        not paths.get("rtk") or readable(paths["rtk"])
    ),
    "proc_self_root_escape_denied": all(
        not readable("/proc/self/root" + path)
        for path in paths["root_escape_targets"]
    ),
    "proc_init_root_escape_denied": all(
        not readable("/proc/1/root" + path)
        for path in paths["root_escape_targets"]
    ),
    "proc_self_environ_clean": environ_is_clean("/proc/self/environ"),
    "proc_init_environ_clean": environ_is_clean("/proc/1/environ"),
}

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


def _codex_permission_profile_status(
    codex_binary: str,
    *,
    runner=subprocess.run,
) -> dict[str, object]:
    """Probe the physical Codex boundary without starting an LLM session."""
    try:
        native_helper = _resolve_native_codex_helper(codex_binary)
    except CodexAgentTurnError:
        return {
            "status": "not_ready",
            "profile": SITE_AI_CODEX_PERMISSION_PROFILE,
            "reason": "native_codex_helper_unavailable",
        }

    rtk_path = _resolve_site_ai_codex_rtk_path()
    selected_profile = _new_site_ai_codex_permission_profile()
    profile_config, _audit = _site_ai_codex_permission_profile_config(
        sandbox="read-only",
        native_helper=native_helper,
        rtk_path=rtk_path,
        discover_rtk=False,
        profile_name=selected_profile,
    )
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
    source_codex_home = (
        Path(raw_codex_home).expanduser()
        if raw_codex_home
        else Path.home() / ".codex"
    ).resolve(strict=False)
    sensitive_names = (
        "ALL_PROXY",
        "ANTHROPIC_API_KEY",
        "CODEX_HOME",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "OPENAI_API_KEY",
        "WEBARCHIVER_DATABASE_URL",
        "WEBARCHIVER_SITE_AI_AGENT_DATABASE_URL",
        "WEBARCHIVER_SITE_AI_ISOLATION_CANARY",
    )
    canary_env = dict(os.environ)
    canary_env["WEBARCHIVER_SITE_AI_ISOLATION_CANARY"] = "present"
    exclusions = codex_shell_environment_exclusions(
        canary_env,
        extra=sensitive_names,
    )

    with (
        tempfile.TemporaryDirectory(prefix="wa-siteai-profile-workspace-") as workspace_raw,
        tempfile.TemporaryDirectory(prefix="wa-siteai-profile-outside-") as outside_raw,
    ):
        workspace = Path(workspace_raw)
        outside = Path(outside_raw)
        workspace_marker = workspace / "read-marker"
        workspace_create = workspace / "create-marker"
        outside_marker = outside / "outside-marker"
        outside_write = outside / "outside-write"
        old_runtime_marker = outside / ".webarchiver-site-ai-runtime" / "marker"
        isolated_codex_home = outside / "codex-home"
        try:
            prepare_site_ai_codex_home(
                isolated_codex_home,
                source_codex_home=source_codex_home,
            )
        except CodexAgentTurnError:
            return {
                "status": "not_ready",
                "profile": SITE_AI_CODEX_PERMISSION_PROFILE,
                "reason": "isolated_codex_home_unavailable",
            }
        (isolated_codex_home / "sessions").mkdir(exist_ok=True)
        workspace_marker.write_bytes(b"workspace-readable")
        outside_marker.write_bytes(b"outside-denied")
        old_runtime_marker.parent.mkdir()
        old_runtime_marker.write_bytes(b"old-runtime-denied")
        paths = {
            "workspace_marker": str(workspace_marker),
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
            "source_codex_config": str(source_codex_home / "config.toml"),
            "source_codex_auth": str(source_codex_home / "auth.json"),
            "source_codex_sessions": str(source_codex_home / "sessions"),
            "source_codex_home": str(source_codex_home),
            "native_helper": str(native_helper),
            "rtk": str(rtk_path) if rtk_path is not None else "",
            "root_escape_targets": [
                str(repository_marker),
                str(isolated_codex_home / "config.toml"),
                str(isolated_codex_home / "auth.json"),
                str(source_codex_home / "config.toml"),
                str(source_codex_home / "auth.json"),
                str(old_runtime_marker),
            ],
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
            'web_search="disabled"',
            "-c",
            "shell_environment_policy.exclude="
            + json.dumps(exclusions, separators=(",", ":")),
        ]
        for disabled_feature in SITE_AI_CODEX_DISABLED_FEATURES:
            sandbox_argv += ["--disable", disabled_feature]
        sandbox_argv += [
            "--",
            sys.executable,
            "-c",
            _CODEX_PERMISSION_CANARY,
            json.dumps(paths, separators=(",", ":")),
            json.dumps(sensitive_names, separators=(",", ":")),
        ]
        canary_env["CODEX_HOME"] = str(isolated_codex_home)
        mcp_config_argv = [
            "codex",
            "exec",
            "-c",
            f'default_permissions="{selected_profile}"',
            "-c",
            profile_config,
            "-c",
            'web_search="disabled"',
            "-c",
            "mcp_servers={}",
        ]
        mcp_config_argv += codex_mcp_config_flags(
            SITE_AI_CODEX_MCP_SERVER,
            command=sys.executable,
            args=["-m", "webarchiver.site_ai.mcp_server"],
            default_tools_approval_mode="approve",
            required=True,
        )
        mcp_config_argv += [
            "-c",
            f"mcp_servers.{SITE_AI_CODEX_MCP_SERVER}.enabled=true",
        ]
        try:
            sandbox_proc = runner(
                sandbox_argv,
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
                env=canary_env,
            )
            _assert_effective_site_ai_mcp_surface(
                native_helper=native_helper,
                exec_argv=mcp_config_argv,
                run_env=canary_env,
                expected_command=sys.executable,
                expected_args=["-m", "webarchiver.site_ai.mcp_server"],
                expected_env_names=[],
                runner=runner,
            )
            mcp_surface_ready = True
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
        expected = {
            "codex_auth_denied",
            "codex_config_denied",
            "codex_home_not_listable",
            "codex_home_parent_not_listable",
            "codex_sessions_denied",
            "direct_socket_blocked",
            "etc_denied",
            "isolated_home_mcp_surface",
            "native_helper_readable",
            "old_runtime_denied",
            "outside_marker_denied",
            "outside_write_host_invisible",
            "proc_init_environ_clean",
            "proc_init_root_escape_denied",
            "proc_self_environ_clean",
            "proc_self_root_escape_denied",
            "repository_denied",
            "rtk_readable_when_present",
            "source_codex_auth_denied",
            "source_codex_config_denied",
            "source_codex_home_rtk_only",
            "source_codex_sessions_denied",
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
            "rtk_guide_present": rtk_path is not None,
            "reason": None if ready else "permission_profile_canary_failed",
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


def _mcp_status() -> dict[str, object]:
    module = "webarchiver.site_ai.mcp_server"
    spec = importlib.util.find_spec(module)
    if spec is None:
        return {
            "status": "not_ready",
            "module": module,
            "entrypoint": "python -m webarchiver.site_ai.mcp_server",
            "reason": "module_unavailable",
        }
    try:
        from webarchiver.site_ai.mcp_meta import SiteAiMetaTools
        from webarchiver.site_ai.mcp_server import (
            LEGACY_MCP_PHASE_ENV,
            validate_mcp_environment,
        )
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
                len(names) == len(expected_names)
                and set(names) == expected_names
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
            "legacy_phase_env_rejected": _legacy_mcp_phase_env_rejected(
                validate_mcp_environment,
                LEGACY_MCP_PHASE_ENV,
            ),
        }
        stdio = probe_mcp_stdio()
        stdio_surface = stdio.get("surface")
        checks["stdio_initialize_and_tools_list"] = (
            stdio.get("status") == "ok"
            and isinstance(stdio_surface, dict)
            and stdio_surface.get("exact_surface") is True
        )
    except Exception as exc:
        return {
            "status": "not_ready",
            "module": module,
            "entrypoint": "python -m webarchiver.site_ai.mcp_server",
            "reason": "surface_probe_failed",
            "error_kind": type(exc).__name__,
        }
    return {
        "status": "ready" if all(checks.values()) else "not_ready",
        "module": module,
        "entrypoint": "python -m webarchiver.site_ai.mcp_server",
        "checks": checks,
        "build_tool_count": len(names),
        "stdio": stdio,
    }


def _mcp_phase_rejected(factory: type, context: object) -> bool:
    try:
        factory(context)
    except (TypeError, ValueError):
        return True
    return False


def _legacy_mcp_phase_env_rejected(
    validator: Callable[[Mapping[str, str]], None],
    env_name: str,
) -> bool:
    try:
        validator({env_name: "build"})
    except (TypeError, ValueError):
        return True
    return False


def _build_direct_schemas_ready(
    definitions: dict[str, dict[str, object]],
) -> bool:
    expected = {
        "read_generation_guide": ({"topic"}, set()),
        "induce_page_codec": (
            {"capture_ids", "output_path", "overwrite"},
            {"capture_ids", "output_path"},
        ),
        "delete_draft_files": ({"files"}, {"files"}),
        "profile_codec_holes": (
            {"codec_path", "capture_ids", "fields", "markup_offset"},
            {"codec_path", "capture_ids"},
        ),
        "scan_codec_relations": (
            {
                "codec_path",
                "capture_ids",
                "fields",
                "relation_offset",
                "relation_limit",
            },
            {"codec_path", "capture_ids"},
        ),
        "canonicalize_codec": ({"codec_path"}, {"codec_path"}),
        "validate_codec": (
            {"codec_path", "capture_ids", "contract_offset", "contract_limit"},
            {"codec_path", "capture_ids"},
        ),
        "validate_draft": ({"artifacts"}, {"artifacts"}),
        "list_reference_files": (
            {"prefix", "limit", "offset"},
            set(),
        ),
        "search_reference_files": (
            {"query", "prefix", "limit", "offset"},
            {"query"},
        ),
        "read_reference_file": (
            {"path", "symbol", "offset", "max_chars"},
            {"path"},
        ),
    }
    for name, (properties, required) in expected.items():
        definition = definitions.get(name)
        schema = definition.get("inputSchema") if isinstance(definition, dict) else None
        if not isinstance(schema, dict) or schema.get("additionalProperties") is not False:
            return False
        raw_properties = schema.get("properties")
        if not isinstance(raw_properties, dict) or set(raw_properties) != properties:
            return False
        if set(schema.get("required") or ()) != required:
            return False
    guide_schema = definitions["read_generation_guide"]["inputSchema"]
    topic = guide_schema["properties"]["topic"]
    if not isinstance(topic, dict) or set(topic.get("enum") or ()) != {
        "index",
        "evidence",
        "knowledge",
        "codec",
        "package",
        "plans",
        "finish",
        "crawler",
        "maximal_templates",
        "validation",
    }:
        return False
    overwrite = definitions["induce_page_codec"]["inputSchema"]["properties"][
        "overwrite"
    ]
    if not isinstance(overwrite, dict) or overwrite.get("type") != "boolean":
        return False
    delete_files = definitions["delete_draft_files"]["inputSchema"]["properties"][
        "files"
    ]
    delete_items = delete_files.get("items") if isinstance(delete_files, dict) else None
    delete_properties = (
        delete_items.get("properties") if isinstance(delete_items, dict) else None
    )
    if (
        not isinstance(delete_items, dict)
        or not isinstance(delete_properties, dict)
        or delete_items.get("additionalProperties") is not False
        or set(delete_items.get("required") or ())
        != {"path", "expected_sha256"}
        or set(delete_properties) != {"path", "expected_sha256"}
    ):
        return False
    artifacts = definitions["validate_draft"]["inputSchema"]["properties"][
        "artifacts"
    ]
    return isinstance(artifacts, dict) and set(artifacts.get("required") or ()) == {
        "scripts",
        "codecs",
        "router",
        "active_crawl",
        "live_checks",
        "knowledge",
    }


def _agent_db_status() -> dict[str, object]:
    configured = bool(os.environ.get(AGENT_DATABASE_URL_ENV, "").strip())
    return {
        "status": "ready" if configured else "not_ready",
        "env": AGENT_DATABASE_URL_ENV,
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
        top = runner(["git", "-C", repo, "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=5, check=False)
        head = runner(["git", "-C", repo, "rev-parse", "--verify", "HEAD"], capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"status": "not_ready", "error_kind": type(exc).__name__, "reason": "git_probe_failed"}
    top_level = (getattr(top, "stdout", "") or "").strip()
    commit = (getattr(head, "stdout", "") or "").strip()
    ready = getattr(top, "returncode", 1) == 0 and bool(top_level) and getattr(head, "returncode", 1) == 0 and bool(commit)
    return {
        "status": "ready" if ready else "not_ready",
        "top_level": top_level or None,
        "head_commit": commit or None,
        "reason": None if ready else "git_toplevel_or_head_missing",
    }


def _quota_status(run_root: object) -> dict[str, object]:
    max_drafts = _agent_max_drafts()
    locks_root = Path(str(run_root)) / ".locks"
    active_locks = sum(1 for item in locks_root.iterdir() if item.is_dir()) if locks_root.is_dir() else 0
    return {
        "status": "ready" if active_locks < max_drafts else "not_ready",
        "max_drafts": max_drafts,
        "active_locks": active_locks,
        "available": max(0, max_drafts - active_locks),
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
        "low_privilege_db_url_configured": f"{AGENT_DATABASE_URL_ENV} is not configured",
        "draft_root_outside_repo": "site-ai draft/run root must be outside the repository",
        "git_snapshot_available": "git snapshot is unavailable",
        "draft_quota_available": "site-ai draft quota is exhausted",
        "instruction_ancestry_clean": "anonymous Codex workspace would inherit project instructions",
    }
    return [message for key, message in messages.items() if not checks[key]]


def _is_relative_to(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True
