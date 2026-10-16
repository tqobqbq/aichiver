"""Small, bounded before/after probes; no database, network or throughput load.

Run with PYTHONPATH pointing at the source tree being measured. The JSON keeps
complete observable results so two runs can be compared without a digest.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path
import statistics
import sys
import timeit

from aichiver.learning.feature_keys import encode_feature_key
from aichiver.learning.model.ensemble import OnlineBootstrapEnsemble
from aichiver.learning.model.schemas import PAGE_EXTRACTOR_SCHEMA
from aichiver.learning.topic import term_tokens
from site_package_sdk.template_tree import residual


TEXT = "Archival research preserves useful pages and original context. " * 8


def tokenize():
    result = term_tokens.tokenize_text(TEXT)
    return result.units, [(item.term, item.end_unit) for item in result.occurrences]


def measure(function, *, iterations: int, counted_name: str) -> dict[str, object]:
    calls: Counter[str] = Counter()

    def count(frame, event, _arg):
        if event == "call" and frame.f_code.co_name == counted_name:
            calls[counted_name] += 1

    sys.setprofile(count)
    try:
        result = function()
    finally:
        sys.setprofile(None)
    timings = timeit.repeat(function, number=iterations, repeat=5)
    return {
        "iterations_per_repeat": iterations,
        "repeats": len(timings),
        "median_us": statistics.median(timings) * 1_000_000 / iterations,
        "calls_per_operation": dict(calls),
        "result": result,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    channels = [code for _name, code in PAGE_EXTRACTOR_SCHEMA.support_channels]
    features = tuple(
        encode_feature_key(family=1, channel=channels[index % len(channels)], value=f"feature-{index}")
        for index in range(12)
    )
    ensemble = OnlineBootstrapEnsemble.create(feature_schema=PAGE_EXTRACTOR_SCHEMA)
    for index in range(32):
        ensemble.update(features, float(index % 2))

    def predict():
        return asdict(ensemble.predict(features))

    def quality():
        return residual.residual_quality(
            [(0, 1, "x"), (3, 3, "!")], page_bytes=8, replaced_byte_lengths=[1, 0],
        )

    results = {
        "source": str(Path(term_tokens.__file__).resolve().parents[3]),
        "python": sys.version,
        "tokenize": measure(tokenize, iterations=200, counted_name="_normalize"),
        "predict": measure(predict, iterations=1000, counted_name="decode_feature_key"),
        "residual_quality": measure(quality, iterations=5000, counted_name="validate_residual"),
    }
    args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n")
    for name in ("tokenize", "predict", "residual_quality"):
        result = results[name]
        print(f"{name}: {result['median_us']:.2f} us; {result['calls_per_operation']}")


if __name__ == "__main__":
    main()
