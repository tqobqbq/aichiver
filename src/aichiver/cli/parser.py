from __future__ import annotations

import argparse
import math


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def _positive_seconds(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed) or parsed <= 0:
        raise argparse.ArgumentTypeError("must be positive and finite")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Aichiver CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve_parser = subparsers.add_parser("serve", help="Run the API server")
    serve_parser.add_argument("--host", default=None)
    serve_parser.add_argument("--port", type=int, default=None)

    subparsers.add_parser("print-config", help="Print resolved configuration")
    subparsers.add_parser(
        "route-inventory", help="Print the mounted HTTP route inventory as Markdown",
    )
    subparsers.add_parser(
        "productization-gate",
        help=(
            "Offline check: deep execution readiness including "
            "Artifact storage, the no-model authoring preflight, and the topic "
            "profile, learning policy and reference sample files"
        ),
    )
    reset_schema_parser = subparsers.add_parser(
        "reset-local-schema",
        help="Destructively rebuild the configured database schema from ORM metadata",
    )
    reset_schema_parser.add_argument(
        "--i-understand-data-loss",
        action="store_true",
        help="Required acknowledgement; drops all Aichiver tables before recreating them",
    )
    reset_schema_parser.add_argument(
        "--bootstrap",
        action="store_true",
        help="Run bootstrap after recreating the schema",
    )
    subparsers.add_parser(
        "maintain",
        help=(
            "Reclaim package-store garbage and run Git GC while serve is "
            "stopped"
        ),
    )
    subparsers.add_parser("readiness-snapshot", help="Read readiness from the serving application")
    subparsers.add_parser(
        "bootstrap",
        help="Seed the required default package after Alembic upgrade",
    )
    archive_url_parser = subparsers.add_parser(
        "archive-url",
        help="Archive a single URL end-to-end (capture + persist + render readiness)",
    )
    archive_url_parser.add_argument("url", help="URL to archive")
    archive_url_parser.add_argument("--method", choices=("get", "post"), default="get")
    archive_url_parser.add_argument("--body", default="", help="POST request body")
    archive_url_parser.add_argument("--content-type", default=None)
    archive_url_parser.add_argument(
        "--max-seconds", type=_positive_seconds, default=300.0,
        help="Server operation deadline in seconds (default 300s)",
    )
    archive_url_parser.add_argument(
        "--proxy-url",
        default=None,
        help="Optional one-off proxy URL to route this capture through",
    )
    replay_capture_parser = subparsers.add_parser(
        "replay-capture",
        help="Write a stored capture's decoded response body (Content-Encoding removed) to stdout or a file",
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
        help="If set, write the response body bytes to this file path instead of stdout",
    )
    seed_topic_parser = subparsers.add_parser(
        "seed-topic",
        help="Archive every seed_url from the active topic profile (config/topic-profile.json)",
    )
    seed_topic_parser.add_argument(
        "--reset",
        action="store_true",
        help="Reset GET URL frontier state (scores/attempt stamps) before seeding",
    )
    seed_topic_parser.add_argument(
        "--max-seconds", type=_positive_seconds, default=600.0,
        help="Server operation deadline in seconds (default 600s)",
    )
    periodic_run_parser = subparsers.add_parser(
        "periodic-run",
        help="Run due package-owned periodic tasks",
    )
    periodic_run_parser.add_argument(
        "--max-tasks",
        type=_positive_int,
        default=1,
        help="Run at most this many due tasks (default 1)",
    )
    periodic_run_parser.add_argument(
        "--max-seconds", type=_positive_seconds, default=300.0,
        help="Server operation deadline in seconds (default 300s)",
    )
    subparsers.add_parser(
        "topic-summary",
        help="Read the frontier summary from the serving application",
    )
    run_topic_parser = subparsers.add_parser(
        "run-topic",
        help="Run bounded topic seeding, crawling, and automatic authoring in serve",
    )
    run_topic_parser.add_argument(
        "--max-seconds",
        type=_positive_seconds,
        default=600.0,
        help="Server operation deadline in seconds (default 600s)",
    )
    run_topic_parser.add_argument(
        "--max-iterations",
        type=_positive_int,
        default=100,
        help="Iteration limit for the frontier loop phase (default 100)",
    )
    run_topic_parser.add_argument(
        "--reset",
        action="store_true",
        help="Reset GET URL frontier state (scores/attempt stamps) before seeding",
    )
    run_topic_parser.add_argument(
        "--no-seed",
        action="store_true",
        help="Skip the seed-topic phase (assume urls already seeded)",
    )
    return parser
