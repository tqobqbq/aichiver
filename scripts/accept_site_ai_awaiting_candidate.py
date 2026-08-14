"""Run one report-bound rollback-only Site-AI candidate acceptance pass."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = REPO_ROOT / "src"
for _root in (str(SOURCE_ROOT), str(REPO_ROOT)):
    while _root in sys.path:
        sys.path.remove(_root)
sys.path[:0] = [str(SOURCE_ROOT), str(REPO_ROOT)]

from webarchiver.site_ai.disposable_acceptance import (
    AcceptanceIdentity,
    DisposableAcceptanceError,
    DisposableAcceptanceUnavailable,
    build_production_disposable_executor,
    evaluate_disposable_acceptance,
    write_receipt_exclusive,
)


_MODELS = ("gpt-5.6-luna", "gpt-5.6-terra", "gpt-5.6-sol")
_EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Evaluate the final candidate bound to one completed Site-AI "
            "real-generation report in a disposable rollback-only production "
            "boundary. This command never performs formal acceptance or "
            "publication. All execution and cleanup budgets are fixed by the "
            "host and cannot be enlarged from the command line."
        )
    )
    parser.add_argument("report", type=Path, help="finalized generation report")
    parser.add_argument("--round", required=True, dest="round_name")
    parser.add_argument("--model", required=True, choices=_MODELS)
    parser.add_argument("--effort", required=True, choices=_EFFORTS)
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="new receipt path; an existing path is never replaced",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help="write canonical compact JSON instead of indented JSON",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        identity = AcceptanceIdentity(
            round=args.round_name,
            model=args.model,
            reasoning_effort=args.effort,
        )
        executor = build_production_disposable_executor()
        receipt = evaluate_disposable_acceptance(
            args.report,
            identity=identity,
            executor=executor,
        )
        write_receipt_exclusive(
            args.output,
            receipt,
            pretty=not args.compact,
        )
    except (DisposableAcceptanceUnavailable, DisposableAcceptanceError, OSError):
        # Keep stdout value-free and do not copy host paths, candidate values,
        # proxy coordinates, database diagnostics or exception text to stderr.
        return 3
    verdict = receipt.get("verdict")
    return 0 if verdict == "qualified" else 2


if __name__ == "__main__":
    raise SystemExit(main())
