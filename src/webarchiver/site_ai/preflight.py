from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

from webarchiver.ai.cli_runtime import AGENT_DATABASE_URL_ENV
from webarchiver.site_ai.agent_generation import _agent_max_drafts, resolve_cli_provider_name
from webarchiver.site_ai.agent_run_config import agent_repo_root, agent_run_root


def build_site_ai_agent_preflight(*, runner=subprocess.run) -> dict[str, object]:
    provider = _provider_status()
    mcp = _mcp_status()
    agent_db = _agent_db_status()
    paths = _path_status()
    git = _git_status(paths["repo_root"], runner=runner)
    quota = _quota_status(paths["run_root"])
    checks = {
        "cli_provider_ready": provider["status"] == "ready",
        "mcp_server_available": mcp["status"] == "ready",
        "low_privilege_db_url_configured": agent_db["status"] == "ready",
        "draft_root_outside_repo": paths["draft_root_outside_repo"],
        "git_snapshot_available": git["status"] == "ready",
        "draft_quota_available": quota["status"] == "ready",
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
    }


def _provider_status() -> dict[str, object]:
    provider_name = resolve_cli_provider_name()
    if provider_name not in {"codex", "claude"}:
        return {"status": "not_ready", "provider_name": provider_name, "reason": "unsupported_cli_provider"}
    binary = "claude" if provider_name == "claude" else "codex"
    binary_path = shutil.which(binary)
    return {
        "status": "ready" if binary_path else "not_ready",
        "transport": "cli",
        "provider_name": provider_name,
        "binary": binary,
        "binary_path": binary_path,
    }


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
        from webarchiver.site_ai.tool_catalog import (
            AUTHOR_DIRECT_TOOL_NAMES,
            BUILD_DIRECT_TOOL_NAMES,
            BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
            SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME,
            WRITE_DIRECT_TOOL_NAMES,
            WRITE_EVIDENCE_BOOTSTRAP_TOOL_NAME,
        )

        build_defs = SiteAiMetaTools(
            SimpleNamespace(phase="build")
        ).mcp_tool_definitions()
        select_defs = SiteAiMetaTools(
            SimpleNamespace(phase="select")
        ).mcp_tool_definitions()
        write_defs = SiteAiMetaTools(
            SimpleNamespace(phase="write")
        ).mcp_tool_definitions()
        repair_defs = SiteAiMetaTools(
            SimpleNamespace(phase="repair")
        ).mcp_tool_definitions()
        author_defs = SiteAiMetaTools(
            SimpleNamespace(phase="author")
        ).mcp_tool_definitions()
        build_by_name = {
            str(item.get("name") or ""): item for item in build_defs
        }
        build_names = set(build_by_name)
        select_names = {str(item.get("name") or "") for item in select_defs}
        write_by_name = {
            str(item.get("name") or ""): item for item in write_defs
        }
        write_names = set(write_by_name)
        repair_names = {str(item.get("name") or "") for item in repair_defs}
        author_by_name = {
            str(item.get("name") or ""): item for item in author_defs
        }
        author_names = set(author_by_name)
        required_write = {
            WRITE_EVIDENCE_BOOTSTRAP_TOOL_NAME,
            *WRITE_DIRECT_TOOL_NAMES,
            "list_tools",
            "describe_tool",
            "call_tool",
        }
        required_build = {
            BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
            *BUILD_DIRECT_TOOL_NAMES,
            "list_tools",
            "describe_tool",
            "call_tool",
        }
        checks = {
            "build_critical_path": required_build == build_names,
            "build_direct_schemas": _build_direct_schemas_ready(build_by_name),
            "select_evidence_bootstrap": (
                SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME in select_names
            ),
            "write_critical_path": required_write <= write_names,
            "write_direct_schemas": _write_direct_schemas_ready(write_by_name),
            "author_critical_path": set(AUTHOR_DIRECT_TOOL_NAMES) == author_names,
            "author_direct_schemas": _author_direct_schemas_ready(author_by_name),
            "author_induction_blocked": not {
                "induce_page_codec",
                "merge_page_codecs",
                WRITE_EVIDENCE_BOOTSTRAP_TOOL_NAME,
            } & author_names,
            "phase_scoped_direct_surface": (
                not set(WRITE_DIRECT_TOOL_NAMES) & select_names
                and not set(WRITE_DIRECT_TOOL_NAMES) & repair_names
            ),
        }
    except Exception as exc:
        return {
            "status": "not_ready",
            "module": module,
            "entrypoint": "python -m webarchiver.site_ai.mcp_server",
            "reason": "surface_probe_failed",
            "error_kind": type(exc).__name__,
            "message": str(exc)[:300],
        }
    return {
        "status": "ready" if all(checks.values()) else "not_ready",
        "module": module,
        "entrypoint": "python -m webarchiver.site_ai.mcp_server",
        "checks": checks,
        "build_tool_count": len(build_names),
        "select_tool_count": len(select_names),
        "write_tool_count": len(write_names),
        "author_tool_count": len(author_names),
    }


def _write_direct_schemas_ready(
    definitions: dict[str, dict[str, object]],
) -> bool:
    expected = {
        "read_generation_guide": ({"topic"}, set()),
        "induce_page_codec": (
            {"capture_ids", "output_path"},
            {"capture_ids", "output_path"},
        ),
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
    return isinstance(topic, dict) and set(topic.get("enum") or ()) == {
        "codec",
        "package",
        "plans",
        "finish",
        "crawler",
        "maximal_templates",
        "validation",
    }


def _build_direct_schemas_ready(
    definitions: dict[str, dict[str, object]],
) -> bool:
    expected = {
        "read_generation_guide": ({"topic"}, set()),
        "induce_page_codec": (
            {"capture_ids", "output_path"},
            {"capture_ids", "output_path"},
        ),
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
        "read_reference_file": (
            {"path", "offset", "max_chars"},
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
    artifacts = definitions["validate_draft"]["inputSchema"]["properties"][
        "artifacts"
    ]
    return isinstance(artifacts, dict) and set(artifacts.get("required") or ()) == {
        "scripts",
        "codecs",
        "router",
        "live_checks",
    }


def _author_direct_schemas_ready(
    definitions: dict[str, dict[str, object]],
) -> bool:
    return not definitions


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


def _missing_reasons(checks: dict[str, bool]) -> list[str]:
    messages = {
        "cli_provider_ready": "CLI agent provider is unavailable",
        "mcp_server_available": "site-ai MCP server module is unavailable",
        "low_privilege_db_url_configured": f"{AGENT_DATABASE_URL_ENV} is not configured",
        "draft_root_outside_repo": "site-ai draft/run root must be outside the repository",
        "git_snapshot_available": "git snapshot is unavailable",
        "draft_quota_available": "site-ai draft quota is exhausted",
    }
    return [message for key, message in messages.items() if not checks[key]]


def _is_relative_to(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return True
