from webarchiver.site_ai.template_tree import assert_extract, induce
from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.model import Hole, Template


def _shop(i):
    rel = "".join(f'<li class="card"><a href="/p/{r}">r{r}</a></li>' for r in range(3 + i % 3))
    return (f'<html><body><main><div class="product"><h1>Item {i}</h1>'
            f'<p class="price">${10 + i}.00</p></div><ul class="related">{rel}</ul></main></body></html>')


def test_round_trip_induced_template_is_lossless():
    t = induce([{"html": _shop(i)} for i in range(6)])[0]
    assert from_codec_html(to_codec_html(t)).to_dict() == t.to_dict()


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
            "<a>", Hole(field="slug", derive=["slugify", {"field": "title"}]), "</a>",
            "<script>", Hole(field="data", content_kind="rich_html", embedded="__NEXT_DATA__"), "</script>",
            "</main>",
        ],
        page_type="product", sample_count=6, confidence=0.95, url_patterns=("/p/*",),
        meta={"record_schema": {"title": "text"}, "record_identity": ["slug"]},
    )
    codec = to_codec_html(t)
    assert to_codec_html(from_codec_html(codec)) == codec   # codec is a stable fixed point (no kind/metadata lost)
    rt = from_codec_html(codec)
    assert [h.field for h in rt.walk_holes()] == ["title", "items", "tag", "promo", "msg", "csrf", "slug", "data"]
    assert rt.fields["items"].count == (1, 2, 5) and rt.fields["csrf"].volatile
    assert rt.fields["slug"].derive == ["slugify", {"field": "title"}]


def test_literal_double_brace_is_escaped_not_a_hole():
    t = Template(parts=["<script>var x = {{notahole}};</script><h1>", Hole(field="h"), "</h1>"])
    codec = to_codec_html(t)
    assert "\\{{notahole}}" in codec
    rt = from_codec_html(codec)
    assert rt.to_dict() == t.to_dict()
    assert rt.parts[0] == "<script>var x = {{notahole}};</script><h1>"


def test_codec_html_is_the_page_skeleton_plus_config():
    codec = to_codec_html(induce([{"html": _shop(i)} for i in range(6)])[0])
    assert codec.startswith('<script type="application/webarchiver+codec">')
    assert '<div class="product">' in codec               # the page's own bytes are the artifact
    assert "{{#each related_items}}" in codec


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
    rt = from_codec_html(to_codec_html(t))
    assert rt.to_dict() == t.to_dict()
    assert rt.parts[0] == "a\\"


def test_unsafe_field_name_is_rejected():
    import pytest
    with pytest.raises(ValueError):
        to_codec_html(Template(parts=["<p>", Hole(field="a}}b"), "</p>"]))
