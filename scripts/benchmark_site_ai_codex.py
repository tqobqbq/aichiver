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
import time
from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from webarchiver.runtime_safety import disable_sqlalchemy_cext_runtime


# The benchmark seeds and evaluates through the production site-AI service in
# this process, so select the stable Python SQLAlchemy runtime before importing it.
disable_sqlalchemy_cext_runtime(os.environ)

from webarchiver.site_ai.agent_codex import (
    SITE_AI_CODEX_ALLOWED_MODELS,
    SITE_AI_CODEX_DEFAULT_MODEL,
    SITE_AI_CODEX_FALLBACK_MODE,
    SITE_AI_CODEX_MODEL_ENV,
    SITE_AI_CODEX_REASONING_EFFORT,
    SITE_AI_CODEX_SELECT_TIMEOUT_ENV,
    SITE_AI_CODEX_SELECT_TIMEOUT_SECONDS,
    SITE_AI_CODEX_UNIFIED_EXEC,
    site_ai_codex_model_policy,
)
from webarchiver.site_ai.agent_prompts import (
    DEFAULT_SELECT_PROMPT,
    DEFAULT_WRITE_PROMPT,
    PROMPT_PROFILE,
)
from webarchiver.site_ai.generation_guide import (
    GENERATION_GUIDE_VERSION,
    read_generation_guide,
)
from webarchiver.site_ai.agent_lease import control_envelope_schema
from webarchiver.site_ai.mcp_stdio_probe import probe_mcp_stdio


PROFILE = "webarchiver-site-ai-codex-eval-v1"
DEFAULT_REPORT_ROOT = Path(".artifacts/site-ai-codex-eval")
DEFAULT_NOTES_FILE = Path(".artifacts/site-ai-notes/global_notes.md")
DEFAULT_SWDE_SITE = "camera/beachaudio"
DEFAULT_SWDE_VISIBLE_IDS = ("0070", "0216", "0010", "0187", "0055")
DEFAULT_SWDE_HOLDOUT_IDS = ("0200", "0238")
_SAFE_LABEL_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_VALIDATION_ATTEMPT_RE = re.compile(r"validation-attempt-(\d+)\.json\Z")
_ENV_KEYS = (
    "WEBARCHIVER_DATABASE_URL",
    "WEBARCHIVER_SITE_AI_AGENT_DATABASE_URL",
    "WEBARCHIVER_LOCAL_ARTIFACT_ROOT",
    "WEBARCHIVER_SCRIPTS_ROOT",
    "WEBARCHIVER_GENERATED_SCRIPTS_DIR",
    "WEBARCHIVER_SITE_AI_RUN_ROOT",
    "WEBARCHIVER_LLM_CLI_ROOT",
    "WEBARCHIVER_LLM_CLI_PROVIDER",
    "WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS",
    SITE_AI_CODEX_SELECT_TIMEOUT_ENV,
    SITE_AI_CODEX_MODEL_ENV,
    "WEBARCHIVER_TRIAL_DATABASE_URL",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "http_proxy",
    "https_proxy",
    "PYTHONPATH",
)


