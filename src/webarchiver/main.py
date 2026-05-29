from __future__ import annotations

import argparse
import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
import hashlib
import os
import json
from pathlib import Path
import re
import sys
import time
from urllib.parse import ParseResult, urlparse

from sqlalchemy import text as sa_text  # alias for new G2 CLI subcommands
import uvicorn

from webarchiver.ai.providers.claude import ClaudeProvider, ai_response_cache_maintenance_profile
from webarchiver.api.app import app
from webarchiver.api.runtime import archive_service
from webarchiver.application.storage_lifecycle import (
    audit_artifact_storage,
    cleanup_orphan_artifacts,
    repair_missing_artifact_storage_references,
)
from webarchiver.application.work_queue_lifecycle import issue_claim_token
from webarchiver.db.session import SessionLocal
from webarchiver.application.readiness import build_ai_provider_status, build_readiness_snapshot
from webarchiver.search.indexing import rebuild_search_documents
from webarchiver.settings import get_settings

_SENSITIVE_KEY_MARKERS = ("api_key", "secret", "token", "password")
_SENSITIVE_CONFIG_FIELDS = {
    "database_url",
    "trial_database_url",
    "secret_key",
    "s3_access_key_id",
    "s3_secret_access_key",
}
_SECRET_VALUE_PATTERN = re.compile(
    r"(sk-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35})"
)
_AI_PROVIDER_SMOKE_SNAPSHOT = {
    "url": "https://example.com/webarchiver-smoke",
    "title": "WebArchiver AI provider smoke",
    "text": "A small deterministic page snapshot used to verify the configured LLM provider path.",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="WebArchiver CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve_parser = subparsers.add_parser("serve", help="Run the API server")
    serve_parser.add_argument("--host", default=None)
    serve_parser.add_argument("--port", type=int, default=None)

    subparsers.add_parser("print-config", help="Print resolved configuration")
    subparsers.add_parser("ai-provider-status", help="Print sanitized AI provider configuration status")
    subparsers.add_parser("ai-provider-smoke", help="Call the configured AI provider with a small smoke prompt")
    ai_response_cache_parser = subparsers.add_parser(
        "ai-response-cache-maintenance",
        help="Inspect and optionally remove invalid local JSON AI response cache entries",
    )
    ai_response_cache_parser.add_argument("--cache-dir", default=None)
    ai_response_cache_parser.add_argument("--ttl-seconds", type=int, default=None)
    ai_response_cache_parser.add_argument("--max-entry-bytes", type=int, default=None)
    ai_response_cache_parser.add_argument("--limit", type=int, default=100)
    ai_response_cache_parser.add_argument("--apply", action="store_true")
    subparsers.add_parser("productization-gate", help="Run the productization release gate checks")
    subparsers.add_parser("generate-secret-key", help="Generate a WEBARCHIVER_SECRET_KEY value")
    subparsers.add_parser("readiness-snapshot", help="Print readiness snapshot from the configured database")
    subparsers.add_parser(
        "bootstrap",
        help="Create tables, seed codebooks, and register baseline scripts",
    )
    archive_url_parser = subparsers.add_parser(
        "archive-url",
        help="Archive a single URL end-to-end (capture + persist + render readiness)",
    )
    archive_url_parser.add_argument("url", help="URL to archive")
    archive_url_parser.add_argument(
        "--proxy-id",
        type=int,
        default=None,
        help="Optional crawl_proxy id to route the capture through",
    )
    archive_url_parser.add_argument(
        "--save-render",
        default=None,
        help="If set, render the resulting capture and save the HTML to this path",
    )
    replay_capture_parser = subparsers.add_parser(
        "replay-capture",
        help="Render a stored capture and print or save the resulting HTML",
    )
    replay_capture_parser.add_argument(
        "--kind",
        default="get",
        choices=("get", "post"),
        help="Capture kind (default: get)",
    )
    replay_capture_parser.add_argument("--id", dest="capture_id", type=int, required=True)
    replay_capture_parser.add_argument(
        "--output",
        default=None,
        help="If set, write the rendered HTML to this file path instead of stdout",
    )
    seed_topic_parser = subparsers.add_parser(
        "seed-topic",
        help="Archive every seed_url from the active topic profile (config/topic-profile.json)",
    )
    seed_topic_parser.add_argument(
        "--reset",
        action="store_true",
        help="Truncate topic_frontier_states, frontier_ready_queue, and frontier_attempts before seeding",
    )
    frontier_loop_parser = subparsers.add_parser(
        "frontier-loop",
        help="Run FrontierRunner.run_next() in a loop with simple progress output",
    )
    frontier_loop_parser.add_argument(
        "--max-iterations",
        type=int,
        default=200,
        help="Stop after this many successful run_next() calls (default 200)",
    )
    frontier_loop_parser.add_argument(
        "--max-seconds",
        type=float,
        default=600.0,
        help="Stop after this many seconds (default 600 = 10 min)",
    )
    frontier_loop_parser.add_argument(
        "--progress-every",
        type=int,
        default=10,
        help="Print a one-line progress digest every N iterations (default 10)",
    )
    frontier_loop_parser.add_argument(
        "--idle-sleep-seconds",
        type=float,
        default=2.0,
        help="Sleep this long when run_next returns no candidates before retrying (default 2s)",
    )
    subparsers.add_parser(
        "topic-summary",
        help="Print frontier topology and topic score distribution for the active topic profile",
    )
    generate_extractor_parser = subparsers.add_parser(
        "generate-extractor",
        help="Use the configured AI provider to analyze sample captures and generate a site-specific extractor script",
    )
    generate_extractor_parser.add_argument(
        "--apex",
        dest="apex_domain",
        default=None,
        help="Apex hostname this extractor targets (e.g. baka-tsuki.org). Used for router registration.",
    )
    generate_extractor_parser.add_argument(
        "--capture-id",
        dest="capture_ids",
        type=int,
        action="append",
        required=True,
        help="get_captures.id to feed as a sample. Repeat to pass multiple samples.",
    )
    generate_extractor_parser.add_argument(
        "--trial-url",
        dest="trial_urls",
        action="append",
        default=None,
        help="URL the generated extractor should be trial-evaluated against. Repeat for multiple.",
    )
    generate_extractor_parser.add_argument(
        "--script-name",
        dest="suggested_script_name",
        default=None,
        help="Optional snake_case suggested name for the generated script module.",
    )
    generate_extractor_parser.add_argument(
        "--use-generated-spec",
        action="store_true",
        help="Use the Generated Spec v1 pipeline with typed schema and repair attempts.",
    )
    generate_extractor_parser.add_argument(
        "--summarize-samples",
        action="store_true",
        help="Have the AI provider summarize each sample first (extra LLM calls, more grounded prompt).",
    )
    run_topic_parser = subparsers.add_parser(
        "run-topic",
        help="Integrated entrypoint: seed-topic + frontier-loop + auto generate-extractor for top apex domains",
    )
    run_topic_parser.add_argument(
        "--max-seconds",
        type=float,
        default=600.0,
        help="Time budget for the frontier loop phase (default 600s)",
    )
    run_topic_parser.add_argument(
        "--max-iterations",
        type=int,
        default=100,
        help="Iteration budget for the frontier loop phase (default 100)",
    )
    run_topic_parser.add_argument(
        "--reset",
        action="store_true",
        help="Wipe topic_frontier_states / frontier_ready_queue / frontier_attempts before seeding",
    )
    run_topic_parser.add_argument(
        "--no-seed",
        action="store_true",
        help="Skip the seed-topic phase (assume topic_frontier_states already populated)",
    )
    run_topic_parser.add_argument(
        "--no-extractor",
        action="store_true",
        help="Skip the AI extractor generation phase after the frontier loop",
    )
    run_topic_parser.add_argument(
        "--extractor-top-apex",
        type=int,
        default=2,
        help="How many top apex domains (by capture count) should get an auto-generated extractor (default 2)",
    )
    run_topic_parser.add_argument(
        "--extractor-min-captures",
        type=int,
        default=2,
        help="Minimum captures required for an apex to qualify for auto extractor generation (default 2)",
    )
    background_maintenance_parser = subparsers.add_parser(
        "background-maintenance-daemon",
        help="Run the background maintenance loops outside the API server",
    )
    background_maintenance_parser.add_argument(
        "--max-run-seconds",
        type=float,
        default=None,
        help="Stop after this many seconds; intended for smoke tests",
    )
    background_maintenance_parser.add_argument(
        "--respect-enabled-env",
        action="store_true",
        help="Do not force-enable maintenance when WEBARCHIVER_BACKGROUND_MAINTENANCE_ENABLED is unset",
    )
    storage_audit_parser = subparsers.add_parser(
        "storage-audit",
        help="Audit artifact storage references and optionally delete orphaned objects",
    )
    storage_audit_parser.add_argument("--prefix", default=None)
    storage_audit_parser.add_argument("--limit", type=int, default=100)
    storage_audit_parser.add_argument("--delete", action="store_true")
    storage_audit_parser.add_argument("--min-age-seconds", type=int, default=0)
    search_index_parser = subparsers.add_parser(
        "search-reindex",
        help="Rebuild search documents from stored captures and generated useful payloads",
    )
    search_index_parser.add_argument("--limit", type=int, default=500, help="Maximum rows per document kind to index")

    artifact_missing_reference_repair_parser = subparsers.add_parser(
        "artifact-storage-missing-reference-repair",
        help="Repair missing artifact objects from an existing duplicate content-addressed source object",
    )
    artifact_missing_reference_repair_parser.add_argument(
        "--prefix",
        default=None,
        help="Only inspect and repair missing artifact storage references under this prefix",
    )
    artifact_missing_reference_repair_parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Maximum repair candidates to inspect",
    )
    artifact_missing_reference_repair_parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually copy verified duplicate payload bytes to missing target keys",
    )

    frontier_reclaim_parser = subparsers.add_parser(
        "frontier-reclaim-expired-claims",
        help="Reclaim expired frontier ready-queue claim markers",
    )
    frontier_reclaim_parser.add_argument("--limit", type=int, default=100, help="Maximum expired claim markers to reclaim")

    frontier_worker_parser = subparsers.add_parser(
        "frontier-worker-daemon",
        help="Run a standalone frontier ready-queue worker loop for one shard",
    )
    frontier_worker_parser.add_argument("--worker-id", required=True, help="Stable worker identity")
    frontier_worker_parser.add_argument("--shard-id", type=int, required=True, help="Ready-queue shard id to own")
    frontier_worker_parser.add_argument("--crawl-job-id", type=int, default=None, help="Optional crawl job id")
    frontier_worker_parser.add_argument(
        "--tick-interval-seconds",
        type=float,
        default=1.0,
        help="Seconds to sleep between worker ticks",
    )
    frontier_worker_parser.add_argument(
        "--lease-duration-seconds",
        type=int,
        default=30,
        help="Worker lease duration to acquire at startup",
    )
    frontier_worker_parser.add_argument(
        "--heartbeat-interval-seconds",
        type=int,
        default=10,
        help="Heartbeat interval recorded in the acquired worker lease",
    )
    frontier_worker_parser.add_argument(
        "--worker-lease-generation",
        type=int,
        default=None,
        help="Reuse an existing active worker lease generation instead of acquiring one",
    )
    frontier_worker_parser.add_argument(
        "--host-partition-id",
        type=int,
        default=None,
        help="Optional host partition id to record on acquired worker lease",
    )
    frontier_worker_parser.add_argument(
        "--worker-set-hash",
        default=None,
        help="Optional worker set hash to record on acquired worker lease",
    )
    frontier_worker_parser.add_argument(
        "--max-ticks",
        type=int,
        default=None,
        help="Stop after this many ticks; intended for smoke tests",
    )

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    settings = get_settings()

    if args.command == "print-config":
        print(json.dumps(_public_settings_payload(settings), indent=2))
        return

    if args.command == "ai-provider-status":
        print(json.dumps(build_ai_provider_status(), indent=2, sort_keys=True))
        return

    if args.command == "ai-provider-smoke":
        smoke_result = build_ai_provider_smoke()
        print(json.dumps(smoke_result, indent=2, sort_keys=True))
        if smoke_result.get("status") == "error":
            raise SystemExit(1)
        return

    if args.command == "ai-response-cache-maintenance":
        result = ai_response_cache_maintenance_profile(
            cache_dir=args.cache_dir,
            ttl_seconds=args.ttl_seconds,
            max_entry_bytes=args.max_entry_bytes,
            limit=args.limit,
            apply=args.apply,
        )
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "productization-gate":
        gate_result = build_productization_gate()
        print(json.dumps(gate_result, indent=2, sort_keys=True))
        if gate_result.get("status") != "ready":
            raise SystemExit(1)
        return

    if args.command == "generate-secret-key":
        print(json.dumps({"env": "WEBARCHIVER_SECRET_KEY", "value": generate_secret_key()}, indent=2, sort_keys=True))
        return

    if args.command == "readiness-snapshot":
        db = SessionLocal()
        exit_code = 0
        try:
            result = build_readiness_snapshot(db)
        except Exception as exc:
            exit_code = 1
            result = {
                "status": "error",
                "command": "readiness-snapshot",
                "error_kind": type(exc).__name__,
                "message": _redact_secret_values(str(exc)),
            }
        finally:
            db.close()
        print(json.dumps(result, indent=2, sort_keys=True))
        if exit_code:
            raise SystemExit(exit_code)
        return

    if args.command == "bootstrap":
        db = SessionLocal()
        try:
            result = archive_service.bootstrap(db)
        finally:
            db.close()
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "archive-url":
        db = SessionLocal()
        try:
            result = archive_service.capture_url(db, args.url, proxy_id=args.proxy_id)
            db.commit()
        finally:
            db.close()
        print(json.dumps(result, indent=2, sort_keys=True, default=str))
        if args.save_render and result.get("capture_id") is not None:
            kind = str(result.get("capture_kind", "get"))
            capture_id = int(result["capture_id"])
            render_db = SessionLocal()
            try:
                rendered = archive_service.render_capture(
                    render_db, capture_kind=kind, capture_id=capture_id
                )
            finally:
                render_db.close()
            output_path = Path(args.save_render)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(rendered)
            print(f"# render_view[{kind}/{capture_id}] -> {output_path} ({len(rendered)} bytes)")
        return

    if args.command == "replay-capture":
        db = SessionLocal()
        try:
            rendered = archive_service.render_capture(
                db, capture_kind=args.kind, capture_id=args.capture_id
            )
        finally:
            db.close()
        if args.output:
            output_path = Path(args.output)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(rendered)
            print(f"# render_view[{args.kind}/{args.capture_id}] -> {output_path} ({len(rendered)} bytes)")
        else:
            sys.stdout.write(rendered)
        return

    if args.command == "seed-topic":
        from webarchiver.scoring.topic_profile import load_topic_profile

        profile = load_topic_profile(get_settings())
        if args.reset:
            with SessionLocal() as db:
                db.execute(sa_text("DELETE FROM frontier_attempts"))
                db.execute(sa_text("DELETE FROM frontier_ready_queue"))
                db.execute(sa_text("DELETE FROM topic_frontier_states"))
                db.commit()
            print(f"# reset frontier_* tables before seeding topic={profile.canonical_name!r}")
        seeded: list[dict[str, object]] = []
        for seed_url in profile.seed_urls:
            with SessionLocal() as db:
                result = archive_service.capture_url(db, seed_url)
                db.commit()
            seeded.append({"url": seed_url, "result": result})
        summary = {
            "topic": profile.canonical_name,
            "seed_count": len(seeded),
            "seeds": seeded,
        }
        print(json.dumps(summary, indent=2, sort_keys=True, default=str))
        return

    if args.command == "frontier-loop":
        started = time.monotonic()
        iter_count = 0
        status_counts: dict[str, int] = {}
        idle_streak = 0
        last_log = started
        while True:
            elapsed = time.monotonic() - started
            if elapsed >= args.max_seconds:
                stop_reason = "max_seconds"
                break
            if iter_count >= args.max_iterations:
                stop_reason = "max_iterations"
                break
            db = SessionLocal()
            try:
                result = archive_service.run_next_frontier(db)
            except Exception as exc:
                status_counts["exception"] = status_counts.get("exception", 0) + 1
                db.rollback()
                print(f"# iter {iter_count}: exception {type(exc).__name__}: {exc}", flush=True)
                db.close()
                time.sleep(args.idle_sleep_seconds)
                continue
            finally:
                _close_session(db)
            iter_count += 1
            if result is None:
                idle_streak += 1
                status_counts["no_candidates"] = status_counts.get("no_candidates", 0) + 1
                if idle_streak >= 3:
                    stop_reason = "queue_exhausted"
                    break
                time.sleep(args.idle_sleep_seconds)
                continue
            idle_streak = 0
            outcome = str(result.get("status") or result.get("outcome") or "ran")
            status_counts[outcome] = status_counts.get(outcome, 0) + 1
            if iter_count % args.progress_every == 0 or (time.monotonic() - last_log) > 15:
                last_log = time.monotonic()
                print(
                    f"# iter {iter_count} elapsed={int(elapsed)}s "
                    f"status_counts={dict(sorted(status_counts.items()))}",
                    flush=True,
                )
        else:  # pragma: no cover — unreachable
            stop_reason = "unknown"
        elapsed_total = time.monotonic() - started
        summary = {
            "stop_reason": stop_reason,
            "iterations": iter_count,
            "elapsed_seconds": round(elapsed_total, 1),
            "status_counts": status_counts,
        }
        print(json.dumps(summary, indent=2, sort_keys=True))
        return

    if args.command == "topic-summary":
        from webarchiver.scoring.topic_profile import load_topic_profile

        profile = load_topic_profile(get_settings())
        with SessionLocal() as db:
            urls_count = db.execute(sa_text("SELECT count(*) FROM urls")).scalar() or 0
            tfs_count = db.execute(sa_text("SELECT count(*) FROM topic_frontier_states")).scalar() or 0
            ready_count = db.execute(sa_text("SELECT count(*) FROM frontier_ready_queue")).scalar() or 0
            attempts_count = db.execute(sa_text("SELECT count(*) FROM frontier_attempts")).scalar() or 0
            captures_count = db.execute(sa_text("SELECT count(*) FROM get_captures WHERE is_deleted=false")).scalar() or 0
            status_rows = db.execute(
                sa_text(
                    "SELECT crawl_status, count(*) FROM topic_frontier_states GROUP BY crawl_status ORDER BY count(*) DESC"
                )
            ).all()
            score_rows = db.execute(
                sa_text(
                    "SELECT (topic_score / 10) * 10 AS bucket, count(*) "
                    "FROM topic_frontier_states GROUP BY bucket ORDER BY bucket DESC"
                )
            ).all()
            domain_rows = db.execute(
                sa_text(
                    "SELECT ad.apex_hostname, count(*) "
                    "FROM topic_frontier_states tfs "
                    "JOIN urls u ON u.id = tfs.url_id "
                    "JOIN full_domains fd ON fd.id = u.full_domain_id "
                    "JOIN apex_domains ad ON ad.id = fd.apex_domain_id "
                    "GROUP BY ad.apex_hostname ORDER BY count(*) DESC LIMIT 10"
                )
            ).all()
        summary = {
            "topic": profile.canonical_name,
            "totals": {
                "urls": int(urls_count),
                "topic_frontier_states": int(tfs_count),
                "frontier_ready_queue": int(ready_count),
                "frontier_attempts": int(attempts_count),
                "get_captures": int(captures_count),
            },
            "crawl_status": {str(row[0]): int(row[1]) for row in status_rows},
            "topic_score_buckets": [
                {"bucket_low": int(row[0]), "count": int(row[1])} for row in score_rows
            ],
            "top_apex_domains": [
                {"apex": str(row[0]), "count": int(row[1])} for row in domain_rows
            ],
        }
        print(json.dumps(summary, indent=2, sort_keys=True, default=str))
        return

    if args.command == "generate-extractor":
        from webarchiver.application.generated_workflow import GeneratedScriptWorkflow
        from webarchiver.db.models import GetArtifact, GetCapture
        from webarchiver.storage.factory import build_artifact_storage

        workflow = GeneratedScriptWorkflow(archive_service=archive_service)
        samples: list[dict[str, object]] = []
        with SessionLocal() as db:
            storage = build_artifact_storage()
            for capture_id in args.capture_ids:
                capture = (
                    db.query(GetCapture)
                    .filter(GetCapture.id == capture_id, GetCapture.is_deleted.is_(False))
                    .one_or_none()
                )
                if capture is None:
                    parser.error(f"capture {capture_id} not found in get_captures")
                artifact = None
                if capture.artifact_id is not None:
                    artifact = (
                        db.query(GetArtifact)
                        .filter(GetArtifact.id == capture.artifact_id, GetArtifact.is_deleted.is_(False))
                        .one_or_none()
                    )
                if artifact is None:
                    parser.error(f"capture {capture_id} has no usable artifact")
                raw = storage.get_bytes(artifact.storage_path)
                # Reuse render_interpretation's encoding logic so Japanese pages decode.
                from webarchiver.replay.render_interpretation import _decode_with_charset_detection

                content_type = "text/html"
                if isinstance(capture.response_headers_json, dict):
                    for key, value in capture.response_headers_json.items():
                        if isinstance(key, str) and key.lower() == "content-type" and isinstance(value, str):
                            content_type = value
                            break
                decoded, decoded_ok, _ = _decode_with_charset_detection(raw, content_type=content_type)
                if not decoded_ok or decoded is None:
                    parser.error(f"capture {capture_id} payload could not be decoded as text")
                samples.append(
                    {
                        "url": capture.final_url or "",
                        "html": decoded,
                        "content_type": content_type.split(";", 1)[0].strip().lower(),
                        "http_status": capture.http_status,
                        "source_capture_id": capture.id,
                    }
                )
            result = workflow.create_and_optionally_trial(
                db,
                samples=samples,
                suggested_script_name=args.suggested_script_name,
                apex_domain=args.apex_domain,
                trial_urls=args.trial_urls,
                summarize_samples=args.summarize_samples,
                use_generated_spec=args.use_generated_spec,
            )
            db.commit()
        # Trim noisy fields that often crowd the terminal:
        compact = {
            "script_id": result.get("script_id"),
            "script_name": result.get("script_name"),
            "script_path": result.get("script_path"),
            "status": result.get("status"),
            "provider": result.get("provider"),
            "acceptance": result.get("acceptance"),
            "registration": result.get("registration"),
            "evaluation_status": (result.get("evaluation") or {}).get("status")
            if isinstance(result.get("evaluation"), dict) else None,
            "trial_count": len((result.get("evaluation") or {}).get("trial_results", []))
            if isinstance(result.get("evaluation"), dict) else 0,
            "run_id": result.get("run_id"),
            "lineage": result.get("lineage"),
        }
        print(json.dumps(compact, indent=2, sort_keys=True, default=str))
        return

    if args.command == "run-topic":
        from webarchiver.application.generated_workflow import GeneratedScriptWorkflow
        from webarchiver.db.models import GetArtifact, GetCapture
        from webarchiver.replay.render_interpretation import _decode_with_charset_detection
        from webarchiver.storage.factory import build_artifact_storage
        from webarchiver.scoring.topic_profile import load_topic_profile

        topic = load_topic_profile(get_settings())
        run_started = time.monotonic()
        phases: dict[str, object] = {}

        # ---- Phase 1: seed --------------------------------------------------
        if not args.no_seed:
            if args.reset:
                with SessionLocal() as db:
                    db.execute(sa_text("DELETE FROM frontier_attempts"))
                    db.execute(sa_text("DELETE FROM frontier_ready_queue"))
                    db.execute(sa_text("DELETE FROM topic_frontier_states"))
                    db.commit()
            seeded: list[dict[str, object]] = []
            for seed_url in topic.seed_urls:
                with SessionLocal() as db:
                    result = archive_service.capture_url(db, seed_url)
                    db.commit()
                seeded.append({"url": seed_url, "capture_id": result.get("capture_id"),
                               "discovered": (result.get("result") or {}).get("discovered_count")})
            phases["seed"] = {"reset": args.reset, "count": len(seeded), "seeds": seeded}

        # ---- Phase 2: frontier loop ----------------------------------------
        loop_started = time.monotonic()
        iter_count = 0
        status_counts: dict[str, int] = {}
        idle_streak = 0
        while True:
            elapsed = time.monotonic() - loop_started
            if elapsed >= args.max_seconds:
                stop_reason = "max_seconds"
                break
            if iter_count >= args.max_iterations:
                stop_reason = "max_iterations"
                break
            db = SessionLocal()
            try:
                result = archive_service.run_next_frontier(db)
            except Exception as exc:
                status_counts["exception"] = status_counts.get("exception", 0) + 1
                db.rollback()
                _close_session(db)
                print(f"# run-topic loop iter {iter_count}: {type(exc).__name__}: {str(exc)[:120]}", flush=True)
                time.sleep(1.0)
                continue
            finally:
                _close_session(db)
            iter_count += 1
            if result is None:
                idle_streak += 1
                status_counts["no_candidates"] = status_counts.get("no_candidates", 0) + 1
                if idle_streak >= 3:
                    stop_reason = "queue_exhausted"
                    break
                time.sleep(1.0)
                continue
            idle_streak = 0
            outcome = str(result.get("status") or result.get("outcome") or "ran")
            status_counts[outcome] = status_counts.get(outcome, 0) + 1
            if iter_count % 10 == 0:
                print(f"# run-topic loop iter {iter_count} elapsed={int(elapsed)}s "
                      f"status={dict(sorted(status_counts.items()))}", flush=True)
        phases["frontier_loop"] = {
            "stop_reason": stop_reason,
            "iterations": iter_count,
            "elapsed_seconds": round(time.monotonic() - loop_started, 1),
            "status_counts": status_counts,
        }

        # ---- Phase 3: AI extractor generation for top apex domains ---------
        extractor_results: list[dict[str, object]] = []
        codex_available = False
        if not args.no_extractor:
            try:
                from webarchiver.ai.codex_config import resolve_codex_ai_config
                resolve_codex_ai_config()
                codex_available = True
            except Exception:
                codex_available = False
        if not args.no_extractor and codex_available:
            with SessionLocal() as db:
                apex_rows = db.execute(
                    sa_text(
                        "SELECT ad.id AS apex_id, ad.apex_hostname, count(*) AS capture_count "
                        "FROM get_captures gc "
                        "JOIN urls u ON u.id = gc.url_id "
                        "JOIN full_domains fd ON fd.id = u.full_domain_id "
                        "JOIN apex_domains ad ON ad.id = fd.apex_domain_id "
                        "WHERE gc.is_deleted=false "
                        "GROUP BY ad.id, ad.apex_hostname "
                        "HAVING count(*) >= :min_cap "
                        "ORDER BY capture_count DESC "
                        "LIMIT :top "
                    ),
                    {"min_cap": args.extractor_min_captures, "top": args.extractor_top_apex},
                ).all()
            workflow = GeneratedScriptWorkflow(archive_service=archive_service)
            for apex_row in apex_rows:
                apex_id, apex_hostname, capture_count = int(apex_row[0]), str(apex_row[1]), int(apex_row[2])
                # Pick the highest-status capture as sample.
                with SessionLocal() as db:
                    sample_capture_rows = db.execute(
                        sa_text(
                            "SELECT gc.id, gc.final_url, gc.artifact_id, gc.response_headers_json "
                            "FROM get_captures gc "
                            "JOIN urls u ON u.id = gc.url_id "
                            "JOIN full_domains fd ON fd.id = u.full_domain_id "
                            "WHERE fd.apex_domain_id = :apex_id "
                            "  AND gc.is_deleted = false "
                            "  AND gc.artifact_id IS NOT NULL "
                            "  AND gc.http_status BETWEEN 200 AND 299 "
                            "ORDER BY gc.id ASC "
                            "LIMIT 1 "
                        ),
                        {"apex_id": apex_id},
                    ).all()
                if not sample_capture_rows:
                    extractor_results.append({"apex": apex_hostname, "status": "skipped_no_sample"})
                    continue
                sample_row = sample_capture_rows[0]
                sample_capture_id = int(sample_row[0])
                final_url = str(sample_row[1] or "")
                artifact_id = int(sample_row[2])
                headers = sample_row[3] if isinstance(sample_row[3], dict) else {}
                content_type = "text/html"
                for key, value in (headers or {}).items():
                    if isinstance(key, str) and key.lower() == "content-type" and isinstance(value, str):
                        content_type = value
                        break
                storage = build_artifact_storage()
                with SessionLocal() as db:
                    artifact = (
                        db.query(GetArtifact)
                        .filter(GetArtifact.id == artifact_id, GetArtifact.is_deleted.is_(False))
                        .one_or_none()
                    )
                if artifact is None:
                    extractor_results.append({"apex": apex_hostname, "status": "skipped_missing_artifact"})
                    continue
                raw = storage.get_bytes(artifact.storage_path)
                decoded, decoded_ok, _ = _decode_with_charset_detection(raw, content_type=content_type)
                if not decoded_ok or decoded is None:
                    extractor_results.append({"apex": apex_hostname, "status": "skipped_decode_failed"})
                    continue
                script_name = "auto_" + apex_hostname.replace(".", "_").replace("-", "_") + "_extractor"
                samples = [
                    {
                        "url": final_url,
                        "html": decoded,
                        "content_type": content_type.split(";", 1)[0].strip().lower(),
                        "source_capture_id": sample_capture_id,
                    }
                ]
                try:
                    with SessionLocal() as db:
                        ai_result = workflow.create_and_optionally_trial(
                            db,
                            samples=samples,
                            suggested_script_name=script_name,
                            apex_domain=apex_hostname,
                            trial_urls=[final_url],
                        )
                        db.commit()
                except Exception as exc:
                    extractor_results.append({
                        "apex": apex_hostname,
                        "status": "failed",
                        "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                    })
                    continue
                extractor_results.append({
                    "apex": apex_hostname,
                    "capture_count": capture_count,
                    "sample_capture_id": sample_capture_id,
                    "script_id": ai_result.get("script_id"),
                    "script_name": ai_result.get("script_name"),
                    "acceptance": ai_result.get("acceptance"),
                    "run_id": ai_result.get("run_id"),
                })
            phases["extractor_generation"] = {
                "count": len(extractor_results),
                "results": extractor_results,
            }
        elif args.no_extractor:
            phases["extractor_generation"] = {"skipped": True, "reason": "no_extractor_flag"}
        else:
            phases["extractor_generation"] = {"skipped": True, "reason": "codex_unavailable"}

        # ---- Final summary -------------------------------------------------
        with SessionLocal() as db:
            totals = db.execute(
                sa_text(
                    "SELECT (SELECT count(*) FROM urls) urls, "
                    "(SELECT count(*) FROM topic_frontier_states) tfs, "
                    "(SELECT count(*) FROM frontier_ready_queue) ready, "
                    "(SELECT count(*) FROM frontier_attempts) attempts, "
                    "(SELECT count(*) FROM get_captures WHERE is_deleted=false) captures, "
                    "(SELECT count(*) FROM generated_script_runs) gen_runs "
                )
            ).one()
        summary = {
            "topic": topic.canonical_name,
            "elapsed_total_seconds": round(time.monotonic() - run_started, 1),
            "phases": phases,
            "totals": {
                "urls": int(totals[0]),
                "topic_frontier_states": int(totals[1]),
                "frontier_ready_queue": int(totals[2]),
                "frontier_attempts": int(totals[3]),
                "get_captures": int(totals[4]),
                "generated_script_runs": int(totals[5]),
            },
        }
        print(json.dumps(summary, indent=2, sort_keys=True, default=str))
        return

    if args.command == "background-maintenance-daemon":
        try:
            result = run_background_maintenance_daemon(
                max_run_seconds=args.max_run_seconds,
                force_enabled=not args.respect_enabled_env,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "storage-audit":
        db = SessionLocal()
        try:
            if args.delete:
                result = cleanup_orphan_artifacts(
                    db,
                    prefix=args.prefix,
                    limit=args.limit,
                    min_age_seconds=args.min_age_seconds,
                )
            else:
                result = audit_artifact_storage(db, prefix=args.prefix, limit=args.limit)
        finally:
            db.close()
        print(json.dumps(result, indent=2, sort_keys=True))
        return
    if args.command == "search-reindex":
        db = SessionLocal()
        try:
            result = rebuild_search_documents(db, limit=args.limit)
            _commit_session(db)
        except Exception:
            _rollback_session(db)
            raise
        finally:
            db.close()
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "artifact-storage-missing-reference-repair":
        db = SessionLocal()
        try:
            result = repair_missing_artifact_storage_references(
                db,
                prefix=args.prefix,
                limit=args.limit,
                apply_repairs=args.apply,
            )
            _commit_session(db)
        except ValueError as exc:
            _rollback_session(db)
            parser.error(str(exc))
        except Exception:
            _rollback_session(db)
            raise
        finally:
            _close_session(db)
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "frontier-reclaim-expired-claims":
        db = SessionLocal()
        try:
            rows = archive_service.frontier_runner.reclaim_expired_ready_queue_claims(db, limit=args.limit)
            result = {
                "expired_claim_count": len(rows),
                "items": [_serialize_frontier_claim_marker(row) for row in rows],
            }
        finally:
            db.close()
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "frontier-worker-daemon":
        try:
            result = run_frontier_worker_daemon(
                worker_id=args.worker_id,
                shard_id=args.shard_id,
                crawl_job_id=args.crawl_job_id,
                tick_interval_seconds=args.tick_interval_seconds,
                lease_duration_seconds=args.lease_duration_seconds,
                heartbeat_interval_seconds=args.heartbeat_interval_seconds,
                worker_lease_generation=args.worker_lease_generation,
                host_partition_id=args.host_partition_id,
                worker_set_hash=args.worker_set_hash,
                max_ticks=args.max_ticks,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, sort_keys=True))
        return

    if args.command == "serve":
        uvicorn.run(app, host=args.host or settings.host, port=args.port or settings.port)
        return

    parser.error(f"Unknown command: {args.command}")


def build_ai_provider_smoke(*, provider: object | None = None) -> dict[str, object]:
    provider = provider or ClaudeProvider()
    provider_status = _provider_status_for_smoke(provider)
    try:
        result = provider.summarize_page(dict(_AI_PROVIDER_SMOKE_SNAPSHOT))
    except Exception as exc:
        return {
            "status": "error",
            "stage": "summarize_page",
            "error_kind": type(exc).__name__,
            "message": _redact_secret_values(str(exc)),
            "provider_status": provider_status,
        }
    summary = str(result.get("summary") or "").strip() if isinstance(result, dict) else ""
    prompt = result.get("prompt") if isinstance(result, dict) else {}
    lineage = result.get("lineage") if isinstance(result, dict) else {}
    public_lineage = _public_mapping(lineage if isinstance(lineage, dict) else {})
    public_prompt = {
        "key": prompt.get("key") if isinstance(prompt, dict) else None,
        "version": prompt.get("version") if isinstance(prompt, dict) else None,
        "schema_name": prompt.get("schema_name") if isinstance(prompt, dict) else None,
    }
    if not summary:
        return {
            "status": "error",
            "stage": result.get("stage") if isinstance(result, dict) else "summarize_page",
            "error_kind": "InvalidProviderOutput",
            "message": "AI provider smoke response did not include a non-empty summary",
            "provider": result.get("provider") if isinstance(result, dict) else None,
            "model": result.get("model") if isinstance(result, dict) else None,
            "summary_present": False,
            "summary_length": 0,
            "lineage": public_lineage,
            "prompt": public_prompt,
            "provider_status": provider_status,
        }
    return {
        "status": result.get("status") if isinstance(result, dict) else "unknown",
        "stage": result.get("stage") if isinstance(result, dict) else "summarize_page",
        "provider": result.get("provider") if isinstance(result, dict) else None,
        "model": result.get("model") if isinstance(result, dict) else None,
        "summary_present": True,
        "summary_length": len(summary),
        "confidence": result.get("confidence") if isinstance(result, dict) else None,
        "lineage": public_lineage,
        "prompt": public_prompt,
        "provider_status": provider_status,
    }


def generate_secret_key() -> str:
    return issue_claim_token().token


def _read_json_file(path: str) -> dict[str, object]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("JSON file must contain an object")
    return payload


def build_productization_gate(
    *,
    provider_status_fn=build_ai_provider_status,
    smoke_fn=build_ai_provider_smoke,
    readiness_snapshot_fn=None,
) -> dict[str, object]:
    provider_status = provider_status_fn()
    smoke = smoke_fn()
    try:
        readiness = (readiness_snapshot_fn or _build_readiness_snapshot_for_gate)()
    except Exception as exc:
        readiness = {
            "status": "error",
            "error_kind": type(exc).__name__,
            "message": _redact_secret_values(str(exc)),
        }
    ai_provider_configured = (
        isinstance(provider_status, dict)
        and provider_status.get("status") == "configured"
        and bool(provider_status.get("api_key_configured"))
    )
    ai_provider_live_smoke = (
        isinstance(smoke, dict)
        and smoke.get("status") != "error"
        and bool(smoke.get("summary_present"))
    )
    readiness_snapshot_ready = _readiness_snapshot_ready(readiness)
    checks = {
        "ai_provider_configured": ai_provider_configured,
        "ai_provider_live_smoke": ai_provider_live_smoke,
        "readiness_snapshot_ready": readiness_snapshot_ready,
    }
    reasons: list[str] = []
    if not ai_provider_configured:
        reasons.append("AI provider is not configured")
    if not ai_provider_live_smoke:
        reasons.append("AI provider live smoke failed")
    if not readiness_snapshot_ready:
        reasons.append("Readiness snapshot failed" if _is_error_payload(readiness) else "Readiness snapshot is not ready")
    if not reasons:
        reasons.append("Productization gate checks are ready")
    return {
        "status": "ready" if all(checks.values()) else "not_ready",
        "checks": checks,
        "reasons": reasons,
        "ai_provider": _sanitize_public_payload(provider_status),
        "ai_provider_smoke": _sanitize_public_payload(smoke),
        "readiness": _sanitize_public_payload(readiness),
    }


def _build_readiness_snapshot_for_gate() -> dict[str, object]:
    db = SessionLocal()
    try:
        return build_readiness_snapshot(db)
    finally:
        db.close()


def _readiness_snapshot_ready(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    summary = payload.get("readiness_summary")
    return isinstance(summary, dict) and summary.get("status") == "ready"


def _is_error_payload(payload: object) -> bool:
    return isinstance(payload, dict) and payload.get("status") == "error"


def run_background_maintenance_daemon(
    *,
    max_run_seconds: float | None = None,
    force_enabled: bool = True,
    service: object | None = None,
    service_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict[str, object]:
    return asyncio.run(
        _run_background_maintenance_daemon_async(
            max_run_seconds=max_run_seconds,
            force_enabled=force_enabled,
            service=service,
            service_factory=service_factory,
            sleep_fn=sleep_fn,
        )
    )


async def _run_background_maintenance_daemon_async(
    *,
    max_run_seconds: float | None,
    force_enabled: bool,
    service: object | None,
    service_factory: Callable[[], object] | None,
    sleep_fn: Callable[[float], Awaitable[None]],
) -> dict[str, object]:
    if max_run_seconds is not None and max_run_seconds < 0:
        raise ValueError("max_run_seconds must be >= 0")
    if not isinstance(force_enabled, bool):
        raise ValueError("force_enabled must be a boolean")
    if service is None:
        if service_factory is None:
            from webarchiver.api.background_maintenance import build_default_background_maintenance_service

            service_factory = build_default_background_maintenance_service
        service = service_factory()
    config = getattr(service, "config", None)
    if force_enabled and config is not None:
        setattr(config, "enabled", True)
    status_snapshot = getattr(service, "status_snapshot")
    start = getattr(service, "start")
    stop = getattr(service, "stop")
    started_at = datetime.now(UTC)
    initial_status = _sanitize_public_payload(status_snapshot())
    status = "stopped"
    try:
        await start()
        if max_run_seconds is None:
            while True:
                await sleep_fn(3600.0)
        else:
            await sleep_fn(max_run_seconds)
        status = "stopped_after_max_run_seconds" if max_run_seconds is not None else "stopped"
    except KeyboardInterrupt:
        status = "interrupted"
    finally:
        await stop()
    stopped_at = datetime.now(UTC)
    final_status = _sanitize_public_payload(status_snapshot())
    return {
        "profile": "background-maintenance-daemon-run-v1",
        "status": status,
        "force_enabled": force_enabled,
        "max_run_seconds": max_run_seconds,
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "initial_background_maintenance": initial_status,
        "final_background_maintenance": final_status,
        "limitations": [
            "single_process_background_maintenance_daemon",
            "reuses_background_maintenance_service_loops",
            "not_leader_election",
            "not_distributed_worker_cluster",
            "not_exactly_once_worker_runtime",
        ],
    }


def run_frontier_worker_daemon(
    *,
    worker_id: str,
    shard_id: int,
    crawl_job_id: int | None = None,
    tick_interval_seconds: float = 1.0,
    lease_duration_seconds: int = 30,
    heartbeat_interval_seconds: int = 10,
    worker_lease_generation: int | None = None,
    host_partition_id: int | None = None,
    worker_set_hash: str | None = None,
    max_ticks: int | None = None,
    runner: object | None = None,
    session_factory: Callable[[], object] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    worker_id = _validate_worker_daemon_request(
        worker_id=worker_id,
        shard_id=shard_id,
        crawl_job_id=crawl_job_id,
        tick_interval_seconds=tick_interval_seconds,
        lease_duration_seconds=lease_duration_seconds,
        heartbeat_interval_seconds=heartbeat_interval_seconds,
        worker_lease_generation=worker_lease_generation,
        host_partition_id=host_partition_id,
        max_ticks=max_ticks,
    )
    runner = runner or archive_service.frontier_runner
    session_factory = session_factory or SessionLocal
    acquired_worker_lease: dict[str, object] | None = None
    active_generation = worker_lease_generation
    if active_generation is None:
        db = session_factory()
        try:
            lease = runner.acquire_frontier_worker_lease(
                db,
                worker_id=worker_id,
                shard_id=shard_id,
                host_partition_id=host_partition_id,
                worker_set_hash=worker_set_hash,
                lease_duration_seconds=lease_duration_seconds,
                heartbeat_interval_seconds=heartbeat_interval_seconds,
            )
        finally:
            _close_session(db)
        active_generation = getattr(lease, "lease_generation", None)
        if not isinstance(active_generation, int) or isinstance(active_generation, bool) or active_generation < 1:
            raise ValueError("acquired worker lease did not include a valid lease_generation")
        acquired_worker_lease = _serialize_frontier_worker_lease(lease)

    started_at = datetime.now(UTC)
    tick_count = 0
    tick_status_counts: dict[str, int] = {}
    last_tick: object | None = None
    status = "stopped"
    try:
        while max_ticks is None or tick_count < max_ticks:
            db = session_factory()
            try:
                tick = runner.frontier_worker_tick(
                    db,
                    worker_id=worker_id,
                    shard_id=shard_id,
                    worker_lease_generation=active_generation,
                    crawl_job_id=crawl_job_id,
                )
            finally:
                _close_session(db)
            safe_tick = _sanitize_public_payload(tick)
            last_tick = safe_tick
            tick_count += 1
            tick_status = str(tick.get("status") if isinstance(tick, dict) else "unknown")
            tick_status_counts[tick_status] = tick_status_counts.get(tick_status, 0) + 1
            if max_ticks is None or tick_count < max_ticks:
                sleep_fn(tick_interval_seconds)
    except KeyboardInterrupt:
        status = "interrupted"
    else:
        status = "stopped_after_max_ticks" if max_ticks is not None else "stopped"
    stopped_at = datetime.now(UTC)
    return {
        "profile": "frontier-worker-daemon-run-v1",
        "status": status,
        "worker_id": worker_id,
        "shard_id": shard_id,
        "crawl_job_id": crawl_job_id,
        "worker_lease_generation": active_generation,
        "acquired_worker_lease": acquired_worker_lease,
        "tick_interval_seconds": tick_interval_seconds,
        "tick_count": tick_count,
        "tick_status_counts": tick_status_counts,
        "started_at": started_at.isoformat(),
        "stopped_at": stopped_at.isoformat(),
        "last_tick": last_tick,
        "limitations": [
            "single_process_worker_daemon",
            "requires_explicit_shard_assignment",
            "not_distributed_worker_cluster",
            "not_auto_rebalance",
            "not_leader_election",
            "not_exactly_once_worker_runtime",
        ],
    }


def _notification_webhook_readiness_profile(
    *,
    profile: str,
    command: str,
    limitation: str,
    supported_sender_commands: list[str] | None = None,
    webhook_url: str | None,
    webhook_url_env: str | None,
    webhook_url_file: str | None,
    allow_insecure_http: bool,
    timeout_seconds: int,
    require_webhook_url: bool,
) -> dict[str, object]:
    blockers: list[str] = []
    warnings: list[str] = []
    resolved_webhook_url: str | None = None
    webhook_url_source: str | None = None
    webhook_scheme: str | None = None

    if not isinstance(allow_insecure_http, bool):
        blockers.append("allow_insecure_http_must_be_boolean")
    if isinstance(timeout_seconds, bool) or not 1 <= timeout_seconds <= 30:
        blockers.append("timeout_seconds_out_of_range")

    sources = [
        source
        for source, value in (
            ("argument", webhook_url),
            ("environment", webhook_url_env),
            ("file", webhook_url_file),
        )
        if isinstance(value, str) and value.strip()
    ]
    if len(sources) > 1:
        blockers.append("multiple_webhook_url_sources")
    elif not sources:
        if require_webhook_url:
            blockers.append("webhook_url_source_missing")
    else:
        webhook_url_source = sources[0]
        value: str | None = None
        if webhook_url_source == "argument":
            value = webhook_url.strip() if isinstance(webhook_url, str) else None
        elif webhook_url_source == "environment":
            try:
                env_name = _required_trimmed_text(webhook_url_env, field_name="webhook_url_env", max_length=255)
            except ValueError:
                blockers.append("webhook_url_env_invalid")
            else:
                env_value = os.environ.get(env_name)
                if isinstance(env_value, str) and env_value.strip():
                    value = env_value.strip()
                else:
                    blockers.append("webhook_url_env_unset_or_empty")
        else:
            try:
                file_path = _required_trimmed_text(webhook_url_file, field_name="webhook_url_file", max_length=2048)
            except ValueError:
                blockers.append("webhook_url_file_invalid")
            else:
                try:
                    value = Path(file_path).read_text(encoding="utf-8").strip()
                except (OSError, UnicodeError):
                    blockers.append("webhook_url_file_unreadable")
                if value == "":
                    blockers.append("webhook_url_file_empty")
        if value:
            try:
                resolved_webhook_url, parsed_url = _validated_cli_webhook_url(
                    value,
                    allow_insecure_http=allow_insecure_http,
                )
                webhook_scheme = parsed_url.scheme
            except ValueError as exc:
                message = str(exc)
                if "use https" in message:
                    blockers.append("webhook_url_insecure_http_blocked")
                elif "absolute https URL" in message:
                    blockers.append("webhook_url_not_absolute_http_url")
                else:
                    blockers.append("webhook_url_invalid")

    if allow_insecure_http:
        warnings.append("insecure_http_allowed_for_local_testing")
    readiness_status = "ready" if not blockers else "blocked"
    return {
        "profile": profile,
        "readiness_status": readiness_status,
        "webhook_url_source": webhook_url_source,
        "webhook_url_hash_prefix": _stable_hash_prefix(resolved_webhook_url) if resolved_webhook_url else None,
        "webhook_scheme": webhook_scheme,
        "webhook_url_returned": False,
        "raw_webhook_url_source_returned": False,
        "allow_insecure_http": allow_insecure_http,
        "timeout_seconds": timeout_seconds,
        "blockers": blockers,
        "warnings": warnings,
        "execution_policy": {
            "local_configuration_only": True,
            "notification_delivery_performed": False,
            "database_session_opened": False,
            "notification_claim_performed": False,
            "claim_token_returned": False,
            "webhook_url_required": require_webhook_url,
            "webhook_url_returned": False,
            "raw_webhook_url_source_returned": False,
            "webhook_url_hash_only_returned": True,
        },
        "required_sender_contract": {
            "command": command,
            "supported_sender_commands": supported_sender_commands or [command],
            "supported_webhook_url_sources": ["argument", "environment", "file"],
            "default_scheme": "https",
            "timeout_seconds_min": 1,
            "timeout_seconds_max": 30,
        },
        "limitations": [
            limitation,
            "local_configuration_only",
            "does_not_send_webhook",
            "does_not_claim_notification",
            "does_not_open_database_session",
            "webhook_url_hash_only_returned",
            "not_secret_manager",
            "not_token_rotation",
            "not_alertmanager_delivery",
            "not_distributed_notification_worker_fleet",
            "raw_webhook_urls_not_returned",
            "raw_webhook_url_sources_not_returned",
        ],
    }


def _merge_counter_dict(target: dict[str, int], source: object) -> None:
    if not isinstance(source, dict):
        return
    for key, value in source.items():
        if isinstance(key, str) and isinstance(value, int) and not isinstance(value, bool):
            target[key] = target.get(key, 0) + value


def _validated_cli_webhook_url(webhook_url: str | None, *, allow_insecure_http: bool = False) -> tuple[str, ParseResult]:
    webhook_url_text = _required_trimmed_text(webhook_url, field_name="webhook_url", max_length=2048)
    parsed_url = urlparse(webhook_url_text)
    if parsed_url.scheme not in {"https", "http"} or not parsed_url.netloc:
        raise ValueError("webhook_url must be an absolute https URL")
    if parsed_url.scheme != "https" and not allow_insecure_http:
        raise ValueError("webhook_url must use https unless allow_insecure_http is true")
    return webhook_url_text, parsed_url


def _resolve_cli_webhook_url(
    *,
    webhook_url: str | None,
    webhook_url_env: str | None,
    webhook_url_file: str | None,
    require_value: bool,
    allow_insecure_http: bool = False,
) -> tuple[str | None, str | None]:
    sources = [
        source
        for source, value in (
            ("argument", webhook_url),
            ("environment", webhook_url_env),
            ("file", webhook_url_file),
        )
        if isinstance(value, str) and value.strip()
    ]
    if len(sources) > 1:
        raise ValueError("provide only one of webhook_url, webhook_url_env, or webhook_url_file")
    if not sources:
        if require_value:
            raise ValueError("webhook_url is required")
        return None, None
    source = sources[0]
    if source == "argument":
        value = webhook_url
    elif source == "environment":
        env_name = _required_trimmed_text(webhook_url_env, field_name="webhook_url_env", max_length=255)
        value = os.environ.get(env_name)
        if not isinstance(value, str) or not value.strip():
            raise ValueError("webhook_url_env is unset or empty")
    else:
        file_path = _required_trimmed_text(webhook_url_file, field_name="webhook_url_file", max_length=2048)
        try:
            value = Path(file_path).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError) as exc:
            raise ValueError("webhook_url_file_unreadable") from exc
        if not value:
            raise ValueError("webhook_url_file_empty")
    webhook_url_text, _parsed_url = _validated_cli_webhook_url(value, allow_insecure_http=allow_insecure_http)
    return webhook_url_text, source


def _required_trimmed_text(value: object, *, field_name: str, max_length: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} is required")
    normalized = value.strip()
    if len(normalized) > max_length:
        raise ValueError(f"{field_name} must be <= {max_length} characters")
    return normalized


def _optional_trimmed_text(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


def _stable_hash_prefix(value: object, *, length: int = 16) -> str:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:length]


def _httpx_response_json_object(response: object) -> dict[str, object]:
    json_fn = getattr(response, "json", None)
    if not callable(json_fn):
        return {}
    try:
        payload = json_fn()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _validate_worker_daemon_request(
    *,
    worker_id: str,
    shard_id: int,
    crawl_job_id: int | None,
    tick_interval_seconds: float,
    lease_duration_seconds: int,
    heartbeat_interval_seconds: int,
    worker_lease_generation: int | None,
    host_partition_id: int | None,
    max_ticks: int | None,
) -> str:
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id is required")
    if isinstance(shard_id, bool) or shard_id < 0:
        raise ValueError("shard_id must be >= 0")
    if crawl_job_id is not None and (isinstance(crawl_job_id, bool) or crawl_job_id < 1):
        raise ValueError("crawl_job_id must be >= 1")
    if tick_interval_seconds <= 0:
        raise ValueError("tick_interval_seconds must be > 0")
    if isinstance(lease_duration_seconds, bool) or lease_duration_seconds < 1:
        raise ValueError("lease_duration_seconds must be >= 1")
    if isinstance(heartbeat_interval_seconds, bool) or heartbeat_interval_seconds < 1:
        raise ValueError("heartbeat_interval_seconds must be >= 1")
    if heartbeat_interval_seconds > lease_duration_seconds:
        raise ValueError("heartbeat_interval_seconds must be <= lease_duration_seconds")
    if (
        worker_lease_generation is not None
        and (isinstance(worker_lease_generation, bool) or worker_lease_generation < 1)
    ):
        raise ValueError("worker_lease_generation must be >= 1")
    if host_partition_id is not None and (isinstance(host_partition_id, bool) or host_partition_id < 0):
        raise ValueError("host_partition_id must be >= 0")
    if max_ticks is not None and (isinstance(max_ticks, bool) or max_ticks < 1):
        raise ValueError("max_ticks must be >= 1")
    return worker_id.strip()


def _public_mapping(payload: dict[str, object]) -> dict[str, object]:
    return {
        key: value
        for key, value in payload.items()
        if not any(marker in key.lower() for marker in _SENSITIVE_KEY_MARKERS)
    }


def _nested_payload_writer_result(value: object) -> object | None:
    if not isinstance(value, dict):
        return None
    direct = value.get("payload_writer_result")
    if isinstance(direct, dict):
        return direct
    extraction = value.get("extraction_result")
    if isinstance(extraction, dict) and isinstance(extraction.get("payload_writer_result"), dict):
        return extraction.get("payload_writer_result")
    return None


def _nested_payload_written(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    if value.get("payload_written") is True:
        return True
    extraction = value.get("extraction_result")
    return isinstance(extraction, dict) and extraction.get("payload_written") is True


def _nested_payload_bytes_read(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    if value.get("payload_bytes_read") is True:
        return True
    extraction = value.get("extraction_result")
    return isinstance(extraction, dict) and extraction.get("payload_bytes_read") is True


def _sanitize_public_payload(value: object) -> object:
    if isinstance(value, dict):
        return {
            str(key): _sanitize_public_payload(item)
            for key, item in value.items()
            if not _is_sensitive_payload_key(str(key))
        }
    if isinstance(value, list):
        return [_sanitize_public_payload(item) for item in value]
    if isinstance(value, str):
        return _redact_secret_values(value)
    return value


def _is_sensitive_payload_key(key: str) -> bool:
    key_lower = key.lower()
    if key_lower in {"api_key_configured", "api_key_source"}:
        return False
    return key_lower in {
        "api_key",
        "secret",
        "token",
        "password",
        "worker_id",
        "worker_identity",
        "claimed_by",
    } or key_lower.endswith("_token")


def _redact_secret_values(text: str) -> str:
    return _SECRET_VALUE_PATTERN.sub("[REDACTED]", text)


def _provider_status_for_smoke(provider: object) -> dict[str, object]:
    config_resolver = getattr(provider, "_config_resolver", None)
    if not callable(config_resolver):
        return build_ai_provider_status()
    return build_ai_provider_status(config_resolver=config_resolver)


def _public_settings_payload(settings: object) -> dict[str, object]:
    payload = settings.model_dump()
    return {
        key: "[REDACTED]" if key in _SENSITIVE_CONFIG_FIELDS and value is not None else value
        for key, value in payload.items()
    }


def _serialize_frontier_claim_marker(row: object) -> dict[str, object]:
    expires_at = getattr(row, "expires_at", None)
    finished_at = getattr(row, "finished_at", None)
    created_at = getattr(row, "created_at", None)
    return {
        "claim_marker_id": getattr(row, "id", None),
        "url_id": getattr(row, "url_id", None),
        "status": getattr(row, "status", None),
        "claim_expires_at": expires_at.isoformat() if expires_at else None,
        "finished_at": finished_at.isoformat() if finished_at else None,
        "result": getattr(row, "result_json", None),
        "created_at": created_at.isoformat() if created_at else None,
        "source": "frontier_ready_queue.row_key_json.claim",
    }


def _serialize_frontier_worker_lease(row: object) -> dict[str, object]:
    acquired_at = getattr(row, "acquired_at", None)
    renewed_at = getattr(row, "renewed_at", None)
    expires_at = getattr(row, "expires_at", None)
    created_at = getattr(row, "created_at", None)
    updated_at = getattr(row, "updated_at", None)
    return {
        "id": getattr(row, "id", None),
        "worker_id": getattr(row, "worker_id", None),
        "shard_id": getattr(row, "shard_id", None),
        "host_partition_id": getattr(row, "host_partition_id", None),
        "lease_generation": getattr(row, "lease_generation", None),
        "status": getattr(row, "status", None),
        "acquired_at": acquired_at.isoformat() if acquired_at else None,
        "renewed_at": renewed_at.isoformat() if renewed_at else None,
        "expires_at": expires_at.isoformat() if expires_at else None,
        "lease_duration_seconds": getattr(row, "lease_duration_seconds", None),
        "heartbeat_interval_seconds": getattr(row, "heartbeat_interval_seconds", None),
        "transition_count": getattr(row, "transition_count", None),
        "worker_set_hash": getattr(row, "worker_set_hash", None),
        "lease": getattr(row, "lease_json", None),
        "created_at": created_at.isoformat() if created_at else None,
        "updated_at": updated_at.isoformat() if updated_at else None,
    }


def _close_session(session: object | None) -> None:
    if session is None:
        return
    close = getattr(session, "close", None)
    if callable(close):
        close()


def _commit_session(session: object | None) -> None:
    if session is None:
        return
    commit = getattr(session, "commit", None)
    if callable(commit):
        commit()


def _rollback_session(session: object | None) -> None:
    if session is None:
        return
    rollback = getattr(session, "rollback", None)
    if callable(rollback):
        rollback()


if __name__ == "__main__":
    main()
