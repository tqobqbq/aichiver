from site_package_sdk.template_tree import assert_extract
from site_package_sdk.template_tree.codec import to_codec_html


def _structural_envelope_page(index, accidental="TRAIN-ONLY"):
    doctype = (
        '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" '
        '"http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">'
    )

    def anchor(name):
        return (
            f'<section class="{name}" style="display:block">'
            '<div class="row"><div class="cell"></div></div></section>'
        )

    return (
        doctype
        + f"<html><head><title>Item {index}</title></head><body>"
        + anchor("identity")
        + f"<article>{accidental} identity {index}</article>"
        + anchor("summary")
        + f"<aside>{accidental} summary {index}</aside>"
        + anchor("history")
        + f"<main>{accidental} history {index}</main>"
        + anchor("footer")
        + "</body></html>"
    )


def test_hybrid_candidate_extracts_varying_text_without_freezing_training_labels():
    from site_package_sdk.template_tree.induce.hybrid_refinement import _hybrid_structural_templates
    from site_package_sdk.template_tree.lex import tokenize
    from site_package_sdk.template_tree.plan import compile_codec_html

    training = [_structural_envelope_page(0), _structural_envelope_page(1)]
    heldout = _structural_envelope_page(2, accidental="HELDOUT")
    forward = _hybrid_structural_templates([tokenize(html) for html in training], ["", ""], dense=None)
    reverse = _hybrid_structural_templates([tokenize(html) for html in reversed(training)], ["", ""], dense=None)

    assert forward
    assert [to_codec_html(template) for template in forward] == [
        to_codec_html(template) for template in reverse
    ]
    candidate = next(
        template
        for template in forward
        if any(hole.content_kind == "atomic" for hole in template.walk_holes())
    )
    plan = compile_codec_html(to_codec_html(candidate), cache=False)
    result = assert_extract(plan, heldout)

    assert result.status == "ok"
    assert any("HELDOUT identity 2" in str(value) for value in result.extracted.values())
    assert all(
        "TRAIN-ONLY" not in part
        for part in candidate.parts
        if isinstance(part, str)
    )


def test_hybrid_keyed_row_candidate_refines_all_direct_text_cells() -> None:
    from site_package_sdk.template_tree.induce.hybrid_refinement import _hybrid_structural_templates
    from site_package_sdk.template_tree.lex import tokenize
    from site_package_sdk.template_tree.plan import compile_codec_html

    def page(index: int, *, height: str, weight: str) -> str:
        marker = f"TRAIN-ONLY-{index}"
        table = (
            "<table>"
            f"<tr><th>Listed height</th><td>{height}</td></tr>"
            f"<tr><th>Listed weight</th><td>{weight}</td></tr>"
            f"<tr><th>Pro career</th><td>200{index}-present</td></tr>"
            "</table>"
        )
        return _structural_envelope_page(index, accidental=marker).replace(
            f"<article>{marker} identity {index}</article>",
            f"<article>{marker} identity {index}{table}</article>",
        )

    training = [
        page(1, height="6 ft 8 in", weight="220 lb"),
        page(2, height="6 ft 10 in", weight="240 lb"),
    ]
    heldout = page(3, height="6 ft 9 in", weight="230 lb")
    forward = _hybrid_structural_templates([tokenize(html) for html in training], ["", ""], dense=None)
    reverse = _hybrid_structural_templates([tokenize(html) for html in reversed(training)], ["", ""], dense=None)

    assert [to_codec_html(template) for template in forward] == [
        to_codec_html(template) for template in reverse
    ]
    keyed = [
        template
        for template in forward
        if any(hole.field == "Listed_height" for hole in template.walk_holes())
    ]
    assert len(keyed) == 1
    assert {"Listed_height", "Listed_weight"} <= {
        hole.field for hole in keyed[0].walk_holes()
    }
    plan = compile_codec_html(to_codec_html(keyed[0]), cache=False)
    assert all(assert_extract(plan, html).status == "ok" for html in training)
    result = assert_extract(plan, heldout)
    assert result.status == "ok"
    assert result.extracted["Listed_height"] == "6 ft 9 in"
    assert result.extracted["Listed_weight"] == "230 lb"


