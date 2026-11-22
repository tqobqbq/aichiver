import pytest

from site_package_sdk.template_tree import assert_extract, extract, render
from site_package_sdk.template_tree.codec import from_codec_html, to_codec_html
from site_package_sdk.template_tree.model import Hole, Template
from site_package_sdk.template_tree.residual import apply_residual, residual_round_trip_equal


def _scope_template(assert_depth="deep", extract_flag=True):
    inner = Template(parts=['<div class="ad">', Hole(field="ad_text"), "</div>"])
    return Template(
        parts=["<main><h1>", Hole(field="title"), "</h1>",
               Hole(field="scope", kind="scope", body=inner, assert_depth=assert_depth, extract=extract_flag),
               "</main>"],
        confidence=1.0,
    )


def test_scope_round_trips_through_data_wa_attributes():
    for depth, ex in [("structure", True), ("none", True), ("self", True), ("deep", False)]:
        t = _scope_template(depth, ex)
        codec = to_codec_html(t)
        if depth != "deep":
            assert f'data-wa--assert-depth="{depth}"' in codec     # authoring surface = node attribute
        if not ex:
            assert 'data-wa--extract="false"' in codec
        rt = from_codec_html(codec)
        sc = next(h for h in rt.walk_holes() if h.kind == "scope")
        assert sc.assert_depth == depth and sc.extract is ex       # lossless round-trip


def test_structure_tier_asserts_tags_ignores_values():
    t = _scope_template("structure", True)
    # the ad's inner text is empty on this page; under structure that is NOT a drift
    res = assert_extract(t, '<main><h1>Hi</h1><div class="ad"></div></main>')
    assert res.status == "ok"
    assert res.extracted == {"title": "Hi"}                  # structure tier never stores subtree values
    # but a missing structural tag (the <div class="ad"> boundary) IS still drift
    assert assert_extract(t, "<main><h1>Hi</h1><span>x</span></main>").status == "drift"


def test_structure_tier_asserts_structural_class_key():
    t = _scope_template("structure", True)

    same_structure = assert_extract(t, '<main><h1>Hi</h1><div class="ad">changed text</div></main>')
    changed_key = assert_extract(t, '<main><h1>Hi</h1><div class="promo">changed text</div></main>')

    assert same_structure.status == "ok"
    assert changed_key.status == "drift"
    assert any(d.reason == "structure_skeleton_mismatch" for d in changed_key.drift)


def test_structure_tier_is_masked_not_residual():
    t = _scope_template("structure", True)
    page = '<main><h1>Hi</h1><div class="ad">rotating copy</div></main>'
    res = assert_extract(t, page)
    rendered = render(t, res.extracted)

    assert res.status == "ok"
    assert res.masks
    assert res.residual_breakdown["declared_bytes"] == 0
    assert res.residual_breakdown["unexplained_bytes"] == 0
    assert res.quality["has_unexplained_residual"] is False
    assert apply_residual(rendered, res.residual) != page
    assert residual_round_trip_equal(rendered, page, res.residual, res.masks)


@pytest.mark.parametrize(("depth", "stores"), [("deep", False), ("structure", True), ("self", True), ("none", True)])
@pytest.mark.parametrize("authored", [False, True])
def test_non_storing_scopes_use_root_defaults_and_derives_with_an_empty_frame(depth, stores, authored):
    from site_package_sdk.template_tree.plan import compile_codec_html, compile_template

    body = Template(parts=[
        "<aside><b>", Hole(field="fixed", default=True),
        "</b><i>", Hole(field="calculated", derive=["concat", {"lit": "derived-"}, {"lit": "value"}]),
        "</i><u>", Hole(field="title"), "</u></aside>",
    ])
    template = Template(
        parts=[
            "<main>",
            Hole(field="policy", kind="scope", body=body, assert_depth=depth, extract=stores),
            "<h1>", Hole(field="title"), "</h1><footer>", Hole(field="tail"), "</footer></main>",
        ],
        meta={"defaults": {"fixed": "root-default"}},
    )
    plan = compile_codec_html(to_codec_html(template), cache=False) if authored else compile_template(template)
    page = (
        "<main><aside><b>root-default</b><i>derived-value</i>"
        "<u>Private</u></aside><h1>Parent</h1><footer>After</footer></main>"
    )

    result = assert_extract(plan, page)
    rendered = render(plan, result.extracted)

    assert result.status == "ok"
    assert result.extracted == {"title": "Parent", "tail": "After"}
    expected = page.replace("<u>Private</u>", "<u></u>")
    if depth != "deep":
        expected = expected.replace("<i>derived-value</i>", "<i></i>")
    assert rendered == expected
    assert result.residual_breakdown["unexplained_bytes"] == 0
    assert residual_round_trip_equal(rendered, page, result.residual, result.masks)
    if depth == "deep":
        assert not result.masks
        assert apply_residual(rendered, result.residual) == page
    else:
        assert result.masks
        assert result.residual_breakdown["declared_bytes"] == 0


