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

from webarchiver.site_ai.candidate_review_isolation import (
    AWAITING_CANDIDATE_READ_MAX_BYTES,
    CandidateReviewIsolationError,
    list_awaiting_report_candidate,
    open_awaiting_report_candidate,
    read_awaiting_report_candidate,
)


class _ReviewArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        del message
        self.exit(2, "awaiting-candidate review is unavailable\n")


def build_parser() -> argparse.ArgumentParser:
    parser = _ReviewArgumentParser(
        description=(
            "List or read bounded immutable bytes from the final digest-bound "
            "candidate of a completed awaiting-review Site-AI report. This "
            "entrypoint never runs a command and provides no network option."
        )
    )
    parser.add_argument("report", type=Path, help="real-generation report.json")
    operations = parser.add_subparsers(dest="operation", required=True)
    operations.add_parser(
        "list",
        help="emit bounded candidate file metadata as canonical JSON",
    )
    read = operations.add_parser(
        "read",
        help="emit one explicitly bounded range of a declared candidate file",
    )
    read.add_argument("relative_path", help="canonical relative candidate path")
    read.add_argument(
        "--offset",
        type=_nonnegative_integer,
        required=True,
        help="start at this zero-based byte offset",
    )
    read.add_argument(
        "--max-bytes",
        type=_bounded_positive_integer,
        required=True,
        help=(
            "emit at most this many bytes "
            f"(1..{AWAITING_CANDIDATE_READ_MAX_BYTES})"
        ),
    )
    return parser


def _nonnegative_integer(value: str) -> int:
    try:
        parsed = int(value, 10)
    except ValueError:
        raise argparse.ArgumentTypeError("invalid offset") from None
    if parsed < 0 or parsed > (1 << 63) - 1:
        raise argparse.ArgumentTypeError("invalid offset")
    return parsed


def _bounded_positive_integer(value: str) -> int:
    try:
        parsed = int(value, 10)
    except ValueError:
        raise argparse.ArgumentTypeError("invalid byte limit") from None
    if parsed <= 0 or parsed > AWAITING_CANDIDATE_READ_MAX_BYTES:
        raise argparse.ArgumentTypeError("invalid byte limit")
    return parsed


def main(
    argv: Sequence[str] | None = None,
    *,
    output: BinaryIO | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    destination = sys.stdout.buffer if output is None else output
    try:
        with open_awaiting_report_candidate(args.report) as capability:
            if args.operation == "list":
                listing = list_awaiting_report_candidate(capability)
                payload = json.dumps(
                    asdict(listing),
                    ensure_ascii=True,
                    allow_nan=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("ascii") + b"\n"
            elif args.operation == "read":
                payload = read_awaiting_report_candidate(
                    capability,
                    args.relative_path,
                    offset=args.offset,
                    max_bytes=args.max_bytes,
                )
            else:  # argparse owns the operation allowlist.
                parser.error("unsupported awaiting-candidate review operation")
        destination.write(payload)
        destination.flush()
    except (CandidateReviewIsolationError, OSError, ValueError):
        parser.exit(2, "awaiting-candidate review is unavailable\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
