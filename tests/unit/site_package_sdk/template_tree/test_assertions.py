from site_package_sdk.template_tree import assert_extract, induce


def _article(title, body, tags):
    lis = "".join(f"<li>{t}</li>" for t in tags)
    return (
        f'<html><body><nav><a href="/">Home</a></nav>'
        f'<main><h1>{title}</h1><article><p>{body}</p></article><ul class="tags">{lis}</ul></main>'
        f"<footer>(c) 2026</footer></body></html>"
    )


def _samples(n=6):
    return [
        _article(f"Title {i} unique", f"Body number {i} sufficiently long and unique here.",
                 [f"t{j}" for j in range(3 + i % 3)])
        for i in range(n)
    ]


def _tree():
    return induce([{"html": h} for h in _samples()])[0]


def test_clean_page_passes_and_extracts_values():
    result = assert_extract(_tree(), _article("Brand New Title", "A fresh body paragraph plenty long here.", ["x", "y", "z"]))
    assert result.status == "ok"
    assert result.drift == []
    assert result.extracted["h1"] == "Brand New Title"


def test_missing_required_value_is_extract_incomplete():
    page = _article("", "Body content sufficiently long here now.", ["a", "b", "c"])
    result = assert_extract(_tree(), page)
    assert result.status == "extract_incomplete"           # structure holds, a required value is empty
    assert any(d.field == "h1" and d.reason == "slot_absent" for d in result.drift)


def test_optional_scalar_presence_allows_empty_and_keeps_nonempty_values():
    from site_package_sdk.template_tree import render
    from site_package_sdk.template_tree.codec import to_codec_html
    from site_package_sdk.template_tree.model import Hole, Template
    from site_package_sdk.template_tree.plan import compile_codec_html
    from site_package_sdk.template_tree.residual import apply_residual

    template = Template(parts=["<p>", Hole(field="value", presence=0.5), "</p>"])
    plan = compile_codec_html(to_codec_html(template), cache=False)
    assert plan.parts[1].presence == 0.5

    for executable in (template, plan):
        for page, expected in [("<p></p>", ""), ("<p>Live</p>", "Live")]:
            result = assert_extract(executable, page)
            assert result.status == "ok"
            assert result.extracted == {"value": expected}
            assert apply_residual(render(executable, result.extracted), result.residual) == page

    required = Template(parts=["<p>", Hole(field="value"), "</p>"])
    required_plan = compile_codec_html(to_codec_html(required), cache=False)
    for executable in (required, required_plan):
        result = assert_extract(executable, "<p></p>")
        assert result.status == "extract_incomplete"
        assert any(item.reason == "slot_absent" for item in result.drift)


def test_tampered_fixed_literal_is_drift():
    page = _article("Title here", "Body content sufficiently long here now.", ["a", "b", "c"])
    page = page.replace("(c) 2026", "(c) 2027 HACKED")      # mutate an invariant footer literal
    result = assert_extract(_tree(), page)
    assert result.status == "drift"
    assert any(d.kind == "anchor" for d in result.drift)


def test_route_mismatch_for_foreign_page():
    login = "<html><body><form><input type='password'></form></body></html>"
    assert assert_extract(_tree(), login).status == "route_mismatch"


def test_large_exact_root_literal_does_not_scan_canonical_anchor(monkeypatch):
    from site_package_sdk.template_tree.canon import Canon
    from site_package_sdk.template_tree.model import Template

    literal = "<main>" + ("stable literal " * 400) + "</main>"

    def fail_find(self, *_args, **_kwargs):
        raise AssertionError("large exact literal anchor should use the raw startswith fast path")

    monkeypatch.setattr(Canon, "find", fail_find)

    result = assert_extract(Template(parts=[literal]), literal)

    assert result.status == "ok"
    assert result.drift == []


