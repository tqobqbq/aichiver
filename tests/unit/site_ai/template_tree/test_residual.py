from aichiver.site_ai.template_tree import assert_extract, induce, render
from aichiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from aichiver.site_ai.template_tree.model import Hole, Template
from aichiver.site_ai.template_tree.residual import (
    ResidualMask,
    apply_residual,
    residual_quality,
    residual_bytes,
    residual_replaced_bytes,
    residual_round_trip_equal,
    validate_residual,
)
from aichiver.site_ai.template_tree.roundtrip import residual_for_page
from aichiver.site_ai.template_tree.render import RenderedSpan
import pytest


def _shop(i):
    rel = "".join(f'<li class="card">r{r}</li>' for r in range(3 + i % 3))
    return (f'<html><body><main><div class="product"><h1>Item {i}</h1>'
            f'<p class="price">${10 + i}.00</p></div><ul class="related">{rel}</ul>'
            f"<footer>Tom &amp; Jerry</footer></main></body></html>")


def _tree():
    return induce([{"html": _shop(i)} for i in range(6)])[0]


def test_residual_reconstructs_a_clean_page_byte_exact():
    t = _tree()
    page = _shop(99)
    record, res = residual_for_page(t, page)
    assert apply_residual(render(t, record), res) == page


def test_residual_reconstructs_a_prettified_page_byte_exact():
    t = _tree()                                         # induced from compact HTML
    page = _shop(99).replace("><", ">\n  <")            # reindented deploy
    record, res = residual_for_page(t, page)
    assert apply_residual(render(t, record), res) == page
    assert residual_bytes(res) > 0                      # the added whitespace lives in the residual


def test_residual_bytes_counts_utf8_and_surrogateescape_bytes():
    assert residual_bytes([(0, 0, "中")]) == 3
    assert residual_bytes([(0, 0, "\udcff")]) == 1


def test_residual_replaced_bytes_can_use_rendered_byte_lengths():
    assert residual_replaced_bytes([(0, 1, "x")], [3]) == 3
    breakdown, _quality = residual_quality([(0, 1, "x")], page_bytes=10, replaced_byte_lengths=[3])
    assert breakdown["replaced_bytes"] == 3
    assert breakdown["unexplained_replaced_bytes"] == 3


def test_assert_extract_reports_multibyte_replaced_bytes_from_same_pass():
    t = Template(parts=["<p>", Hole(field="title"), "</p>"])
    result = assert_extract(t, "<p> 中 </p>")

    assert result.status == "ok"
    assert result.extracted["title"] == "中"
    assert result.residual_breakdown["declared_bytes"] == len(" 中 ".encode("utf-8"))
    assert result.residual_breakdown["declared_replaced_bytes"] == len("中".encode("utf-8"))
    assert result.residual_breakdown["unexplained_bytes"] == 0
    assert result.quality["has_unexplained_residual"] is False


def test_value_edge_source_spelling_is_declared_without_hiding_literal_whitespace():
    t = Template(parts=["<main><p>", Hole(field="description"), "</p><b>fixed</b></main>"])
    result = assert_extract(t, "<main><p>reader text </p> <b>fixed</b></main>")

    assert result.status == "ok"
    assert result.extracted == {"description": "reader text"}
    assert result.residual_breakdown["declared_bytes"] == 1
    assert result.residual_breakdown["unexplained_bytes"] == 1
    assert result.quality["has_unexplained_residual"] is True
    assert apply_residual(render(t, result.extracted), result.residual) == (
        "<main><p>reader text </p> <b>fixed</b></main>"
    )


def test_derived_value_edge_source_spelling_is_declared_but_still_asserted():
    t = Template(
        parts=[
            "<main><p>",
            Hole(field="body"),
            "</p><meta content=\"",
            Hole(field="summary", derive=["identity", {"field": "body"}]),
            '\"></main>',
        ]
    )
    result = assert_extract(
        t,
        '<main><p>reader text</p><meta content="reader text "></main>',
    )

    assert result.status == "ok"
    assert result.extracted == {"body": "reader text"}
    assert result.residual_breakdown["declared_bytes"] == 1
    assert result.residual_breakdown["unexplained_bytes"] == 0
    assert result.quality["has_unexplained_residual"] is False


def test_residual_reconstructs_entity_bearing_text():
    t = _tree()
    page = _shop(5)                                     # footer has Tom &amp; Jerry (render double-escapes it)
    record, res = residual_for_page(t, page)
    assert apply_residual(render(t, record), res) == page


