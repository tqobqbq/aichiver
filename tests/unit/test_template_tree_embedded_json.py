import json

from webarchiver.site_ai.template_tree import assert_extract, extract, induce, render
from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.markup_audit import audit_shared_markup_rows
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.plan import clear_plan_cache, compile_codec_html, plan_cache_info
from webarchiver.site_ai.template_tree.residual import apply_residual
from webarchiver.site_ai.template_tree.tool import profile_codec_holes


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


def test_html_looking_json_data_stays_embedded_and_is_exempt_from_dom_maximality() -> None:
    pages = [
        (
            '<html><body><script type="application/json">'
            f'{{"description":"<p>Item {index}</p>","id":{index},"kind":"product"}}'
            "</script></body></html>"
        )
        for index in range(4)
    ]

    template = induce(pages)[0]
    embedded = [hole for hole in template.walk_holes() if hole.embedded is not None]

    assert len(embedded) == 1
    assert embedded[0].embedded_align is not None
    assert not any(hole.field in {"p", "field"} for hole in template.walk_holes())
    assert all(assert_extract(template, page).status == "ok" for page in pages)

    profile = profile_codec_holes(to_codec_html(template), pages)
    [description] = [
        row
        for row in profile["holes"]
        if str(row["field"]).endswith("description")
    ]
    assert description["value_origin"]["kind"] == "embedded"
    assert description["markup"]["excluded_reason"] == "embedded_data_value"
    assert description["markup"]["must_lift_shared_markup"] is False
    audit = audit_shared_markup_rows(profile["holes"], page_size=12)
    assert audit["must_lift_count"] == 0


def test_induction_only_marks_carrier_when_every_sample_has_a_structural_plan():
    pages = [
        '<html><body><main><h1>A</h1></main><script>window.STATE = {"id":1};</script></body></html>',
        '<html><body><main><h1>B</h1></main><script>boot("not json");</script></body></html>',
    ]

    t = induce(pages)[0]
    script_hole = next(hole for hole in t.walk_holes() if hole.content_kind == "rich_html")

    assert script_hole.embedded is None
    assert script_hole.embedded_align is None
    assert all(assert_extract(t, html).status == "ok" for html in pages)


def test_extract_projects_only_variable_json_paths():
    rec = extract(_tree(), _next_data(7))
    title_key = next(k for k in rec if k.endswith(".props.product.title"))
    assert rec[title_key] == "Item 7"
    assert not any(k.endswith(".buildId") for k in rec)        # invariant path is asserted, not dumped as data
    assert not any(value.startswith("{") for value in rec.values() if isinstance(value, str))  # carrier raw is not stored


def test_json_carrier_hole_is_record_only_not_raw_payload():
    t = Template(
        parts=['<script id="__NEXT_DATA__" type="application/json">', Hole(
            field="carrier",
            content_kind="rich_html",
            embedded="__NEXT_DATA__",
            embedded_align={"constant": {"kind": "product"}, "data_paths": ["id"], "decode": []},
        ), "</script>"],
        confidence=1.0,
    )

    rec = extract(t, '<script id="__NEXT_DATA__" type="application/json">{"kind":"product","id":42}</script>')

    assert rec == {"carrier.id": "42"}


def test_optional_embedded_presence_accepts_empty_but_still_parses_nonempty_carriers():
    template = Template(
        parts=['<script id="__NEXT_DATA__" type="application/json">', Hole(
            field="carrier",
            content_kind="rich_html",
            embedded="__NEXT_DATA__",
            embedded_align={"constant": {"kind": "product"}, "data_paths": ["id"], "decode": []},
            presence=0.5,
        ), "</script>"],
    )
    plan = compile_codec_html(to_codec_html(template), cache=False)
    assert plan.parts[1].presence == 0.5

    for executable in (template, plan):
        empty_page = '<script id="__NEXT_DATA__" type="application/json"></script>'
        empty = assert_extract(executable, empty_page)
        assert empty.status == "ok"
        assert empty.extracted == {}
        assert apply_residual(render(executable, empty.extracted), empty.residual) == empty_page

        live_page = (
            '<script id="__NEXT_DATA__" type="application/json">'
            '{"kind":"product","id":42}'
            "</script>"
        )
        live = assert_extract(executable, live_page)
        assert live.status == "ok"
        assert live.extracted == {"carrier.id": "42"}
        assert apply_residual(render(executable, live.extracted), live.residual) == live_page

        malformed = assert_extract(
            executable,
            '<script id="__NEXT_DATA__" type="application/json">not-json</script>',
        )
        assert malformed.status == "drift"
        assert any(item.reason == "json_carrier_unparseable" for item in malformed.drift)


