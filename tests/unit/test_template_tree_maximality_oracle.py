from __future__ import annotations

from collections.abc import Callable, Iterable

from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.extract import assert_extract
from webarchiver.site_ai.template_tree.induce import induce, induce_legacy
from webarchiver.site_ai.template_tree.model import Template
from webarchiver.site_ai.template_tree.plan import compile_codec_html
from webarchiver.site_ai.template_tree.render import render
from webarchiver.site_ai.template_tree.residual import residual_round_trip_equal


_CAMPAIGN = "TRAINING-ONLY-CAMPAIGN"
_EXPECTED_BODY = (
    '<!doctype html><html><body><header class="site-header"><nav><a href="/">Home</a></nav></header>'
    '<main class="product"><p class="campaign">TRAINING-ONLY-CAMPAIGN</p>'
    '<h1>{{h1}}</h1><p class="price">{{price}}</p>'
    '{{#if product_opt}}<aside class="promo"><strong>Promo</strong><span>{{span}}</span></aside>{{/if}}'
    '<section class="facts"><h2>Features</h2><ul class="features">'
    '{{#each features_items}}<li class="feature" data-wa--min-count="1"><span>{{span}}</span></li>'
    '{{/each}}</ul></section><footer data-contract="stable">ORACLE-STABLE-FOOTER</footer>'
    '</main></body></html>'
)


def _page(
    index: int,
    *,
    promo: bool,
    item_count: int,
    campaign: str = _CAMPAIGN,
) -> str:
    optional = (
        f'<aside class="promo"><strong>Promo</strong><span>Offer {index}</span></aside>'
        if promo
        else ""
    )
    items = "".join(
        f'<li class="feature"><span>Feature {index}-{item_index}</span></li>'
        for item_index in range(item_count)
    )
    return (
        '<!doctype html><html><body><header class="site-header"><nav><a href="/">Home</a></nav></header>'
        f'<main class="product"><p class="campaign">{campaign}</p>'
        f'<h1>Product {index}</h1><p class="price">${10 + index}.00</p>{optional}'
        f'<section class="facts"><h2>Features</h2><ul class="features">{items}</ul></section>'
        '<footer data-contract="stable">ORACLE-STABLE-FOOTER</footer></main></body></html>'
    )


def _literal_bytes(template: Template) -> int:
    total = 0
    for part in template.parts:
        if isinstance(part, str):
            total += len(part.encode("utf-8", errors="surrogateescape"))
        else:
            total += sum(_literal_bytes(child) for child in part.subtemplates())
    return total


def _frozen_text(template: Template) -> str:
    chunks: list[str] = []
    for part in template.parts:
        if isinstance(part, str):
            chunks.append(part)
        else:
            chunks.extend(_frozen_text(child) for child in part.subtemplates())
    return "".join(chunks)


def _maximal(inducer: Callable[[Iterable[str]], list[Template]], pages: list[str]) -> Template:
    candidates = inducer(pages)
    assert candidates
    return max(
        enumerate(candidates),
        key=lambda item: (
            item[1].sample_count,
            _literal_bytes(item[1]),
            -len(list(item[1].walk_holes())),
            -len(to_codec_html(item[1]).encode("utf-8", errors="surrogateescape")),
            -item[0],
        ),
    )[1]


def test_synthetic_maximality_oracle_matches_legacy_without_over_holing() -> None:
    pages = [
        _page(index, promo=index % 2 == 0, item_count=1 + index % 3)
        for index in range(6)
    ]
    implementations = {
        "default": induce,
        "legacy": induce_legacy,
    }
    templates = {name: _maximal(inducer, pages) for name, inducer in implementations.items()}
    codecs = {name: to_codec_html(template) for name, template in templates.items()}

    assert codecs["default"] == codecs["legacy"]
    assert codecs["default"].split("</script>\n", 1)[1] == _EXPECTED_BODY
    assert all(
        to_codec_html(_maximal(inducer, list(reversed(pages)))) == codecs[name]
        for name, inducer in implementations.items()
    )

    required_anchors = (
        '<header class="site-header"><nav><a href="/">Home</a></nav></header>',
        '<main class="product">',
        '<p class="campaign">TRAINING-ONLY-CAMPAIGN</p>',
        '<section class="facts"><h2>Features</h2><ul class="features">',
        '<footer data-contract="stable">ORACLE-STABLE-FOOTER</footer>',
    )
    forbidden_dynamic_literals = tuple(
        [f"Product {index}" for index in range(6)]
        + [f"${10 + index}.00" for index in range(6)]
        + [f"Offer {index}" for index in range(0, 6, 2)]
        + [f"Feature {index}-{item}" for index in range(6) for item in range(1 + index % 3)]
    )

    for template in templates.values():
        frozen = _frozen_text(template)
        holes = list(template.walk_holes())
        assert sum(anchor in frozen for anchor in required_anchors) / len(required_anchors) == 1.0
        assert not any(value in frozen for value in forbidden_dynamic_literals)
        assert len(holes) == 6
        assert [hole.kind for hole in holes].count("opt") == 1
        assert [hole.kind for hole in holes].count("iter") == 1
        assert not any(hole.content_kind == "rich_html" for hole in holes)
        optional = next(hole for hole in holes if hole.kind == "opt")
        iterator = next(hole for hole in holes if hole.kind == "iter")
        assert optional.presence == 0.5
        assert iterator.count == (1, 2, 3)
        assert iterator.min_count == 1
        assert iterator.max_count is None

        codec = to_codec_html(template)
        assert to_codec_html(from_codec_html(codec)) == codec
        plan = compile_codec_html(codec, cache=False)
        results = [assert_extract(plan, page) for page in pages]
        assert all(result.status == "ok" and not result.drift for result in results)
        assert all(
            result.extracted["h1"] == f"Product {index}"
            and result.extracted["price"] == f"${10 + index}.00"
            and len(result.extracted["features_items"]) == 1 + index % 3
            for index, result in enumerate(results)
        )
        assert all(
            residual_round_trip_equal(render(plan, result.extracted), page, result.residual, result.masks)
            for page, result in zip(pages, results, strict=True)
        )

        heldout = _page(99, promo=False, item_count=4)
        heldout_result = assert_extract(plan, heldout)
        assert heldout_result.status == "ok"
        assert heldout_result.extracted["h1"] == "Product 99"
        assert heldout_result.extracted["price"] == "$109.00"
        assert heldout_result.extracted["product_opt"] is None
        assert len(heldout_result.extracted["features_items"]) == 4
        assert residual_round_trip_equal(
            render(plan, heldout_result.extracted),
            heldout,
            heldout_result.residual,
            heldout_result.masks,
        )

        drifted = _page(99, promo=False, item_count=4, campaign="HELDOUT-CAMPAIGN")
        drift_result = assert_extract(plan, drifted)
        assert drift_result.status == "route_mismatch"
        assert [(item.kind, item.reason) for item in drift_result.drift] == [
            ("route", "root_anchor_absent")
        ]
