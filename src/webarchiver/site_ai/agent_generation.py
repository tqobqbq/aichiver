"""Autonomy generation: run the supervised agent loop, compile its spec safely.

When ``WEBARCHIVER_LLM_BACKEND=cli`` the site-ai generation routes here instead of
the one-shot HTTP workflow. The agent explores read-only, requests a draft folder,
freely works in it, and emits a ``GeneratedSpecV1`` into the draft. The program
validates that spec and compiles it through the SAME safe template writer the
one-shot path uses (no raw agent Python ever lands), returning a generation_result
the existing materialize path consumes unchanged.

The agent turn and the compile/register seams are injected, so this is unit-tested
without spawning a real agent or writing real script files.
"""

from __future__ import annotations

import inspect
import json
import os
from pathlib import Path
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.ai.generated_spec import GeneratedSpecV1
from webarchiver.ai.spec_result import build_generated_spec_result
from webarchiver.db.models import ApexDomain
from webarchiver.script_runtime.loader import get_script_root
from webarchiver.site_ai.agent_claude import claude_agent_turn
from webarchiver.site_ai.agent_codex import codex_agent_turn
from webarchiver.site_ai.agent_run import AgentRun
from webarchiver.site_ai.agent_supervisor import AgentTurn, SiteAiAgentSupervisor, drive_agent_session
from webarchiver.site_ai.agent_targets import build_db_target_validator
from webarchiver.site_ai.path_safety import PathSafetyError, resolve_under
from webarchiver.site_ai.script_generation import register_generated_script

DEFAULT_SELECT_PROMPT = (
    "Explore the read-only repo and the run's input/evidence.json for this apex. "
    "Decide whether a site-specific crawler is worthwhile. Return a control envelope: "
    "request_folder (existing folder_id or a new folder) to build one, or no_write to keep default capture."
)
DEFAULT_WRITE_PROMPT = (
    "You now have write access to your draft folder only. Author a GeneratedSpecV1 and write it to "
    "generated_spec.json in the draft (you may read all tables and create temp tables to experiment). "
    "When done, return a control envelope with action=finish and generated_spec_path=generated_spec.json."
)


class AgentGenerationError(RuntimeError):
    pass


def resolve_cli_provider_name(provider: str | None = None) -> str:
    """The active CLI agent provider name (codex|claude) from env, default codex."""
    return (provider if provider is not None else os.environ.get("WEBARCHIVER_LLM_CLI_PROVIDER", "")).strip().lower() or "codex"


def resolve_agent_turn(provider: str | None = None) -> AgentTurn:
    """Pick the CLI agent transport from ``WEBARCHIVER_LLM_CLI_PROVIDER`` (codex|claude)."""
    chosen = resolve_cli_provider_name(provider)
    if chosen == "codex":
        return codex_agent_turn
    if chosen == "claude":
        return claude_agent_turn
    raise AgentGenerationError(f"unsupported WEBARCHIVER_LLM_CLI_PROVIDER for the agent loop: {chosen!r}")


def _agent_max_drafts() -> int:
    """System-wide concurrent-draft quota for the folder validator (fail-closed cap)."""
    try:
        value = int(os.environ.get("WEBARCHIVER_SITE_AI_AGENT_MAX_DRAFTS", "") or 32)
    except ValueError:
        return 32
    return value if value > 0 else 32


def _agent_max_repicks() -> int:
    """How many times a refused folder request may be re-prompted before failing the run."""
    try:
        value = int(os.environ.get("WEBARCHIVER_SITE_AI_AGENT_MAX_REPICKS", "") or 2)
    except ValueError:
        return 2
    return value if value >= 0 else 2


