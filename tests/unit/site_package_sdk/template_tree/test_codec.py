import json

from site_package_sdk.template_tree import assert_extract, induce, render
from site_package_sdk.template_tree.codec import from_codec_html, to_codec_html
from site_package_sdk.template_tree.model import Hole, Template


def _shop(i):
    rel = "".join(f'<li class="card"><a href="/p/{r}">r{r}</a></li>' for r in range(3 + i % 3))
    return (f'<html><body><main><div class="product"><h1>Item {i}</h1>'
            f'<p class="price">${10 + i}.00</p></div><ul class="related">{rel}</ul></main></body></html>')


def test_round_trip_induced_template_is_lossless():
    t = induce([{"html": _shop(i)} for i in range(6)])[0]
    codec = to_codec_html(t)
    assert to_codec_html(from_codec_html(codec)) == codec


def test_template_meta_order_is_canonical_before_first_serialization():
    template = Template(
        parts=[
            "<main><h1>",
            Hole(field="title"),
            "</h1><span>",
            Hole(field="title_copy", derive=["identity", {"field": "title"}]),
            "</span></main>",
        ],
        meta={
            "derives": {
                "title_copy": {
                    "fn": ["identity", {"field": "title"}],
                    "on_fail": "hard_fail",
                }
            },
            "annotation": "fixture",
        },
    )

    codec = to_codec_html(template)

    assert codec.index('"derives"') < codec.index('"annotation"')
    assert to_codec_html(from_codec_html(codec)) == codec


def test_round_trip_all_hole_kinds_and_metadata():
    t = Template(
        parts=[
            "<main><h1>", Hole(field="title"), "</h1>",
            "<ul>", Hole(field="items", kind="iter",
                         item=Template(parts=['<li class="t">', Hole(field="tag"), "</li>"]),
                         count=(1, 2, 5)), "</ul>",
            Hole(field="promo", kind="opt",
                 body=Template(parts=["<aside>", Hole(field="msg"), "</aside>"]), presence=0.5),
            '<input value="', Hole(field="csrf", volatile=True), '">',
            "<aside>", Hole(field="ad_slot", default=True), "</aside>",
            "<a>", Hole(field="slug", derive=["slugify", {"field": "title"}]), "</a>",
            "<script>", Hole(field="data", content_kind="rich_html", embedded="__NEXT_DATA__"), "</script>",
            "</main>",
        ],
        page_type="product", sample_count=6, confidence=0.95, url_patterns=("/p/*",),
        meta={"record_schema": {"title": "text"}, "defaults": {"ad_slot": "sample ad"}},
    )
    codec = to_codec_html(t)
    assert to_codec_html(from_codec_html(codec)) == codec   # codec is a stable fixed point (no kind/metadata lost)
    rt = from_codec_html(codec)
    assert [h.field for h in rt.walk_holes()] == ["title", "items", "tag", "promo", "msg", "csrf", "ad_slot", "slug", "data"]
    assert rt.fields["items"].count == (1, 2, 5) and rt.fields["csrf"].volatile
    assert rt.fields["ad_slot"].default
    assert rt.fields["slug"].derive == ["slugify", {"field": "title"}]


def test_iterator_count_is_visible_on_item_anchor_and_parsed_back():
    t = Template(
        parts=[
            "<ul>",
            Hole(
                field="items",
                kind="iter",
                item=Template(parts=['<li class="t">', Hole(field="tag"), "</li>"]),
                count=(0, 2, 5),
            ),
            "</ul>",
        ],
    )

    codec = to_codec_html(t)
    rt = from_codec_html(codec)

    assert 'data-wa--min-count="0"' in codec
    assert "data-wa--max-count" not in codec
    assert rt.fields["items"].count == (0, 2, 5)
    assert rt.fields["items"].min_count == 0
    assert rt.fields["items"].max_count is None
    assert 'data-wa--min-count' not in rt.fields["items"].item.parts[0]