def test_json_carrier_without_align_is_drift_not_full_record_dump():
    t = Template(
        parts=['<script id="__NEXT_DATA__" type="application/json">', Hole(
            field="carrier",
            content_kind="rich_html",
            embedded="__NEXT_DATA__",
        ), "</script>"],
        confidence=1.0,
    )

    result = assert_extract(t, '<script id="__NEXT_DATA__" type="application/json">{"kind":"product","id":42}</script>')

    assert result.status == "drift"
    assert result.extracted == {}
    assert result.drift[0].reason == "json_alignment_missing"


def test_aligned_json_extract_projects_paths_without_full_parse(monkeypatch):
    t = Template(
        parts=['<script id="__NEXT_DATA__" type="application/json">', Hole(
            field="carrier",
            content_kind="rich_html",
            embedded="__NEXT_DATA__",
            embedded_align={
                "constant": {"props.kind": "product"},
                "data_paths": ["props.items[1].price"],
                "decode": [],
            },
        ), "</script>"],
        confidence=1.0,
    )
    page = (
        '<script id="__NEXT_DATA__" type="application/json">'
        '{"huge":[{"skip":[1,2,3]},{"skip":[4,5,6]}],"props":{"kind":"product","items":[{"price":10.00},{"price":42.50}]}}'
        "</script>"
    )

    def fail_full_parse(*_args, **_kwargs):
        raise AssertionError("aligned extraction should use path projection, not full json.loads")

    from webarchiver.site_ai.template_tree import embedded

    monkeypatch.setattr(embedded, "parse_named", fail_full_parse)
    res = assert_extract(t, page)

    assert res.status == "ok"
    assert res.extracted == {"carrier.props.items[1].price": "42.50"}


def test_compiled_plan_reuses_preparsed_json_projection_paths(monkeypatch):
    template = Template(
        parts=['<script type="application/json">', Hole(
            field="carrier",
            content_kind="rich_html",
            embedded="json",
            embedded_align={
                "constant": {"props.kind": "product"},
                "data_paths": ["props.items[1].price"],
                "decode": ["payload"],
                "volatile_paths": {"payload~buildId": "build_id"},
            },
        ), "</script>"],
        meta={"volatiles": {"build_id": {"type": "string", "charset": "hex", "min_len": 4}}},
    )
    plan = compile_codec_html(to_codec_html(template))
    page = (
        '<script type="application/json">'
        '{"payload":"{\\"buildId\\":\\"a1B2\\"}","props":{"kind":"product","items":[{"price":10},{"price":42.50}]}}'
        "</script>"
    )

    from webarchiver.site_ai.template_tree import embedded

    monkeypatch.setattr(
        embedded,
        "_parse_path",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("JSON paths must be compiled into Plan")),
    )
    res = assert_extract(plan, page)

    assert res.status == "ok"
    assert res.extracted == {"carrier.props.items[1].price": "42.50"}