def test_nested_scope_k_anchor_misses_propagate_route_mismatch():
    from site_package_sdk.template_tree.model import Hole, Template

    scoped = Template(parts=[
        "<section>",
        "<h2>Stable</h2>",
        "<p>A</p>",
        "<p>B</p>",
        "<p>C</p>",
        Hole(field="value"),
        "</section>",
    ])
    tree = Template(parts=[
        "<main>",
        Hole(field="content", kind="scope", body=scoped),
        "</main>",
    ])

    result = assert_extract(tree, "<main><article><div>foreign shape</div></article></main>")

    assert result.status == "route_mismatch"
    assert sum(1 for item in result.drift if item.reason == "anchor_missing") >= 4


def test_iterator_item_k_anchor_misses_propagate_route_mismatch():
    from site_package_sdk.template_tree.model import Hole, Template

    item = Template(parts=[
        '<li class="item">',
        '<span class="a">',
        '<span class="b">',
        '<span class="c">',
        '<span class="d">',
        Hole(field="value"),
        "</li>",
    ])
    tree = Template(parts=[
        "<ul>",
        Hole(field="items", kind="iter", item=item, count=(1, 1, 3)),
        "</ul>",
    ])

    result = assert_extract(tree, '<ul><li class="item"><em>foreign shape</em></li></ul>')

    assert result.status == "route_mismatch"
    assert sum(1 for item in result.drift if item.reason == "anchor_missing") >= 4


def test_too_few_iterator_items_is_drift():
    page = _article("Title", "Body content sufficiently long here now.", ["solo"])
    result = assert_extract(_tree(), page)
    assert result.status == "drift"
    assert any(d.kind == "iterator" and d.reason == "too_few_items" for d in result.drift)


def test_observed_iterator_max_does_not_cap_live_pages():
    from site_package_sdk.template_tree.model import Hole, Template

    item = Template(parts=["<li>", Hole(field="label"), "</li>"])
    tree = Template(parts=["<ul>", Hole(field="items", kind="iter", item=item, count=(1, 1, 2)), "</ul>"])
    page = "<ul><li>a</li><li>b</li><li>c</li></ul>"

    result = assert_extract(tree, page)

    assert result.status == "ok"
    assert [row["label"] for row in result.extracted["items"]] == ["a", "b", "c"]


def test_iterator_with_explicit_zero_min_accepts_zero_items():
    from site_package_sdk.template_tree.model import Hole, Template

    item = Template(parts=["<li>", Hole(field="label"), "</li>"])
    tree = Template(parts=[
        "<ul>",
        Hole(field="items", kind="iter", item=item, count=(0, 0, 2), min_count=0),
        "</ul>",
    ])

    empty = assert_extract(tree, "<ul></ul>")
    one = assert_extract(tree, "<ul><li>a</li></ul>")

    assert empty.status == "ok"
    assert empty.extracted["items"] == []
    assert one.status == "ok"
    assert one.extracted["items"] == [{"label": "a"}]


def test_explicit_iterator_max_count_is_drift():
    from site_package_sdk.template_tree.model import Hole, Template

    item = Template(parts=["<li>", Hole(field="label"), "</li>"])
    tree = Template(parts=[
        "<ul>",
        Hole(field="items", kind="iter", item=item, count=(1, 1, 2), max_count=2),
        "</ul>",
    ])

    result = assert_extract(tree, "<ul><li>a</li><li>b</li><li>c</li></ul>")

    assert result.status == "drift"
    assert any(d.kind == "iterator" and d.reason == "too_many_items" for d in result.drift)


def test_prettified_deploy_still_passes():
    tree = _tree()                                          # induced from compact HTML
    pretty = _article("Pretty Title", "A body paragraph that is plenty long indeed here.", ["a", "b", "c"])
    pretty = pretty.replace("><", ">\n  <")                 # reindent every tag boundary
    result = assert_extract(tree, pretty)
    assert result.status == "ok"                            # whitespace-only change is not drift
    assert result.extracted["h1"] == "Pretty Title"
    assert result.residual                                  # byte-exact replay still needs a residual patch
    assert result.quality["residual_bytes"] > 0
    assert result.quality["has_unexplained_residual"] is True
    assert result.residual_breakdown["unexplained_count"] == len(result.residual)


