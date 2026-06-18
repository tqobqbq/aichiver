from webarchiver.site_ai.template_tree import assert_extract, induce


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


def test_tampered_fixed_literal_is_drift():
    page = _article("Title here", "Body content sufficiently long here now.", ["a", "b", "c"])
    page = page.replace("(c) 2026", "(c) 2027 HACKED")      # mutate an invariant footer literal
    result = assert_extract(_tree(), page)
    assert result.status == "drift"
    assert any(d.kind == "anchor" for d in result.drift)


def test_route_mismatch_for_foreign_page():
    login = "<html><body><form><input type='password'></form></body></html>"
    assert assert_extract(_tree(), login).status == "route_mismatch"


def test_too_few_iterator_items_is_drift():
    page = _article("Title", "Body content sufficiently long here now.", ["solo"])
    result = assert_extract(_tree(), page)
    assert result.status == "drift"
    assert any(d.kind == "iterator" and d.reason == "too_few_items" for d in result.drift)


def test_prettified_deploy_still_passes():
    tree = _tree()                                          # induced from compact HTML
    pretty = _article("Pretty Title", "A body paragraph that is plenty long indeed here.", ["a", "b", "c"])
    pretty = pretty.replace("><", ">\n  <")                 # reindent every tag boundary
    result = assert_extract(tree, pretty)
    assert result.status == "ok"                            # whitespace-only change is not drift
    assert result.extracted["h1"] == "Pretty Title"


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
    from webarchiver.site_ai.template_tree.model import Hole, Template

    item = Template(parts=['<li class="x">', Hole(field="t"), "</li>"])
    tree = Template(parts=["<ul>", Hole(field="items", kind="iter", item=item, count=(1, 1, 3)), "</ul>"],
                    confidence=1.0)
    res = assert_extract(tree, '<ul><li class="x"></li></ul>')   # the one item's text slot is empty
    assert res.status == "extract_incomplete"
    assert any(d.reason == "slot_absent" and d.field.startswith("items[") for d in res.drift)


def test_iterator_item_ending_in_hole_splits_per_item():
    from webarchiver.site_ai.template_tree import extract
    from webarchiver.site_ai.template_tree.model import Hole, Template
    item = Template(parts=["<li>", Hole(field="v")])     # item ends in a hole (no trailing literal anchor)
    tree = Template(parts=["<ul>", Hole(field="items", kind="iter", item=item, count=(1, 1, 9)), "</ul>"],
                    confidence=1.0)
    rec = extract(tree, "<ul><li>A<li>B<li>C</ul>")
    assert [it["v"] for it in rec["items"]] == ["A", "B", "C"]   # each item bounded by the next lead, not the block
