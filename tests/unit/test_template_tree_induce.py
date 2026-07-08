from webarchiver.site_ai.template_tree import assert_extract, induce
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.tool import scan_codec_relations


def _dp_lcs_len(a, b):
    m, k = len(a), len(b)
    d = [[0] * (k + 1) for _ in range(m + 1)]
    for i in range(m):
        for j in range(k):
            d[i + 1][j + 1] = d[i][j] + 1 if a[i] == b[j] else max(d[i][j + 1], d[i + 1][j])
    return d[m][k]


def test_myers_lcs_matches_reference_and_is_a_valid_alignment():
    from webarchiver.site_ai.template_tree.induce import _lcs

    cases = [
        ([], []), ([1], []), ([], [1]), ([1, 2, 3], [1, 2, 3]),
        ([1, 2, 3, 4], [2, 4, 1, 3]), (list("ABCABBA"), list("CBABAC")),
        ([1, 1, 1], [1, 1]), (list("xaybzc"), list("abc")),
    ]
    for a, b in cases:
        pairs = _lcs(a, b)
        assert all(a[i] == b[j] for i, j in pairs)                      # every pair is a real match
        assert all(pairs[t][0] < pairs[t + 1][0] and pairs[t][1] < pairs[t + 1][1]
                   for t in range(len(pairs) - 1))                      # strictly increasing both axes
        assert len(pairs) == _dp_lcs_len(a, b)                          # maximal (== reference LCS length)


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


def test_iterator_with_count_envelope_and_item_hole():
    t = induce(_samples())[0]
    it = t.fields["tags_items"]
    assert it.kind == "iter" and it.item is not None
    assert it.item.fields  # the <li> text is a hole inside the item
    assert it.count[0] >= 1 and it.count[2] >= it.count[0]


def test_attribute_value_variation_is_a_hole():
    def page(i):
        return f'<html><body><main><a class="buy" href="/p/{i}">Buy {i}</a></main></body></html>'
    t = induce([{"html": page(i)} for i in range(5)])[0]
    codec = to_codec_html(t)
    assert 'href="{{buy_href}}"' in codec  # href varies → attr hole; class constant
    assert 'class="buy"' in codec


def test_equal_relation_is_scanned_not_proposed_and_llm_authors_the_assert():
    def page(i):
        return (
            f'<html><body><main><span class="price">${10 + i}.00</span>'
            f'<span class="mirror">${10 + i}.00</span></main></body></html>'
        )

    samples = [{"html": page(i)} for i in range(6)]
    t = induce(samples)[0]
    assert {"price", "mirror"} <= set(t.fields)
    assert "record_asserts" not in t.meta and "derives" not in t.meta   # U11: induction outputs pure structure
    scan = scan_codec_relations(to_codec_html(t), samples)
    assert {"assert": "equal", "fields": ["mirror", "price"], "verified_on": 6} in scan["equal_pairs"]

    t.meta["record_asserts"] = [{"assert": "equal", "fields": ["price", "mirror"], "tol": "exact"}]  # the LLM's call
    bad = assert_extract(t, page(3).replace('<span class="mirror">$13.00</span>', '<span class="mirror">$99.00</span>'))
    assert bad.status == "drift"
    assert any(d.kind == "equal" for d in bad.drift)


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


def test_clustering_separates_two_page_types():
    def listing(i):
        rows = "".join(f'<div class="row"><a href="/p/{r}">item {r}</a></div>' for r in range(i, i + 5))
        return f'<html><body><nav><a href="/">H</a></nav><section class="results">{rows}</section></body></html>'

    samples = _samples(4) + [{"url": f"https://x.com/list/{i}", "html": listing(i)} for i in range(4)]
    trees = induce(samples)
    assert len(trees) == 2
    assert {t.sample_count for t in trees} == {4}


def test_attribute_present_on_some_pages_is_not_dropped():
    from webarchiver.site_ai.template_tree import extract

    def page(i):
        extra = f' data-id="{i}"' if i else ""        # absent on page 0, present on 1..5
        return f'<html><body><main><div class="card"{extra}><h1>Item {i}</h1></div></main></body></html>'
    t = induce([{"html": page(i)} for i in range(6)])[0]
    rec = extract(t, page(3))
    assert rec["h1"] == "Item 3"                       # neighbour still extracts (no frozen-page-0 anchor)
    assert "{{" in to_codec_html(t).split("</script>\n", 1)[1]   # differing attr region became a hole, not dropped


def test_varying_comment_becomes_hole_not_frozen_literal():
    from webarchiver.site_ai.template_tree import extract

    def page(i):
        return f"<html><body><!-- build {i}000 --><main><h1>Item {i}</h1></main></body></html>"
    t = induce([{"html": page(i)} for i in range(6)])[0]
    assert "build 0000" not in to_codec_html(t)        # not frozen to page-0 bytes
    assert extract(t, page(3))["h1"] == "Item 3"       # varying comment no longer poisons the next anchor


def test_varying_doctype_becomes_hole_not_frozen_literal():
    from webarchiver.site_ai.template_tree import extract

    def page(i):
        return f"<!doctype html build-{i}><html><body><main><h1>Item {i}</h1></main></body></html>"

    t = induce([{"html": page(i)} for i in range(6)])[0]

    assert "build-0" not in to_codec_html(t)
    assert extract(t, page(4))["h1"] == "Item 4"


def test_variable_short_list_is_iterator_even_below_three():
    from webarchiver.site_ai.template_tree import extract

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
    from webarchiver.site_ai.template_tree import extract

    def page(i):
        q = '"' if i % 2 == 0 else "'"
        return f"<html><body><main><a class=\"buy\" href={q}/p/{i}{q}>Buy</a></main></body></html>"
    t = induce([{"html": page(i)} for i in range(6)])[0]
    # href quote alternates across pages → coarse attrs hole; extraction must still bound the value
    for i in (0, 1):
        attrs_val = next(v for k, v in extract(t, page(i)).items() if k.endswith("_attrs"))
        assert f"/p/{i}" in attrs_val and "<" not in attrs_val   # captured the attr region, not the whole page


def test_void_tag_varying_attr_keeps_source_closing():
    from webarchiver.site_ai.template_tree import extract

    def page(i):
        return f'<html><body><main><img src="/img/{i}.png"><h1>Item {i}</h1></main></body></html>'
    t = induce([{"html": page(i)} for i in range(5)])[0]
    assert 'src="{{img_src}}">' in to_codec_html(t)    # void <img> keeps '>' (not turned into '/>')
    assert extract(t, page(2))["img_src"] == "/img/2.png"
