from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
from pathlib import Path

from aichiver.site_ai.authoring.agents.codex.errors import CodexAgentTurnError

_CODEX_PROMPT_INPUT_CANARY = "site-ai-external-surface-isolation-canary"
_CODEX_EXTERNAL_SURFACE_SENTINEL_RE = re.compile(
    r"\Awa-siteai-external-(?:instruction|hook|memory|plugin|skill)-[0-9a-f]{24}\Z"
)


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
            "profile": ("aichiver-site-ai-prompt-input-external-surface-canary-v4"),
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
        "profile": ("aichiver-site-ai-prompt-input-external-surface-canary-v4"),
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
