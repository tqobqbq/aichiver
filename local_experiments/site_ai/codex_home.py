"""A fresh Codex identity with the operator's inference transport, without history.

Only experiment setup calls this module. Each round keeps its own writable
CODEX_HOME so resume works within the round without importing other sessions.
The user's HOME and Codex installation are never changed.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any


_CALL_SETTINGS = frozenset({
    "model", "model_provider", "model_reasoning_effort", "model_reasoning_summary",
    "model_supports_reasoning_summaries", "model_verbosity", "service_tier",
    "approval_policy", "approvals_reviewer", "sandbox_mode", "sandbox_workspace_write",
    "web_search", "tools", "shell_environment_policy", "openai_base_url",
    "chatgpt_base_url", "cli_auth_credentials_store",
})
_CALL_FEATURES = frozenset({
    "fast_mode", "unified_exec", "shell_tool", "shell_snapshot",
    "responses_websockets", "responses_websockets_v2", "multi_agent_v2",
})
_TRANSPORT_ENV = frozenset({
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    "CODEX_CA_CERTIFICATE", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS", "CURL_CA_BUNDLE",
    "OPENAI_API_KEY", "OPENAI_BASE_URL",
})
_ASSIGNMENT = re.compile(r"^\s*(?:export\s+)?([A-Za-z_]\w*)=(.*)$")


def _toml_value(value: Any) -> str:
    """Encode the primitive config tree as TOML, without another dependency."""
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(
            f"{json.dumps(key)} = {_toml_value(item)}" for key, item in value.items()
        ) + " }"
    raise ValueError("unsupported value in selected Codex configuration")


def _transport_environment(
    source: Path, provider: Mapping[str, Any], environment: Mapping[str, str],
) -> dict[str, str]:
    names = set(_TRANSPORT_ENV)
    if isinstance(provider.get("env_key"), str):
        names.add(provider["env_key"])
    headers = provider.get("env_http_headers", {})
    if isinstance(headers, dict):
        names.update(value for value in headers.values() if isinstance(value, str))
    selected = {name: environment[name] for name in names if name in environment}
    dotenv = source / ".env"
    # Local installations sometimes store static assignments inside a shell
    # wrapper. Parse those assignments only; never source or execute the file.
    for line in dotenv.read_text(encoding="utf-8").splitlines() if dotenv.is_file() else ():
        match = _ASSIGNMENT.match(line)
        if match is None or match[1] not in names:
            continue
        raw = match[2].strip().removesuffix("\\").strip()
        if any(marker in raw for marker in ("$", "`")):
            raise ValueError("Codex transport assignments must be literal values")
        parts = shlex.split(raw, comments=True)
        if len(parts) != 1:
            raise ValueError("Codex transport assignment must contain one literal value")
        selected[match[1]] = parts[0]
    return selected


def _inherited_skill_paths(source: Path, destination: Path) -> list[str]:
    paths: set[Path] = set()
    for root in (Path.home() / ".agents" / "skills", Path("/etc/codex/skills"), source / "skills"):
        visited: set[Path] = set()
        for directory, children, files in os.walk(root, followlinks=True):
            folder = Path(directory)
            resolved = folder.resolve()
            if resolved in visited:
                children.clear()
                continue
            visited.add(resolved)
            if "SKILL.md" not in files:
                continue
            # The documented path is a folder; the installed CLI compares the
            # SKILL.md path. Cover both spellings, including symlink aliases.
            for skill in (folder, resolved):
                paths.update((skill, skill / "SKILL.md"))
            if folder.is_relative_to(source / "skills"):
                target = destination / folder.relative_to(source)
                paths.update((target, target / "SKILL.md"))
    return sorted(map(str, paths))


def prepare_codex_home(
    destination: Path, *, source: Path | None = None,
    environment: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Copy inference inputs and return private process environment overrides."""
    inherited = dict(os.environ if environment is None else environment)
    source = (source or Path(inherited.get("CODEX_HOME") or Path.home() / ".codex")).expanduser().resolve()
    destination = destination.absolute()
    original = tomllib.loads((source / "config.toml").read_text(encoding="utf-8"))
    selected = original.get("model_provider", "openai")
    providers = original.get("model_providers", {})
    provider = providers.get(selected, {})
    config = {name: value for name, value in original.items() if name in _CALL_SETTINGS}
    if provider:
        config["model_providers"] = {selected: provider}
    features = original.get("features", {})
    config["features"] = {
        **{name: value for name, value in features.items() if name in _CALL_FEATURES},
        "apps": False, "plugins": False, "remote_plugin": False, "hooks": False,
    }
    # These are input-isolation settings, not model/effort or generation budgets.
    config["project_doc_max_bytes"] = 0
    config["memories"] = {"generate_memories": False, "use_memories": False}
    config["skills"] = {"config": [
        {"path": path, "enabled": False}
        for path in _inherited_skill_paths(source, destination)
    ]}
    transport = _transport_environment(source, provider, inherited)
    encoded = "".join(
        f"{json.dumps(name)} = {_toml_value(value)}\n" for name, value in config.items()
    )
    # Check before creating anything: malformed input must not leave a half-home.
    tomllib.loads(encoded)
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    (destination / "config.toml").write_text(encoded, encoding="utf-8")
    (destination / "config.toml").chmod(0o600)
    if (source / "auth.json").is_file():
        shutil.copyfile(source / "auth.json", destination / "auth.json")
        (destination / "auth.json").chmod(0o600)
    # Transport is supplied to the process directly. In particular CODEX_* CA
    # variables need this path because Codex's dotenv reader does not load them.
    return {**transport, "CODEX_HOME": str(destination)}


__all__ = ["prepare_codex_home"]