def test_aligned_json_projector_skips_irrelevant_subtrees_without_raw_decode(monkeypatch):
    template = Template(
        parts=['<script type="application/json">', Hole(
            field="carrier",
            content_kind="rich_html",
            embedded="json",
            embedded_align={
                "constant": {"props.kind": "product"},
                "data_paths": ["props.items[1].price"],
                "decode": [],
            },
        ), "</script>"],
    )
    plan = compile_codec_html(to_codec_html(template))
    huge_items = ",".join('{"skip":[1,2,3,{"deep":["x","y","z"]}]}' for _ in range(50))
    body = f'{{"huge":[{huge_items}],"props":{{"kind":"product","items":[{{"price":10}},{{"price":42.50}}]}}}}'
    page = f'<script type="application/json">{body}</script>'
    decoder = json.JSONDecoder(parse_int=str, parse_float=str)
    calls: list[tuple[str, int]] = []

    class DecoderSpy:
        def raw_decode(self, text: str, idx: int = 0):
            calls.append((text, idx))
            return decoder.raw_decode(text, idx)

    from webarchiver.site_ai.template_tree import embedded

    monkeypatch.setattr(embedded, "_PROJECT_DECODER", DecoderSpy())
    monkeypatch.setattr(
        embedded,
        "parse_named",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("aligned JSON must not fall back to full parse")),
    )

    res = assert_extract(plan, page)

    assert res.status == "ok"
    assert res.extracted == {"carrier.props.items[1].price": "42.50"}
    assert len(calls) == 2
    assert all(text == body and idx > 0 for text, idx in calls)
    snippets = [text[idx:idx + 40] for text, idx in calls]
    assert snippets[0].startswith('"product"')
    assert snippets[1].startswith("42.50")
    assert all("skip" not in snippet and "deep" not in snippet for snippet in snippets)


def test_json_projector_skips_irrelevant_strings_without_scanstring(monkeypatch):
    template = Template(
        parts=['<script type="application/json">', Hole(
            field="carrier",
            content_kind="rich_html",
            embedded="json",
            embedded_align={
                "constant": {"props.kind": "product"},
                "data_paths": ["props.items[1].price"],
                "decode": [],
            },
        ), "</script>"],
    )
    plan = compile_codec_html(to_codec_html(template))
    body = (
        '{"huge":[{"skip":"SKIPPED_VALUE","nested":{"deep":"SKIPPED_DEEP"}},'
        '{"skip":"SKIPPED_VALUE_2"}],'
        '"props":{"kind":"product","items":[{"price":10},{"price":42.50}]}}'
    )
    page = f'<script type="application/json">{body}</script>'

    from webarchiver.site_ai.template_tree import embedded

    original = embedded.scanstring
    decoded: list[str] = []

    def scanstring_spy(source: str, end: int, *args, **kwargs):
        value, pos = original(source, end, *args, **kwargs)
        decoded.append(value)
        return value, pos

    monkeypatch.setattr(embedded, "scanstring", scanstring_spy)

    res = assert_extract(plan, page)

    assert res.status == "ok"
    assert res.extracted == {"carrier.props.items[1].price": "42.50"}
    assert "huge" in decoded and "props" in decoded and "price" in decoded
    assert "skip" not in decoded
    assert "nested" not in decoded
    assert "deep" not in decoded
    assert not any(value.startswith("SKIPPED_") for value in decoded)