def test_residual_reconstructs_varying_non_dom_tokens_and_attrs():
    def page(i: int) -> str:
        extra = f' data-extra="x{i}"' if i else ""
        return (
            f'<!doctype html build-{i}>'
            f'<?wa build="{i}"?>'
            '<html><head>'
            f'<meta name="build" content="{i}">'
            '</head><body>'
            f'<!-- build {i} -->'
            f'<main><a class="buy"{extra} href="/p/{i}">Item {i}</a>'
            '<script>const stable = "{{not-a-codec-hole}}";</script>'
            '</main></body></html>'
        )

    t = induce([{"html": page(i)} for i in range(6)])[0]
    live = page(9)
    result = assert_extract(t, live)

    assert result.status == "ok"
    codec_body = to_codec_html(t).split("</script>\n", 1)[1]
    assert "build-0" not in codec_body
    assert "<!-- build 0 -->" not in codec_body
    assert apply_residual(render(t, result.extracted), result.residual) == live


def test_assert_extract_emits_residual_without_render_diff(monkeypatch):
    from aichiver.site_ai.template_tree import residual as residual_mod

    def fail_diff(*_args, **_kwargs):
        raise AssertionError("assert_extract must not compute residual via render+diff")

    monkeypatch.setattr(residual_mod, "_diff", fail_diff)
    t = _tree()
    page = _shop(99).replace("><", ">\n  <")
    result = assert_extract(t, page)

    assert result.status == "ok"
    assert apply_residual(render(t, result.extracted), result.residual) == page


def test_assert_extract_captures_page_suffix_after_the_last_template_anchor():
    template = Template(parts=["<main>stable</main>"])
    suffix = "<!-- end marker -->\n<script>survey.bootstrap()</script>"
    page = render(template, {}) + suffix

    result = assert_extract(template, page)
    rendered = render(template, result.extracted)

    assert result.status == "ok"
    assert result.residual[-1] == (len(rendered), len(rendered), suffix)
    assert result.residual_breakdown["unexplained_bytes"] == len(suffix)
    assert apply_residual(rendered, result.residual) == page


def test_adjacent_absent_optionals_preserve_unmatched_text_once():
    first = Hole(
        field="first",
        kind="opt",
        body=Template(parts=['<aside class="first">First</aside>']),
    )
    second = Hole(
        field="second",
        kind="opt",
        body=Template(parts=['<aside class="second">Second</aside>']),
    )
    template = Template(parts=["<main>", first, second, "<footer>Stable</footer></main>"])
    unseen = "previously unseen bare text"
    page = f"<main>{unseen}<footer>Stable</footer></main>"

    result = assert_extract(template, page)
    rendered = render(template, result.extracted)

    assert result.status == "drift"
    assert result.extracted == {"first": None, "second": None}
    assert [(item.kind, item.reason) for item in result.drift] == [
        ("anchor", "unexpected_content_before_next_anchor"),
    ]
    assert result.residual == [(len("<main>"), len("<main>"), unseen)]
    assert sum(op[2].count(unseen) for op in result.residual) == 1
    assert residual_round_trip_equal(rendered, page, result.residual, result.masks)


def test_beachaudio_0238_style_absent_optionals_preserve_description_text():
    paragraph = Hole(
        field="description_paragraph",
        kind="opt",
        body=Template(parts=["<p>", Hole(field="description"), "</p>"]),
    )
    singleton = Hole(
        field="singleton_features",
        kind="opt",
        body=Template(parts=["<LI>AntiShake Technology<LI>10.1 Megapixel CCD"]),
    )
    prefix = (
        '<H3><a name="Description">Description</a></H3>'
        '<div id=layerGeneral><!-- layerDesc --><div id="unknownDesc"><!-- unknowDesc -->'
    )
    suffix = (
        '<!-- unknownDesc --></div><!-- layerDesc --></div>'
        '<div id="layerGeneral"><!-- layerFea -->'
        '<H3><a name="Features">Features</a></H3></div>'
    )
    template = Template(parts=[prefix, paragraph, singleton, suffix])
    description = (
        "\n14.1 megapixel digital camera ultra compact 28mm lens and 8x optical zoom "
        "bring your images closer without losing picture quality\n"
    )
    page = f"{prefix}{description}{suffix}"

    result = assert_extract(template, page)
    rendered = render(template, result.extracted)

    assert result.status == "drift"
    assert result.extracted == {
        "description_paragraph": None,
        "singleton_features": None,
    }
    assert len(result.residual) == 1
    assert result.residual[0][2] == description
    assert residual_round_trip_equal(rendered, page, result.residual, result.masks)


