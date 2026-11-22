import pytest

from site_package_sdk.template_tree import assert_extract, induce
from site_package_sdk.template_tree.codec import to_codec_html
from site_package_sdk.template_tree.tool import scan_codec_relations


def _article(title, author, date, body, tags):
    lis = "".join(f"<li>{t}</li>" for t in tags)
    return (
        f'<html><body><nav><a href="/">Home</a><a href="/about">About</a></nav>'
        f'<main><h1>{title}</h1><div class="meta"><span class="author">{author}</span><time>{date}</time></div>'
        f'<article><p>{body}</p></article><ul class="tags">{lis}</ul></main>'
        f"<footer>(c) 2026 Example Inc</footer></body></html>"
    )


def _samples(n=6):
    return [
        {
            "url": f"https://x.com/post/{i + 1}",
            "html": _article(
                f"Title {i} unique", f"Author{i}", f"2026-{i + 1:02d}-01",
                f"Body number {i} is sufficiently long and unique content here.",
                [f"t{j}" for j in range(3 + i % 3)],
            ),
        }
        for i in range(n)
    ]


def test_varying_fields_become_holes_chrome_stays_fixed_literal():
    t = induce(_samples())[0]
    fields = {h.field: h for h in t.holes()}
    assert {"h1", "author", "time", "p", "tags_items"} <= set(fields)
    # invariant chrome is FIXED → reproduced verbatim in the template literal
    codec = to_codec_html(t)
    body = codec.split("</script>\n", 1)[1]
    assert '<nav><a href="/">Home</a><a href="/about">About</a></nav>' in body
    assert "<footer>(c) 2026 Example Inc</footer>" in body
    assert "{{" not in body.split("<main>")[0]  # nothing before main is a hole


def test_attribute_value_variation_is_a_hole():
    def page(i):
        return f'<html><body><main><a class="buy" href="/p/{i}">Buy {i}</a></main></body></html>'
    t = induce([{"html": page(i)} for i in range(5)])[0]
    codec = to_codec_html(t)
    assert 'href="{{buy_href}}"' in codec  # href varies → attr hole; class constant
    assert 'class="buy"' in codec


def test_dynamic_attribute_tail_is_separate_from_following_markup_anchor():
    pages = [
        f'<base href="https://example.test/item/{i}"/>\n<!doctype html>'
        f'<html><body><main><h1>Item {i}</h1></main></body></html>'
        for i in range(4)
    ]

    templates = induce(pages)

    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    assert all(assert_extract(templates[0], html).status == "ok" for html in pages)


def test_dynamic_tag_reconstruction_preserves_source_name_casing():
    pages = [
        f'<html><head><META name="description" content="item {i}"></head>'
        f'<body><main><h1>Item {i}</h1></main></body></html>'
        for i in range(4)
    ]

    templates = induce(pages)

    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    assert "<META" in to_codec_html(templates[0])
    assert all(assert_extract(templates[0], html).status == "ok" for html in pages)


def test_dynamic_attribute_reconstruction_preserves_source_name_casing():
    pages = [
        f'<html><body><main><a onMouseOver="show({i})" onMouseOut="hide({i})">Item</a>'
        '</main></body></html>'
        for i in range(4)
    ]

    templates = induce(pages)

    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    codec = to_codec_html(templates[0])
    assert "onMouseOver" in codec and "onMouseOut" in codec
    assert all(assert_extract(templates[0], html).status == "ok" for html in pages)


def test_exact_equal_relation_is_scanned_and_induction_collapses_the_later_leaf():
    import copy

    def page(i):
        return (
            f'<html><body><main><span class="price">${10 + i}.00</span>'
            f'<span class="mirror">${10 + i}.00</span></main></body></html>'
        )

    samples = [{"html": page(i)} for i in range(6)]
    t = induce(samples)[0]
    assert {"price", "mirror"} <= set(t.fields)
    assert t.fields["price"].stored
    assert t.fields["mirror"].derive == ["identity", {"field": "price"}]
    assert "record_asserts" not in t.meta and "derives" not in t.meta

    uncollapsed = copy.deepcopy(t)
    uncollapsed.fields["mirror"].derive = None
    scan = scan_codec_relations(to_codec_html(uncollapsed), samples)
    assert {"assert": "equal", "fields": ["mirror", "price"], "verified_on": 6} in scan["equal_pairs"]

    bad = assert_extract(t, page(3).replace('<span class="mirror">$13.00</span>', '<span class="mirror">$99.00</span>'))
    assert bad.status == "drift"
    assert any(d.kind == "derive" and d.reason == "derive_mismatch" for d in bad.drift)