def test_equivalent_attribute_order_and_quote_styles_do_not_drift_or_break_round_trip():
    from site_package_sdk.template_tree import render
    from site_package_sdk.template_tree.codec import to_codec_html
    from site_package_sdk.template_tree.model import Hole, Template
    from site_package_sdk.template_tree.plan import compile_codec_html
    from site_package_sdk.template_tree.residual import apply_residual

    template = Template(parts=[
        '<main class="page" data-view="detail"><i>',
        Hole(field="lead"),
        '</i><a class="card" data-rank="1" href="/fixed"><span>',
        Hole(field="title"),
        "</span></a></main>",
    ])
    plan = compile_codec_html(to_codec_html(template))
    page = (
        "<main data-view=detail class='page'><i>prefix</i>"
        "<a href=/fixed data-rank='1' class=card><span>Original Title</span></a></main>"
    )

    result = assert_extract(plan, page)

    assert result.status == "ok"
    assert result.drift == []
    assert result.extracted == {"lead": "prefix", "title": "Original Title"}
    assert result.residual
    assert apply_residual(render(plan, result.extracted), result.residual) == page


def test_equivalent_iterator_lead_attributes_preserve_item_boundaries_and_round_trip():
    from site_package_sdk.template_tree import render
    from site_package_sdk.template_tree.codec import to_codec_html
    from site_package_sdk.template_tree.model import Hole, Template
    from site_package_sdk.template_tree.plan import compile_codec_html
    from site_package_sdk.template_tree.residual import apply_residual

    item = Template(parts=[
        '<li class="item" data-kind="row"><b>',
        Hole(field="label"),
        "</b></li>",
    ])
    template = Template(parts=[
        "<ul>",
        Hole(field="items", kind="iter", item=item, count=(1, 2, 4)),
        "</ul>",
    ])
    plan = compile_codec_html(to_codec_html(template))
    page = (
        "<ul><li data-kind=row class='item'><b>Alpha</b></li>"
        '<li data-kind="row" class=item><b>Beta</b></li></ul>'
    )

    result = assert_extract(plan, page)

    assert result.status == "ok"
    assert result.extracted == {"items": [{"label": "Alpha"}, {"label": "Beta"}]}
    assert apply_residual(render(plan, result.extracted), result.residual) == page


def test_real_attribute_name_or_value_changes_remain_drift():
    from site_package_sdk.template_tree.codec import to_codec_html
    from site_package_sdk.template_tree.model import Hole, Template
    from site_package_sdk.template_tree.plan import compile_codec_html

    template = Template(parts=[
        "<main><i>",
        Hole(field="lead"),
        '</i><a class="card" data-rank="1" href="/fixed"><span>',
        Hole(field="title"),
        "</span></a></main>",
    ])
    plan = compile_codec_html(to_codec_html(template))
    changed_pages = [
        "<main><i>prefix</i><a href=/other data-rank='1' class=card><span>Title</span></a></main>",
        "<main><i>prefix</i><a href=/fixed data-order='1' class=card><span>Title</span></a></main>",
    ]

    for page in changed_pages:
        result = assert_extract(plan, page)
        assert result.status == "drift"
        assert any(item.kind == "anchor" and item.reason == "anchor_missing" for item in result.drift)


def test_dynamic_attribute_tag_accepts_order_and_quote_variants_with_exact_round_trip():
    from site_package_sdk.template_tree import render
    from site_package_sdk.template_tree.codec import to_codec_html
    from site_package_sdk.template_tree.model import Hole, Template
    from site_package_sdk.template_tree.plan import compile_codec_html
    from site_package_sdk.template_tree.residual import apply_residual

    template = Template(parts=[
        '<main><a class="card" href="',
        Hole(field="url"),
        '"><span>',
        Hole(field="title"),
        "</span></a></main>",
    ])
    plan = compile_codec_html(to_codec_html(template), cache=False)
    pages = [
        "<main><a href=/p/1 class=card><span>Camera</span></a></main>",
        "<main><a href='/p/2' class='card'><span>Lens</span></a></main>",
        '<main><a class=card href="/p/3"><span>Tripod</span></a></main>',
    ]

    for executable in (template, plan):
        for page in pages:
            result = assert_extract(executable, page)
            assert result.status == "ok"
            assert result.drift == []
            assert result.extracted["url"] in page
            assert result.extracted["title"] in page
            assert apply_residual(render(executable, result.extracted), result.residual) == page


