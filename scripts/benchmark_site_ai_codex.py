from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import parse_qsl, urlsplit, urlunsplit
from uuid import uuid4

from webarchiver.runtime_safety import disable_sqlalchemy_cext_runtime


# The benchmark seeds and evaluates through the production site-AI service in
# this process, so select the stable Python SQLAlchemy runtime before importing it.
disable_sqlalchemy_cext_runtime(os.environ)

from webarchiver.site_ai.agent_codex import (
    SITE_AI_CODEX_ALLOWED_MODELS,
    SITE_AI_CODEX_ALLOWED_REASONING_EFFORTS,
    SITE_AI_CODEX_DEFAULT_REASONING_EFFORT,
    SITE_AI_CODEX_DEFAULT_MODEL,
    SITE_AI_CODEX_FALLBACK_MODE,
    SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT,
    SITE_AI_CODEX_MODEL_ENV,
    SITE_AI_CODEX_REASONING_EFFORT_ENV,
    SITE_AI_CODEX_SHELL_SNAPSHOT,
    SITE_AI_CODEX_TIMEOUT_SECONDS,
    SITE_AI_CODEX_UNIFIED_EXEC,
    site_ai_codex_model_policy,
    site_ai_codex_stream_budget_status,
)
from webarchiver.site_ai.agent_prompts import (
    AUTONOMOUS_BUILD_PROMPT,
    PROMPT_PROFILE,
)
from webarchiver.site_ai.agent_generation import AUTONOMOUS_SESSION_TIMEOUT_ENV
from webarchiver.site_ai.agent_supervisor import MCP_PASSTHROUGH_ENV_NAMES
from webarchiver.site_ai.generation_guide import (
    GENERATION_GUIDE_VERSION,
    read_generation_guide,
)
from webarchiver.site_ai.agent_lease import control_envelope_schema
from webarchiver.site_ai.mcp_stdio_probe import probe_mcp_stdio
from webarchiver.script_runtime.custom_tables import (
    SQLITE_EVALUATION_ENV_FLAG,
    sqlite_evaluation_custom_tables_enabled,
)
from webarchiver.capture.politeness import SQLITE_RATE_LIMIT_EVALUATION_ENV
from webarchiver.time import unix_seconds


PROFILE = "webarchiver-site-ai-codex-eval-v1"
DEFAULT_REPORT_ROOT = Path(".artifacts/site-ai-codex-eval")
DEFAULT_NOTES_FILE = Path(".artifacts/site-ai-notes/approved")
DEFAULT_SWDE_SITE = "camera/beachaudio"
DEFAULT_SWDE_VISIBLE_IDS = ("0070", "0216", "0010", "0187", "0055")
DEFAULT_SWDE_HOLDOUT_IDS = ("0200", "0238")
SUBJECT_TERMS_BY_APEX = {
    "pixiv.net": "マリア様がみてる",
}
# The probe is a validation watchdog, not a limit on the live exploration tool.
# A tiny prompt should produce a tool call well before the normal session timeout.
MODEL_MCP_PROBE_TIMEOUT_SECONDS = 180.0
DEFAULT_LIVE_PASSIVE_MAX_ROUNDS = 2
DEFAULT_LIVE_PASSIVE_MAX_WAIT_SECONDS = 30.0
DEFAULT_LIVE_PROXY_COOLDOWN_SECONDS = 5.0
DEFAULT_LIVE_PLAN_MAX_FETCHES = 20
DEFAULT_LIVE_PLAN_MAX_SECONDS = 120.0
DEFAULT_LIVE_AUTONOMOUS_SESSION_TIMEOUT_SECONDS = 1800.0
_SAFE_LABEL_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_VALIDATION_FAILURE_RE = re.compile(r"validation-failure-(\d+)\.json\Z")
_PRIMARY_METADATA_FIELD_LEAVES = frozenset(
    {"title", "headline", "summary", "excerpt", "label"}
)
_PRIMARY_METADATA_FIELD_PREFIXES = frozenset(
    {"meta", "metadata", "og", "opengraph", "open_graph", "twitter", "head"}
)
_DURABLE_PLAN_PROGRESS_KINDS = frozenset(
    {"table_insert", "table_update", "table_delete"}
)
LIVE_EXECUTION_RATE_LIMIT_MAX_ATTEMPTS = 3
LIVE_EXECUTION_RATE_LIMIT_MAX_WAIT_SECONDS = 120.0
_ENV_KEYS = (
    "WEBARCHIVER_DATABASE_URL",
    "WEBARCHIVER_SITE_AI_AGENT_DATABASE_URL",
    "WEBARCHIVER_LOCAL_ARTIFACT_ROOT",
    "WEBARCHIVER_SCRIPTS_ROOT",
    "WEBARCHIVER_GENERATED_SCRIPTS_DIR",
    "WEBARCHIVER_SITE_AI_RUN_ROOT",
    "WEBARCHIVER_SITE_AI_AGENT_REFERENCE_ROOT",
    "WEBARCHIVER_LLM_CLI_ROOT",
    "WEBARCHIVER_LLM_CLI_PROVIDER",
    "WEBARCHIVER_PROXY_POOL_ENABLED",
    "WEBARCHIVER_PROXY_COOLDOWN_SECONDS",
    "WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS",
    AUTONOMOUS_SESSION_TIMEOUT_ENV,
    SITE_AI_CODEX_MODEL_ENV,
    SITE_AI_CODEX_REASONING_EFFORT_ENV,
    "WEBARCHIVER_TRIAL_DATABASE_URL",
    SQLITE_EVALUATION_ENV_FLAG,
    SQLITE_RATE_LIMIT_EVALUATION_ENV,
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "http_proxy",
    "https_proxy",
    "PYTHONPATH",
)