def test_slug_derive_is_scanned_not_proposed_and_llm_authors_the_annotation():
    def page(i):
        return (
            f"<html><body><main><h1>Product {i} Deluxe</h1>"
            f'<span class="slug">product-{i}-deluxe</span></main></body></html>'
        )

    samples = [{"html": page(i)} for i in range(6)]
    t = induce(samples)[0]
    slug = t.fields["slug"]
    assert slug.derive is None and "derives" not in t.meta              # U11: no auto-derive
    scan = scan_codec_relations(to_codec_html(t), samples)
    assert {"field": "slug", "fn": ["slugify", {"field": "h1"}], "fields": ["h1"], "verified_on": 6} in scan["derive_candidates"]

    slug.derive = ["slugify", {"field": "h1"}]                          # the LLM's call
    t.meta["derives"] = {"slug": {"fn": slug.derive, "match": "exact", "on_fail": "hard_fail"}}
    ok = assert_extract(t, page(7))
    assert ok.status == "ok"
    assert ok.extracted == {"h1": "Product 7 Deluxe"}                   # derived value asserted, not stored

    bad = assert_extract(t, page(7).replace("product-7-deluxe", "wrong-slug"))
    assert bad.status == "drift"
    assert any(d.kind == "derive" for d in bad.drift)


def test_optional_block_present_in_some_pages():
    def page(i, promo):
        p = '<aside class="promo"><p>Sale!</p></aside>' if promo else ""
        return f'<html><body><main><div class="product"><h1>Item {i}</h1>{p}</div></main></body></html>'
    t = induce([{"html": page(i, i % 2 == 0)} for i in range(6)])[0]
    codec = to_codec_html(t)
    assert "{{#if" in codec and "promo" in codec


def test_optional_whitespace_is_not_emitted_as_an_unanchored_block():
    from site_package_sdk.template_tree.plan import compile_codec_html

    pages = [
        "<html><body><main><h1>A</h1>\n\t<footer>F</footer></main></body></html>",
        "<html><body><main><h1>B</h1><footer>F</footer></main></body></html>",
    ]
    t = induce(pages)[0]

    compile_codec_html(to_codec_html(t))
    assert all(assert_extract(t, html).status == "ok" for html in pages)


def test_all_whitespace_text_variation_does_not_create_a_record_hole():
    pages = [
        "<html><body><main><div> \n </div></main></body></html>",
        "<html><body><main><div>\t</div></main></body></html>",
    ]

    templates = induce(pages)

    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    assert not list(templates[0].holes())


def test_mixed_empty_and_nonempty_text_is_not_silently_pruned():
    pages = [
        "<html><body><main><div> </div></main></body></html>",
        "<html><body><main><div>meaningful</div></main></body></html>",
    ]

    templates = induce(pages)
    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    template = templates[0]
    field = next(hole for hole in template.walk_holes() if hole.samples == ("", "meaningful"))

    assert field.presence == 0.5
    assert all(assert_extract(template, html).status == "ok" for html in pages)


def test_script_is_kept_not_dropped_and_embedded_is_rich():
    def page(i):
        return (f'<html><body><main><h1>P{i}</h1></main>'
                f'<script type="application/ld+json">{{"sku":"S{i}"}}</script></body></html>')
    t = induce([{"html": page(i)} for i in range(4)])[0]
    codec = to_codec_html(t)
    assert "<script" in codec                # not dropped (no _DROP_TAGS)
    assert "{{{" in codec                    # embedded JSON rendered raw (rich_html)


def test_low_confidence_for_single_sample():
    t = induce(_samples(1))[0]
    assert t.confidence < 0.6                     # one sample is never shippable
    assert not any(h.kind == "var" for h in t.holes())  # no cross-page text variation yet


def test_high_confidence_for_clean_repeated_template():
    assert induce(_samples(8))[0].confidence >= 0.9


