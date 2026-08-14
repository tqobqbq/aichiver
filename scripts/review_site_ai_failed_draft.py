from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys
from typing import BinaryIO, Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = REPO_ROOT / "src"
for _root in (str(SOURCE_ROOT), str(REPO_ROOT)):
    while _root in sys.path:
        sys.path.remove(_root)
sys.path[:0] = [str(SOURCE_ROOT), str(REPO_ROOT)]

from webarchiver.site_ai.failed_draft_review import (
    FailedDraftReviewError,
    list_failed_report_candidate,
    open_failed_report_candidate,
    read_failed_report_candidate,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "List or read immutable bytes from a digest- and visibility-attested "
            "failed Site-AI draft. This entrypoint never runs a candidate or "
            "review command and provides no network option."
        )
    )
    parser.add_argument("report", type=Path, help="real-generation report.json")
    operations = parser.add_subparsers(dest="operation", required=True)
    operations.add_parser(
        "list",
        help="emit the canonical candidate inventory as JSON",
    )
    read = operations.add_parser(
        "read",
        help="emit the exact bytes of one declared candidate file",
    )
    read.add_argument("relative_path", help="canonical relative candidate path")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    output: BinaryIO | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    destination = sys.stdout.buffer if output is None else output
    try:
        with open_failed_report_candidate(args.report) as capability:
            if args.operation == "list":
                listing = list_failed_report_candidate(capability)
                payload = json.dumps(
                    asdict(listing),
                    ensure_ascii=True,
                    allow_nan=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("ascii") + b"\n"
            elif args.operation == "read":
                payload = read_failed_report_candidate(
                    capability,
                    args.relative_path,
                )
            else:  # argparse owns the operation allowlist.
                parser.error("unsupported failed-draft review operation")
        destination.write(payload)
        destination.flush()
    except FailedDraftReviewError:
        parser.exit(2, "failed-draft review is unavailable\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