def prompt_disclosure_fingerprint() -> dict[str, object]:
    index = read_generation_guide("")
    topics = index.get("topics")
    if not isinstance(topics, list) or not all(isinstance(topic, str) for topic in topics):
        raise ValueError("generation guide does not expose a deterministic topic index")
    guide_content: dict[str, str] = {}
    for topic in topics:
        result = read_generation_guide(topic)
        if result.get("status") != "ok" or not isinstance(result.get("content"), str):
            raise ValueError(f"generation guide topic is unreadable: {topic}")
        guide_content[topic] = str(result["content"])
    encoded_guide = json.dumps(
        guide_content,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    build_schema = json.dumps(
        control_envelope_schema(),
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return {
        "profile": PROMPT_PROFILE,
        "workflow": "autonomous_build",
        "build_bytes": len(AUTONOMOUS_BUILD_PROMPT.encode("utf-8")),
        "build_sha256": hashlib.sha256(
            AUTONOMOUS_BUILD_PROMPT.encode("utf-8")
        ).hexdigest(),
        "build_control_schema_sha256": hashlib.sha256(build_schema).hexdigest(),
        "generation_guide_content_bytes": len(encoded_guide),
        "generation_guide_version": GENERATION_GUIDE_VERSION,
        "generation_guide_content_sha256": hashlib.sha256(encoded_guide).hexdigest(),
    }


@dataclass(frozen=True, slots=True)
class EvaluationPage:
    page_id: str
    url: str
    html: str
    gold_fields: dict[str, tuple[str, ...]] | None = None


@dataclass(frozen=True, slots=True)
class EvaluationPaths:
    repo_root: Path
    evaluation_id: str
    workspace_root: Path
    database_path: Path
    artifact_root: Path
    scripts_root: Path
    generated_scripts_root: Path
    package_root: Path
    agent_run_root: Path
    agent_reference_root: Path
    report_path: Path

    @property
    def database_url(self) -> str:
        return f"sqlite+pysqlite:///{self.database_path}"

    def to_json(self) -> dict[str, str]:
        return {
            "repo_root": str(self.repo_root),
            "workspace_root": str(self.workspace_root),
            "database_path": str(self.database_path),
            "artifact_root": str(self.artifact_root),
            "scripts_root": str(self.scripts_root),
            "generated_scripts_root": str(self.generated_scripts_root),
            "package_root": str(self.package_root),
            "agent_run_root": str(self.agent_run_root),
            "agent_reference_root": str(self.agent_reference_root),
            "report_path": str(self.report_path),
        }


class GenerationRecorder:
    """Observe the production agent call without replacing any generation logic."""

    def __init__(self) -> None:
        self.called = False
        self.model_invoked = False
        self.elapsed_seconds = 0.0
        self.result: dict[str, object] | None = None
        self.error: dict[str, object] | None = None
        self.run_dir: Path | None = None

    def __call__(self, *args: Any, **kwargs: Any) -> dict[str, object]:
        from webarchiver.site_ai.agent_generation import run_agent_generation

        self.called = True
        self.run_dir = Path(str(kwargs["run_root"])) / str(kwargs["run_id"])
        started = time.perf_counter()
        try:
            result = run_agent_generation(*args, **kwargs)
        except Exception as exc:
            metrics = getattr(exc, "metrics", None)
            if not isinstance(metrics, Mapping) and isinstance(exc, subprocess.TimeoutExpired):
                from webarchiver.ai.cli_runtime import parse_codex_jsonl_telemetry

                captured = exc.output.decode("utf-8", "replace") if isinstance(exc.output, bytes) else str(exc.output or "")
                metrics = parse_codex_jsonl_telemetry(captured)
            self.model_invoked = telemetry_shows_model_invocation(metrics)
            budget_exhausted = bool(
                getattr(exc, "budget_exhausted", False)
                or metrics_show_budget_exhaustion(metrics)
            )
            self.error = {
                "error_kind": type(exc).__name__,
                "message": str(exc)[:2000],
                "budget_exhausted": budget_exhausted,
                "evaluation_classification": (
                    "inconclusive" if budget_exhausted else "failed"
                ),
                **({"transport_metrics": json_safe(metrics)} if isinstance(metrics, Mapping) else {}),
            }
            raise
        finally:
            self.elapsed_seconds = time.perf_counter() - started
        self.result = result
        self.model_invoked = generation_result_shows_model_invocation(result)
        return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Evaluate the real site-AI production generation path with local Codex CLI. "
            "The default mode is preflight only; --run is required to invoke Codex."
        ),
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--run", action="store_true", help="seed an isolated database and invoke real Codex generation")
    mode.add_argument("--preflight", action="store_true", help="validate configuration without invoking Codex (default)")
    parser.add_argument("--fixture", choices=("synthetic", "swde", "live"), default="synthetic")
    parser.add_argument("--swde-root", help="local SWDE root; required when --fixture=swde")
    parser.add_argument("--swde-site", default=DEFAULT_SWDE_SITE, help="one SWDE site selector")
    parser.add_argument("--visible-page-id", action="append", default=[], help="visible SWDE page id; repeatable")
    parser.add_argument("--holdout-page-id", action="append", default=[], help="holdout SWDE page id; repeatable")
    parser.add_argument(
        "--entry-url",
        action="append",
        default=[],
        help="live fixture entry URL; repeatable, all must share one apex (required when --fixture=live)",
    )
    parser.add_argument(
        "--passive-max-rounds",
        type=int,
        default=DEFAULT_LIVE_PASSIVE_MAX_ROUNDS,
        help=(
            "live fixture: retry rounds for seeded passive entry captures "
            f"(default {DEFAULT_LIVE_PASSIVE_MAX_ROUNDS})"
        ),
    )
    parser.add_argument(
        "--passive-max-wait-seconds",
        type=float,
        default=DEFAULT_LIVE_PASSIVE_MAX_WAIT_SECONDS,
        help=(
            "live fixture: total bounded wait for explicit passive-crawl "
            "deferrals "
            f"(default {DEFAULT_LIVE_PASSIVE_MAX_WAIT_SECONDS:g}s)"
        ),
    )
    parser.add_argument(
        "--proxy-cooldown-seconds",
        type=float,
        default=DEFAULT_LIVE_PROXY_COOLDOWN_SECONDS,
        help=(
            "live fixture: host-side cooldown for a failed proxy-pool endpoint "
            f"(default {DEFAULT_LIVE_PROXY_COOLDOWN_SECONDS:g}s)"
        ),
    )
    parser.add_argument(
        "--autonomous-session-timeout-seconds",
        type=float,
        default=DEFAULT_LIVE_AUTONOMOUS_SESSION_TIMEOUT_SECONDS,
        help=(
            "live fixture: shared wall deadline across the initial autonomous turn, "
            "same-session continuations, and validation revisions "
            f"(default {DEFAULT_LIVE_AUTONOMOUS_SESSION_TIMEOUT_SECONDS:g}s)"
        ),
    )
    parser.add_argument(
        "--notes-file",
        help=(
            "live fixture: approved cross-site knowledge file/directory seeded into the "
            "evaluation; current-apex candidate topics are archived separately after the "
            f"run (default {DEFAULT_NOTES_FILE})"
        ),
    )
    parser.add_argument("--apex-hostname", help="expected apex hostname; normally derived from fixture URLs")
    parser.add_argument("--evaluation-id", help="filesystem-safe evaluation id")
    parser.add_argument("--workspace-root", help="fresh isolated runtime root outside the repository")
    parser.add_argument("--output", help="atomic JSON report path")
    parser.add_argument("--iteration", default="iteration-1", help="prompt/workflow iteration label")
    parser.add_argument("--hypothesis", default="", help="short hypothesis tested by this iteration")
    parser.add_argument("--prompt-change", action="append", default=[], help="prompt/workflow change note; repeatable")
    parser.add_argument("--baseline-report", help="prior report used for deterministic metric deltas")
    parser.add_argument("--proxy", help="optional HTTP(S) proxy, e.g. http://127.0.0.1:10808")
    parser.add_argument("--timeout-seconds", type=float, help="optional Codex turn timeout override")
    parser.add_argument(
        "--model",
        choices=SITE_AI_CODEX_ALLOWED_MODELS,
        help=(
            f"explicit Site-AI Codex model; defaults to ${SITE_AI_CODEX_MODEL_ENV}, "
            f"then {SITE_AI_CODEX_DEFAULT_MODEL}"
        ),
    )
    parser.add_argument(
        "--effort",
        choices=SITE_AI_CODEX_ALLOWED_REASONING_EFFORTS,
        help=(
            "explicit Site-AI Codex reasoning effort; defaults to "
            f"${SITE_AI_CODEX_REASONING_EFFORT_ENV}, then "
            f"{SITE_AI_CODEX_DEFAULT_REASONING_EFFORT}"
        ),
    )
    parser.add_argument(
        "--provider",
        choices=("codex", "claude"),
        default="codex",
        help="CLI agent transport (codex exec or claude -p); default codex",
    )
    parser.add_argument(
        "--claude-model",
        help="claude provider: explicit --model value passed to the claude CLI",
    )
    parser.add_argument(
        "--claude-effort",
        choices=("low", "medium", "high", "xhigh", "max", "ultra"),
        help="claude provider: --effort level passed to the claude CLI",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    prompt_fingerprint = prompt_disclosure_fingerprint()
    evaluation_id = _evaluation_id(args.evaluation_id)
    repo_root = Path(__file__).resolve().parents[1]
    paths = build_evaluation_paths(
        repo_root=repo_root,
        evaluation_id=evaluation_id,
        workspace_root=args.workspace_root,
        output=args.output,
    )
    started_at = datetime.now(UTC)
    try:
        report = run_benchmark(args, paths=paths, started_at=started_at)
    except Exception as exc:
        model_policy = site_ai_codex_model_policy(
            args.model,
            getattr(args, "effort", None),
        )
        report = {
            "profile": PROFILE,
            "status": "failed",
            "mode": "run" if args.run else "preflight",
            "requested_real_llm": bool(args.run),
            "uses_real_llm": None,
            "model_invocation_status": "unknown_after_harness_exception",
            "started_at": started_at.isoformat(),
            "finished_at": datetime.now(UTC).isoformat(),
            "configuration": {
                "evaluation_id": evaluation_id,
                "paths": paths.to_json(),
                "model_argument": args.model,
                "effort_argument": getattr(args, "effort", None),
                "model": {"provider": "codex-cli", **model_policy},
                "stream_budget": site_ai_codex_stream_budget_status(),
                "prompt": prompt_fingerprint,
            },
            "error": {"error_kind": type(exc).__name__, "message": str(exc)[:2000]},
        }
    write_json_atomic(paths.report_path, report)
    envelope = {
        "profile": PROFILE,
        "status": report["status"],
        "mode": report["mode"],
        "uses_real_llm": report["uses_real_llm"],
        "output": str(paths.report_path),
    }
    print(json.dumps(envelope, ensure_ascii=True, sort_keys=True))
    return 0 if report["status"] in {"ok", "ready"} else 2 if report["status"] == "not_ready" else 1


def run_benchmark(args: argparse.Namespace, *, paths: EvaluationPaths, started_at: datetime) -> dict[str, object]:
    visible, holdout, dataset = load_evaluation_pages(args)
    apex_hostname, visible, holdout = normalize_page_urls(
        visible,
        holdout,
        explicit_apex=args.apex_hostname,
        fallback_apex="example.test" if args.fixture == "synthetic" else None,
    )
    fixture_manifest = dataset_manifest(dataset, visible=visible, holdout=holdout)
    assert_workspace_isolated(paths.workspace_root, paths.repo_root)
    recorder = GenerationRecorder()
    run_payload: dict[str, object] | None = None

    with configured_environment(
        paths,
        proxy=args.proxy,
        timeout_seconds=args.timeout_seconds,
        model=args.model,
        reasoning_effort=getattr(args, "effort", None),
        live=live_environment_settings(args),
        provider=getattr(args, "provider", "codex") or "codex",
        claude_model=getattr(args, "claude_model", None),
        claude_effort=getattr(args, "claude_effort", None),
    ):
        preflight = build_evaluation_preflight(
            paths,
            fixture_manifest=fixture_manifest,
            live_args=args if args.fixture == "live" else None,
        )
        if args.run and preflight["status"] == "ready":
            try:
                run_payload = (
                    run_live_evaluation(
                        paths,
                        apex_hostname=apex_hostname,
                        entries=visible,
                        recorder=recorder,
                        args=args,
                    )
                    if args.fixture == "live"
                    else run_real_evaluation(
                        paths,
                        apex_hostname=apex_hostname,
                        visible=visible,
                        holdout=holdout,
                        recorder=recorder,
                    )
                )
            except Exception as exc:
                run_payload = failed_real_evaluation_payload(recorder, exc)

    finished_at = datetime.now(UTC)
    mode = "run" if args.run else "preflight"
    status = str(preflight["status"])
    if args.run and run_payload is not None:
        status = str(run_payload["status"])
    report: dict[str, object] = {
        "profile": PROFILE,
        "status": status,
        "mode": mode,
        "requested_real_llm": bool(args.run),
        "uses_real_llm": bool(
            recorder.model_invoked
            or (
                isinstance(run_payload, Mapping)
                and run_payload.get("model_invoked") is True
            )
        ),
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "elapsed_seconds": (finished_at - started_at).total_seconds(),
        "iteration": {
            "label": str(args.iteration),
            "hypothesis": str(args.hypothesis),
            "prompt_changes": [str(item) for item in args.prompt_change],
        },
        "configuration": {
            "evaluation_id": paths.evaluation_id,
            "fixture": args.fixture,
            "apex_hostname": apex_hostname,
            "production_entrypoint": "SiteAiCrawlerGenerationService.request_generation_for_apex",
            "stop_after": "staging_plus_bounded_live_and_plan_execution",
            "promotion_attempted": False,
            "secondary_llm_judge": False,
            "paths": paths.to_json(),
            "proxy_configured": bool(args.proxy),
            "proxy": proxy_audit(args.proxy),
            "model_argument": args.model,
            "effort_argument": getattr(args, "effort", None),
            "autonomous_session_timeout_seconds": getattr(
                args,
                "autonomous_session_timeout_seconds",
                None,
            ),
            "passive_max_rounds": getattr(
                args,
                "passive_max_rounds",
                None,
            ),
            "passive_max_wait_seconds": getattr(
                args,
                "passive_max_wait_seconds",
                None,
            ),
            "proxy_cooldown_seconds": (
                getattr(args, "proxy_cooldown_seconds", None)
                if args.proxy
                else None
            ),
            "stream_budget": nested_value(
                preflight,
                ("build", "stream_budget"),
            ),
            "model": preflight.get("model"),
            "prompt": preflight.get("prompt"),
        },
        "dataset": fixture_manifest,
        "preflight": preflight,
    }
    if args.run and run_payload is None:
        report["run"] = {
            "status": "not_started",
            "reason": "preflight_not_ready",
            "model_invoked": False,
        }
    elif run_payload is not None:
        report["run"] = run_payload
    if args.baseline_report:
        try:
            report["comparison"] = compare_with_baseline(
                report,
                Path(args.baseline_report),
            )
        except Exception as exc:
            report["comparison"] = {
                "status": "failed",
                "error_kind": type(exc).__name__,
                "message": str(exc)[:1000],
            }
    return report


def build_evaluation_paths(
    *,
    repo_root: Path,
    evaluation_id: str,
    workspace_root: str | None,
    output: str | None,
) -> EvaluationPaths:
    repo = repo_root.expanduser().resolve(strict=False)
    workspace = (
        Path(workspace_root).expanduser().resolve(strict=False)
        if workspace_root
        else (
            repo.parent / ".webarchiver-site-ai-runtime" / uuid4().hex
        ).resolve(strict=False)
    )
    report = (
        Path(output).expanduser().resolve(strict=False)
        if output
        else (repo / DEFAULT_REPORT_ROOT / f"{evaluation_id}.json").resolve(strict=False)
    )
    scripts = workspace / "scripts"
    return EvaluationPaths(
        repo_root=repo,
        evaluation_id=evaluation_id,
        workspace_root=workspace,
        database_path=workspace / "evaluation.sqlite3",
        artifact_root=workspace / "artifacts",
        scripts_root=scripts,
        generated_scripts_root=scripts / "generated",
        package_root=scripts / "site_packages",
        agent_run_root=workspace / "agent-runs",
        agent_reference_root=workspace / "agent-reference",
        report_path=report,
    )


def assert_workspace_isolated(workspace_root: Path, repo_root: Path) -> None:
    workspace = workspace_root.resolve(strict=False)
    repo = repo_root.resolve(strict=False)
    try:
        workspace.relative_to(repo)
    except ValueError:
        return
    raise ValueError("evaluation workspace must be outside the repository")


@contextmanager
def configured_environment(
    paths: EvaluationPaths,
    *,
    proxy: str | None,
    timeout_seconds: float | None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    live: dict[str, str] | None = None,
    provider: str = "codex",
    claude_model: str | None = None,
    claude_effort: str | None = None,
) -> Iterable[None]:
    if timeout_seconds is not None and (
        isinstance(timeout_seconds, bool)
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise ValueError("timeout-seconds must be a finite number greater than zero")
    previous = {key: os.environ.get(key) for key in _ENV_KEYS}
    previous.update({key: os.environ.get(key) for key in (live or {})})
    previous_script_modules = {
        name: module
        for name, module in sys.modules.items()
        if name == "scripts" or name.startswith("scripts.system")
    }
    src_path = str(paths.repo_root / "src")
    runtime_import_root = str(paths.workspace_root)
    existing_pythonpath = os.environ.get("PYTHONPATH", "")
    os.environ.update(
        {
            "WEBARCHIVER_DATABASE_URL": paths.database_url,
            "WEBARCHIVER_SITE_AI_AGENT_DATABASE_URL": paths.database_url,
            "WEBARCHIVER_LOCAL_ARTIFACT_ROOT": str(paths.artifact_root),
            "WEBARCHIVER_SCRIPTS_ROOT": str(paths.scripts_root),
            "WEBARCHIVER_GENERATED_SCRIPTS_DIR": str(paths.generated_scripts_root),
            "WEBARCHIVER_SITE_AI_RUN_ROOT": str(paths.agent_run_root),
            "WEBARCHIVER_SITE_AI_AGENT_REFERENCE_ROOT": str(
                paths.agent_reference_root
            ),
            "WEBARCHIVER_LLM_CLI_ROOT": str(paths.repo_root),
            "WEBARCHIVER_LLM_CLI_PROVIDER": provider,
            "PYTHONPATH": os.pathsep.join(
                item
                for item in (runtime_import_root, src_path, existing_pythonpath)
                if item
            ),
        }
    )
    os.environ.pop("WEBARCHIVER_TRIAL_DATABASE_URL", None)
    os.environ.pop("WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS", None)
    if timeout_seconds is not None:
        os.environ["WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS"] = str(timeout_seconds)
    if model is not None:
        os.environ[SITE_AI_CODEX_MODEL_ENV] = model
    if reasoning_effort is not None:
        os.environ[SITE_AI_CODEX_REASONING_EFFORT_ENV] = reasoning_effort
    os.environ.pop("WEBARCHIVER_CLAUDE_MODEL", None)
    os.environ.pop("WEBARCHIVER_CLAUDE_EFFORT", None)
    os.environ.pop("WEBARCHIVER_CLAUDE_BIN", None)
    if provider == "claude":
        # Honor the local ``claudeok`` alias semantics without relying on a
        # shell alias (subprocess argv cannot see bash aliases). Model defaults
        # to grok-4.5; only effort is expected to vary per evaluation.
        claudeok_env = {
            "ANTHROPIC_SMALL_FAST_MODEL": "grok-4.5",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": "grok-4.5",
            "ANTHROPIC_DEFAULT_SONNET_MODEL": "grok-4.5",
            "ANTHROPIC_DEFAULT_OPUS_MODEL": "grok-4.5",
            "CLAUDE_CODE_SUBAGENT_MODEL": "haiku",
            "CLAUDE_CODE_ALWAYS_ENABLE_EFFORT": "1",
            "CLAUDE_CODE_MAX_TOOL_USE_CONCURRENCY": "3",
            "ENABLE_TOOL_SEARCH": "false",
            "IS_SANDBOX": "1",
        }
        for key, value in claudeok_env.items():
            previous.setdefault(key, os.environ.get(key))
            os.environ[key] = value
        os.environ["WEBARCHIVER_CLAUDE_MODEL"] = (claude_model or "grok-4.5").strip()
        if claude_effort:
            os.environ["WEBARCHIVER_CLAUDE_EFFORT"] = claude_effort
        claude1_path = shutil.which("claude1")
        os.environ["WEBARCHIVER_CLAUDE_BIN"] = claude1_path or "claude"
    if live:
        os.environ.update(live)
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        os.environ.pop(key, None)
    if proxy:
        os.environ["WEBARCHIVER_PROXY_POOL_ENABLED"] = "true"
    inserted_runtime_path = runtime_import_root not in sys.path
    if inserted_runtime_path:
        sys.path.insert(0, runtime_import_root)
    _clear_settings_cache()
    try:
        yield
    finally:
        for name in tuple(sys.modules):
            if name == "scripts" or name.startswith("scripts.system"):
                sys.modules.pop(name, None)
        sys.modules.update(previous_script_modules)
        if inserted_runtime_path:
            try:
                sys.path.remove(runtime_import_root)
            except ValueError:
                pass
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        _clear_settings_cache()


def proxy_audit(proxy: str | None) -> dict[str, object]:
    if not proxy:
        return {"configured": False}
    parsed = urlsplit(proxy)
    return {
        "configured": True,
        "scheme": parsed.scheme or None,
        "hostname": parsed.hostname,
        "port": parsed.port,
        "credentials_present": parsed.username is not None or parsed.password is not None,
    }


def live_environment_settings(args: argparse.Namespace) -> dict[str, str] | None:
    """Environment overlay that arms live exploration for one evaluation."""
    if args.fixture != "live":
        return None
    from webarchiver.site_ai.tool_live_fetch import LIVE_EXPLORE_ENV
    from webarchiver.site_ai.draft_live_gate import (
        CHECK_TIMEOUT_SECONDS_ENV,
        DEFAULT_CHECK_TIMEOUT_SECONDS,
        DEFAULT_MAX_CHECKS,
        DEFAULT_MAX_FETCHES_PER_CHECK,
        DEFAULT_TOTAL_TIMEOUT_SECONDS,
        MAX_CHECKS_ENV,
        MAX_FETCHES_PER_CHECK_ENV,
        TOTAL_TIMEOUT_SECONDS_ENV,
    )

    overlay = {
        LIVE_EXPLORE_ENV: "1",
        # Production uses PostgreSQL custom tables. This disposable, isolated
        # benchmark uses SQLite and must exercise the same authored plan CRUD
        # instead of silently reporting every durable write as skipped.
        SQLITE_EVALUATION_ENV_FLAG: "1",
        SQLITE_RATE_LIMIT_EVALUATION_ENV: "1",
    }
    # Heavy client-rendered pages can reach networkidle just around the default
    # 30s Playwright budget through a proxy; give live browser fetches slack.
    overlay.setdefault("WEBARCHIVER_DEFAULT_PLAYWRIGHT_TIMEOUT_SECONDS", "90")
    proxy_cooldown = getattr(args, "proxy_cooldown_seconds", None)
    if proxy_cooldown is None:
        proxy_cooldown = DEFAULT_LIVE_PROXY_COOLDOWN_SECONDS
    if (
        isinstance(proxy_cooldown, bool)
        or not math.isfinite(float(proxy_cooldown))
        or float(proxy_cooldown) < 0
    ):
        raise ValueError("proxy-cooldown-seconds must be finite and non-negative")
    if getattr(args, "proxy", None):
        overlay["WEBARCHIVER_PROXY_COOLDOWN_SECONDS"] = str(
            float(proxy_cooldown)
        )
    session_timeout = getattr(args, "autonomous_session_timeout_seconds", None)
    if session_timeout is None:
        session_timeout = DEFAULT_LIVE_AUTONOMOUS_SESSION_TIMEOUT_SECONDS
    if (
        isinstance(session_timeout, bool)
        or not math.isfinite(float(session_timeout))
        or float(session_timeout) <= 0
    ):
        raise ValueError(
            "autonomous-session-timeout-seconds must be finite and positive"
        )
    overlay[AUTONOMOUS_SESSION_TIMEOUT_ENV] = str(float(session_timeout))
    overlay["WEBARCHIVER_PLAN_MAX_FETCHES"] = str(
        DEFAULT_LIVE_PLAN_MAX_FETCHES
    )
    overlay["WEBARCHIVER_PLAN_MAX_SECONDS"] = str(
        DEFAULT_LIVE_PLAN_MAX_SECONDS
    )
    overlay[MAX_CHECKS_ENV] = str(DEFAULT_MAX_CHECKS)
    overlay[MAX_FETCHES_PER_CHECK_ENV] = str(DEFAULT_MAX_FETCHES_PER_CHECK)
    overlay[CHECK_TIMEOUT_SECONDS_ENV] = str(DEFAULT_CHECK_TIMEOUT_SECONDS)
    overlay[TOTAL_TIMEOUT_SECONDS_ENV] = str(DEFAULT_TOTAL_TIMEOUT_SECONDS)
    return overlay


def notes_file_path(args: argparse.Namespace, repo_root: Path) -> Path:
    raw = getattr(args, "notes_file", None)
    return (
        Path(raw).expanduser().resolve(strict=False)
        if raw
        else (repo_root / DEFAULT_NOTES_FILE).resolve(strict=False)
    )


def seed_global_notes(paths: EvaluationPaths, *, notes_path: Path) -> dict[str, object]:
    """Seed one frozen approved knowledge snapshot; never mutate it in place."""
    from webarchiver.paths import site_packages_root_in
    from webarchiver.site_ai.review_assets import ensure_global_knowledge

    target_root = site_packages_root_in(paths.scripts_root) / "knowledge"
    target_root.parent.mkdir(parents=True, exist_ok=True)
    if target_root.exists():
        shutil.rmtree(target_root)
    copied_files = 0
    excluded_candidate_files = 0
    excluded_symlinks = 0
    if notes_path.is_dir() and not notes_path.is_symlink():
        target_root.mkdir(parents=True, exist_ok=True)
        for source_path in sorted(notes_path.rglob("*.md")):
            relative = source_path.relative_to(notes_path)
            if relative.parts and relative.parts[0] == "candidate":
                excluded_candidate_files += 1
                continue
            if source_path.is_symlink():
                excluded_symlinks += 1
                continue
            if not source_path.is_file():
                continue
            destination = target_root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_path, destination)
            copied_files += 1
    else:
        target_root.mkdir(parents=True, exist_ok=True)
        if notes_path.is_symlink():
            excluded_symlinks += 1
        elif notes_path.is_file():
            (target_root / "legacy.md").write_text(
                notes_path.read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            copied_files += 1
    ensure_global_knowledge()
    digest = hashlib.sha256()
    total_bytes = 0
    for path in sorted(target_root.rglob("*.md")):
        payload = path.read_bytes()
        total_bytes += len(payload)
        digest.update(path.relative_to(target_root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(payload)
    return {
        "source": str(notes_path),
        "seeded_path": str(target_root),
        "bytes": total_bytes,
        "sha256": digest.hexdigest(),
        "frozen": True,
        "copied_files": copied_files,
        "excluded_candidate_files": excluded_candidate_files,
        "excluded_symlinks": excluded_symlinks,
    }


def harvest_global_notes(
    paths: EvaluationPaths,
    *,
    notes_path: Path,
    apex_domain_id: int | None,
) -> dict[str, object]:
    """Archive only the current apex's candidate topics; never copy approved state."""
    from webarchiver.paths import site_packages_root_in

    try:
        scoped_apex_id = int(apex_domain_id) if apex_domain_id is not None else 0
    except (TypeError, ValueError):
        scoped_apex_id = 0
    if apex_domain_id is None or isinstance(apex_domain_id, bool) or scoped_apex_id <= 0:
        return {
            "harvested": False,
            "changed": False,
            "reason": "apex_scope_required",
        }
    source = (
        site_packages_root_in(paths.scripts_root)
        / "knowledge"
        / "candidate"
        / f"apex-{scoped_apex_id}"
    )
    candidate_root = (
        notes_path.parent / "candidate" / paths.workspace_root.name
    )
    source_files = (
        [
            path
            for path in sorted(source.rglob("*.md"))
            if path.is_file() and not path.is_symlink()
        ]
        if source.is_dir() and not source.is_symlink()
        else []
    )
    if not source_files:
        return {
            "harvested": False,
            "changed": False,
            "reason": "no_candidate_knowledge",
            "source": str(source),
            "target": str(candidate_root),
            "approved_unchanged": True,
        }
    previous_digest = hashlib.sha256()
    previous_count = 0
    if candidate_root.is_dir() and not candidate_root.is_symlink():
        for path in sorted(candidate_root.rglob("*.md")):
            if path.is_symlink() or not path.is_file():
                continue
            payload = path.read_bytes()
            previous_count += 1
            previous_digest.update(path.relative_to(candidate_root).as_posix().encode("utf-8"))
            previous_digest.update(b"\0")
            previous_digest.update(payload)
    if candidate_root.exists():
        shutil.rmtree(candidate_root)
    candidate_root.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    total_bytes = 0
    for source_path in source_files:
        relative = source_path.relative_to(source)
        destination = candidate_root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_path, destination)
        payload = destination.read_bytes()
        total_bytes += len(payload)
        digest.update(relative.as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(payload)
    digest_hex = digest.hexdigest()
    changed = previous_count != len(source_files) or previous_digest.hexdigest() != digest_hex
    return {
        "harvested": True,
        "changed": changed,
        "source": str(source),
        "target": str(candidate_root),
        "files": len(source_files),
        "bytes": total_bytes,
        "sha256": digest_hex,
        "approved_unchanged": True,
    }


def build_evaluation_preflight(
    paths: EvaluationPaths,
    *,
    fixture_manifest: Mapping[str, object],
    live_args: argparse.Namespace | None = None,
) -> dict[str, object]:
    from webarchiver.ai.cli_runtime import codex_config_overrides
    from webarchiver.site_ai.preflight import build_site_ai_agent_preflight

    core = build_site_ai_agent_preflight()
    mcp_stdio = probe_mcp_stdio(env=os.environ)
    model_policy = site_ai_codex_model_policy()
    selected_model = str(model_policy["model"])
    selected_model_index = (
        SITE_AI_CODEX_ALLOWED_MODELS.index(selected_model)
        if model_policy["selection_valid"]
        else None
    )
    expected_fallbacks = (
        list(SITE_AI_CODEX_ALLOWED_MODELS[selected_model_index + 1 :])
        if selected_model_index is not None
        else []
    )
    selected_effort = str(model_policy["reasoning_effort"])
    model_efforts = tuple(
        str(item) for item in model_policy["allowed_reasoning_efforts"]
    )
    selected_effort_index = (
        model_efforts.index(selected_effort)
        if model_policy["reasoning_effort_selection_valid"]
        else None
    )
    expected_effort_fallbacks = (
        list(model_efforts[selected_effort_index + 1 :])
        if selected_effort_index is not None
        else []
    )
    raw_build_timeout = os.environ.get(
        "WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS",
        "",
    ).strip()
    raw_or_default: object = (
        raw_build_timeout if raw_build_timeout else SITE_AI_CODEX_TIMEOUT_SECONDS
    )
    build_timeout_seconds: float | None = None
    build_timeout_valid = raw_or_default is None
    if raw_or_default is not None:
        try:
            parsed_build_timeout = float(raw_or_default)
        except (TypeError, ValueError):
            build_timeout_valid = False
        else:
            build_timeout_valid = (
                math.isfinite(parsed_build_timeout) and parsed_build_timeout > 0
            )
            if build_timeout_valid:
                build_timeout_seconds = parsed_build_timeout
    override_error = None
    try:
        overrides = codex_config_overrides()
    except Exception as exc:
        overrides = []
        override_error = f"{type(exc).__name__}: {exc}"
    reserved = sorted(
        item.split("=", 1)[0].strip()
        for item in overrides
        if item.split("=", 1)[0].strip()
        in {
            "model",
            "model_reasoning_effort",
            "features.shell_snapshot",
            "shell_environment_policy.exclude",
        }
    )
    codex_path = shutil.which("codex")
    codex_version = _command_version([codex_path, "--version"]) if codex_path else None
    stream_budget = site_ai_codex_stream_budget_status()
    active_provider = os.environ.get("WEBARCHIVER_LLM_CLI_PROVIDER") or "codex"
    provider_is_claude = active_provider == "claude"
    claude_bin = os.environ.get("WEBARCHIVER_CLAUDE_BIN", "").strip() or (
        shutil.which("claude1") or shutil.which("claude") or "claude"
    )
    claude_bin_path = shutil.which(claude_bin) if claude_bin else None
    claude_model = os.environ.get("WEBARCHIVER_CLAUDE_MODEL", "").strip()
    claude_effort = os.environ.get("WEBARCHIVER_CLAUDE_EFFORT", "").strip()
    if provider_is_claude:
        checks = {
            "production_preflight_ready": core.get("status") == "ready",
            "provider_is_claude": True,
            "claude_binary_available": bool(claude_bin_path),
            "claude_model_configured": bool(claude_model),
            "claude_effort_configured": bool(claude_effort),
            "fixture_has_visible_pages": int(fixture_manifest.get("visible_page_count") or 0) > 0,
            "fixture_page_ids_disjoint": bool(fixture_manifest.get("page_ids_disjoint")),
            "workspace_outside_repo": not _is_relative_to(paths.workspace_root, paths.repo_root),
            "file_sqlite_database": paths.database_url.startswith("sqlite+pysqlite:////"),
            "mcp_stdio_transport_ready": mcp_stdio.get("status") == "ok",
            "build_timeout_valid": build_timeout_valid,
        }
    else:
        checks = {
            "production_preflight_ready": core.get("status") == "ready",
            "provider_is_codex": active_provider == "codex",
            "default_model_is_luna": SITE_AI_CODEX_DEFAULT_MODEL == "gpt-5.6-luna",
            "selected_model_allowed": bool(model_policy["selection_valid"]),
            "selected_reasoning_effort_allowed": bool(
                model_policy["reasoning_effort_selection_valid"]
            ),
            "unified_exec_enabled": SITE_AI_CODEX_UNIFIED_EXEC is True,
            "shell_snapshot_disabled": SITE_AI_CODEX_SHELL_SNAPSHOT is False,
            "explicit_model_fallback_only": (
                model_policy["fallback_policy"]
                == {
                    "mode": SITE_AI_CODEX_FALLBACK_MODE,
                    "automatic_retry": False,
                    "allowed_alternatives": expected_fallbacks,
                }
            ),
            "explicit_reasoning_effort_fallback_only": (
                model_policy["reasoning_effort_policy"]
                == {
                    "mode": SITE_AI_CODEX_FALLBACK_MODE,
                    "fixed_for_run": True,
                    "automatic_retry": False,
                    "allowed_alternatives": expected_effort_fallbacks,
                }
            ),
            "reserved_generation_overrides_absent": not reserved and override_error is None,
            "fixture_has_visible_pages": int(fixture_manifest.get("visible_page_count") or 0) > 0,
            "fixture_page_ids_disjoint": bool(fixture_manifest.get("page_ids_disjoint")),
            "workspace_outside_repo": not _is_relative_to(paths.workspace_root, paths.repo_root),
            "file_sqlite_database": paths.database_url.startswith("sqlite+pysqlite:////"),
            "mcp_stdio_transport_ready": mcp_stdio.get("status") == "ok",
            "build_timeout_valid": build_timeout_valid,
            "stream_budget_ready": stream_budget.get("status") == "configured",
            "same_session_progress_continuation_unbounded": (
                SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT is None
            ),
        }
    live_preflight: dict[str, object] | None = None
    if live_args is not None:
        live_preflight = build_live_preflight(paths, live_args)
        checks.update(
            {
                f"live_{name}": bool(value)
                for name, value in live_preflight["checks"].items()
            }
        )
    reasons = [key for key, passed in checks.items() if not passed]
    return {
        "profile": "webarchiver-site-ai-codex-eval-preflight-v1",
        "status": "ready" if not reasons else "not_ready",
        "checks": checks,
        "reasons": reasons
        or [
            "real Claude evaluation preflight is ready"
            if provider_is_claude
            else "real Codex evaluation preflight is ready"
        ],
        "production": core,
        "mcp_stdio": mcp_stdio,
        "model": (
            {
                "provider": "claude-cli",
                "binary": claude_bin,
                "binary_path": claude_bin_path,
                "model": claude_model or None,
                "effort": claude_effort or None,
                "claudeok_semantics": True,
                "automatic_model_switch": False,
            }
            if provider_is_claude
            else {
                "provider": "codex-cli",
                **model_policy,
                "model_allowlist_fixed_by_production_code": True,
                "reasoning_effort_allowlist_fixed_by_production_code": True,
                "reasoning_fixed_by_production_code": False,
                "reasoning_effort_fixed_for_run": True,
                "automatic_model_switch": False,
                "automatic_reasoning_effort_switch": False,
                "unified_exec_enabled": SITE_AI_CODEX_UNIFIED_EXEC,
                "shell_snapshot_enabled": SITE_AI_CODEX_SHELL_SNAPSHOT,
                "mcp_tool_transport": "unified_exec",
            }
        ),
        "build": {
            "timeout_seconds": build_timeout_seconds,
            "timeout_env": "WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS",
            "stream_budget": stream_budget,
            "continuation": "resume_same_session_after_host_validation_failure",
            "progress_continuation_limit": SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT,
            "automatic_model_switch": False,
        },
        "prompt": prompt_disclosure_fingerprint(),
        **({"live": live_preflight} if live_preflight is not None else {}),
        "codex": {
            "binary_path": codex_path,
            "version": codex_version,
            "local_config": _codex_config_fingerprint(),
            "application_override_count": len(overrides),
            "reserved_overrides": reserved,
            "override_error": override_error,
        },
        **(
            {
                "claude": {
                    "binary": claude_bin,
                    "binary_path": claude_bin_path,
                    "model": claude_model or None,
                    "effort": claude_effort or None,
                    "claudeok_env_applied": True,
                }
            }
            if provider_is_claude
            else {}
        ),
        "git": _git_fingerprint(paths.repo_root),
    }


def build_live_preflight(
    paths: EvaluationPaths,
    args: argparse.Namespace,
) -> dict[str, object]:
    """Side-effect-free live-exploration readiness: proxy reachability, browser
    availability, notes file, and entry URL apex consistency."""
    import socket

    from webarchiver.site_ai.tool_live_fetch import live_explore_enabled
    from webarchiver.settings import get_settings
    from webarchiver.site_ai.draft_live_gate import (
        CHECK_TIMEOUT_SECONDS_ENV,
        DEFAULT_CHECK_TIMEOUT_SECONDS,
        DEFAULT_MAX_CHECKS,
        DEFAULT_MAX_FETCHES_PER_CHECK,
        DEFAULT_TOTAL_TIMEOUT_SECONDS,
        MAX_CHECKS_ENV,
        MAX_FETCHES_PER_CHECK_ENV,
        TOTAL_TIMEOUT_SECONDS_ENV,
        _positive_float_env,
        _positive_int_env,
    )

    entries = [str(item).strip() for item in (args.entry_url or []) if str(item).strip()]
    apexes = sorted({apex_from_url(url) for url in entries})
    proxy_url = args.proxy or ""
    proxy_reachable = False
    proxy_error = None
    if proxy_url:
        parsed = urlsplit(proxy_url)
        try:
            with socket.create_connection(
                (parsed.hostname or "", int(parsed.port or 0)),
                timeout=5.0,
            ):
                proxy_reachable = True
        except OSError as exc:
            proxy_error = f"{type(exc).__name__}: {exc}"
    try:
        import playwright.sync_api  # noqa: F401

        browser_available = True
    except Exception:
        browser_available = False
    notes_path = notes_file_path(args, paths.repo_root)
    settings = get_settings()
    raw_session_timeout = os.environ.get(
        AUTONOMOUS_SESSION_TIMEOUT_ENV,
        "",
    ).strip()
    try:
        session_timeout_seconds = float(raw_session_timeout)
    except ValueError:
        session_timeout_seconds = 0.0
    session_timeout_valid = bool(
        raw_session_timeout
        and math.isfinite(session_timeout_seconds)
        and session_timeout_seconds > 0
    )
    passive_max_rounds = int(
        getattr(
            args,
            "passive_max_rounds",
            DEFAULT_LIVE_PASSIVE_MAX_ROUNDS,
        )
    )
    checks = {
        "explore_env_armed": live_explore_enabled(),
        "entry_urls_present": bool(entries),
        "entry_urls_one_apex": len(apexes) == 1 and bool(apexes[0]),
        "proxy_configured": bool(proxy_url),
        "proxy_reachable": proxy_reachable,
        "browser_transport_available": browser_available,
        "notes_parent_writable": os.access(notes_path.parent if notes_path.parent.exists() else notes_path.parent.parent, os.W_OK),
        "passive_round_budget_configured": passive_max_rounds > 0,
        "plan_fetch_budget_configured": settings.plan_max_fetches > 0,
        "plan_time_budget_configured": settings.plan_max_seconds > 0,
        "sqlite_plan_storage_enabled": (
            paths.database_url.startswith("sqlite+pysqlite:")
            and sqlite_evaluation_custom_tables_enabled()
            and SQLITE_EVALUATION_ENV_FLAG in MCP_PASSTHROUGH_ENV_NAMES
        ),
        "autonomous_session_deadline_configured": session_timeout_valid,
        "draft_live_budget_configured": all(
            value > 0
            for value in (
                _positive_int_env(MAX_CHECKS_ENV, DEFAULT_MAX_CHECKS),
                _positive_int_env(
                    MAX_FETCHES_PER_CHECK_ENV,
                    DEFAULT_MAX_FETCHES_PER_CHECK,
                ),
                _positive_float_env(
                    CHECK_TIMEOUT_SECONDS_ENV,
                    DEFAULT_CHECK_TIMEOUT_SECONDS,
                ),
                _positive_float_env(
                    TOTAL_TIMEOUT_SECONDS_ENV,
                    DEFAULT_TOTAL_TIMEOUT_SECONDS,
                ),
            )
        ),
    }
    return {
        "profile": "webarchiver-site-ai-live-preflight-v1",
        "checks": checks,
        "entry_urls": entries,
        "apexes": apexes,
        "budget": {
            "passive_max_rounds": passive_max_rounds,
            "plan_max_fetches": settings.plan_max_fetches,
            "plan_max_seconds": settings.plan_max_seconds,
            "autonomous_session_timeout_seconds": (
                session_timeout_seconds if session_timeout_valid else None
            ),
            "autonomous_session_timeout_env": AUTONOMOUS_SESSION_TIMEOUT_ENV,
            "draft_live_max_checks": _positive_int_env(
                MAX_CHECKS_ENV,
                DEFAULT_MAX_CHECKS,
            ),
            "draft_live_max_fetches_per_check": _positive_int_env(
                MAX_FETCHES_PER_CHECK_ENV,
                DEFAULT_MAX_FETCHES_PER_CHECK,
            ),
            "draft_live_check_timeout_seconds": _positive_float_env(
                CHECK_TIMEOUT_SECONDS_ENV,
                DEFAULT_CHECK_TIMEOUT_SECONDS,
            ),
            "draft_live_total_timeout_seconds": _positive_float_env(
                TOTAL_TIMEOUT_SECONDS_ENV,
                DEFAULT_TOTAL_TIMEOUT_SECONDS,
            ),
        },
        "notes": {
            "path": str(notes_path),
            "exists": notes_path.exists(),
            "kind": "directory" if notes_path.is_dir() else "file" if notes_path.is_file() else "missing",
            "bytes": (
                sum(path.stat().st_size for path in notes_path.rglob("*") if path.is_file())
                if notes_path.is_dir()
                else notes_path.stat().st_size if notes_path.is_file() else 0
            ),
        },
        **({"proxy_error": proxy_error} if proxy_error else {}),
    }


def run_real_evaluation(
    paths: EvaluationPaths,
    *,
    apex_hostname: str,
    visible: Sequence[EvaluationPage],
    holdout: Sequence[EvaluationPage],
    recorder: GenerationRecorder,
) -> dict[str, object]:
    prepare_workspace(
        paths.workspace_root,
        disposable_empty_files=(paths.database_path,),
    )
    engine, db, seed = create_seeded_session(paths, apex_hostname=apex_hostname, pages=visible)
    started = time.perf_counter()
    try:
        from webarchiver.site_ai.service import SiteAiCrawlerGenerationService

        service = SiteAiCrawlerGenerationService(agent_generation_fn=recorder)
        service_result = service.request_generation_for_apex(db, apex_hostname=apex_hostname)
        wall_seconds = time.perf_counter() - started
        db_snapshot = database_snapshot(db, apex_hostname=apex_hostname)
        evaluation = evaluate_generated_package(service_result, visible=visible, holdout=holdout, apex_hostname=apex_hostname)
        agent_result = summarize_agent_result(
            recorder.result,
            agent_error=recorder.error,
        )
        run_artifacts = summarize_agent_run(recorder.run_dir)
        workflow_metrics = summarize_generation_workflow(
            agent_result,
            run_artifacts,
            agent_error=recorder.error,
        )
        visible_structural_gate = bool(evaluation.get("visible", {}).get("hard_gate_passed"))
        codec_quality_gate = bool(
            evaluation.get("codec_quality_gate", {}).get("passed")
        )
        route_specificity_gate = bool(
            evaluation.get("route_specificity", {}).get("passed")
        )
        route_stability_gate = bool(
            evaluation.get("route_stability", {}).get("passed")
        )
        visible_quality_gate = evaluation.get("status") == "ok"
        staged = service_result.get("status") == "staging" and db_snapshot.get("staging_package_count") == 1
        status = "ok" if staged and visible_quality_gate else "failed"
        return {
            "status": status,
            "model_invoked": recorder.model_invoked,
            "wall_seconds": wall_seconds,
            "agent_wall_seconds": recorder.elapsed_seconds,
            "seed": seed,
            "service_result": json_safe(service_result),
            "agent_generation": agent_result,
            "agent_error": recorder.error,
            "agent_run": run_artifacts,
            "workflow_metrics": workflow_metrics,
            "database": db_snapshot,
            "deterministic_evaluation": evaluation,
            "staging_gate": {
                "service_status_staging": service_result.get("status") == "staging",
                "one_staging_package": db_snapshot.get("staging_package_count") == 1,
                "visible_assert_and_round_trip": visible_structural_gate,
                "canonical_governance_stable_codecs": codec_quality_gate,
                "negative_route_specificity": route_specificity_gate,
                "query_fragment_route_invariance": route_stability_gate,
                "holdout_is_diagnostic_only": True,
                "passed": (
                    staged
                    and visible_structural_gate
                    and codec_quality_gate
                    and route_specificity_gate
                    and route_stability_gate
                ),
            },
            "benchmark_quality_gate": {
                "codec_quality": codec_quality_gate,
                "visible_structural": visible_structural_gate,
                "visible_gold_fields": nested_value(evaluation, ("field_quality_gate", "visible", "passed")),
                "negative_route_specificity": route_specificity_gate,
                "query_fragment_route_invariance": route_stability_gate,
                "holdout_expansion_ready": evaluation.get("expansion_ready"),
                "passed": staged and visible_quality_gate,
            },
        }
    finally:
        db.close()
        engine.dispose()
        _clear_codebook_caches()


def run_initial_passive_crawl(
    db: Any,
    *,
    entry_urls: Sequence[str],
    max_rounds: int = 3,
    max_wait_seconds: float = DEFAULT_LIVE_PASSIVE_MAX_WAIT_SECONDS,
) -> dict[str, object]:
    """Run exactly the seeded URLs through the real passive frontier."""

    from webarchiver.application.archive_service import ArchiveService
    from webarchiver.application.frontier import FrontierRunner
    from webarchiver.db.models import GetUrl
    from webarchiver.url_identity import canonical_wire_url

    expected = {
        canonical_wire_url(str(url).strip())
        for url in entry_urls
        if str(url).strip()
    }
    if isinstance(max_rounds, bool) or int(max_rounds) < 1:
        raise ValueError("passive max_rounds must be a positive integer")
    if (
        isinstance(max_wait_seconds, bool)
        or not math.isfinite(float(max_wait_seconds))
        or float(max_wait_seconds) < 0
    ):
        raise ValueError("passive max_wait_seconds must be finite and non-negative")
    rows = db.query(GetUrl).filter(GetUrl.is_deleted.is_(False)).all()
    initial_ids = {
        int(row.id): str(row.original_url)
        for row in rows
        if str(row.original_url) in expected
    }
    if len(initial_ids) != len(expected):
        return {
            "profile": "webarchiver-passive-entry-crawl-v1",
            "passed": False,
            "reason": "seed_url_mismatch",
            "expected_urls": sorted(expected),
            "seeded_urls": sorted(initial_ids.values()),
        }

    runner = FrontierRunner(min_round_interval_seconds=0.0)
    service = ArchiveService(
        frontier_runner=runner,
        site_ai_generation_policy=lambda _payload, _url: False,
    )
    results: list[dict[str, object]] = []
    successful_capture_ids: dict[int, int] = {}
    selected_ids: set[int] = set()
    attempt_counts: Counter[int] = Counter()
    deferral_counts: Counter[int] = Counter()
    max_attempts = len(initial_ids) * int(max_rounds)
    # Empty polls are real sweep-rollover boundaries and do not consume a URL
    # attempt. Proxy cooldown deferrals plus excluded completed URLs can need
    # several such boundaries before the remaining row becomes selectable.
    # Keep a finite hot-loop guard, but give every allowed attempt multiple
    # rollover opportunities so transient proxy recovery is not a false
    # passive-crawl failure.
    max_polls = max(
        32,
        4 * (max_attempts + len(initial_ids)),
    )
    polls = 0
    rate_limit_wait_seconds = 0.0
    capture_deferred_wait_seconds = 0.0
    wait_budget_exhausted = False
    initial_id_set = set(initial_ids)
    while set(successful_capture_ids) != initial_id_set and sum(attempt_counts.values()) < max_attempts:
        eligible_ids = {
            url_id
            for url_id in initial_id_set - set(successful_capture_ids)
            if attempt_counts[url_id] < int(max_rounds)
        }
        if not eligible_ids:
            break
        polls += 1
        if polls > max_polls:
            break
        try:
            result = service.run_next_frontier(
                db,
                discover=False,
                exclude_url_ids=initial_id_set - eligible_ids,
            )
        except Exception as exc:
            db.rollback()
            result = {
                "status": "failed",
                "error_kind": type(exc).__name__,
                "reason": str(exc)[:300],
            }
        if not isinstance(result, dict):
            # An empty poll is the explicit sweep rollover boundary. The next
            # call starts the retry round after buffered outcomes are flushed.
            continue
        raw_url_id = result.get("url_id")
        url_id = (
            int(raw_url_id)
            if isinstance(raw_url_id, int) and not isinstance(raw_url_id, bool)
            else -1
        )
        if url_id not in initial_ids:
            runner.clear_runtime_frontier_queue()
            return {
                "profile": "webarchiver-passive-entry-crawl-v1",
                "passed": False,
                "reason": "frontier_selected_unseeded_url",
                "selected_url_id": url_id,
                "selected_url": str(result.get("url") or ""),
                "initial_url_ids": sorted(initial_ids),
            }
        selected_ids.add(url_id)
        status = str(result.get("status") or "")
        raw_sent_count = result.get("sent_count")
        sent_count = (
            int(raw_sent_count)
            if isinstance(raw_sent_count, int)
            and not isinstance(raw_sent_count, bool)
            and raw_sent_count > 0
            else 0
        )
        if status in {"rate_limited", "capture_deferred"}:
            deferral_counts[url_id] += 1
        if status not in {"rate_limited", "capture_deferred"} or sent_count > 0:
            attempt_counts[url_id] += 1
        capture_id = result.get("capture_id")
        if (
            status == "captured"
            and isinstance(capture_id, int)
            and not isinstance(capture_id, bool)
            and capture_id > 0
        ):
            successful_capture_ids[url_id] = capture_id
        results.append(result)
        retry_after = result.get("retry_after_seconds")
        if (
            status in {"rate_limited", "capture_deferred"}
            and isinstance(retry_after, (int, float))
            and not isinstance(retry_after, bool)
            and float(retry_after) > 0
            and any(
                attempt_counts[pending_id] < int(max_rounds)
                for pending_id in initial_id_set - set(successful_capture_ids)
            )
        ):
            wait_seconds = float(retry_after)
            wait_total = rate_limit_wait_seconds + capture_deferred_wait_seconds
            if wait_total + wait_seconds <= float(max_wait_seconds):
                if status == "rate_limited":
                    rate_limit_wait_seconds += wait_seconds
                else:
                    capture_deferred_wait_seconds += wait_seconds
                time.sleep(wait_seconds)
            else:
                wait_budget_exhausted = True
                break

    runner.flush(db)
    url_count = db.query(GetUrl).filter(GetUrl.is_deleted.is_(False)).count()
    passed = (
        set(successful_capture_ids) == initial_id_set
        and url_count == len(initial_ids)
    )
    return {
        "profile": "webarchiver-passive-entry-crawl-v1",
        "passed": passed,
        "entry_count": len(initial_ids),
        "selected_count": len(selected_ids),
        "success_count": len(successful_capture_ids),
        "passive_entry_capture_ids": sorted(successful_capture_ids.values()),
        "max_rounds": int(max_rounds),
        "poll_count": polls,
        "poll_budget": max_polls,
        "max_wait_seconds": float(max_wait_seconds),
        "attempt_counts": {
            str(url_id): int(attempt_counts[url_id])
            for url_id in sorted(initial_id_set)
        },
        "deferral_counts": {
            str(url_id): int(deferral_counts[url_id])
            for url_id in sorted(initial_id_set)
        },
        "url_count_after": url_count,
        "discover_disabled": True,
        "rate_limit_wait_seconds": round(rate_limit_wait_seconds, 6),
        "capture_deferred_wait_seconds": round(
            capture_deferred_wait_seconds,
            6,
        ),
        "total_wait_seconds": round(
            rate_limit_wait_seconds + capture_deferred_wait_seconds,
            6,
        ),
        "wait_budget_exhausted": wait_budget_exhausted,
        "results": results,
    }


def create_live_seeded_session(
    paths: EvaluationPaths,
    *,
    apex_hostname: str,
    entries: Sequence[EvaluationPage],
    proxy: str | None = None,
) -> tuple[Any, Any, dict[str, object]]:
    """Seed only the baseline script row, the apex, and the entry URLs — no
    captures. Every capture in a live evaluation is produced by the exploring
    agent through the real capture channel."""
    from webarchiver.db.enums import ScriptStatus
    from webarchiver.db.models import ApexDomain, CrawlerScript, ProxyEndpoint
    from webarchiver.db.session import Base, build_session_factory
    from webarchiver.storage.shared import get_or_create_url
    from webarchiver.paths import site_package_dir_in
    from shutil import copy2, copytree

    paths.database_path.parent.mkdir(parents=True, exist_ok=True)
    paths.artifact_root.mkdir(parents=True, exist_ok=True)
    paths.scripts_root.mkdir(parents=True, exist_ok=True)
    copy2(paths.repo_root / "scripts/__init__.py", paths.scripts_root / "__init__.py")
    copytree(
        paths.repo_root / "scripts/system",
        paths.scripts_root / "system",
        dirs_exist_ok=True,
    )
    _activate_isolated_script_runtime(paths)
    _clear_codebook_caches()
    engine, factory = build_session_factory(paths.database_url)
    Base.metadata.create_all(engine)
    db = factory()
    source_default_package = paths.repo_root / "scripts/site_packages/0"
    target_default_package = site_package_dir_in(paths.scripts_root, 0)
    target_default_package.parent.mkdir(parents=True, exist_ok=True)
    copytree(source_default_package, target_default_package, dirs_exist_ok=True)
    baseline_path = target_default_package / "0.py"
    db.add(
        CrawlerScript(
            id=0,
            script_path=str(baseline_path),
            status=ScriptStatus.ACTIVE,
            is_active=True,
        )
    )
    if proxy:
        db.add(
            ProxyEndpoint(
                proxy_url=str(proxy),
                label="evaluation-route",
                enabled=True,
                health="unknown",
            )
        )
    db.flush()
    url_rows = []
    for page in entries:
        url = get_or_create_url(db, page.url)
        url_rows.append({"page_id": page.page_id, "url_id": int(url.id), "url": page.url})
    apex = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex_hostname).one()
    subject_term = subject_term_for_apex(apex.apex_hostname)
    notes = dict(apex.notes_json or {})
    if subject_term:
        notes["site_ai_subject_term"] = subject_term
    else:
        notes.pop("site_ai_subject_term", None)
    # Freeze the code-owned entry set before any exploration can append URLs to
    # the apex. Later prompt construction must reuse these exact strings rather
    # than accidentally promoting discovered or mistyped variants to targets.
    notes["site_ai_entry_urls"] = [str(page.url) for page in entries]
    apex.notes_json = notes
    db.commit()
    return engine, db, {
        "profile": "webarchiver-site-ai-codex-eval-live-seed-v1",
        "apex_domain_id": int(apex.id),
        "apex_hostname": apex.apex_hostname,
        "entry_urls": url_rows,
        "subject_term": subject_term.strip()[:300],
        "proxy_pool_seeded": bool(proxy),
        "seeded_capture_count": 0,
        "database_bytes": paths.database_path.stat().st_size,
    }


def _activate_isolated_script_runtime(paths: EvaluationPaths) -> None:
    """Bind ``scripts.system`` to this evaluation's copied runtime tree."""
    import importlib

    for name in tuple(sys.modules):
        if name == "scripts" or name.startswith("scripts.system"):
            sys.modules.pop(name, None)
    importlib.invalidate_caches()
    module = importlib.import_module("scripts.system.script_base")
    source = Path(str(module.__file__ or "")).resolve(strict=False)
    try:
        source.relative_to(paths.scripts_root.resolve(strict=False))
    except ValueError as exc:
        raise RuntimeError(
            "isolated scripts.system resolved outside the evaluation workspace"
        ) from exc


def live_pages_from_database(
    db: Any,
    *,
    apex_hostname: str,
    storage: Any,
    declared_source_capture_ids: Sequence[int],
) -> tuple[tuple[EvaluationPage, ...], tuple[EvaluationPage, ...]]:
    """Reconstruct visible/holdout pages from agent-stored captures.

    Visible = the captures the generated package declares as source evidence.
    Holdout = every other successful HTML capture the exploration stored.
    """
    from webarchiver.capture.base import is_html_content_type
    from webarchiver.db.models import (
        ApexDomain,
        Artifact,
        ContentTypeCode,
        FullDomain,
        GetCapture,
        GetUrl,
    )

    apex = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex_hostname).one()
    rows = (
        db.query(GetCapture, GetUrl, Artifact, ContentTypeCode.name)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .join(Artifact, Artifact.id == GetCapture.artifact_id)
        .outerjoin(ContentTypeCode, ContentTypeCode.id == GetCapture.content_type_code)
        .filter(
            FullDomain.apex_domain_id == apex.id,
            GetCapture.is_deleted.is_(False),
            GetCapture.http_status >= 200,
            GetCapture.http_status < 300,
            GetCapture.artifact_id.isnot(None),
        )
        .order_by(GetCapture.id.asc())
        .all()
    )
    declared_sources = {int(item) for item in declared_source_capture_ids}
    visible: list[EvaluationPage] = []
    holdout: list[EvaluationPage] = []
    for capture, url, artifact, content_type in rows:
        if not is_html_content_type(content_type or ""):
            continue
        try:
            html = storage.get_bytes(artifact.storage_path).decode("utf-8", "surrogateescape")
        except FileNotFoundError:
            continue
        page = EvaluationPage(
            page_id=f"capture-{int(capture.id)}",
            url=str(url.original_url),
            html=html,
        )
        if int(capture.id) in declared_sources:
            visible.append(page)
        else:
            holdout.append(page)
    return tuple(visible), tuple(holdout)


def declared_source_capture_ids_from_run(
    run_dir: Path | None,
    *,
    generation_result: Mapping[str, object] | None = None,
) -> list[int]:
    """Return source captures declared by the final autonomous result."""
    if generation_result is not None:
        return _declared_source_capture_ids(generation_result)
    if run_dir is not None and run_dir.is_dir():
        decision_path = run_dir / "output" / "decision.json"
        if decision_path.is_file():
            try:
                decision = json.loads(decision_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                decision = None
            return _declared_source_capture_ids(decision)
    return []


def _declared_source_capture_ids(value: object) -> list[int]:
    if not isinstance(value, Mapping):
        return []
    authored = value.get("authored")
    artifacts = value.get("artifacts")
    container = (
        authored
        if isinstance(authored, Mapping)
        else artifacts
        if isinstance(artifacts, Mapping)
        else value
    )
    checks = container.get("live_checks") if isinstance(container, Mapping) else None
    if not isinstance(checks, list):
        return []
    return sorted(
        {
            int(capture_id)
            for check in checks
            if isinstance(check, Mapping)
            for capture_id in (
                check.get("source_capture_ids")
                if isinstance(check.get("source_capture_ids"), list)
                else []
            )
            if isinstance(capture_id, int)
            and not isinstance(capture_id, bool)
            and capture_id > 0
        }
    )


def run_live_evaluation(
    paths: EvaluationPaths,
    *,
    apex_hostname: str,
    entries: Sequence[EvaluationPage],
    recorder: GenerationRecorder,
    args: argparse.Namespace,
) -> dict[str, object]:
    prepare_workspace(
        paths.workspace_root,
        disposable_empty_files=(paths.database_path,),
    )
    from webarchiver.capture.escalation.proxy_pool import clear_proxy_endpoint_cache

    clear_proxy_endpoint_cache()
    from webarchiver.site_ai.agent_reference import build_agent_reference_tree

    reference = build_agent_reference_tree(
        paths.repo_root,
        paths.agent_reference_root,
    )
    notes_path = notes_file_path(args, paths.repo_root)
    notes_seed = seed_global_notes(paths, notes_path=notes_path)
    engine, db, seed = create_live_seeded_session(
        paths,
        apex_hostname=apex_hostname,
        entries=entries,
        proxy=str(args.proxy or "") or None,
    )
    notes_harvest: dict[str, object] | None = None
    mcp_visibility = {
        "profile": "webarchiver-model-mcp-visibility-v4",
        "status": "pending",
        "passed": False,
        "skipped": False,
        "reason": "awaiting_autonomous_turn_tool_telemetry",
        "model_invoked": False,
        "extra_model_session_count": 0,
        "session_policy": "single_autonomous_session",
    }

    def harvest_notes_once() -> dict[str, object]:
        nonlocal notes_harvest
        if notes_harvest is None:
            try:
                notes_harvest = harvest_global_notes(
                    paths,
                    notes_path=notes_path,
                    apex_domain_id=int(seed["apex_domain_id"]),
                )
            except Exception as exc:
                notes_harvest = {
                    "harvested": False,
                    "changed": False,
                    "reason": "candidate_harvest_failed",
                    "error_kind": type(exc).__name__,
                    "message": str(exc)[:500],
                    "approved_unchanged": True,
                }
        return notes_harvest

    started = time.perf_counter()
    try:
        from webarchiver.site_ai.service import SiteAiCrawlerGenerationService
        from webarchiver.storage.factory import build_artifact_storage

        passive = run_initial_passive_crawl(
            db,
            entry_urls=[page.url for page in entries],
            max_rounds=int(
                getattr(
                    args,
                    "passive_max_rounds",
                    DEFAULT_LIVE_PASSIVE_MAX_ROUNDS,
                )
            ),
            max_wait_seconds=float(
                getattr(
                    args,
                    "passive_max_wait_seconds",
                    DEFAULT_LIVE_PASSIVE_MAX_WAIT_SECONDS,
                )
            ),
        )
        if not passive.get("passed"):
            return {
                "status": "failed",
                "reason": "initial_passive_crawl_failed",
                "seed": seed,
                "passive_crawl": passive,
                "agent_reference": reference,
                "model_mcp_visibility": mcp_visibility,
                "notes": {"seed": notes_seed, "harvest": harvest_notes_once()},
                "model_invoked": False,
            }

        service = SiteAiCrawlerGenerationService(agent_generation_fn=recorder)
        service_result = service.request_generation_for_apex(db, apex_hostname=apex_hostname)
        mcp_visibility = model_mcp_visibility_from_generation(recorder)
        wall_seconds = time.perf_counter() - started
        db_snapshot = database_snapshot(db, apex_hostname=apex_hostname)
        declared_source_capture_ids = declared_source_capture_ids_from_run(
            recorder.run_dir,
            generation_result=recorder.result,
        )
        passive_entry_capture_ids = tuple(
            int(item)
            for item in passive.get("passive_entry_capture_ids", ())
            if isinstance(item, int) and not isinstance(item, bool) and item > 0
        )
        storage = build_artifact_storage()
        visible, holdout = live_pages_from_database(
            db,
            apex_hostname=apex_hostname,
            storage=storage,
            declared_source_capture_ids=declared_source_capture_ids,
        )
        evaluation = (
            evaluate_generated_package(
                service_result,
                visible=visible,
                holdout=holdout,
                apex_hostname=apex_hostname,
            )
            if visible
            else {
                "status": "not_evaluated",
                "reason": "no_agent_stored_html_captures",
                "visible": split_summary([], expected=0),
                "holdout": split_summary([], expected=0),
            }
        )
        agent_result = summarize_agent_result(recorder.result, agent_error=recorder.error)
        run_artifacts = summarize_agent_run(recorder.run_dir)
        workflow_metrics = summarize_generation_workflow(
            agent_result,
            run_artifacts,
            agent_error=recorder.error,
        )
        visible_structural_gate = bool(evaluation.get("visible", {}).get("hard_gate_passed"))
        codec_quality_gate = bool(evaluation.get("codec_quality_gate", {}).get("passed"))
        route_specificity_gate = bool(evaluation.get("route_specificity", {}).get("passed"))
        route_stability_gate = bool(evaluation.get("route_stability", {}).get("passed"))
        visible_quality_gate = evaluation.get("status") == "ok"
        staged = (
            service_result.get("status") == "staging"
            and db_snapshot.get("staging_package_count") == 1
        )
        live_execution: dict[str, object] | None = None
        if staged:
            live_execution = run_live_execution(
                db,
                paths=paths,
                apex_hostname=apex_hostname,
                service_result=service_result,
                args=args,
                passive_entry_capture_ids=passive_entry_capture_ids,
            )
        db_snapshot = database_snapshot(db, apex_hostname=apex_hostname)
        exploration = live_exploration_summary(db, apex_hostname=apex_hostname)
        notes_harvest = harvest_notes_once()
        live_execution_gate = (
            bool(live_execution.get("passed")) if live_execution is not None else False
        )
        active_crawl_gate = bool(
            nested_value(
                live_execution or {},
                ("active_crawl_gate", "passed"),
            )
        )
        mcp_visibility_gate = mcp_visibility.get("passed") is True
        status = (
            "ok"
            if staged
            and visible_quality_gate
            and live_execution_gate
            and mcp_visibility_gate
            else "failed"
        )
        return {
            "status": status,
            "model_invoked": recorder.model_invoked,
            "wall_seconds": wall_seconds,
            "agent_wall_seconds": recorder.elapsed_seconds,
            "seed": seed,
            "passive_crawl": passive,
            "agent_reference": reference,
            "model_mcp_visibility": mcp_visibility,
            "notes": {"seed": notes_seed, "harvest": notes_harvest},
            "exploration": exploration,
            "service_result": json_safe(service_result),
            "agent_generation": agent_result,
            "agent_error": recorder.error,
            "agent_run": run_artifacts,
            "workflow_metrics": workflow_metrics,
            "database": db_snapshot,
            "deterministic_evaluation": evaluation,
            "live_execution": live_execution
            or {"status": "not_started", "reason": "not_staged"},
            "staging_gate": {
                "service_status_staging": service_result.get("status") == "staging",
                "one_staging_package": db_snapshot.get("staging_package_count") == 1,
                "visible_assert_and_round_trip": visible_structural_gate,
                "canonical_governance_stable_codecs": codec_quality_gate,
                "negative_route_specificity": route_specificity_gate,
                "query_fragment_route_invariance": route_stability_gate,
                "holdout_is_diagnostic_only": True,
                "passed": (
                    staged
                    and visible_structural_gate
                    and codec_quality_gate
                    and route_specificity_gate
                    and route_stability_gate
                ),
            },
            "benchmark_quality_gate": {
                "codec_quality": codec_quality_gate,
                "visible_structural": visible_structural_gate,
                "negative_route_specificity": route_specificity_gate,
                "query_fragment_route_invariance": route_stability_gate,
                "live_execution": live_execution_gate,
                "active_crawl_assessment": active_crawl_gate,
                "model_mcp_visibility": mcp_visibility_gate,
                "holdout_expansion_ready": evaluation.get("expansion_ready"),
                "passed": status == "ok",
            },
        }
    except Exception as exc:
        mcp_visibility = model_mcp_visibility_from_generation(recorder)
        payload = failed_real_evaluation_payload(recorder, exc)
        payload.update(
            {
                "seed": seed,
                "agent_reference": reference,
                "model_mcp_visibility": mcp_visibility,
                "notes": {"seed": notes_seed, "harvest": harvest_notes_once()},
            }
        )
        return payload
    finally:
        # Preserve apex-private candidate notes even when passive/model
        # execution exits early; approved knowledge is never mutated here.
        try:
            harvest_notes_once()
        except Exception:
            pass
        clear_proxy_endpoint_cache()
        db.close()
        engine.dispose()
        _clear_codebook_caches()


def _successful_named_tool_calls(
    metrics: Mapping[str, object],
    tool_name: str,
) -> int:
    counts = metrics.get("tool_name_counts")
    errors = metrics.get("tool_error_name_counts")
    count_map = counts if isinstance(counts, Mapping) else {}
    error_map = errors if isinstance(errors, Mapping) else {}

    def total(rows: Mapping[object, object]) -> int:
        return sum(
            int(value)
            for key, value in rows.items()
            if str(key) == tool_name or str(key).endswith(f"__{tool_name}")
            if isinstance(value, int) and not isinstance(value, bool) and value > 0
        )

    return max(0, total(count_map) - total(error_map))


def model_mcp_visibility_from_generation(
    recorder: GenerationRecorder,
) -> dict[str, object]:
    """Derive model-visible MCP proof from the one real autonomous session.

    The stdio preflight proves broker transport without a model.  This separate
    gate requires the production turn's telemetry to contain at least one
    actual named webarchiver call; it does not spend a second model session.
    """

    from webarchiver.site_ai.tool_catalog import BUILD_DIRECT_PATH_TOOL_NAMES

    raw_metrics: object = None
    if isinstance(recorder.result, Mapping):
        raw_metrics = recorder.result.get("agent")
    if not isinstance(raw_metrics, Mapping) and isinstance(recorder.error, Mapping):
        raw_metrics = recorder.error.get("transport_metrics")
    metrics = raw_metrics if isinstance(raw_metrics, Mapping) else {}
    raw_counts = metrics.get("tool_name_counts")
    raw_errors = metrics.get("tool_error_name_counts")
    counts = raw_counts if isinstance(raw_counts, Mapping) else {}
    errors = raw_errors if isinstance(raw_errors, Mapping) else {}

    def matching_total(rows: Mapping[object, object], name: str) -> int:
        return sum(
            int(value)
            for key, value in rows.items()
            if str(key) == name or str(key).endswith(f"__{name}")
            if isinstance(value, int)
            and not isinstance(value, bool)
            and value > 0
        )

    named_calls = {
        name: matching_total(counts, name)
        for name in BUILD_DIRECT_PATH_TOOL_NAMES
    }
    named_calls = {
        name: count for name, count in named_calls.items() if count > 0
    }
    named_errors = sum(
        matching_total(errors, name) for name in BUILD_DIRECT_PATH_TOOL_NAMES
    )
    call_count = sum(named_calls.values())
    boundary_violations = int(
        metrics.get("filesystem_boundary_violation_count") or 0
    )
    model_invoked = bool(
        recorder.model_invoked or telemetry_shows_model_invocation(metrics)
    )
    passed = bool(model_invoked and call_count > 0 and boundary_violations == 0)
    return {
        "profile": "webarchiver-model-mcp-visibility-v4",
        "status": "observed" if call_count > 0 else "not_observed",
        "passed": passed,
        "skipped": False,
        "reason": (
            "autonomous_turn_named_mcp_call_observed"
            if passed
            else "no_named_mcp_call_observed"
            if call_count == 0
            else "filesystem_boundary_violation"
        ),
        "model_invoked": model_invoked,
        "named_tool_call_count": call_count,
        "named_tool_error_count": named_errors,
        "named_tools": sorted(named_calls),
        "filesystem_boundary_violation_count": boundary_violations,
        "extra_model_session_count": 0,
        "session_policy": "single_autonomous_session",
    }


def _model_mcp_probe_diagnostics(metrics: Mapping[str, object]) -> dict[str, object]:
    """Classify probe progress without inferring why an upstream turn stalled.

    ``turn.started`` proves that the CLI dispatched a model turn, but it does
    not prove that the provider returned model output.  Keep those signals
    separate so a gateway stall is not reported as a model/tool refusal.
    """
    event_types = metrics.get("event_type_counts")
    event_types = event_types if isinstance(event_types, Mapping) else {}
    usage = metrics.get("usage")
    usage = usage if isinstance(usage, Mapping) else {}
    completed_item_count = int(metrics.get("completed_item_count") or 0)
    tool_call_count = int(metrics.get("tool_call_count") or 0)
    request_started = int(event_types.get("turn.started") or 0) > 0
    response_observed = bool(
        completed_item_count > 0
        or int(event_types.get("turn.completed") or 0) > 0
        or int(usage.get("input_tokens") or 0) > 0
        or int(usage.get("output_tokens") or 0) > 0
    )
    attempts = metrics.get("attempts")
    timed_out = bool(metrics.get("timed_out")) or (
        isinstance(attempts, list)
        and any(
            isinstance(attempt, Mapping) and attempt.get("timed_out") is True
            for attempt in attempts
        )
    )
    zero_progress_timeout = bool(
        timed_out
        and request_started
        and not response_observed
        and tool_call_count == 0
    )
    return {
        "request_started": request_started,
        "response_observed": response_observed,
        "zero_progress_timeout": zero_progress_timeout,
    }


def run_model_mcp_visibility_probe(
    paths: EvaluationPaths,
    *,
    apex_domain_id: int,
    apex_hostname: str,
) -> dict[str, object]:
    """Prove the model, not only the stdio server, sees the live MCP surface."""
    from webarchiver.ai.cli_runtime import site_ai_agent_env
    from webarchiver.site_ai.agent_codex import (
        cleanup_site_ai_codex_home,
        codex_agent_turn,
        prepare_site_ai_codex_runtime,
    )

    inherited = site_ai_agent_env()
    mcp_env = {
        "WEBARCHIVER_SITE_AI_MCP_APEX_ID": str(apex_domain_id),
        "WEBARCHIVER_SITE_AI_MCP_APEX_HOSTNAME": apex_hostname,
        "WEBARCHIVER_DATABASE_URL": inherited.get("WEBARCHIVER_DATABASE_URL", ""),
        "WEBARCHIVER_LOCAL_ARTIFACT_ROOT": str(paths.artifact_root),
        "WEBARCHIVER_SCRIPTS_ROOT": str(paths.scripts_root),
        "WEBARCHIVER_SITE_AI_LIVE_EXPLORE": "1",
        "WEBARCHIVER_PROXY_POOL_ENABLED": "true",
    }
    output_schema = control_envelope_schema()
    probe_artifacts = json.dumps(
        {
            "scripts": ["0.py"],
            "codecs": ["0.codec.html"],
            "router": "router.py",
            "supersedes": {},
            "plans": {},
            "live_checks": [
                {
                    "url": f"https://{apex_hostname}/",
                    "page_type": "mcp_visibility_probe",
                    "page_role": "other",
                    "crawler": "0.py",
                    "source_capture_ids": [1],
                    "record_types": ["probe"],
                    "required_fields": ["title"],
                    "reason": "transport-only visibility probe",
                }
            ],
            "knowledge": {
                "no_candidate_reason": "transport-only visibility probe"
            },
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    initial_prompt = (
        "After the required brief commentary update, the first tool action must be one real "
        "invocation of mcp__webarchiver__list_fetch_routes with {}. Invoke no other tool, and do "
        "not emit the final envelope, infer availability, or claim a result before its response. "
        "After the response, return action=finish, reason='tool response observed', and "
        "payload_json exactly equal to this JSON string: "
        + json.dumps(probe_artifacts, ensure_ascii=False)
    )

    def invoke_probe(
        *,
        label: str,
        prompt: str,
        timeout_seconds: float,
    ) -> dict[str, object]:
        runtime: dict[str, Path] | None = None
        try:
            runtime = prepare_site_ai_codex_runtime()
            result = codex_agent_turn(
                phase="build",
                sandbox="read-only",
                cwd=runtime["workspace"],
                resume_session=None,
                prompt=prompt,
                output_schema=output_schema,
                mcp_env=mcp_env,
                timeout=timeout_seconds,
                codex_home=runtime["codex_home"],
                anonymous_cli_runtime=True,
            )
        except Exception as exc:
            raw_metrics = getattr(exc, "metrics", None)
            metrics = dict(raw_metrics) if isinstance(raw_metrics, Mapping) else {}
            diagnostics = _model_mcp_probe_diagnostics(metrics)
            return {
                "label": label,
                "status": "error",
                "fresh_session": True,
                "timeout_seconds": timeout_seconds,
                "model_invoked": telemetry_shows_model_invocation(metrics),
                "successful_tool_calls": _successful_named_tool_calls(
                    metrics,
                    "list_fetch_routes",
                ),
                "tool_call_count": int(metrics.get("tool_call_count") or 0),
                **diagnostics,
                "filesystem_boundary_violation_count": int(
                    metrics.get("filesystem_boundary_violation_count") or 0
                ),
                "tool_name_counts": json_safe(metrics.get("tool_name_counts") or {}),
                "tool_error_name_counts": json_safe(
                    metrics.get("tool_error_name_counts") or {}
                ),
                "error_kind": type(exc).__name__,
                "message": str(exc)[:500],
                "metrics": json_safe(metrics),
            }
        finally:
            if runtime is not None:
                cleanup_site_ai_codex_home(runtime["codex_home"])
        metrics = dict(result.metrics)
        diagnostics = _model_mcp_probe_diagnostics(metrics)
        return {
            "label": label,
            "status": "returned",
            "fresh_session": True,
            "timeout_seconds": timeout_seconds,
            "model_invoked": telemetry_shows_model_invocation(metrics),
            "successful_tool_calls": _successful_named_tool_calls(
                metrics,
                "list_fetch_routes",
            ),
            "tool_call_count": int(metrics.get("tool_call_count") or 0),
            **diagnostics,
            "filesystem_boundary_violation_count": int(
                metrics.get("filesystem_boundary_violation_count") or 0
            ),
            "tool_name_counts": json_safe(metrics.get("tool_name_counts") or {}),
            "tool_error_name_counts": json_safe(
                metrics.get("tool_error_name_counts") or {}
            ),
            "reason": result.envelope.reason[:300],
            "metrics": json_safe(metrics),
        }

    probe_attempts = [
        invoke_probe(
            label="initial",
            prompt=initial_prompt,
            timeout_seconds=MODEL_MCP_PROBE_TIMEOUT_SECONDS,
        )
    ]
    successful_calls = sum(
        int(attempt.get("successful_tool_calls") or 0)
        for attempt in probe_attempts
    )
    tool_call_count = sum(
        int(attempt.get("tool_call_count") or 0)
        for attempt in probe_attempts
    )
    passed = successful_calls == 1 and tool_call_count == 1
    selected = probe_attempts[-1]
    if passed:
        failure_kind = None
    elif selected.get("zero_progress_timeout") is True:
        failure_kind = "provider_zero_progress_timeout"
    elif (
        int(selected.get("tool_call_count") or 0) == 0
        and selected.get("response_observed") is True
    ):
        failure_kind = "response_without_tool_call"
    elif int(selected.get("tool_call_count") or 0) > 0 and int(
        selected.get("successful_tool_calls") or 0
    ) == 0:
        failure_kind = "expected_tool_call_failed"
    elif selected.get("status") == "error":
        failure_kind = "probe_error"
    elif tool_call_count != 1:
        failure_kind = "unexpected_tool_call_count"
    else:
        failure_kind = "probe_error"

    tool_name_counts: Counter[str] = Counter()
    tool_error_name_counts: Counter[str] = Counter()
    for attempt in probe_attempts:
        names = attempt.get("tool_name_counts")
        errors = attempt.get("tool_error_name_counts")
        if isinstance(names, Mapping):
            tool_name_counts.update(
                {
                    str(name): int(count)
                    for name, count in names.items()
                    if isinstance(count, int) and not isinstance(count, bool)
                }
            )
        if isinstance(errors, Mapping):
            tool_error_name_counts.update(
                {
                    str(name): int(count)
                    for name, count in errors.items()
                    if isinstance(count, int) and not isinstance(count, bool)
                }
            )

    return {
        "profile": "webarchiver-model-mcp-visibility-v2",
        "status": "ok" if passed else "failed",
        "passed": passed,
        "timeout_seconds": MODEL_MCP_PROBE_TIMEOUT_SECONDS,
        "probe_attempt_count": 1,
        "model_invoked": any(
            attempt.get("model_invoked") is True for attempt in probe_attempts
        ),
        "successful_tool_calls": successful_calls,
        "tool_call_count": tool_call_count,
        "request_started": any(
            attempt.get("request_started") is True for attempt in probe_attempts
        ),
        "response_observed": any(
            attempt.get("response_observed") is True for attempt in probe_attempts
        ),
        "zero_progress_timeout": any(
            attempt.get("zero_progress_timeout") is True for attempt in probe_attempts
        ),
        "gate_evidence": "telemetry_exact_tool_call" if passed else "none",
        "text_claims_satisfy_gate": False,
        **({"failure_kind": failure_kind} if failure_kind else {}),
        "tool_name_counts": dict(sorted(tool_name_counts.items())),
        "tool_error_name_counts": dict(sorted(tool_error_name_counts.items())),
        **({"reason": str(selected.get("reason") or "")[:300]} if selected.get("reason") else {}),
        **({"error_kind": selected["error_kind"]} if selected.get("error_kind") else {}),
        **({"message": selected["message"]} if selected.get("message") else {}),
        "metrics": selected.get("metrics") or {},
        "probe_attempts": probe_attempts,
    }


def live_exploration_summary(db: Any, *, apex_hostname: str) -> dict[str, object]:
    """Bounded audit of what the exploring agent actually fetched and stored."""
    from webarchiver.db.models import ApexDomain, ContentTypeCode, FullDomain, GetCapture, GetUrl

    apex = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex_hostname).one()
    live_ids = {
        int(item)
        for item in (apex.notes_json or {}).get("site_ai_live_capture_ids", [])
        if isinstance(item, int) and not isinstance(item, bool)
    }
    query = (
        db.query(GetCapture, GetUrl, ContentTypeCode.name)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .outerjoin(ContentTypeCode, ContentTypeCode.id == GetCapture.content_type_code)
        .filter(GetCapture.is_deleted.is_(False))
    )
    if live_ids:
        query = query.filter(GetCapture.id.in_(sorted(live_ids)))
    else:
        query = query.filter(FullDomain.apex_domain_id == apex.id)
    rows = query.order_by(GetCapture.id.asc()).all()
    content_types: Counter[str] = Counter()
    statuses: Counter[str] = Counter()
    fetches = []
    for capture, url, content_type in rows:
        kind = str(content_type or "unknown").split(";")[0].strip()
        content_types[kind] += 1
        raw_status = capture.status.value if hasattr(capture.status, "value") else capture.status
        statuses[str(raw_status)] += 1
        fetches.append(
            {
                "capture_id": int(capture.id),
                "url": str(url.original_url)[:220],
                "http_status": capture.http_status,
                "content_type": kind[:60],
                "started_at": capture.started_at.isoformat() if capture.started_at else None,
                "finished_at": capture.finished_at.isoformat() if capture.finished_at else None,
            }
        )
    return {
        "fetch_count": len(fetches),
        "content_type_counts": dict(sorted(content_types.items())),
        "status_counts": dict(sorted(statuses.items())),
        "fetches": fetches[:60],
    }


def _lookup_record_field(record: Mapping[str, object], path: str) -> object:
    exact = str(path)
    if exact in record:
        return record[exact]
    current: object = record
    for part in exact.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return None
        current = current[part]
    return current


def _looks_like_metadata_primary_field(field: str) -> bool:
    parts = [part for part in re.split(r"[._-]+", str(field).strip().casefold()) if part]
    if not parts:
        return True
    return (
        parts[-1] in _PRIMARY_METADATA_FIELD_LEAVES
        or bool(set(parts[:-1]) & _PRIMARY_METADATA_FIELD_PREFIXES)
    )


def _record_field_present(value: object) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, set, dict)):
        return bool(value)
    return True


_UNRESERVED_URL_ASCII = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
)


def _normalize_percent_encoded_path(value: str) -> str | None:
    """Normalize Unicode/unreserved escapes without decoding reserved path bytes.

    A full ``unquote`` would incorrectly merge ``%2F`` with a literal slash.
    This narrower normalization still makes a Unicode URL equivalent to its
    UTF-8 percent-encoded spelling, which is the representation difference the
    generated manifests and stored URL rows commonly expose.
    """

    out: list[str] = []
    index = 0
    while index < len(value):
        char = value[index]
        if char != "%":
            out.append(char)
            index += 1
            continue
        encoded = bytearray()
        while (
            index + 2 < len(value)
            and value[index] == "%"
            and re.fullmatch(r"[0-9A-Fa-f]{2}", value[index + 1 : index + 3])
        ):
            encoded.append(int(value[index + 1 : index + 3], 16))
            index += 3
        if not encoded:
            return None
        try:
            decoded = bytes(encoded).decode("utf-8")
        except UnicodeDecodeError:
            out.extend(f"%{byte:02X}" for byte in encoded)
            continue
        for decoded_char in decoded:
            if decoded_char in _UNRESERVED_URL_ASCII or ord(decoded_char) > 127:
                out.append(decoded_char)
            else:
                out.extend(
                    f"%{byte:02X}" for byte in decoded_char.encode("utf-8")
                )
    return unicodedata.normalize("NFC", "".join(out))


def _canonical_http_url(value: object) -> tuple[object, ...] | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = urlsplit(text)
        port = parsed.port
    except ValueError:
        return None
    scheme = parsed.scheme.casefold()
    hostname = parsed.hostname
    if scheme not in {"http", "https"} or not hostname:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    try:
        normalized_host = hostname.casefold().encode("idna").decode("ascii")
    except UnicodeError:
        return None
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    path = _normalize_percent_encoded_path(parsed.path or "/")
    if path is None:
        return None
    try:
        query = tuple(
            (
                unicodedata.normalize("NFC", key),
                unicodedata.normalize("NFC", item),
            )
            for key, item in parse_qsl(
                parsed.query,
                keep_blank_values=True,
                strict_parsing=False,
            )
        )
    except ValueError:
        return None
    return scheme, normalized_host, port, path, query


def _urls_equivalent(left: object, right: object) -> bool:
    left_key = _canonical_http_url(left)
    right_key = _canonical_http_url(right)
    return left_key is not None and left_key == right_key


def _absolute_http_url(value: object) -> str | None:
    text = str(value or "").strip()
    return text if _canonical_http_url(text) is not None else None


def _capture_evidence_rows(
    db: Any,
    *,
    capture_ids: Iterable[int] = (),
    artifact_ids: Iterable[int] = (),
    url: str | None = None,
) -> list[tuple[Any, Any, int | None, str | None]]:
    """Resolve captures with URL, apex and content-type provenance."""
    from sqlalchemy import or_

    from webarchiver.db.models import ContentTypeCode, FullDomain, GetCapture, GetUrl

    wanted_captures = {int(item) for item in capture_ids}
    wanted_artifacts = {int(item) for item in artifact_ids}
    query = (
        db.query(
            GetCapture,
            GetUrl,
            FullDomain.apex_domain_id,
            ContentTypeCode.name,
        )
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .outerjoin(ContentTypeCode, ContentTypeCode.id == GetCapture.content_type_code)
    )
    predicates = []
    if wanted_captures:
        predicates.append(GetCapture.id.in_(sorted(wanted_captures)))
    if wanted_artifacts:
        predicates.append(GetCapture.artifact_id.in_(sorted(wanted_artifacts)))
    if url is not None:
        predicates.append(GetUrl.original_url == str(url))
    if predicates:
        query = query.filter(or_(*predicates))
    rows: list[tuple[Any, Any, int | None, str | None]] = []
    for row in query.all():
        capture, url_row = row[0], row[1]
        apex_domain_id = row[2] if len(row) >= 4 else None
        content_type = row[3] if len(row) >= 4 else row[2] if len(row) >= 3 else None
        capture_id = int(capture.id)
        artifact_id = getattr(capture, "artifact_id", None)
        if (wanted_captures or wanted_artifacts or url is not None) and not (
            capture_id in wanted_captures
            or (isinstance(artifact_id, int) and artifact_id in wanted_artifacts)
            or (url is not None and str(getattr(url_row, "original_url", "")) == str(url))
        ):
            continue
        rows.append(
            (
                capture,
                url_row,
                int(apex_domain_id) if isinstance(apex_domain_id, int) else None,
                str(content_type) if content_type else None,
            )
        )
    return rows


def _apex_url_ids(db: Any, *, apex_domain_id: int) -> set[int]:
    """Return non-deleted GET URL ids currently owned by one apex."""

    from webarchiver.db.models import FullDomain, GetUrl

    return {
        int(row.id)
        for row in (
            db.query(GetUrl)
            .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
            .filter(
                FullDomain.apex_domain_id == int(apex_domain_id),
                GetUrl.is_deleted.is_(False),
            )
            .all()
        )
        if isinstance(getattr(row, "id", None), int)
    }


def _capture_succeeded(capture: Any) -> bool:
    status = str(getattr(capture, "status", "") or "").casefold()
    if "." in status:
        status = status.rsplit(".", 1)[-1]
    http_status = getattr(capture, "http_status", None)
    return (
        not bool(getattr(capture, "is_deleted", False))
        and status == "completed"
        and isinstance(http_status, int)
        and 200 <= http_status < 300
        and isinstance(getattr(capture, "artifact_id", None), int)
    )


def _media_reference_ids(value: object) -> tuple[set[int], set[int]]:
    artifact_ids: set[int] = set()
    capture_ids: set[int] = set()

    def visit(item: object) -> None:
        if isinstance(item, Mapping):
            if str(item.get("kind") or "") == "site_ai_useful_artifact":
                return
            for key, child in item.items():
                label = str(key)
                if label == "useful_payload":
                    continue
                if (
                    label in {"artifact_id", "response_artifact_id"}
                    and isinstance(child, int)
                    and not isinstance(child, bool)
                    and child > 0
                ):
                    artifact_ids.add(int(child))
                elif (
                    label == "capture_id"
                    and isinstance(child, int)
                    and not isinstance(child, bool)
                    and child > 0
                ):
                    capture_ids.add(int(child))
                else:
                    visit(child)
        elif isinstance(item, (list, tuple, set)):
            for child in item:
                visit(child)

    visit(value)
    return artifact_ids, capture_ids


def _looks_like_html(data: bytes) -> bool:
    prefix = data[:4096].lstrip().lower()
    return any(
        marker in prefix
        for marker in (
            b"<!doctype html",
            b"<html",
            b"<head",
            b"<body",
            b"<script",
            b"<div",
        )
    )


def _looks_like_media_bytes(data: bytes) -> bool:
    return _detected_media_content_type(data) is not None


def _detected_media_content_type(data: bytes) -> str | None:
    prefix = data[:32]
    if prefix.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if prefix.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if prefix.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if prefix.startswith((b"II*\x00", b"MM\x00*")):
        return "image/tiff"
    if prefix.startswith(b"%PDF-"):
        return "application/pdf"
    if prefix.startswith(b"OggS"):
        return "application/ogg"
    if prefix.startswith(b"ID3"):
        return "audio/mpeg"
    if prefix.startswith(b"fLaC"):
        return "audio/flac"
    if prefix.startswith(b"RIFF") and len(prefix) >= 12:
        if prefix[8:12] == b"WEBP":
            return "image/webp"
        if prefix[8:12] == b"WAVE":
            return "audio/wav"
    if len(prefix) >= 12:
        brand = prefix[4:12]
        if brand == b"ftypavif":
            return "image/avif"
        if brand in {b"ftypheic", b"ftypheif", b"ftypmif1"}:
            return "image/heif"
    return None


def _is_media_content_type(content_type: str | None) -> bool:
    essence = str(content_type or "").split(";", 1)[0].strip().casefold()
    return essence.startswith(("image/", "audio/", "video/", "font/")) or essence in {
        "application/pdf",
        "application/ogg",
    }


def _normalized_media_content_type(content_type: object) -> str:
    essence = str(content_type or "").split(";", 1)[0].strip().casefold()
    return {
        "image/jpg": "image/jpeg",
        "audio/x-wav": "audio/wav",
        "application/x-pdf": "application/pdf",
    }.get(essence, essence)


def _media_content_types_compatible(expected: object, actual: object) -> bool:
    expected_essence = _normalized_media_content_type(expected)
    actual_essence = _normalized_media_content_type(actual)
    if not expected_essence or not actual_essence:
        return True
    return expected_essence == actual_essence


def _artifact_for_id(db: Any, artifact_id: int) -> Any | None:
    from webarchiver.db.models import Artifact

    getter = getattr(db, "get", None)
    artifact = getter(Artifact, int(artifact_id)) if callable(getter) else None
    if artifact is None:
        artifact = (
            db.query(Artifact)
            .filter(Artifact.id == int(artifact_id), Artifact.is_deleted.is_(False))
            .one_or_none()
        )
    if artifact is None or bool(getattr(artifact, "is_deleted", False)):
        return None
    return artifact


def _media_group_key(value: object) -> str:
    """Return a separator-insensitive key for one media field/ref group."""

    text = unicodedata.normalize("NFC", str(value or "").strip().casefold())
    text = re.sub(r"[.\s-]+", "_", text)
    text = re.sub(r"_+", "_", text).strip("_")
    return text


def _media_field_kind(field: object) -> str:
    """Classify a declared media field without making site-specific guesses."""

    normalized = _media_group_key(field)
    if normalized.endswith("_response_artifact_id") or normalized.endswith(
        "_artifact_id"
    ):
        return "artifact"
    if normalized.endswith("_capture_id"):
        return "capture"
    if normalized.endswith("_content_type") or normalized.endswith(
        ("_mime_type", "_mime")
    ):
        return "content_type"
    if normalized.endswith(("_media_url", "_url", "_href")) or normalized in {
        "url",
        "href",
    }:
        return "url"
    return "value"


def _media_field_group(field: object) -> str:
    normalized = _media_group_key(field)
    for suffix in (
        "_response_artifact_id",
        "_artifact_id",
        "_capture_id",
        "_content_type",
        "_mime_type",
        "_mime",
        "_media_url",
        "_url",
        "_href",
    ):
        if normalized.endswith(suffix):
            normalized = normalized[: -len(suffix)].strip("_")
            break
    return normalized or "__default__"


def _media_groups_match(left: object, right: object) -> bool:
    left_key = _media_group_key(left)
    right_key = _media_group_key(right)
    return not left_key or not right_key or left_key == right_key


def _capture_row_urls(row: tuple[Any, Any, int | None, str | None]) -> tuple[str, ...]:
    capture, url_row = row[0], row[1]
    values: list[str] = []
    for value in (
        getattr(capture, "final_url", None),
        getattr(url_row, "original_url", None),
    ):
        text = str(value or "").strip()
        if _absolute_http_url(text) and text not in values:
            values.append(text)
    return tuple(values)


def _media_entry_declared_url(entry: Mapping[str, object]) -> str | None:
    # source_url is the store_artifact binding used by authored artwork packages
    # (image_urls entries + artifact_refs); treat it as a first-class media URL.
    for key in ("url", "media_url", "href", "source_url"):
        value = entry.get(key)
        if isinstance(value, str) and _absolute_http_url(value):
            return value.strip()
    return None


def _media_artifact_bytes_status(
    db: Any,
    artifact_id: int,
    *,
    storage: Any,
    declared_content_type: str | None,
    capture_content_type: str | None,
) -> tuple[Any | None, dict[str, object]]:
    """Load one artifact and record conservative binary/MIME evidence."""

    artifact = _artifact_for_id(db, artifact_id)
    if artifact is None:
        return None, {
            "artifact_id": int(artifact_id),
            "bytes_valid": False,
            "mime_valid": False,
            "binary_valid": False,
        }
    try:
        data = storage.get_bytes(artifact.storage_path)
    except (AttributeError, FileNotFoundError, OSError, TypeError):
        data = b""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        data = b""
    payload = bytes(data)
    bytes_valid = bool(payload) and not _looks_like_html(payload)
    detected_content_type = (
        _detected_media_content_type(payload) if bytes_valid else None
    )
    signature_valid = detected_content_type is not None
    content_types = tuple(
        item
        for item in (declared_content_type, capture_content_type)
        if isinstance(item, str) and item.strip()
    )
    declared_essence = (
        _normalized_media_content_type(declared_content_type)
        if declared_content_type
        else None
    )
    capture_essence = (
        _normalized_media_content_type(capture_content_type)
        if capture_content_type
        else None
    )
    mime_valid = bool(
        (declared_essence and _is_media_content_type(declared_essence))
        or (capture_essence and _is_media_content_type(capture_essence))
    )
    declared_valid = not declared_essence or _is_media_content_type(
        declared_essence
    )
    declared_capture_match = not (
        declared_essence
        and capture_essence
        and not _media_content_types_compatible(declared_essence, capture_essence)
    )
    declared_signature_match = not (
        declared_essence
        and detected_content_type
        and not _media_content_types_compatible(declared_essence, detected_content_type)
    )
    # A direct store_artifact() reference has no authoritative MIME row, so a
    # recognized signature is mandatory.  A capture-backed unit may also rely
    # on its database content type, but never on the record/ref's self-reported
    # MIME alone.
    provenance_valid = (
        signature_valid
        if capture_content_type is None
        else signature_valid or _is_media_content_type(capture_content_type)
    )
    binary_valid = bool(
        bytes_valid
        and provenance_valid
        and declared_valid
        and declared_capture_match
        and declared_signature_match
    )
    return artifact, {
        "artifact_id": int(artifact_id),
        "bytes_valid": bytes_valid,
        "signature_valid": signature_valid,
        "mime_valid": mime_valid,
        "binary_valid": binary_valid,
        "detected_content_type": detected_content_type,
        "declared_content_type": declared_content_type,
        "capture_content_type": capture_content_type,
        "content_type": declared_content_type or capture_content_type,
    }


def _resolve_media_reference_entry(
    db: Any,
    value: object,
    *,
    storage: Any,
    apex_domain_id: int | None = None,
    allowed_capture_ids: set[int] | None = None,
) -> dict[str, object] | None:
    """Resolve one artifact reference into a provenance-bound media unit.

    A capture reference is authoritative: it must be successful, same-apex,
    and in the current check's allowed capture set.  An artifact-only
    reference is treated as a direct ``store_artifact`` result only when no
    GET capture row exists for that artifact; this prevents borrowing an
    artifact owned by another live check while preserving direct-store use.
    """

    artifact_ids, capture_ids = _media_reference_ids(value)
    if not artifact_ids and not capture_ids:
        return None
    if len(artifact_ids) > 1 or len(capture_ids) > 1:
        return None
    explicit_artifact_id = next(iter(artifact_ids), None)
    explicit_capture_id = next(iter(capture_ids), None)
    if isinstance(explicit_artifact_id, bool) or isinstance(explicit_capture_id, bool):
        return None
    capture_rows = _capture_evidence_rows(
        db,
        capture_ids={explicit_capture_id} if explicit_capture_id is not None else (),
        artifact_ids={explicit_artifact_id} if explicit_artifact_id is not None else (),
    )
    declared_content_type = (
        str(value.get("content_type")).strip()
        if isinstance(value, Mapping) and isinstance(value.get("content_type"), str)
        else None
    )
    declared_url = (
        _media_entry_declared_url(value)
        if isinstance(value, Mapping)
        else None
    )

    chosen_row: tuple[Any, Any, int | None, str | None] | None = None
    resolved_capture_id: int | None = None
    resolved_artifact_id: int | None = None
    provenance = "direct"
    if explicit_capture_id is not None:
        matching = [
            row
            for row in capture_rows
            if int(getattr(row[0], "id", 0) or 0) == int(explicit_capture_id)
        ]
        if len(matching) != 1:
            return None
        candidate = matching[0]
        capture = candidate[0]
        if not _capture_succeeded(capture):
            return None
        if apex_domain_id is not None and candidate[2] != int(apex_domain_id):
            return None
        if (
            allowed_capture_ids is not None
            and int(explicit_capture_id) not in allowed_capture_ids
        ):
            return None
        candidate_artifact_id = getattr(capture, "artifact_id", None)
        if (
            not isinstance(candidate_artifact_id, int)
            or isinstance(candidate_artifact_id, bool)
            or candidate_artifact_id <= 0
        ):
            return None
        if (
            explicit_artifact_id is not None
            and int(explicit_artifact_id) != int(candidate_artifact_id)
        ):
            return None
        chosen_row = candidate
        resolved_capture_id = int(explicit_capture_id)
        resolved_artifact_id = int(candidate_artifact_id)
        provenance = "capture"
    elif explicit_artifact_id is not None:
        artifact_rows = [
            row
            for row in capture_rows
            if int(getattr(row[0], "artifact_id", 0) or 0)
            == int(explicit_artifact_id)
        ]
        if artifact_rows:
            valid_rows = [
                row
                for row in artifact_rows
                if _capture_succeeded(row[0])
                and (
                    apex_domain_id is None
                    or row[2] == int(apex_domain_id)
                )
                and (
                    allowed_capture_ids is None
                    or int(row[0].id) in allowed_capture_ids
                )
            ]
            if not valid_rows:
                return None
            if declared_url:
                matching_url_rows = [
                    row
                    for row in valid_rows
                    if any(
                        _urls_equivalent(declared_url, candidate_url)
                        for candidate_url in _capture_row_urls(row)
                    )
                ]
                if not matching_url_rows:
                    return None
                valid_rows = matching_url_rows
            chosen_row = valid_rows[0]
            resolved_capture_id = int(chosen_row[0].id)
            resolved_artifact_id = int(explicit_artifact_id)
            provenance = "capture"
        else:
            # No capture row at all is the only unambiguous direct-store case.
            resolved_artifact_id = int(explicit_artifact_id)
    if resolved_artifact_id is None or resolved_artifact_id <= 0:
        return None
    capture_content_type = (
        chosen_row[3]
        if chosen_row is not None and isinstance(chosen_row[3], str)
        else None
    )
    resolved_url = declared_url
    if resolved_url is None and chosen_row is not None:
        row_urls = _capture_row_urls(chosen_row)
        resolved_url = row_urls[0] if row_urls else None
    _artifact, binary = _media_artifact_bytes_status(
        db,
        resolved_artifact_id,
        storage=storage,
        declared_content_type=declared_content_type,
        capture_content_type=capture_content_type,
    )
    if not binary.get("binary_valid"):
        return None
    unit: dict[str, object] = {
        **binary,
        "artifact_id": int(resolved_artifact_id),
        "capture_id": resolved_capture_id,
        "url": resolved_url,
        "provenance": provenance,
    }
    if isinstance(value, Mapping):
        group = value.get("_ref_group")
        if group:
            unit["_ref_group"] = _media_group_key(group)
    return unit


def _valid_media_artifact_ref(
    db: Any,
    value: object,
    *,
    storage: Any,
    apex_domain_id: int | None = None,
    allowed_capture_ids: set[int] | None = None,
) -> bool:
    """Compatibility boolean wrapper around resolved media-unit validation."""

    return (
        _resolve_media_reference_entry(
            db,
            value,
            storage=storage,
            apex_domain_id=apex_domain_id,
            allowed_capture_ids=allowed_capture_ids,
        )
        is not None
    )


def _iter_media_urls(value: object) -> list[str]:
    urls: list[str] = []

    def visit(item: object) -> None:
        if isinstance(item, str) and _absolute_http_url(item):
            if item not in urls:
                urls.append(item)
        elif isinstance(item, Mapping):
            for child in item.values():
                visit(child)
        elif isinstance(item, (list, tuple, set)):
            for child in item:
                visit(child)

    visit(value)
    return urls


def _media_artifact_ids(value: object) -> set[int]:
    artifact_ids, capture_ids = _media_reference_ids(value)
    _ = capture_ids
    return artifact_ids


def _media_claim_ids(
    value: object,
    *,
    kind: str,
    allow_scalar: bool = False,
) -> set[int]:
    """Read explicit artifact/capture ids from one declared record field."""

    ids: set[int] = set()

    def visit(item: object) -> None:
        if (
            allow_scalar
            and kind == "artifact"
            and isinstance(item, int)
            and not isinstance(item, bool)
        ):
            if item > 0:
                ids.add(int(item))
            return
        if (
            allow_scalar
            and kind == "capture"
            and isinstance(item, int)
            and not isinstance(item, bool)
        ):
            if item > 0:
                ids.add(int(item))
            return
        if isinstance(item, Mapping):
            for key, child in item.items():
                label = str(key).casefold()
                if kind == "artifact" and label in {"artifact_id", "response_artifact_id"}:
                    if isinstance(child, int) and not isinstance(child, bool) and child > 0:
                        ids.add(int(child))
                elif kind == "capture" and label == "capture_id":
                    if isinstance(child, int) and not isinstance(child, bool) and child > 0:
                        ids.add(int(child))
                elif label not in {"useful_payload"}:
                    visit(child)
        elif isinstance(item, (list, tuple, set)):
            for child in item:
                visit(child)

    visit(value)
    return ids


def _media_claim_content_types(
    value: object,
    *,
    allow_scalar: bool = False,
) -> list[str]:
    content_types: list[str] = []

    def add(item: object) -> None:
        if isinstance(item, str) and item.strip() and item.strip() not in content_types:
            content_types.append(item.strip())

    def visit(item: object) -> None:
        if isinstance(item, str) and allow_scalar:
            add(item)
        elif isinstance(item, Mapping):
            for key, child in item.items():
                if str(key).casefold() in {"content_type", "mime", "mime_type"}:
                    add(child)
                elif str(key) != "useful_payload":
                    visit(child)
        elif isinstance(item, (list, tuple, set)):
            for child in item:
                visit(child)

    visit(value)
    return content_types


def _media_sibling_urls(
    record: Mapping[str, object],
    field: str,
    *,
    group: str,
) -> list[str]:
    """Find a URL sibling for an artifact/capture/content-type field.

    The relation is structural (the same stem with a ``_url`` leaf), not a
    site-specific field name.  A second pass over flat record keys handles
    equivalent dotted/underscored schema spellings.
    """

    if _media_field_kind(field) == "url":
        return []
    raw = str(field)
    normalized = _media_group_key(raw)
    candidates: list[str] = []
    for suffix in (
        "_response_artifact_id",
        "_artifact_id",
        "_capture_id",
        "_content_type",
        "_mime_type",
        "_mime",
    ):
        if normalized.endswith(suffix):
            base = normalized[: -len(suffix)].strip("_")
            if base:
                candidates.extend((f"{base}_url", f"{base}.url"))
            break
    urls: list[str] = []
    for candidate in candidates:
        for url in _iter_media_urls(_lookup_record_field(record, candidate)):
            if url not in urls:
                urls.append(url)
    for key, value in record.items():
        if _media_field_kind(key) != "url":
            continue
        if not _media_groups_match(group, _media_field_group(key)):
            continue
        for url in _iter_media_urls(value):
            if url not in urls:
                urls.append(url)
    return urls


def _unique_media_urls(values: Iterable[object]) -> list[str]:
    urls: list[str] = []
    seen: set[tuple[object, ...]] = set()
    for value in values:
        text = _absolute_http_url(value)
        if text is None:
            continue
        key = _canonical_http_url(text)
        if key is None or key in seen:
            continue
        seen.add(key)
        urls.append(text)
    return urls


def _media_unit_group(unit: Mapping[str, object]) -> str:
    return _media_group_key(unit.get("_ref_group"))


def _media_unit_matches_group(unit: Mapping[str, object], group: str) -> bool:
    return _media_groups_match(group, _media_unit_group(unit))


def _media_coverage_for_record(
    db: Any,
    row: Any,
    *,
    media_fields: Sequence[str],
    storage: Any | None,
    apex_domain_id: int | None,
    allowed_capture_ids: set[int] | None,
) -> dict[str, object]:
    """Check every declared media leaf against resolved, distinct binaries."""

    record = row.record_json or {}
    refs = row.artifact_refs_json or {}
    # Resolve from artifact_refs and from declared media field values. Authored
    # packages often bind store_artifact results as list entries on image_urls
    # (with artifact_id + url) while also recording parallel artifact_refs under
    # page keys (image_0). Field values are the contract the live check names.
    ref_entries = list(_media_reference_entries(refs))
    field_entries: list[dict[str, object]] = []
    for raw_field in media_fields:
        field = str(raw_field)
        value = _lookup_record_field(record, field)
        group = _media_field_group(field)
        for entry in _media_reference_entries(value):
            if not entry.get("_ref_group"):
                entry = {**entry, "_ref_group": group}
            field_entries.append(entry)
    units: list[dict[str, object]] = []
    if storage is not None:
        for entry in [*ref_entries, *field_entries]:
            resolved = _resolve_media_reference_entry(
                db,
                entry,
                storage=storage,
                apex_domain_id=apex_domain_id,
                allowed_capture_ids=allowed_capture_ids,
            )
            if resolved is not None:
                units.append(resolved)
    # Keep duplicate refs for diagnostics/group matching, but do not let the
    # same physical unit be counted as two distinct URL units.
    deduped_units: list[dict[str, object]] = []
    seen_units: set[tuple[object, ...]] = set()
    for unit in units:
        url_key = _canonical_http_url(unit.get("url"))
        key = (
            int(unit.get("artifact_id") or 0),
            int(unit.get("capture_id") or 0),
            url_key,
            _media_unit_group(unit),
        )
        if key in seen_units:
            continue
        seen_units.add(key)
        deduped_units.append(unit)
    units = deduped_units

    missing_fields: list[str] = []
    missing_binaries: list[str] = []
    duplicate_artifacts: list[str] = []
    claims: list[dict[str, object]] = []
    field_details: list[dict[str, object]] = []
    for raw_field in media_fields:
        field = str(raw_field)
        value = _lookup_record_field(record, field)
        kind = _media_field_kind(field)
        group = _media_field_group(field)
        urls = _iter_media_urls(value)
        urls.extend(_media_sibling_urls(record, field, group=group))
        urls = _unique_media_urls(urls)
        artifact_ids = _media_claim_ids(
            value,
            kind="artifact",
            allow_scalar=kind == "artifact",
        )
        capture_ids = _media_claim_ids(
            value,
            kind="capture",
            allow_scalar=kind == "capture",
        )
        if kind == "artifact" and isinstance(value, int) and not isinstance(value, bool):
            artifact_ids = {int(value)} if value > 0 else set()
        if kind == "capture" and isinstance(value, int) and not isinstance(value, bool):
            capture_ids = {int(value)} if value > 0 else set()
        content_types = _media_claim_content_types(
            value,
            allow_scalar=kind == "content_type",
        )
        present = _record_field_present(value)
        if not present or (kind == "artifact" and not artifact_ids) or (
            kind == "capture" and not capture_ids
        ):
            missing_fields.append(field)
        claim = {
            "field": field,
            "kind": kind,
            "group": group,
            "urls": urls,
            "artifact_ids": sorted(artifact_ids),
            "capture_ids": sorted(capture_ids),
            "content_types": content_types,
            "covered": False,
        }
        claims.append(claim)
        field_details.append(dict(claim))

    declared_content_types_by_group: dict[str, set[str]] = {}
    for claim in claims:
        for content_type in claim["content_types"]:
            declared_content_types_by_group.setdefault(
                str(claim["group"]),
                set(),
            ).add(str(content_type))
    for unit in units:
        group = _media_unit_group(unit)
        declared = declared_content_types_by_group.get(group, set())
        if declared and not any(
            _is_media_content_type(item)
            and (
                not unit.get("content_type")
                or _media_content_types_compatible(item, unit.get("content_type"))
            )
            for item in declared
        ):
            unit["binary_valid"] = False

    # A URL may be declared as a sibling of artifact_id/content_type.  For an
    # id-only declaration, include the resolved unit URL as an implicit URL so
    # that a missing/ambiguous gallery cannot pass silently.
    implicit_urls: list[tuple[str, str]] = []
    for claim in claims:
        ids = {*claim["artifact_ids"], *claim["capture_ids"]}
        if not ids:
            continue
        group = str(claim["group"])
        for unit in units:
            if not _media_unit_matches_group(unit, group):
                continue
            if int(unit.get("artifact_id") or 0) not in {
                int(item) for item in claim["artifact_ids"]
            } and int(unit.get("capture_id") or 0) not in {
                int(item) for item in claim["capture_ids"]
            }:
                continue
            unit_url = unit.get("url")
            if isinstance(unit_url, str) and _absolute_http_url(unit_url):
                implicit_urls.append((unit_url, group))
    media_urls = _unique_media_urls(
        [url for claim in claims for url in claim["urls"]]
        + [url for url, _group in implicit_urls]
    )
    url_groups: dict[tuple[object, ...], set[str]] = {}
    for claim in claims:
        for url in claim["urls"]:
            key = _canonical_http_url(url)
            if key is not None:
                url_groups.setdefault(key, set()).add(str(claim["group"]))
    for url, group in implicit_urls:
        key = _canonical_http_url(url)
        if key is not None:
            url_groups.setdefault(key, set()).add(group)

    url_assignments: dict[tuple[object, ...], dict[str, object] | None] = {}
    assigned_artifact_to_url: dict[int, tuple[object, ...]] = {}
    for media_url in media_urls:
        url_key = _canonical_http_url(media_url)
        if url_key is None:
            continue
        groups = url_groups.get(url_key, set())
        candidates = [
            unit
            for unit in units
            if isinstance(unit.get("url"), str)
            and _urls_equivalent(unit.get("url"), media_url)
            and (
                not groups
                or any(_media_unit_matches_group(unit, group) for group in groups)
            )
        ]
        if not candidates and len(media_urls) == 1:
            candidates = [
                unit
                for unit in units
                if not unit.get("url")
                and (
                    not groups
                    or any(_media_unit_matches_group(unit, group) for group in groups)
                )
            ]
        if not candidates:
            url_assignments[url_key] = None
            continue
        # Prefer a unit whose id is explicitly declared by one of this URL's
        # field groups; otherwise the first deterministic unit is sufficient.
        explicit_ids = {
            int(item)
            for claim in claims
            if any(_urls_equivalent(url, media_url) for url in claim["urls"])
            for item in claim["artifact_ids"]
        }
        preferred = [
            unit for unit in candidates if int(unit.get("artifact_id") or 0) in explicit_ids
        ]
        chosen = (preferred or candidates)[0]
        artifact_id = int(chosen.get("artifact_id") or 0)
        previous_url = assigned_artifact_to_url.get(artifact_id)
        if artifact_id <= 0:
            url_assignments[url_key] = None
            continue
        if previous_url is not None and previous_url != url_key:
            duplicate_artifacts.append(media_url)
            url_assignments[url_key] = None
            continue
        assigned_artifact_to_url[artifact_id] = url_key
        url_assignments[url_key] = chosen

    def units_for_claim(claim: Mapping[str, object]) -> list[dict[str, object]]:
        group = str(claim["group"])
        grouped = [unit for unit in units if _media_unit_matches_group(unit, group)]
        if grouped:
            return grouped
        return units if len(units) == 1 else []

    def unit_for_id(
        units_subset: Sequence[dict[str, object]],
        artifact_id: int,
        capture_id: int | None = None,
    ) -> dict[str, object] | None:
        for unit in units_subset:
            if int(unit.get("artifact_id") or 0) != int(artifact_id):
                continue
            if capture_id is not None and int(unit.get("capture_id") or 0) != int(capture_id):
                continue
            return unit
        return None

    for claim in claims:
        claim_units = units_for_claim(claim)
        covered = any(bool(unit.get("binary_valid")) for unit in claim_units)
        for raw_url in claim["urls"]:
            url_key = _canonical_http_url(raw_url)
            assigned = url_assignments.get(url_key) if url_key is not None else None
            if assigned is None or not any(
                _media_unit_matches_group(assigned, str(claim["group"]))
                for _ in (0,)
            ):
                covered = False
        for artifact_id in claim["artifact_ids"]:
            unit = unit_for_id(claim_units, int(artifact_id))
            if unit is None or not unit.get("binary_valid"):
                covered = False
            for raw_url in claim["urls"]:
                assigned = url_assignments.get(_canonical_http_url(raw_url))
                if assigned is None or int(assigned.get("artifact_id") or 0) != int(artifact_id):
                    covered = False
        for capture_id in claim["capture_ids"]:
            matching = [
                unit
                for unit in claim_units
                if int(unit.get("capture_id") or 0) == int(capture_id)
                and bool(unit.get("binary_valid"))
            ]
            if not matching:
                covered = False
        if claim["kind"] == "content_type":
            for expected in claim["content_types"]:
                if not _is_media_content_type(expected):
                    covered = False
                    continue
                expected_essence = str(expected).split(";", 1)[0].strip().casefold()
                if not any(
                    unit.get("binary_valid")
                    and (
                        not unit.get("content_type")
                        or _media_content_types_compatible(
                            expected_essence,
                            unit.get("content_type"),
                        )
                    )
                    for unit in claim_units
                ):
                    covered = False
        if claim["kind"] == "value" and not (
            claim["urls"] or claim["artifact_ids"] or claim["capture_ids"] or claim["content_types"]
        ):
            covered = any(bool(unit.get("binary_valid")) for unit in claim_units)
        claim["covered"] = covered
        if not covered:
            missing_binaries.append(str(claim["field"]))
        for detail in field_details:
            if detail["field"] == claim["field"]:
                detail["covered"] = covered

    if len(media_urls) > 1 and len(assigned_artifact_to_url) < len(media_urls):
        duplicate_artifacts.extend(
            url
            for url in media_urls
            if url not in duplicate_artifacts
            and url_assignments.get(_canonical_http_url(url)) is None
        )
    for field in duplicate_artifacts:
        if field in media_urls:
            missing_binaries.extend(str(claim["field"]) for claim in claims)
    missing_binaries = list(dict.fromkeys(str(item) for item in missing_binaries))
    missing_fields = list(dict.fromkeys(missing_fields))
    return {
        "missing_fields": missing_fields,
        "missing_binaries": missing_binaries,
        "duplicate_artifacts": list(dict.fromkeys(duplicate_artifacts)),
        "details": field_details,
        "resolved_units": units,
        "media_urls": media_urls,
        "passed": not missing_fields and not missing_binaries,
    }


def _media_reference_entries(value: object) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []

    def visit(item: object, *, ref_group: str = "") -> None:
        if isinstance(item, Mapping):
            if str(item.get("kind") or "") == "site_ai_useful_artifact":
                return
            artifact_id = item.get("artifact_id", item.get("response_artifact_id"))
            capture_id = item.get("capture_id")
            if (
                isinstance(artifact_id, int)
                and not isinstance(artifact_id, bool)
                and artifact_id > 0
            ) or (
                isinstance(capture_id, int)
                and not isinstance(capture_id, bool)
                and capture_id > 0
            ):
                entry: dict[str, object] = {}
                if isinstance(artifact_id, int) and not isinstance(artifact_id, bool) and artifact_id > 0:
                    entry["artifact_id"] = int(artifact_id)
                if isinstance(capture_id, int) and not isinstance(capture_id, bool) and capture_id > 0:
                    entry["capture_id"] = int(capture_id)
                for key in ("url", "media_url", "href", "source_url"):
                    candidate = item.get(key)
                    if isinstance(candidate, str) and _absolute_http_url(candidate):
                        entry["url"] = candidate
                        break
                if isinstance(item.get("content_type"), str):
                    entry["content_type"] = item["content_type"]
                if ref_group:
                    entry["_ref_group"] = ref_group
                entries.append(entry)
            for key, child in item.items():
                if key in {
                    "artifact_id",
                    "response_artifact_id",
                    "capture_id",
                    "url",
                    "media_url",
                    "href",
                    "source_url",
                    "content_type",
                }:
                    continue
                child_group = ref_group or _media_field_group(key)
                visit(child, ref_group=child_group)
        elif isinstance(item, (list, tuple, set)):
            for child in item:
                visit(child, ref_group=ref_group)

    visit(value)
    deduped: list[dict[str, object]] = []
    seen: set[tuple[object, ...]] = set()
    for entry in entries:
        key = (
            entry.get("artifact_id"),
            entry.get("capture_id"),
            entry.get("url"),
            entry.get("_ref_group"),
        )
        if key not in seen:
            seen.add(key)
            deduped.append(entry)
    return deduped


def _as_utc_datetime(value: object) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_unix_second(value: object) -> int | None:
    """Accept only the platform's integer Unix-second timestamp contract."""

    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _record_activity_at(row: Any) -> datetime:
    values = [
        _as_utc_datetime(getattr(row, "created_at", None)),
        _as_utc_datetime(getattr(row, "updated_at", None)),
    ]
    present = [item for item in values if item is not None]
    return max(present) if present else datetime.min.replace(tzinfo=UTC)


def _runtime_enrichment_fields_by_crawler(
    package_dir: Path,
    manifest: Any,
) -> dict[str, tuple[str, ...]]:
    from webarchiver.site_ai.codec_loader import load_template_contract

    fields: dict[str, tuple[str, ...]] = {}
    for crawler in getattr(manifest, "crawlers", ()):
        script = str(getattr(crawler, "script", "") or "").strip()
        if not script:
            continue
        contract = load_template_contract(
            package_dir,
            script_path=package_dir / script,
        )
        fields[script] = tuple(
            str(item)
            for item in getattr(contract.runtime_enrichment, "fields", ())
            if str(item).strip()
        )
    return fields


def _audit_live_checks(
    db: Any,
    *,
    apex: Any,
    manifest: Any,
    records: Sequence[Any],
    artifact_storage: Any | None = None,
    execution_capture_ids: Mapping[str, Sequence[int]] | None = None,
    execution_started_at: Mapping[str, datetime] | None = None,
    package_id: int | None = None,
    stage: str | None = None,
    strict_source_evidence: bool = False,
    source_capture_provenance: Mapping[str, object] | None = None,
) -> dict[str, object]:
    from webarchiver.db.models import ContentTypeCode, FullDomain, GetCapture, GetUrl

    rows: list[dict[str, object]] = []
    issues: list[str] = []
    if strict_source_evidence and source_capture_provenance is not None:
        issues.extend(
            str(item)
            for item in source_capture_provenance.get("issues", ())
        )
    for check in manifest.live_checks:
        if strict_source_evidence:
            source_evidence = _capture_evidence_rows(
                db,
                capture_ids=check.source_capture_ids,
            )
            source_by_id = {int(row[0].id): row for row in source_evidence}
        else:
            source_rows = (
                db.query(GetCapture)
                .filter(GetCapture.id.in_(list(check.source_capture_ids)))
                .all()
                if check.source_capture_ids
                else []
            )
            source_by_id = {int(row.id): row for row in source_rows}
        missing_sources = [
            int(item)
            for item in check.source_capture_ids
            if int(item) not in source_by_id
            or not _capture_succeeded(
                source_by_id[int(item)][0] if strict_source_evidence else source_by_id[int(item)]
            )
            or (
                strict_source_evidence
                and (
                    source_by_id[int(item)][2] != int(getattr(apex, "id", 0))
                )
            )
        ]
        if missing_sources:
            issues.append(f"{check.url}:missing_source_captures={missing_sources}")
        matched = [
            row
            for row in records
            if _urls_equivalent(getattr(row, "source_url", ""), check.url)
            and not bool(row.is_deleted)
            and (package_id is None or int(getattr(row, "site_package_id", 0)) == int(package_id))
            and (stage is None or str(getattr(row, "stage", "")) == str(stage))
        ]
        record_types = sorted({str(row.record_type) for row in matched})
        required_missing: list[str] = []
        primary_content_missing: list[str] = []
        media_missing: list[str] = []
        media_binary_missing: list[str] = []
        media_coverage: list[dict[str, object]] = []
        for field in check.required_fields:
            if not matched or not all(
                _record_field_present(_lookup_record_field(row.record_json or {}, field))
                for row in matched
            ):
                required_missing.append(field)
        allowed_media_capture_ids = None
        if execution_capture_ids is not None:
            allowed_media_capture_ids = {
                int(item)
                for item in check.source_capture_ids
            } | {
                int(item)
                for item in execution_capture_ids.get(check.url, ())
            }
        for row in matched:
            coverage = _media_coverage_for_record(
                db,
                row,
                media_fields=check.media_fields,
                storage=artifact_storage,
                apex_domain_id=getattr(apex, "id", None),
                allowed_capture_ids=allowed_media_capture_ids,
            )
            media_coverage.append(coverage)
            media_missing.extend(
                str(field)
                for field in coverage.get("missing_fields", ())
                if str(field) not in media_missing
            )
            media_binary_missing.extend(
                str(field)
                for field in coverage.get("missing_binaries", ())
                if str(field) not in media_binary_missing
            )
        for field in check.primary_content_fields:
            if not matched or not all(
                _record_field_present(_lookup_record_field(row.record_json or {}, field))
                for row in matched
            ):
                primary_content_missing.append(field)
        media_present = (
            not check.media_fields
            or bool(matched)
            and not media_missing
        )
        media_binary_present = (
            not check.media_fields
            or bool(matched)
            and not media_binary_missing
            and all(
                not item.get("missing_binaries")
                for item in media_coverage
            )
        )
        if len(matched) < int(check.min_records):
            issues.append(
                f"{check.url}:records={len(matched)}<min={int(check.min_records)}"
            )
        missing_types = sorted(set(check.record_types) - set(record_types))
        if missing_types:
            issues.append(f"{check.url}:missing_record_types={missing_types}")
        if required_missing:
            issues.append(f"{check.url}:missing_fields={required_missing}")
        if primary_content_missing:
            issues.append(
                f"{check.url}:missing_primary_content_fields="
                f"{primary_content_missing}"
            )
        if media_missing:
            issues.append(f"{check.url}:missing_media_fields={media_missing}")
        if check.expect_media and not media_present:
            issues.append(f"{check.url}:media_not_stored")
        if check.expect_media and not media_binary_present:
            issues.append(f"{check.url}:media_binary_not_stored")
        if media_binary_missing:
            issues.append(
                f"{check.url}:missing_media_binaries={sorted(set(media_binary_missing))}"
            )
        if (
            check.page_role == "detail"
            and check.primary_content_fields
            and not check.media_fields
            and all(
                _looks_like_metadata_primary_field(field)
                for field in check.primary_content_fields
            )
        ):
            issues.append(
                f"{check.url}:metadata_only_primary_content_fields="
                f"{list(check.primary_content_fields)}"
            )

        if execution_capture_ids is not None:
            allowed_capture_ids = {
                int(item)
                for item in check.source_capture_ids
            } | {
                int(item) for item in execution_capture_ids.get(check.url, ())
            }
            capture_rows = [
                row
                for row in _capture_evidence_rows(db, url=check.url)
                if int(row[0].id) in allowed_capture_ids
            ]
            capture_rows.sort(key=lambda row: int(row[0].id), reverse=True)
            capture = capture_rows[0][0] if capture_rows else None
        else:
            capture_rows = (
                db.query(GetCapture, GetUrl, ContentTypeCode.name)
                .join(GetUrl, GetUrl.id == GetCapture.url_id)
                .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
                .outerjoin(ContentTypeCode, ContentTypeCode.id == GetCapture.content_type_code)
                .filter(
                    GetUrl.original_url == check.url,
                    GetCapture.is_deleted.is_(False),
                )
                .order_by(GetCapture.id.desc())
                .limit(1)
                .all()
            )
            capture = capture_rows[0][0] if capture_rows else None
        capture_started = (
            execution_started_at.get(check.url)
            if execution_started_at is not None
            else None
        )
        capture_started_value = (
            _as_utc_datetime(getattr(capture, "started_at", None))
            if capture is not None
            else None
        )
        capture_finished_value = (
            _as_utc_datetime(getattr(capture, "finished_at", None))
            if capture is not None
            else None
        )
        capture_is_new = (
            execution_capture_ids is None
            or (capture is not None and int(capture.id) in {
                int(item) for item in execution_capture_ids.get(check.url, ())
            })
        )
        canonical_time_invalid_count = 0
        canonical_time_mismatch_count = 0
        source_capture_mismatch_count = 0
        if execution_capture_ids is not None and matched:
            expected_capture_id = int(capture.id) if capture is not None else None
            expected_crawl_time = unix_seconds(capture_finished_value)
            for row in matched:
                record_json = (
                    row.record_json
                    if isinstance(getattr(row, "record_json", None), dict)
                    else {}
                )
                record_crawl_time = _parse_unix_second(
                    record_json.get("crawl_time")
                )
                if record_crawl_time is None:
                    canonical_time_invalid_count += 1
                elif (
                    expected_crawl_time is None
                    or record_crawl_time != expected_crawl_time
                ):
                    canonical_time_mismatch_count += 1
                record_capture_id = record_json.get("source_capture_id")
                if (
                    isinstance(record_capture_id, bool)
                    or not isinstance(record_capture_id, int)
                    or expected_capture_id is None
                    or record_capture_id != expected_capture_id
                ):
                    source_capture_mismatch_count += 1
        canonical_crawl_time_ok = bool(matched) and not (
            canonical_time_invalid_count or canonical_time_mismatch_count
        )
        source_capture_ids_ok = bool(matched) and not source_capture_mismatch_count
        if execution_capture_ids is not None:
            if canonical_time_invalid_count:
                issues.append(
                    f"{check.url}:missing_or_invalid_record_crawl_time="
                    f"{canonical_time_invalid_count}"
                )
            if canonical_time_mismatch_count:
                issues.append(
                    f"{check.url}:record_crawl_time_mismatch="
                    f"{canonical_time_mismatch_count}"
                )
            if source_capture_mismatch_count:
                issues.append(
                    f"{check.url}:record_source_capture_mismatch="
                    f"{source_capture_mismatch_count}"
                )
        record_timestamps_ok = all(
            row.created_at is not None
            and (
                capture_started is None
                or _record_activity_at(row) >= capture_started - timedelta(seconds=2)
            )
            for row in matched
        )
        timestamps_ok = bool(
            capture is not None
            and capture_is_new
            and capture_started_value is not None
            and capture_finished_value is not None
            and capture_finished_value >= capture_started_value
            and (
                capture_started is None
                or capture_started_value >= capture_started - timedelta(seconds=2)
            )
            and record_timestamps_ok
        )
        if not timestamps_ok:
            issues.append(f"{check.url}:missing_capture_or_record_timestamp")
        rows.append(
            {
                "url": check.url,
                "page_type": check.page_type,
                "crawler": check.crawler,
                "record_count": len(matched),
                "source_capture_ids": list(check.source_capture_ids),
                "missing_source_captures": missing_sources,
                "source_capture_provenance_passed": (
                    source_capture_provenance.get("passed") is True
                    if source_capture_provenance is not None
                    else None
                ),
                "record_types": record_types,
                "required_fields_missing": required_missing,
                "primary_content_fields_missing": primary_content_missing,
                "media_fields_missing": media_missing,
                "media_present": media_present,
                "media_binary_present": media_binary_present,
                "media_coverage": media_coverage,
                "capture_id": int(capture.id) if capture is not None else None,
                "capture_started_at": (
                    capture.started_at.isoformat()
                    if capture is not None and capture.started_at
                    else None
                ),
                "capture_finished_at": (
                    capture.finished_at.isoformat()
                    if capture is not None and capture.finished_at
                    else None
                ),
                "records_have_timestamps": all(
                    row.created_at is not None for row in matched
                ),
                "records_have_canonical_crawl_time": (
                    canonical_crawl_time_ok
                    if execution_capture_ids is not None
                    else None
                ),
                "record_crawl_time_invalid_count": canonical_time_invalid_count,
                "record_crawl_time_mismatch_count": canonical_time_mismatch_count,
                "records_reference_execution_capture": (
                    source_capture_ids_ok
                    if execution_capture_ids is not None
                    else None
                ),
                "record_source_capture_mismatch_count": (
                    source_capture_mismatch_count
                ),
                "passed": not any(
                    issue.startswith(f"{check.url}:") for issue in issues
                ),
            }
        )
    return {
        "profile": "webarchiver-live-check-coverage-v1",
        "checks": rows,
        "issues": issues,
        "passed": bool(rows) and not issues,
    }


def run_live_execution(
    db: Any,
    *,
    paths: EvaluationPaths,
    apex_hostname: str,
    service_result: Mapping[str, object],
    args: argparse.Namespace,
    passive_entry_capture_ids: Sequence[int],
) -> dict[str, object]:
    """Execute the staged package against the real site: routed captures land
    real records (with timestamps), and every declared plan runs one bounded
    slice through the real PlanRunner. Stays inside the isolated evaluation
    workspace; nothing is promoted."""
    from webarchiver.application.crawl_plans import PlanRunner, register_plan
    from webarchiver.application.script_execution import ScriptExecutionService
    from webarchiver.application.script_execution_types import TrialExecutionError
    from webarchiver.capture.politeness import RateLimitDeferred
    from webarchiver.capture.proxy_context import use_capture_proxy
    from webarchiver.db.enums import ScriptStatus
    from webarchiver.db.models import ApexDomain, CrawlPlan, CrawlerScript, SiteAiRecordView
    from webarchiver.storage.factory import build_artifact_storage
    from webarchiver.site_ai.package_lineage import load_package_manifest
    from webarchiver.script_runtime.loader import load_script_module
    from webarchiver.script_runtime.plan_progress import bind_plan_progress

    folder = service_result.get("script_folder")
    if not isinstance(folder, Mapping):
        return {"status": "failed", "reason": "no_staging_folder", "passed": False}
    package_dir = Path(str(folder["folder_path"])).resolve(strict=False)
    proxy = str(args.proxy or "") or None
    try:
        manifest = load_package_manifest(package_dir)
    except Exception as exc:
        return {
            "status": "failed",
            "reason": "invalid_package_manifest",
            "error_kind": type(exc).__name__,
            "message": str(exc)[:500],
            "passed": False,
        }
    if not manifest.live_checks:
        return {
            "status": "failed",
            "reason": "missing_live_checks",
            "passed": False,
        }
    if manifest.active_crawl is None:
        return {
            "status": "failed",
            "reason": "missing_active_crawl_assessment",
            "active_crawl_gate": {
                "declared": False,
                "passed": False,
            },
            "passed": False,
        }
    router = load_script_module(str(package_dir / manifest.entrypoints["router"]))
    route_url = getattr(router, "route_url", None)
    if not callable(route_url):
        return {
            "status": "failed",
            "reason": "live_check_router_unavailable",
            "passed": False,
        }
    from webarchiver.site_ai.target_routing import audit_code_owned_target_routing

    target_routing = audit_code_owned_target_routing(
        db,
        apex_hostname=apex_hostname,
        route_url=route_url,
        live_check_urls=(check.url for check in manifest.live_checks),
    )
    if target_routing.get("passed") is not True:
        return {
            "status": "failed",
            "reason": "invalid_target_routing_contract",
            "target_routing": target_routing,
            "passed": False,
        }
    declaration_issues: list[str] = []
    for check in manifest.live_checks:
        try:
            routed = route_url(check.url)
        except Exception as exc:
            declaration_issues.append(
                f"{check.url}:router_error={type(exc).__name__}"
            )
            routed = None
        if not check.crawler:
            declaration_issues.append(f"{check.page_type}:missing_crawler")
        elif routed != check.crawler:
            declaration_issues.append(
                f"{check.page_type}:route={routed!r},expected={check.crawler!r}"
            )
        if not check.source_capture_ids:
            declaration_issues.append(f"{check.page_type}:missing_source_capture_ids")
    declared_crawlers = {check.crawler for check in manifest.live_checks if check.crawler}
    missing_crawlers = sorted(
        crawler.script
        for crawler in manifest.crawlers
        if crawler.script not in declared_crawlers
    )
    if missing_crawlers:
        declaration_issues.append(
            "uncovered_crawlers:" + ",".join(missing_crawlers)
        )
    covered_capture_ids = {
        capture_id
        for check in manifest.live_checks
        for capture_id in check.source_capture_ids
    }
    missing_capture_ids = sorted(
        set(int(item) for item in passive_entry_capture_ids) - covered_capture_ids
    )
    if missing_capture_ids:
        declaration_issues.append(
            "uncovered_passive_entry_captures:"
            + ",".join(str(item) for item in missing_capture_ids)
        )
    if declaration_issues:
        return {
            "status": "failed",
            "reason": "invalid_live_check_coverage",
            "issues": declaration_issues,
            "passed": False,
        }
    apex = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex_hostname).one()
    package_id = int(
        folder.get("site_package_id")
        or service_result.get("site_package_id")
        or 0
    )
    if package_id <= 0:
        return {
            "status": "failed",
            "reason": "missing_staging_package_id",
            "passed": False,
        }
    execution_urls = [check.url for check in manifest.live_checks]
    from webarchiver.site_ai.source_capture_provenance import (
        validate_source_capture_provenance,
    )

    try:
        runtime_fields = _runtime_enrichment_fields_by_crawler(package_dir, manifest)
    except Exception as exc:
        return {
            "status": "failed",
            "reason": "invalid_runtime_enrichment_contract",
            "error_kind": type(exc).__name__,
            "message": str(exc)[:500],
            "passed": False,
        }
    source_provenance = validate_source_capture_provenance(
        db,
        checks=manifest.live_checks,
        apex_domain_id=int(apex.id),
        route_url=route_url,
        capture_rows=_capture_evidence_rows,
        runtime_enrichment_fields_by_crawler=runtime_fields,
    )
    if source_provenance["passed"] is not True:
        return {
            "status": "failed",
            "reason": "invalid_source_capture_provenance",
            "issues": list(source_provenance.get("issues", ())),
            "source_capture_provenance": source_provenance,
            "passed": False,
        }

    baseline_capture_ids: dict[str, set[int]] = {}
    for url in execution_urls:
        baseline_capture_ids[url] = {
            int(row[0].id)
            for row in _capture_evidence_rows(db, url=url)
        }
    baseline_records = list(db.query(SiteAiRecordView).all())
    baseline_record_activity = {
        int(row.id): _record_activity_at(row)
        for row in baseline_records
        if isinstance(getattr(row, "id", None), int)
    }
    execution_started_at: dict[str, datetime] = {}
    execution_capture_ids: dict[str, list[int]] = {}
    service = ScriptExecutionService()
    captures: list[dict[str, object]] = []
    for url in execution_urls:
        started = time.perf_counter()
        started_at = datetime.now(UTC)
        execution_started_at[url] = started_at
        attempt_count = 0
        rate_limit_wait_seconds = 0.0
        rate_limit_deferrals: list[dict[str, object]] = []
        try:
            while True:
                attempt_count += 1
                try:
                    with use_capture_proxy(proxy):
                        outcome = service._site_ai_execution().execute_controlled_apex(
                            db,
                            apex=apex,
                            url=url,
                            force=True,
                            discover=False,
                        )
                    break
                except RateLimitDeferred as deferred:
                    retry_after = max(
                        0.0,
                        float(deferred.decision.retry_after_seconds),
                    )
                    rate_limit_deferrals.append(
                        {
                            "attempt": attempt_count,
                            "retry_after_seconds": round(retry_after, 6),
                            "sent_count": deferred.sent_count,
                        }
                    )
                    can_retry = (
                        attempt_count < LIVE_EXECUTION_RATE_LIMIT_MAX_ATTEMPTS
                        and retry_after > 0
                        and rate_limit_wait_seconds + retry_after
                        <= LIVE_EXECUTION_RATE_LIMIT_MAX_WAIT_SECONDS
                    )
                    if not can_retry:
                        raise
                    time.sleep(retry_after)
                    rate_limit_wait_seconds += retry_after
            current_capture_ids = [
                int(item[0].id)
                for item in _capture_evidence_rows(db, url=url)
                if int(item[0].id) not in baseline_capture_ids[url]
                and _capture_succeeded(item[0])
                and _as_utc_datetime(getattr(item[0], "started_at", None))
                is not None
                and _as_utc_datetime(getattr(item[0], "started_at", None))
                >= started_at - timedelta(seconds=2)
            ]
            execution_capture_ids[url] = sorted(set(current_capture_ids))
            outcome_is_blocked = type(outcome).__name__ in {
                "TrialBlockedResult",
                "TrialExecutionError",
            }
            execution_ok = (
                outcome is not None
                and not outcome_is_blocked
                and bool(execution_capture_ids[url])
            )
            row: dict[str, object] = {
                "url": url[:220],
                "status": "ok" if execution_ok else "failed",
                "outcome_kind": type(outcome).__name__ if outcome is not None else None,
                "elapsed_seconds": round(time.perf_counter() - started, 3),
                "capture_ids": execution_capture_ids[url],
                "attempt_count": attempt_count,
                "rate_limit_wait_seconds": round(rate_limit_wait_seconds, 6),
                "rate_limit_deferrals": rate_limit_deferrals,
            }
            if not execution_ok:
                row["reason"] = (
                    "no_new_successful_capture"
                    if outcome is not None and not outcome_is_blocked
                    else "blocked_or_empty_execution"
                )
            for attr in ("package_id", "trial_run_id"):
                value = getattr(outcome, attr, None)
                if isinstance(value, int):
                    row[attr] = value
        except Exception as exc:
            if isinstance(exc, TrialExecutionError):
                # execute_package already recorded the trial failure on the
                # session (trial status/acceptance, package freeze). Rolling
                # back here is the r104 bookkeeping bug: it left trial=running
                # and acceptance=not_evaluated after real failures. Persist
                # the finalize instead.
                db.commit()
            else:
                db.rollback()
            row = {
                "url": url[:220],
                "status": "failed",
                "error_kind": type(exc).__name__,
                "message": str(exc)[:500],
                "elapsed_seconds": round(time.perf_counter() - started, 3),
                "attempt_count": attempt_count,
                "rate_limit_wait_seconds": round(rate_limit_wait_seconds, 6),
                "rate_limit_deferrals": rate_limit_deferrals,
            }
            if isinstance(exc, TrialExecutionError):
                row["failure_kind"] = exc.error_kind
                if exc.evidence:
                    row["failure_evidence"] = json_safe(exc.evidence)
                if exc.failure_message:
                    row["failure_message"] = exc.failure_message
        captures.append(row)

    manifest_plans = [
        declaration.model_dump(mode="json")
        for declaration in manifest.plans
    ]
    periodic_plan_entries = [
        str(declaration.get("entry") or "")
        for declaration in manifest_plans
        if declaration.get("interval_seconds") is not None
    ]

    plan_rows: list[dict[str, object]] = []
    plan_evidence_ok = True
    script_id = int(folder.get("script_id") or 0)
    if manifest_plans and script_id:
        plans_path = package_dir / "plans.py"
        plans_script = (
            db.query(CrawlerScript)
            .filter(CrawlerScript.script_path == str(plans_path))
            .one_or_none()
        )
        if plans_script is not None and plans_script.status != ScriptStatus.ACTIVE:
            plans_script.status = ScriptStatus.ACTIVE
            plans_script.is_active = True
            db.flush()
        runner = PlanRunner(package_dir_for=lambda _script_id: package_dir)
        for declaration in manifest_plans:
            entry = str(declaration.get("entry") or "")
            if not entry:
                plan_evidence_ok = False
                continue
            plan_baseline_capture_ids = {
                int(row[0].id)
                for row in _capture_evidence_rows(db)
            }
            plan_baseline_record_activity = {
                int(row.id): _record_activity_at(row)
                for row in db.query(SiteAiRecordView).all()
                if isinstance(getattr(row, "id", None), int)
            }
            plan_baseline_url_ids = _apex_url_ids(
                db,
                apex_domain_id=int(apex.id),
            )
            plan_progress_kind_counts: Counter[str] = Counter()
            try:
                plan = register_plan(
                    db,
                    route_script_id=script_id,
                    entrypoint=entry,
                    interval_seconds=declaration.get("interval_seconds"),
                )
                db.commit()
                with use_capture_proxy(proxy):
                    with bind_plan_progress(
                        lambda kind: plan_progress_kind_counts.update([str(kind)])
                    ):
                        outcome = runner.run_plan_id(db, int(plan.id), force=True)
                plan_capture_ids = [
                    int(row[0].id)
                    for row in _capture_evidence_rows(db)
                    if int(row[0].id) not in plan_baseline_capture_ids
                    and _capture_succeeded(row[0])
                ]
                plan_records = list(db.query(SiteAiRecordView).all())
                plan_record_delta = any(
                    int(row.id) not in plan_baseline_record_activity
                    or _record_activity_at(row) > plan_baseline_record_activity[int(row.id)]
                    for row in plan_records
                    if isinstance(getattr(row, "id", None), int)
                )
                fetches = int(getattr(outcome, "fetches", 0) or 0)
                new_url_ids = sorted(
                    _apex_url_ids(db, apex_domain_id=int(apex.id))
                    - plan_baseline_url_ids
                )
                durable_progress_kind_counts = {
                    kind: int(plan_progress_kind_counts[kind])
                    for kind in sorted(
                        set(plan_progress_kind_counts)
                        & _DURABLE_PLAN_PROGRESS_KINDS
                    )
                }
                # §18.20 item 5: cursor advancement or URL discovery alone is
                # not archival progress. A plan slice passes only with a real
                # capture, a record delta, or durable entity-table writes.
                evidence_ok = bool(
                    plan_capture_ids
                    or plan_record_delta
                    or durable_progress_kind_counts
                )
                if not evidence_ok and new_url_ids:
                    plan_rows_note = (
                        "url_discovery_only_progress_is_not_archival_evidence"
                    )
                else:
                    plan_rows_note = None
                plan_evidence_ok = plan_evidence_ok and evidence_ok
                plan_rows.append(
                    {
                        "plan_id": int(plan.id),
                        "route_script_id": int(getattr(plan, "route_script_id", script_id)),
                        "entry": entry,
                        "status": outcome.status,
                        "error": outcome.error,
                        "fetches": fetches,
                        "new_capture_ids": sorted(set(plan_capture_ids)),
                        "new_url_ids": new_url_ids,
                        "record_delta": plan_record_delta,
                        "progress_kind_counts": {
                            kind: int(count)
                            for kind, count in sorted(plan_progress_kind_counts.items())
                        },
                        "durable_progress_kind_counts": durable_progress_kind_counts,
                        "evidence_ok": evidence_ok,
                        **({"note": plan_rows_note} if plan_rows_note else {}),
                    }
                )
            except Exception as exc:
                plan_evidence_ok = False
                db.rollback()
                plan_rows.append(
                    {
                        "entry": entry,
                        "status": "failed",
                        "error_kind": type(exc).__name__,
                        "message": str(exc)[:500],
                        "fetches": 0,
                        "new_capture_ids": [],
                        "new_url_ids": [],
                        "record_delta": False,
                        "progress_kind_counts": {},
                        "durable_progress_kind_counts": {},
                        "evidence_ok": False,
                    }
                )
    elif manifest_plans:
        plan_evidence_ok = False

    all_records = (
        db.query(SiteAiRecordView)
        .filter(SiteAiRecordView.apex_domain_id == apex.id)
        .order_by(SiteAiRecordView.id.asc())
        .all()
    )
    records = [
        row
        for row in all_records
        if not bool(getattr(row, "is_deleted", False))
        and int(getattr(row, "site_package_id", 0) or 0) == package_id
        and str(getattr(row, "stage", "")) == "staging"
        and (
            int(getattr(row, "id", 0) or 0) not in baseline_record_activity
            or _record_activity_at(row) > baseline_record_activity[int(row.id)]
        )
    ]
    record_rows = [
        {
            "id": int(row.id),
            "stage": row.stage,
            "record_type": row.record_type,
            "source_url": str(row.source_url)[:220],
            "record_key": str(row.record_key)[:120],
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "field_count": len(row.record_json) if isinstance(row.record_json, dict) else None,
        }
        for row in records[:20]
    ]
    plan_states = [
        {
            "id": int(row.id),
            "entrypoint": row.entrypoint,
            "status": row.status,
            "interval_seconds": row.interval_seconds,
            "last_run_at": row.last_run_at.isoformat() if row.last_run_at else None,
            "next_run_at": row.next_run_at.isoformat() if row.next_run_at else None,
            "consecutive_failures": row.consecutive_failures,
        }
        for row in db.query(CrawlPlan).order_by(CrawlPlan.id.asc()).all()
        if int(getattr(row, "route_script_id", script_id) or 0) == script_id
        and str(getattr(row, "entrypoint", ""))
        in {str(item.get("entry") or "") for item in plan_rows}
    ]
    captures_ok = bool(captures) and all(row.get("status") == "ok" for row in captures)
    from webarchiver.db.models import SiteAiPackage, SiteAiTrialRun

    any_execution_failed = any(row.get("status") != "ok" for row in captures)
    try:
        package_row = (
            db.query(SiteAiPackage)
            .filter(SiteAiPackage.id == package_id)
            .one_or_none()
        )
        trial_row = (
            db.query(SiteAiTrialRun)
            .filter(SiteAiTrialRun.site_package_id == package_id)
            .order_by(SiteAiTrialRun.id.desc())
            .first()
        )
        finalize_state = {
            "package_status": getattr(package_row, "status", None),
            "trial_status": getattr(trial_row, "status", None),
            "acceptance_status": getattr(trial_row, "acceptance_status", None),
            "acceptance_reason": getattr(trial_row, "acceptance_reason", None),
        }
        # §18.20 item 5: after any real execution failure the durable state
        # must not read as an untouched healthy trial. Either the failure was
        # recorded (trial failed / package frozen) or every execution passed.
        finalize_consistent = (not any_execution_failed) or (
            finalize_state["trial_status"] not in (None, "running")
            and finalize_state["acceptance_status"] != "not_evaluated"
        )
    except Exception:
        finalize_state = {"status": "unavailable"}
        finalize_consistent = not any_execution_failed
    plans_ok = len(plan_rows) == len(manifest_plans) and all(
        row.get("status") in {"completed", "continued", "rescheduled"}
        and bool(row.get("evidence_ok"))
        for row in plan_rows
    )
    plans_scheduled = not manifest_plans or (
        len(plan_states) == len(manifest_plans)
        and all(
            state.get("status") == "active"
            and
            state.get("last_run_at") is not None
            and (
                state.get("interval_seconds") in (None, 0)
                or (
                    state.get("next_run_at") is not None
                    and state.get("next_run_at") > state.get("last_run_at")
                )
            )
            for state in plan_states
        )
    )
    plans_ok = plans_ok and plan_evidence_ok
    periodic_rows = {
        str(row.get("entry") or ""): row
        for row in plan_rows
        if row.get("entry") in periodic_plan_entries
    }
    active_crawl_runtime_ok = (
        bool(periodic_plan_entries)
        and len(periodic_rows) == len(periodic_plan_entries)
        and all(bool(row.get("evidence_ok")) for row in periodic_rows.values())
    ) if manifest.active_crawl.worthwhile else not manifest_plans
    active_crawl_gate = {
        "declared": True,
        "worthwhile": bool(manifest.active_crawl.worthwhile),
        "evidence_present": bool(manifest.active_crawl.evidence),
        "reason_present": bool(manifest.active_crawl.reason),
        "periodic_plan_count": len(periodic_plan_entries),
        "periodic_plan_executed_count": len(periodic_rows),
        "runtime_passed": active_crawl_runtime_ok,
        "passed": active_crawl_runtime_ok,
    }
    coverage = _audit_live_checks(
        db,
        apex=apex,
        manifest=manifest,
        records=records,
        artifact_storage=(
            build_artifact_storage()
            if any(check.expect_media for check in manifest.live_checks)
            else None
        ),
        execution_capture_ids=execution_capture_ids,
        execution_started_at=execution_started_at,
        package_id=package_id,
        stage="staging",
        strict_source_evidence=True,
        source_capture_provenance=source_provenance,
    )
    sample_record = next(
        (
            json_safe(dict(row.record_json))
            for row in records
            if isinstance(row.record_json, dict)
        ),
        None,
    )
    passed = (
        captures_ok
        and plans_ok
        and plans_scheduled
        and active_crawl_gate["passed"] is True
        and bool(records)
        and bool(coverage["passed"])
        and finalize_consistent
    )
    return {
        "status": "ok" if passed else "failed",
        "proxy_used": bool(proxy),
        "execution_urls": execution_urls,
        "captures": captures,
        "declared_plans": manifest_plans,
        "active_crawl": manifest.active_crawl.model_dump(mode="json"),
        "active_crawl_gate": active_crawl_gate,
        "plan_runs": plan_rows,
        "target_routing": target_routing,
        "live_check_coverage": coverage,
        "crawl_plans": plan_states,
        "finalize_state": finalize_state,
        "finalize_consistent": finalize_consistent,
        "stored_record_count": len(records),
        "stored_records": record_rows,
        "sample_record": sample_record,
        "records_have_timestamps": all(
            row.get("created_at") for row in record_rows
        )
        if record_rows
        else False,
        "passed": passed,
    }


def metrics_show_budget_exhaustion(metrics: object) -> bool:
    """Recognize the explicit watchdog outcome without treating it as quality."""

    if not isinstance(metrics, Mapping):
        return False
    if metrics.get("budget_exhausted") is True:
        return True
    stream_budget = metrics.get("stream_budget")
    if isinstance(stream_budget, Mapping) and stream_budget.get("exhausted") is True:
        return True
    for child_field in ("turns", "attempts"):
        children = metrics.get(child_field)
        if isinstance(children, list) and any(
            metrics_show_budget_exhaustion(item) for item in children
        ):
            return True
    return False


def _stream_budget_report(metrics: object) -> dict[str, object] | None:
    if not isinstance(metrics, Mapping):
        return None
    stream_budget = metrics.get("stream_budget")
    if isinstance(stream_budget, Mapping):
        return json_safe(dict(stream_budget))
    for child_field in ("turns", "attempts"):
        children = metrics.get(child_field)
        if not isinstance(children, list):
            continue
        for item in reversed(children):
            report = _stream_budget_report(item)
            if report is not None:
                return report
    return None


def failed_real_evaluation_payload(
    recorder: GenerationRecorder,
    exc: Exception,
) -> dict[str, object]:
    agent_result = summarize_agent_result(
        recorder.result,
        agent_error=recorder.error,
    )
    run_artifacts = summarize_agent_run(recorder.run_dir)
    workflow_metrics = summarize_generation_workflow(
        agent_result,
        run_artifacts,
        agent_error=recorder.error,
    )
    error = recorder.error or {
        "error_kind": type(exc).__name__,
        "message": str(exc)[:2000],
    }
    raw_metrics = (
        error.get("transport_metrics")
        if isinstance(error, Mapping)
        else None
    )
    budget_exhausted = bool(
        (isinstance(error, Mapping) and error.get("budget_exhausted") is True)
        or metrics_show_budget_exhaustion(raw_metrics)
    )
    status = "inconclusive" if budget_exhausted else "failed"
    if isinstance(agent_result, dict) and budget_exhausted:
        agent_result["status"] = "inconclusive"
    return {
        "status": status,
        "evaluation_classification": status,
        "budget_exhausted": budget_exhausted,
        "stream_budget": _stream_budget_report(raw_metrics),
        "model_invoked": recorder.model_invoked,
        "agent_wall_seconds": recorder.elapsed_seconds,
        "service_result": None,
        "agent_generation": agent_result,
        "agent_error": error,
        "benchmark_error": {
            "error_kind": type(exc).__name__,
            "message": str(exc)[:2000],
        },
        "agent_run": run_artifacts,
        "workflow_metrics": workflow_metrics,
        "deterministic_evaluation": {
            "status": "not_evaluated",
            "reason": (
                "budget_exhausted"
                if budget_exhausted
                else "generation_raised_before_staging"
            ),
        },
        "staging_gate": {
            "passed": False,
            **(
                {"evaluated": False, "reason": "budget_exhausted"}
                if budget_exhausted
                else {}
            ),
        },
        "benchmark_quality_gate": {
            "passed": False,
            **(
                {"evaluated": False, "reason": "budget_exhausted"}
                if budget_exhausted
                else {}
            ),
        },
    }


def prepare_workspace(
    workspace: Path,
    *,
    disposable_empty_files: Sequence[Path] = (),
) -> None:
    allowed: set[Path] = set()
    for candidate in disposable_empty_files:
        lexical = Path(candidate).expanduser()
        if lexical.is_symlink():
            raise FileExistsError("evaluation workspace contains an unsafe preflight residue")
        resolved = lexical.resolve(strict=False)
        if resolved.parent != workspace.resolve(strict=False):
            raise ValueError("disposable preflight file must be a direct workspace child")
        allowed.add(resolved)
    if workspace.exists():
        for child in workspace.iterdir():
            resolved_child = child.resolve(strict=False)
            if resolved_child not in allowed:
                raise FileExistsError(
                    f"evaluation workspace is not empty: {workspace}"
                )
            if (
                child.is_symlink()
                or not child.is_file()
                or child.stat().st_size != 0
            ):
                raise FileExistsError(
                    "evaluation workspace contains a non-empty preflight residue"
                )
        for candidate in allowed:
            candidate.unlink(missing_ok=True)
    workspace.mkdir(parents=True, exist_ok=True)


def create_seeded_session(
    paths: EvaluationPaths,
    *,
    apex_hostname: str,
    pages: Sequence[EvaluationPage],
) -> tuple[Any, Any, dict[str, object]]:
    from webarchiver.db.enums import CaptureStatus, ScriptStatus, TriggerType
    from webarchiver.db.models import ApexDomain, CrawlerScript, GetCapture
    from webarchiver.db.session import Base, build_session_factory
    from webarchiver.storage.shared import get_or_create_url, store_artifact
    from webarchiver.db.codebooks import content_type_codes
    from webarchiver.capture.persistence import (
        CapturePersistenceError,
        first_unpersisted_capture_identity,
    )

    paths.database_path.parent.mkdir(parents=True, exist_ok=True)
    paths.artifact_root.mkdir(parents=True, exist_ok=True)
    paths.scripts_root.mkdir(parents=True, exist_ok=True)
    _clear_codebook_caches()
    engine, factory = build_session_factory(paths.database_url)
    Base.metadata.create_all(engine)
    db = factory()
    baseline_path = paths.repo_root / "scripts/system/baseline_script_base.py"
    db.add(CrawlerScript(id=0, script_path=str(baseline_path), status=ScriptStatus.ACTIVE, is_active=True))
    db.flush()
    now = datetime.now(UTC)
    capture_rows: list[dict[str, object]] = []
    capture_identities: list[tuple[str, int]] = []
    for page in pages:
        url = get_or_create_url(db, page.url)
        artifact = store_artifact(db, page.html.encode("utf-8", errors="surrogateescape"), "text/html; charset=utf-8")
        content_type_code = content_type_codes.get_or_create(db, "text/html; charset=utf-8")
        capture = GetCapture(
            url_id=url.id,
            script_id=0,
            artifact_id=artifact.id,
            trigger_type=TriggerType.MANUAL,
            status=CaptureStatus.COMPLETED,
            http_status=200,
            content_type_code=content_type_code,
            final_url=page.url,
            started_at=now,
            finished_at=now,
        )
        db.add(capture)
        db.flush()
        capture_identities.append(("get", int(capture.id)))
        url.last_capture_id = capture.id
        url.last_http_status = 200
        url.last_success_at = now
        url.last_attempted_at = now
        capture_rows.append(
            {
                "page_id": page.page_id,
                "url_id": int(url.id),
                "capture_id": int(capture.id),
                "artifact_id": int(artifact.id),
                "artifact_key": artifact.storage_path,
                "html_bytes": len(page.html.encode("utf-8", errors="surrogateescape")),
                "html_sha256": sha256_text(page.html),
            }
        )
    apex = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex_hostname).one()
    apex.crawl_count = len(pages)
    apex.success_count = len(pages)
    apex.failure_count = 0
    invalid_capture_identity = first_unpersisted_capture_identity(
        db,
        capture_identities,
    )
    if invalid_capture_identity is not None:
        raise CapturePersistenceError(
            "benchmark seed capture graph is incomplete: "
            f"{invalid_capture_identity[0]}:{invalid_capture_identity[1]}"
        )
    db.commit()
    return engine, db, {
        "profile": "webarchiver-site-ai-codex-eval-seed-v1",
        "apex_domain_id": int(apex.id),
        "apex_hostname": apex.apex_hostname,
        "visible_page_count": len(pages),
        "captures": capture_rows,
        "database_bytes": paths.database_path.stat().st_size,
    }