def test_optional_dynamic_attribute_capture_allows_empty_and_remains_required_at_full_presence():
    from site_package_sdk.template_tree import render
    from site_package_sdk.template_tree.codec import to_codec_html
    from site_package_sdk.template_tree.model import Hole, Template
    from site_package_sdk.template_tree.plan import compile_codec_html
    from site_package_sdk.template_tree.residual import apply_residual

    template = Template(parts=[
        '<a class="card" href="',
        Hole(field="url", presence=0.5),
        '">Link</a>',
    ])
    plan = compile_codec_html(to_codec_html(template), cache=False)
    for executable in (template, plan):
        for page, expected in [
            ("<a href='' class=card>Link</a>", ""),
            ("<a href=/p/1 class=card>Link</a>", "/p/1"),
        ]:
            result = assert_extract(executable, page)
            assert result.status == "ok"
            assert result.extracted == {"url": expected}
            assert apply_residual(render(executable, result.extracted), result.residual) == page

    required = Template(parts=['<a href="', Hole(field="url"), '">Link</a>'])
    required_plan = compile_codec_html(to_codec_html(required), cache=False)
    for executable in (required, required_plan):
        result = assert_extract(executable, '<a href="">Link</a>')
        assert result.status == "extract_incomplete"
        assert any(item.reason == "slot_absent" for item in result.drift)


def test_dynamic_attribute_tag_keeps_fixed_attributes_structural():
    from site_package_sdk.template_tree.codec import to_codec_html
    from site_package_sdk.template_tree.model import Hole, Template
    from site_package_sdk.template_tree.plan import compile_codec_html

    template = Template(parts=[
        "<main><i>",
        Hole(field="lead"),
        '</i><a class="card" data-kind="detail" href="',
        Hole(field="url"),
        '"><span>',
        Hole(field="title"),
        "</span></a></main>",
    ])
    plan = compile_codec_html(to_codec_html(template), cache=False)
    changed_pages = [
        '<main><i>x</i><a class="other" data-kind="detail" href="/p/1"><span>Camera</span></a></main>',
        '<main><i>x</i><a class="card" data-view="detail" href="/p/1"><span>Camera</span></a></main>',
        '<main><i>x</i><a class="card" data-kind="detail" href="/p/1" href="/p/2"><span>Camera</span></a></main>',
    ]

    for page in changed_pages:
        result = assert_extract(plan, page)
        assert result.status == "drift"
        assert any(item.kind == "anchor" and item.reason == "anchor_missing" for item in result.drift)


def test_iterator_dynamic_attribute_lead_preserves_item_boundaries():
    from site_package_sdk.template_tree import render
    from site_package_sdk.template_tree.codec import to_codec_html
    from site_package_sdk.template_tree.model import Hole, Template
    from site_package_sdk.template_tree.plan import compile_codec_html
    from site_package_sdk.template_tree.residual import apply_residual

    item = Template(parts=[
        '<li class="item" data-url="',
        Hole(field="url"),
        '"><b>',
        Hole(field="label"),
        "</b></li>",
    ])
    template = Template(parts=[
        "<ul>",
        Hole(field="items", kind="iter", item=item, count=(1, 2, 4)),
        "</ul>",
    ])
    plan = compile_codec_html(to_codec_html(template), cache=False)
    page = (
        "<ul><li data-url=/a class=item><b>Alpha</b></li>"
        "<li data-url='/b' class='item'><b>Beta</b></li></ul>"
    )

    result = assert_extract(plan, page)

    assert result.status == "ok"
    assert result.extracted == {
        "items": [
            {"url": "/a", "label": "Alpha"},
            {"url": "/b", "label": "Beta"},
        ],
    }
    assert apply_residual(render(plan, result.extracted), result.residual) == page