def test_large_json_hot_path_reuses_plan_and_projects_without_materializing(monkeypatch):
    import webarchiver.site_ai.template_tree.plan as plan_mod
    import webarchiver.site_ai.template_tree.residual as residual_mod

    monkeypatch.delenv("WEBARCHIVER_CODEC_PLAN_CACHE_SIZE", raising=False)
    clear_plan_cache()
    template = Template(
        parts=['<main><h1>', Hole(field="title"), '</h1><script type="application/json">', Hole(
            field="carrier",
            content_kind="rich_html",
            embedded="json",
            embedded_align={
                "constant": {"props.kind": "product"},
                "data_paths": ["props.items[1].price"],
                "decode": [],
            },
        ), "</script></main>"],
    )
    codec = to_codec_html(template)
    plan = compile_codec_html(codec)

    def fail_recompile(*_args, **_kwargs):
        raise AssertionError("cached codec Plan must be reused by content hash")

    monkeypatch.setattr(plan_mod, "from_codec_html", fail_recompile)
    assert compile_codec_html(codec) is plan
    assert plan_cache_info()["size"] == 1

    blob = "SKIPPED_BLOB:" + ("x" * (1024 * 1024 + 17))
    body = (
        '{"huge":[{"skip":' + json.dumps(blob) + ',"nested":{"deep":"SKIPPED_DEEP"}},'
        '{"skip":"SKIPPED_VALUE_2"}],'
        '"props":{"kind":"product","items":[{"price":10},{"price":42.50}]}}'
    )
    page = f'<main><h1>Boot</h1><script type="application/json">{body}</script></main>'
    assert len(page) > 1_000_000

    def fail_full_parse(*_args, **_kwargs):
        raise AssertionError("aligned large JSON must use projection, not full parse")

    def fail_render_diff(*_args, **_kwargs):
        raise AssertionError("assert_extract must emit residual in-pass, not via render+diff")

    from webarchiver.site_ai.template_tree import embedded

    decoder = json.JSONDecoder(parse_int=str, parse_float=str)
    raw_decode_calls: list[tuple[str, int]] = []

    class DecoderSpy:
        def raw_decode(self, text: str, idx: int = 0):
            raw_decode_calls.append((text[idx:idx + 24], idx))
            return decoder.raw_decode(text, idx)

    original_scanstring = embedded.scanstring
    decoded_strings: list[str] = []

    def scanstring_spy(source: str, end: int, *args, **kwargs):
        value, pos = original_scanstring(source, end, *args, **kwargs)
        decoded_strings.append(value)
        return value, pos

    monkeypatch.setattr(embedded, "parse_named", fail_full_parse)
    monkeypatch.setattr(residual_mod, "_diff", fail_render_diff)
    monkeypatch.setattr(embedded, "_PROJECT_DECODER", DecoderSpy())
    monkeypatch.setattr(embedded, "scanstring", scanstring_spy)

    result = assert_extract(plan, page)

    assert result.status == "ok"
    assert result.extracted == {"title": "Boot", "carrier.props.items[1].price": "42.50"}
    assert apply_residual(render(plan, result.extracted), result.residual) == page
    assert len(raw_decode_calls) == 2
    assert raw_decode_calls[0][0].startswith('"product"') and raw_decode_calls[0][1] == body.index('"product"')
    assert raw_decode_calls[1][0].startswith("42.50") and raw_decode_calls[1][1] == body.index("42.50")
    assert "huge" in decoded_strings and "props" in decoded_strings and "price" in decoded_strings
    assert "skip" not in decoded_strings
    assert "nested" not in decoded_strings
    assert "deep" not in decoded_strings
    assert max(map(len, decoded_strings)) < 32


def test_json_projector_skips_scalar_prefix_mismatch_without_scanstring(monkeypatch):
    template = Template(
        parts=['<script type="application/json">', Hole(
            field="carrier",
            content_kind="rich_html",
            embedded="json",
            embedded_align={
                "constant": {"props.kind": "product"},
                "data_paths": ["props.items[1].price"],
                "decode": [],
            },
        ), "</script>"],
    )
    plan = compile_codec_html(to_codec_html(template))
    large_wrong_shape = "SKIPPED_PREFIX_VALUE:" + ("x" * 200_000)
    body = '{"props":' + json.dumps(large_wrong_shape) + '}'
    page = f'<script type="application/json">{body}</script>'

    from webarchiver.site_ai.template_tree import embedded

    original = embedded.scanstring
    decoded: list[str] = []

    def scanstring_spy(source: str, end: int, *args, **kwargs):
        value, pos = original(source, end, *args, **kwargs)
        decoded.append(value)
        return value, pos

    monkeypatch.setattr(embedded, "scanstring", scanstring_spy)

    result = assert_extract(plan, page)

    assert result.status == "drift"
    assert any(d.kind == "json" and d.reason == "json_path_changed" for d in result.drift)
    assert decoded == ["props"]


def test_json_projector_precomputes_relevant_prefixes():
    from webarchiver.site_ai.template_tree.embedded import _JsonProjector

    projector = _JsonProjector(
        '{"props":{"items":[{"price":10},{"price":42.50}]},"other":1}',
        targets=((("props", "items", 1, "price"), "props.items[1].price"),),
    )

    assert projector._relevant(("props",))
    assert projector._relevant(("props", "items"))
    assert projector._relevant(("props", "items", 1))
    assert not projector._relevant(("props", "items", 0))
    assert not projector._relevant(("other",))


def test_changed_invariant_json_is_drift():
    page = _next_data(3).replace('"kind":"product"', '"kind":"HACKED"')
    res = assert_extract(_tree(), page)
    assert res.status == "drift"
    assert any(d.kind == "json" and d.reason == "json_path_changed" for d in res.drift)