def database_snapshot(db: Any, *, apex_hostname: str) -> dict[str, object]:
    from webarchiver.db.models import ApexDomain, Artifact, GetCapture, GetUrl, SiteAiPackage, SiteAiTrialRun

    apex = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex_hostname).one()
    packages = db.query(SiteAiPackage).filter(SiteAiPackage.apex_domain_id == apex.id).order_by(SiteAiPackage.id).all()
    trials = db.query(SiteAiTrialRun).filter(SiteAiTrialRun.apex_domain_id == apex.id).order_by(SiteAiTrialRun.id).all()
    return {
        "apex_domain_id": int(apex.id),
        "route_script_id": int(apex.route_script_id or 0),
        "generation_attempt_count": int(apex.site_ai_generation_attempt_count or 0),
        "url_count": db.query(GetUrl).count(),
        "capture_count": db.query(GetCapture).count(),
        "artifact_count": db.query(Artifact).count(),
        "staging_package_count": sum(row.status == "staging" for row in packages),
        "packages": [
            {"id": int(row.id), "status": row.status, "script_id": row.script_id, "package_path": row.package_path}
            for row in packages
        ],
        "trials": [
            {
                "id": int(row.id),
                "site_package_id": int(row.site_package_id),
                "status": row.status,
                "acceptance_status": row.acceptance_status,
            }
            for row in trials
        ],
    }