def test_public_induce_unifies_two_page_types_as_oneof_forms():
    def listing(i):
        rows = "".join(f'<div class="row"><a href="/p/{r}">item {r}</a></div>' for r in range(i, i + 5))
        return f'<html><body><nav><a href="/">H</a></nav><section class="results">{rows}</section></body></html>'

    samples = _samples(4) + [{"url": f"https://x.com/list/{i}", "html": listing(i)} for i in range(4)]
    trees = induce(samples)
    assert len(trees) == 1
    template = trees[0]
    assert template.sample_count == 8
    oneofs = [hole for hole in template.walk_holes() if hole.kind == "oneof"]
    assert len(oneofs) == 1
    assert {arm.sample_count for _name, arm in oneofs[0].arms or ()} == {4}
    assert all(assert_extract(template, sample["html"]).status == "ok" for sample in samples)


def test_attribute_present_on_some_pages_is_not_dropped():
    from site_package_sdk.template_tree import extract

    def page(i):
        extra = f' data-id="{i}"' if i else ""        # absent on page 0, present on 1..5
        return f'<html><body><main><div class="card"{extra}><h1>Item {i}</h1></div></main></body></html>'
    templates = induce([{"html": page(i)} for i in range(6)])
    assert len(templates) == 1 and templates[0].sample_count == 6
    t = templates[0]
    rec = extract(t, page(3))
    assert rec["h1"] == "Item 3"                       # neighbour still extracts (no frozen-page-0 anchor)
    assert "{{" in to_codec_html(t).split("</script>\n", 1)[1]   # differing attr region became a hole, not dropped


def test_optional_attribute_is_not_a_required_empty_slot():
    def page(i):
        extra = f' data-id="{i}"' if i else ""
        return f'<html><body><main><div{extra}><h1>Item {i}</h1></div></main></body></html>'

    pages = [page(i) for i in range(6)]
    templates = induce(pages)
    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    t = templates[0]

    assert "{{#if" in to_codec_html(t)
    assert all(assert_extract(t, html).status == "ok" for html in pages)


def test_provisional_field_names_are_codec_safe():
    from site_package_sdk.template_tree.plan import compile_codec_html

    pages = [
        f'<html><body><main><fb:like href="/post/{i}">Like {i}</fb:like></main></body></html>'
        for i in range(4)
    ]
    t = induce(pages)[0]

    assert all(":" not in hole.field for hole in t.walk_holes())
    compile_codec_html(to_codec_html(t))


def test_attribute_order_does_not_split_the_candidate():
    def page(i):
        attrs = f'class="buy" href="/p/{i}"' if i % 2 else f'href="/p/{i}" class="buy"'
        return f'<html><body><main><a {attrs}>Buy {i}</a></main></body></html>'

    pages = [page(i) for i in range(6)]
    templates = induce(pages)

    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    assert all(assert_extract(templates[0], html).status == "ok" for html in pages)


def test_table_text_alignment_respects_cell_ordinal():
    def page(i):
        return (
            '<html><body><main><table><tr>'
            f'<td>Name {i}</td><td>{10 + i}</td><td>{20 + i}</td>'
            '</tr></table></main></body></html>'
        )

    pages = [page(i) for i in range(4)]
    templates = induce(pages)

    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    assert all(assert_extract(templates[0], html).status == "ok" for html in pages)


def test_mixed_empty_attribute_value_is_retained_as_optional_field():
    pages = [
        '<html><body><main><a title="">Item</a></main></body></html>',
        '<html><body><main><a title="Meaningful">Item</a></main></body></html>',
    ]
    templates = induce(pages)
    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    template = templates[0]
    field = next(hole for hole in template.walk_holes() if hole.samples == ("", "Meaningful"))

    assert field.presence == 0.5
    assert all(assert_extract(template, html).status == "ok" for html in pages)


def test_induction_order_is_stable_when_pages_share_prefix_length_and_signature():
    prefix = '<html><body><main><p>' + ("x" * 300) + "</p><h1>"
    pages = [prefix + value + "</h1></main></body></html>" for value in ("cc", "aa", "bb")]

    forward = [to_codec_html(template) for template in induce(pages)]
    reverse = [to_codec_html(template) for template in induce(reversed(pages))]

    assert forward == reverse