def test_json_constant_null_is_not_the_same_as_missing():
    t = Template(
        parts=['<script id="__NEXT_DATA__" type="application/json">', Hole(
            field="carrier",
            content_kind="rich_html",
            embedded="__NEXT_DATA__",
            embedded_align={"constant": {"deletedAt": None}, "data_paths": ["id"], "decode": []},
        ), "</script>"],
        confidence=1.0,
    )

    ok = assert_extract(t, '<script id="__NEXT_DATA__" type="application/json">{"deletedAt":null,"id":1}</script>')
    missing = assert_extract(t, '<script id="__NEXT_DATA__" type="application/json">{"id":1}</script>')

    assert ok.status == "ok"
    assert missing.status == "drift"
    assert any(d.kind == "json" and d.observed == "<missing>" for d in missing.drift)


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


def test_cross_field_equality_assert_numeric_epsilon():
    t = Template(
        parts=['<span class="a">', Hole(field="price_dom"), '</span><span class="b">', Hole(field="price_json"), "</span>"],
        confidence=1.0,
        meta={"record_asserts": [{"assert": "equal", "fields": ["price_dom", "price_json"], "tol": "numeric±0.05"}]},
    )

    ok = assert_extract(t, '<span class="a">$51.00</span><span class="b">51.04</span>')
    bad = assert_extract(t, '<span class="a">$51.00</span><span class="b">51.06</span>')

    assert ok.status == "ok"
    assert bad.status == "drift"
    assert any(d.kind == "equal" for d in bad.drift)


def test_align_keeps_present_in_some_paths():
    from webarchiver.site_ai.template_tree import embedded
    out = embedded.align([{"a": 1, "b": 2}, {"b": 2}])    # 'a' present in some samples only
    assert "a" in out["data_paths"] and out["constant"] == {"b": 2}   # optional path kept, not dropped


def test_align_ignores_operational_experiment_paths_as_non_structure():
    from webarchiver.site_ai.template_tree import embedded

    out = embedded.align(
        [
            {"kind": "product", "test": {"ab": {"rollout": True}}},
            {"kind": "product", "test": {"ab": {"rollout": True}}},
        ]
    )

    assert out["constant"] == {"kind": "product"}
    assert out["data_paths"] == []
    assert "test.ab.rollout" in out["ignored_paths"]


def test_align_ignores_sensitive_and_transport_paths_as_residual_data():
    from webarchiver.site_ai.template_tree import embedded

    out = embedded.align(
        [
            {
                "kind": "product",
                "meta": {
                    "apiClient": {
                        "cookie": "session-cookie",
                        "token": "api-token",
                        "userAgent": "client",
                        "clientRealIP": "192.0.2.1",
                    }
                },
            },
            {
                "kind": "product",
                "meta": {
                    "apiClient": {
                        "cookie": "other-cookie",
                        "token": "other-token",
                        "userAgent": "client",
                        "clientRealIP": "192.0.2.2",
                    }
                },
            },
        ]
    )

    assert out["constant"] == {"kind": "product"}
    assert out["data_paths"] == []
    assert {
        "meta.apiClient.cookie",
        "meta.apiClient.token",
        "meta.apiClient.userAgent",
        "meta.apiClient.clientRealIP",
    } <= set(out["ignored_paths"])


def test_align_ignores_camel_case_sensitive_and_transport_paths():
    from webarchiver.site_ai.template_tree import embedded

    out = embedded.align(
        [
            {
                "kind": "product",
                "authState": {"accessToken": "one", "sessionId": "s1"},
                "requestContext": {
                    "userAgent": "client-a",
                    "clientRealIP": "192.0.2.1",
                },
            },
            {
                "kind": "product",
                "authState": {"accessToken": "two", "sessionId": "s2"},
                "requestContext": {
                    "userAgent": "client-b",
                    "clientRealIP": "192.0.2.2",
                },
            },
        ]
    )

    assert out["constant"] == {"kind": "product"}
    assert out["data_paths"] == []
    assert {
        "authState.accessToken",
        "authState.sessionId",
        "requestContext.userAgent",
        "requestContext.clientRealIP",
    } <= set(out["ignored_paths"])