def test_iterator_explicit_max_count_is_visible_and_parsed_back():
    t = Template(
        parts=[
            "<ul>",
            Hole(
                field="items",
                kind="iter",
                item=Template(parts=['<li class="t">', Hole(field="tag"), "</li>"]),
                count=(0, 2, 5),
                max_count=5,
            ),
            "</ul>",
        ],
    )

    rt = from_codec_html(to_codec_html(t))

    assert rt.fields["items"].count == (0, 2, 5)
    assert rt.fields["items"].min_count == 0
    assert rt.fields["items"].max_count == 5


def test_iterator_count_on_void_item_is_a_codec_fixed_point():
    t = Template(
        parts=[
            "<head>",
            Hole(
                field="metadata",
                kind="iter",
                item=Template(parts=['<meta name="', Hole(field="name"), '" content="', Hole(field="value"), '" />']),
                count=(1, 2, 4),
            ),
            "</head>",
        ],
    )

    codec = to_codec_html(t)
    reparsed = from_codec_html(codec)

    assert 'content="{{value}}" data-wa--min-count="1" />' in codec
    assert '/ data-wa--min-count' not in codec
    assert codec.count('data-wa--min-count="1"') == 1
    assert reparsed.fields["metadata"].item.parts[-1] == '" />'
    assert to_codec_html(reparsed) == codec


def test_iterator_count_preserves_whitespace_before_tag_close_at_fixed_point():
    t = Template(parts=[
        "<nav>",
        Hole(
            field="links",
            kind="iter",
            item=Template(parts=['<a href="/fixed" >', Hole(field="label"), "</a>"]),
            count=(1, 1, 3),
        ),
        "</nav>",
    ])

    codec = to_codec_html(t)

    assert '<a href="/fixed" data-wa--min-count="1" >' in codec
    assert to_codec_html(from_codec_html(codec)) == codec


def test_iterator_count_ignores_tag_text_inside_leading_comment():
    template = Template(parts=[
        "<head>",
        Hole(
            field="metadata",
            kind="iter",
            item=Template(parts=[
                "<!-- <fake> --><meta name=\"",
                Hole(field="name"),
                '" content="fixed">',
            ]),
            count=(1, 1, 2),
        ),
        "</head>",
    ])

    codec = to_codec_html(template)
    reparsed = from_codec_html(codec)

    assert '<!-- <fake> --><meta name="{{name}}" content="fixed" data-wa--min-count="1">' in codec
    assert "data-wa--min-count" not in "".join(
        part for part in reparsed.fields["metadata"].item.parts if isinstance(part, str)
    )
    assert to_codec_html(reparsed) == codec


def test_iterator_count_controls_are_fail_closed():
    import pytest

    def codec(attrs: str) -> str:
        return (
            '<script type="application/aichiver+codec">\n'
            '{"codec_version":1,"page_type":"article","sample_count":1}\n'
            "</script>\n"
            f"<ul>{{{{#each items}}}}<li {attrs}>{{{{item}}}}</li>{{{{/each}}}}</ul>"
        )

    with pytest.raises(ValueError, match="invalid data-wa--min-count"):
        from_codec_html(codec('data-wa--min-count="many"'))
    with pytest.raises(ValueError, match="invalid data-wa--max-count"):
        from_codec_html(codec('data-wa--max-count="-1"'))
    with pytest.raises(ValueError, match="max-count must be >= data-wa--min-count"):
        from_codec_html(codec('data-wa--min-count="3" data-wa--max-count="2"'))


def test_default_hole_renders_from_meta_and_is_not_extracted():
    t = Template(
        parts=["<main><h1>", Hole(field="title"), "</h1><aside>", Hole(field="ad_slot", default=True), "</aside></main>"],
        meta={"defaults": {"ad_slot": "<span>sample</span>"}},
    )
    codec = to_codec_html(t)
    assert "{{@default:ad_slot}}" in codec
    rt = from_codec_html(codec)

    res = assert_extract(rt, "<main><h1>Live</h1><aside><b>live ad</b></aside></main>")

    assert res.status == "ok"
    assert res.extracted == {"title": "Live"}
    assert render(rt, res.extracted) == "<main><h1>Live</h1><aside><span>sample</span></aside></main>"


