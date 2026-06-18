from webarchiver.site_ai.template_tree import assert_page, induce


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
    result = assert_page(_tree(), _article("Brand New Title", "A fresh body paragraph plenty long here.", ["x", "y", "z"]))
    assert result.status == "ok"
    assert result.drift == []
    assert result.extracted["h1"] == "Brand New Title"


def test_empty_slot_value_is_slot_absent_drift():
    page = _article("", "Body content sufficiently long here now.", ["a", "b", "c"])
    result = assert_page(_tree(), page)
    assert result.status == "drift"
    assert any(d.field == "h1" and d.reason == "slot_absent" for d in result.drift)


def test_route_mismatch_for_foreign_page():
    login = "<html><body><form><input type='password'></form></body></html>"
    assert assert_page(_tree(), login).status == "route_mismatch"


def test_too_few_iterator_items_is_drift():
    page = _article("Title", "Body content sufficiently long here now.", ["solo"])
    result = assert_page(_tree(), page)
    assert result.status == "drift"
    assert any(d.kind == "iterator" and d.reason == "too_few_items" for d in result.drift)


def test_low_confidence_short_circuits():
    weak = induce([{"html": _samples(1)[0]}])[0]
    assert assert_page(weak, _samples(1)[0]).status == "low_confidence"


def test_nested_iterator_item_slot_absent_is_drift():
    from webarchiver.site_ai.template_tree.model import Hole, Template

    item = Template(parts=['<li class="x">', Hole(field="t"), "</li>"])
    tree = Template(parts=["<ul>", Hole(field="items", kind="iter", item=item, count=(1, 1, 3)), "</ul>"],
                    confidence=1.0)
    res = assert_page(tree, '<ul><li class="x"></li></ul>')   # the one item's text slot is empty
    assert res.status == "drift"
    assert any(d.reason == "slot_absent" and d.field.startswith("items[") for d in res.drift)
