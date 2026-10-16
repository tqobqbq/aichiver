from __future__ import annotations

import json
import random
from dataclasses import dataclass
from typing import Iterable

import pytest

from site_package_sdk.template_tree.codec import from_codec_html, to_codec_html
from site_package_sdk.template_tree.extract import assert_extract
from site_package_sdk.template_tree.induce import induce
from site_package_sdk.template_tree.model import Hole, Template
from site_package_sdk.template_tree.plan import compile_codec_html, compile_template
from site_package_sdk.template_tree.render import render
from site_package_sdk.template_tree.residual import residual_round_trip_equal


_PREFIX = (
    '<!doctype html><html><body><header class="site-header">'
    '<nav><a href="/">Home</a></nav></header><main data-shell="stable">'
)
_SUFFIX = '</main><footer data-contract="stable">Stable footer</footer></body></html>'
_FAMILIES = ("article", "table", "gallery", "product")
_FAMILY_MARKERS = {
    "article": "<article",
    "table": "<table",
    "gallery": '<section class="gallery"',
    "product": '<dl class="product"',
}


@dataclass(frozen=True, slots=True)
class _Page:
    family: str
    index: int
    html: str
    fragment: str


def _article(index: int) -> str:
    optional_note = (
        f'<aside class="note"><span>Note {index}</span></aside>'
        if index % 3 == 0
        else ""
    )
    singleton = (
        '<aside class="experiment"><strong>ONLY-ONCE-SINGLETON</strong></aside>'
        if index == 0
        else ""
    )
    return (
        f'<article class="story" data-record="{index}" data-theme="theme-{index % 4}">'
        f'<header><h1>Article {index}</h1></header><section><p>Body {index}</p></section>'
        f'{optional_note}{singleton}'
        f'<aside><a href="/related/{index}">Related {index}</a></aside></article>'
    )


def _table(index: int) -> str:
    rows = "".join(
        f'<tr data-row="{index}-{row}"><td>Product {index}-{row}</td>'
        f'<td data-currency="usd">{10 + index + row}</td></tr>'
        for row in range(2 + index % 3)
    )
    return (
        '<table class="prices" data-batch="batch-%d"><thead>'
        '<tr><th>Product</th><th>Price</th></tr></thead><tbody>%s</tbody></table>'
        % (index % 5, rows)
    )


def _gallery(index: int) -> str:
    tiles = "".join(
        f'<figure data-tile="{index}-{tile}"><img src="/media/{index}-{tile}.jpg" '
        f'alt="Image {index}-{tile}"><figcaption>Caption {index}-{tile}</figcaption></figure>'
        for tile in range(1 + index % 3)
    )
    credit = f'<p class="credit">Credit {index}</p>' if index % 4 == 0 else ""
    return (
        f'<section class="gallery" data-gallery="gallery-{index % 6}">'
        f'<h2>Gallery {index}</h2><div class="tiles">{tiles}</div>{credit}</section>'
    )


def _product(index: int) -> str:
    features = "".join(
        f'<li data-rank="{rank}">Feature {index}-{rank}</li>'
        for rank in range(2 + index % 2)
    )
    badge = f'<span class="badge">Badge {index}</span>' if index % 3 == 0 else ""
    return (
        f'<dl class="product" data-sku="sku-{index}"><dt>Name</dt>'
        f'<dd>Product {index}</dd><dt>Features</dt><dd><ul>{features}</ul></dd>'
        f'{badge}</dl>'
    )


_BUILDERS = {
    "article": _article,
    "table": _table,
    "gallery": _gallery,
    "product": _product,
}


def _pages(families: Iterable[str], per_family: int = 10) -> tuple[_Page, ...]:
    return tuple(
        _Page(
            family=family,
            index=index,
            html=_PREFIX + (fragment := _BUILDERS[family](index)) + _SUFFIX,
            fragment=fragment,
        )
        for family in families
        for index in range(per_family)
    )


