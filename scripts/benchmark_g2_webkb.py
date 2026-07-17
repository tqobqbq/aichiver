"""Run the deterministic CMU WebKB G2 benchmark."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

# Keep the script runnable from a source checkout without requiring an editable
# install.  This mirrors the repository's other benchmark entrypoints.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from webarchiver.g2_benchmarks.webkb import load_webkb
from webarchiver.g2_benchmarks.webkb_benchmark import (
    BENCHMARK_PROFILE,
    BenchmarkConfig,
    DEFAULT_BUDGETS,
    DEFAULT_SEED,
    DEFAULT_TOPICS,
    run_webkb_benchmark,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Benchmark G2 page/link scoring, term mining, and frontier replay on CMU WebKB ILP data.",
    )
    parser.add_argument(
        "--webkb-root",
        default=".artifacts/g2-benchmark/webkb/ilp-data",
        help="Extracted WebKB ILP directory (default: %(default)s)",
    )
    parser.add_argument("--topic", action="append", dest="topics", default=None, help="Topic label; repeatable")
    parser.add_argument("--fold", action="append", dest="folds", default=None, help="Held-out university; repeatable")
    parser.add_argument("--budget", action="append", type=int, dest="budgets", default=None, help="Frontier fetch budget; repeatable")
    parser.add_argument("--max-pages", type=int, default=None, help="Deterministic page cap for a quick smoke run")
    parser.add_argument("--term-top-k", type=int, default=20)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--include-rows", action="store_true", help="Include per-page/link/fetch rows in JSON")
    parser.add_argument("--output", default=".artifacts/g2-benchmark/webkb-report.json")
    parser.add_argument(
        "--baseline-output",
        default=None,
        help="Baseline JSON path (default: sibling webkb-baseline.json next to --output)",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    topics = tuple(args.topics) if args.topics else DEFAULT_TOPICS
    folds = tuple(args.folds) if args.folds else ()
    budgets = tuple(args.budgets) if args.budgets else DEFAULT_BUDGETS
    dataset = load_webkb(args.webkb_root, max_pages=args.max_pages)
    report = run_webkb_benchmark(
        dataset,
        BenchmarkConfig(
            topics=topics,
            folds=folds,
            budgets=budgets,
            seed=args.seed,
            include_rows=args.include_rows,
            term_top_k=args.term_top_k,
        ),
    )
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True, allow_nan=False) + "\n"
    _atomic_write(output, payload)

    baseline_path = Path(args.baseline_output) if args.baseline_output else output.with_name("webkb-baseline.json")
    baseline = {
        "profile": BENCHMARK_PROFILE,
        "dataset": report["dataset"],
        "parameters": report["parameters"],
        "topics": {
            topic: {
                "page_scorer": report["tasks"][topic]["page_scorer"]["aggregate"],
                "link_scorer": report["tasks"][topic]["link_scorer"]["aggregate"],
                "term_mining": report["tasks"][topic]["term_mining"]["aggregate"],
                "frontier_replay": report["tasks"][topic]["frontier_replay"]["aggregate"],
            }
            for topic in topics
            if topic in report["tasks"]
        },
        "improvements": report["improvements"],
    }
    _atomic_write(baseline_path, json.dumps(baseline, ensure_ascii=True, indent=2, sort_keys=True, allow_nan=False) + "\n")
    summary = {
        "status": report["status"],
        "profile": report["profile"],
        "page_count": report["dataset"]["page_count"],
        "link_count": report["dataset"]["link_count"],
        "topics": list(topics),
        "folds": list(report["parameters"]["folds"]),
        "output": str(output),
        "baseline_output": str(baseline_path),
        "improvements": report["improvements"],
    }
    print(json.dumps(summary, ensure_ascii=True, indent=2, sort_keys=True))
    return 0 if report["status"] == "ok" else 1


def _atomic_write(path: Path, payload: str) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(payload, encoding="utf-8")
    temporary.replace(path)


if __name__ == "__main__":
    raise SystemExit(main())