def test_literal_double_brace_is_escaped_not_a_hole():
    t = Template(parts=["<div>{{notahole}}</div><h1>", Hole(field="h"), "</h1>"])
    codec = to_codec_html(t)
    assert "\\{{notahole}}" in codec
    rt = from_codec_html(codec)
    assert to_codec_html(rt) == codec
    assert rt.parts[0] == "<div>{{notahole}}</div><h1>"


def test_rawtext_literal_double_brace_is_escaped_and_remains_literal():
    codec = to_codec_html(Template(parts=["<script>var x = {{notahole}};</script><h1>", Hole(field="h"), "</h1>"]))
    assert "\\{{notahole}}" in codec
    rt = from_codec_html(codec)

    assert rt.parts[0] == "<script>var x = {{notahole}};</script><h1>"
    assert [h.field for h in rt.walk_holes()] == ["h"]


def test_rawtext_backslash_brace_is_not_decoded():
    codec = to_codec_html(Template(parts=[r"<script>var x = \{{notahole}};</script><h1>", Hole(field="h"), "</h1>"]))
    rt = from_codec_html(codec)

    assert rt.parts[0] == r"<script>var x = \{{notahole}};</script><h1>"
    assert [h.field for h in rt.walk_holes()] == ["h"]


def test_rawtext_standalone_triple_stash_remains_rich_hole():
    t = Template(parts=["<script>", Hole(field="data", content_kind="rich_html", embedded="__NEXT_DATA__"), "</script>"])
    rt = from_codec_html(to_codec_html(t))
    hole = next(h for h in rt.walk_holes())

    assert hole.field == "data"
    assert hole.content_kind == "rich_html"
    assert hole.embedded == "__NEXT_DATA__"


def test_rawtext_start_tag_with_optional_attributes_is_a_fixed_point():
    template = Template(
        parts=[
            "<head>",
            Hole(
                field="head_items",
                kind="iter",
                item=Template(
                    parts=[
                        "<script",
                        Hole(
                            field="script_id_opt",
                            kind="opt",
                            body=Template(
                                parts=[
                                    ' id="',
                                    Hole(field="script_id", opaque=True),
                                    '"',
                                ]
                            ),
                        ),
                        ">",
                        Hole(field="script", opaque=True),
                        "</script>",
                    ]
                ),
                count=(1, 1, 2),
            ),
            "</head>",
        ]
    )

    codec = to_codec_html(template)
    reparsed = from_codec_html(codec)

    assert "<script{{#if script_id_opt}}" in codec
    assert to_codec_html(reparsed) == codec
    assert assert_extract(
        reparsed,
        '<head><script id="bootstrap">window.value = 1;</script></head>',
    ).status == "ok"


def test_atomic_hole_inside_rawtext_survives_semantic_round_trip():
    template = Template(parts=[
        "<html><head><title>",
        Hole(field="title"),
        "</title><script>window.literal = {{site_owned}};</script></head></html>",
    ])

    codec = to_codec_html(template)
    reparsed = from_codec_html(codec)

    assert [hole.field for hole in reparsed.walk_holes()] == ["title"]
    assert "<title>{{title}}</title>" in codec
    assert "\\{{site_owned}}" in codec
    assert to_codec_html(reparsed) == codec
    result = assert_extract(reparsed, "<html><head><title>Live</title><script>window.literal = {{site_owned}};</script></head></html>")
    assert result.status == "ok"
    assert result.extracted == {"title": "Live"}


def test_codec_html_is_the_page_skeleton_plus_config():
    codec = to_codec_html(induce([{"html": _shop(i)} for i in range(6)])[0])
    assert codec.startswith('<script type="application/aichiver+codec">')
    assert '<div class="product">' in codec               # the page's own bytes are the artifact
    assert "{{#each related_items}}" in codec


