from webarchiver.site_ai.template_tree import induce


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
    hbs = t.to_hbs()
    assert '<nav><a href="/">Home</a><a href="/about">About</a></nav>' in hbs
    assert "<footer>(c) 2026 Example Inc</footer>" in hbs
    assert "{{" not in hbs.split("<main>")[0]  # nothing before main is a hole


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
    assert 'href="{{buy_href}}"' in t.to_hbs()  # href varies → attr hole; class constant
    assert 'class="buy"' in t.to_hbs()


def test_optional_block_present_in_some_pages():
    def page(i, promo):
        p = '<aside class="promo"><p>Sale!</p></aside>' if promo else ""
        return f'<html><body><main><div class="product"><h1>Item {i}</h1>{p}</div></main></body></html>'
    t = induce([{"html": page(i, i % 2 == 0)} for i in range(6)])[0]
    assert "{{#if" in t.to_hbs() and "promo" in t.to_hbs()


def test_script_is_kept_not_dropped_and_embedded_is_rich():
    def page(i):
        return (f'<html><body><main><h1>P{i}</h1></main>'
                f'<script type="application/ld+json">{{"sku":"S{i}"}}</script></body></html>')
    t = induce([{"html": page(i)} for i in range(4)])[0]
    hbs = t.to_hbs()
    assert "<script" in hbs                 # not dropped (no _DROP_TAGS)
    assert "{{{" in hbs                      # embedded JSON rendered raw (rich_html)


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