def test_drift_missing_literal_is_deleted_while_unknown_structure_is_preserved():
    template = Template(parts=[
        "<main><header>stable</header>",
        "<aside>frozen singleton</aside>",
        "<footer>stable</footer></main>",
    ])
    page = "<main><header>stable</header><section>new arm</section><footer>stable</footer></main>"

    result = assert_extract(template, page)
    rendered = render(template, result.extracted)

    assert result.status == "drift"
    assert [(item.kind, item.reason) for item in result.drift] == [("anchor", "anchor_missing")]
    assert result.extracted == {}
    assert any(start < end and original == "" for start, end, original in result.residual)
    assert residual_round_trip_equal(rendered, page, result.residual, result.masks)


def test_drift_missing_dynamic_anchor_deletes_its_rendered_run():
    template = Template(parts=[
        "<main><i>stable</i>",
        '<a href="',
        Hole(field="url"),
        '">Link</a>',
        "<footer>stable</footer></main>",
    ])
    page = '<main><i>stable</i><button data-url="/new">Link</button><footer>stable</footer></main>'

    result = assert_extract(template, page)
    rendered = render(template, result.extracted)

    assert result.status == "drift"
    assert any(item.reason == "anchor_missing" for item in result.drift)
    assert residual_round_trip_equal(rendered, page, result.residual, result.masks)


def test_repeated_field_spelling_uses_one_render_value_and_local_residual():
    template = Template(parts=[
        '<main><a title="',
        Hole(field="title"),
        '">',
        Hole(field="title"),
        "</a><footer>stable</footer></main>",
    ])
    page = '<main><a title="Complete product title">Complete...</a><footer>stable</footer></main>'

    result = assert_extract(template, page)
    rendered = render(template, result.extracted)

    assert result.status == "drift"
    assert [(item.kind, item.reason) for item in result.drift] == [
        ("equal", "repeated_field_values_differ"),
    ]
    assert result.extracted == {"title": "Complete product title"}
    assert rendered == (
        '<main><a title="Complete product title">Complete product title</a>'
        "<footer>stable</footer></main>"
    )
    assert residual_round_trip_equal(rendered, page, result.residual, result.masks)


def test_drift_optional_resync_preserves_tail_before_the_next_anchor():
    selected_a = Hole(
        field="selected_a",
        kind="opt",
        body=Template(parts=[" selected"]),
    )
    selected_c = Hole(
        field="selected_c",
        kind="opt",
        body=Template(parts=[" selected"]),
    )
    template = Template(parts=[
        '<select><option value="a"',
        selected_a,
        '>A</option><option value="b">B</option><option value="c"',
        selected_c,
        ">C</option></select>",
    ])
    page = (
        '<select><option value="a">A</option>'
        '<option value="b" selected>B</option>'
        '<option value="c">C</option></select>'
    )

    result = assert_extract(template, page)
    rendered = render(template, result.extracted)

    assert result.status == "drift"
    assert result.extracted == {"selected_a": None, "selected_c": {}}
    assert residual_round_trip_equal(rendered, page, result.residual, result.masks)


def test_zero_match_iterator_preserves_the_unrecognized_local_block():
    item = Template(parts=['<li class="known">', Hole(field="value"), "</li>"])
    template = Template(parts=[
        "<main><ul>",
        Hole(field="items", kind="iter", item=item, count=(0, 0, 3)),
        "</ul><footer>stable</footer></main>",
    ])
    page = '<main><ul><li class="new">X</li></ul><footer>stable</footer></main>'

    result = assert_extract(template, page)
    rendered = render(template, result.extracted)

    assert result.status == "ok"
    assert result.extracted == {"items": []}
    assert residual_round_trip_equal(rendered, page, result.residual, result.masks)


def test_terminal_codec_newline_does_not_charge_the_stable_suffix_as_residual():
    suffix = "</article></main><footer>Aichiver Evaluation</footer></body></html>"
    codec = to_codec_html(Template(parts=["<main><article>", Hole(field="title"), suffix])) + "\n"
    template = from_codec_html(codec)
    page = f"<main><article>Stable anchors{suffix}"

    result = assert_extract(template, page)
    rendered = render(template, result.extracted)

    assert template.parts[-1] == suffix + "\n"  # maximal literal remains intact
    assert result.status == "ok"
    assert result.residual == [(len(rendered) - 1, len(rendered), "")]
    assert result.residual_breakdown["unexplained_bytes"] == 0
    assert result.residual_breakdown["unexplained_replaced_bytes"] == 1
    assert result.quality["has_unexplained_residual"] is True
    assert apply_residual(rendered, result.residual) == page


