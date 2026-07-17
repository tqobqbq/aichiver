from __future__ import annotations

import time

from webarchiver.site_ai.codec_benchmark import _natural_metrics, _template_literal_bytes
from webarchiver.site_ai.codec_benchmark_datasets import BenchmarkPage
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.extract import assert_extract
from webarchiver.site_ai.template_tree.induce import induce
from webarchiver.site_ai.template_tree.plan import compile_codec_html
from webarchiver.site_ai.template_tree.residual import residual_round_trip_equal
from webarchiver.site_ai.template_tree.render import render


def _page(index: int) -> str:
    return (
        '<html><body><main class="catalog">'
        '<aside class="accidental-anchor">Same induction-only chrome</aside>'
        f"<h1>Item {index}</h1>"
        f'<p class="description">Description {index}</p>'
        "<footer>Stable footer</footer>"
        "</main></body></html>"
    )


def test_generated_pages_are_drift_free_and_round_trip_clean() -> None:
    pages = [_page(index) for index in range(6)]
    templates = induce([{"html": page, "url": f"https://example.test/item/{index}"} for index, page in enumerate(pages)])
    assert templates

    maximal = max(
        templates,
        key=lambda template: (
            template.sample_count,
            _template_literal_bytes(template),
            -len(list(template.walk_holes())),
        ),
    )
    plan = compile_codec_html(to_codec_html(maximal), cache=False)
    results = [assert_extract(plan, page) for page in pages]

    assert maximal.sample_count == len(pages)
    assert "Same induction-only chrome" in to_codec_html(maximal)
    assert all(result.status == "ok" and not result.drift for result in results)
    assert all(result.extracted["h1"] == f"Item {index}" for index, result in enumerate(results))
    assert all(
        residual_round_trip_equal(render(plan, result.extracted), page, result.residual, result.masks)
        for page, result in zip(pages, results, strict=True)
    )
    benchmark_pages = tuple(
        BenchmarkPage("synthetic", "catalog", str(index), page)
        for index, page in enumerate(pages)
    )
    metrics = _natural_metrics(plan, benchmark_pages, results, [0.001] * len(pages))
    assert metrics["ok_rate"] == 1.0
    assert metrics["repair_signal_count"] == 0
    assert metrics["round_trip_rate"] == 1.0


def test_multi_page_induction_reports_positive_throughput_and_is_order_stable() -> None:
    pages = [_page(index) for index in range(24)]

    started = time.perf_counter()
    forward = induce(pages)
    elapsed = time.perf_counter() - started
    reverse = induce(list(reversed(pages)))

    assert elapsed > 0.0
    assert forward and reverse
    assert [to_codec_html(template) for template in forward] == [
        to_codec_html(template) for template in reverse
    ]
    assert max(template.sample_count for template in forward) == len(pages)
    assert len(pages) / elapsed > 0.0