def test_adjacent_dynamic_attribute_tags_are_matched_as_one_anchor_run():
    from site_package_sdk.template_tree import render
    from site_package_sdk.template_tree.codec import to_codec_html
    from site_package_sdk.template_tree.model import Hole, Template
    from site_package_sdk.template_tree.plan import compile_codec_html
    from site_package_sdk.template_tree.residual import apply_residual

    template = Template(parts=[
        '<main><a href="',
        Hole(field="url"),
        '"><img alt="',
        Hole(field="alt"),
        '" src="/fixed"></a><h1>',
        Hole(field="title"),
        "</h1></main>",
    ])
    plan = compile_codec_html(to_codec_html(template), cache=False)
    page = "<main><a href=/p/1><img src=/fixed alt=Camera></a><h1>Product</h1></main>"

    result = assert_extract(plan, page)

    assert result.status == "ok"
    assert result.extracted == {"url": "/p/1", "alt": "Camera", "title": "Product"}
    assert apply_residual(render(plan, result.extracted), result.residual) == page


def test_assert_extract_json_includes_residual_quality_signal():
    result = assert_extract(_tree(), _samples()[0])
    payload = result.to_json()
    assert set(payload) >= {"status", "drift", "extracted", "residual", "residual_breakdown", "quality"}
    assert payload["quality"]["residual_bytes"] == result.quality["residual_bytes"]


def test_volatile_shape_is_asserted_but_not_stored():
    from site_package_sdk.template_tree.model import Hole, Template

    tree = Template(
        parts=['<form><input name="csrf" value="', Hole(field="csrf", volatile=True), '"><h1>', Hole(field="title"), "</h1></form>"],
        meta={"volatiles": {"csrf": {"type": "string", "charset": "hex", "min_len": 4, "max_len": 8}}},
    )

    ok = assert_extract(tree, '<form><input name="csrf" value="a1B2"><h1>Hello</h1></form>')
    bad = assert_extract(tree, '<form><input name="csrf" value="not-hex"><h1>Hello</h1></form>')

    assert ok.status == "ok"
    assert ok.extracted == {"title": "Hello"}
    assert bad.status == "drift"
    assert any(d.kind == "volatile" and d.reason == "volatile_shape_mismatch" for d in bad.drift)


def test_derived_hole_is_validated_and_not_stored():
    from site_package_sdk.template_tree.model import Hole, Template

    tree = Template(
        parts=["<h1>", Hole(field="title"), '</h1><a href="/p/', Hole(field="slug", derive=["slugify", {"field": "title"}]), '">Reviews</a>'],
        meta={"derives": {"slug": {"fn": ["slugify", {"field": "title"}], "match": "exact", "on_fail": "hard_fail"}}},
    )

    ok = assert_extract(tree, '<h1>Hello World</h1><a href="/p/hello-world">Reviews</a>')
    bad = assert_extract(tree, '<h1>Hello World</h1><a href="/p/not-it">Reviews</a>')

    assert ok.status == "ok"
    assert ok.extracted == {"title": "Hello World"}
    assert bad.status == "drift"
    assert any(d.kind == "derive" and d.reason == "derive_mismatch" for d in bad.drift)


def test_derived_fallback_store_keeps_observed_value():
    from site_package_sdk.template_tree.model import Hole, Template

    tree = Template(
        parts=["<h1>", Hole(field="title"), '</h1><a href="/p/', Hole(field="slug", derive=["slugify", {"field": "title"}]), '">Reviews</a>'],
        meta={"derives": {"slug": {"fn": ["slugify", {"field": "title"}], "match": "exact", "on_fail": "fallback_store"}}},
    )

    result = assert_extract(tree, '<h1>Hello World</h1><a href="/p/legacy-id">Reviews</a>')

    assert result.status == "ok"
    assert result.extracted == {"title": "Hello World", "slug": "legacy-id"}


def test_two_sample_template_still_asserts():
    tree = induce([{"html": h} for h in _samples(2)])[0]    # no 0.6 confidence gate any more
    assert assert_extract(tree, _samples(2)[0]).status in ("ok", "extract_incomplete")


