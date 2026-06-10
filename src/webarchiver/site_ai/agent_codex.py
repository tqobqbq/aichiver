"""Codex-backed agent turn for the supervisor.

Spawns the on-machine agent for one supervised turn: ``codex exec`` (select phase,
read-only) or ``codex exec resume <session>`` (write phase, resuming context), with
the control envelope as ``--output-schema`` so the agent's final message is the
schema-validated :class:`ControlEnvelope`. The sandbox + writable cwd are chosen by
the supervisor per phase; this adapter only spawns and parses.

The process is launched through ``run_process_tree`` so child processes are in a
separate process group and can be cleaned up after each hard permission boundary.
Argv construction is unit-tested; top-level ``--cd``/``--sandbox`` flags are placed
before ``resume`` so the CLI applies them to the resumed process.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from webarchiver.ai.cli_runtime import append_codex_config_flags, codex_config_overrides, codex_mcp_config_flags, run_process_tree, site_ai_agent_env, _session_id_from_events
from webarchiver.site_ai.agent_lease import ControlEnvelope
from webarchiver.site_ai.agent_supervisor import AgentTurnResult


class CodexAgentTurnError(RuntimeError):
    pass


def codex_agent_turn(
    *,
    phase: str,
    sandbox: str,
    cwd: str | Path,
    resume_session: str | None,
    prompt: str,
    output_schema: dict[str, Any],
    model: str | None = None,
    profile: str | None = None,
    config_overrides: list[str] | None = None,
    add_dirs: list[str] | None = None,
    mcp_env: dict[str, str] | None = None,
    timeout: float | None = None,
) -> AgentTurnResult:
    _ = phase  # informational; sandbox/cwd already encode the phase's permissions
    effective_model = (model if model is not None else os.environ.get("WEBARCHIVER_CODEX_MODEL", "")).strip() or None
    effective_profile = (profile if profile is not None else os.environ.get("WEBARCHIVER_CODEX_PROFILE", "")).strip() or None
    effective_timeout = float(timeout or os.environ.get("WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS") or 120.0)
    with tempfile.TemporaryDirectory(prefix="wa-siteai-turn-") as tmp:
        schema_path = Path(tmp) / "control_schema.json"
        out_path = Path(tmp) / "envelope.json"
        schema_path.write_text(json.dumps(output_schema, ensure_ascii=False), encoding="utf-8")
        argv = [
            "codex",
            "exec",
            "--cd", str(cwd),
            "--sandbox", sandbox,
            "--output-schema", str(schema_path),
            "--output-last-message", str(out_path),
            "--json",
        ]
        for directory in add_dirs or []:
            argv += ["--add-dir", directory]
        if effective_model:
            argv += ["-m", effective_model]
        if effective_profile:
            argv += ["-p", effective_profile]
        append_codex_config_flags(argv, config_overrides if config_overrides is not None else codex_config_overrides())
        if mcp_env:
            import sys

            argv += codex_mcp_config_flags(
                "webarchiver", command=sys.executable, args=["-m", "webarchiver.site_ai.mcp_server"], env=mcp_env
            )
        if resume_session:
            argv += ["resume", resume_session, "-"]
        else:
            argv += ["-"]
        proc = run_process_tree(
            argv,
            input=prompt,
            timeout=effective_timeout,
            env=site_ai_agent_env(),
        )
        final = out_path.read_text(encoding="utf-8") if out_path.exists() else ""
        if not final.strip() and resume_session:
            out_path.unlink(missing_ok=True)
            fresh_argv = [item for item in argv[:]]
            resume_index = fresh_argv.index("resume")
            fresh_argv = fresh_argv[:resume_index] + ["-"]
            proc = run_process_tree(
                fresh_argv,
                input=prompt,
                timeout=effective_timeout,
                env=site_ai_agent_env(),
            )
            final = out_path.read_text(encoding="utf-8") if out_path.exists() else ""
    if not final.strip():
        raise CodexAgentTurnError(
            f"codex agent turn produced no envelope (rc={proc.returncode}): {proc.stderr.strip()[:500]}"
        )
    envelope = ControlEnvelope.model_validate_json(final)
    return AgentTurnResult(envelope=envelope, session_id=_session_id_from_events(proc.stdout) or resume_session)