def _ordered_pages(pages: tuple[_Page, ...], seed: int) -> list[_Page]:
    ordered = list(pages)
    random.Random(seed).shuffle(ordered)
    return ordered


def _direct_oneof(template: Template) -> Hole:
    oneofs = [hole for hole in template.holes() if hole.kind == "oneof"]
    assert len(oneofs) == 1
    oneof = oneofs[0]
    assert oneof.arms is not None
    return oneof


def _frozen_text(template: Template) -> str:
    chunks: list[str] = []
    for part in template.parts:
        if isinstance(part, str):
            chunks.append(part)
        else:
            chunks.extend(_frozen_text(child) for child in part.subtemplates())
    return "".join(chunks)


def _arm_family(arm: Template) -> str:
    text = _frozen_text(arm)
    matches = [family for family, marker in _FAMILY_MARKERS.items() if marker in text]
    assert len(matches) == 1, text
    return matches[0]


def _field_signature(template: Template) -> tuple[tuple[str, str, str], ...]:
    return tuple(
        (hole.field, hole.kind, hole.content_kind)
        for hole in template.walk_holes()
    )


def _assert_page_round_trip(plan, page: _Page) -> dict:
    result = assert_extract(plan, page.html)
    assert result.status == "ok"
    assert result.drift == []
    assert residual_round_trip_equal(
        render(plan, result.extracted),
        page.html,
        result.residual,
        result.masks,
    )
    return result.extracted


def _matching_arm_names(oneof: Hole, page: _Page) -> list[str]:
    matches: list[str] = []
    for name, arm in oneof.arms or ():
        result = assert_extract(compile_template(arm), page.fragment)
        if result.status == "ok" and result.drift == []:
            matches.append(name)
    return matches


@pytest.mark.parametrize(
    ("families", "expected_form_count"),
    [
        (("article", "table"), 2),
        (("article", "table", "gallery"), 3),
        (("article", "table", "gallery", "product"), 4),
    ],
)
def test_large_unified_forms_are_order_invariant_and_route_each_page_once(
    families: tuple[str, ...],
    expected_form_count: int,
) -> None:
    pages = _pages(families)
    assert 20 <= len(pages) <= 60

    codecs: set[str] = set()
    field_signatures: set[tuple[tuple[str, str, str], ...]] = set()
    for seed in (3, 17, 101, 1009):
        [template] = induce(page.html for page in _ordered_pages(pages, seed))
        codec = to_codec_html(template)
        codecs.add(codec)
        field_signatures.add(_field_signature(template))
        assert to_codec_html(from_codec_html(codec)) == codec

        oneof = _direct_oneof(template)
        assert len(oneof.arms or ()) == expected_form_count
        assert template.parts[0] == _PREFIX
        assert template.parts[-1] == _SUFFIX
        assert sorted(_arm_family(arm) for _name, arm in oneof.arms or ()) == sorted(families)
        assert sum(hole.kind == "oneof" for hole in template.walk_holes()) == 1

        plan = compile_codec_html(codec, cache=False)
        for page in pages:
            extracted = _assert_page_round_trip(plan, page)
            selected = extracted[oneof.field]
            assert selected["form"] in {
                name for name, arm in oneof.arms or () if _arm_family(arm) == page.family
            }
            assert _matching_arm_names(oneof, page) == [selected["form"]]

        kinds = {hole.kind for hole in template.walk_holes()}
        assert {"oneof", "opt", "iter"} <= kinds
        assert "ONLY-ONCE-SINGLETON" in _frozen_text(template)

    assert len(codecs) == 1
    assert len(field_signatures) == 1


