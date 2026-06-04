from webarchiver.site_ai.template_tree import extract, induce, render
from webarchiver.site_ai.template_tree import embedded
from webarchiver.site_ai.template_tree.derive import matches, resolve, validate
from webarchiver.site_ai.template_tree.model import Hole, Template


def _shop(i):
    rel = "".join(f'<li class="card"><a href="/p/{r}">r{r}</a></li>' for r in range(3 + i % 3))
    return (
        f'<html><body><main><div class="product"><h1>Item {i}</h1>'
        f'<p class="price">${10 + i}.00</p></div><ul class="related">{rel}</ul></main></body></html>'
    )


def _samples(n=6):
    return [{"html": _shop(i)} for i in range(n)]


def test_extract_returns_record_with_iterator_items():
    t = induce(_samples())[0]
    rec = extract(t, _shop(99))
    assert rec["h1"] == "Item 99"
    assert rec["price"] == "$109.00"
    assert [it["a"] for it in rec["related_items"]][:2] == ["r0", "r1"]


def test_render_is_the_inverse_of_extract_byte_faithful_fixed():
    t = induce(_samples())[0]
    page = _shop(99)
    assert render(t, extract(t, page)) == page  # full round-trip on a same-template page


def test_to_hbs_and_sidecar_shape():
    t = induce(_samples())[0]
    assert "{{h1}}" in t.to_hbs() and "{{#each related_items}}" in t.to_hbs()
    side = t.sidecar()
    assert side["schema"] == "g3-wrapper-v1"
    fields = {f["field"] for f in side["fields"]}
    assert {"h1", "price", "related_items"} <= fields


def test_atomic_holes_escape_rich_holes_do_not():
    t = Template(parts=["<p>", Hole(field="x"), "</p><div>", Hole(field="y", content_kind="rich_html"), "</div>"])
    out = render(t, {"x": "<b>hi</b>", "y": "<b>hi</b>"})
    assert "<p>&lt;b&gt;hi&lt;/b&gt;</p>" in out      # atomic escaped
    assert "<div><b>hi</b></div>" in out               # rich rendered raw


def test_derived_field_is_computed_not_stored():
    h = Hole(field="url", derived_from=("pid",), derive_fn="'/p/' + pid")
    assert resolve(h, {"pid": "42"}) == "/p/42"
    assert validate(h, {"pid": "42"}, "/p/42") is True
    assert validate(h, {"pid": "42"}, "/p/99") is False


def test_tolerant_match_modes():
    assert matches("£51.77", " £51.77 ", mode="normalized")
    assert matches("51.77", "GBP 51.77", mode="numeric")
    assert matches(r"\d{3}", "123", mode="regex")
    assert not matches("a", "b", mode="exact")


def test_embedded_json_align_finds_varying_paths():
    objs = [{"name": f"Item {i}", "sku": f"S{i}", "type": "product"} for i in range(3)]
    out = embedded.align(objs)
    assert set(out["data_paths"]) == {"name", "sku"}
    assert out["constant"] == {"type": "product"}


def test_prune_hard_deletes_noise_blocks_and_coalesces_literals():
    def page(i):
        promo = '<aside class="promo"><p>Sale!</p></aside>' if i % 2 == 0 else ""
        rel = "".join(f'<li class="card">r{r}</li>' for r in range(3))
        return (f'<html><body><nav><a href="/">Home</a></nav><main><div class="product">'
                f'<h1>Item {i}</h1><p class="price">${10 + i}</p>{promo}</div>'
                f'<ul class="related">{rel}</ul></main><footer>F</footer></body></html>')
    t = induce([{"html": page(i)} for i in range(6)])[0]
    noise = next(h.field for h in t.holes() if h.kind == "opt")  # the promo block
    pruned = t.prune({noise})
    assert noise not in pruned.fields
    assert "promo" not in pruned.to_hbs()      # whole noise block deleted, not just its data
    assert "{{h1}}" in pruned.to_hbs()         # real data untouched

    from webarchiver.site_ai.template_tree.lex import tokenize

    tok = tokenize('<script type="application/ld+json"></script>')[0]
    name, obj = embedded.parse(tok, '{"a": 1}')
    assert name == "ld+json" and obj == {"a": 1}