def test_residual_algebra_rejects_overlapping_or_out_of_range_spans():
    validate_residual([(0, 1, "x"), (1, 1, "")], rendered_len=3)
    with pytest.raises(ValueError, match="overlap|order"):
        validate_residual([(2, 3, "x"), (1, 2, "y")], rendered_len=3)
    with pytest.raises(ValueError, match="exceeds"):
        validate_residual([(0, 4, "x")], rendered_len=3)
    with pytest.raises(ValueError, match="bad span"):
        validate_residual([(2, 1, "x")], rendered_len=3)


def test_volatile_value_residual_is_declared_not_unexplained():
    t = Template(parts=['<input name="csrf" value="', Hole(field="csrf", volatile=True), '">'])
    result = assert_extract(t, '<input name="csrf" value="abc123TOKEN">')

    assert result.status == "ok"
    assert "csrf" not in result.extracted
    assert apply_residual(render(t, result.extracted), result.residual) == '<input name="csrf" value="abc123TOKEN">'
    assert result.residual_breakdown["declared_bytes"] == len("abc123TOKEN")
    assert result.residual_breakdown["unexplained_bytes"] == 0
    assert result.quality["has_unexplained_residual"] is False


def test_default_value_residual_is_declared_not_unexplained():
    t = Template(
        parts=["<aside>", Hole(field="ad_slot", default=True), "</aside>"],
        meta={"defaults": {"ad_slot": "sample"}},
    )
    page = "<aside>live ad</aside>"
    result = assert_extract(t, page)

    assert result.status == "ok"
    assert result.extracted == {}
    assert apply_residual(render(t, result.extracted), result.residual) == page
    assert result.residual_breakdown["declared_count"] == 1
    assert result.residual_breakdown["unexplained_count"] == 0
    assert result.quality["has_unexplained_residual"] is False


def test_embedded_json_carrier_residual_is_declared_not_unexplained():
    t = Template(parts=[
        "<script>",
        Hole(
            field="data",
            content_kind="rich_html",
            embedded="ld+json",
            embedded_align={"constant": {"type": "product"}, "data_paths": ["sku"]},
        ),
        "</script>",
    ])
    page = '<script>{"sku":"S1","type":"product"}</script>'
    result = assert_extract(t, page)

    assert result.status == "ok"
    assert result.extracted == {"data.sku": "S1"}
    assert apply_residual(render(t, result.extracted), result.residual) == page
    assert result.residual_breakdown["declared_count"] == 1
    assert result.residual_breakdown["unexplained_count"] == 0
    assert result.quality["has_unexplained_residual"] is False


def test_residual_op_crossing_declared_span_stays_unexplained():
    breakdown, quality = residual_quality(
        [(5, 12, "replacement")],
        page_bytes=100,
        spans=[RenderedSpan("ad", "scope", 5, 8)],
    )

    assert breakdown["declared_count"] == 0
    assert breakdown["unexplained_count"] == 1
    assert quality["has_unexplained_residual"] is True


def test_masked_round_trip_rejects_unordered_masks():
    masks = [
        ResidualMask("b", "scope", 5, 6, 5, 6),
        ResidualMask("a", "scope", 2, 3, 2, 3),
    ]

    with pytest.raises(ValueError, match="overlap|order"):
        residual_round_trip_equal("abcdef", "abcdef", [], masks)


def test_masked_round_trip_rejects_residuals_inside_or_crossing_masks():
    mask = ResidualMask("ad", "scope", 2, 5, 2, 8)

    with pytest.raises(ValueError, match="overlaps residual mask"):
        residual_round_trip_equal("abcdef", "abIGNOREDf", [(1, 3, "ab")], [mask])

    with pytest.raises(ValueError, match="inside residual mask"):
        residual_round_trip_equal("abcdef", "abIGNOREDf", [(3, 3, "x")], [mask])


def test_masked_round_trip_allows_residuals_at_mask_boundaries():
    before_mask = ResidualMask("ad", "scope", 2, 5, 3, 10)
    after_mask = ResidualMask("ad", "scope", 2, 5, 2, 9)

    assert residual_round_trip_equal("abcdef", "ab!IGNOREDf", [(2, 2, "!")], [before_mask])
    assert residual_round_trip_equal("abcdef", "abIGNORED!f", [(5, 5, "!")], [after_mask])