def evaluate_generated_package(
    service_result: Mapping[str, object],
    *,
    visible: Sequence[EvaluationPage],
    holdout: Sequence[EvaluationPage],
    apex_hostname: str,
) -> dict[str, object]:
    folder = service_result.get("script_folder")
    if service_result.get("status") != "staging" or not isinstance(folder, Mapping):
        return {
            "status": "not_evaluated",
            "reason": "generation_did_not_reach_staging",
            "visible": split_summary([], expected=len(visible)),
            "holdout": split_summary([], expected=len(holdout)),
        }
    try:
        routing, codecs = load_package_evaluation_assets(folder, apex_hostname=apex_hostname)
    except Exception as exc:
        return {
            "status": "failed",
            "reason": "package_evaluation_setup_failed",
            "error": {"error_kind": type(exc).__name__, "message": str(exc)[:1000]},
            "visible": split_summary([], expected=len(visible)),
            "holdout": split_summary([], expected=len(holdout)),
        }
    visible_rows, visible_records = evaluate_pages(visible, routing=routing, codecs=codecs)
    holdout_rows, holdout_records = evaluate_pages(holdout, routing=routing, codecs=codecs)
    visible_summary = split_summary(visible_rows, expected=len(visible))
    holdout_summary = split_summary(holdout_rows, expected=len(holdout))
    route_specificity = route_specificity_summary(
        routing,
        visible=visible,
        apex_hostname=apex_hostname,
    )
    route_stability = route_stability_summary(routing, visible=visible)
    codec_quality_gate = canonical_codec_gate(
        [item["metrics"] for item in codecs.values()]
    )
    field_metrics = score_gold_fields(
        visible,
        visible_records,
        holdout,
        holdout_records,
    )
    field_quality_gate = {
        "visible": strict_gold_field_gate(field_metrics, split="visible"),
        "holdout": strict_gold_field_gate(field_metrics, split="holdout"),
    }
    visible_quality_gate = bool(
        codec_quality_gate["passed"]
        and visible_summary["hard_gate_passed"]
        and field_quality_gate["visible"]["passed"]
        and route_specificity["passed"]
        and route_stability["passed"]
    )
    expansion_ready = bool(
        visible_quality_gate
        and holdout_summary["hard_gate_passed"]
        and field_quality_gate["holdout"]["passed"]
    )
    return {
        "status": "ok" if visible_quality_gate else "failed",
        "codec_metrics": [item["metrics"] for item in codecs.values()],
        "codec_quality_gate": codec_quality_gate,
        "visible": {**visible_summary, "pages": visible_rows},
        "holdout": {**holdout_summary, "pages": holdout_rows, "gate_policy": "diagnostic_repair_signal"},
        "field_metrics": field_metrics,
        "field_quality_gate": field_quality_gate,
        "route_specificity": route_specificity,
        "route_stability": route_stability,
        "expansion_ready": expansion_ready,
    }