def prompt_disclosure_fingerprint() -> dict[str, str]:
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
    select_schema = json.dumps(
        control_envelope_schema(
            phase="select",
            actions=("request_folder", "no_write"),
        ),
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    write_schema = json.dumps(
        control_envelope_schema(
            phase="write",
            actions=("finish", "request_switch", "request_restart"),
        ),
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return {
        "profile": PROMPT_PROFILE,
        "select_sha256": hashlib.sha256(DEFAULT_SELECT_PROMPT.encode("utf-8")).hexdigest(),
        "write_sha256": hashlib.sha256(DEFAULT_WRITE_PROMPT.encode("utf-8")).hexdigest(),
        "generation_guide_version": GENERATION_GUIDE_VERSION,
        "generation_guide_content_sha256": hashlib.sha256(encoded_guide).hexdigest(),
        "select_control_schema_sha256": hashlib.sha256(select_schema).hexdigest(),
        "write_control_schema_sha256": hashlib.sha256(write_schema).hexdigest(),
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
    workspace_root: Path
    database_path: Path
    artifact_root: Path
    scripts_root: Path
    generated_scripts_root: Path
    package_root: Path
    agent_run_root: Path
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
            self.error = {
                "error_kind": type(exc).__name__,
                "message": str(exc)[:2000],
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
        "--mission",
        default="",
        help="short site mission passed to the live-explore agent context",
    )
    parser.add_argument(
        "--live-max-fetches",
        type=int,
        help="live fixture: max live fetches for the whole evaluation (default 40)",
    )
    parser.add_argument(
        "--live-min-interval-seconds",
        type=float,
        help="live fixture: minimum interval between live fetches (default 2.0)",
    )
    parser.add_argument(
        "--notes-file",
        help=(
            "live fixture: persistent cross-site notes file seeded into the evaluation "
            f"and harvested back after the run (default {DEFAULT_NOTES_FILE})"
        ),
    )
    parser.add_argument(
        "--live-execution-url",
        action="append",
        default=[],
        help="live fixture: URL to execute through the staged package after staging; repeatable",
    )
    parser.add_argument("--apex-hostname", help="expected apex hostname; normally derived from fixture URLs")
    parser.add_argument("--evaluation-id", help="filesystem-safe evaluation id")
    parser.add_argument("--workspace-root", help="fresh isolated runtime root outside the repository")
    parser.add_argument("--output", help="atomic JSON report path")
    parser.add_argument("--iteration", default="iteration-1", help="prompt/workflow iteration label")
    parser.add_argument("--hypothesis", default="", help="short hypothesis tested by this iteration")
    parser.add_argument("--prompt-change", action="append", default=[], help="prompt/workflow change note; repeatable")
    parser.add_argument("--baseline-report", help="prior report used for deterministic metric deltas")
    parser.add_argument("--proxy", help="optional HTTP(S) proxy, e.g. http://127.0.0.1:20171")
    parser.add_argument("--timeout-seconds", type=float, help="optional Codex turn timeout override")
    parser.add_argument(
        "--select-timeout-seconds",
        type=float,
        help=(
            "optional independent Codex SELECT turn timeout override "
            f"(default {SITE_AI_CODEX_SELECT_TIMEOUT_SECONDS:g}s)"
        ),
    )
    parser.add_argument(
        "--model",
        choices=SITE_AI_CODEX_ALLOWED_MODELS,
        help=(
            f"explicit Site-AI Codex model; defaults to ${SITE_AI_CODEX_MODEL_ENV}, "
            f"then {SITE_AI_CODEX_DEFAULT_MODEL}"
        ),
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
        model_policy = site_ai_codex_model_policy(args.model)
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
                "model": {"provider": "codex-cli", **model_policy},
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
        select_timeout_seconds=getattr(args, "select_timeout_seconds", None),
        model=args.model,
        live=live_environment_settings(args),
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
        "uses_real_llm": recorder.model_invoked,
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "elapsed_seconds": (finished_at - started_at).total_seconds(),
        "iteration": {
            "label": str(args.iteration),
            "hypothesis": str(args.hypothesis),
            "prompt_changes": [str(item) for item in args.prompt_change],
        },
        "configuration": {
            "evaluation_id": paths.workspace_root.name,
            "fixture": args.fixture,
            "apex_hostname": apex_hostname,
            "production_entrypoint": "SiteAiCrawlerGenerationService.request_generation_for_apex",
            "stop_after": "staging",
            "promotion_attempted": False,
            "secondary_llm_judge": False,
            "paths": paths.to_json(),
            "proxy_configured": bool(args.proxy),
            "proxy": proxy_audit(args.proxy),
            "model_argument": args.model,
            "select_timeout_seconds": getattr(
                args,
                "select_timeout_seconds",
                None,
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
        else (repo.parent / ".webarchiver-site-ai-codex-eval" / evaluation_id).resolve(strict=False)
    )
    report = (
        Path(output).expanduser().resolve(strict=False)
        if output
        else (repo / DEFAULT_REPORT_ROOT / f"{evaluation_id}.json").resolve(strict=False)
    )
    scripts = workspace / "scripts"
    return EvaluationPaths(
        repo_root=repo,
        workspace_root=workspace,
        database_path=workspace / "evaluation.sqlite3",
        artifact_root=workspace / "artifacts",
        scripts_root=scripts,
        generated_scripts_root=scripts / "generated",
        package_root=scripts / "site_packages",
        agent_run_root=workspace / "agent-runs",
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
    select_timeout_seconds: float | None = None,
    model: str | None = None,
    live: dict[str, str] | None = None,
) -> Iterable[None]:
    previous = {key: os.environ.get(key) for key in _ENV_KEYS}
    previous.update({key: os.environ.get(key) for key in (live or {})})
    src_path = str(paths.repo_root / "src")
    existing_pythonpath = os.environ.get("PYTHONPATH", "")
    os.environ.update(
        {
            "WEBARCHIVER_DATABASE_URL": paths.database_url,
            "WEBARCHIVER_SITE_AI_AGENT_DATABASE_URL": paths.database_url,
            "WEBARCHIVER_LOCAL_ARTIFACT_ROOT": str(paths.artifact_root),
            "WEBARCHIVER_SCRIPTS_ROOT": str(paths.scripts_root),
            "WEBARCHIVER_GENERATED_SCRIPTS_DIR": str(paths.generated_scripts_root),
            "WEBARCHIVER_SITE_AI_RUN_ROOT": str(paths.agent_run_root),
            "WEBARCHIVER_LLM_CLI_ROOT": str(paths.repo_root),
            "WEBARCHIVER_LLM_CLI_PROVIDER": "codex",
            "PYTHONPATH": os.pathsep.join(item for item in (src_path, existing_pythonpath) if item),
        }
    )
    os.environ.pop("WEBARCHIVER_TRIAL_DATABASE_URL", None)
    if timeout_seconds is not None:
        if timeout_seconds <= 0:
            raise ValueError("timeout-seconds must be positive")
        os.environ["WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS"] = str(timeout_seconds)
    if select_timeout_seconds is not None:
        if not math.isfinite(select_timeout_seconds) or select_timeout_seconds <= 0:
            raise ValueError("select-timeout-seconds must be positive")
        os.environ[SITE_AI_CODEX_SELECT_TIMEOUT_ENV] = str(select_timeout_seconds)
    if model is not None:
        os.environ[SITE_AI_CODEX_MODEL_ENV] = model
    if live:
        os.environ.update(live)
    if proxy:
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            os.environ[key] = proxy
    _clear_settings_cache()
    try:
        yield
    finally:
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
    """Environment overlay that arms bounded live exploration for one evaluation."""
    if args.fixture != "live":
        return None
    from webarchiver.site_ai.tool_live_fetch import (
        LIVE_EXPLORE_ENV,
        LIVE_MAX_FETCHES_ENV,
        LIVE_MIN_INTERVAL_ENV,
    )

    overlay = {LIVE_EXPLORE_ENV: "1"}
    # Heavy SPA pages (e.g. pixiv) reach networkidle just around the default
    # 30s Playwright budget through a proxy; give live browser fetches slack.
    overlay.setdefault("WEBARCHIVER_DEFAULT_PLAYWRIGHT_TIMEOUT_SECONDS", "90")
    # Autonomous exploration spends the select turn on many throttled real
    # fetches plus reasoning; the stored-evidence default (180s) starves it.
    # An explicit --select-timeout-seconds still wins (applied after overlay
    # would be clobbered, so only default when the operator did not choose).
    if getattr(args, "select_timeout_seconds", None) is None:
        overlay.setdefault(SITE_AI_CODEX_SELECT_TIMEOUT_ENV, "3600")
    if args.live_max_fetches is not None:
        if args.live_max_fetches <= 0:
            raise ValueError("live-max-fetches must be positive")
        overlay[LIVE_MAX_FETCHES_ENV] = str(args.live_max_fetches)
    if args.live_min_interval_seconds is not None:
        if args.live_min_interval_seconds < 0:
            raise ValueError("live-min-interval-seconds must be non-negative")
        overlay[LIVE_MIN_INTERVAL_ENV] = str(args.live_min_interval_seconds)
    return overlay


def notes_file_path(args: argparse.Namespace, repo_root: Path) -> Path:
    raw = getattr(args, "notes_file", None)
    return (
        Path(raw).expanduser().resolve(strict=False)
        if raw
        else (repo_root / DEFAULT_NOTES_FILE).resolve(strict=False)
    )


def seed_global_notes(paths: EvaluationPaths, *, notes_path: Path) -> dict[str, object]:
    """Copy the persistent cross-site notes into the evaluation scripts root."""
    from webarchiver.paths import site_packages_root_in

    target = site_packages_root_in(paths.scripts_root) / "global_notes.md"
    content = ""
    if notes_path.is_file():
        content = notes_path.read_text(encoding="utf-8")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    encoded = content.encode("utf-8")
    return {
        "source": str(notes_path),
        "seeded_path": str(target),
        "bytes": len(encoded),
        "sha256": hashlib.sha256(encoded).hexdigest(),
    }


def harvest_global_notes(paths: EvaluationPaths, *, notes_path: Path) -> dict[str, object]:
    """Persist notes updated during the evaluation back to the repo-side file."""
    from webarchiver.paths import site_packages_root_in

    source = site_packages_root_in(paths.scripts_root) / "global_notes.md"
    if not source.is_file():
        return {"harvested": False, "reason": "no_notes_in_workspace"}
    content = source.read_text(encoding="utf-8")
    encoded = content.encode("utf-8")
    previous = notes_path.read_text(encoding="utf-8") if notes_path.is_file() else ""
    changed = content != previous
    if changed:
        notes_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = notes_path.with_name(f".{notes_path.name}.tmp")
        temporary.write_text(content, encoding="utf-8")
        os.replace(temporary, notes_path)
    return {
        "harvested": True,
        "changed": changed,
        "target": str(notes_path),
        "bytes": len(encoded),
        "sha256": hashlib.sha256(encoded).hexdigest(),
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
    raw_select_timeout = os.environ.get(SITE_AI_CODEX_SELECT_TIMEOUT_ENV, "").strip()
    try:
        select_timeout_seconds = (
            SITE_AI_CODEX_SELECT_TIMEOUT_SECONDS
            if not raw_select_timeout
            else float(raw_select_timeout)
        )
    except ValueError:
        select_timeout_seconds = None
    override_error = None
    try:
        overrides = codex_config_overrides()
    except Exception as exc:
        overrides = []
        override_error = f"{type(exc).__name__}: {exc}"
    reserved = sorted(
        item.split("=", 1)[0].strip()
        for item in overrides
        if item.split("=", 1)[0].strip() in {"model", "model_reasoning_effort"}
    )
    codex_path = shutil.which("codex")
    codex_version = _command_version([codex_path, "--version"]) if codex_path else None
    checks = {
        "production_preflight_ready": core.get("status") == "ready",
        "provider_is_codex": os.environ.get("WEBARCHIVER_LLM_CLI_PROVIDER") == "codex",
        "default_model_is_luna": SITE_AI_CODEX_DEFAULT_MODEL == "gpt-5.6-luna",
        "selected_model_allowed": bool(model_policy["selection_valid"]),
        "exact_reasoning_effort": SITE_AI_CODEX_REASONING_EFFORT == "xhigh",
        "unified_exec_enabled": SITE_AI_CODEX_UNIFIED_EXEC is True,
        "explicit_model_fallback_only": (
            model_policy["fallback_policy"]
            == {
                "mode": SITE_AI_CODEX_FALLBACK_MODE,
                "automatic_retry": False,
                "allowed_alternatives": expected_fallbacks,
            }
        ),
        "reserved_model_overrides_absent": not reserved and override_error is None,
        "fixture_has_visible_pages": int(fixture_manifest.get("visible_page_count") or 0) > 0,
        "fixture_page_ids_disjoint": bool(fixture_manifest.get("page_ids_disjoint")),
        "workspace_outside_repo": not _is_relative_to(paths.workspace_root, paths.repo_root),
        "file_sqlite_database": paths.database_url.startswith("sqlite+pysqlite:////"),
        "mcp_stdio_transport_ready": mcp_stdio.get("status") == "ok",
        "select_timeout_configured": (
            isinstance(select_timeout_seconds, float)
            and math.isfinite(select_timeout_seconds)
            and select_timeout_seconds > 0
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
        "reasons": reasons or ["real Codex evaluation preflight is ready"],
        "production": core,
        "mcp_stdio": mcp_stdio,
        "model": {
            "provider": "codex-cli",
            **model_policy,
            "model_allowlist_fixed_by_production_code": True,
            "reasoning_fixed_by_production_code": True,
            "unified_exec_enabled": SITE_AI_CODEX_UNIFIED_EXEC,
            "mcp_tool_transport": "unified_exec",
        },
        "select": {
            "timeout_seconds": select_timeout_seconds,
            "timeout_env": SITE_AI_CODEX_SELECT_TIMEOUT_ENV,
            "fallback": "canonical_apex_route_after_codex_timeout_with_complete_evidence",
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
        "git": _git_fingerprint(paths.repo_root),
    }


def build_live_preflight(
    paths: EvaluationPaths,
    args: argparse.Namespace,
) -> dict[str, object]:
    """Side-effect-free live-exploration readiness: proxy reachability, browser
    availability, notes file, and entry URL apex consistency."""
    import socket

    from webarchiver.site_ai.tool_live_fetch import (
        live_explore_enabled,
        live_fetch_budget,
        live_min_interval_seconds,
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
    checks = {
        "explore_env_armed": live_explore_enabled(),
        "entry_urls_present": bool(entries),
        "entry_urls_one_apex": len(apexes) == 1 and bool(apexes[0]),
        "proxy_configured": bool(proxy_url),
        "proxy_reachable": proxy_reachable,
        "browser_transport_available": browser_available,
        "notes_parent_writable": os.access(notes_path.parent if notes_path.parent.exists() else notes_path.parent.parent, os.W_OK),
    }
    return {
        "profile": "webarchiver-site-ai-live-preflight-v1",
        "checks": checks,
        "entry_urls": entries,
        "apexes": apexes,
        "budget": {
            "max_fetches": live_fetch_budget(),
            "min_interval_seconds": live_min_interval_seconds(),
        },
        "notes": {
            "path": str(notes_path),
            "exists": notes_path.is_file(),
            "bytes": notes_path.stat().st_size if notes_path.is_file() else 0,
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
    prepare_workspace(paths.workspace_root)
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


def create_live_seeded_session(
    paths: EvaluationPaths,
    *,
    apex_hostname: str,
    entries: Sequence[EvaluationPage],
    mission: str = "",
) -> tuple[Any, Any, dict[str, object]]:
    """Seed only the baseline script row, the apex, and the entry URLs — no
    captures. Every capture in a live evaluation is produced by the exploring
    agent through the real capture channel."""
    from webarchiver.db.enums import ScriptStatus
    from webarchiver.db.models import ApexDomain, CrawlerScript
    from webarchiver.db.session import Base, build_session_factory
    from webarchiver.storage.shared import get_or_create_url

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
    url_rows = []
    for page in entries:
        url = get_or_create_url(db, page.url)
        url_rows.append({"page_id": page.page_id, "url_id": int(url.id), "url": page.url})
    apex = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex_hostname).one()
    if mission.strip():
        apex.notes_json = {
            **(apex.notes_json or {}),
            "site_ai_mission": mission.strip()[:500],
        }
    db.commit()
    return engine, db, {
        "profile": "webarchiver-site-ai-codex-eval-live-seed-v1",
        "apex_domain_id": int(apex.id),
        "apex_hostname": apex.apex_hostname,
        "entry_urls": url_rows,
        "mission": mission.strip()[:500],
        "seeded_capture_count": 0,
        "database_bytes": paths.database_path.stat().st_size,
    }


def live_pages_from_database(
    db: Any,
    *,
    apex_hostname: str,
    storage: Any,
    bootstrap_capture_ids: Sequence[int],
) -> tuple[tuple[EvaluationPage, ...], tuple[EvaluationPage, ...]]:
    """Reconstruct visible/holdout pages from agent-stored captures.

    Visible = the captures induction actually consumed (the bootstrap set).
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
    bootstrap = {int(item) for item in bootstrap_capture_ids}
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
        if int(capture.id) in bootstrap:
            visible.append(page)
        else:
            holdout.append(page)
    return tuple(visible), tuple(holdout)


def bootstrap_capture_ids_from_run(run_dir: Path | None) -> list[int]:
    """The capture ids induction consumed, from the durable bootstrap state."""
    if run_dir is None or not run_dir.is_dir():
        return []
    for state_path in sorted(run_dir.glob("audit/write-bootstrap-*.json")):
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        ids = state.get("capture_ids")
        if isinstance(ids, list) and ids:
            return [int(item) for item in ids if isinstance(item, int)]
    return []


def run_live_evaluation(
    paths: EvaluationPaths,
    *,
    apex_hostname: str,
    entries: Sequence[EvaluationPage],
    recorder: GenerationRecorder,
    args: argparse.Namespace,
) -> dict[str, object]:
    prepare_workspace(paths.workspace_root)
    notes_path = notes_file_path(args, paths.repo_root)
    notes_seed = seed_global_notes(paths, notes_path=notes_path)
    engine, db, seed = create_live_seeded_session(
        paths,
        apex_hostname=apex_hostname,
        entries=entries,
        mission=str(args.mission or ""),
    )
    started = time.perf_counter()
    try:
        from webarchiver.site_ai.service import SiteAiCrawlerGenerationService
        from webarchiver.storage.factory import build_artifact_storage

        service = SiteAiCrawlerGenerationService(agent_generation_fn=recorder)
        service_result = service.request_generation_for_apex(db, apex_hostname=apex_hostname)
        wall_seconds = time.perf_counter() - started
        db_snapshot = database_snapshot(db, apex_hostname=apex_hostname)
        bootstrap_ids = bootstrap_capture_ids_from_run(recorder.run_dir)
        storage = build_artifact_storage()
        visible, holdout = live_pages_from_database(
            db,
            apex_hostname=apex_hostname,
            storage=storage,
            bootstrap_capture_ids=bootstrap_ids,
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
                visible=visible,
            )
        db_snapshot = database_snapshot(db, apex_hostname=apex_hostname)
        exploration = live_exploration_summary(db, apex_hostname=apex_hostname)
        notes_harvest = harvest_global_notes(paths, notes_path=notes_path)
        live_execution_gate = (
            bool(live_execution.get("passed")) if live_execution is not None else False
        )
        status = "ok" if staged and visible_quality_gate and live_execution_gate else "failed"
        return {
            "status": status,
            "model_invoked": recorder.model_invoked,
            "wall_seconds": wall_seconds,
            "agent_wall_seconds": recorder.elapsed_seconds,
            "seed": seed,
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
                "holdout_expansion_ready": evaluation.get("expansion_ready"),
                "passed": status == "ok",
            },
        }
    finally:
        db.close()
        engine.dispose()
        _clear_codebook_caches()


def live_exploration_summary(db: Any, *, apex_hostname: str) -> dict[str, object]:
    """Bounded audit of what the exploring agent actually fetched and stored."""
    from webarchiver.db.models import ApexDomain, ContentTypeCode, FullDomain, GetCapture, GetUrl

    apex = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex_hostname).one()
    rows = (
        db.query(GetCapture, GetUrl, ContentTypeCode.name)
        .join(GetUrl, GetUrl.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
        .outerjoin(ContentTypeCode, ContentTypeCode.id == GetCapture.content_type_code)
        .filter(
            FullDomain.apex_domain_id == apex.id,
            GetCapture.is_deleted.is_(False),
        )
        .order_by(GetCapture.id.asc())
        .all()
    )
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


def run_live_execution(
    db: Any,
    *,
    paths: EvaluationPaths,
    apex_hostname: str,
    service_result: Mapping[str, object],
    args: argparse.Namespace,
    visible: Sequence[EvaluationPage],
) -> dict[str, object]:
    """Execute the staged package against the real site: routed captures land
    real records (with timestamps), and every declared plan runs one bounded
    slice through the real PlanRunner. Stays inside the isolated evaluation
    workspace; nothing is promoted."""
    from webarchiver.application.crawl_plans import PlanRunner, register_plan
    from webarchiver.application.script_execution import ScriptExecutionService
    from webarchiver.capture.proxy_context import use_capture_proxy
    from webarchiver.db.enums import ScriptStatus
    from webarchiver.db.models import ApexDomain, CrawlPlan, CrawlerScript, SiteAiRecordView

    folder = service_result.get("script_folder")
    if not isinstance(folder, Mapping):
        return {"status": "failed", "reason": "no_staging_folder", "passed": False}
    package_dir = Path(str(folder["folder_path"])).resolve(strict=False)
    proxy = str(args.proxy or "") or None

    execution_urls = [str(item).strip() for item in (args.live_execution_url or []) if str(item).strip()]
    if not execution_urls:
        seen: set[str] = set()
        for page in visible:
            if page.url not in seen:
                execution_urls.append(page.url)
                seen.add(page.url)
            if len(execution_urls) >= 2:
                break
    apex = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex_hostname).one()
    service = ScriptExecutionService()
    captures: list[dict[str, object]] = []
    for url in execution_urls:
        started = time.perf_counter()
        try:
            with use_capture_proxy(proxy):
                outcome = service._site_ai_execution().execute_controlled_apex(
                    db,
                    apex=apex,
                    url=url,
                )
            row: dict[str, object] = {
                "url": url[:220],
                "status": "ok",
                "outcome_kind": type(outcome).__name__ if outcome is not None else None,
                "elapsed_seconds": round(time.perf_counter() - started, 3),
            }
            for attr in ("package_id", "trial_run_id"):
                value = getattr(outcome, attr, None)
                if isinstance(value, int):
                    row[attr] = value
        except Exception as exc:
            db.rollback()
            row = {
                "url": url[:220],
                "status": "failed",
                "error_kind": type(exc).__name__,
                "message": str(exc)[:500],
                "elapsed_seconds": round(time.perf_counter() - started, 3),
            }
        captures.append(row)

    manifest_plans = []
    manifest = folder.get("manifest_path")
    if manifest:
        try:
            manifest_payload = json.loads(Path(str(manifest)).read_text(encoding="utf-8"))
            raw_plans = manifest_payload.get("plans")
            if isinstance(raw_plans, list):
                manifest_plans = [item for item in raw_plans if isinstance(item, dict)]
        except (OSError, json.JSONDecodeError):
            manifest_plans = []

    plan_rows: list[dict[str, object]] = []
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
                continue
            try:
                plan = register_plan(
                    db,
                    route_script_id=script_id,
                    entrypoint=entry,
                    interval_seconds=declaration.get("interval_seconds"),
                )
                db.commit()
                with use_capture_proxy(proxy):
                    outcome = runner.run_plan_id(db, int(plan.id), force=True)
                plan_rows.append(
                    {
                        "entry": entry,
                        "status": outcome.status,
                        "error": outcome.error,
                    }
                )
            except Exception as exc:
                db.rollback()
                plan_rows.append(
                    {
                        "entry": entry,
                        "status": "failed",
                        "error_kind": type(exc).__name__,
                        "message": str(exc)[:500],
                    }
                )

    records = (
        db.query(SiteAiRecordView)
        .filter(SiteAiRecordView.apex_domain_id == apex.id)
        .order_by(SiteAiRecordView.id.asc())
        .all()
    )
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
    ]
    captures_ok = bool(captures) and all(row.get("status") == "ok" for row in captures)
    plans_ok = all(
        row.get("status") in {"completed", "continued", "rescheduled"}
        for row in plan_rows
    )
    sample_record = next(
        (
            json_safe(dict(row.record_json))
            for row in records
            if isinstance(row.record_json, dict)
        ),
        None,
    )
    return {
        "status": "ok" if captures_ok and plans_ok else "failed",
        "proxy_used": bool(proxy),
        "execution_urls": execution_urls,
        "captures": captures,
        "declared_plans": manifest_plans,
        "plan_runs": plan_rows,
        "crawl_plans": plan_states,
        "stored_record_count": len(records),
        "stored_records": record_rows,
        "sample_record": sample_record,
        "records_have_timestamps": all(
            row.get("created_at") for row in record_rows
        )
        if record_rows
        else False,
        "passed": captures_ok and plans_ok and bool(records),
    }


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
    return {
        "status": "failed",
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
            "reason": "generation_raised_before_staging",
        },
        "staging_gate": {"passed": False},
        "benchmark_quality_gate": {"passed": False},
    }


def prepare_workspace(workspace: Path) -> None:
    if workspace.exists() and any(workspace.iterdir()):
        raise FileExistsError(f"evaluation workspace is not empty: {workspace}")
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
        "author_prompt": author_prompt_summary(audit_path),
        "validation_attempts": validation_attempt_summary(run_dir / "output"),
        "write_bootstrap": write_bootstrap_summary(audit_path),
    }


def author_prompt_summary(path: Path) -> dict[str, object]:
    prompts: list[dict[str, object]] = []
    status_counts: Counter[str] = Counter()
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, Mapping) or event.get("event") != "author_prompt":
                continue
            status = str(event.get("status") or "unknown")
            status_counts[status] += 1
            row = {
                key: json_safe(event[key])
                for key in (
                    "profile",
                    "status",
                    "prompt_bytes",
                    "base_prompt_bytes",
                    "guide_bytes",
                    "brief_bytes",
                    "content_bytes",
                    "source_bytes",
                    "framing_bytes",
                    "amplification_ratio",
                    "repetition_ratio",
                    "target_count",
                    "zero_target",
                    "prompt_sha256",
                    "brief_sha256",
                    "max_prompt_bytes",
                    "max_repetition_ratio",
                    "max_amplification_ratio",
                    "violations",
                )
                if key in event
            }
            prompts.append(row)
    return {
        "profile": "webarchiver-author-prompt-summary-v1",
        "event_count": len(prompts),
        "status_counts": dict(sorted(status_counts.items())),
        "failure_count": len(prompts) - int(status_counts["ok"]),
        "max_observed_prompt_bytes": max(
            (int(row.get("prompt_bytes") or 0) for row in prompts),
            default=0,
        ),
        "max_observed_repetition_ratio": max(
            (float(row.get("repetition_ratio") or 0.0) for row in prompts),
            default=0.0,
        ),
        "max_observed_amplification_ratio": max(
            (float(row.get("amplification_ratio") or 0.0) for row in prompts),
            default=0.0,
        ),
        "prompts": prompts,
    }


def validation_attempt_summary(output_dir: Path) -> dict[str, object]:
    candidates: list[tuple[int, Path]] = []
    if output_dir.is_dir():
        for path in output_dir.iterdir():
            match = _VALIDATION_ATTEMPT_RE.fullmatch(path.name)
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
        report = payload.get("report")
        report = report if isinstance(report, Mapping) else {}
        repair_targets = report.get("repair_targets")
        row.update(
            {
                "artifact_status": "valid",
                "profile": payload.get("profile"),
                "attempt": declared_attempt,
                "attempt_matches_filename": declared_attempt == filename_attempt,
                "maximum_attempts": payload.get("maximum_attempts"),
                "error_kind": payload.get("error_kind"),
                "issue_count": len(issues) if isinstance(issues, list) else 0,
                "repair_target_count": (
                    len(repair_targets) if isinstance(repair_targets, list) else 0
                ),
                "repair_target_total": report.get("repair_targets_total"),
                "repair_targets_omitted": report.get("repair_targets_omitted"),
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


def write_bootstrap_summary(path: Path) -> dict[str, object]:
    leases: dict[str, dict[str, object]] = {}
    status_counts: Counter[str] = Counter()
    event_count = 0
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, Mapping) or event.get("event") != "write_bootstrap":
                continue
            bootstrap_id = str(event.get("bootstrap_id") or "")
            if not bootstrap_id:
                continue
            event_count += 1
            status = str(event.get("status") or "unknown")
            status_counts[status] += 1
            lease = leases.setdefault(
                bootstrap_id,
                {
                    "bootstrap_id": bootstrap_id,
                    "statuses": [],
                    "induction_attempt_count": 0,
                    "reused": False,
                    "elapsed_seconds": 0.0,
                },
            )
            lease["statuses"].append(status)
            lease["last_status"] = status
            for key in ("stage", "codec_path", "codec_sha256"):
                value = event.get(key)
                if isinstance(value, str) and value:
                    lease[key] = value
            for key in ("capture_count", "induction_attempt_count", "evidence_bytes"):
                value = event.get(key)
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    lease[key] = max(int(lease.get(key) or 0), value)
            elapsed = event.get("elapsed_seconds")
            if isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool) and elapsed >= 0:
                lease["elapsed_seconds"] = max(float(lease.get("elapsed_seconds") or 0.0), float(elapsed))
            lease["reused"] = bool(lease.get("reused")) or event.get("reused") is True

    rows = [leases[key] for key in sorted(leases)]
    induction_attempt_count = sum(int(row["induction_attempt_count"]) for row in rows)
    completed_rows = [row for row in rows if row.get("last_status") == "complete"]
    completed = len(completed_rows)
    return {
        "profile": "webarchiver-write-bootstrap-summary-v1",
        "event_count": event_count,
        "lease_count": len(rows),
        "status_counts": dict(sorted(status_counts.items())),
        "completed_lease_count": completed,
        "failed_event_count": int(status_counts["failed"]),
        "reused_lease_count": sum(bool(row["reused"]) for row in rows),
        "supervisor_induction_attempt_count": induction_attempt_count,
        "exactly_one_induction_per_completed_lease": (
            completed > 0
            and all(
                int(row["induction_attempt_count"]) == 1
                for row in completed_rows
            )
        ),
        "elapsed_seconds": sum(float(row["elapsed_seconds"]) for row in rows),
        "leases": rows,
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
    bootstrap = run_artifacts.get("write_bootstrap") if isinstance(run_artifacts, Mapping) else None
    bootstrap = bootstrap if isinstance(bootstrap, Mapping) else {}
    validation = run_artifacts.get("validation_attempts") if isinstance(run_artifacts, Mapping) else None
    validation = validation if isinstance(validation, Mapping) else {}
    return {
        "profile": "webarchiver-site-ai-generation-workflow-v1",
        "validation_revisions": int(raw_agent.get("validation_revisions") or 0),
        "validation_failure_count": int(validation.get("failure_count") or 0),
        "repair_stall_retry_count": int(
            raw_agent.get("repair_stall_retry_count") or 0
        ),
        "repair_stall_failure_count": int(
            raw_agent.get("repair_stall_failure_count") or 0
        ),
        "repair_scope_retry_count": int(
            raw_agent.get("repair_scope_retry_count") or 0
        ),
        "repair_scope_failure_count": int(
            raw_agent.get("repair_scope_failure_count") or 0
        ),
        "supervisor_induction_attempt_count": int(
            bootstrap.get("supervisor_induction_attempt_count") or 0
        ),
        "llm_induction_attempt_count": llm_induction_attempts,
        "llm_reinduction_attempt_free": llm_induction_attempts == 0,
        "bootstrap_completed_lease_count": int(
            bootstrap.get("completed_lease_count") or 0
        ),
        "bootstrap_exactly_one_induction_per_completed_lease": bool(
            bootstrap.get("exactly_one_induction_per_completed_lease")
        ),
        "bootstrap_elapsed_seconds": float(bootstrap.get("elapsed_seconds") or 0.0),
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
        "repair_protocol_retry_count": (
            "run",
            "agent_generation",
            "agent",
            "repair_protocol_retry_count",
        ),
        "repair_stall_retry_count": (
            "run",
            "agent_generation",
            "agent",
            "repair_stall_retry_count",
        ),
        "repair_stall_failure_count": (
            "run",
            "agent_generation",
            "agent",
            "repair_stall_failure_count",
        ),
        "repair_scope_retry_count": (
            "run",
            "agent_generation",
            "agent",
            "repair_scope_retry_count",
        ),
        "repair_scope_failure_count": (
            "run",
            "agent_generation",
            "agent",
            "repair_scope_failure_count",
        ),
        "write_stall_retry_count": (
            "run",
            "agent_generation",
            "agent",
            "write_stall_retry_count",
        ),
        "write_restart_count": (
            "run",
            "agent_generation",
            "agent",
            "write_restart_count",
        ),
        "supervisor_induction_attempt_count": (
            "run",
            "workflow_metrics",
            "supervisor_induction_attempt_count",
        ),
        "llm_induction_attempt_count": (
            "run",
            "workflow_metrics",
            "llm_induction_attempt_count",
        ),
        "bootstrap_elapsed_seconds": (
            "run",
            "workflow_metrics",
            "bootstrap_elapsed_seconds",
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
            "mission": str(args.mission or ""),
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
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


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
