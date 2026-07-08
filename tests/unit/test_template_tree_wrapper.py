from webarchiver.site_ai.template_tree import assert_extract, extract, induce, render
from webarchiver.site_ai.template_tree import embedded
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.derive import enforce, matches, resolve, validate
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.safety import is_volatile, sanitize
from webarchiver.site_ai.template_tree.tool import profile_codec_holes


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


def test_codec_html_shape_exposes_holes_and_contract_source():
    t = induce(_samples())[0]
    codec = to_codec_html(t)
    assert codec.startswith('<script type="application/webarchiver+codec">')
    assert "{{h1}}" in codec and "{{#each related_items}}" in codec
    assert {"h1", "price", "related_items"} <= {h.field for h in t.walk_holes()}


def test_render_fills_holes_byte_faithfully_without_sanitizing():
    t = Template(parts=["<p>", Hole(field="x"), "</p><div>", Hole(field="y", content_kind="rich_html"), "</div>"])
    out = render(t, {"x": "<b>hi</b>", "y": "<b>hi</b>"})
    assert "<p><b>hi</b></p>" in out
    assert "<div><b>hi</b></div>" in out


def test_derived_field_is_computed_not_stored():
    h = Hole(field="url", derive=["concat", {"lit": "/p/"}, {"field": "pid"}])
    assert resolve(h, {"pid": "42"}) == "/p/42"
    assert validate(h, {"pid": "42"}, "/p/42") is True
    assert validate(h, {"pid": "42"}, "/p/99") is False


def test_tolerant_match_modes():
    assert matches("£51.77", " £51.77 ", mode="normalized")
    assert matches("51.77", "GBP 51.77", mode="numeric")
    assert matches("51.00", "GBP 51.04", mode="numeric±0.05")
    assert matches("51.00", "GBP 51.04", mode="numeric+/-0.05")
    assert not matches("51.00", "GBP 51.06", mode="numeric±0.05")
    assert matches(r"\d{3}", "123", mode="regex")
    assert not matches("a", "b", mode="exact")


def test_embedded_json_align_finds_varying_paths():
    objs = [{"name": f"Item {i}", "sku": f"S{i}", "type": "product"} for i in range(3)]
    out = embedded.align(objs)
    assert set(out["data_paths"]) == {"name", "sku"}
    assert out["constant"] == {"type": "product"}


def test_embedded_json_parse_keeps_number_tokens():
    from webarchiver.site_ai.template_tree.lex import tokenize

    tok = tokenize('<script type="application/ld+json"></script>')[0]
    name, obj = embedded.parse(tok, '{"a": 1}')
    assert name == "ld+json" and obj == {"a": "1"}   # numbers kept as their faithful original token (§4.3)


# --- §10.3 sanitize, §3.6 volatility -------------------------------------- #
def test_sanitize_strips_xss_vectors_keeps_safe_markup():
    h = sanitize('<p onclick="evil()">hi<script>steal()</script> <a href="javascript:bad()">x</a></p>')
    assert "script" not in h.lower() and "onclick" not in h.lower() and "javascript:" not in h.lower()
    assert "hi" in h and "<p" in h and "<a" in h


def test_render_leaves_rich_html_holes_raw():
    t = Template(parts=["<div>", Hole(field="x", content_kind="rich_html"), "</div>"])
    out = render(t, {"x": "<b>ok</b><script>bad()</script>"})
    assert out == "<div><b>ok</b><script>bad()</script></div>"


def test_is_volatile_flags_nonces_not_real_data():
    assert is_volatile(["a1b2c3d4e5f6", "9z8y7x6w5v4u", "qWeRtY123456abc"])
    assert not is_volatile(["A Light in the Attic", "Tipping the Velvet", "Soumission"])
    assert not is_volatile(["12.50", "13.00"])


def test_volatile_is_profiled_not_flagged_and_the_llm_annotates():
    toks = ["a1b2c3d4e5f6g7", "z9y8x7w6v5u4t3", "qq11ww22ee33rz", "mm44nn55oo66py", "kk77ll88jj99hx", "aa00bb11cc22dy"]
    def page(tok, i):
        return f'<html><body><form><input name="csrf" value="{tok}"><h1>Item {i}</h1></form></body></html>'
    samples = [{"html": page(toks[i], i)} for i in range(6)]
    t = induce(samples)[0]
    assert not any(h.volatile for h in t.walk_holes())   # U11: induction judges nothing
    codec = to_codec_html(t)
    assert "value=" in codec                             # no silent drop (§3.5): the token is still a hole
    profile = profile_codec_holes(codec, samples)
    row = next(r for r in profile["holes"] if r["profile"]["volatile_shaped"])
    assert row["distinct"] == 6 and row["profile"]["tokenish"] and not row["profile"]["url_shaped"]

    hole = next(h for h in t.walk_holes() if h.field == row["field"])
    hole.volatile = True                                 # the LLM's call, made from the profile evidence
    result = assert_extract(t, page("fresh0token1xyz", 3))
    assert result.status == "ok"
    assert row["field"] not in result.extracted          # volatile values assert shape, never store


def test_url_shaped_varying_attr_is_data_not_volatile():
    def page(i):
        return f'<html><body><main><a class="buy" href="/products/item-{i}00/details">Buy</a></main></body></html>'
    samples = [{"html": page(i)} for i in range(6)]
    t = induce(samples)[0]
    assert 'href="{{buy_href}}"' in to_codec_html(t)    # URL-shaped href is a data hole
    profile = profile_codec_holes(to_codec_html(t), samples)
    row = next(r for r in profile["holes"] if r["field"] == "buy_href")
    assert row["profile"]["url_shaped"] and not row["profile"]["volatile_shaped"]  # never volatile junk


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
    import pytest

    from webarchiver.site_ai.template_tree.derive import evaluate, validate_spec
    # any fn outside the vocabulary (incl. the old eval-injection vectors) is inert → ""
    assert evaluate(["eval", {"lit": "1+1"}], {}) == ""
    assert evaluate(["__import__", {"lit": "os"}], {}) == ""
    assert evaluate(["concat", {"field": "x"}, {"lit": "().__class__"}], {"x": "a"}) == "a().__class__"  # treated as text, never run
    # vocabulary + composition behaves
    assert evaluate(["slugify", {"field": "t"}], {"t": "Hello, World!"}) == "hello-world"
    assert evaluate(["upper", ["strip", {"field": "t"}]], {"t": "  hi "}) == "HI"
    assert evaluate(["number_format", {"field": "p"}, {"lit": "%.2f"}], {"p": "$51"}) == "51.00"
    assert evaluate(["eq", {"field": "a"}, {"field": "b"}], {"a": "x", "b": "x"}) == "x"
    assert evaluate(["date_format", {"field": "d"}, {"lit": "%Y-%m-%d"}, {"lit": "%d/%m/%Y"}], {"d": "2026-06-20"}) == "20/06/2026"
    assert evaluate(["json_get", {"field": "payload"}, {"lit": "$.product.slug"}], {"payload": '{"product":{"slug":"abc"}}'}) == "abc"
    with pytest.raises(ValueError, match="expects 1 argument"):
        validate_spec(["slugify"])
    with pytest.raises(ValueError, match="expects 2 argument"):
        validate_spec(["json_get", {"field": "payload"}])
