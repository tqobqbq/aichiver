from __future__ import annotations

import argparse
import json
from pathlib import Path

from webarchiver.site_ai.codec_repair_benchmark import run_codec_repair_benchmark


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run deterministic SWDE drift-triggered codec repair with a fixed untouched final tail; "
            "no LLM or network access is used."
        ),
    )
    parser.add_argument("--swde-root", required=True)
    parser.add_argument("--site", action="append", default=[])
    parser.add_argument("--initial-count", type=int, default=2)
    parser.add_argument("--dev-count", type=int, default=3)
    parser.add_argument("--final-count", type=int, default=2)
    parser.add_argument("--page-limit", type=int, default=None)
    parser.add_argument("--seed", default="webarchiver-codec-bench-v1")
    parser.add_argument("--output", default=None)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    report = run_codec_repair_benchmark(
        swde_root=args.swde_root,
        include_sites=tuple(args.site),
        initial_induction_count=args.initial_count,
        dev_count=args.dev_count,
        final_count=args.final_count,
        page_limit=args.page_limit,
        seed=args.seed,
    )
    payload = json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True)
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_name(f".{output.name}.tmp")
        temporary.write_text(payload + "\n", encoding="utf-8")
        temporary.replace(output)
        print(json.dumps({
            "status": report["status"],
            "summary": report["summary"],
            "output": str(output),
        }))
    else:
        print(payload)
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
