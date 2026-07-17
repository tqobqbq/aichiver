from __future__ import annotations

from importlib import import_module
from typing import Callable, Iterable

import pytest

from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.extract import assert_extract
from webarchiver.site_ai.template_tree.model import Template
from webarchiver.site_ai.template_tree.plan import compile_codec_html


Inducer = Callable[[Iterable[str]], list[Template]]


def _article(index: int) -> str:
    return (
        '<html><body><article class="story"><header>'
        f"<h1>Article {index}</h1></header><section>"
        f"<p>Body {index} unique text.</p></section><aside>"
        f'<a href="/related/{index}">Related {index}</a>'
        "</aside></article></body></html>"
    )


def _table(index: int) -> str:
    rows = "".join(
        f"<tr><td>Product {index}-{row}</td><td>{10 + index + row}</td></tr>"
        for row in range(2 + index % 2)
    )
    return (
        '<html><body><table class="prices"><thead><tr>'
        "<th>Product</th><th>Price</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></body></html>"
    )


ARTICLES = tuple(_article(index) for index in range(3))
TABLES = tuple(_table(index) for index in range(3))
PAGES = (*ARTICLES, *TABLES)

# Covers forward/reverse insertion, whole-family reversal, alternating families,
# and rotations that put every sample near both ends without running all 6! cases.
REPRESENTATIVE_ORDERS = (
    (0, 1, 2, 3, 4, 5),
    (5, 4, 3, 2, 1, 0),
    (3, 4, 5, 0, 1, 2),
    (2, 1, 0, 5, 4, 3),
    (0, 3, 1, 4, 2, 5),
    (3, 0, 4, 1, 5, 2),
    (1, 4, 2, 5, 0, 3),
    (4, 1, 5, 2, 3, 0),
    (2, 5, 1, 4, 0, 3),
    (5, 2, 4, 1, 3, 0),
    (1, 2, 3, 4, 5, 0),
    (4, 3, 2, 1, 0, 5),
)


def _inducers() -> tuple[Inducer, Inducer]:
    module = import_module("webarchiver.site_ai.template_tree.induce")
    legacy = getattr(module, "induce_legacy", None)
    if not callable(legacy):
        pytest.fail("expected induce_legacy(samples) as the production-switch oracle")
    return module.induce, legacy


def _codec_list(inducer: Inducer, pages: Iterable[str]) -> list[str]:
    return [to_codec_html(template) for template in inducer(iter(pages))]


def test_default_inducer_unifies_legacy_clusters_into_one_template() -> None:
    induce, induce_legacy = _inducers()

    legacy = induce_legacy(iter(PAGES))
    default = induce(iter(PAGES))

    assert sorted(template.sample_count for template in legacy) == [3, 3]
    assert len(default) == 1
    assert default[0].sample_count == len(PAGES)
    oneofs = [hole for hole in default[0].holes() if hole.kind == "oneof"]
    assert len(oneofs) == 1
    assert len(oneofs[0].arms or ()) == 2


def test_default_inducer_candidate_list_is_stable_across_insertion_orders() -> None:
    induce, _induce_legacy = _inducers()
    expected = _codec_list(induce, PAGES)

    assert len(expected) == 1
    for order in REPRESENTATIVE_ORDERS:
        assert _codec_list(induce, (PAGES[index] for index in order)) == expected


def test_default_inducer_routes_each_family_through_one_distinct_form() -> None:
    induce, _induce_legacy = _inducers()
    [template] = induce(iter(PAGES))
    [oneof] = [hole for hole in template.holes() if hole.kind == "oneof"]
    plan = compile_codec_html(to_codec_html(template), cache=False)
    results = [assert_extract(plan, page) for page in PAGES]

    assert all(result.status == "ok" for result in results)
    forms = [result.extracted[oneof.field]["form"] for result in results]
    assert len(set(forms[: len(ARTICLES)])) == 1
    assert len(set(forms[len(ARTICLES) :])) == 1
    assert forms[0] != forms[-1]