def route_specificity_summary(
    routing: Mapping[str, object],
    *,
    visible: Sequence[EvaluationPage],
    apex_hostname: str,
) -> dict[str, object]:
    route_url = routing.get("route_url")
    if not callable(route_url):
        return {
            "policy": "evidence_backed_negative_route_probes",
            "probe_count": 0,
            "empty_route_count": 0,
            "pass_rate": 0.0,
            "passed": False,
            "reason": "route_url_unavailable",
        }
    first_path = urlsplit(visible[0].url).path if visible else "/"
    first_segments: list[str | None] = []
    for page in visible:
        parts = [item for item in urlsplit(page.url).path.split("/") if item]
        first_segments.append(parts[0] if parts else None)
    common_first_segment = (
        str(first_segments[0])
        if first_segments
        and first_segments[0]
        and all(segment == first_segments[0] for segment in first_segments)
        else None
    )
    probes = [
        ("cross_apex", f"https://route-probe.invalid{first_path}"),
        ("static_asset", f"https://{apex_hostname}/assets/__webarchiver_route_probe__.js"),
    ]
    if common_first_segment:
        probes.extend(
            (
                ("apex_root", f"https://{apex_hostname}/"),
                ("unrelated_path", f"https://{apex_hostname}/__webarchiver_route_probe__"),
            )
        )
    rows: list[dict[str, object]] = []
    for name, url in probes:
        try:
            routed = route_url(url)
            error = None
        except Exception as exc:
            routed = None
            error = type(exc).__name__
        rows.append(
            {
                "name": name,
                "url": url,
                "routed": routed,
                "empty": routed == "",
                **({"error": error} if error else {}),
            }
        )
    empty_count = sum(row["empty"] is True for row in rows)
    return {
        "policy": "evidence_backed_negative_route_probes",
        "common_first_path_segment": common_first_segment,
        "probe_count": len(rows),
        "empty_route_count": empty_count,
        "pass_rate": empty_count / len(rows) if rows else 0.0,
        "passed": bool(rows) and empty_count == len(rows),
        "probes": rows,
    }


