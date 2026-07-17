from __future__ import annotations

from importlib import import_module
from itertools import permutations

import pytest

from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.extract import assert_extract
from webarchiver.site_ai.template_tree.induce import induce
from webarchiver.site_ai.template_tree.plan import compile_codec_html


def _page(index: int, *, promo: bool, item_count: int) -> str:
    optional = f'<aside class="promo">Offer {index}</aside>' if promo else ""
    items = "".join(
        f'<li class="row">Item {index}-{item_index}</li>'
        for item_index in range(item_count)
    )
    return (
        "<html><body><header>Stable navigation</header><main>"
        f"<h1>Title {index}</h1>{optional}"
        f'<ul class="items">{items}</ul>'
        "</main><footer>Stable footer</footer></body></html>"
    )


def test_incremental_induction_is_fully_order_independent() -> None:
    """Adding the same evidence in any order must produce one identical codec."""
    induce_module = import_module("webarchiver.site_ai.template_tree.induce")
    induce_incremental = getattr(induce_module, "induce_incremental", None)
    if not callable(induce_incremental):
        pytest.fail(
            "expected induce_incremental(samples) to return list[Template], matching induce(samples)"
        )

    pages = (
        _page(0, promo=False, item_count=1),
        _page(1, promo=True, item_count=2),
        _page(2, promo=False, item_count=3),
        _page(3, promo=True, item_count=2),
    )
    legacy_codec = to_codec_html(induce(pages)[0])
    expected_codec: str | None = None
    expected_semantics = None

    for ordered_pages in permutations(pages):
        templates = induce_incremental(iter(ordered_pages))

        assert len(templates) == 1
        template = templates[0]
        codec = to_codec_html(template)
        semantics = from_codec_html(codec)
        assert to_codec_html(semantics) == codec
        if expected_codec is None:
            expected_codec = codec
            expected_semantics = semantics
            assert semantics.sample_count == len(pages)
            assert "<header>Stable navigation</header>" in codec
            assert "<footer>Stable footer</footer>" in codec
            holes = list(semantics.walk_holes())
            assert {"var", "opt", "iter"} <= {hole.kind for hole in holes}
            assert next(hole for hole in holes if hole.kind == "opt").presence == 0.5
            assert next(hole for hole in holes if hole.kind == "iter").count == (1, 2, 3)
            assert codec == legacy_codec
        else:
            assert codec == expected_codec
            assert semantics == expected_semantics

        plan = compile_codec_html(codec, cache=False)
        assert all(assert_extract(plan, page).status == "ok" for page in pages)


def test_incremental_same_type_path_does_not_call_single_link(monkeypatch) -> None:
    induce_module = import_module("webarchiver.site_ai.template_tree.induce")

    def reject_cluster(_pages):
        raise AssertionError("single-link clustering must not run")

    monkeypatch.setattr(induce_module, "_cluster", reject_cluster)
    pages = [_page(index, promo=index % 2 == 0, item_count=2 + index % 2) for index in range(4)]

    templates = induce_module.induce_incremental(pages)

    assert len(templates) == 1
    assert all(assert_extract(templates[0], page).status == "ok" for page in pages)
