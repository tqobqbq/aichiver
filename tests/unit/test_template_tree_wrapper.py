from webarchiver.site_ai.template_tree import extract, induce, render
from webarchiver.site_ai.template_tree import embedded
from webarchiver.site_ai.template_tree.derive import enforce, matches, resolve, validate
from webarchiver.site_ai.template_tree.labels import apply_labels
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.safety import is_volatile, sanitize
from webarchiver.site_ai.template_tree.store import ContentStore, dedup_literals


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
    h = Hole(field="url", derive=["concat", {"lit": "/p/"}, {"field": "pid"}])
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
    assert name == "ld+json" and obj == {"a": "1"}   # numbers kept as their faithful original token (§4.3)


# --- §10.3 sanitize, §3.6 volatility -------------------------------------- #
def test_sanitize_strips_xss_vectors_keeps_safe_markup():
    h = sanitize('<p onclick="evil()">hi<script>steal()</script> <a href="javascript:bad()">x</a></p>')
    assert "script" not in h.lower() and "onclick" not in h.lower() and "javascript:" not in h.lower()
    assert "hi" in h and "<p" in h and "<a" in h


def test_render_sanitizes_rich_html_holes():
    t = Template(parts=["<div>", Hole(field="x", content_kind="rich_html"), "</div>"])
    out = render(t, {"x": "<b>ok</b><script>bad()</script>"})
    assert "<b>ok</b>" in out and "script" not in out.lower()


def test_is_volatile_flags_nonces_not_real_data():
    assert is_volatile(["a1b2c3d4e5f6", "9z8y7x6w5v4u", "qWeRtY123456abc"])
    assert not is_volatile(["A Light in the Attic", "Tipping the Velvet", "Soumission"])
    assert not is_volatile(["12.50", "13.00"])


def test_volatile_attribute_becomes_a_flagged_hole_not_dropped():
    toks = ["a1b2c3d4e5f6g7", "z9y8x7w6v5u4t3", "qq11ww22ee33rz", "mm44nn55oo66py", "kk77ll88jj99hx", "aa00bb11cc22dy"]
    def page(i):
        return f'<html><body><form><input name="csrf" value="{toks[i]}"><h1>Item {i}</h1></form></body></html>'
    t = induce([{"html": page(i)} for i in range(6)])[0]
    # no silent drop (§3.5): the random per-page token is captured as a hole, *flagged* volatile
    vol = [h for h in t.walk_holes() if h.volatile]
    assert len(vol) == 1 and "value=" in t.to_hbs()
    assert "{{h1}}" in t.to_hbs()


def test_url_shaped_varying_attr_is_data_not_volatile():
    def page(i):
        return f'<html><body><main><a class="buy" href="/products/item-{i}00/details">Buy</a></main></body></html>'
    t = induce([{"html": page(i)} for i in range(6)])[0]
    assert 'href="{{buy_href}}"' in t.to_hbs()          # URL-shaped href is a data hole
    assert not any(h.volatile for h in t.walk_holes())  # never mis-flagged as volatile junk


# --- §4 resync extraction -------------------------------------------------- #
def test_resync_extraction_past_absent_optional():
    def page(i):
        promo = '<aside class="promo"><p>S</p></aside>' if i % 2 == 0 else ""
        rel = "".join(f'<li class="card">r{r}</li>' for r in range(3))
        return (f'<html><body><nav><a href="/">H</a></nav><main><div class="product"><h1>Item {i}</h1>'
                f'<p class="price">${10 + i}</p>{promo}</div><ul class="related">{rel}</ul></main><footer>F</footer></body></html>')
    t = induce([{"html": page(i)} for i in range(6)])[0]
    rec = extract(t, page(1))                 # page 1 has no promo block
    assert rec["h1"] == "Item 1" and rec["price"] == "$11"   # fields after the gap still extracted


# --- §8/§9/§10 apply_labels ------------------------------------------------ #
def test_apply_labels_renames_prunes_and_marks_derived():
    t = induce(_samples())[0]
    noise = next(h.field for h in t.holes() if h.kind == "iter")
    labels = {
        "h1": {"label": "useful", "name": "title"},
        "price": {"label": "useful", "name": "price_text", "derive": ["identity", {"field": "title"}]},
        noise: {"label": "noise"},
    }
    t2 = apply_labels(t, labels)
    assert "title" in t2.fields and "h1" not in t2.fields    # frozen-key rename
    assert noise not in t2.fields                            # noise hard-deleted
    assert t2.fields["price_text"].derive == ["identity", {"field": "title"}]


# --- §8 embedded JSON folded into the record ------------------------------- #
def test_extract_folds_embedded_json_fields():
    def page(i):
        return (f'<html><body><main><h1>P{i}</h1></main>'
                f'<script type="application/ld+json">{{"sku":"S{i}","type":"product"}}</script></body></html>')
    t = induce([{"html": page(i)} for i in range(4)])[0]
    rec = extract(t, page(7))
    sku = next(k for k in rec if k.endswith(".sku"))
    assert rec[sku] == "S7"


# --- §9 derived mismatch policy -------------------------------------------- #
def test_derived_mismatch_policy_branches():
    h = Hole(field="url", derive=["concat", {"lit": "/p/"}, {"field": "pid"}])
    assert enforce(h, {"pid": "7"}, "/p/7") == "ok"
    assert enforce(h, {"pid": "7"}, "/x/7", policy="fallback_store") == "fallback_store"
    assert enforce(h, {"pid": "7"}, "/x/7", policy="warn") == "warn"
    assert enforce(h, {"pid": "7"}, "/x/7") == "hard_fail"


def test_derive_is_a_closed_vocabulary_with_no_code_execution():
    from webarchiver.site_ai.template_tree.derive import evaluate
    # any fn outside the vocabulary (incl. the old eval-injection vectors) is inert → ""
    assert evaluate(["eval", {"lit": "1+1"}], {}) == ""
    assert evaluate(["__import__", {"lit": "os"}], {}) == ""
    assert evaluate(["concat", {"field": "x"}, {"lit": "().__class__"}], {"x": "a"}) == "a().__class__"  # treated as text, never run
    # vocabulary + composition behaves
    assert evaluate(["slugify", {"field": "t"}], {"t": "Hello, World!"}) == "hello-world"
    assert evaluate(["upper", ["strip", {"field": "t"}]], {"t": "  hi "}) == "HI"
    assert evaluate(["number_format", {"field": "p"}, {"lit": "%.2f"}], {"p": "$51"}) == "51.00"


# --- §13 content-addressed dedup ------------------------------------------- #
def test_content_store_dedups_identical_blobs():
    s = ContentStore()
    k1, k2, k3 = s.intern("X" * 100), s.intern("X" * 100), s.intern("Y" * 100)
    assert k1 == k2 and k1 != k3 and len(s) == 2 and s.get(k1) == "X" * 100


def test_dedup_literals_interns_large_fixed_runs():
    t = induce(_samples())[0]
    s = ContentStore()
    refs = dedup_literals(t, s, min_len=20)
    assert any(isinstance(r, str) and r.startswith("cas:") for r in refs) and len(s) >= 1
