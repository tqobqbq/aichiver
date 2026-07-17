from __future__ import annotations

from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.extract import assert_extract
from webarchiver.site_ai.template_tree.induce import induce
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.plan import compile_codec_html
from webarchiver.site_ai.template_tree.render import render
from webarchiver.site_ai.template_tree.residual import residual_round_trip_equal


def _a(page: int, index: int) -> str:
    return (
        '<article class="entry"><h2>'
        f"Entry {page}-{index}"
        "</h2></article>"
    )


_FIXED_B = '<div class="between" aria-hidden="true">•</div>'


def _fixed_separator_page(page: int, count: int) -> str:
    return (
        '<html><body><main><section class="feed">'
        + _FIXED_B.join(_a(page, index) for index in range(count))
        + "</section></main></body></html>"
    )


def _paired_b(page: int, index: int) -> str:
    return (
        '<aside class="metadata"><span class="rank">'
        f"Rank {page}-{index}"
        "</span></aside>"
    )


def _paired_page(page: int, count: int) -> str:
    return (
        '<html><body><main><section class="feed">'
        + "".join(_a(page, index) + _paired_b(page, index) for index in range(count))
        + "</section></main></body></html>"
    )


def _mixed_tail_page(page: int, *, trailing_a: bool) -> str:
    body = _a(page, 0) + _FIXED_B + _a(page, 1) + _FIXED_B
    if trailing_a:
        body += _a(page, 2)
    return f'<html><body><main><section class="feed">{body}</section></main></body></html>'


def _single_order_stable_template(pages: tuple[str, ...]) -> Template:
    forward = induce(pages)
    reverse = induce(reversed(pages))

    assert len(forward) == len(reverse) == 1
    assert to_codec_html(forward[0]) == to_codec_html(reverse[0])
    return forward[0]


def _assert_generated_pages(template: Template, pages: tuple[str, ...]) -> None:
    plan = compile_codec_html(to_codec_html(template), cache=False)
    for page in pages:
        result = assert_extract(plan, page)
        assert result.status == "ok"
        rendered = render(plan, result.extracted)
        assert residual_round_trip_equal(rendered, page, result.residual, result.masks)


def _only_iterator(template: Template) -> Hole:
    iterators = [hole for hole in template.walk_holes() if hole.kind == "iter"]
    assert len(iterators) == 1
    return iterators[0]


def _literal_html(template: Template | None) -> str:
    if template is None:
        return ""
    return "".join(part for part in template.parts if isinstance(part, str))


def test_fixed_between_nodes_become_iterator_separator() -> None:
    pages = (
        _fixed_separator_page(0, 3),  # A1 B A2 B A3
        _fixed_separator_page(1, 4),  # A1 B A2 B A3 B A4
    )

    template = _single_order_stable_template(pages)
    iterator = _only_iterator(template)

    assert iterator.count == (3, 3, 4)
    assert iterator.separator is not None
    assert 'class="entry"' in _literal_html(iterator.item)
    assert _literal_html(iterator.separator) == _FIXED_B
    assert list(iterator.separator.walk_holes()) == []
    _assert_generated_pages(template, pages)

    plan = compile_codec_html(to_codec_html(template), cache=False)
    for page, count in zip(pages, (3, 4), strict=True):
        record = assert_extract(plan, page).extracted
        assert set(record) == {iterator.field}
        assert len(record[iterator.field]) == count


def test_varying_paired_b_is_part_of_each_item_not_a_separator() -> None:
    pages = (
        _paired_page(0, 2),
        _paired_page(1, 3),
    )

    template = _single_order_stable_template(pages)
    iterator = _only_iterator(template)
    item_literals = _literal_html(iterator.item)

    assert iterator.count == (2, 2, 3)
    assert iterator.separator is None
    assert 'class="entry"' in item_literals
    assert 'class="metadata"' in item_literals
    assert len(list(iterator.item.walk_holes())) >= 2
    _assert_generated_pages(template, pages)

    plan = compile_codec_html(to_codec_html(template), cache=False)
    for page, count in zip(pages, (2, 3), strict=True):
        items = assert_extract(plan, page).extracted[iterator.field]
        assert len(items) == count
        assert all(len(item) >= 2 for item in items)


def test_abab_and_ababa_preserve_trailing_tail_without_false_separator() -> None:
    pages = (
        _mixed_tail_page(0, trailing_a=False),  # A B A B
        _mixed_tail_page(1, trailing_a=True),   # A B A B A
    )

    template = _single_order_stable_template(pages)
    iterator = _only_iterator(template)
    optionals = [hole for hole in template.walk_holes() if hole.kind == "opt"]

    assert iterator.separator is None
    assert 'class="entry"' in _literal_html(iterator.item)
    assert 'class="between"' in _literal_html(iterator.item)
    assert len(optionals) == 1
    assert 'class="entry"' in _literal_html(optionals[0].body)
    _assert_generated_pages(template, pages)