def test_hybrid_keyed_row_requires_unique_label_and_direct_text() -> None:
    from site_package_sdk.template_tree.induce.hybrid_refinement import _hybrid_keyed_row_variants

    first = (
        "<table>"
        "<tr><th>Listed height</th><td>6 ft 8 in</td></tr>"
        "</table>"
    )
    second = (
        "<table>"
        "<tr><th>Listed height</th><td>6 ft 10 in</td></tr>"
        "</table>"
    )
    assert set(_hybrid_keyed_row_variants((first, second))) == {"Listed height"}

    double_td_first = first.replace("<th>", '<td class="label">').replace("</th>", "</td>")
    double_td_second = second.replace("<th>", '<td class="label">').replace("</th>", "</td>")
    assert set(_hybrid_keyed_row_variants((double_td_first, double_td_second))) == {
        "Listed height"
    }

    duplicated = first.replace(
        "</table>",
        "<tr><th>Listed height</th><td>6 ft 7 in</td></tr></table>",
    )
    nested_first = first.replace("6 ft 8 in", "<strong>6 ft 8 in</strong>")
    nested_second = second.replace("6 ft 10 in", "<strong>6 ft 10 in</strong>")
    assert "Listed height" not in _hybrid_keyed_row_variants((duplicated, second))
    assert "Listed height" not in _hybrid_keyed_row_variants((nested_first, nested_second))


def test_hybrid_k5_double_td_rows_restore_optional_structure_losslessly() -> None:
    from site_package_sdk.template_tree.induce.certification import _candidate_is_lossless
    from site_package_sdk.template_tree.induce.hybrid_refinement import _hybrid_keyed_rows_template
    from site_package_sdk.template_tree.lex import tokenize

    samples = tuple(
        "<table>"
        f'<tr><td class="label">Name</td><td class="value">Camera {index}</td></tr>'
        + (
            f'<tr><td class="label">Color</td><td class="value">Blue {index}</td></tr>'
            if index % 2 == 0
            else ""
        )
        + f'<tr><td class="label">Price</td><td class="value">${10 + index}</td></tr>'
        "</table>"
        for index in range(5)
    )
    template = _hybrid_keyed_rows_template(samples)

    assert template is not None
    assert _candidate_is_lossless(template, [tokenize(sample) for sample in samples])
    holes = list(template.walk_holes())
    assert {"Name", "Price"} <= {hole.field for hole in holes}
    optional = [hole for hole in holes if hole.kind == "opt"]
    assert len(optional) == 1 and optional[0].presence == 0.6
    assert "Color" in "".join(
        part
        for part in optional[0].body.parts
        if isinstance(part, str)
    )


def test_hybrid_k5_optional_keyed_row_keeps_newline_boundaries_in_context() -> None:
    from site_package_sdk.template_tree.induce.certification import _candidate_is_lossless
    from site_package_sdk.template_tree.induce.hybrid_refinement import _hybrid_keyed_rows_template
    from site_package_sdk.template_tree.lex import tokenize

    samples = tuple(
        '<table>\n<tr><td class="label">Name</td>'
        f'<td class="value">Camera {index}</td></tr>\n'
        + (
            '<tr><td class="label">Color</td>'
            f'<td class="value">Blue {index}</td></tr>\n'
            if index % 2 == 0
            else "\n"
        )
        + '<tr><td class="label">Price</td>'
        f'<td class="value">${10 + index}</td></tr>\n</table>'
        for index in range(5)
    )
    forward = _hybrid_keyed_rows_template(samples)
    reverse = _hybrid_keyed_rows_template(tuple(reversed(samples)))

    assert forward is not None and reverse is not None
    assert to_codec_html(forward) == to_codec_html(reverse)
    assert _candidate_is_lossless(forward, [tokenize(sample) for sample in samples])
    optional = [hole for hole in forward.walk_holes() if hole.kind == "opt"]
    assert len(optional) == 1 and optional[0].presence == 0.6
    assert "Color" in "".join(
        part
        for part in optional[0].body.parts
        if isinstance(part, str)
    )
    assert any(hole.content_kind == "atomic" for hole in optional[0].body.walk_holes())