def test_form_names_remain_stable_when_repeated_forms_are_added() -> None:
    two_pages = _pages(("article", "table"))
    three_pages = _pages(("article", "table", "gallery"))
    four_pages = _pages(_FAMILIES)

    def names_by_family(pages: tuple[_Page, ...], seed: int) -> dict[str, str]:
        [template] = induce(page.html for page in _ordered_pages(pages, seed))
        oneof = _direct_oneof(template)
        return {_arm_family(arm): name for name, arm in oneof.arms or ()}

    baseline = names_by_family(two_pages, 7)
    for pages, seed in ((three_pages, 23), (four_pages, 47), (four_pages, 211)):
        expanded = names_by_family(pages, seed)
        assert expanded.keys() >= baseline.keys()
        for family, name in baseline.items():
            assert expanded[family] == name


def test_value_and_attribute_changes_do_not_create_forms_at_scale() -> None:
    pages = tuple(
        _Page(
            family="article",
            index=index,
            html=(
                '<html><body><article class="card" '
                f'data-record="record-{index}" data-theme="theme-{index % 5}">'
                f'<h1>Title {index}</h1><p>Body {index}</p>'
                f'<a href="/item/{index}">Item {index}</a></article></body></html>'
            ),
            fragment=(
                '<article class="card" '
                f'data-record="record-{index}" data-theme="theme-{index % 5}">'
                f'<h1>Title {index}</h1><p>Body {index}</p>'
                f'<a href="/item/{index}">Item {index}</a></article>'
            ),
        )
        for index in range(24)
    )
    codecs: set[str] = set()
    signatures: set[tuple[tuple[str, str, str], ...]] = set()
    for seed in (5, 55, 555):
        [template] = induce(page.html for page in _ordered_pages(pages, seed))
        codecs.add(to_codec_html(template))
        signatures.add(_field_signature(template))
        assert not any(hole.kind == "oneof" for hole in template.walk_holes())
        plan = compile_codec_html(to_codec_html(template), cache=False)
        for page in pages:
            _assert_page_round_trip(plan, page)
    assert len(codecs) == 1
    assert len(signatures) == 1


def test_insufficient_structural_evidence_is_compact_and_order_stable() -> None:
    common = '<html><body><header>Shared</header><main>'
    suffix = '</main><footer>Shared</footer></body></html>'
    pages = tuple(
        common + _article(index) + suffix
        for index in range(17)
    ) + (
        common + '<table><tbody><tr><td>Only table</td></tr></tbody></table>' + suffix,
        common + '<video controls src="only-video.mp4"></video>' + suffix,
        common + '<section><h2>Only section</h2></section>' + suffix,
    )
    assert 20 <= len(pages) <= 60

    codecs: set[str] = set()
    decisions: set[str] = set()
    fields: set[tuple[tuple[str, str, str], ...]] = set()
    for seed in (2, 29, 307):
        ordered = _ordered_pages(
            tuple(_Page("mixed", index, html, html) for index, html in enumerate(pages)),
            seed,
        )
        [template] = induce(page.html for page in ordered)
        codec = to_codec_html(template)
        codecs.add(codec)
        fields.add(_field_signature(template))
        structural = template.meta.get("structural_decisions")
        assert isinstance(structural, list) and len(structural) == 1
        [decision] = structural
        assert set(decision) == {
            "field", "decision", "fallback", "reason", "variants", "prompt"
        }
        assert decision["decision"] == "review"
        assert decision["fallback"] == "var"
        assert decision["reason"] in {
            "insufficient_repeated_dom_evidence",
            "no_repeated_certified_dom_forms",
        }
        assert decision["field"] in {hole.field for hole in template.walk_holes()}
        variants = decision["variants"]
        assert isinstance(variants, list)
        assert all(
            set(variant) == {"samples", "dom", "token_count"}
            for variant in variants
        )
        assert sum(int(variant["samples"]) for variant in variants) == len(pages)
        assert len(json.dumps(decision, sort_keys=True)) < 3000
        decisions.add(json.dumps(structural, sort_keys=True))
        assert not any(hole.kind == "oneof" for hole in template.walk_holes())

    assert len(codecs) == 1
    assert len(decisions) == 1
    assert len(fields) == 1