def test_missing_operational_experiment_path_does_not_create_json_drift():
    from webarchiver.site_ai.template_tree import embedded

    align = embedded.align(
        [
            {"kind": "product", "test": {"toggle": {"new_ui": True}}},
            {"kind": "product", "test": {"toggle": {"new_ui": True}}},
        ]
    )
    template = Template(
        parts=[
            '<script type="application/json">',
            Hole(
                field="carrier",
                content_kind="rich_html",
                embedded="json",
                embedded_align=align,
            ),
            "</script>",
        ]
    )

    result = assert_extract(
        template,
        '<script type="application/json">{"kind":"product"}</script>',
    )

    assert result.status == "ok"
    assert not result.drift


def test_equality_assert_on_missing_field_is_drift():
    t = Template(parts=["<span>", Hole(field="a"), "</span>"], confidence=1.0,
                 meta={"record_asserts": [{"assert": "equal", "fields": ["a", "b"], "tol": "exact"}]})
    res = assert_extract(t, "<span>x</span>")             # 'b' is never extracted
    assert res.status == "drift"
    assert any(d.reason == "assert_field_missing" for d in res.drift)


def _double_encoded(i):
    inner = '{{\\"id\\":{i},\\"kind\\":\\"product\\"}}'.format(i=i)
    return (f'<html><body><main><h1>P{i}</h1></main>'
            f'<script id="__NEXT_DATA__" type="application/json">'
            f'{{"props":{{"payload":"{inner}"}}}}</script></body></html>')


def test_gated_decode_chain_decodes_double_encoded_json():
    t = induce([{"html": _double_encoded(i)} for i in range(6)])[0]
    rec = extract(t, _double_encoded(7))
    id_key = next(k for k in rec if k.endswith("~id"))   # inner id reached through the '~' decode boundary
    assert str(rec[id_key]) == "7"
    assert not any(k.endswith("~kind") for k in rec)     # inner constant kind asserted, not projected


def _two_layer_encoded(i):
    deepest = json.dumps({"id": i, "kind": "product"})
    inner = json.dumps({"payload": deepest})
    return (f'<html><body><main><h1>P{i}</h1></main>'
            f'<script id="__NEXT_DATA__" type="application/json">'
            f'{{"props":{{"outer":{json.dumps(inner)}}}}}</script></body></html>')


def test_gated_decode_chain_decodes_two_layers_but_not_more():
    from webarchiver.site_ai.template_tree import embedded

    t = induce([{"html": _two_layer_encoded(i)} for i in range(6)])[0]
    hole = next(h for h in t.walk_holes() if h.embedded)

    assert hole.embedded_align["decode"] == ["props.outer", "props.outer~payload"]
    assert "props.outer~payload~id" in hole.embedded_align["data_paths"]
    assert hole.embedded_align["constant"]["props.outer~payload~kind"] == "product"

    rec = extract(t, _two_layer_encoded(7))
    id_key = next(k for k in rec if k.endswith("~payload~id"))
    assert str(rec[id_key]) == "7"
    assert embedded.align([{"a": json.dumps({"b": json.dumps({"c": json.dumps({"d": 1})})})}])["decode"] == [
        "a",
        "a~b",
    ]


def _entity_double_encoded(i):
    inner = "{&quot;id&quot;:%s,&quot;kind&quot;:&quot;product&quot;}" % i
    return (f'<html><body><main><h1>P{i}</h1></main>'
            f'<script id="__NEXT_DATA__" type="application/json">'
            f'{{"props":{{"payload":"{inner}"}}}}</script></body></html>')


def test_gated_decode_chain_decodes_html_entity_json_string():
    t = induce([{"html": _entity_double_encoded(i)} for i in range(6)])[0]
    rec = extract(t, _entity_double_encoded(7))
    id_key = next(k for k in rec if k.endswith("~id"))
    assert str(rec[id_key]) == "7"


def test_decode_gate_does_not_fire_on_non_json_strings():
    # a normal varying string field that is not JSON must NOT be decoded/shredded
    def page(i):
        return (f'<html><body><main><h1>P{i}</h1></main>'
                f'<script id="__NEXT_DATA__" type="application/json">'
                f'{{"props":{{"title":"Item {i}"}}}}</script></body></html>')
    t = induce([{"html": page(i)} for i in range(6)])[0]
    rec = extract(t, page(3))
    title_key = next(k for k in rec if k.endswith(".title"))
    assert rec[title_key] == "Item 3" and not any("~" in k for k in rec)