def test_swapped_constant_script_is_drift():
    def page(i, script='<script>analytics("init",42)</script>'):
        return (f"<html><body><main><h1>Item {i}</h1></main>{script}"
                f"<footer>(c) 2026</footer></body></html>")
    tree = induce([{"html": page(i)} for i in range(6)])[0]  # constant script ⇒ FIXED literal anchor
    res = assert_extract(tree, page(3, script="<script>EVIL_PAYLOAD()</script>"))
    assert res.status == "drift"
    assert any(d.kind == "anchor" for d in res.drift)


def test_nested_iterator_item_slot_absent_is_drift():
    from site_package_sdk.template_tree.model import Hole, Template

    item = Template(parts=['<li class="x">', Hole(field="t"), "</li>"])
    tree = Template(parts=["<ul>", Hole(field="items", kind="iter", item=item, count=(1, 1, 3)), "</ul>"],
                    confidence=1.0)
    res = assert_extract(tree, '<ul><li class="x"></li></ul>')   # the one item's text slot is empty
    assert res.status == "extract_incomplete"
    assert any(d.reason == "slot_absent" and d.field.startswith("items[") for d in res.drift)


def test_iterator_item_ending_in_hole_splits_per_item():
    from site_package_sdk.template_tree import extract
    from site_package_sdk.template_tree.model import Hole, Template
    item = Template(parts=["<li>", Hole(field="v")])     # item ends in a hole (no trailing literal anchor)
    tree = Template(parts=["<ul>", Hole(field="items", kind="iter", item=item, count=(1, 1, 9)), "</ul>"],
                    confidence=1.0)
    rec = extract(tree, "<ul><li>A<li>B<li>C</ul>")
    assert [it["v"] for it in rec["items"]] == ["A", "B", "C"]   # each item bounded by the next lead, not the block


def test_nested_iterators_with_same_lead_do_not_split_outer_items():
    from site_package_sdk.template_tree.model import Hole, Template

    child_item = Template(parts=["<li>", Hole(field="child"), "</li>"])
    outer_item = Template(parts=[
        "<li>",
        Hole(field="name"),
        "<ul>",
        Hole(field="children", kind="iter", item=child_item, count=(0, 0, 9)),
        "</ul></li>",
    ])
    tree = Template(parts=[
        "<ul>",
        Hole(field="items", kind="iter", item=outer_item, count=(1, 1, 9)),
        "</ul>",
    ])

    res = assert_extract(
        tree,
        "<ul>"
        "<li>A<ul><li>a1</li><li>a2</li></ul></li>"
        "<li>B<ul><li>b1</li></ul></li>"
        "</ul>",
    )

    assert res.status == "ok"
    assert [item["name"] for item in res.extracted["items"]] == ["A", "B"]
    assert [[child["child"] for child in item["children"]] for item in res.extracted["items"]] == [["a1", "a2"], ["b1"]]


def test_present_optional_fixed_block_is_not_silently_dropped():
    from site_package_sdk.template_tree import render
    from site_package_sdk.template_tree.codec import to_codec_html
    from site_package_sdk.template_tree.model import Hole, Template
    from site_package_sdk.template_tree.plan import compile_codec_html
    from site_package_sdk.template_tree.residual import apply_residual

    tree = Template(parts=[
        "<main><h1>",
        Hole(field="title"),
        "</h1>",
        Hole(field="promo", kind="opt", body=Template(parts=['<aside class="promo">Sale</aside>'])),
        "</main>",
    ])

    present = assert_extract(tree, '<main><h1>Boot</h1><aside class="promo">Sale</aside></main>')
    absent = assert_extract(tree, "<main><h1>Boot</h1></main>")

    assert present.status == "ok"
    assert present.extracted == {"title": "Boot", "promo": {}}
    assert apply_residual(render(tree, present.extracted), present.residual) == '<main><h1>Boot</h1><aside class="promo">Sale</aside></main>'
    assert absent.status == "ok"
    assert absent.extracted == {"title": "Boot", "promo": None}
    assert render(tree, absent.extracted) == "<main><h1>Boot</h1></main>"

    plan = compile_codec_html(to_codec_html(tree))
    assert render(plan, present.extracted) == '<main><h1>Boot</h1><aside class="promo">Sale</aside></main>'
    assert render(plan, absent.extracted) == "<main><h1>Boot</h1></main>"


