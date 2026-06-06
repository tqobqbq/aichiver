"""Codex-backed agent turn for the supervisor.

Spawns the on-machine agent for one supervised turn: ``codex exec`` (select phase,
read-only) or ``codex exec resume <session>`` (write phase, resuming context), with
the control envelope as ``--output-schema`` so the agent's final message is the
schema-validated :class:`ControlEnvelope`. The sandbox + writable cwd are chosen by
the supervisor per phase; this adapter only spawns and parses.

Behaviour can't be unit-tested without a real agent, so the subprocess is reached
through ``subprocess.run`` (argv construction is tested) and the live
``resume + --sandbox/--cd`` behaviour is verified against the installed CLI (see
docs g3 plan section 4.2).
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from webarchiver.ai.cli_provider import _session_id_from_events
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
    timeout: float = 120.0,
) -> AgentTurnResult:
    _ = phase  # informational; sandbox/cwd already encode the phase's permissions
    with tempfile.TemporaryDirectory(prefix="wa-siteai-turn-") as tmp:
        schema_path = Path(tmp) / "control_schema.json"
        out_path = Path(tmp) / "envelope.json"
        schema_path.write_text(json.dumps(output_schema, ensure_ascii=False), encoding="utf-8")
        argv = ["codex", "exec"]
        if resume_session:
            argv += ["resume", resume_session]
        argv += [
            "--cd", str(cwd),
            "--sandbox", sandbox,
            "--output-schema", str(schema_path),
            "--output-last-message", str(out_path),
            "--json",
        ]
        if model:
            argv += ["-m", model]
        if profile:
            argv += ["-p", profile]
        argv += ["-"]
        proc = subprocess.run(argv, input=prompt, text=True, capture_output=True, timeout=timeout)
        final = out_path.read_text(encoding="utf-8") if out_path.exists() else ""
    if not final.strip():
        raise CodexAgentTurnError(
            f"codex agent turn produced no envelope (rc={proc.returncode}): {proc.stderr.strip()[:500]}"
        )
    envelope = ControlEnvelope.model_validate_json(final)
    return AgentTurnResult(envelope=envelope, session_id=_session_id_from_events(proc.stdout) or resume_session)
