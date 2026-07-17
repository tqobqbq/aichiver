from __future__ import annotations

import argparse
import json
from pathlib import Path

from webarchiver.g2_benchmarks.readable_text_benchmark import (
    DEFAULT_SEED,
    run_readable_text_benchmark,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Benchmark G2 readable-text extraction, page quality, and reward shaping on raw Dragnet data.",
    )
    parser.add_argument(
        "--dragnet-root",
        default=".artifacts/codec-benchmark/dragnet_data",
        help="Directory containing HTML/, Corrected/, training.txt, and test.txt.",
    )
    parser.add_argument("--split", choices=("training", "test", "both"), default="both")
    parser.add_argument("--limit", type=int, default=100, help="Maximum pages per split.")
    parser.add_argument("--all", action="store_true", help="Evaluate every page in the selected split(s).")
    parser.add_argument("--reward-probe-limit", type=int, default=12)
    parser.add_argument("--seed", default=DEFAULT_SEED)
    parser.add_argument("--include-rows", action="store_true")
    parser.add_argument("--output", default=".artifacts/g2-benchmark/readable-text-report.json")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    report = run_readable_text_benchmark(
        args.dragnet_root,
        split=args.split,
        limit=None if args.all else args.limit,
        seed=args.seed,
        reward_probe_limit=args.reward_probe_limit,
        include_rows=args.include_rows,
    )
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    temporary = output.with_name(f".{output.name}.tmp")
    temporary.write_text(payload + "\n", encoding="utf-8")
    temporary.replace(output)

    summary = report.get("summary", {})
    compact = {
        "status": report["status"],
        "status_reasons": report["status_reasons"],
        "profile": report["profile"],
        "loaded_document_count": report["dataset"]["loaded_document_count"],
        "evaluated_document_count": report["dataset"]["evaluated_document_count"],
        "token_pooled": summary.get("token_pooled"),
        "content_plus_comments_token_pooled": summary.get("content_plus_comments_token_pooled"),
        "raw_html_fallback_rate": summary.get("raw_html_fallback_rate"),
        "decode_repair_rate": summary.get("decode_repair_rate"),
        "readability_positive_coverage": summary.get("readability_positive_coverage"),
        "runtime": summary.get("runtime"),
        "quality_reward_invariants": report.get("quality_reward_probes", {}).get("invariants"),
        "reward_branch_invariants": report.get("quality_reward_probes", {}).get(
            "reward_branch_probes", {}
        ).get("by_branch"),
        "improvements": report["improvements"],
        "output": str(output),
    }
    print(json.dumps(compact, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