def test_codec_config_nests_template_metadata():
    codec = to_codec_html(Template(
        parts=["<h1>", Hole(field="title"), "</h1>"],
        meta={
            "record_schema": {"record_type": "product", "required_fields": ["source_url", "title"], "key_fields": ["source_url"]},
            "record_asserts": [{"assert": "equal", "fields": ["title", "json.title"], "tol": "normalized"}],
        },
    ))
    config = json.loads(codec.split("</script>", 1)[0].split(">\n", 1)[1])
    assert "record_schema" not in config
    assert config["meta"]["record_schema"]["record_type"] == "product"
    assert config["meta"]["record_asserts"][0]["assert"] == "equal"


def test_codec_config_preserves_inert_extension_metadata():
    annotation = {"source": "fixture", "reviewed": True}
    codec = to_codec_html(Template(
        parts=["<h1>", Hole(field="title"), "</h1>"],
        meta={"annotation": annotation},
    ))
    rt = from_codec_html(codec)

    assert rt.meta["annotation"] == annotation


def test_opaque_skips_nested_subtree_to_matching_close():
    # R5: the LLM marks the ad-slot opaque — require the <div> exists, ignore its children entirely
    codec = to_codec_html(Template(
        parts=['<main><div class="ad-slot">', Hole(field="x", opaque=True),
               '</div><h1>', Hole(field="title"), "</h1></main>"],
        confidence=1.0,
    ))
    assert "{{@opaque:x}}" in codec
    t = from_codec_html(codec)
    page = ('<main><div class="ad-slot"><div><iframe>ad</iframe></div><span>buy now</span></div>'
            "<h1>Hello</h1></main>")
    res = assert_extract(t, page)
    assert res.status == "ok"                              # arbitrary opaque content never drifts
    assert res.extracted["title"] == "Hello"              # resumed after the OUTER </div>, not an inner one
    # a wildly different ad still passes (content is ignored)
    other = '<main><div class="ad-slot"><video/></div><h1>Hi</h1></main>'
    assert assert_extract(t, other).status == "ok"



def test_opaque_skip_survives_unbalanced_inner_markup():
    codec = to_codec_html(Template(
        parts=['<main><div class="ad">', Hole(field="x", opaque=True), '</div><h1>', Hole(field="title"), "</h1></main>"],
        confidence=1.0,
    ))
    t = from_codec_html(codec)
    page = '<main><div class="ad"><p>promo<span>!</div><h1>Hi</h1></main>'   # unclosed <p>/<span> inside
    res = assert_extract(t, page)
    assert res.status == "ok" and res.extracted["title"] == "Hi"   # matched close found by name, not first </…>


def test_literal_backslash_before_hole_round_trips():
    t = Template(parts=["a\\", Hole(field="h"), "b"])              # literal ends in a backslash, then a hole
    codec = to_codec_html(t)
    rt = from_codec_html(codec)
    assert to_codec_html(rt) == codec
    assert rt.parts[0] == "a\\"


def test_unsafe_field_name_is_rejected():
    import pytest
    with pytest.raises(ValueError):
        to_codec_html(Template(parts=["<p>", Hole(field="a}}b"), "</p>"]))


def test_scope_controls_require_leading_element():
    import pytest

    tree = Template(parts=[
        "<main><h1>",
        Hole(field="title"),
        "</h1>",
        Hole(
            field="ad_scope",
            kind="scope",
            body=Template(parts=[Hole(field="ad_text")]),
            assert_depth="self",
        ),
        "</main>",
    ])

    with pytest.raises(ValueError, match="scoped data-wa controls require a leading element"):
        to_codec_html(tree)


def test_scope_control_attrs_accept_html_quote_forms():
    def codec(body: str) -> str:
        return (
            '<script type="application/aichiver+codec">\n'
            '{"codec_version":1,"page_type":"article","sample_count":1}\n'
            "</script>\n"
            f"{body}"
        )

    single_quoted = from_codec_html(codec('<main><div data-wa--assert-depth=\'structure\'>{{title}}</div></main>'))
    unquoted = from_codec_html(codec('<main><div data-wa--extract=false>{{title}}</div></main>'))

    single_scope = next(h for h in single_quoted.walk_holes() if h.kind == "scope")
    unquoted_scope = next(h for h in unquoted.walk_holes() if h.kind == "scope")

    assert single_scope.assert_depth == "structure"
    assert single_scope.body.parts[0] == "<div>"
    single_result = assert_extract(single_quoted, "<main><div>changed</div></main>")
    assert single_result.status == "ok"
    assert single_result.extracted == {}
    assert unquoted_scope.extract is False
    assert unquoted_scope.body.parts[0] == "<div>"
    assert assert_extract(unquoted, "<main><div>Live</div></main>").extracted == {}