def test_extract_false_tier_asserts_but_does_not_store():
    t = _scope_template("deep", False)        # data-wa--extract="false"
    rec = extract(t, '<main><h1>Hi</h1><div class="ad">buy now</div></main>')
    assert rec["title"] == "Hi" and "ad_text" not in rec          # asserted structurally, value not stored


def test_extract_false_does_not_store_nested_iterators():
    item = Template(parts=["<li>", Hole(field="label"), "</li>"])
    inner = Template(parts=['<aside><ul>', Hole(field="ads", kind="iter", item=item, count=(1, 1, 3)), "</ul></aside>"])
    t = Template(parts=["<main><h1>", Hole(field="title"), "</h1>",
                        Hole(field="scope", kind="scope", body=inner, extract=False),
                        "</main>"])
    rec = extract(t, "<main><h1>Hi</h1><aside><ul><li>A</li><li>B</li></ul></aside></main>")
    assert rec == {"title": "Hi"}


def test_none_tier_makes_the_node_optional():
    t = _scope_template("none", True)
    # the ad slot is entirely absent → no drift (assert-depth=none)
    assert assert_extract(t, "<main><h1>Hi</h1></main>").status == "ok"
    present = assert_extract(t, '<main><h1>Hi</h1><section>anything</section></main>')
    assert present.status == "ok"
    assert present.extracted == {"title": "Hi"}                 # even present content is ignored


def test_self_tier_asserts_boundary_only():
    t = _scope_template("self", True)
    page = '<main><h1>Hi</h1><div class="ad"><iframe>whatever</iframe></div></main>'
    res = assert_extract(t, page)
    assert res.status == "ok" and "ad_text" not in res.extracted   # boundary asserted, subtree ignored


def test_authored_data_wa_self_with_opaque_ignores_nested_subtree():
    codec = (
        '<script type="application/aichiver+codec">\n'
        '{"codec_version":1,"page_type":"article","sample_count":1}\n'
        "</script>\n"
        '<main><h1>{{title}}</h1><div class="ad" data-wa--assert-depth="self">{{@opaque:ad}}</div>'
        "<footer>{{footer}}</footer></main>"
    )
    tree = from_codec_html(codec)
    scope = next(h for h in tree.walk_holes() if h.kind == "scope")
    page = (
        '<main><h1>Hi</h1><div class="ad"><iframe><footer>ad footer</footer></iframe></div>'
        "<footer>real footer</footer></main>"
    )

    res = assert_extract(tree, page)
    bad = assert_extract(tree, page.replace('<div class="ad">', '<section class="ad">', 1).replace("</div>", "</section>", 1))

    assert scope.assert_depth == "self"
    assert res.status == "ok"
    assert res.extracted == {"title": "Hi", "footer": "real footer"}
    assert bad.status == "drift"


def test_scope_boundary_uses_matching_close_not_next_anchor_inside_subtree():
    scoped = Template(parts=['<div class="ad">', Hole(field="ad_text"), "</div>"])
    t = Template(
        parts=[
            "<main><h1>", Hole(field="title"), "</h1>",
            Hole(field="scope", kind="scope", body=scoped, assert_depth="self"),
            "<footer>", Hole(field="footer"), "</footer></main>",
        ],
        confidence=1.0,
    )
    page = (
        '<main><h1>Hi</h1><div class="ad"><footer>ad footer</footer></div>'
        "<footer>real footer</footer></main>"
    )

    res = assert_extract(t, page)

    assert res.status == "ok"
    assert res.extracted == {"title": "Hi", "footer": "real footer"}
