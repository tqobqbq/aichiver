from webarchiver.site_ai.template_tree import assert_extract, extract, induce
from webarchiver.site_ai.template_tree.model import Hole, Template


def _next_data(i):
    return (
        f'<html><body><main><h1>P{i}</h1></main>'
        f'<script id="__NEXT_DATA__" type="application/json">'
        f'{{"props":{{"product":{{"id":{i},"title":"Item {i}","kind":"product"}}}},"buildId":"static-build"}}'
        f'</script></body></html>'
    )


def _tree():
    return induce([{"html": _next_data(i)} for i in range(6)])[0]


def test_embedded_json_split_is_induced():
    hole = next(h for h in _tree().walk_holes() if h.embedded)
    align = hole.embedded_align
    assert align is not None
    # buildId + kind are constant across pages → asserted; id + title vary → data paths
    assert "buildId" in align["constant"] and align["constant"]["buildId"] == "static-build"
    assert any(p.endswith("kind") for p in align["constant"])
    assert any("title" in p for p in align["data_paths"]) and any(p.endswith("id") for p in align["data_paths"])


def test_extract_projects_only_variable_json_paths():
    rec = extract(_tree(), _next_data(7))
    title_key = next(k for k in rec if k.endswith(".props.product.title"))
    assert rec[title_key] == "Item 7"
    assert not any(k.endswith(".buildId") for k in rec)        # invariant path is asserted, not dumped as data


def test_changed_invariant_json_is_drift():
    page = _next_data(3).replace('"kind":"product"', '"kind":"HACKED"')
    res = assert_extract(_tree(), page)
    assert res.status == "drift"
    assert any(d.kind == "json" and d.reason == "json_path_changed" for d in res.drift)


def test_reordered_json_keys_still_ok():
    page = ('<html><body><main><h1>P3</h1></main>'
            '<script id="__NEXT_DATA__" type="application/json">'
            '{"buildId":"static-build","props":{"product":{"kind":"product","title":"Item 3","id":3}}}'
            '</script></body></html>')                          # same data, keys reordered
    assert assert_extract(_tree(), page).status == "ok"


def test_cross_field_equality_assert():
    t = Template(
        parts=['<span class="a">', Hole(field="price_dom"), '</span><span class="b">', Hole(field="price_json"), "</span>"],
        confidence=1.0,
        meta={"record_asserts": [{"assert": "equal", "fields": ["price_dom", "price_json"], "tol": "numeric"}]},
    )
    ok = assert_extract(t, '<span class="a">$51.00</span><span class="b">51</span>')
    assert ok.status == "ok"                                    # both store, values equal under numeric tol
    bad = assert_extract(t, '<span class="a">$51.00</span><span class="b">99</span>')
    assert bad.status == "drift"
    assert any(d.kind == "equal" for d in bad.drift)


def _double_encoded(i):
    # a JSON carrier whose "payload" leaf is itself a JSON string (double-encoded) with a varying id
    return (
        f'<html><body><main><h1>P{i}</h1></main>'
        f'<script id="__NEXT_DATA__" type="application/json">'
        f'{{"props":{{"payload":"{{\\"id\\":{i},\\"kind\\":\\"product\\"}}"}}}}'
        f'</script></body></html>'
    )


def test_double_encoded_json_is_decoded_and_projected():
    t = induce([{"html": _double_encoded(i)} for i in range(6)])[0]
    rec = extract(t, _double_encoded(7))
    # the inner id (varying) is reached through the decode boundary '~' and projected
    id_key = next(k for k in rec if k.endswith("~.id"))
    assert str(rec[id_key]) == "7"
    # the inner constant kind is asserted, not dumped as data
    assert not any(k.endswith("~.kind") for k in rec)


def test_changed_inner_double_encoded_constant_is_drift():
    t = induce([{"html": _double_encoded(i)} for i in range(6)])[0]
    page = _double_encoded(3).replace('\\"kind\\":\\"product\\"', '\\"kind\\":\\"HACKED\\"')
    res = assert_extract(t, page)
    assert res.status == "drift"
    assert any(d.kind == "json" for d in res.drift)
