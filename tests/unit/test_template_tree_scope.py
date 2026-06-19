from webarchiver.site_ai.template_tree import assert_extract, extract
from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.model import Hole, Template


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
    assert res.status == "ok" and res.extracted["title"] == "Hi"
    # but a missing structural tag (the <div class="ad"> boundary) IS still drift
    assert assert_extract(t, "<main><h1>Hi</h1><span>x</span></main>").status == "drift"


def test_extract_false_tier_asserts_but_does_not_store():
    t = _scope_template("deep", False)        # data-wa--extract="false"
    rec = extract(t, '<main><h1>Hi</h1><div class="ad">buy now</div></main>')
    assert rec["title"] == "Hi" and "ad_text" not in rec          # asserted structurally, value not stored


def test_none_tier_makes_the_node_optional():
    t = _scope_template("none", True)
    # the ad slot is entirely absent → no drift (assert-depth=none)
    assert assert_extract(t, "<main><h1>Hi</h1></main>").status == "ok"


def test_self_tier_asserts_boundary_only():
    t = _scope_template("self", True)
    page = '<main><h1>Hi</h1><div class="ad"><iframe>whatever</iframe></div></main>'
    res = assert_extract(t, page)
    assert res.status == "ok" and "ad_text" not in res.extracted   # boundary asserted, subtree ignored
