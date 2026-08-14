from __future__ import annotations

import argparse
import math
from pathlib import Path
import sys
from typing import Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = REPO_ROOT / "src"
for _root in (str(SOURCE_ROOT), str(REPO_ROOT)):
    while _root in sys.path:
        sys.path.remove(_root)
sys.path[:0] = [str(SOURCE_ROOT), str(REPO_ROOT)]

from webarchiver.site_ai.candidate_review_isolation import (
    DEFAULT_REVIEW_TIMEOUT_SECONDS,
    MAX_REVIEW_TIMEOUT_SECONDS,
    execute_isolated_report_candidate,
    isolated_report_candidate,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run one host-owned review command against a temporary, "
            "digest-verified Site-AI candidate copy. The report must prove a "
            "complete awaiting-review workflow, matching job/review digests, "
            "and successful evaluation-database cleanup. Filesystem/processes "
            "are isolated with bubblewrap and bounded by a systemd resource "
            "scope; network access is isolated by default."
        )
    )
    parser.add_argument("report", type=Path, help="real-generation report.json")
    parser.add_argument(
        "--candidate",
        choices=("candidate", "candidate-after-review"),
        default=None,
        help="candidate export to review; defaults to the final declared candidate",
    )
    parser.add_argument(
        "--allow-network",
        action="store_true",
        help=(
            "high-risk opt-in: retain the host network namespace, including "
            "loopback/private destinations; use only for an explicitly trusted "
            "review that requires live network access"
        ),
    )
    parser.add_argument(
        "--timeout-seconds",
        type=_bounded_timeout_seconds,
        default=DEFAULT_REVIEW_TIMEOUT_SECONDS,
        help="host-owned command deadline (default: 300, maximum: 3600)",
    )
    parser.epilog = (
        "Place -- after the report options, followed by the command to run with "
        "the isolated candidate as its working directory."
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    raw_arguments = list(sys.argv[1:] if argv is None else argv)
    try:
        separator = raw_arguments.index("--")
    except ValueError:
        args = parser.parse_args(raw_arguments)
        parser.error("a review command is required after --")
    args = parser.parse_args(raw_arguments[:separator])
    command = raw_arguments[separator + 1 :]
    if not command:
        parser.error("a review command is required after --")
    with isolated_report_candidate(
        args.report,
        candidate_name=args.candidate,
    ) as capability:
        return execute_isolated_report_candidate(
            capability,
            command,
            allow_network=args.allow_network,
            timeout_seconds=args.timeout_seconds,
        )


def _bounded_timeout_seconds(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or value <= 0 or value > MAX_REVIEW_TIMEOUT_SECONDS:
        raise argparse.ArgumentTypeError(
            "timeout must be finite, positive, and no greater than 3600 seconds"
        )
    return value


if __name__ == "__main__":
    raise SystemExit(main())
