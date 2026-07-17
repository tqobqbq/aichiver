from __future__ import annotations

import argparse
import json
import os
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from webarchiver.site_ai.codec_order_invariance_benchmark import (
    run_swde_codec_order_invariance_benchmark,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Test production codec induction on original, reverse, and seeded-shuffle "
            "orders of the same local SWDE pages. No LLM or network is used."
        ),
    )
    parser.add_argument("--swde-root", required=True, help="root of the local SWDE dataset")
    parser.add_argument(
        "--site",
        action="append",
        default=[],
        help="SWDE category/site selector; repeatable; default: all sites",
    )
    parser.add_argument(
        "--count",
        action="append",
        type=int,
        dest="counts",
        default=None,
        help="page count; repeatable; default: 2, 5, and 10",
    )
    parser.add_argument("--seed", default="webarchiver-codec-order-v1")
    parser.add_argument(
        "--output",
        default=None,
        help="atomically write the full JSON report and print a compact envelope",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = run_swde_codec_order_invariance_benchmark(
        swde_root=args.swde_root,
        include_sites=tuple(args.site),
        induction_counts=tuple(args.counts or (2, 5, 10)),
        seed=args.seed,
    )
    if args.output:
        output = Path(args.output)
        write_json_atomic(output, report)
        payload: Mapping[str, Any] = {
            "status": report["status"],
            "status_reasons": report["status_reasons"],
            "profile": report["profile"],
            "uses_real_llm": report["uses_real_llm"],
            "network_used": report["network_used"],
            "summary": report["summary"],
            "output": str(output),
        }
    else:
        payload = report
    print(json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True, allow_nan=False))
    return 0 if report["status"] == "ok" else 1


def write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(
        payload,
        ensure_ascii=True,
        indent=2,
        sort_keys=True,
        allow_nan=False,
    ) + "\n"
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    raise SystemExit(main())
