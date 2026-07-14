"""Autonomy generation: run the supervised agent loop; the agent authors the crawler directly.

When ``WEBARCHIVER_LLM_BACKEND`` selects the CLI agent (the default and only backend), generation
routes here. The agent explores read-only, requests a draft folder, then writes the crawler as
numbered Python file(s) + same-number ``N.codec.html`` files + ``router.py``. The program registers the
authored primary script and returns a generation_result the materialize path consumes: no typed
spec, no template compilation, no raw-Python-to-template indirection.

The agent turn and the register seam are injected, so this is unit-tested without spawning a real
agent or writing real production files.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.db.models import ApexDomain
from webarchiver.script_runtime.loader import get_script_root
from webarchiver.site_ai.agent_claude import claude_agent_turn
from webarchiver.site_ai.agent_codex import codex_agent_turn
from webarchiver.site_ai.agent_run import AgentRun
from webarchiver.site_ai.agent_supervisor import AgentTurn, SiteAiAgentSupervisor, drive_agent_session
from webarchiver.site_ai.agent_targets import build_db_target_validator
from webarchiver.site_ai.path_safety import PathSafetyError, resolve_under
from webarchiver.site_ai.script_generation import register_generated_script
from webarchiver.site_ai.template_tree.derive import vocabulary as derive_vocabulary

DEFAULT_SELECT_PROMPT = (
    "Decide whether a site-specific crawler is worthwhile for this apex. Use the webarchiver MCP "
    "tools for evidence discovery. Common flow: call list_tools, inspect query_table and "
    "fetch_artifact_content, query apex_domains for this apex_id/hostname, query full_domains by "
    "apex_domain_id, query urls by full_domain_id, analyze URL patterns, query get_captures and "
    "post_captures by url_id, then query artifacts and load promising HTML/text artifacts by "
    "artifact_id. You may compare stored artifacts with pages you fetch yourself, but do not rely "
    "on a fresh network fetch as the only evidence. Return a control envelope: request_folder "
    "(an existing package script_id or a new package) to build one, or no_write to keep default capture."
)


def _derive_vocab_clause() -> str:
    """Prompt listing generated from the closed derive vocabulary — extensions to
    derive.py propagate here without prompt edits (§5.5-③)."""
    listed = ", ".join(
        name + "/" + (str(lo) if hi == lo else f"{lo}-{'*' if hi is None else hi}")
        for name, (lo, hi) in sorted(derive_vocabulary().items())
    )
    return (
        f"Derive vocabulary (fn/arity): {listed}. Induction outputs pure structure and proposes "
        "nothing: every value judgment — volatile or opaque markings, derives, record_asserts, "
        "oneof form splits — is yours. profile_codec_holes reports per-hole value evidence "
        "from samples that match your codec (distinct counts, entropy, charset mix, URL shape) "
        "and scan_codec_relations reports matching-sample-verified equal pairs and derive "
        "candidates; whether to call them and whether to annotate is your decision."
    )


DEFAULT_WRITE_PROMPT = (
    "You now have write access to your draft folder only. Author the crawler directly as numbered "
    "Python file(s) that subclass scripts.system.script_base.ScriptBase. For a brand-new package, "
    "start with 0.py. For an existing target, never alter or reuse an existing numbered crawler or codec; "
    "append a previously unused N.py plus N.codec.html as directed by the lease handoff. Each crawler must "
    "bind receive_url, capture_url, render_url, and render_capture as module-level entrypoints; render_capture must "
    "delegate the inherited kind-aware ScriptBase.render_capture(capture_kind, capture_id). Write router.py "
    "defining route_url(url) -> the package-relative "
    "chosen <n>.py path ('' for an unknown route). Write same-number N.codec.html beside every "
    "N.py: the annotated HTML artifact plus a meta block carrying record_schema, record_identity, semantic_policy, "
    "record_asserts for codec cross-field relations, runtime_asserts for record/render gates, failure_policy, "
    "derives, volatiles, defaults, and schema_migration. Do not add page_required_selectors; codec literal "
    "anchors are the page-structure contract. " + _derive_vocab_clause() + " On rewrites, include "
    "artifacts.supersedes mapping each new/replacement N.py filename (or stem) to the previous crawler "
    "script_id it replaces; leave it empty only for brand-new crawlers. "
    "Optionally author plans.py with active-crawl entry functions (e.g. full(ctx) one-shot seed, "
    "incremental(ctx) periodic) when you found an efficient active entry — a search/listing/archive page "
    "worth polling. Each function takes a ScriptContext, uses platform primitives only "
    "(webarchiver.script_api: capture_routed_url, submit_url, table_ensure/insert/select/update/delete; "
    "never import requests/httpx/socket), persists its own cursor in a package custom table as it goes, "
    "and lets BudgetExhausted fly out (the platform commits and continues the slice next tick). Any "
    "efficiency shortcut must be backed by a logical assert the plan re-verifies every run in plain "
    "Python — e.g. only reading page 1 of results requires asserting the listing is time-descending; on "
    "violation raise so the plan records a failure instead of silently under-crawling. Declare plans in "
    "artifacts.plans mapping 'plans.py:function' to interval_seconds (null = run once). Keep using "
    "query_table and fetch_artifact_content for read-only evidence while authoring. For cross-route work call the stable "
    "webarchiver.script_api functions; never import another numbered crawler directly. When done, return a control envelope "
    "with action=finish and artifacts={scripts:[...], codecs:[...], router:'router.py', supersedes:{...}, plans:{...}}."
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
    context: dict[str, object] | None = None,
    repo_root: str | Path,
    script_root: str | Path | None = None,
    agent_turn: AgentTurn | None = None,
    select_prompt: str = DEFAULT_SELECT_PROMPT,
    write_prompt: str = DEFAULT_WRITE_PROMPT,
    max_switches: int = 3,
    max_draft_bytes: int | None = 10_485_760,
    register_script: Callable[[Session, str], Any] = register_generated_script,
) -> dict[str, object]:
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
        select_prompt=select_prompt,
        write_prompt=write_prompt,
        context=context,
        max_switches=max_switches,
        max_repicks=_agent_max_repicks(),
    )
    if outcome.decision == "no_write":
        return _refusal(outcome.envelope.reason or "agent chose not to write a crawler")

    lease = supervisor.lease
    if lease is None:
        raise AgentGenerationError("no lease available after the agent finished")
    artifacts = outcome.envelope.artifacts
    if artifacts is None:
        raise AgentGenerationError("agent finished without authored artifacts")
    draft = Path(lease.draft_root)
    scripts = [_draft_path(draft, name) for name in artifacts.scripts]
    codecs = [_draft_path(draft, name) for name in artifacts.codecs]
    router_path = _draft_path(draft, artifacts.router)
    plans_path = _draft_path(draft, "plans.py") if artifacts.plans else None
    for path in (*scripts, *codecs, router_path, *([plans_path] if plans_path else [])):
        if not path.is_file():
            raise AgentGenerationError(f"agent finished without writing {path.name} to its draft")
    for script_path in scripts:
        _validate_site_script_contract(script_path)

    primary = register_script(db, str(scripts[0]))
    target_script_id = primary.id if lease.target_script_id is None else lease.target_script_id
    if isinstance(target_script_id, bool) or int(target_script_id) < 0:
        raise AgentGenerationError("target_script_id must be a non-negative integer")
    return {
        "status": "agent_authored",
        "script_id": primary.id,
        "target_script_id": int(target_script_id),
        "script_path": str(scripts[0]),
        "authored": {
            "scripts": [str(path) for path in scripts],
            "codecs": [str(path) for path in codecs],
            "router": str(router_path),
            "supersedes": dict(artifacts.supersedes),
            **({"plans_module": str(plans_path), "plans": dict(artifacts.plans)} if plans_path else {}),
        },
        "lease": {
            "folder_key": lease.folder_key,
            "target_script_id": int(target_script_id),
            "draft_root": lease.draft_root,
        },
    }


def _validate_site_script_contract(script_path: Path) -> None:
    try:
        tree = ast.parse(script_path.read_text(encoding="utf-8"), filename=str(script_path))
    except (OSError, SyntaxError, UnicodeError) as exc:
        raise AgentGenerationError(f"invalid authored site script {script_path.name}: {exc}") from exc

    subclasses_script_base = any(
        isinstance(node, ast.ClassDef)
        and any(
            (isinstance(base, ast.Name) and base.id == "ScriptBase")
            or (isinstance(base, ast.Attribute) and base.attr == "ScriptBase")
            for base in node.bases
        )
        for node in tree.body
    )
    if not subclasses_script_base:
        raise AgentGenerationError(
            f"authored script {script_path.name} must subclass ScriptBase"
        )

    exported: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            exported.add(node.name)
        elif isinstance(node, ast.Assign):
            exported.update(
                target.id for target in node.targets if isinstance(target, ast.Name)
            )
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            exported.add(node.target.id)
    missing = sorted({"receive_url", "capture_url", "render_url", "render_capture"} - exported)
    if missing:
        raise AgentGenerationError(
            f"authored script {script_path.name} is missing module-level entrypoint(s): "
            + ", ".join(missing)
        )


def _draft_path(root: str | Path, child: str | Path) -> Path:
    try:
        return resolve_under(root, child, label="agent draft path")
    except PathSafetyError as exc:
        raise AgentGenerationError(str(exc)) from exc


def _refusal(reason: str) -> dict[str, object]:
    return {
        "status": "refused",
        "generated_spec": None,
        "refusal": {"reason": reason, "recommended_action": "keep_default_capture"},
    }
