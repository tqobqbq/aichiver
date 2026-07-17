from __future__ import annotations

import argparse
import json
from pathlib import Path

from webarchiver.site_ai.codec_benchmark import run_codec_dataset_benchmark


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Benchmark template-tree codecs on local SWDE and Dragnet data without an LLM.",
    )
    parser.add_argument("--swde-root", required=True)
    parser.add_argument("--dragnet-root", required=True)
    parser.add_argument("--site", action="append", default=[], help="SWDE site selector, repeatable")
    parser.add_argument("--max-swde-pages-per-site", type=int, default=48)
    parser.add_argument("--induction-count", type=int, default=5)
    parser.add_argument("--dev-count", type=int, default=8)
    parser.add_argument("--test-count", type=int, default=12)
    parser.add_argument("--dragnet-cases", type=int, default=8)
    parser.add_argument("--seed", default="webarchiver-codec-bench-v1")
    parser.add_argument("--output", default=None)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    report = run_codec_dataset_benchmark(
        swde_root=args.swde_root,
        dragnet_root=args.dragnet_root,
        include_swde_sites=tuple(args.site),
        max_swde_pages_per_site=args.max_swde_pages_per_site,
        induction_count=args.induction_count,
        dev_count=args.dev_count,
        test_count=args.test_count,
        dragnet_cases=args.dragnet_cases,
        seed=args.seed,
    )
    payload = json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True)
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary = output.with_name(f".{output.name}.tmp")
        temporary.write_text(payload + "\n", encoding="utf-8")
        temporary.replace(output)
        summary = {
            "status": report["status"],
            "status_reasons": report["status_reasons"],
            "profile": report["profile"],
            "uses_real_llm": report["uses_real_llm"],
            "elapsed_seconds": report["elapsed_seconds"],
            "swde": report["datasets"]["swde"]["summary"],
            "dragnet": report["datasets"]["dragnet"]["summary"],
            "mixed_template_selection": report["capabilities"]["mixed_template_selection"],
            "improvements": report["improvements"],
            "output": str(output),
        }
        print(json.dumps(summary, ensure_ascii=True, indent=2, sort_keys=True))
    else:
        print(payload)
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