def test_varying_comment_becomes_hole_not_frozen_literal():
    from site_package_sdk.template_tree import extract

    def page(i):
        return f"<html><body><!-- build {i}000 --><main><h1>Item {i}</h1></main></body></html>"
    t = induce([{"html": page(i)} for i in range(6)])[0]
    assert "build 0000" not in to_codec_html(t)        # not frozen to page-0 bytes
    assert extract(t, page(3))["h1"] == "Item 3"       # varying comment no longer poisons the next anchor


def test_varying_doctype_becomes_hole_not_frozen_literal():
    from site_package_sdk.template_tree import extract

    def page(i):
        return f"<!doctype html build-{i}><html><body><main><h1>Item {i}</h1></main></body></html>"

    t = induce([{"html": page(i)} for i in range(6)])[0]

    assert "build-0" not in to_codec_html(t)
    assert extract(t, page(4))["h1"] == "Item 4"


def test_variable_short_list_is_iterator_even_below_three():
    from site_package_sdk.template_tree import extract

    def page(i):
        items = "".join(f'<li class="t">x{r}</li>' for r in range(1 + i % 2))   # 1 or 2 items per page
        return f'<html><body><main><ul class="tags">{items}</ul></main></body></html>'
    t = induce([{"html": page(i)} for i in range(6)])[0]
    it = next((h for h in t.walk_holes() if h.kind == "iter"), None)
    assert it is not None                              # 1↔2 varying count ⇒ iterator, not a None-extracting opt
    assert len(extract(t, page(1))[it.field]) == 2


def test_constant_sibling_pair_stays_fixed_not_an_iterator():
    # two nav links, always exactly two → fixed structure, NOT an iterator (count never varies)
    t = induce(_samples())[0]
    assert '<nav><a href="/">Home</a><a href="/about">About</a></nav>' in to_codec_html(t)


def test_valueless_attr_survives_induction_verbatim():
    def page(i):
        return f"<html><body><main><button disabled>Buy {i}</button></main></body></html>"
    t = induce([{"html": page(i)} for i in range(4)])[0]
    assert "<button disabled>" in to_codec_html(t)     # constant valueless attr kept, no crash, no quotes added


def test_mixed_quote_varying_attr_does_not_swallow_the_page():
    from site_package_sdk.template_tree import extract

    def page(i):
        q = '"' if i % 2 == 0 else "'"
        return f"<html><body><main><a class=\"buy\" href={q}/p/{i}{q}>Buy</a></main></body></html>"
    t = induce([{"html": page(i)} for i in range(6)])[0]
    # href quote alternates across pages → coarse attrs hole; extraction must still bound the value
    for i in (0, 1):
        attrs_val = next(v for k, v in extract(t, page(i)).items() if k.endswith("_attrs"))
        assert f"/p/{i}" in attrs_val and "<" not in attrs_val   # captured the attr region, not the whole page


def test_void_tag_varying_attr_keeps_source_closing():
    from site_package_sdk.template_tree import extract

    def page(i):
        return f'<html><body><main><img src="/img/{i}.png"><h1>Item {i}</h1></main></body></html>'
    t = induce([{"html": page(i)} for i in range(5)])[0]
    assert 'src="{{img_src}}">' in to_codec_html(t)    # void <img> keeps '>' (not turned into '/>')
    assert extract(t, page(2))["img_src"] == "/img/2.png"


def test_iterator_void_closing_variants_use_a_common_anchor():
    def page(i):
        endings = (" />", ">", " >")
        images = "".join(
            f'<img class="thumb" src="/img/{i}-{j}.png"{endings[j]}'
            for j in range(3)
        )
        return f'<html><body><main><div class="gallery">{images}</div></main></body></html>'

    pages = [page(i) for i in range(4)]
    templates = induce(pages)

    assert len(templates) == 1 and templates[0].sample_count == len(pages)
    assert all(assert_extract(templates[0], html).status == "ok" for html in pages)


def test_alternate_link_targets_generalize_beyond_induction_entities():
    def page(entity_id):
        target = f"https://example.test/items/{entity_id}"
        encoded = f"https%3A%2F%2Fexample.test%2Fitems%2F{entity_id}"
        return (
            '<!DOCTYPE html><html><head>'
            f'<link rel="alternate" hrefLang="ja" href="{target}"/>'
            '<link rel="alternate" type="application/json+oembed" '
            f'href="https://embed.test/oembed?url={encoded}"/>'
            f'</head><body><h1>Item {entity_id}</h1></body></html>'
        )

    template = induce(
        [
            {"html": page(101), "url": "https://example.test/items/101"},
            {"html": page(202), "url": "https://example.test/items/202"},
        ]
    )[0]
    codec = to_codec_html(template)

    assert "items/101" not in codec
    assert "items/202" not in codec
    assert assert_extract(template, page(303)).status == "ok"


