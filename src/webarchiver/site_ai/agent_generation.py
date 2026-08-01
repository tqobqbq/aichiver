"""One-session autonomous site-package generation."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import sys
from collections import Counter
from collections.abc import Mapping
from functools import partial
from pathlib import Path
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.db.models import ApexDomain
from webarchiver.script_runtime.loader import get_script_root
from webarchiver.site_ai.agent_claude import claude_agent_turn
from webarchiver.site_ai.agent_codex import (
    cleanup_site_ai_codex_home,
    codex_agent_turn,
    prepare_site_ai_codex_runtime,
    scrub_stale_site_ai_codex_homes,
    site_ai_codex_model_policy,
)
from webarchiver.site_ai.agent_draft_validation import (
    DraftValidationError,
    validate_agent_draft,
)
from webarchiver.site_ai.agent_lease import FolderRequest
from webarchiver.site_ai.agent_prompts import (
    AUTONOMOUS_BUILD_PROMPT,
    CLAUDE_AUTONOMOUS_BUILD_PROMPT,
    PROMPT_PROFILE,
    TARGET_CONTEXT_KEYS,
    build_autonomous_prompt,
)
from webarchiver.site_ai.agent_run import AgentRun
from webarchiver.site_ai.agent_supervisor import (
    AgentTurn,
    SiteAiAgentSupervisor,
    SupervisorStateError,
    drive_autonomous_session,
)
from webarchiver.site_ai.agent_targets import build_db_target_validator
from webarchiver.site_ai.induction_state import read_induction_state
from webarchiver.site_ai.model_visibility import (
    audit_model_visible_tree,
    merge_model_visibility_audits,
    model_boundary_forbidden_values,
)
from webarchiver.site_ai.path_safety import PathSafetyError, resolve_under
from webarchiver.site_ai.script_generation import register_generated_script
from webarchiver.site_ai.tool_live_fetch import live_explore_enabled
from webarchiver.storage.factory import build_artifact_storage


AUTONOMOUS_SESSION_TIMEOUT_ENV = (
    "WEBARCHIVER_SITE_AI_AUTONOMOUS_SESSION_TIMEOUT_SECONDS"
)
_LOGGER = logging.getLogger(__name__)


class AgentGenerationError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        metrics: dict[str, object] | None = None,
    ) -> None:
        self.metrics = dict(metrics) if metrics is not None else None
        super().__init__(message)


def resolve_cli_provider_name(provider: str | None = None) -> str:
    chosen = (
        provider
        if provider is not None
        else os.environ.get("WEBARCHIVER_LLM_CLI_PROVIDER", "")
    )
    return str(chosen).strip().lower() or "codex"


def resolve_agent_turn(provider: str | None = None) -> AgentTurn:
    chosen = resolve_cli_provider_name(provider)
    if chosen == "codex":
        return codex_agent_turn
    if chosen == "claude":
        return claude_agent_turn
    raise AgentGenerationError(
        f"unsupported WEBARCHIVER_LLM_CLI_PROVIDER: {chosen!r}"
    )


def _resolve_agent_turn_for_run(provider: str) -> AgentTurn:
    turn = resolve_agent_turn(provider)
    if provider != "codex":
        return turn
    policy = site_ai_codex_model_policy()
    model = str(policy["model"])
    effort = str(policy["reasoning_effort"])
    if not policy["selection_valid"]:
        raise AgentGenerationError(f"unsupported site-ai Codex model: {model!r}")
    if not policy["reasoning_effort_selection_valid"]:
        raise AgentGenerationError(
            f"unsupported site-ai Codex reasoning effort: {effort!r}"
        )
    return partial(turn, model=model, reasoning_effort=effort)


def _agent_max_drafts() -> int:
    try:
        value = int(os.environ.get("WEBARCHIVER_SITE_AI_AGENT_MAX_DRAFTS", "") or 32)
    except ValueError:
        return 32
    return value if value > 0 else 32


def _agent_max_validation_revisions() -> int:
    try:
        value = int(
            os.environ.get(
                "WEBARCHIVER_SITE_AI_AGENT_MAX_VALIDATION_REVISIONS",
                "",
            )
            or 4
        )
    except ValueError:
        return 4
    return value if value >= 0 else 4


def _autonomous_session_timeout_seconds() -> float | None:
    raw = os.environ.get(AUTONOMOUS_SESSION_TIMEOUT_ENV, "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError as exc:
        raise AgentGenerationError(
            f"{AUTONOMOUS_SESSION_TIMEOUT_ENV} must be a finite number greater than zero"
        ) from exc
    if not math.isfinite(value) or value <= 0:
        raise AgentGenerationError(
            f"{AUTONOMOUS_SESSION_TIMEOUT_ENV} must be a finite number greater than zero"
        )
    return value


def _live_explore_context(
    db: Session,
    *,
    apex: ApexDomain,
) -> dict[str, object] | None:
    """Return code-owned entry URLs in their frozen order when available."""

    from webarchiver.db.models import FullDomain, GetUrl

    notes = apex.notes_json if isinstance(apex.notes_json, dict) else {}
    raw_frozen = notes.get("site_ai_entry_urls")
    frozen = (
        list(
            dict.fromkeys(
                item.strip()
                for item in raw_frozen
                if isinstance(item, str) and item.strip()
            )
        )[:10]
        if isinstance(raw_frozen, list)
        else []
    )
    query = (
        db.query(GetUrl)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .filter(
            FullDomain.apex_domain_id == apex.id,
            GetUrl.is_deleted.is_(False),
        )
    )
    if frozen:
        rows = query.filter(GetUrl.original_url.in_(frozen)).all()
        rows_by_url = {str(row.original_url): row for row in rows}
        urls = frozen
    else:
        rows = query.order_by(GetUrl.id.asc()).limit(10).all()
        rows_by_url = {str(row.original_url): row for row in rows}
        urls = [str(row.original_url) for row in rows]
    if not urls:
        return None
    raw_subject = notes.get("site_ai_subject_term")
    subject = raw_subject.strip()[:300] if isinstance(raw_subject, str) else ""
    return {
        "entry_urls": urls,
        "passive_capture_count": sum(
            1
            for url in urls
            if (row := rows_by_url.get(url)) is not None
            and getattr(row, "last_capture_id", None) is not None
        ),
        **({"subject_term": subject} if subject else {}),
    }


def _merge_live_explore_context(
    context: Mapping[str, object] | None,
    live_context: Mapping[str, object] | None,
) -> dict[str, object] | None:
    merged = dict(context or {})
    merged.pop("subject_term", None)
    if live_context:
        merged.update(live_context)
    return merged or None


def _autonomous_folder_request(
    *,
    apex: ApexDomain,
    context: Mapping[str, object] | None = None,
) -> FolderRequest:
    rewrite = context.get("rewrite_context") if isinstance(context, Mapping) else None
    if isinstance(rewrite, Mapping):
        package_id = rewrite.get("previous_package_id")
        if (
            isinstance(package_id, int)
            and not isinstance(package_id, bool)
            and package_id > 0
        ):
            return FolderRequest(choice="package", package_id=package_id)
    slug = re.sub(
        r"[^a-z0-9]+",
        "-",
        str(apex.apex_hostname).casefold(),
    ).strip("-")
    return FolderRequest(
        choice="new",
        new_folder_name=slug or f"apex-{int(apex.id)}",
    )


def _autonomous_prompt_and_context(
    db: Session,
    *,
    apex: ApexDomain,
    base_prompt: str,
    context: Mapping[str, object] | None,
) -> tuple[str, dict[str, object]]:
    target_context = {
        str(key): value
        for key, value in dict(context or {}).items()
        if str(key).casefold() in TARGET_CONTEXT_KEYS
    }
    live_context = _live_explore_context(db, apex=apex)
    if live_context:
        target_context.update(live_context)
    subject = str(target_context.pop("subject_term", "") or "").strip()
    prompt = build_autonomous_prompt(
        apex_hostname=str(apex.apex_hostname),
        apex_domain_id=int(apex.id),
        subject_term=subject or None,
        context=target_context,
        base_prompt=base_prompt,
    )
    return prompt, target_context


def _draft_path(root: str | Path, child: str | Path) -> Path:
    try:
        return resolve_under(root, child, label="agent draft path")
    except PathSafetyError as exc:
        raise AgentGenerationError(str(exc)) from exc


def _model_visibility_inputs(
    db: Session,
    *,
    repo_root: str | Path,
    reference_root: Path,
    run: AgentRun,
) -> dict[str, object]:
    values: dict[str, object] = {
        "WEBARCHIVER_LLM_CLI_ROOT": str(repo_root),
        "WEBARCHIVER_SITE_AI_AGENT_REFERENCE_ROOT": str(reference_root),
        "WEBARCHIVER_SITE_AI_RUN_ROOT": str(run.root),
    }
    try:
        bind = db.get_bind()
        url = getattr(bind, "url", None)
        render = getattr(url, "render_as_string", None)
        values["WEBARCHIVER_DATABASE_URL"] = (
            render(hide_password=False) if callable(render) else str(url or "")
        )
    except Exception:
        pass
    try:
        from webarchiver.db.models import ProxyEndpoint

        for index, row in enumerate(
            db.query(ProxyEndpoint.proxy_url)
            .filter(ProxyEndpoint.is_deleted.is_(False))
            .all()
        ):
            proxy_url = row[0] if isinstance(row, tuple) else getattr(row, "proxy_url", None)
            if isinstance(proxy_url, str) and proxy_url:
                values[f"WEBARCHIVER_PROXY_{index}"] = proxy_url
    except Exception:
        pass
    return values


def run_agent_generation(
    db: Session,
    *,
    apex: ApexDomain,
    run_root: str | Path,
    run_id: str,
    context: dict[str, object] | None = None,
    repo_root: str | Path,
    agent_reference_root: str | Path | None = None,
    script_root: str | Path | None = None,
    agent_turn: AgentTurn | None = None,
    build_prompt: str = AUTONOMOUS_BUILD_PROMPT,
    max_draft_bytes: int | None = 10_485_760,
    register_script: Callable[[Session, str], Any] = register_generated_script,
    storage_factory: Callable[[], Any] = build_artifact_storage,
) -> dict[str, object]:
    """Build, validate, and register one review candidate through one agent session."""

    provider = resolve_cli_provider_name()
    live_mode = live_explore_enabled()
    run = AgentRun(run_root, run_id, repo_root=repo_root).ensure_dirs()
    if agent_turn is None and provider == "codex":
        # A SIGKILL can bypass the normal finalizer. Scrub only credential
        # copies owned by provably inactive prior runs before preparing this
        # run's isolated home; markers and rollout evidence remain for audit.
        scrub_stale_site_ai_codex_homes(run.root.parent)
    if live_mode:
        context = _merge_live_explore_context(
            context,
            _live_explore_context(db, apex=apex),
        )
    reference_root = Path(
        agent_reference_root
        if agent_reference_root is not None
        else run.root / "reference"
    ).expanduser().resolve(strict=False)
    if reference_root.exists() and not reference_root.is_dir():
        raise AgentGenerationError("agent reference root is not a directory")
    from webarchiver.site_ai.agent_reference import (
        build_agent_reference_tree,
        validate_agent_reference_tree,
    )

    visibility_values = _model_visibility_inputs(
        db,
        repo_root=repo_root,
        reference_root=reference_root,
        run=run,
    )
    forbidden = model_boundary_forbidden_values(
        os.environ,
        visibility_values,
    )
    snapshot_forbidden_literals = tuple(
        literal
        for values in forbidden.values()
        for literal in values
    )
    try:
        if not reference_root.exists() or not any(reference_root.iterdir()):
            build_agent_reference_tree(
                repo_root,
                reference_root,
                forbidden_literals=snapshot_forbidden_literals,
            )
        validate_agent_reference_tree(
            reference_root,
            forbidden_literals=snapshot_forbidden_literals,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        raise AgentGenerationError(
            "agent reference root failed the current public profile validation"
        ) from exc
    validator = build_db_target_validator(
        db,
        apex_domain_id=apex.id,
        script_root=Path(script_root) if script_root is not None else get_script_root(),
        locked_keys_provider=run.active_folder_locks,
        quota=_agent_max_drafts(),
    )
    isolated_home: Path | None = None
    model_workspace: Path | None = None
    try:
        if agent_turn is None:
            agent_turn = _resolve_agent_turn_for_run(provider)
            if provider == "codex":
                runtime = prepare_site_ai_codex_runtime()
                isolated_home = runtime["codex_home"]
                model_workspace = runtime["workspace"]
                run.append_supervisor_event(
                    {
                        "event": "anonymous_codex_runtime",
                        "session_root": str(runtime["session_root"]),
                    }
                )
                agent_turn = partial(
                    agent_turn,
                    codex_home=isolated_home,
                    anonymous_cli_runtime=True,
                )
        knowledge_baseline: dict[str, str] | None = None
        if live_mode:
            from webarchiver.site_ai.review_assets import candidate_knowledge_snapshot

            knowledge_baseline = candidate_knowledge_snapshot(
                apex_domain_id=int(apex.id)
            )
        supervisor = SiteAiAgentSupervisor(
            run=run,
            repo_root=repo_root,
            reference_root=reference_root,
            apex_domain_id=apex.id,
            apex_hostname=apex.apex_hostname,
            agent_turn=agent_turn,
            validate_target=validator,
            provider=provider,
            model_workspace=model_workspace,
            max_draft_bytes=max_draft_bytes,
            candidate_knowledge_baseline=knowledge_baseline,
        )
        allowed_literals: list[object] = [apex.apex_hostname]
        raw_context = dict(context or {})
        allowed_literals.extend(
            value
            for value in raw_context.get("entry_urls", ())
            if isinstance(value, str)
        )
        if isinstance(raw_context.get("subject_term"), str):
            allowed_literals.append(raw_context["subject_term"])
        semantic_targets: dict[str, tuple[str, ...]] | None = None

        def validate_finish(lease: Any, envelope: Any) -> dict[str, object]:
            nonlocal semantic_targets
            artifacts = envelope.artifacts
            if artifacts is None:
                raise DraftValidationError(
                    ["finish control envelope is missing artifacts"],
                    {"status": "failed"},
                )
            audit = audit_model_visible_tree(
                lease.draft_root,
                forbidden_values=forbidden,
                allowed_literals=allowed_literals,
            )
            supervisor.run.append_supervisor_event(
                {"event": "model_visible_leakage_audit", "source": "draft", **audit}
            )
            if audit["passed"] is not True:
                categories = audit.get("category_counts")
                names = (
                    ",".join(sorted(str(key) for key in categories))
                    if isinstance(categories, Mapping)
                    else "unknown"
                )
                raise DraftValidationError(
                    [f"model-visible leakage blocked in draft; categories={names}"],
                    {"status": "failed", "model_visible_leakage_audit": audit},
                )
            try:
                report = validate_agent_draft(
                    draft_root=lease.draft_root,
                    artifacts=artifacts,
                    apex_hostname=apex.apex_hostname,
                    db=db,
                    apex_domain_id=apex.id,
                    storage_factory=storage_factory,
                    semantic_review_targets=semantic_targets,
                    strict_live_contract=True,
                    induction_state=read_induction_state(
                        supervisor.induction_state_path
                    ),
                )
            except DraftValidationError as exc:
                raw_targets = exc.report.get("semantic_review_targets")
                if semantic_targets is None and isinstance(raw_targets, dict):
                    parsed = {
                        str(codec): tuple(str(field) for field in fields)
                        for codec, fields in raw_targets.items()
                        if isinstance(fields, list)
                    }
                    if any(parsed.values()):
                        semantic_targets = parsed
                raise
            report["model_visible_leakage_audit"] = audit
            return report

        effective_prompt = (
            CLAUDE_AUTONOMOUS_BUILD_PROMPT
            if provider == "claude" and build_prompt is AUTONOMOUS_BUILD_PROMPT
            else build_prompt
        )
        return _run_autonomous_generation(
            db=db,
            apex=apex,
            supervisor=supervisor,
            context=context,
            build_prompt=effective_prompt,
            register_script=register_script,
            validate_finish=validate_finish,
            max_validation_revisions=_agent_max_validation_revisions(),
            session_timeout_seconds=_autonomous_session_timeout_seconds(),
        )
    except SupervisorStateError as exc:
        raise AgentGenerationError(
            str(exc),
            metrics=_agent_metrics_from_turns(
                provider=provider,
                run=run,
                turns=(),
                validation_revisions=0,
            ),
        ) from exc
    finally:
        if isolated_home is not None:
            primary_error = sys.exception()
            try:
                cleanup_site_ai_codex_home(isolated_home)
            except Exception as cleanup_error:
                if primary_error is None:
                    raise
                # Preserve the generation failure. Cleanup diagnostics are
                # deliberately value-free; the next run will retry the scrub.
                _LOGGER.error(
                    "isolated Codex home cleanup failed while preserving "
                    "the primary generation error; error_kind=%s",
                    type(cleanup_error).__name__,
                )


def _run_autonomous_generation(
    *,
    db: Session,
    apex: ApexDomain,
    supervisor: SiteAiAgentSupervisor,
    context: dict[str, object] | None,
    build_prompt: str,
    register_script: Callable[[Session, str], Any],
    validate_finish: Callable[[Any, Any], dict[str, object]],
    max_validation_revisions: int,
    session_timeout_seconds: float | None = None,
) -> dict[str, object]:
    prompt, target_context = _autonomous_prompt_and_context(
        db,
        apex=apex,
        base_prompt=build_prompt,
        context=context,
    )
    target = _autonomous_folder_request(apex=apex, context=context)
    supervisor.run.append_supervisor_event(
        {
            "event": "autonomous_build_start",
            "profile": PROMPT_PROFILE,
            "target_choice": target.choice,
            "context_keys": sorted(target_context),
        }
    )
    try:
        outcome = drive_autonomous_session(
            supervisor,
            prompt=prompt,
            target=target,
            context=target_context,
            validate_finish=validate_finish,
            max_validation_revisions=max_validation_revisions,
            session_timeout_seconds=session_timeout_seconds,
        )
    except Exception as exc:
        lease = supervisor.lease
        if lease is not None and lease.state is not None and lease.state.value == "active":
            try:
                supervisor.fail_validation(str(exc))
            except Exception:
                pass
        raise AgentGenerationError(
            str(exc),
            metrics=_agent_metrics(
                supervisor.provider,
                supervisor,
                supervisor.validation_revision_count,
            ),
        ) from exc
    return _complete_agent_generation_result(
        db=db,
        supervisor=supervisor,
        outcome=outcome,
        provider_name=supervisor.provider,
        register_script=register_script,
    )


def _complete_agent_generation_result(
    *,
    db: Session,
    supervisor: SiteAiAgentSupervisor,
    outcome: Any,
    provider_name: str,
    register_script: Callable[[Session, str], Any],
) -> dict[str, object]:
    lease = outcome.lease
    if outcome.envelope.action == "refuse":
        recommended_action = (
            "keep_default_capture"
            if lease.target_script_id is None
            else "human_review_required"
        )
        return {
            "status": "refused",
            "refusal": {
                "reason": outcome.envelope.reason,
                "recommended_action": recommended_action,
            },
            "lease": {
                "folder_key": lease.folder_key,
                "target_script_id": lease.target_script_id,
                "draft_root": lease.draft_root,
                "state": lease.state.value,
                "draft_discarded": not Path(lease.draft_root).exists(),
            },
            "agent": _agent_metrics(
                provider_name,
                supervisor,
                outcome.validation_revisions,
            ),
        }
    artifacts = outcome.envelope.artifacts
    if artifacts is None:  # pragma: no cover - ControlEnvelope invariant
        raise AgentGenerationError("agent finish result is missing artifacts")
    draft = Path(lease.draft_root)
    scripts = [_draft_path(draft, name) for name in artifacts.scripts]
    codecs = [_draft_path(draft, name) for name in artifacts.codecs]
    router_path = _draft_path(draft, artifacts.router)
    plans_path = _draft_path(draft, "plans.py") if artifacts.plans else None
    required = [*scripts, *codecs, router_path, *([plans_path] if plans_path else [])]
    for path in required:
        if not path.is_file():
            raise AgentGenerationError(
                f"agent finished without writing {path.name} to its draft"
            )
    primary = register_script(db, str(scripts[0]))
    target_script_id = (
        primary.id if lease.target_script_id is None else lease.target_script_id
    )
    if isinstance(target_script_id, bool) or int(target_script_id) < 0:
        raise AgentGenerationError("target_script_id must be non-negative")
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
            "active_crawl": artifacts.active_crawl.model_dump(
                mode="json",
                exclude_none=True,
            ),
            "live_checks": [
                check.model_dump(mode="json") for check in artifacts.live_checks
            ],
            **(
                {"plans_module": str(plans_path), "plans": dict(artifacts.plans)}
                if plans_path is not None
                else {}
            ),
        },
        "lease": {
            "folder_key": lease.folder_key,
            "target_script_id": int(target_script_id),
            "draft_root": lease.draft_root,
        },
        "validation": outcome.validation_report,
        "agent": _agent_metrics(
            provider_name,
            supervisor,
            outcome.validation_revisions,
        ),
    }


def _agent_metrics(
    provider: str,
    supervisor: SiteAiAgentSupervisor,
    validation_revisions: int,
) -> dict[str, object]:
    return _agent_metrics_from_turns(
        provider=provider,
        run=supervisor.run,
        turns=supervisor.turn_metrics,
        validation_revisions=validation_revisions,
        autonomous_session_budget=supervisor.autonomous_session_budget,
    )


def _agent_metrics_from_turns(
    *,
    provider: str,
    run: AgentRun,
    turns: tuple[dict[str, object], ...],
    validation_revisions: int,
    autonomous_session_budget: Mapping[str, object] | None = None,
) -> dict[str, object]:
    normalized = [dict(turn) for turn in turns]
    usage: Counter[str] = Counter()
    tools: Counter[str] = Counter()
    tool_errors: Counter[str] = Counter()
    events: Counter[str] = Counter()
    visibility: list[dict[str, object]] = []
    stream_budgets: list[dict[str, object]] = []
    for turn in normalized:
        for source, counter in (
            (turn.get("usage"), usage),
            (turn.get("tool_name_counts"), tools),
            (turn.get("tool_error_name_counts"), tool_errors),
            (turn.get("event_type_counts"), events),
        ):
            if isinstance(source, Mapping):
                for key, value in source.items():
                    if isinstance(value, int) and not isinstance(value, bool):
                        counter[str(key)] += value
        if isinstance(turn.get("model_visible_leakage_audit"), dict):
            visibility.append(turn["model_visible_leakage_audit"])
        if isinstance(turn.get("stream_budget"), dict):
            stream_budgets.append(turn["stream_budget"])
    budget_exhausted = any(
        item.get("exhausted") is True for item in stream_budgets
    ) or any(turn.get("budget_exhausted") is True for turn in normalized)
    build_turns = sum(turn.get("phase") == "build" for turn in normalized)
    return {
        "profile": "webarchiver-site-ai-agent-metrics-v2",
        "prompt_profile": PROMPT_PROFILE,
        "run_id": run.run_id,
        "run_root": str(run.root),
        "provider": provider,
        "budget_exhausted": budget_exhausted,
        "inconclusive": budget_exhausted,
        "evaluation_classification": (
            "inconclusive" if budget_exhausted else "not_applicable"
        ),
        "model_invoked": any(_turn_shows_model_invocation(turn) for turn in normalized),
        "turn_count": len(normalized),
        "build_turn_count": build_turns,
        "autonomous_build": bool(build_turns),
        "validation_revisions": validation_revisions,
        "autonomous_session_budget": dict(autonomous_session_budget or {}),
        "prompt_chars": sum(int(turn.get("prompt_chars") or 0) for turn in normalized),
        "elapsed_seconds": sum(
            float(turn.get("elapsed_seconds") or 0.0) for turn in normalized
        ),
        "event_count": sum(int(turn.get("event_count") or 0) for turn in normalized),
        "event_type_counts": dict(sorted(events.items())),
        "tool_call_count": sum(
            int(turn.get("tool_call_count") or 0) for turn in normalized
        ),
        "tool_name_counts": dict(sorted(tools.items())),
        "tool_error_name_counts": dict(sorted(tool_errors.items())),
        "model_visible_leakage_audit": merge_model_visibility_audits(*visibility),
        "usage": {
            **{key: int(usage[key]) for key in sorted(usage) if key != "total_tokens"},
            "total_tokens": int(usage["input_tokens"] + usage["output_tokens"]),
        },
        "turns": normalized,
    }


def _turn_shows_model_invocation(turn: Mapping[str, object]) -> bool:
    if turn.get("model_invoked") is True or int(turn.get("final_message_bytes") or 0) > 0:
        return True
    usage = turn.get("usage")
    if isinstance(usage, Mapping) and (
        int(usage.get("input_tokens") or 0) > 0
        or int(usage.get("output_tokens") or 0) > 0
    ):
        return True
    event_types = turn.get("event_type_counts")
    return isinstance(event_types, Mapping) and (
        int(event_types.get("turn.started") or 0) > 0
        or int(event_types.get("turn.completed") or 0) > 0
    )


__all__ = [
    "AUTONOMOUS_SESSION_TIMEOUT_ENV",
    "AgentGenerationError",
    "resolve_agent_turn",
    "resolve_cli_provider_name",
    "run_agent_generation",
]