def route_stability_summary(
    routing: Mapping[str, object],
    *,
    visible: Sequence[EvaluationPage],
) -> dict[str, object]:
    route_url = routing.get("route_url")
    if not callable(route_url):
        return {
            "policy": "query_fragment_route_invariance",
            "probe_count": 0,
            "matched_count": 0,
            "pass_rate": 0.0,
            "passed": False,
            "reason": "route_url_unavailable",
        }
    rows: list[dict[str, object]] = []
    for page in visible[:3]:
        parsed = urlsplit(page.url)
        expected = route_url(page.url)
        variants = (
            ("query", urlunsplit(parsed._replace(query="__webarchiver_route_probe=1"))),
            ("fragment", urlunsplit(parsed._replace(fragment="__webarchiver_route_probe"))),
        )
        for mutation, url in variants:
            try:
                routed = route_url(url)
                error = None
            except Exception as exc:
                routed = None
                error = type(exc).__name__
            rows.append(
                {
                    "page_id": page.page_id,
                    "mutation": mutation,
                    "url": url,
                    "expected_route": expected,
                    "routed": routed,
                    "matched": bool(expected) and routed == expected,
                    **({"error": error} if error else {}),
                }
            )
    matched = sum(row["matched"] is True for row in rows)
    return {
        "policy": "query_fragment_route_invariance",
        "probe_count": len(rows),
        "matched_count": matched,
        "pass_rate": matched / len(rows) if rows else 0.0,
        "passed": bool(rows) and matched == len(rows),
        "probes": rows,
    }