def test_json_number_token_is_faithful():
    # 1.0 vs 1 vs 1e3 must survive as the original token, not collapse via float()
    def page(i, price):
        return (f'<html><body><main><h1>P{i}</h1></main>'
                f'<script id="__NEXT_DATA__" type="application/json">'
                f'{{"props":{{"price":{price}}}}}</script></body></html>')
    samples = [page(i, f"{10+i}.00") for i in range(6)]      # prices like 10.00, 11.00, ...
    t = induce([{"html": h} for h in samples])[0]
    rec = extract(t, page(99, "42.50"))
    price_key = next(k for k in rec if k.endswith(".price"))
    assert rec[price_key] == "42.50"                          # original token, not 42.5


def test_data_wa_json_token_holes_are_structural_and_record_only():
    codec = (
        '<script type="application/webarchiver+codec">\n'
        '{"codec_version":1,"page_type":"product","sample_count":1,"holes":{}}\n'
        '</script>\n'
        '<script type="application/json" data-wa--json>'
        '{"kind":"product","id":{{product_id}},"price":{{price}}}'
        '</script>'
    )

    template = from_codec_html(codec)
    round_trip = to_codec_html(template)
    assert 'data-wa--json' in round_trip
    assert '{{product_id}}' in round_trip and '{{price}}' in round_trip

    page = '<script type="application/json">{"price":42.50,"kind":"product","id":7}</script>'
    res = assert_extract(template, page)

    assert res.status == "ok"
    assert res.extracted == {"product_id": "7", "price": "42.50"}
    assert not any(value.startswith("{") for value in res.extracted.values() if isinstance(value, str))


def test_data_wa_json_object_and_array_token_holes_are_structured_record_only():
    codec = (
        '<script type="application/webarchiver+codec">\n'
        '{"codec_version":1,"page_type":"product","sample_count":1,"holes":{}}\n'
        '</script>\n'
        '<main><h1>{{title}}</h1></main>'
        '<script type="application/json" data-wa--json>'
        '{"kind":"product","payload":{{payload}},"items":{{items}}}'
        '</script>'
    )
    template = from_codec_html(codec)
    page = (
        '<main><h1>Shoe</h1></main>'
        '<script type="application/json">'
        '{"items":[{"id":1},{"id":2}],"kind":"product","payload":{"sku":"A1","price":42.50}}'
        '</script>'
    )

    res = assert_extract(template, page)

    assert res.status == "ok"
    assert res.extracted == {
        "title": "Shoe",
        "payload": {"sku": "A1", "price": "42.50"},
        "items": [{"id": "1"}, {"id": "2"}],
    }
    assert apply_residual(render(template, res.extracted), res.residual) == page


def test_data_wa_json_volatile_path_asserts_shape_without_record_or_delta():
    codec = (
        '<script type="application/webarchiver+codec">\n'
        '{"codec_version":1,"page_type":"product","sample_count":1,'
        '"volatiles":{"build_id":{"type":"string","charset":"hex","min_len":4}},'
        '"holes":{}}\n'
        '</script>\n'
        '<script type="application/json" data-wa--json>'
        '{"kind":"product","id":{{product_id}},"buildId":"{{@volatile:build_id}}"}'
        '</script>'
    )
    template = from_codec_html(codec)
    round_trip = to_codec_html(template)
    assert "{{@volatile:build_id}}" in round_trip

    page = '<script type="application/json">{"buildId":"a1B2","kind":"product","id":7}</script>'
    res = assert_extract(template, page)

    assert res.status == "ok"
    assert res.extracted == {"product_id": "7"}
    assert apply_residual(render(template, res.extracted), res.residual) == page
    assert res.residual_breakdown["declared_count"] == 1
    assert res.residual_breakdown["unexplained_count"] == 0


