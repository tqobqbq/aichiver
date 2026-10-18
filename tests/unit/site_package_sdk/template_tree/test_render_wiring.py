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


def test_plan_render_uses_compiled_render_ops():
    plan = compile_codec_html(to_codec_html(Template(parts=["<h1>", Hole(field="title"), "</h1>"])))
    plan.template.parts[:] = ["BROKEN"]

    assert render(plan, {"title": "Compiled"}) == "<h1>Compiled</h1>"
