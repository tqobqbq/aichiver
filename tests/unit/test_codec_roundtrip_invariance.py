from __future__ import annotations

import webarchiver.site_ai.codec_benchmark as codec_benchmark
from webarchiver.site_ai.codec_benchmark_datasets import BenchmarkPage
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.model import Hole, Template


def test_natural_round_trip_ignores_render_invariant_html_spelling() -> None:
    """Equivalent HTML syntax must stay routed and replay byte-exactly.

    The codec renders its own literal spelling, while ``assert_extract`` records
    the source spelling in the residual. Attribute order/quoting and indentation
    therefore must not lower the benchmark's round-trip rate.
    """
    template = Template(parts=[
        '<main class="page" data-view="detail"><a class="card" href="/fixed"><h1>',
        Hole(field="title"),
        "</h1><p>",
        Hole(field="body"),
        "</p></a></main>",
    ])
    plan = codec_benchmark.compile_codec_html(to_codec_html(template), cache=False)
    pages = tuple(
        BenchmarkPage("swde", "camera/shop", str(index), html)
        for index, html in enumerate((
            '<main data-view=detail class=\'page\'><a href=/fixed class=card><h1>Title</h1><p>Body</p></a></main>',
            '<main class=\'page\' data-view="detail"><a class=\'card\' href="/fixed"><h1>Title</h1><p>Body</p></a></main>',
            '<main class=page data-view=detail><a class=card href=/fixed><h1>Title</h1><p>Body</p></a></main>',
            '<main data-view="detail" class="page">\n  <a href="/fixed" class="card">\n    <h1>Title</h1>\n    <p>Body</p>\n  </a>\n</main>',
        ))
    )
    results = [codec_benchmark.assert_extract(plan, page.html) for page in pages]

    assert all(result.status == "ok" and not result.drift for result in results)
    assert all(result.extracted == {"title": "Title", "body": "Body"} for result in results)
    metrics = codec_benchmark._natural_metrics(plan, pages, results, [0.0] * len(pages))
    assert metrics["round_trip_checked"] == len(pages)
    assert metrics["round_trip_passed"] == len(pages)
    assert metrics["round_trip_rate"] == 1.0
