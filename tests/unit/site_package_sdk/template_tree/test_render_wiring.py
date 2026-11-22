from site_package_sdk.template_tree import extract, induce, render
from site_package_sdk.template_tree.codec import from_codec_html, to_codec_html
from site_package_sdk.template_tree.model import Hole, Template
from site_package_sdk.template_tree.plan import clear_plan_cache, compile_codec_html


def test_plain_render_skips_span_allocation_but_preserves_rendered_html(monkeypatch):
    import importlib

    renderer = importlib.import_module("site_package_sdk.template_tree.render")
    template = Template(parts=["<h1>", Hole(field="title"), "</h1>"])
    expected, spans = renderer.render_with_spans(template, {"title": "Rendered"})
    assert spans

    def no_span(*_args):
        raise AssertionError("plain render must not allocate discarded spans")

    monkeypatch.setattr(renderer, "RenderedSpan", no_span)
    assert render(template, {"title": "Rendered"}) == expected


def _samples(n=6):
    def page(i):
        return f'<html><body><main><h1>Item {i}</h1><p class="price">${10 + i}.00</p></main></body></html>'

    return [{"html": page(i)} for i in range(n)]


def test_codec_roundtrip_preserves_render_and_artifact():
    t = induce(_samples())[0]
    rec = {h.field: "X" for h in t.holes() if h.kind == "var"}
    codec = to_codec_html(t)
    t2 = from_codec_html(codec)
    assert to_codec_html(t2) == codec
    assert render(t2, rec) == render(t, rec)


def test_codec_artifact_round_trip_renders_from_persisted_template():
    template = induce(_samples())[0]
    artifact = to_codec_html(template)
    persisted = from_codec_html(artifact)
    page = '<html><body><main><h1>Item 9</h1><p class="price">$19.00</p></main></body></html>'
    rec = extract(persisted, page)
    assert render(persisted, rec) == page


def test_plan_executes_extract_and_render_from_compiled_codec():
    clear_plan_cache()
    artifact = to_codec_html(induce(_samples())[0])
    plan = compile_codec_html(artifact)
    page = '<html><body><main><h1>Item 9</h1><p class="price">$19.00</p></main></body></html>'
    rec = extract(plan, page)
    assert render(plan, rec) == page


def test_iterator_scopes_and_separators_reuse_the_root_compiled_plan(monkeypatch):
    from importlib import import_module

    from site_package_sdk.template_tree import assert_extract
    from site_package_sdk.template_tree.residual import residual_round_trip_equal

    item = Template(parts=[
        "<li><b>", Hole(field="label"), "</b>",
        Hole(field="policy", kind="scope", assert_depth="none", body=Template(parts=[
            "<aside><i>", Hole(field="note"), "</i></aside>",
        ])),
        "</li>",
    ])
    template = Template(parts=[
        "<ul>", Hole(field="items", kind="iter", item=item, separator=Template(parts=["<hr>"]), count=(1, 2, 3)),
        "</ul>",
    ])
    plan = compile_codec_html(to_codec_html(template), cache=False)

    def no_child_compilation(*_args, **_kwargs):
        raise AssertionError("extraction and rendering must reuse compiled child ops")

    for module in ("plan", "render"):
        monkeypatch.setattr(import_module(f"site_package_sdk.template_tree.{module}"), "compile_template", no_child_compilation)
    page = (
        "<ul><li><b>A</b><aside><i>one</i></aside></li><hr>"
        "<li><b>B</b><aside><i>two</i></aside></li></ul>"
    )
    for html, status in ((page, "ok"), (page.replace("</li><hr>", "</li>"), "drift")):
        result = assert_extract(plan, html)

        assert result.status == status
        assert result.extracted == {"items": [{"label": "A"}, {"label": "B"}]}
        if status == "drift":
            assert [item.reason for item in result.drift] == ["separator_missing"]
        assert residual_round_trip_equal(render(plan, result.extracted), html, result.residual, result.masks)


def test_plan_render_uses_compiled_render_ops():
    plan = compile_codec_html(to_codec_html(Template(parts=["<h1>", Hole(field="title"), "</h1>"])))
    plan.template.parts[:] = ["BROKEN"]

    assert render(plan, {"title": "Compiled"}) == "<h1>Compiled</h1>"