def test_hybrid_singleton_optional_stays_literal_not_var_or_oneof() -> None:
    from site_package_sdk.template_tree.induce.certification import _candidate_is_lossless
    from site_package_sdk.template_tree.induce.hybrid_refinement import _hybrid_optional_gap
    from site_package_sdk.template_tree.induce.models import _Namer
    from site_package_sdk.template_tree.plan import compile_codec_html
    from site_package_sdk.template_tree.render import render
    from site_package_sdk.template_tree.residual import residual_round_trip_equal
    from site_package_sdk.template_tree.lex import tokenize
    from site_package_sdk.template_tree.model import Template

    singleton = '<aside data-kind="experiment">ONLY-ONCE</aside>'
    samples = (singleton, "", "", "", "")
    optional = _hybrid_optional_gap(samples, _Namer())
    assert optional is not None and optional.kind == "opt" and optional.presence == 0.2
    assert optional.body is not None and optional.body.parts == [singleton]
    assert list(optional.body.walk_holes()) == []

    template = Template(parts=["<main>", optional, "</main>"], sample_count=5)
    pages = [tokenize(f"<main>{sample}</main>") for sample in samples]
    assert _candidate_is_lossless(template, pages)
    assert not any(hole.kind == "oneof" for hole in template.walk_holes())
    assert not any(hole.kind == "var" for hole in optional.body.walk_holes())

    plan = compile_codec_html(to_codec_html(template), cache=False)
    changed = '<main><aside data-kind="experiment">CHANGED</aside></main>'
    result = assert_extract(plan, changed)
    assert result.status == "drift"
    assert result.drift
    assert residual_round_trip_equal(
        render(plan, result.extracted),
        changed,
        result.residual,
        result.masks,
    )


def test_hybrid_contextual_keyed_boundary_spans_rich_gap_and_right_literal() -> None:
    from site_package_sdk.template_tree.induce.certification import _candidate_is_lossless
    from site_package_sdk.template_tree.induce.hybrid_refinement import (
        _compose_hybrid_refinement,
        _hybrid_contextual_keyed_replacement,
    )
    from site_package_sdk.template_tree.lex import tokenize
    from site_package_sdk.template_tree.model import Hole, Template

    left = (
        '<table><tr><td class="label">Product Name</td>'
        '<td class="value">'
    )
    right = (
        '</td></tr><tr><td class="label">Product Type</td>'
        '<td class="value">Camera</td></tr></table>'
    )
    gaps = tuple(
        f"Camera {index}"
        + (
            '</td></tr><tr><td class="label">Marketing Information</td>'
            f'<td class="value">Pitch {index}'
            if index % 2 == 0
            else ""
        )
        for index in range(5)
    )

    def refine(samples: tuple[str, ...]) -> Template:
        template = Template(parts=[
            left,
            Hole(field="region", content_kind="rich_html", samples=samples),
            right,
        ], sample_count=len(samples))
        replacement = _hybrid_contextual_keyed_replacement(template, 1)
        assert replacement is not None and replacement.end == 3
        return _compose_hybrid_refinement(template, {1: replacement}, {1})

    forward = refine(gaps)
    reverse = refine(tuple(reversed(gaps)))
    pages = [tokenize(left + gap + right) for gap in gaps]

    assert to_codec_html(forward) == to_codec_html(reverse)
    assert _candidate_is_lossless(forward, pages)
    assert any(hole.field == "Product_Name" for hole in forward.walk_holes())
    optional = [hole for hole in forward.walk_holes() if hole.kind == "opt"]
    assert len(optional) == 1 and optional[0].presence == 0.6


def test_hybrid_k5_dense_refinement_is_order_invariant() -> None:
    from site_package_sdk.template_tree.induce.anchors import _anchor_envelope_templates
    from site_package_sdk.template_tree.induce.hybrid_refinement import _hybrid_structural_templates
    from site_package_sdk.template_tree.lex import tokenize

    pages = [
        _structural_envelope_page(index, accidental=f"VALUE-{index}").replace(
            f"<article>VALUE-{index} identity {index}</article>",
            "<article>"
            f'<table><tr><td class="label">Name</td><td>Camera {index}</td></tr>'
            + (
                f'<tr><td class="label">Color</td><td>Blue {index}</td></tr>'
                if index % 2 == 0
                else ""
            )
            + f'<tr><td class="label">Price</td><td>${10 + index}</td></tr></table>'
            "</article>",
        )
        for index in range(5)
    ]
    token_pages = [tokenize(page) for page in pages]
    reverse_pages = list(reversed(token_pages))
    urls = [""] * 5
    forward = _hybrid_structural_templates(
        token_pages, urls, dense=_anchor_envelope_templates(token_pages, urls)[0]
    )
    reverse = _hybrid_structural_templates(
        reverse_pages, urls, dense=_anchor_envelope_templates(reverse_pages, urls)[0]
    )

    assert forward
    assert [to_codec_html(template) for template in forward] == [
        to_codec_html(template) for template in reverse
    ]
    assert any(hole.kind == "opt" for hole in forward[0].walk_holes())
    assert any(hole.content_kind == "atomic" for hole in forward[0].walk_holes())