def test_scope_optional_control_maps_to_none_tier():
    import pytest

    def codec(body: str) -> str:
        return (
            '<script type="application/aichiver+codec">\n'
            '{"codec_version":1,"page_type":"article","sample_count":1}\n'
            "</script>\n"
            f"{body}"
        )

    optional = from_codec_html(codec('<main><div data-wa--optional>{{title}}</div><h1>{{heading}}</h1></main>'))
    scope = next(h for h in optional.walk_holes() if h.kind == "scope")
    result = assert_extract(optional, "<main><h1>Hello</h1></main>")

    assert scope.assert_depth == "none"
    assert scope.body.parts[0] == "<div>"
    assert result.status == "ok"
    assert result.extracted == {"heading": "Hello"}
    assert "data-wa--optional" not in to_codec_html(optional)
    assert 'data-wa--assert-depth="none"' in to_codec_html(optional)

    with pytest.raises(ValueError, match="data-wa--optional requires"):
        from_codec_html(codec('<main><div data-wa--assert-depth="self" data-wa--optional>{{title}}</div></main>'))
    with pytest.raises(ValueError, match="invalid data-wa--optional"):
        from_codec_html(codec('<main><div data-wa--optional="maybe">{{title}}</div></main>'))


def test_owned_attr_prefixes_preserve_site_data_wa_attrs():
    payload = {
        "codec_version": 1,
        "page_type": "article",
        "sample_count": 1,
        "meta": {"owned_attr_prefixes": ["data-wa--assert-depth"]},
    }
    codec = (
        '<script type="application/aichiver+codec">\n'
        f"{json.dumps(payload)}\n"
        "</script>\n"
        '<main><div data-wa--assert-depth="structure">{{title}}</div></main>'
    )

    template = from_codec_html(codec)
    result = assert_extract(template, '<main><div data-wa--assert-depth="structure">Live</div></main>')
    emitted = to_codec_html(template)

    assert [hole.kind for hole in template.walk_holes()] == ["var"]
    assert template.parts[0] == '<main><div data-wa--assert-depth="structure">'
    assert result.status == "ok"
    assert result.extracted == {"title": "Live"}
    assert '"owned_attr_prefixes"' in emitted
    assert 'data-wa--assert-depth="structure"' in emitted


def test_scope_control_values_are_fail_closed():
    import pytest

    invalid_depth = (
        '<script type="application/aichiver+codec">\n'
        '{"codec_version":1,"page_type":"article","sample_count":1}\n'
        "</script>\n"
        '<main><div data-wa--assert-depth="wide">{{title}}</div></main>'
    )
    invalid_extract = (
        '<script type="application/aichiver+codec">\n'
        '{"codec_version":1,"page_type":"article","sample_count":1}\n'
        "</script>\n"
        '<main><div data-wa--extract="maybe">{{title}}</div></main>'
    )
    invalid_template = Template(parts=[
        Hole(field="scope", kind="scope", assert_depth="wide", body=Template(parts=["<div>", Hole(field="x"), "</div>"])),
    ])

    with pytest.raises(ValueError, match="invalid data-wa--assert-depth"):
        from_codec_html(invalid_depth)
    with pytest.raises(ValueError, match="invalid data-wa--extract"):
        from_codec_html(invalid_extract)
    with pytest.raises(ValueError, match="invalid assert_depth"):
        to_codec_html(invalid_template)