def canonical_codec_gate(codec_metrics: Sequence[Mapping[str, object]]) -> dict[str, object]:
    codec_count = len(codec_metrics)
    fixed_point_count = sum(item.get("fixed_point") is True for item in codec_metrics)
    governance_unchanged_count = sum(
        item.get("governance_passed") is True
        and item.get("governance_changed_source") is False
        for item in codec_metrics
    )
    return {
        "policy": "all_materialized_codecs_are_canonical_and_governance_stable",
        "codec_count": codec_count,
        "fixed_point_count": fixed_point_count,
        "fixed_point_rate": fixed_point_count / codec_count if codec_count else 0.0,
        "governance_unchanged_count": governance_unchanged_count,
        "governance_unchanged_rate": (
            governance_unchanged_count / codec_count if codec_count else 0.0
        ),
        "stored_hole_count": sum(
            int(item.get("stored_hole_count") or 0) for item in codec_metrics
        ),
        "derived_hole_count": sum(
            int(item.get("derived_hole_count") or 0) for item in codec_metrics
        ),
        "identity_derive_hole_count": sum(
            int(item.get("identity_derive_hole_count") or 0) for item in codec_metrics
        ),
        "passed": bool(
            codec_count
            and fixed_point_count == codec_count
            and governance_unchanged_count == codec_count
        ),
    }


def strict_gold_field_gate(
    field_metrics: Mapping[str, object] | None,
    *,
    split: str,
) -> dict[str, object]:
    if field_metrics is None:
        return {"evaluated": False, "passed": True, "policy": "no_gold_fields"}
    score = field_metrics.get(split)
    if not isinstance(score, Mapping):
        return {"evaluated": True, "passed": False, "policy": "exact_visible_gold", "reason": "missing_score"}
    precision = float(score.get("micro_precision") or 0.0)
    recall = float(score.get("micro_recall") or 0.0)
    mapped_rate = float(score.get("mapped_attribute_rate") or 0.0)
    passed = precision == 1.0 and recall == 1.0 and mapped_rate == 1.0
    return {
        "evaluated": True,
        "policy": "exact_visible_gold" if split == "visible" else "exact_holdout_gold_for_expansion",
        "micro_precision": precision,
        "micro_recall": recall,
        "mapped_attribute_rate": mapped_rate,
        "required": 1.0,
        "passed": passed,
    }


def load_package_evaluation_assets(
    folder: Mapping[str, object],
    *,
    apex_hostname: str,
) -> tuple[dict[str, object], dict[str, dict[str, object]]]:
    from webarchiver.script_runtime.loader import load_script_module
    from webarchiver.site_ai.codec_governance import prepare_codec_template
    from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
    from webarchiver.site_ai.template_tree.plan import compile_codec_html

    router_path = Path(str(folder["router_path"])).resolve(strict=False)
    route_scripts = folder.get("route_scripts")
    if not isinstance(route_scripts, list) or not route_scripts:
        raise ValueError("staging folder has no route_scripts")
    script_to_codec: dict[str, str] = {}
    codecs: dict[str, dict[str, object]] = {}
    package_root = Path(str(folder["folder_path"])).resolve(strict=False)
    for row in route_scripts:
        if not isinstance(row, Mapping):
            continue
        script_path = str(Path(str(row["script_path"])).resolve(strict=False))
        codec_path = (package_root / str(row["codec_relative_path"])).resolve(strict=False)
        codec_text = codec_path.read_text(encoding="utf-8")
        template = from_codec_html(codec_text)
        fixed_point = to_codec_html(template) == codec_text
        governed = prepare_codec_template(deepcopy(template), apex_hostname=apex_hostname)
        governed_text = to_codec_html(governed)
        plan = compile_codec_html(codec_text)
        form_names = [name for hole in plan.walk_holes() for name, _arm in (hole.arms or ())]
        kinds: dict[str, int] = {}
        holes = list(plan.walk_holes())
        for hole in holes:
            kinds[hole.kind] = kinds.get(hole.kind, 0) + 1
        derived_holes = [hole for hole in holes if hole.derive is not None]
        identity_derive_holes = [
            hole
            for hole in derived_holes
            if isinstance(hole.derive, list)
            and bool(hole.derive)
            and hole.derive[0] == "identity"
        ]
        key = codec_path.name
        codecs[key] = {
            "plan": plan,
            "metrics": {
                "codec": key,
                "path": str(codec_path),
                "sha256": sha256_text(codec_text),
                "chars": len(codec_text),
                "bytes": len(codec_text.encode("utf-8")),
                "fixed_point": fixed_point,
                "governance_passed": True,
                "governance_changed_source": governed_text != codec_text,
                "governed_sha256": sha256_text(governed_text),
                "page_type": template.page_type,
                "sample_count": int(template.sample_count),
                "literal_bytes": template_literal_bytes(template),
                "hole_count": sum(kinds.values()),
                "hole_kinds": dict(sorted(kinds.items())),
                "stored_hole_count": sum(hole.stored for hole in holes),
                "derived_hole_count": len(derived_holes),
                "identity_derive_hole_count": len(identity_derive_holes),
                "non_identity_derive_hole_count": (
                    len(derived_holes) - len(identity_derive_holes)
                ),
                "volatile_hole_count": sum(hole.volatile for hole in holes),
                "opaque_hole_count": sum(hole.opaque for hole in holes),
                "default_hole_count": sum(hole.default for hole in holes),
                "form_count": len(form_names),
                "form_names": form_names,
            },
        }
        script_to_codec[script_path] = key
    router = load_script_module(str(router_path))
    route_url = getattr(router, "route_url", None)
    if not callable(route_url):
        raise ValueError("generated router has no route_url")
    return {
        "router_path": str(router_path),
        "router_dir": str(router_path.parent),
        "route_url": route_url,
        "script_to_codec": script_to_codec,
    }, codecs