def run_agent_generation(
    db: Session,
    *,
    apex: ApexDomain,
    run_root: str | Path,
    run_id: str,
    evidence: dict[str, object],
    repo_root: str | Path,
    script_root: str | Path | None = None,
    agent_turn: AgentTurn | None = None,
    select_prompt: str = DEFAULT_SELECT_PROMPT,
    write_prompt: str = DEFAULT_WRITE_PROMPT,
    max_switches: int = 3,
    max_draft_bytes: int | None = 10_485_760,
    generate_script_from_plan: Callable[[dict], dict] | None = None,
    register_script: Callable[[Session, str], Any] = register_generated_script,
) -> dict[str, object]:
    # Lazy import avoids a module-load cycle (generated_workflow -> archive_service -> service).
    if generate_script_from_plan is None:
        from webarchiver.site_ai.generated_workflow import _generate_script_from_plan

        generate_script_from_plan = _generate_script_from_plan
    if agent_turn is None:
        agent_turn = resolve_agent_turn()
    provider_name = resolve_cli_provider_name()
    resolved_script_root = Path(script_root) if script_root is not None else get_script_root()
    run = AgentRun(run_root, run_id, repo_root=repo_root).ensure_dirs()
    validator = build_db_target_validator(
        db,
        apex_domain_id=apex.id,
        script_root=resolved_script_root,
        locked_keys_provider=run.active_folder_locks,
        quota=_agent_max_drafts(),
    )
    supervisor = SiteAiAgentSupervisor(
        run=run,
        repo_root=repo_root,
        apex_domain_id=apex.id,
        apex_hostname=apex.apex_hostname,
        agent_turn=agent_turn,
        validate_target=validator,
        provider=provider_name,
        max_draft_bytes=max_draft_bytes,
    )
    outcome = drive_agent_session(
        supervisor,
        evidence=evidence,
        select_prompt=select_prompt,
        write_prompt=write_prompt,
        max_switches=max_switches,
        max_repicks=_agent_max_repicks(),
    )
    if outcome.decision == "no_write":
        return _refusal(outcome.envelope.reason or "agent chose not to write a crawler", generated_spec=None)

    spec = _load_draft_spec(supervisor, outcome.envelope)
    result = build_generated_spec_result(
        spec,
        provider=provider_name,
        model="cli-default",
        profile={},
        lineage={"provider": provider_name, "transport": "cli"},
        ai_call=None,
    )
    if result["status"] == "refused":
        return {"status": "refused", "generated_spec": result["generated_spec"], "refusal": result["refusal"]}

    lease = supervisor.lease
    if lease is None:
        raise AgentGenerationError("no lease available for materialization")
    output_dir = _draft_path(lease.draft_root, "generated")
    materialized = _generate_in_draft(
        generate_script_from_plan,
        result["compiled_script_plan"],
        output_dir=output_dir,
    )
    script = register_script(db, materialized["script_path"])
    return {
        "status": "generated_spec",
        "script_id": script.id,
        "script_path": materialized["script_path"],
        "generated_spec": result["generated_spec"],
        "compiled_script_plan": result["compiled_script_plan"],
        "review_summary": result["review_summary"],
        "lease": {"folder_key": lease.folder_key, "draft_root": lease.draft_root},
    }


def _generate_in_draft(generate_script_from_plan: Callable[..., dict], plan: dict, *, output_dir: Path) -> dict:
    try:
        parameters = inspect.signature(generate_script_from_plan).parameters
    except (TypeError, ValueError):
        parameters = {}
    if "output_dir" not in parameters:
        raise AgentGenerationError("script generator must accept output_dir so generated files stay inside the draft")
    result = generate_script_from_plan(plan, output_dir=output_dir)
    if not isinstance(result, dict) or not isinstance(result.get("script_path"), str):
        raise AgentGenerationError("script generator did not return a script_path")
    _draft_path(output_dir, str(result["script_path"]))
    return result


def _load_draft_spec(supervisor: SiteAiAgentSupervisor, envelope: Any) -> GeneratedSpecV1:
    lease = supervisor.lease
    if lease is None:
        raise AgentGenerationError("no active lease after the agent finished")
    spec_file = _draft_path(lease.draft_root, envelope.generated_spec_path or "generated_spec.json")
    if not spec_file.is_file():
        raise AgentGenerationError(f"agent finished without writing {spec_file.name} to its draft")
    payload = json.loads(spec_file.read_text(encoding="utf-8"))
    return GeneratedSpecV1.model_validate(payload)


def _draft_path(root: str | Path, child: str | Path) -> Path:
    try:
        return resolve_under(root, child, label="agent draft path")
    except PathSafetyError as exc:
        raise AgentGenerationError(str(exc)) from exc


def _refusal(reason: str, *, generated_spec: dict[str, object] | None) -> dict[str, object]:
    return {
        "status": "refused",
        "generated_spec": generated_spec,
        "refusal": {"reason": reason, "recommended_action": "keep_default_capture"},
    }
