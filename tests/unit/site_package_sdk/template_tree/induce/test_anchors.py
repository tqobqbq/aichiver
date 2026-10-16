from site_package_sdk.template_tree import assert_extract, induce
from site_package_sdk.template_tree.codec import to_codec_html


def _envelope_anchor(label):
    return f"<!-- {label}:{label * 80} -->"


def _envelope_pages(count=3):
    anchors = [_envelope_anchor(label) for label in "ABCD"]
    return [
        anchors[0]
        + f"<section><h1>Title {i}</h1></section>"
        + anchors[1]
        + f"<aside>Summary {i}</aside>"
        + anchors[2]
        + f"<footer>Footer {i}</footer>"
        + anchors[3]
        for i in range(count)
    ]


def test_anchor_envelope_supports_three_pages_and_round_trips():
    from site_package_sdk.template_tree.codec import from_codec_html
    from site_package_sdk.template_tree.induce.anchors import _anchor_envelope_templates
    from site_package_sdk.template_tree.lex import tokenize
    from site_package_sdk.template_tree.plan import compile_codec_html
    from site_package_sdk.template_tree.render import render
    from site_package_sdk.template_tree.residual import apply_residual

    pages = _envelope_pages()
    template = _anchor_envelope_templates([tokenize(html) for html in pages], ["", "", ""])[0]

    assert template is not None and template.sample_count == len(pages)
    assert [hole.field for hole in template.holes()] == ["region_1", "region_2", "region_3"]
    codec = to_codec_html(template)
    reversed_template = _anchor_envelope_templates([tokenize(html) for html in reversed(pages)], ["", "", ""])[0]
    assert reversed_template is not None
    assert to_codec_html(reversed_template) == codec
    assert to_codec_html(from_codec_html(codec)) == codec
    plan = compile_codec_html(codec, cache=False)
    for html in pages:
        result = assert_extract(plan, html)
        assert result.status == "ok"
        assert apply_residual(render(plan, result.extracted), result.residual) == html


def test_anchor_envelope_is_used_after_no_iterator_candidate_fails(monkeypatch):
    from importlib import import_module

    induce_mod = import_module("site_package_sdk.template_tree.induce.api")
    original_gate = induce_mod._candidate_is_self_consistent

    def only_accept_envelope(template, pages):
        fields = {hole.field for hole in template.holes()}
        return bool(fields) and all(field.startswith("region_") for field in fields) and original_gate(template, pages)

    monkeypatch.setattr(induce_mod, "_candidate_is_self_consistent", only_accept_envelope)
    pages = _envelope_pages()

    templates = induce(pages)

    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    assert len(list(templates[0].holes())) == 3


def test_anchor_envelope_rejects_two_edge_anchors_and_a_giant_gap():
    from site_package_sdk.template_tree.induce.anchors import _anchor_envelope_templates
    from site_package_sdk.template_tree.lex import tokenize

    left, middle, right = (_envelope_anchor(label) for label in "ABC")
    two_anchor_pages = [left + (char * 1000) + right for char in "xy"]
    giant_gap_pages = [
        left + f"small-{i}" + middle + (char * 4000) + right
        for i, char in enumerate("xy")
    ]

    assert _anchor_envelope_templates([tokenize(html) for html in two_anchor_pages], ["", ""])[0] is None
    assert _anchor_envelope_templates([tokenize(html) for html in giant_gap_pages], ["", ""])[0] is None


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


def test_conservative_envelope_does_not_freeze_two_page_coincidences():
    from site_package_sdk.template_tree.induce.anchors import _anchor_envelope_templates
    from site_package_sdk.template_tree.lex import tokenize
    from site_package_sdk.template_tree.plan import compile_codec_html

    training = [_structural_envelope_page(0), _structural_envelope_page(1)]
    heldout = _structural_envelope_page(2, accidental="HELDOUT")
    _dense, conservative = _anchor_envelope_templates(
        [tokenize(html) for html in training],
        ["", ""],
    )

    assert conservative is not None
    assert not any(
        "TRAIN-ONLY" in part
        for part in conservative.parts
        if isinstance(part, str)
    )
    plan = compile_codec_html(to_codec_html(conservative), cache=False)
    assert all(assert_extract(plan, html).status == "ok" for html in training)
    assert assert_extract(plan, heldout).status == "ok"
    assert assert_extract(plan, heldout.replace("</body>", "</section>")).status == "drift"


def test_public_induce_keeps_one_maximal_candidate_when_a_conservative_alternative_exists(monkeypatch):
    from importlib import import_module

    from site_package_sdk.template_tree.plan import compile_codec_html

    induce_mod = import_module("site_package_sdk.template_tree.induce.api")
    monkeypatch.setattr(induce_mod, "_CONSERVATIVE_HOLE_THRESHOLD", 0)
    training = [_structural_envelope_page(0), _structural_envelope_page(1)]

    forward = induce(training)
    reverse = induce(reversed(training))

    assert len(forward) == 1
    assert [to_codec_html(template) for template in forward] == [
        to_codec_html(template) for template in reverse
    ]
    for template in forward:
        plan = compile_codec_html(to_codec_html(template), cache=False)
        assert all(assert_extract(plan, html).status == "ok" for html in training)