def evaluate_pages(
    pages: Sequence[EvaluationPage],
    *,
    routing: Mapping[str, object],
    codecs: Mapping[str, Mapping[str, object]],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    from webarchiver.site_ai.codec_benchmark_metrics import flatten_record
    from webarchiver.site_ai.drift_hints import drift_hint
    from webarchiver.site_ai.template_tree import assert_extract, render
    from webarchiver.site_ai.template_tree.residual import residual_round_trip_equal, text_byte_len

    rows: list[dict[str, object]] = []
    records: list[dict[str, object]] = []
    route_url = routing["route_url"]
    script_to_codec = routing["script_to_codec"]
    router_dir = Path(str(routing["router_dir"]))
    for page in pages:
        record: dict[str, object] = {}
        row: dict[str, object] = {
            "page_id": page.page_id,
            "url": page.url,
            "html_bytes": len(page.html.encode("utf-8", errors="surrogateescape")),
            "html_sha256": sha256_text(page.html),
        }
        try:
            routed = route_url(page.url)  # type: ignore[operator]
            if not isinstance(routed, str) or not routed.strip():
                raise ValueError("router returned no crawler")
            routed_path = Path(routed).expanduser()
            resolved = routed_path.resolve(strict=False) if routed_path.is_absolute() else (router_dir / routed_path).resolve(strict=False)
            codec_name = script_to_codec.get(str(resolved))  # type: ignore[union-attr]
            if codec_name is None:
                raise ValueError(f"router selected non-authored crawler: {routed}")
            plan = codecs[codec_name]["plan"]
            result = assert_extract(plan, page.html)
            record = dict(result.extracted)
            rendered = render(plan, result.extracted)
            round_trip = residual_round_trip_equal(rendered, page.html, result.residual, result.masks)
            row.update(
                {
                    "codec": codec_name,
                    "assert_status": result.status,
                    "assert_ok": result.status == "ok",
                    "round_trip_ok": round_trip,
                    "drift_count": len(result.drift),
                    "drift_hint": drift_hint(result.drift),
                    "extracted_field_keys": sorted(flatten_record(record)),
                    "residual_op_count": len(result.residual),
                    "residual_inserted_bytes": sum(text_byte_len(item[2]) for item in result.residual),
                    "mask_count": len(result.masks),
                    "quality": json_safe(result.quality),
                }
            )
        except Exception as exc:
            row.update(
                {
                    "assert_status": "error",
                    "assert_ok": False,
                    "round_trip_ok": False,
                    "drift_count": 0,
                    "error": {"error_kind": type(exc).__name__, "message": str(exc)[:1000]},
                }
            )
        rows.append(row)
        records.append(record)
    return rows, records


def split_summary(rows: Sequence[Mapping[str, object]], *, expected: int) -> dict[str, object]:
    assert_ok = sum(bool(row.get("assert_ok")) for row in rows)
    round_trip_ok = sum(bool(row.get("round_trip_ok")) for row in rows)
    routed = sum(bool(row.get("codec")) for row in rows)
    drift = sum(int(row.get("drift_count") or 0) for row in rows)
    complete = len(rows) == expected
    return {
        "expected_page_count": expected,
        "evaluated_page_count": len(rows),
        "routed_page_count": routed,
        "assert_ok_count": assert_ok,
        "round_trip_ok_count": round_trip_ok,
        "drift_item_count": drift,
        "assert_ok_rate": assert_ok / expected if expected else 1.0,
        "round_trip_ok_rate": round_trip_ok / expected if expected else 1.0,
        "hard_gate_passed": complete and assert_ok == expected and round_trip_ok == expected,
    }


def score_gold_fields(
    visible: Sequence[EvaluationPage],
    visible_records: list[dict[str, object]],
    holdout: Sequence[EvaluationPage],
    holdout_records: list[dict[str, object]],
) -> dict[str, object] | None:
    attributes = sorted(
        {
            attribute
            for page in (*visible, *holdout)
            for attribute in (page.gold_fields or {})
        }
    )
    if not attributes:
        return None
    from webarchiver.site_ai.codec_benchmark_datasets import BenchmarkPage
    from webarchiver.site_ai.codec_benchmark_metrics import learn_field_mapping, score_field_mapping

    def benchmark_pages(items: Sequence[EvaluationPage]) -> list[Any]:
        return [
            BenchmarkPage(
                dataset="site-ai-codex-eval",
                group="evaluation",
                page_id=page.page_id,
                html=page.html,
                url=page.url,
                gold_fields=page.gold_fields,
            )
            for page in items
        ]

    visible_pages = benchmark_pages(visible)
    holdout_pages = benchmark_pages(holdout)
    mapping = learn_field_mapping(visible_records, visible_pages, attributes)
    return {
        "mapping_source": "visible_pages_only",
        "visible": score_field_mapping(visible_records, visible_pages, mapping, attributes),
        "holdout": score_field_mapping(holdout_records, holdout_pages, mapping, attributes),
    }


def summarize_agent_result(
    result: Mapping[str, object] | None,
    *,
    agent_error: Mapping[str, object] | None = None,
) -> dict[str, object] | None:
    source = dict(result) if isinstance(result, Mapping) else {}
    raw_agent = source.get("agent")
    if not isinstance(raw_agent, Mapping) and isinstance(agent_error, Mapping):
        transport_metrics = agent_error.get("transport_metrics")
        if isinstance(transport_metrics, Mapping):
            raw_agent = transport_metrics
            source["agent"] = transport_metrics
            source.setdefault("status", "failed")
    if not source:
        return None
    agent = dict(raw_agent) if isinstance(raw_agent, Mapping) else raw_agent
    completed_items = exact_completed_item_telemetry(raw_agent)
    if isinstance(agent, dict) and completed_items is not None:
        agent.update(completed_items)
    return json_safe(
        {
            "status": source.get("status"),
            "target_script_id": source.get("target_script_id"),
            "validation": source.get("validation"),
            "agent": agent,
            "authored": source.get("authored"),
            "lease": source.get("lease"),
            "refusal": source.get("refusal"),
        }
    )


def exact_completed_item_telemetry(metrics: object) -> dict[str, object] | None:
    """Roll up exact Codex completed-item counts, never inferred responses.

    Codex JSONL does not expose API response boundaries.  In particular,
    ``completed_agent_message_item_count`` is an item count, not a model-response
    or continuation count.  Child turns/attempts take precedence over an already
    aggregated parent so the same events cannot be counted twice.
    """
    if not isinstance(metrics, Mapping):
        return None
    for child_field in ("turns", "attempts"):
        children = metrics.get(child_field)
        if not isinstance(children, list):
            continue
        child_rows = [
            row
            for item in children
            if (row := exact_completed_item_telemetry(item)) is not None
        ]
        if child_rows:
            counts: Counter[str] = Counter()
            total = 0
            agent_messages = 0
            for row in child_rows:
                total += int(row["completed_item_count"])
                agent_messages += int(row["completed_agent_message_item_count"])
                raw_counts = row["completed_item_type_counts"]
                if isinstance(raw_counts, Mapping):
                    counts.update({str(key): int(value) for key, value in raw_counts.items()})
            return {
                "completed_item_count": total,
                "completed_item_type_counts": dict(sorted(counts.items())),
                "completed_agent_message_item_count": agent_messages,
            }

    raw_counts = metrics.get("completed_item_type_counts")
    if not isinstance(raw_counts, Mapping):
        # Reports emitted before the canonical field name used this unambiguous
        # attempt-local name; accepting it keeps r22 usable as a baseline.
        raw_counts = metrics.get("item_type_counts")
    has_evidence = (
        isinstance(raw_counts, Mapping)
        or "completed_item_count" in metrics
        or "completed_agent_message_item_count" in metrics
    )
    if not has_evidence:
        return None
    counts = Counter(
        {
            str(key): int(value)
            for key, value in (raw_counts.items() if isinstance(raw_counts, Mapping) else ())
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0
        }
    )
    raw_total = metrics.get("completed_item_count")
    total = (
        int(raw_total)
        if isinstance(raw_total, int) and not isinstance(raw_total, bool) and raw_total >= 0
        else sum(counts.values())
    )
    raw_agent_messages = metrics.get("completed_agent_message_item_count")
    agent_messages = (
        int(raw_agent_messages)
        if isinstance(raw_agent_messages, int)
        and not isinstance(raw_agent_messages, bool)
        and raw_agent_messages >= 0
        else int(counts["agent_message"])
    )
    return {
        "completed_item_count": total,
        "completed_item_type_counts": dict(sorted(counts.items())),
        "completed_agent_message_item_count": agent_messages,
    }


def generation_result_shows_model_invocation(result: Mapping[str, object]) -> bool:
    agent = result.get("agent")
    return telemetry_shows_model_invocation(agent)


def telemetry_shows_model_invocation(metrics: object) -> bool:
    if not isinstance(metrics, Mapping):
        return False
    if "model_invoked" in metrics:
        return metrics.get("model_invoked") is True
    usage = metrics.get("usage")
    if isinstance(usage, Mapping) and (
        int(usage.get("input_tokens") or 0) > 0
        or int(usage.get("output_tokens") or 0) > 0
    ):
        return True
    attempts = metrics.get("attempts")
    if isinstance(attempts, list):
        return any(telemetry_shows_model_invocation(item) for item in attempts)
    event_types = metrics.get("event_type_counts")
    if isinstance(event_types, Mapping) and (
        int(event_types.get("turn.started") or 0) > 0
        or int(event_types.get("turn.completed") or 0) > 0
    ):
        return True
    return int(metrics.get("turn_count") or 0) > 0


def summarize_agent_run(run_dir: Path | None) -> dict[str, object] | None:
    if run_dir is None:
        return None
    prompts = []
    input_dir = run_dir / "input"
    if input_dir.is_dir():
        for path in sorted(input_dir.glob("prompt-*.md")):
            text = path.read_text(encoding="utf-8")
            prompts.append(
                {
                    "name": path.name,
                    "sha256": sha256_text(text),
                    "chars": len(text),
                    "bytes": len(text.encode("utf-8")),
                }
            )
    authored = []
    drafts = run_dir / "drafts"
    if drafts.is_dir():
        for path in sorted(item for item in drafts.rglob("*") if item.is_file() and not item.is_symlink()):
            payload = path.read_bytes()
            authored.append(
                {
                    "path": str(path.relative_to(run_dir)),
                    "bytes": len(payload),
                    "sha256": hashlib.sha256(payload).hexdigest(),
                }
            )
    audit_path = run_dir / "audit" / "supervisor_events.jsonl"
    return {
        "run_dir": str(run_dir),
        "prompts": prompts,
        "prompt_count": len(prompts),
        "authored_files": authored,
        "authored_file_count": len(authored),
        "audit": jsonl_summary(audit_path),
        "validation_attempts": validation_attempt_summary(run_dir / "output"),
    }


def validation_attempt_summary(output_dir: Path) -> dict[str, object]:
    candidates: list[tuple[int, Path]] = []
    if output_dir.is_dir():
        for path in output_dir.iterdir():
            match = _VALIDATION_FAILURE_RE.fullmatch(path.name)
            if match is not None and path.is_file() and not path.is_symlink():
                candidates.append((int(match.group(1)), path))

    attempts: list[dict[str, object]] = []
    invalid_count = 0
    for filename_attempt, path in sorted(candidates):
        payload_bytes = path.read_bytes()
        row: dict[str, object] = {
            "name": path.name,
            "bytes": len(payload_bytes),
            "sha256": hashlib.sha256(payload_bytes).hexdigest(),
            "filename_attempt": filename_attempt,
        }
        try:
            payload = json.loads(payload_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            invalid_count += 1
            row.update(
                {
                    "artifact_status": "invalid",
                    "error_kind": type(exc).__name__,
                }
            )
            attempts.append(row)
            continue
        if not isinstance(payload, Mapping):
            invalid_count += 1
            row.update(
                {
                    "artifact_status": "invalid",
                    "error_kind": "NonObjectPayload",
                }
            )
            attempts.append(row)
            continue

        declared_attempt = payload.get("attempt")
        issues = payload.get("issues")
        repair_targets = payload.get("repair_targets")
        row.update(
            {
                "artifact_status": "valid",
                "attempt": declared_attempt,
                "attempt_matches_filename": declared_attempt == filename_attempt,
                "maximum_attempts": payload.get("maximum"),
                "error_kind": payload.get("error_kind"),
                "issue_count": len(issues) if isinstance(issues, list) else 0,
                "repair_target_count": (
                    len(repair_targets) if isinstance(repair_targets, list) else 0
                ),
                "repair_target_total": payload.get("repair_targets_total"),
                "repair_targets_omitted": payload.get("repair_targets_omitted"),
            }
        )
        attempts.append(row)

    return {
        "profile": "webarchiver-validation-attempt-summary-v1",
        "artifact_count": len(attempts),
        "valid_artifact_count": len(attempts) - invalid_count,
        "failure_count": len(attempts),
        "invalid_artifact_count": invalid_count,
        "issue_count": sum(int(row.get("issue_count") or 0) for row in attempts),
        "repair_target_count": sum(
            int(row.get("repair_target_count") or 0) for row in attempts
        ),
        "attempts": attempts,
    }


def summarize_generation_workflow(
    agent_result: Mapping[str, object] | None,
    run_artifacts: Mapping[str, object] | None,
    *,
    agent_error: Mapping[str, object] | None = None,
) -> dict[str, object]:
    raw_agent = agent_result.get("agent") if isinstance(agent_result, Mapping) else None
    if not isinstance(raw_agent, Mapping) and isinstance(agent_error, Mapping):
        raw_agent = agent_error.get("transport_metrics")
    raw_agent = raw_agent if isinstance(raw_agent, Mapping) else {}
    tool_counts = raw_agent.get("tool_name_counts")
    tool_counts = tool_counts if isinstance(tool_counts, Mapping) else {}
    llm_induction_attempts = sum(
        int(tool_counts.get(name) or 0)
        for name in ("induce_page_codec", "merge_page_codecs")
    )
    validation = run_artifacts.get("validation_attempts") if isinstance(run_artifacts, Mapping) else None
    validation = validation if isinstance(validation, Mapping) else {}
    session_budget = raw_agent.get("autonomous_session_budget")
    session_budget = session_budget if isinstance(session_budget, Mapping) else {}
    return {
        "profile": "webarchiver-site-ai-generation-workflow-v1",
        "autonomous_build": bool(raw_agent.get("autonomous_build")),
        "build_turn_count": int(raw_agent.get("build_turn_count") or 0),
        "validation_revisions": int(raw_agent.get("validation_revisions") or 0),
        "validation_failure_count": int(validation.get("failure_count") or 0),
        "autonomous_session_budget": json_safe(session_budget),
        "autonomous_session_deadline_configured": bool(
            session_budget.get("configured")
        ),
        "autonomous_session_deadline_exceeded": bool(
            session_budget.get("deadline_exceeded")
        ),
        "autonomous_session_elapsed_seconds": float(
            session_budget.get("elapsed_seconds") or 0.0
        ),
        "llm_induction_attempt_count": llm_induction_attempts,
    }


def jsonl_summary(path: Path) -> dict[str, object]:
    counts: dict[str, int] = {}
    rows = 0
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(item, Mapping):
                continue
            rows += 1
            event = str(item.get("event") or "unknown")
            counts[event] = counts.get(event, 0) + 1
    return {"event_count": rows, "event_name_counts": dict(sorted(counts.items()))}


def compare_with_baseline(report: Mapping[str, object], baseline_path: Path) -> dict[str, object]:
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    if not isinstance(baseline, Mapping):
        raise ValueError("baseline report must be a JSON object")
    metrics = {
        "agent_elapsed_seconds": ("run", "agent_generation", "agent", "elapsed_seconds"),
        "tool_call_count": ("run", "agent_generation", "agent", "tool_call_count"),
        "total_tokens": ("run", "agent_generation", "agent", "usage", "total_tokens"),
        "uncached_input_tokens": ("run", "agent_generation", "agent", "usage", "uncached_input_tokens"),
        "output_tokens": ("run", "agent_generation", "agent", "usage", "output_tokens"),
        "validation_revisions": ("run", "agent_generation", "agent", "validation_revisions"),
        "validation_failure_count": (
            "run",
            "workflow_metrics",
            "validation_failure_count",
        ),
        "llm_induction_attempt_count": (
            "run",
            "workflow_metrics",
            "llm_induction_attempt_count",
        ),
        "visible_assert_ok_rate": ("run", "deterministic_evaluation", "visible", "assert_ok_rate"),
        "visible_round_trip_ok_rate": ("run", "deterministic_evaluation", "visible", "round_trip_ok_rate"),
        "holdout_assert_ok_rate": ("run", "deterministic_evaluation", "holdout", "assert_ok_rate"),
        "holdout_round_trip_ok_rate": ("run", "deterministic_evaluation", "holdout", "round_trip_ok_rate"),
        "negative_route_pass_rate": (
            "run",
            "deterministic_evaluation",
            "route_specificity",
            "pass_rate",
        ),
        "route_stability_pass_rate": (
            "run",
            "deterministic_evaluation",
            "route_stability",
            "pass_rate",
        ),
        "visible_field_micro_f1": ("run", "deterministic_evaluation", "field_metrics", "visible", "micro_f1"),
        "visible_field_record_exact_rate": (
            "run",
            "deterministic_evaluation",
            "field_metrics",
            "visible",
            "record_exact_rate",
        ),
        "visible_field_overcapture_candidate_count": (
            "run",
            "deterministic_evaluation",
            "field_metrics",
            "visible",
            "overcapture_candidate_count",
        ),
        "holdout_field_micro_f1": ("run", "deterministic_evaluation", "field_metrics", "holdout", "micro_f1"),
        "holdout_field_gold_unmapped_value_rate": (
            "run",
            "deterministic_evaluation",
            "field_metrics",
            "holdout",
            "gold_unmapped_value_rate",
        ),
        "holdout_field_cross_field_duplicate_value_rate": (
            "run",
            "deterministic_evaluation",
            "field_metrics",
            "holdout",
            "cross_field_duplicate_value_rate",
        ),
        "holdout_field_overcapture_candidate_count": (
            "run",
            "deterministic_evaluation",
            "field_metrics",
            "holdout",
            "overcapture_candidate_count",
        ),
        "codec_fixed_point_rate": (
            "run",
            "deterministic_evaluation",
            "codec_quality_gate",
            "fixed_point_rate",
        ),
        "codec_governance_unchanged_rate": (
            "run",
            "deterministic_evaluation",
            "codec_quality_gate",
            "governance_unchanged_rate",
        ),
        "codec_stored_hole_count": (
            "run",
            "deterministic_evaluation",
            "codec_quality_gate",
            "stored_hole_count",
        ),
        "codec_identity_derive_hole_count": (
            "run",
            "deterministic_evaluation",
            "codec_quality_gate",
            "identity_derive_hole_count",
        ),
    }
    rows: dict[str, object] = {}
    for name, path in metrics.items():
        before = benchmark_metric_value(baseline, path)
        after = benchmark_metric_value(report, path)
        delta = after - before if isinstance(before, (int, float)) and isinstance(after, (int, float)) else None
        rows[name] = {"baseline": before, "current": after, "delta": delta}
    baseline_items = exact_completed_item_telemetry(
        benchmark_agent_metrics(baseline)
    )
    current_items = exact_completed_item_telemetry(
        benchmark_agent_metrics(report)
    )
    for name in ("completed_item_count", "completed_agent_message_item_count"):
        before = baseline_items.get(name) if baseline_items is not None else None
        after = current_items.get(name) if current_items is not None else None
        delta = after - before if isinstance(before, int) and isinstance(after, int) else None
        rows[name] = {"baseline": before, "current": after, "delta": delta}
    baseline_types = (
        baseline_items.get("completed_item_type_counts", {})
        if baseline_items is not None
        else {}
    )
    current_types = (
        current_items.get("completed_item_type_counts", {})
        if current_items is not None
        else {}
    )
    item_type_rows: dict[str, object] = {}
    for item_type in sorted(set(baseline_types) | set(current_types)):
        before = baseline_types.get(item_type, 0) if baseline_items is not None else None
        after = current_types.get(item_type, 0) if current_items is not None else None
        delta = after - before if isinstance(before, int) and isinstance(after, int) else None
        item_type_rows[str(item_type)] = {
            "baseline": before,
            "current": after,
            "delta": delta,
        }
    return {
        "profile": "webarchiver-site-ai-codex-eval-comparison-v1",
        "baseline_path": str(baseline_path.resolve(strict=False)),
        "baseline_sha256": hashlib.sha256(baseline_path.read_bytes()).hexdigest(),
        "metrics": rows,
        "completed_item_type_counts": item_type_rows,
    }


def benchmark_metric_value(
    payload: Mapping[str, object],
    path: Sequence[str],
) -> object:
    value = nested_value(payload, path)
    if value is not None:
        return value
    if tuple(path) == ("run", "workflow_metrics", "validation_failure_count"):
        return nested_value(
            payload,
            ("run", "agent_run", "audit", "event_name_counts", "validation_attempt"),
        )
    if tuple(path[:3]) != ("run", "agent_generation", "agent"):
        return None
    return nested_value(
        payload,
        ("run", "agent_error", "transport_metrics", *path[3:]),
    )


def benchmark_agent_metrics(payload: Mapping[str, object]) -> object:
    agent = nested_value(payload, ("run", "agent_generation", "agent"))
    if isinstance(agent, Mapping):
        return agent
    return nested_value(payload, ("run", "agent_error", "transport_metrics"))


def nested_value(payload: Mapping[str, object], path: Sequence[str]) -> object:
    current: object = payload
    for key in path:
        if not isinstance(current, Mapping):
            return None
        current = current.get(key)
    return current


def load_evaluation_pages(
    args: argparse.Namespace,
) -> tuple[tuple[EvaluationPage, ...], tuple[EvaluationPage, ...], dict[str, object]]:
    if args.fixture == "live":
        entries = [str(item).strip() for item in (args.entry_url or []) if str(item).strip()]
        if not entries:
            raise ValueError("--entry-url is required at least once when --fixture=live")
        apexes = {apex_from_url(url) for url in entries}
        if len(apexes) != 1 or not next(iter(apexes)):
            raise ValueError(f"live entry URLs must share exactly one apex, got {sorted(apexes)}")
        pages = tuple(
            EvaluationPage(page_id=f"entry-{index}", url=url, html="")
            for index, url in enumerate(entries, start=1)
        )
        return pages, (), {
            "name": "live-exploration-v1",
            "source": "live-agent-fetches",
            "entry_urls": entries,
            "subject_term": live_subject_term(entries),
        }
    if args.fixture == "synthetic":
        pages = synthetic_pages()
        return pages[:5], pages[5:], {"name": "synthetic-compact-article-v1", "source": "generated-in-harness"}
    if not args.swde_root:
        raise ValueError("--swde-root is required when --fixture=swde")
    from webarchiver.site_ai.codec_benchmark_datasets import load_swde_groups

    groups = load_swde_groups(args.swde_root, include_sites=(args.swde_site,))
    if len(groups) != 1:
        raise ValueError(f"SWDE selector must resolve to exactly one site, got {len(groups)}")
    group = groups[0]
    by_id = {page.page_id: page for page in group.pages}
    visible_ids = tuple(args.visible_page_id or DEFAULT_SWDE_VISIBLE_IDS)
    holdout_ids = tuple(args.holdout_page_id or DEFAULT_SWDE_HOLDOUT_IDS)
    missing = [page_id for page_id in (*visible_ids, *holdout_ids) if page_id not in by_id]
    if missing:
        raise ValueError(f"SWDE pages are missing from {group.name}: {', '.join(missing)}")

    def convert(page_id: str) -> EvaluationPage:
        page = by_id[page_id]
        return EvaluationPage(page.page_id, page.url, page.html, page.gold_fields)

    return (
        tuple(convert(page_id) for page_id in visible_ids),
        tuple(convert(page_id) for page_id in holdout_ids),
        {
            "name": f"swde/{group.name}",
            "source": str(Path(args.swde_root).expanduser().resolve(strict=False)),
            "attributes": list(group.attributes),
            "site": group.name,
        },
    )


def live_subject_term(urls: Iterable[str]) -> str:
    apexes = {apex_from_url(str(url)) for url in urls if str(url).strip()}
    if len(apexes) != 1:
        return ""
    apex = next(iter(apexes))
    return subject_term_for_apex(apex)


def subject_term_for_apex(apex_hostname: str) -> str:
    """Return the code-owned content key for one normalized Apex hostname."""
    apex = str(apex_hostname or "").strip().lower()
    return str(SUBJECT_TERMS_BY_APEX.get(apex, ""))


def synthetic_pages() -> tuple[EvaluationPage, ...]:
    rows = (
        ("001", "Archive Engines Reach Stable Throughput", "Mira Chen", "2026-06-01", "A compact archive engine now preserves page structure while keeping extraction deterministic."),
        ("002", "Template Anchors Survive Content Changes", "Jon Bell", "2026-06-02", "Stable literals anchor the document and variable fields retain the changing article values."),
        ("003", "Round Trips Verify Rendered Pages", "Asha Roy", "2026-06-03", "Masked round-trip checks prove that rendering and residual reconstruction preserve source pages."),
        ("004", "Crawler Packages Enter Staging", "Noah Park", "2026-06-04", "Generated crawlers remain isolated in staging until deterministic validation and review succeed."),
        ("005", "Codec Reports Compress Drift Evidence", "Lina Gomez", "2026-06-05", "Concise drift hints identify failed anchors without weakening unrelated stable template literals."),
        ("006", "Holdout Pages Test Generalization", "Iris Wang", "2026-06-06", "A held-out article checks whether the learned template covers unseen values with no structural drift."),
        ("007", "Field Metrics Expose Missing Data", "Owen Shah", "2026-06-07", "Gold field scoring distinguishes complete extraction from codecs that merely reconstruct the HTML."),
    )
    pages = []
    for page_id, title, author, published, body in rows:
        url = f"https://example.test/articles/{page_id}"
        html = (
            "<!doctype html><html><head><meta charset=\"utf-8\"><title>"
            + title
            + "</title></head><body><header><a href=\"/\">Archive Journal</a></header>"
            + f"<main><article data-article-id=\"{page_id}\"><h1>{title}</h1>"
            + f"<p class=\"byline\">By <span>{author}</span></p><time datetime=\"{published}\">{published}</time>"
            + f"<div class=\"body\"><p>{body}</p></div></article></main>"
            + "<footer>WebArchiver Evaluation</footer></body></html>"
        )
        pages.append(
            EvaluationPage(
                page_id=page_id,
                url=url,
                html=html,
                gold_fields={
                    "title": (title,),
                    "author": (author,),
                    "published": (published,),
                    "body": (body,),
                },
            )
        )
    return tuple(pages)


def normalize_page_urls(
    visible: Sequence[EvaluationPage],
    holdout: Sequence[EvaluationPage],
    *,
    explicit_apex: str | None,
    fallback_apex: str | None,
) -> tuple[str, tuple[EvaluationPage, ...], tuple[EvaluationPage, ...]]:
    pages = (*visible, *holdout)
    apex = normalize_apex(explicit_apex) if explicit_apex else None
    if apex is None:
        for page in pages:
            if page.url and urlsplit(page.url).hostname:
                apex = apex_from_url(page.url)
                if apex:
                    break
    apex = apex or fallback_apex
    if not apex:
        raise ValueError("cannot derive apex hostname; pass --apex-hostname")

    normalized: list[EvaluationPage] = []
    for page in pages:
        url = page.url or f"https://{apex}/evaluation/{page.page_id}"
        page_apex = apex_from_url(url)
        if page_apex != apex:
            raise ValueError(f"page {page.page_id} belongs to apex {page_apex!r}, expected {apex!r}")
        normalized.append(replace(page, url=url))
    boundary = len(visible)
    return apex, tuple(normalized[:boundary]), tuple(normalized[boundary:])


def apex_from_url(url: str) -> str:
    from webarchiver.scheduler.domain_identity import extract_apex_domain

    return normalize_apex(extract_apex_domain(url)) or ""


def normalize_apex(value: str | None) -> str | None:
    text = str(value or "").strip().lower().strip(".")
    if not text or "/" in text or ":" in text:
        return None
    return text


def dataset_manifest(
    dataset: Mapping[str, object],
    *,
    visible: Sequence[EvaluationPage],
    holdout: Sequence[EvaluationPage],
) -> dict[str, object]:
    visible_ids = [page.page_id for page in visible]
    holdout_ids = [page.page_id for page in holdout]
    return {
        **dict(dataset),
        "visible_page_count": len(visible),
        "holdout_page_count": len(holdout),
        "visible_page_ids": visible_ids,
        "holdout_page_ids": holdout_ids,
        "page_ids_disjoint": set(visible_ids).isdisjoint(holdout_ids),
        "visible_fingerprint_sha256": pages_fingerprint(visible),
        "holdout_fingerprint_sha256": pages_fingerprint(holdout),
        "pages": [
            {
                "split": split,
                "page_id": page.page_id,
                "url": page.url,
                "html_bytes": len(page.html.encode("utf-8", errors="surrogateescape")),
                "html_sha256": sha256_text(page.html),
                "gold_field_names": sorted(page.gold_fields or {}),
            }
            for split, items in (("visible", visible), ("holdout", holdout))
            for page in items
        ],
    }


def pages_fingerprint(pages: Sequence[EvaluationPage]) -> str:
    digest = hashlib.sha256()
    for page in pages:
        digest.update(page.page_id.encode("utf-8"))
        digest.update(b"\0")
        digest.update(page.url.encode("utf-8"))
        digest.update(b"\0")
        digest.update(page.html.encode("utf-8", errors="surrogateescape"))
        digest.update(b"\0")
    return digest.hexdigest()


def template_literal_bytes(template: Any) -> int:
    total = 0
    for part in template.parts:
        if isinstance(part, str):
            total += len(part.encode("utf-8", errors="surrogateescape"))
        else:
            for child in part.subtemplates():
                total += template_literal_bytes(child)
    return total


def write_json_atomic(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(json_safe(payload), ensure_ascii=True, indent=2, sort_keys=True, allow_nan=False) + "\n"
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    descriptor = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL,
        0o600,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            descriptor = -1
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
        path.chmod(0o600)
        directory_descriptor = os.open(
            path.parent,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
        )
        try:
            os.fsync(directory_descriptor)
        finally:
            os.close(directory_descriptor)
    except BaseException:
        if descriptor >= 0:
            os.close(descriptor)
        temporary.unlink(missing_ok=True)
        raise


def json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [json_safe(item) for item in value]
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return json_safe(model_dump(mode="json"))
    to_json = getattr(value, "to_json", None)
    if callable(to_json):
        return json_safe(to_json())
    return str(value)


def _codex_config_fingerprint() -> dict[str, object]:
    # Codex inherits its local configuration itself. The harness deliberately
    # neither reads nor fingerprints that private file.
    return {"policy": "inherited_by_codex_cli", "inspected": False}


def file_fingerprint(path: Path) -> dict[str, object]:
    if not path.is_file():
        return {"path": str(path), "exists": False}
    payload = path.read_bytes()
    stat = path.stat()
    return {
        "path": str(path),
        "exists": True,
        "bytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "mtime_ns": stat.st_mtime_ns,
    }


def _git_fingerprint(repo_root: Path) -> dict[str, object]:
    head = _command_output(["git", "-C", str(repo_root), "rev-parse", "HEAD"])
    status = _command_output(["git", "-C", str(repo_root), "status", "--porcelain"])
    return {
        "head": head.strip() or None,
        "dirty": bool(status.strip()),
        "status_sha256": sha256_text(status),
        "changed_path_count": len([line for line in status.splitlines() if line.strip()]),
    }


def _command_version(argv: Sequence[str | None]) -> str | None:
    if not argv or argv[0] is None:
        return None
    output = _command_output([str(item) for item in argv])
    return output.strip() or None


def _command_output(argv: Sequence[str]) -> str:
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout if result.returncode == 0 else ""


def _evaluation_id(value: str | None) -> str:
    raw = str(value or f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{uuid4().hex[:8]}")
    safe = _SAFE_LABEL_RE.sub("-", raw).strip(".-")
    if not safe:
        raise ValueError("evaluation-id must contain a filesystem-safe character")
    return safe[:120]


def _is_relative_to(child: Path, parent: Path) -> bool:
    try:
        child.resolve(strict=False).relative_to(parent.resolve(strict=False))
    except ValueError:
        return False
    return True


def _clear_settings_cache() -> None:
    module = sys.modules.get("webarchiver.settings")
    get_settings = getattr(module, "get_settings", None) if module is not None else None
    cache_clear = getattr(get_settings, "cache_clear", None)
    if callable(cache_clear):
        cache_clear()


def _clear_codebook_caches() -> None:
    module = sys.modules.get("webarchiver.db.codebooks")
    clear = getattr(module, "clear_codebook_caches", None) if module is not None else None
    if callable(clear):
        clear()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="surrogateescape")).hexdigest()


if __name__ == "__main__":
    raise SystemExit(main())
