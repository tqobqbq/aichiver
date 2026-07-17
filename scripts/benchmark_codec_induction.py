from __future__ import annotations

import argparse
import json
from pathlib import Path

from webarchiver.site_ai.codec_induction_benchmark import run_codec_induction_benchmark


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run deterministic comparison-v4 on identical SWDE prefixes:\n"
            "  legacy: clustered multi-codec induction\n"
            "  production: unified single-codec induction with forms\n"
            "No real LLM is used."
        ),
        epilog=(
            "Comparison contract:\n"
            "  The algorithm contracts intentionally differ. Each implementation must pass its own zero-drift,\n"
            "  masked round-trip, fixed-point, semantic fixed-point, and governance hard gates. Codec-digest\n"
            "  equality is diagnostic only; it never gates speed or quality comparisons.\n\n"
            "Output:\n"
            "  Without --output, stdout contains the full comparison-v4 JSON report. With --output, the full\n"
            "  report is written atomically and stdout contains profile, status, no-LLM and contract flags,\n"
            "  summary, and the output path in a compact JSON envelope."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--swde-root", required=True, help="root of the local SWDE dataset")
    parser.add_argument(
        "--site",
        action="append",
        default=[],
        help="SWDE category/site selector (for example camera/shop); repeatable; default: all sites",
    )
    parser.add_argument(
        "--count",
        action="append",
        type=int,
        dest="counts",
        default=None,
        help="page-prefix size; repeatable; default: 2, 5, and 10",
    )
    parser.add_argument("--seed", default="webarchiver-codec-bench-v1", help="deterministic page-order seed")
    parser.add_argument(
        "--output",
        default=None,
        help="write the full report atomically to this path and print only a compact result envelope",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    report = run_codec_induction_benchmark(
        swde_root=args.swde_root,
        include_sites=tuple(args.site),
        induction_counts=tuple(args.counts or (2, 5, 10)),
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
            "profile": report["profile"],
            "status": report["status"],
            "uses_real_llm": report["uses_real_llm"],
            "algorithm_contract_changed": report["configuration"]["algorithm_contract_changed"],
            "comparison_gate": report["configuration"]["comparison_gate"],
            "codec_digest_equality_required": report["configuration"]["codec_digest_equality_required"],
            "summary": report["summary"],
            "output": str(output),
        }))
    else:
        print(payload)
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
