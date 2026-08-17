#!/usr/bin/env python3
"""Benchmark persisted frontier URL identity against WPT URL test data."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from webarchiver.g2_benchmarks.url_wpt import (
    WPT_URLTESTDATA_URL,
    download_wpt_dataset,
    load_wpt_dataset,
    run_url_wpt_benchmark,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Benchmark frontier canonical identity against "
            "WHATWG Web Platform Tests."
        )
    )
    parser.add_argument(
        "--dataset",
        default=None,
        help="Local urltestdata.json snapshot; omit to download the WPT snapshot.",
    )
    parser.add_argument("--download-url", default=WPT_URLTESTDATA_URL)
    parser.add_argument(
        "--proxy",
        default=None,
        help="HTTP(S) proxy for download (for example http://127.0.0.1:10808).",
    )
    parser.add_argument("--max-cases", type=int, default=None)
    parser.add_argument("--failure-examples", type=int, default=20)
    parser.add_argument(
        "--output",
        default=".artifacts/g2-benchmark/url-wpt.json",
        help="JSON report path (default: .artifacts/g2-benchmark/url-wpt.json).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.dataset:
            dataset = load_wpt_dataset(args.dataset)
        else:
            proxy = args.proxy or os.getenv("G2_BENCHMARK_PROXY")
            dataset = download_wpt_dataset(url=args.download_url, proxy=proxy)
        report = run_url_wpt_benchmark(
            dataset,
            max_cases=args.max_cases,
            failure_examples=args.failure_examples,
        )
    except Exception as exc:
        print(f"benchmark_g2_url_wpt: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(f".{output.name}.tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(output)

    metrics = report["metrics"]
    summary = {
        "status": report["status"],
        "cases": report["case_count"],
        "scored": metrics["records_scored"],
        "canonical_key_exact_rate_http_success": metrics["canonical_key_exact_rate_http_success"],
        "wpt_failure_acceptance_rate": metrics["wpt_failure_acceptance_rate"],
        "output": str(output),
    }
    print(json.dumps(summary, ensure_ascii=True, indent=2, sort_keys=True))
    return 0 if report["status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
