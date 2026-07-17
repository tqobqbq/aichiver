from __future__ import annotations

import argparse


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="WebArchiver CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve_parser = subparsers.add_parser("serve", help="Run the API server")
    serve_parser.add_argument("--host", default=None)
    serve_parser.add_argument("--port", type=int, default=None)

    subparsers.add_parser("print-config", help="Print resolved configuration")
    subparsers.add_parser("validate-config", help="Validate the active topic profile and URL filter policy")
    route_inventory_parser = subparsers.add_parser(
        "route-inventory",
        help="Print mounted FastAPI route inventory or write it as Markdown",
    )
    route_inventory_parser.add_argument("--output", default=None)
    subparsers.add_parser("ai-provider-status", help="Print sanitized AI provider configuration status")
    ai_provider_smoke_parser = subparsers.add_parser(
        "ai-provider-smoke",
        help="Run an explicit AI provider probe",
    )
    ai_provider_smoke_parser.add_argument(
        "--mode",
        choices=("version", "small-prompt", "site-ai-agent-preflight"),
        default="version",
    )
    ai_response_cache_parser = subparsers.add_parser(
        "ai-response-cache-maintenance",
        help="Inspect and optionally remove invalid local JSON AI response cache entries",
    )
    ai_response_cache_parser.add_argument("--cache-dir", default=None)
    ai_response_cache_parser.add_argument("--ttl-seconds", type=int, default=None)
    ai_response_cache_parser.add_argument("--max-entry-bytes", type=int, default=None)
    ai_response_cache_parser.add_argument("--limit", type=int, default=100)
    ai_response_cache_parser.add_argument("--apply", action="store_true")
    ai_response_cache_clear_parser = subparsers.add_parser(
        "ai-response-cache-clear",
        help="Delete local JSON AI response cache entries after explicit confirmation",
    )
    ai_response_cache_clear_parser.add_argument("--cache-dir", default=None)
    ai_response_cache_clear_parser.add_argument("--i-understand-cache-loss", action="store_true")
    subparsers.add_parser("productization-gate", help="Run the productization release gate checks")
    subparsers.add_parser("schema-drift-check", help="Compare the configured database schema to ORM metadata")
    reset_schema_parser = subparsers.add_parser(
        "reset-local-schema",
        help="Destructively rebuild the configured database schema from ORM metadata",
    )
    reset_schema_parser.add_argument(
        "--i-understand-data-loss",
        action="store_true",
        help="Required acknowledgement; drops all WebArchiver tables before recreating them",
    )
    reset_schema_parser.add_argument(
        "--bootstrap",
        action="store_true",
        help="Run bootstrap after recreating the schema",
    )
    subparsers.add_parser("generate-secret-key", help="Generate a WEBARCHIVER_SECRET_KEY value")
    subparsers.add_parser("readiness-snapshot", help="Print readiness snapshot from the configured database")
    subparsers.add_parser(
        "bootstrap",
        help="Create tables, seed codebooks, and register baseline scripts",
    )
    subparsers.add_parser(
        "provision-site-ai-role",
        help="Apply the idempotent site_ai_agent low-privilege DB grants (read-all + temp tables)",
    )
    archive_url_parser = subparsers.add_parser(
        "archive-url",
        help="Archive a single URL end-to-end (capture + persist + render readiness)",
    )
    archive_url_parser.add_argument("url", help="URL to archive")
    archive_url_parser.add_argument(
        "--proxy-url",
        default=None,
        help="Optional one-off proxy URL to route this capture through",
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
        help="Reset get_urls frontier columns (scores/attempt stamps) before seeding",
    )
    frontier_loop_parser = subparsers.add_parser(
        "frontier-loop",
        help="Run FrontierRunner.run_next() in a loop with simple progress output",
    )
    frontier_loop_parser.add_argument(
        "--max-iterations",
        type=int,
        default=None,
        help=(
            "Optional diagnostic bound on total dispatched sweep items and plan slices; "
            "the default frontier loop is resident"
        ),
    )
    frontier_loop_parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help=(
            "Crawl with a thread pool of N workers (fixed-window admission at send time); "
            "0 = single-threaded loop (default: WEBARCHIVER_CRAWL_WORKERS)"
        ),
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
    plan_run_parser = subparsers.add_parser(
        "plan-run",
        help="Run due active-crawl plan slices (manual tick / external cron fallback)",
    )
    plan_run_parser.add_argument(
        "--plan-id",
        type=int,
        default=None,
        help="Run this specific plan now regardless of next_run_at",
    )
    plan_run_parser.add_argument(
        "--max-plans",
        type=int,
        default=1,
        help="Run at most this many due plan slices (default 1)",
    )
    plan_run_parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "With --plan-id, run a paused, degraded, or completed plan once for diagnosis; "
            "does not resume or change its schedule"
        ),
    )
    plan_run_parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=None,
        help="Override the plan subprocess wall-clock timeout (within platform bounds)",
    )
    plan_run_parser.add_argument(
        "--no-progress-timeout-seconds",
        type=float,
        default=None,
        help="Override the cooperative no-progress timeout (within platform bounds)",
    )
    subparsers.add_parser(
        "topic-summary",
        help="Print frontier topology and topic score distribution for the active topic profile",
    )
    mine_terms_parser = subparsers.add_parser(
        "mine-topic-terms-content",
        help="Offline: mine contrastive topic-term candidates from captured page text into the review queue",
    )
    mine_terms_parser.add_argument(
        "--per-corpus-limit",
        type=int,
        default=2000,
        help="Max pages sampled per corpus (positive/background) per run (default 2000)",
    )
    mine_terms_parser.add_argument(
        "--top-k",
        type=int,
        default=100,
        help="Max new candidate terms to propose this run (default 100)",
    )
    run_topic_parser = subparsers.add_parser(
        "run-topic",
        help="Integrated entrypoint: seed-topic + frontier-loop + auto generate-extractor for top apex domains",
    )
    run_topic_parser.add_argument(
        "--max-seconds",
        type=float,
        default=600.0,
        help="Time limit for the frontier loop phase (default 600s)",
    )
    run_topic_parser.add_argument(
        "--max-iterations",
        type=int,
        default=100,
        help="Iteration limit for the frontier loop phase (default 100)",
    )
    run_topic_parser.add_argument(
        "--reset",
        action="store_true",
        help="Reset get_urls frontier columns (scores/attempt stamps) before seeding",
    )
    run_topic_parser.add_argument(
        "--no-seed",
        action="store_true",
        help="Skip the seed-topic phase (assume urls already seeded)",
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
    codec_profile_parser = subparsers.add_parser(
        "codec-hot-path-profile",
        help="Profile routed codec assert_extract wall-clock behavior for a supplied HTML file",
    )
    codec_profile_parser.add_argument("--package-dir", required=True)
    codec_profile_parser.add_argument("--script-path", required=True)
    codec_profile_parser.add_argument("--html-file", required=True)
    codec_profile_parser.add_argument("--iterations", type=int, default=5)
    codec_profile_parser.add_argument("--warmup", type=int, default=1)
    codec_profile_parser.add_argument("--verify-round-trip", action="store_true")
    script_doctor_parser = subparsers.add_parser(
        "script-doctor",
        help="Validate imports, hooks, metadata, and capability declarations for a script",
    )
    script_doctor_parser.add_argument("script_path")
    storage_audit_parser = subparsers.add_parser(
        "storage-audit",
        help="Audit artifact storage references and optionally delete orphaned objects",
    )
    storage_audit_parser.add_argument("--prefix", default=None)
    storage_audit_parser.add_argument("--limit", type=int, default=100)
    storage_audit_parser.add_argument("--delete", action="store_true")
    storage_audit_parser.add_argument("--min-age-seconds", type=int, default=0)
    storage_health_parser = subparsers.add_parser(
        "storage-health",
        help="Print a bounded artifact storage health snapshot",
    )
    storage_health_parser.add_argument("--prefix", default=None)
    worker_preflight_parser = subparsers.add_parser(
        "worker-preflight",
        help="Check worker isolation configuration and optionally probe trial DB schema permissions",
    )
    worker_preflight_parser.add_argument("--check-db", action="store_true")
    subparsers.add_parser(
        "site-ai-agent-preflight",
        help="Check CLI-agent, MCP, draft-root, git, and quota prerequisites for site-AI generation",
    )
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

    return parser
