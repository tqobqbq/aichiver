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

from webarchiver.site_ai.refused_draft_review import (
    REFUSED_DRAFT_READ_MAX_BYTES,
    RefusedDraftReviewError,
    list_refused_report_candidate,
    open_refused_report_candidate,
    read_refused_report_candidate,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "List or read immutable bytes from a digest- and visibility-attested "
            "Site-AI draft retained by an audited refusal. This entrypoint never "
            "runs a candidate or review command and provides no network option."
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
    read.add_argument(
        "--offset",
        type=_nonnegative_integer,
        default=0,
        help="start at this zero-based byte offset (default: 0)",
    )
    read.add_argument(
        "--max-bytes",
        type=_bounded_positive_integer,
        default=REFUSED_DRAFT_READ_MAX_BYTES,
        help=(
            "emit at most this many bytes "
            f"(1..{REFUSED_DRAFT_READ_MAX_BYTES}; default: "
            f"{REFUSED_DRAFT_READ_MAX_BYTES})"
        ),
    )
    return parser


def _nonnegative_integer(value: str) -> int:
    try:
        parsed = int(value, 10)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a non-negative integer") from None
    if parsed < 0:
        raise argparse.ArgumentTypeError("expected a non-negative integer")
    return parsed


def _bounded_positive_integer(value: str) -> int:
    try:
        parsed = int(value, 10)
    except ValueError:
        raise argparse.ArgumentTypeError(
            "expected a bounded positive integer"
        ) from None
    if parsed <= 0 or parsed > REFUSED_DRAFT_READ_MAX_BYTES:
        raise argparse.ArgumentTypeError("expected a bounded positive integer")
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
        with open_refused_report_candidate(args.report) as capability:
            if args.operation == "list":
                listing = list_refused_report_candidate(capability)
                payload = (
                    json.dumps(
                        asdict(listing),
                        ensure_ascii=True,
                        allow_nan=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("ascii")
                    + b"\n"
                )
            elif args.operation == "read":
                payload = read_refused_report_candidate(
                    capability,
                    args.relative_path,
                    offset=args.offset,
                    max_bytes=args.max_bytes,
                )
            else:  # argparse owns the operation allowlist.
                parser.error("unsupported refused-draft review operation")
        destination.write(payload)
        destination.flush()
    except RefusedDraftReviewError:
        parser.exit(2, "refused-draft review is unavailable\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