def test_robots_policy_is_optional_in_dom_and_ignored_in_embedded_state():
    def page(entity_id, *, robots):
        robots_meta = (
            '<meta name="robots" content="max-image-preview:large"/>'
            if robots
            else ""
        )
        embedded_robots = ',"meta":{"robots":"max-image-preview:large"}' if robots else ""
        return (
            f'<html><head>{robots_meta}'
            '<script id="__NEXT_DATA__" type="application/json">'
            f'{{"props":{{"title":"Item {entity_id}"{embedded_robots}}}}}'
            '</script></head>'
            f'<body><h1>Item {entity_id}</h1></body></html>'
        )

    template = induce([page(1, robots=True), page(2, robots=True)])[0]
    codec = to_codec_html(template)

    assert "{{#if robots_meta_opt}}" in codec
    assert assert_extract(template, page(3, robots=False)).status == "ok"


@pytest.mark.parametrize("ending", [">", "/>"])
@pytest.mark.parametrize("content_first", [False, True])
def test_varying_robots_directives_are_relaxed_as_whole_tags(ending, content_first):
    from site_package_sdk.template_tree.codec import from_codec_html
    from site_package_sdk.template_tree.plan import compile_codec_html
    from site_package_sdk.template_tree.render import render
    from site_package_sdk.template_tree.residual import apply_residual

    def page(index, policy):
        attrs = f'content="{policy}" name="robots"' if content_first else f'name="robots" content="{policy}"'
        directive = f"<meta {attrs}{ending}" if policy else ""
        return f"<html><head>{directive}<title>Page {index}</title></head><body><h1>Page {index}</h1></body></html>"

    training = [page(1, "index"), page(2, "noindex")]
    template = induce(training)[0]
    codec = to_codec_html(template)
    plan = compile_codec_html(codec, cache=False)

    assert "{{#if robots_meta_opt}}" in codec
    assert to_codec_html(from_codec_html(codec)) == codec
    for html in [*training, page(3, ""), page(4, "nofollow")]:
        for executable in (template, plan):
            result = assert_extract(executable, html)
            assert result.status == "ok"
            assert apply_residual(render(executable, result.extracted), result.residual) == html


def test_partially_present_robots_directives_keep_the_certified_optional_body():
    from site_package_sdk.template_tree.plan import compile_codec_html
    from site_package_sdk.template_tree.render import render
    from site_package_sdk.template_tree.residual import apply_residual

    def page(index, robots):
        directive = '<meta name="robots" content="index">' if robots else ""
        return f"<html><head>{directive}<title>Page {index}</title></head><body><h1>Page {index}</h1></body></html>"

    training = [page(1, True), page(2, False)]
    template = induce(training)[0]
    plan = compile_codec_html(to_codec_html(template), cache=False)
    for html in [*training, page(3, False)]:
        result = assert_extract(plan, html)
        assert result.status == "ok"
        assert apply_residual(render(plan, result.extracted), result.residual) == html


def test_fingerprinted_deployment_assets_and_build_ids_do_not_freeze_codec():
    def page(entity_id, fingerprint):
        return (
            '<html><head>'
            '<link rel="stylesheet" '
            f'href="https://cdn.example.test/_next/static/css/main-{fingerprint}.css"/>'
            f'<script src="https://cdn.example.test/_next/static/{fingerprint}/app.js"></script>'
            '<script id="__NEXT_DATA__" type="application/json">'
            f'{{"buildId":"{fingerprint}","props":{{"title":"Item {entity_id}"}}}}'
            '</script></head>'
            f'<body><h1>Item {entity_id}</h1></body></html>'
        )

    original = "0123456789abcdef"
    replacement = "fedcba9876543210"
    template = induce([page(1, original), page(2, original)])[0]
    codec = to_codec_html(template)

    assert original not in codec
    assert "@volatile:link_href_asset" in codec
    assert "@volatile:script_src_asset" in codec
    assert assert_extract(template, page(3, replacement)).status == "ok"