def test_scope_noextract_rejects_non_deep_controls_at_parse_time():
    import pytest

    header = (
        '<script type="application/aichiver+codec">\n'
        '{"codec_version":1,"page_type":"article","sample_count":1}\n'
        "</script>\n"
    )
    bodies = [
        f'<main><div data-wa--assert-depth="{depth}" data-wa--extract="false">{{{{title}}}}</div></main>'
        for depth in ("structure", "self", "none")
    ]
    bodies.extend([
        '<main><div data-wa--optional data-wa--extract="false">{{title}}</div></main>',
        "<main>{{#scope self:noextract}}<div>{{title}}</div>{{/scope}}</main>",
    ])
    for body in bodies:
        with pytest.raises(ValueError, match='extract="false".*assert-depth="deep"'):
            from_codec_html(header + body)

    for depth in ("", ' data-wa--assert-depth="deep"'):
        parsed = from_codec_html(header + f'<main><div{depth} data-wa--extract="false">{{{{title}}}}</div></main>')
        scope = next(hole for hole in parsed.walk_holes() if hole.kind == "scope")
        assert scope.assert_depth == "deep" and scope.extract is False
        emitted = to_codec_html(parsed)
        assert to_codec_html(from_codec_html(emitted)) == emitted


def test_codec_config_and_hole_metadata_are_fail_closed():
    import pytest

    def codec(config: dict, body: str = "<h1>{{title}}</h1>") -> str:
        payload = {"codec_version": 1, "page_type": "article", "sample_count": 1, **config}
        return (
            '<script type="application/aichiver+codec">\n'
            f"{json.dumps(payload)}\n"
            "</script>\n"
            f"{body}"
        )

    with pytest.raises(ValueError, match="unknown config key"):
        from_codec_html(codec({"mystery": True}))
    with pytest.raises(ValueError, match="unsupported codec_version"):
        from_codec_html(codec({"codec_version": True}))
    with pytest.raises(ValueError, match="page_type"):
        from_codec_html(codec({"page_type": ""}))
    with pytest.raises(ValueError, match="sample_count"):
        from_codec_html(codec({"sample_count": -1}))
    with pytest.raises(ValueError, match="confidence"):
        from_codec_html(codec({"confidence": "certain"}))
    with pytest.raises(ValueError, match="url_patterns"):
        from_codec_html(codec({"url_patterns": "/articles/*"}))
    with pytest.raises(ValueError, match="holes must be an object"):
        from_codec_html(codec({"holes": []}))
    with pytest.raises(ValueError, match="owned_attr_prefixes"):
        from_codec_html(codec({"meta": {"owned_attr_prefixes": "data-wa--"}}))
    with pytest.raises(ValueError, match="unknown holes metadata key"):
        from_codec_html(codec({"holes": {"title": {"selector": "h1"}}}))
    with pytest.raises(ValueError, match="unknown hole path"):
        from_codec_html(codec({"holes": {"missing": {"presence": 1.0}}}))
    with pytest.raises(ValueError, match="presence metadata"):
        from_codec_html(codec({"holes": {"title": {"presence": 2}}}))
    with pytest.raises(ValueError, match="count metadata is only valid"):
        from_codec_html(codec({"holes": {"title": {"count": [1, 1, 1]}}}))
    with pytest.raises(ValueError, match="count metadata .* min <= median <= max"):
        from_codec_html(codec(
            {"holes": {"items": {"count": [2, 1, 3]}}},
            "<ul>{{#each items}}<li>{{item}}</li>{{/each}}</ul>",
        ))


def test_codec_blocks_are_fail_closed():
    import pytest

    def codec(body: str) -> str:
        return (
            '<script type="application/aichiver+codec">\n'
            '{"codec_version":1,"page_type":"article","sample_count":1}\n'
            "</script>\n"
            f"{body}"
        )

    with pytest.raises(ValueError, match="does not match open block"):
        from_codec_html(codec("{{#each items}}<li>{{item}}</li>{{/if}}"))
    with pytest.raises(ValueError, match="unclosed block"):
        from_codec_html(codec("{{#each items}}<li>{{item}}</li>"))
    with pytest.raises(ValueError, match="unexpected closing block"):
        from_codec_html(codec("<main>{{/each}}</main>"))
