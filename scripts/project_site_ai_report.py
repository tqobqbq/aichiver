from __future__ import annotations

import argparse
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

from webarchiver.site_ai.safe_report_projection import (  # noqa: E402
    load_and_project_finalized_real_generation_report,
)

_ERROR = "safe report projection unavailable\n"


class _SafeProjectionArgumentParser(argparse.ArgumentParser):
    def error(self, _message: str) -> None:
        self.exit(2, _ERROR)


def build_parser() -> argparse.ArgumentParser:
    parser = _SafeProjectionArgumentParser(
        description=(
            "Emit the fixed, value-free host projection of one finalized "
            "Site-AI real-generation report."
        )
    )
    parser.add_argument("report", type=Path, help="real-generation report.json")
    parser.add_argument("--round", required=True, help="expected round identifier")
    parser.add_argument(
        "--model",
        required=True,
        choices=("gpt-5.6-luna", "gpt-5.6-terra", "gpt-5.6-sol"),
        help="expected model",
    )
    parser.add_argument(
        "--effort",
        required=True,
        choices=("low", "medium", "high", "xhigh", "max", "ultra"),
        help="expected reasoning effort",
    )
    parser.add_argument(
        "--timeout-seconds",
        required=True,
        type=int,
        help="expected per-logical-turn deadline",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    output: BinaryIO | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        projection = load_and_project_finalized_real_generation_report(
            args.report,
            expected_round=args.round,
            expected_model=args.model,
            expected_effort=args.effort,
            expected_timeout_seconds=args.timeout_seconds,
        )
        payload = (
            json.dumps(
                projection,
                ensure_ascii=True,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("ascii")
            + b"\n"
        )
        destination = sys.stdout.buffer if output is None else output
        destination.write(payload)
        destination.flush()
    except BaseException:
        parser.exit(2, _ERROR)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