def test_data_wa_json_volatile_path_shape_mismatch_is_drift():
    codec = (
        '<script type="application/webarchiver+codec">\n'
        '{"codec_version":1,"page_type":"product","sample_count":1,'
        '"volatiles":{"build_id":{"type":"string","charset":"hex","min_len":4}},'
        '"holes":{}}\n'
        '</script>\n'
        '<script type="application/json" data-wa--json>'
        '{"kind":"product","buildId":"{{@volatile:build_id}}"}'
        '</script>'
    )
    template = from_codec_html(codec)

    bad = assert_extract(template, '<script type="application/json">{"kind":"product","buildId":"not-hex"}</script>')
    missing = assert_extract(template, '<script type="application/json">{"kind":"product"}</script>')

    assert bad.status == "drift"
    assert any(d.kind == "volatile" and d.reason == "volatile_shape_mismatch" for d in bad.drift)
    assert missing.status == "drift"
    assert any(d.kind == "volatile" and d.reason == "volatile_absent" for d in missing.drift)


def test_decoded_json_volatile_path_asserts_shape():
    template = Template(
        parts=[
            '<script type="application/json">',
            Hole(
                field="data",
                content_kind="rich_html",
                embedded="json",
                embedded_align={
                    "constant": {"kind": "product"},
                    "data_paths": [],
                    "decode": ["payload"],
                    "volatile_paths": {"payload~buildId": "build_id"},
                },
            ),
            "</script>",
        ],
        meta={"volatiles": {"build_id": {"type": "string", "charset": "hex", "min_len": 4}}},
    )

    ok = assert_extract(
        template,
        '<script type="application/json">{"kind":"product","payload":"{\\"buildId\\":\\"a1B2\\"}"}</script>',
    )
    bad = assert_extract(
        template,
        '<script type="application/json">{"kind":"product","payload":"{\\"buildId\\":\\"not-hex\\"}"}</script>',
    )

    assert ok.status == "ok"
    assert ok.extracted == {}
    assert bad.status == "drift"
    assert any(d.kind == "volatile" and d.reason == "volatile_shape_mismatch" for d in bad.drift)


def test_data_wa_json_constant_paths_still_drift():
    codec = (
        '<script type="application/webarchiver+codec">\n'
        '{"codec_version":1,"page_type":"product","sample_count":1,"holes":{}}\n'
        '</script>\n'
        '<script type="application/json" data-wa--json>'
        '{"kind":"product","id":{{product_id}}}'
        '</script>'
    )
    template = from_codec_html(codec)

    res = assert_extract(template, '<script type="application/json">{"kind":"article","id":7}</script>')

    assert res.status == "drift"
    assert any(d.kind == "json" and d.reason == "json_path_changed" for d in res.drift)


def test_data_wa_json_string_leaf_partial_hole_uses_prefix_suffix():
    codec = (
        '<script type="application/webarchiver+codec">\n'
        '{"codec_version":1,"page_type":"product","sample_count":1,"holes":{}}\n'
        '</script>\n'
        '<script type="application/json" data-wa--json>'
        '{"kind":"product","url":"/products/{{slug}}/reviews"}'
        '</script>'
    )
    template = from_codec_html(codec)

    res = assert_extract(template, '<script type="application/json">{"kind":"product","url":"/products/red-shoe/reviews"}</script>')

    assert res.status == "ok"
    assert res.extracted == {"slug": "red-shoe"}

    bad = assert_extract(template, '<script type="application/json">{"kind":"product","url":"/items/red-shoe/reviews"}</script>')
    assert bad.status == "drift"
    assert any(d.kind == "json" and d.reason == "json_string_boundary_mismatch" for d in bad.drift)


def test_script_assignment_json_carrier_is_structured():
    template = Template(
        parts=[
            "<script>",
            Hole(
                field="state",
                content_kind="rich_html",
                embedded="generic-json",
                embedded_align={"constant": {"kind": "product"}, "data_paths": ["id"]},
            ),
            "</script>",
        ],
    )
    page = '<script>window.__STATE__ = {"id":42,"kind":"product"};</script>'

    ok = assert_extract(template, page)
    bad = assert_extract(template, '<script>window.__STATE__ = {"id":42,"kind":"article"};</script>')

    assert ok.status == "ok"
    assert ok.extracted == {"state.id": "42"}
    assert apply_residual(render(template, ok.extracted), ok.residual) == page
    assert bad.status == "drift"
    assert any(d.kind == "json" and d.reason == "json_path_changed" for d in bad.drift)
