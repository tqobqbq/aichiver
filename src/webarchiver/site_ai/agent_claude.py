"""Claude Code CLI agent turn — peer of :mod:`agent_codex`.

Spawns ``claude -p --output-format json --json-schema <ctrl>`` for one supervised
turn so the agent's final message is the schema-constrained :class:`ControlEnvelope`.
Claude has no ``--cd``/``--sandbox`` flag, so the process is rooted at ``cwd`` (its
write root) and the codex sandbox vocabulary is mapped onto ``--permission-mode``
(``read-only`` -> ``plan``, ``workspace-write`` -> ``acceptEdits``). Draft confinement
is enforced backend-agnostically by the supervisor's post-turn symlink/size asserts
and realpath guards (design §13.7).

Like :mod:`agent_codex`, the subprocess runs in its own process group (cleaned up
after each hard permission boundary) and uses the low-privilege agent DB env. Argv
construction and stdout parsing are unit-tested without spawning a real CLI.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from webarchiver.ai.cli_runtime import (
    build_claude_argv,
    claude_permission_mode,
    parse_claude_result,
    run_process_tree,
    site_ai_agent_env,
)
from webarchiver.site_ai.agent_lease import parse_control_envelope_json
from webarchiver.site_ai.agent_supervisor import AgentTurnResult
from webarchiver.site_ai.tool_catalog import SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME


class ClaudeAgentTurnError(RuntimeError):
    pass


def claude_agent_turn(
    *,
    phase: str,
    sandbox: str,
    cwd: str | Path,
    resume_session: str | None,
    prompt: str,
    output_schema: dict[str, Any],
    model: str | None = None,
    add_dirs: list[str] | None = None,
    mcp_env: dict[str, str] | None = None,
    timeout: float | None = None,
) -> AgentTurnResult:
    _ = phase  # informational; permission mode + cwd already encode the phase
    effective_model = (model if model is not None else os.environ.get("WEBARCHIVER_CLAUDE_MODEL", "")).strip() or None
    effective_timeout = float(timeout or os.environ.get("WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS") or 120.0)
    permission_mode = claude_permission_mode(sandbox)
    with tempfile.TemporaryDirectory(prefix="wa-siteai-claude-") as tmp:
        schema_path = Path(tmp) / "control_schema.json"
        schema_path.write_text(json.dumps(output_schema, ensure_ascii=False), encoding="utf-8")
        mcp_config_path: str | None = None
        allowed_tools: list[str] | None = None
        if mcp_env:
            import sys

            mcp_path = Path(tmp) / "mcp.json"
            mcp_path.write_text(
                json.dumps({"mcpServers": {"webarchiver": {
                    "command": sys.executable, "args": ["-m", "webarchiver.site_ai.mcp_server"], "env": mcp_env,
                }}}),
                encoding="utf-8",
            )
            mcp_config_path = str(mcp_path)
            allowed_tools = [
                f"mcp__webarchiver__{tool}"
                for tool in (
                    SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME,
                    "list_tools",
                    "describe_tool",
                    "call_tool",
                )
            ]
        argv = build_claude_argv(
            schema_path=str(schema_path),
            permission_mode=permission_mode,
            add_dirs=add_dirs,
            model=effective_model,
            resume_session=resume_session,
            mcp_config_path=mcp_config_path,
            allowed_tools=allowed_tools,
        )
        proc = run_process_tree(argv, input=prompt, timeout=effective_timeout, env=site_ai_agent_env(), cwd=str(cwd))
        result_json, session_id = parse_claude_result(proc.stdout)
        if result_json is None and resume_session:
            fresh_argv = build_claude_argv(
                schema_path=str(schema_path),
                permission_mode=permission_mode,
                add_dirs=add_dirs,
                model=effective_model,
                resume_session=None,
                mcp_config_path=mcp_config_path,
                allowed_tools=allowed_tools,
            )
            proc = run_process_tree(fresh_argv, input=prompt, timeout=effective_timeout, env=site_ai_agent_env(), cwd=str(cwd))
            result_json, session_id = parse_claude_result(proc.stdout)
    if result_json is None:
        raise ClaudeAgentTurnError(
            f"claude agent turn produced no control envelope (rc={proc.returncode}): {proc.stderr.strip()[:500]}"
        )
    envelope = parse_control_envelope_json(result_json)
    return AgentTurnResult(envelope=envelope, session_id=session_id or resume_session)