def _structured_successor_cases():
    from site_package_sdk.template_tree.model import Hole, Template

    item = Template(parts=[
        '<article class="row" data-id="',
        Hole(field="id"),
        '"><b>',
        Hole(field="label"),
        "</b></article>",
    ])
    forms = [
        ("a", Template(parts=['<section class="a">', Hole(field="value"), "</section>"])),
        ("b", Template(parts=['<section class="b">', Hole(field="value"), "</section>"])),
    ]
    return [
        (
            Hole(field="items", kind="iter", item=item, count=(1, 2, 4)),
            "<article data-id=/a class=row><b>Alpha</b></article>"
            "<article data-id='/b' class='row'><b>Beta</b></article>",
            {"items": [{"id": "/a", "label": "Alpha"}, {"id": "/b", "label": "Beta"}]},
        ),
        (
            Hole(field="next", kind="opt", body=Template(parts=['<aside class="next">After</aside>'])),
            '<aside class="next">After</aside>',
            {"next": {}},
        ),
        (
            Hole(field="block", kind="oneof", arms=forms),
            '<section class="b">B</section>',
            {"block": {"form": "b", "value": "B"}},
        ),
    ]


def test_scalar_hole_stops_at_following_structured_hole_leads():
    from site_package_sdk.template_tree import render
    from site_package_sdk.template_tree.model import Hole, Template
    from site_package_sdk.template_tree.residual import apply_residual

    for successor, fragment, expected in _structured_successor_cases():
        template = Template(parts=["<main>", Hole(field="intro"), successor, "</main>"])
        page = f"<main>Intro{fragment}</main>"

        result = assert_extract(template, page)

        assert result.status == "ok"
        assert result.extracted == {"intro": "Intro", **expected}
        assert apply_residual(render(template, result.extracted), result.residual) == page


def test_optional_hole_stops_at_following_structured_hole_leads():
    from site_package_sdk.template_tree import render
    from site_package_sdk.template_tree.model import Hole, Template
    from site_package_sdk.template_tree.residual import apply_residual

    for successor, fragment, expected in _structured_successor_cases():
        predecessor = Hole(
            field="before",
            kind="opt",
            body=Template(parts=['<aside class="before">Before</aside>']),
        )
        template = Template(parts=["<main>", predecessor, successor, "</main>"])
        for before, before_record in [('<aside class="before">Before</aside>', {}), ("", None)]:
            page = f"<main>{before}{fragment}</main>"

            result = assert_extract(template, page)

            assert result.status == "ok"
            assert result.extracted == {"before": before_record, **expected}
            assert apply_residual(render(template, result.extracted), result.residual) == page


def test_next_anchor_resync_is_bounded_by_k_miss_budget():
    from site_package_sdk.template_tree.canon import canonicalize
    from site_package_sdk.template_tree.extract import _next_anchor

    canon = canonicalize("E")
    parts = ["A", "B", "C", "D", "E"]

    from site_package_sdk.template_tree.model import Template
    from site_package_sdk.template_tree.plan import compile_template

    assert _next_anchor(parts, 0, canon, 0, len(canon), compile_template(Template(parts=parts))) == len(canon)


def test_oneof_boundary_probes_all_arms_as_one_miss_budget_group():
    from site_package_sdk.template_tree.canon import canonicalize
    from site_package_sdk.template_tree.extract import _next_anchor
    from site_package_sdk.template_tree.model import Hole, Template

    arms = [(f"form-{index}", Template(parts=[f'<section data-form="{index}">'])) for index in range(6)]
    boundary = Hole(field="block", kind="oneof", arms=arms)
    canon = canonicalize('<section data-form="5">')

    from site_package_sdk.template_tree.plan import compile_template

    assert _next_anchor([boundary], 0, canon, 0, len(canon), compile_template(Template(parts=[boundary]))) == 0
