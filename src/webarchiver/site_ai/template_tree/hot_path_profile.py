from __future__ import annotations

import statistics
import time
import tracemalloc
from pathlib import Path
from typing import Any

from webarchiver.site_ai.site_packages import load_codec
from webarchiver.site_ai.template_tree.extract import assert_extract
from webarchiver.site_ai.template_tree.render import render
from webarchiver.site_ai.template_tree.residual import residual_round_trip_equal, text_byte_len


def codec_hot_path_profile(
    *,
    package_dir: str | Path,
    script_path: str | Path,
    html: str,
    iterations: int = 5,
    warmup: int = 1,
    verify_round_trip: bool = False,
) -> dict[str, Any]:
    """Profile routed codec extraction on a supplied page.

    This is an operator-facing R8 evidence helper, not part of the capture hot path.
    It times the stable routed Plan load separately from repeated warm
    ``assert_extract`` calls, and optionally verifies masked byte-exact round-trip
    outside the timed extraction loop.
    """
    if iterations < 1:
        raise ValueError("iterations must be >= 1")
    if warmup < 0:
        raise ValueError("warmup must be >= 0")
    if not isinstance(html, str) or not html:
        raise ValueError("html must be a non-empty string")

    tracing_already_enabled = tracemalloc.is_tracing()
    if not tracing_already_enabled:
        tracemalloc.start()
    started = time.perf_counter()
    try:
        load_started = time.perf_counter()
        plan = load_codec(Path(package_dir), script_path=script_path)
        load_seconds = time.perf_counter() - load_started

        for _ in range(warmup):
            assert_extract(plan, html)

        elapsed: list[float] = []
        statuses: dict[str, int] = {}
        residual_bytes: list[int] = []
        last = None
        for _ in range(iterations):
            extract_started = time.perf_counter()
            result = assert_extract(plan, html)
            elapsed.append(time.perf_counter() - extract_started)
            statuses[result.status] = statuses.get(result.status, 0) + 1
            residual_bytes.append(int(result.quality.get("residual_bytes") or 0))
            last = result
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        if not tracing_already_enabled:
            tracemalloc.stop()

    round_trip_ok = None
    if verify_round_trip and last is not None:
        rendered = render(plan, last.extracted)
        round_trip_ok = residual_round_trip_equal(rendered, html, last.residual, last.masks)

    mean_seconds = statistics.fmean(elapsed)
    sorted_elapsed = sorted(elapsed)
    return {
        "profile": "site-ai-codec-hot-path-profile-v1",
        "package_dir": str(Path(package_dir)),
        "script_path": str(script_path),
        "codec_digest": plan.digest,
        "page_bytes": text_byte_len(html),
        "iterations": iterations,
        "warmup_iterations": warmup,
        "load_seconds": load_seconds,
        "extract_total_seconds": sum(elapsed),
        "extract_min_seconds": min(elapsed),
        "extract_mean_seconds": mean_seconds,
        "extract_p95_seconds": _percentile(sorted_elapsed, 0.95),
        "extract_max_seconds": max(elapsed),
        "extract_pages_per_second": (iterations / sum(elapsed)) if sum(elapsed) else None,
        "status_counts": statuses,
        "last_status": last.status if last is not None else None,
        "last_extracted_field_count": len(last.extracted) if last is not None else 0,
        "residual_bytes_mean": statistics.fmean(residual_bytes) if residual_bytes else 0.0,
        "tracemalloc_peak_bytes": peak,
        "round_trip_ok": round_trip_ok,
        "elapsed_total_seconds": time.perf_counter() - started,
    }


def _percentile(sorted_values: list[float], fraction: float) -> float:
    if not sorted_values:
        return 0.0
    index = max(0, min(len(sorted_values) - 1, round((len(sorted_values) - 1) * fraction)))
    return sorted_values[index]
